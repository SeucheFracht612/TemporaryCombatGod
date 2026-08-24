from __future__ import annotations

import base64
import hashlib
import json
import socketserver
import threading
from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from typing import Any, cast

import pytest

import soc_rl
import soc_rl.replay as replay_module
from soc_rl.agents import AgentEnvironment, AgentStepResult
from soc_rl.client import BridgeClient
from soc_rl.engine_state import (
    FIXED_HIDDEN_RNG_EXACT_REPLAY,
    SanitizedTransitionOutcome,
)
from soc_rl.env import BattleEnv, IsolatedSimulationEnv
from soc_rl.evaluation import RunMetadata
from soc_rl.fake_bridge import make_server
from soc_rl.observation import AgentObservation, owned_agent_observation
from soc_rl.replay import (
    CONTROLLER_EXACT_REPLAY_ARTIFACT_SCHEMA,
    CONTROLLER_EXACT_REPLAY_VERIFICATION_SCHEMA,
    PORTABLE_REPLAY_ACTION_SCHEMA,
    PORTABLE_REPLAY_ALIAS_SCHEMA,
    PORTABLE_REPLAY_ARTIFACT_SCHEMA,
    PORTABLE_REPLAY_OBSERVATION_SCHEMA,
    PORTABLE_REPLAY_TRANSITION_SCHEMA,
    PortableReplayStep,
    ReplayMismatchError,
    portable_replay_digest,
    record_controller_exact_replay,
    record_portable_replay,
    validate_controller_exact_replay_artifact,
    validate_portable_replay_artifact,
    verify_controller_exact_replay,
)


def _start_server() -> tuple[socketserver.ThreadingTCPServer, int]:
    server = make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, int(server.server_address[1])


def _metadata(simulation: IsolatedSimulationEnv) -> RunMetadata:
    return RunMetadata.from_runtime(
        run_id="replay-run-001",
        environment_name="soc-rl-test",
        environment_version="1",
        ping=simulation.ping(),
        seed=17,
    )


def _source_step(
    simulation: IsolatedSimulationEnv,
) -> tuple[AgentObservation, dict[str, Any], SanitizedTransitionOutcome]:
    initial = simulation.observe()
    action = deepcopy(simulation.action_set().actions[0])
    transition = simulation.step(deepcopy(action))
    return initial, action, transition


def _portable_one(
    simulation: IsolatedSimulationEnv,
) -> tuple[
    dict[str, Any], AgentObservation, dict[str, Any], SanitizedTransitionOutcome
]:
    initial, action, transition = _source_step(simulation)
    artifact = record_portable_replay(
        initial,
        [
            PortableReplayStep(
                observation=initial,
                action=action,
                transition=transition,
            )
        ],
        replay_id="portable-001",
        fixture_id="CombatGod_Core",
    )
    return artifact, initial, action, transition


def _exact_one(simulation: IsolatedSimulationEnv) -> dict[str, Any]:
    simulation.observe()
    action = deepcopy(simulation.action_set().actions[0])
    return cast(
        dict[str, Any],
        record_controller_exact_replay(
            simulation,
            [action],
            replay_id="exact-001",
            fixture_id="CombatGod_Core",
            metadata=_metadata(simulation),
        ),
    )


def _walk(value: Any) -> Iterator[Any]:
    yield value
    if isinstance(value, Mapping):
        for key, child in value.items():
            yield key
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _ref(prefix: str, tag: str, ordinal: int) -> str:
    payload = hashlib.sha256(f"{tag}:{prefix}:{ordinal}".encode()).digest()[:16]
    return prefix + base64.urlsafe_b64encode(payload).decode().rstrip("=")


def _rekey_sources(
    initial: AgentObservation,
    action: Mapping[str, Any],
    transition: SanitizedTransitionOutcome,
    *,
    tag: str,
) -> tuple[AgentObservation, dict[str, Any], SanitizedTransitionOutcome]:
    """Rekey in encounter order without sorting or decoding source ref text."""

    prefixes = ("tm_", "tr_", "cmd_", "ent_")
    replacements: dict[str, str] = {}
    counts = {prefix: 0 for prefix in prefixes}

    def replace(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {key: replace(child) for key, child in value.items()}
        if isinstance(value, list):
            return [replace(child) for child in value]
        if isinstance(value, str):
            for prefix in prefixes:
                if value.startswith(prefix):
                    if value not in replacements:
                        replacements[value] = _ref(prefix, tag, counts[prefix])
                        counts[prefix] += 1
                    return replacements[value]
        return deepcopy(value)

    rekeyed_initial = owned_agent_observation(replace(dict(initial)))
    rekeyed_action = replace(dict(action))
    rekeyed_post = owned_agent_observation(replace(dict(transition.observation)))
    rekeyed_transition = SanitizedTransitionOutcome(
        observation=rekeyed_post,
        reward=transition.reward,
        reward_perspective_team_ref=replace(transition.reward_perspective_team_ref),
        reward_perspective_role=transition.reward_perspective_role,
        terminated=transition.terminated,
        truncated=transition.truncated,
        accepted=transition.accepted,
        stale_action=transition.stale_action,
        stale_reason=transition.stale_reason,
    )
    return rekeyed_initial, rekeyed_action, rekeyed_transition


def test_portable_replay_is_closed_policy_semantics_with_no_opaque_leakage() -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            artifact, _initial, _action, _transition = _portable_one(simulation)

        assert artifact["schema"] == PORTABLE_REPLAY_ARTIFACT_SCHEMA
        assert artifact["contracts"] == {
            "source_observation": "soc-agent-observation/2",
            "source_action": "soc-actions/1",
            "source_transition": "soc-sanitized-transition-outcome/3",
            "aliases": PORTABLE_REPLAY_ALIAS_SCHEMA,
            "observation": PORTABLE_REPLAY_OBSERVATION_SCHEMA,
            "action": PORTABLE_REPLAY_ACTION_SCHEMA,
            "transition": PORTABLE_REPLAY_TRANSITION_SCHEMA,
        }
        action = artifact["steps"][0]["action"]
        assert action["team_role"] == "attacker"
        assert action["troop_alias"] == "troop:0"
        assert artifact["initial"]["observation"]["teams"][0]["team_role"] == "attacker"

        forbidden_keys = {
            "battle_identifier",
            "controller_session",
            "decision_token",
            "engine_state_hash",
            "simulation_id",
            "snapshot_id",
            "state_hash",
        }
        for value in _walk(artifact):
            if isinstance(value, str):
                assert value not in forbidden_keys
                assert not value.startswith(
                    ("tm_", "tr_", "cmd_", "ent_", "dec_", "ctl_")
                )

        round_tripped = json.loads(json.dumps(artifact))
        validate_portable_replay_artifact(round_tripped)
        assert portable_replay_digest(round_tripped) == portable_replay_digest(artifact)
    finally:
        server.shutdown()
        server.server_close()


def test_portable_replay_and_digest_are_invariant_under_independent_rekeying() -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            initial, action, transition = _source_step(simulation)

        left_sources = _rekey_sources(initial, action, transition, tag="left-root")
        right_sources = _rekey_sources(initial, action, transition, tag="right-root")
        assert (
            left_sources[0]["teams"][0]["team_ref"]
            != right_sources[0]["teams"][0]["team_ref"]
        )
        assert (
            left_sources[0]["troops"][0]["troop_ref"]
            != right_sources[0]["troops"][0]["troop_ref"]
        )

        artifacts = []
        for rekeyed_initial, rekeyed_action, rekeyed_transition in (
            left_sources,
            right_sources,
        ):
            artifacts.append(
                record_portable_replay(
                    rekeyed_initial,
                    [
                        PortableReplayStep(
                            observation=rekeyed_initial,
                            action=rekeyed_action,
                            transition=rekeyed_transition,
                        )
                    ],
                    replay_id="portable-rekey",
                    fixture_id="CombatGod_Core",
                )
            )

        assert artifacts[0] == artifacts[1]
        assert portable_replay_digest(artifacts[0]) == portable_replay_digest(
            artifacts[1]
        )
    finally:
        server.shutdown()
        server.server_close()


def test_alias_assignment_follows_semantic_array_order_not_opaque_text_order() -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            initial, action, transition = _source_step(simulation)

        # The rekey helper preserves source encounter order. These generated refs
        # are deliberately irrelevant to alias order; no test or implementation
        # decodes or sorts them.
        rekeyed_initial, rekeyed_action, rekeyed_transition = _rekey_sources(
            initial, action, transition, tag="reverse-looking-root"
        )
        artifact = record_portable_replay(
            rekeyed_initial,
            [
                PortableReplayStep(
                    observation=rekeyed_initial,
                    action=rekeyed_action,
                    transition=rekeyed_transition,
                )
            ],
            replay_id="encounter-order",
            fixture_id="CombatGod_Core",
        )
        troops = artifact["initial"]["observation"]["troops"]
        commanders = artifact["initial"]["observation"]["commanders"]
        assert [entry["troop_alias"] for entry in troops] == ["troop:0", "troop:1"]
        assert [entry["commander_alias"] for entry in commanders] == [
            "commander:0",
            "commander:1",
        ]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "mutate",
    [
        lambda value: value.update(decision_token="dec_AAECAwQFBgcICQoLDA0ODw"),
        lambda value: value["steps"][0]["transition"].update(
            controller_session="ctl_" + "A" * 43
        ),
        lambda value: value["initial"].update(state_hash="0" * 64),
        lambda value: value["initial"].update(engine_state={"state_id": "owned"}),
        lambda value: value["initial"].update(snapshot_id="snapshot-owned"),
        lambda value: value["initial"].update(rng_state=[1, 2, 3]),
        lambda value: value["initial"].update(raw_rpc={"method": "battle.status"}),
        lambda value: value["initial"].update(debug={"future": 1}),
        lambda value: value["initial"].update(simulation_id="socrl-client-sim-x"),
        lambda value: value.update(fixture_id="embedded-tm_AAECAwQFBgcICQoLDA0ODw"),
        lambda value: value["initial"]["observation"]["battle"].update(
            opaque_value="embedded:tm_AAECAwQFBgcICQoLDA0ODw"
        ),
        lambda value: value["steps"][0]["action"].update(
            troop_ref="tr_AAECAwQFBgcICQoLDA0ODw"
        ),
    ],
)
def test_portable_validator_rejects_controller_hidden_and_opaque_leakage(
    mutate: Callable[[dict[str, Any]], None],
) -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            artifact, *_rest = _portable_one(simulation)
        mutate(artifact)
        with pytest.raises(
            (TypeError, ValueError), match="forbidden|controller or opaque"
        ):
            validate_portable_replay_artifact(artifact)
    finally:
        server.shutdown()
        server.server_close()


def test_portable_validator_rejects_alias_and_digest_tampering() -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            artifact, *_rest = _portable_one(simulation)

        bad_alias = deepcopy(artifact)
        bad_alias["initial"]["observation"]["troops"][0]["troop_alias"] = "troop:01"
        with pytest.raises(ValueError, match="canonical|episode alias"):
            validate_portable_replay_artifact(bad_alias)

        unknown_alias = deepcopy(artifact)
        unknown_alias["steps"][0]["action"]["troop_alias"] = "troop:99"
        with pytest.raises(ValueError, match="before its definition"):
            validate_portable_replay_artifact(unknown_alias)

        bad_digest = deepcopy(artifact)
        bad_digest["initial"]["semantic_digest"] = "0" * 64
        with pytest.raises(ValueError, match="canonical semantic payload"):
            validate_portable_replay_artifact(bad_digest)
    finally:
        server.shutdown()
        server.server_close()


def test_portable_builder_is_nominal_and_owns_its_action() -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            initial, action, transition = _source_step(simulation)
        step = PortableReplayStep(
            observation=initial,
            action=action,
            transition=transition,
        )
        action["target"] = {"x": 0, "y": 0}
        artifact = record_portable_replay(
            initial,
            [step],
            replay_id="owned-action",
            fixture_id="CombatGod_Core",
        )
        assert artifact["steps"][0]["action"]["target"] == {"x": 2, "y": 0}

        mismatched_pre = PortableReplayStep(
            observation=transition.observation,
            action=step.action,
            transition=transition,
        )
        with pytest.raises(ValueError, match="source observation does not chain"):
            record_portable_replay(
                initial,
                [mismatched_pre],
                replay_id="mismatched-pre",
                fixture_id="CombatGod_Core",
            )

        bad_steps: Any = [{"action": step.action, "transition": transition}]
        with pytest.raises(TypeError, match="PortableReplayStep"):
            record_portable_replay(
                initial,
                bad_steps,
                replay_id="no-fallback",
                fixture_id="CombatGod_Core",
            )
    finally:
        server.shutdown()
        server.server_close()


def test_portable_step_adapts_only_accepted_public_facade_transitions() -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            policy = AgentEnvironment(simulation, target_selectors={})
            initial = policy.observe()
            legal = policy.legal_actions()
            result = policy.step(legal.actions[0])
            portable_step = PortableReplayStep.from_agent_step_result(result)
            artifact = record_portable_replay(
                initial,
                [portable_step],
                replay_id="public-facade",
                fixture_id="CombatGod_Core",
            )
            assert artifact["steps"][0]["action"]["team_role"] == "attacker"
            assert result.transition is not None
            assert (
                artifact["steps"][0]["transition"]["reward"] == result.transition.reward
            )

            incomplete = AgentStepResult(
                status="incomplete_action_set",
                observation=initial,
                detail="authoritative enumeration incomplete",
            )
            with pytest.raises(ValueError, match="accepted AgentStepResult"):
                PortableReplayStep.from_agent_step_result(incomplete)
    finally:
        server.shutdown()
        server.server_close()


def test_controller_exact_replay_records_verifies_restores_and_releases_root() -> None:
    server, port = _start_server()
    try:
        with BridgeClient(port=port) as client:
            live_before = client.call("battle.status")["state_hash"]
            with IsolatedSimulationEnv.create_from_live(client) as simulation:
                root_before = simulation.state_hash()
                artifact = _exact_one(simulation)

                assert artifact["schema"] == CONTROLLER_EXACT_REPLAY_ARTIFACT_SCHEMA
                assert artifact["policy_usable"] is False
                assert artifact["rng_semantics"] == FIXED_HIDDEN_RNG_EXACT_REPLAY
                validate_controller_exact_replay_artifact(
                    json.loads(json.dumps(artifact))
                )
                assert simulation.state_hash() == root_before
                assert simulation.metrics(client)["simulation_snapshot_count"] == 0

                report = verify_controller_exact_replay(simulation, artifact)
                assert report == {
                    "schema": CONTROLLER_EXACT_REPLAY_VERIFICATION_SCHEMA,
                    "policy_usable": False,
                    "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
                    "replay_id": "exact-001",
                    "fixture_id": "CombatGod_Core",
                    "verified": True,
                    "steps_verified": 1,
                    "base_restored": True,
                }
                assert simulation.state_hash() == root_before
                assert simulation.metrics(client)["simulation_snapshot_count"] == 0
                assert client.call("battle.status")["state_hash"] == live_before
    finally:
        server.shutdown()
        server.server_close()


def test_controller_exact_mismatch_still_restores_and_releases_root() -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            artifact = _exact_one(simulation)
            root_before = simulation.state_hash()
            artifact["steps"][0]["outcome"]["reward"] = 0.125
            validate_controller_exact_replay_artifact(artifact)

            with pytest.raises(ReplayMismatchError, match=r"steps\[0\]"):
                verify_controller_exact_replay(simulation, artifact)

            assert simulation.state_hash() == root_before
            assert simulation.metrics(client)["simulation_snapshot_count"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_controller_exact_releases_root_after_base_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            simulation.observe()
            action = deepcopy(simulation.action_set().actions[0])
            root_before = simulation.state_hash()

            def interrupt(
                _simulation: IsolatedSimulationEnv, _action: dict[str, Any]
            ) -> SanitizedTransitionOutcome:
                raise KeyboardInterrupt

            monkeypatch.setattr(IsolatedSimulationEnv, "step", interrupt)
            with pytest.raises(KeyboardInterrupt):
                record_controller_exact_replay(
                    simulation,
                    [action],
                    replay_id="interrupted-exact",
                    fixture_id="CombatGod_Core",
                    metadata=_metadata(simulation),
                )

            assert simulation.state_hash() == root_before
            assert simulation.metrics(client)["simulation_snapshot_count"] == 0
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("mutate", "message"),
    [
        (lambda value: value.update(schema="old"), "unsupported controller"),
        (lambda value: value.update(policy_usable=True), "policy_usable=false"),
        (lambda value: value.update(rng_semantics="fair"), "fixed hidden RNG"),
        (lambda value: value.update(step_count=True), "step_count must be an integer"),
        (
            lambda value: value["steps"][0]["pre"].update(engine_state_hash="0" * 64),
            "does not chain",
        ),
        (
            lambda value: value["steps"][0].update(hidden_rng_state=[1, 2]),
            "unsupported fields",
        ),
    ],
)
def test_controller_exact_validator_is_closed(
    mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            artifact = _exact_one(simulation)
        mutate(artifact)
        with pytest.raises((TypeError, ValueError), match=message):
            validate_controller_exact_replay_artifact(artifact)
    finally:
        server.shutdown()
        server.server_close()


def test_controller_exact_runtime_mismatch_fails_before_allocating_root() -> None:
    server, port = _start_server()
    try:
        with (
            BridgeClient(port=port) as client,
            IsolatedSimulationEnv.create_from_live(client) as simulation,
        ):
            artifact = _exact_one(simulation)
            artifact["metadata"]["game"]["version"] = "different-build"
            validate_controller_exact_replay_artifact(artifact)

            with pytest.raises(ValueError, match="game_version"):
                verify_controller_exact_replay(simulation, artifact)
            assert simulation.metrics(client)["simulation_snapshot_count"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_controller_exact_api_refuses_attached_renderer_backend() -> None:
    server, port = _start_server()
    try:
        with BridgeClient(port=port) as client:
            attached = BattleEnv(client)
            attached.observe()
            action = attached.action_set().actions[0]
            with pytest.raises(TypeError, match="IsolatedSimulationEnv"):
                record_controller_exact_replay(
                    attached,
                    [action],
                    replay_id="bad",
                    fixture_id="bad",
                    metadata=RunMetadata.from_runtime(
                        run_id="bad",
                        environment_name="test",
                        environment_version="1",
                        ping=attached.ping(),
                    ),
                )
    finally:
        server.shutdown()
        server.server_close()


def test_legacy_ambiguous_replay_api_was_removed_without_fallbacks() -> None:
    for name in (
        "REPLAY_ARTIFACT_SCHEMA",
        "REPLAY_VERIFICATION_SCHEMA",
        "record_deterministic_replay",
        "validate_replay_artifact",
        "verify_deterministic_replay",
    ):
        assert not hasattr(replay_module, name)
        assert not hasattr(soc_rl, name)

    for name in (
        "PortableReplayStep",
        "portable_replay_digest",
        "record_portable_replay",
        "validate_portable_replay_artifact",
        "record_controller_exact_replay",
        "validate_controller_exact_replay_artifact",
        "verify_controller_exact_replay",
    ):
        assert name in soc_rl.__all__
        assert getattr(soc_rl, name) is getattr(replay_module, name)
