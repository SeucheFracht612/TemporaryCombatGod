from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict
from types import TracebackType
from typing import Any

import pytest

import soc_rl.env as env_contract
import soc_rl.stochastic as stochastic_contract
from soc_rl.agents import LEGAL_ACTION_SET_SCHEMA
from soc_rl.agents.runner import AgentEnvironment
from soc_rl.engine_state import (
    ENGINE_STATE_HANDLE_SCHEMA,
    SANITIZED_TRANSITION_SCHEMA,
    EngineState,
    FairStochasticBranchResult,
)
from soc_rl.env import IsolatedSimulationEnv
from soc_rl.fake_bridge import FakeBattle, FakeBridgeState
from soc_rl.observation import AGENT_OBSERVATION_SCHEMA, policy_view
from soc_rl.stochastic import (
    CONTROLLER_REPRODUCIBLE,
    FAIR_STOCHASTIC_BRANCH_ROLLBACK_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_SCHEMA,
    FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA,
    FAIR_STOCHASTIC_PROBE_SCHEMA,
    FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
    FAIR_STOCHASTIC_RNG_CONTROL_PROFILE,
    FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA,
    FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
    FAIR_STOCHASTIC_SESSION_RELEASE_SCHEMA,
    FAIR_STOCHASTIC_SESSION_SCHEMA,
    FAIR_STOCHASTIC_SETTLING_PROFILE,
    INDEPENDENT_CONTINUATION_SAMPLES,
    MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION,
    SEALED_COMPETITIVE,
    STOCHASTIC_CONTINUATION_OBSERVATION_SCHEMA,
    STOCHASTIC_CONTINUATION_SCHEMA,
    FairStochasticProbeResult,
    FairStochasticQualificationAuthorization,
    FairStochasticRuntimeIdentity,
    FairStochasticSession,
    StochasticCleanupError,
    canonical_fair_stochastic_authorization_reference_sha256,
    canonical_fair_stochastic_runtime_identity_sha256,
    fair_stochastic_runtime_identity,
    new_fair_stochastic_session_creation_token,
    new_fair_stochastic_session_id,
    validate_fair_stochastic_runtime_preflight_request,
    validate_fair_stochastic_session_open_request,
    validate_fair_stochastic_session_release_request,
)

_EVIDENCE_DIGEST = "e" * 64
_MANIFEST_DIGEST = "d" * 64
_HOSTILE_PEER_SECRET = "peer-only-hidden-rng-cursor-9f4f67dd"
_FIXTURE_OBSERVATION = deepcopy(dict(policy_view(FakeBattle().observe())))
_ATTACKER_TEAM = next(
    team for team in _FIXTURE_OBSERVATION["teams"] if team["role"] == "attacker"
)
_ATTACKER_TROOP = next(
    troop
    for troop in _FIXTURE_OBSERVATION["troops"]
    if troop["team_ref"] == _ATTACKER_TEAM["team_ref"]
)


def _action() -> dict[str, Any]:
    return {
        "type": "wait",
        "troop_ref": _ATTACKER_TROOP["troop_ref"],
        "team_ref": _ATTACKER_TEAM["team_ref"],
    }


def _runtime_wire() -> dict[str, Any]:
    return {
        "schema": "soc-fair-stochastic-runtime/1",
        "game_version": "qualified-game/1",
        "unity_version": "qualified-unity/1",
        "runtime_platform": "qualified-test",
        "content_profile": "Releasable",
        "bridge_name": "ScriptedQualifiedBridge",
        "bridge_version": "1",
        "adapter": "scripted-qualified",
        "simulation_backend": "scripted-isolated",
        "game_bound": True,
        "qualification_fixture": False,
        "real_game": True,
        "callsite_manifest_sha256": _MANIFEST_DIGEST,
        "bridge_binary_sha256": "1" * 64,
        "bridge_module_mvid": "11111111-1111-1111-1111-111111111111",
        "game_files_manifest_sha256": "2" * 64,
        "mod_harmony_topology_sha256": "3" * 64,
        "native_runtime_manifest_sha256": "4" * 64,
        "content_addon_manifest_sha256": "5" * 64,
        "prf_contract_schema": FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA,
        "prf_contract_sha256": "6" * 64,
        "rng_control_profile": FAIR_STOCHASTIC_RNG_CONTROL_PROFILE,
        "rng_control_profile_sha256": "7" * 64,
        "engine_state_schema": ENGINE_STATE_HANDLE_SCHEMA,
        "engine_state_contract_sha256": "8" * 64,
        "observation_schema": AGENT_OBSERVATION_SCHEMA,
        "observation_contract_sha256": "9" * 64,
        "legal_action_schema": LEGAL_ACTION_SET_SCHEMA,
        "legal_action_contract_sha256": "a" * 64,
        "sanitized_transition_schema": SANITIZED_TRANSITION_SCHEMA,
        "sanitized_transition_contract_sha256": "b" * 64,
        "settling_profile": FAIR_STOCHASTIC_SETTLING_PROFILE,
        "settling_contract_sha256": "c" * 64,
        "runtime_topology_sha256": "f" * 64,
    }


def _limits() -> dict[str, object]:
    return dict(stochastic_contract._SESSION_LIMITS)


def _descriptor(
    request: Mapping[str, Any],
    *,
    session_index: int = 0,
) -> dict[str, Any]:
    mode = request["sampling_mode"]
    authorization_digest = canonical_fair_stochastic_authorization_reference_sha256(
        request["authorization"]
    )
    preflight = request["preflight"]
    return {
        "schema": FAIR_STOCHASTIC_SESSION_SCHEMA,
        "simulation_id": request["simulation_id"],
        "session_id": request["session_id"],
        "lineage_id": f"scripted-qualified-lineage-{session_index}",
        "session_index": session_index,
        "sampling_mode": mode,
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "live_hidden_rng_independent": True,
        "external_authorization_bound": True,
        "authorization_reference_sha256": authorization_digest,
        "runtime_identity_sha256": preflight["runtime_identity_sha256"],
        "runtime_binding_epoch": preflight["runtime_binding_epoch"],
        "preflight_id": preflight["preflight_id"],
        "root_state_binding_sha256": preflight["root_state_binding_sha256"],
        "runtime": _runtime_wire(),
        "root_state_copied": True,
        "root_key_semantics": "session_lineage",
        "opaque": True,
        "policy_visible": False,
        "limits": _limits(),
    }


class ExactRegistry:
    def __init__(self, *, allow: bool = True, explode: bool = False) -> None:
        self.allow = allow
        self.explode = explode
        self.calls: list[tuple[FairStochasticRuntimeIdentity, str]] = []

    def authorize_fair_stochastic(
        self,
        runtime: FairStochasticRuntimeIdentity,
        *,
        sampling_mode: str,
    ) -> FairStochasticQualificationAuthorization | None:
        # The narrow signature is itself an assertion that no descriptor, handle,
        # root state, session ID or seed crossed the registry boundary.
        assert isinstance(runtime, FairStochasticRuntimeIdentity)
        self.calls.append((runtime, sampling_mode))
        if self.explode:
            raise RuntimeError("registry failure")
        if not self.allow:
            return None
        if not runtime.real_game:
            return None
        return FairStochasticQualificationAuthorization(
            runtime=runtime,
            sampling_mode=sampling_mode,  # type: ignore[arg-type]
            qualification_evidence_sha256=_EVIDENCE_DIGEST,
        )


class ScriptedQualifiedClient:
    """Fake lifecycle plus a deliberately scripted qualified open transport."""

    def __init__(
        self,
        *,
        open_behavior: str = "success",
        release_behavior: str = "success",
        branch_behavior: str = "unsupported",
        continuation_observe_behavior: str = "unsupported",
    ) -> None:
        self.inner = FakeBridgeState()
        self.open_behavior = open_behavior
        self.release_behavior = release_behavior
        self.branch_behavior = branch_behavior
        self.continuation_observe_behavior = continuation_observe_behavior
        self.private_calls = 0
        self.preflight_calls = 0
        self.release_calls = 0
        self.seed_references: list[list[int] | None] = []
        self.safe_log: list[dict[str, Any]] = []
        self.opened_sessions: dict[str, str] = {}
        self.issued_sessions: dict[str, str] = {}
        self.session_lineages: dict[str, str] = {}
        self.authorization_digests: dict[str, str] = {}
        self.active_continuations: dict[str, set[str]] = {}

    def call(self, method: str, params: dict[str, Any]) -> Any:
        return self.inner.call(method, params)

    def _release(self, params: Mapping[str, Any]) -> Any:
        self.release_calls += 1
        validate_fair_stochastic_session_release_request(params)
        if self.release_behavior == "raise_once":
            self.release_behavior = "success"
            raise RuntimeError("injected session cleanup failure")
        session_id = params["session_id"]
        token = params["session_creation_token"]
        existing_token = self.issued_sessions.get(session_id)
        if existing_token is not None and existing_token != token:
            raise ValueError("session ownership capability mismatch")
        self.issued_sessions.setdefault(session_id, token)
        was_active = self.opened_sessions.get(session_id) == token
        if was_active:
            self.opened_sessions.pop(session_id, None)
        released_continuations = len(self.active_continuations.pop(session_id, set()))
        response = {
            "schema": FAIR_STOCHASTIC_SESSION_RELEASE_SCHEMA,
            "simulation_id": params["simulation_id"],
            "session_id": session_id,
            "request_id": params["request_id"],
            "runtime_identity_sha256": params["runtime_identity_sha256"],
            "runtime_binding_epoch": params["runtime_binding_epoch"],
            "released": True,
            "released_continuation_count": released_continuations,
            "already_absent": not was_active,
        }
        if self.release_behavior == "malformed_once":
            self.release_behavior = "success"
            response["request_id"] = "wrong-request"
        return response

    def _branch(self, params: Mapping[str, Any]) -> Any:
        if self.branch_behavior == "hostile_success":
            return {
                "schema": _HOSTILE_PEER_SECRET,
                "rngState": _HOSTILE_PEER_SECRET,
            }
        if self.branch_behavior != "valid_nonterminal":
            raise AssertionError("unexpected fair stochastic branch call")

        session_id = params["session_id"]
        continuation_id = "scripted-continuation-1"
        self.active_continuations.setdefault(session_id, set()).add(
            continuation_id
        )
        observation = deepcopy(_FIXTURE_OBSERVATION)
        transition = {
            "schema": SANITIZED_TRANSITION_SCHEMA,
            "observation": observation,
            "reward": 0.0,
            "reward_perspective_team_ref": _ATTACKER_TEAM["team_ref"],
            "reward_perspective_role": "attacker",
            "terminated": False,
            "truncated": False,
            "accepted": True,
            "stale_action": False,
            "stale_reason": None,
        }
        continuation = {
            "schema": STOCHASTIC_CONTINUATION_SCHEMA,
            "simulation_id": params["simulation_id"],
            "session_id": session_id,
            "lineage_id": self.session_lineages[session_id],
            "continuation_id": continuation_id,
            "parent_continuation_id": None,
            "depth": 1,
            "action_index": 0,
            "sample_index": 0,
            "opaque": True,
            "policy_visible": False,
        }
        return {
            "schema": FAIR_STOCHASTIC_BRANCH_SCHEMA,
            "simulation_id": params["simulation_id"],
            "session_id": session_id,
            "request_id": params["request_id"],
            "runtime_identity_sha256": params["runtime_identity_sha256"],
            "runtime_binding_epoch": params["runtime_binding_epoch"],
            "sampling_mode": params["sampling_mode"],
            "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
            "live_hidden_rng_independent": True,
            "external_authorization_bound": True,
            "authorization_reference_sha256": self.authorization_digests[
                session_id
            ],
            "samples_per_action": 1,
            "active_continuations_in_session": 1,
            "active_continuations_in_simulation": 1,
            "branches": [
                {
                    "action": deepcopy(params["actions"][0]),
                    "outcomes": [
                        {"transition": transition, "continuation": continuation}
                    ],
                }
            ],
        }

    def _rollback_branch(self, params: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "schema": FAIR_STOCHASTIC_BRANCH_ROLLBACK_SCHEMA,
            "simulation_id": params["simulation_id"],
            "session_id": params["session_id"],
            "request_id": params["request_id"],
            "runtime_identity_sha256": params["runtime_identity_sha256"],
            "runtime_binding_epoch": params["runtime_binding_epoch"],
            "rolled_back": True,
            "released_continuation_count": 0,
            "already_absent": False,
        }

    def _observe_continuation(self, params: Mapping[str, Any]) -> Any:
        if self.continuation_observe_behavior != "hostile_success":
            raise AssertionError("unexpected continuation observation call")
        assert params["continuation_id"] in self.active_continuations.get(
            params["session_id"], set()
        )
        return {
            "schema": STOCHASTIC_CONTINUATION_OBSERVATION_SCHEMA,
            "simulation_id": params["simulation_id"],
            "session_id": params["session_id"],
            "continuation_id": params["continuation_id"],
            "runtime_identity_sha256": params["runtime_identity_sha256"],
            "runtime_binding_epoch": params["runtime_binding_epoch"],
            # The hostile value deliberately uses an otherwise allowed field.
            "observation": _HOSTILE_PEER_SECRET,
        }

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        if method == "battle.sim.fair_stochastic_branch":
            assert sensitive_fields == frozenset(
                {
                    "session_creation_token",
                    "request_creation_token",
                    "sample_set_id",
                }
            )
            return self._branch(params)
        if method == "battle.sim.fair_stochastic_branch_rollback":
            assert sensitive_fields == frozenset(
                {"session_creation_token", "request_creation_token"}
            )
            return self._rollback_branch(params)
        if method == "battle.sim.fair_stochastic_continuation_observe":
            assert sensitive_fields == frozenset({"session_creation_token"})
            return self._observe_continuation(params)
        if method == "battle.sim.fair_stochastic_runtime_preflight":
            assert sensitive_fields == frozenset({"root_state_id"})
            validate_fair_stochastic_runtime_preflight_request(params)
            self.preflight_calls += 1
            runtime = fair_stochastic_runtime_identity(_runtime_wire())
            return {
                "schema": FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA,
                "simulation_id": params["simulation_id"],
                "preflight_id": params["preflight_id"],
                "root_state_binding_sha256": "c" * 64,
                "runtime_binding_epoch": "scripted-runtime-epoch-1",
                "runtime": _runtime_wire(),
                "runtime_identity_sha256": (
                    canonical_fair_stochastic_runtime_identity_sha256(runtime)
                ),
                "production_backend_available": True,
                "qualification_claimed": False,
                "recheck_policy": "every_session_rpc",
            }
        if method == "battle.sim.fair_stochastic_session_release":
            assert sensitive_fields == frozenset({"session_creation_token"})
            return self._release(params)
        assert method == "battle.sim.fair_stochastic_session_open"
        assert sensitive_fields == frozenset(
            {"controller_seed", "session_creation_token", "root_state_id"}
        )
        validate_fair_stochastic_session_open_request(params)
        self.private_calls += 1
        seed = params["controller_seed"]
        assert seed is None or type(seed) is list
        self.seed_references.append(seed)
        self.safe_log.append(
            {"method": method, "sampling_mode": params["sampling_mode"]}
        )
        session_id = params["session_id"]
        token = params["session_creation_token"]
        assert session_id not in self.issued_sessions
        self.issued_sessions[session_id] = token
        self.opened_sessions[session_id] = token

        if self.open_behavior in {"transport_error", "serialization_error"}:
            marker = "" if seed is None else bytes(seed).decode("ascii")
            raise RuntimeError(f"malicious transport echoed {marker}")

        descriptor = _descriptor(
            params, session_index=len(self.issued_sessions) - 1
        )
        self.session_lineages[session_id] = descriptor["lineage_id"]
        self.authorization_digests[session_id] = descriptor[
            "authorization_reference_sha256"
        ]
        response = {
            "schema": FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
            "opened": True,
            "simulation_id": params["simulation_id"],
            "session_id": session_id,
            "session": descriptor,
        }
        if self.open_behavior == "malformed_response":
            response["controller_seed"] = (
                None if seed is None else bytes(seed).decode("ascii")
            )
        elif self.open_behavior == "hostile_success":
            # A blacklist cannot protect this allowed semantic key.
            response["schema"] = _HOSTILE_PEER_SECRET
        return response


class ExplodingAdoptionEnv(IsolatedSimulationEnv):
    def _adopt_fair_stochastic_session(
        self, session_id: str, session: FairStochasticSession
    ) -> None:
        super()._adopt_fair_stochastic_session(session_id, session)
        raise MemoryError("injected failure after local session-map insertion")


def _env_and_root(
    client: ScriptedQualifiedClient | FakeBridgeState,
    *,
    env_type: type[IsolatedSimulationEnv] = IsolatedSimulationEnv,
) -> tuple[IsolatedSimulationEnv, EngineState]:
    env = env_type.create_from_live(client)  # type: ignore[arg-type]
    return env, env.snapshot()


def _assert_hostile_peer_secret_unreachable(error: BaseException) -> None:
    """Inspect the exception graph and every retained traceback local."""

    pending: list[Any] = [error]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        identity = id(value)
        if identity in seen:
            continue
        seen.add(identity)

        assert _HOSTILE_PEER_SECRET not in repr(value)
        if isinstance(value, str):
            assert _HOSTILE_PEER_SECRET not in value
        elif isinstance(value, BaseException):
            pending.extend(value.args)
            pending.extend(vars(value).values())
            pending.extend((value.__cause__, value.__context__, value.__traceback__))
        elif isinstance(value, TracebackType):
            pending.append(value.tb_next)
            pending.extend(value.tb_frame.f_locals.values())
        elif isinstance(value, Mapping):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (list, tuple, set, frozenset)):
            pending.extend(value)


def test_hostile_successful_open_is_parsed_inside_redacted_boundary() -> None:
    client = ScriptedQualifiedClient(open_behavior="hostile_success")
    env, root = _env_and_root(client)

    with pytest.raises(RuntimeError, match="details redacted") as caught:
        env.open_fair_stochastic_session(
            root, qualification_registry=ExactRegistry()
        )

    _assert_hostile_peer_secret_unreachable(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert client.release_calls == 1
    assert not client.opened_sessions
    assert not env._stochastic_sessions

    root.release()
    env.destroy()


def test_hostile_successful_branch_is_parsed_inside_redacted_boundary() -> None:
    client = ScriptedQualifiedClient(branch_behavior="hostile_success")
    env, root = _env_and_root(client)
    session = env.open_fair_stochastic_session(
        root, qualification_registry=ExactRegistry()
    )

    with pytest.raises(RuntimeError, match="details redacted") as caught:
        session.fair_branch([_action()])

    _assert_hostile_peer_secret_unreachable(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert not session._active

    session.release()
    root.release()
    env.destroy()


def test_hostile_successful_continuation_is_parsed_inside_redacted_boundary() -> None:
    client = ScriptedQualifiedClient(
        branch_behavior="valid_nonterminal",
        continuation_observe_behavior="hostile_success",
    )
    env, root = _env_and_root(client)
    session = env.open_fair_stochastic_session(
        root, qualification_registry=ExactRegistry()
    )
    branch = session.fair_branch([_action()])
    continuation = branch.continuations[0][0]
    assert continuation is not None

    with pytest.raises(RuntimeError, match="details redacted") as caught:
        continuation.observe()

    _assert_hostile_peer_secret_unreachable(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert len(session._active) == 1

    session.release()
    root.release()
    env.destroy()


def test_fair_stochastic_controller_path_does_not_widen_agent_environment() -> None:
    for forbidden in (
        "snapshot",
        "restore",
        "clone",
        "fork",
        "state_hash",
        "open_fair_stochastic_session",
        "probe_fair_stochastic",
        "fair_stochastic_branch",
    ):
        assert not hasattr(AgentEnvironment, forbidden)


def test_external_registry_receives_only_typed_exact_runtime_inputs() -> None:
    client = ScriptedQualifiedClient()
    env, root = _env_and_root(client)
    registry = ExactRegistry()
    session = env.open_fair_stochastic_session(
        root, qualification_registry=registry
    )

    assert len(registry.calls) == 1
    runtime, mode = registry.calls[0]
    assert isinstance(runtime, FairStochasticRuntimeIdentity)
    assert mode == SEALED_COMPETITIVE
    registry_wire = asdict(runtime)
    assert not any(
        token in key
        for key in registry_wire
        for token in ("session_id", "root_state", "controller_seed")
    )
    assert "scripted-qualified-lineage" not in repr(registry.calls)
    assert session.sampling_mode == SEALED_COMPETITIVE
    assert "session" not in client.safe_log[0]
    assert "root" not in client.safe_log[0]
    assert "seed" not in repr(client.safe_log).lower()

    session.release()
    root.release()
    env.destroy()


def test_simulate_is_the_owned_fair_session_entrypoint() -> None:
    client = ScriptedQualifiedClient()
    env, root = _env_and_root(client)
    registry = ExactRegistry()

    with env.simulate(root, qualification_registry=registry) as session:
        assert isinstance(session, FairStochasticSession)
        assert session.sampling_mode == SEALED_COMPETITIVE
        assert len(registry.calls) == 1

    assert session.released is True
    root.release()
    env.destroy()


def test_session_is_bound_to_one_copied_root_and_survives_root_release() -> None:
    client = ScriptedQualifiedClient()
    env, first_root = _env_and_root(client)
    second_root = env.snapshot()
    session = env.open_fair_stochastic_session(
        first_root, qualification_registry=ExactRegistry()
    )

    assert first_root.release() is True
    assert session.released is False
    before_private = client.private_calls
    with pytest.raises(TypeError, match="array"):
        # No root EngineState is accepted after session open.
        session.fair_branch(second_root)  # type: ignore[arg-type]
    assert client.private_calls == before_private
    rendered = repr(session)
    assert first_root.state_hash not in rendered
    assert second_root.state_hash not in rendered

    second_root.release()
    session.release()
    env.destroy()


def test_released_and_cross_environment_roots_fail_before_open_rpc() -> None:
    first_client = ScriptedQualifiedClient()
    first_env, released_root = _env_and_root(first_client)
    released_root.release()
    with pytest.raises(RuntimeError, match="already been released"):
        first_env.open_fair_stochastic_session(
            released_root, qualification_registry=ExactRegistry()
        )
    assert first_client.private_calls == 0

    second_client = ScriptedQualifiedClient()
    second_env, second_root = _env_and_root(second_client)
    with pytest.raises(ValueError, match="different isolated simulation"):
        first_env.open_fair_stochastic_session(
            second_root, qualification_registry=ExactRegistry()
        )
    assert first_client.private_calls == 0

    second_root.release()
    first_env.destroy()
    second_env.destroy()


@pytest.mark.parametrize(
    ("bad_registry", "mode", "seed", "error"),
    (
        (object(), SEALED_COMPETITIVE, None, TypeError),
        (ExactRegistry(), "future_mode", None, ValueError),
        (ExactRegistry(), CONTROLLER_REPRODUCIBLE, b"short", ValueError),
        (ExactRegistry(), CONTROLLER_REPRODUCIBLE, None, TypeError),
    ),
)
def test_open_arguments_validate_before_caller_id_and_rpc(
    monkeypatch: pytest.MonkeyPatch,
    bad_registry: object,
    mode: str,
    seed: bytes | None,
    error: type[BaseException],
) -> None:
    client = ScriptedQualifiedClient()
    env, root = _env_and_root(client)

    def forbidden_id() -> str:
        raise AssertionError("caller session ID allocated before local validation")

    monkeypatch.setattr(env_contract, "new_fair_stochastic_session_id", forbidden_id)
    with pytest.raises(error):
        env.open_fair_stochastic_session(
            root,
            qualification_registry=bad_registry,  # type: ignore[arg-type]
            sampling_mode=mode,  # type: ignore[arg-type]
            controller_seed=seed,
        )
    assert client.private_calls == 0
    root.release()
    env.destroy()


def test_session_limit_fails_before_caller_id_and_open_rpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = ScriptedQualifiedClient()
    env, root = _env_and_root(client)
    sessions = [
        env.open_fair_stochastic_session(
            root, qualification_registry=ExactRegistry()
        )
        for _ in range(MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION)
    ]
    assert client.private_calls == MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION

    def forbidden_id() -> str:
        raise AssertionError("caller session ID allocated after local limit")

    monkeypatch.setattr(env_contract, "new_fair_stochastic_session_id", forbidden_id)
    with pytest.raises(RuntimeError, match="session limit reached"):
        env.open_fair_stochastic_session(
            root, qualification_registry=ExactRegistry()
        )
    assert client.private_calls == MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION

    for session in sessions:
        session.release()
    root.release()
    env.destroy()


def test_controller_seed_copies_are_scrubbed_without_mutating_caller_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = ScriptedQualifiedClient()
    env, root = _env_and_root(client)
    caller_seed = bytearray(b"controller-private-seed-material!!"[:32])
    original = bytes(caller_seed)
    scrubbed_references: list[tuple[bytearray | None, list[int] | None]] = []
    real_scrub = env_contract._scrub_stochastic_seed_copies

    def capture_scrub(
        seed_buffer: bytearray | None, seed_wire: list[int] | None
    ) -> None:
        scrubbed_references.append((seed_buffer, seed_wire))
        real_scrub(seed_buffer, seed_wire)

    monkeypatch.setattr(
        env_contract, "_scrub_stochastic_seed_copies", capture_scrub
    )
    session = env.open_fair_stochastic_session(
        root,
        qualification_registry=ExactRegistry(),
        sampling_mode=CONTROLLER_REPRODUCIBLE,
        controller_seed=caller_seed,
    )

    assert bytes(caller_seed) == original
    assert client.seed_references == [[0] * 32]
    assert scrubbed_references
    assert all(
        seed_buffer == bytearray(32) and seed_wire == [0] * 32
        for seed_buffer, seed_wire in scrubbed_references
    )
    assert original.decode("ascii") not in repr(session)
    assert original.decode("ascii") not in repr(client.safe_log)
    assert not hasattr(session, "_controller_seed")

    session.release()
    root.release()
    env.destroy()


@pytest.mark.parametrize(
    "behavior", ("serialization_error", "transport_error", "malformed_response")
)
def test_private_open_failures_scrub_seed_redact_exception_and_cleanup_known_id(
    behavior: str,
) -> None:
    client = ScriptedQualifiedClient(open_behavior=behavior)
    env, root = _env_and_root(client)
    secret = b"do-not-leak-controller-seed-1234"[:32]
    with pytest.raises(Exception) as caught:
        env.open_fair_stochastic_session(
            root,
            qualification_registry=ExactRegistry(),
            sampling_mode=CONTROLLER_REPRODUCIBLE,
            controller_seed=secret,
        )

    assert client.seed_references == [[0] * 32]
    assert client.release_calls == 1
    assert not client.opened_sessions
    rendered = f"{caught.value!r} {caught.value}"
    assert secret.decode("ascii") not in rendered
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert not env._stochastic_authorizations
    assert not env._stochastic_sessions

    root.release()
    env.destroy()


def test_validator_registry_and_adoption_failures_scrub_and_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = b"validator-registry-adopt-secret!!"[:32]

    # Request-validator failure happens before mutation but still scrubs both
    # controller copies in the outermost finally.
    validator_client = ScriptedQualifiedClient()
    validator_env, validator_root = _env_and_root(validator_client)
    captured_wire: list[int] | None = None

    def explode_validator(request: Mapping[str, Any]) -> None:
        nonlocal captured_wire
        captured_wire = request["controller_seed"]
        raise ValueError("injected request validator failure")

    monkeypatch.setattr(
        env_contract,
        "validate_fair_stochastic_session_open_request",
        explode_validator,
    )
    with pytest.raises(ValueError, match="validator failure"):
        validator_env.open_fair_stochastic_session(
            validator_root,
            qualification_registry=ExactRegistry(),
            sampling_mode=CONTROLLER_REPRODUCIBLE,
            controller_seed=secret,
        )
    assert captured_wire == [0] * 32
    assert validator_client.private_calls == 0
    validator_root.release()
    validator_env.destroy()
    monkeypatch.undo()

    registry_client = ScriptedQualifiedClient()
    registry_env, registry_root = _env_and_root(registry_client)
    with pytest.raises(RuntimeError, match="registry failure"):
        registry_env.open_fair_stochastic_session(
            registry_root,
            qualification_registry=ExactRegistry(explode=True),
            sampling_mode=CONTROLLER_REPRODUCIBLE,
            controller_seed=secret,
        )
    assert registry_client.seed_references == []
    assert registry_client.release_calls == 0
    assert not registry_env._stochastic_authorizations
    assert not registry_env._stochastic_sessions
    registry_root.release()
    registry_env.destroy()

    adoption_client = ScriptedQualifiedClient()
    adoption_env, adoption_root = _env_and_root(
        adoption_client, env_type=ExplodingAdoptionEnv
    )
    with pytest.raises(MemoryError, match="session-map insertion"):
        adoption_env.open_fair_stochastic_session(
            adoption_root,
            qualification_registry=ExactRegistry(),
            sampling_mode=CONTROLLER_REPRODUCIBLE,
            controller_seed=secret,
        )
    assert adoption_client.seed_references == [[0] * 32]
    assert adoption_client.release_calls == 1
    assert not adoption_client.opened_sessions
    assert not adoption_env._stochastic_authorizations
    assert not adoption_env._stochastic_sessions
    adoption_root.release()
    adoption_env.destroy()


def test_lost_ack_plus_cleanup_failure_exposes_redacted_retryable_pending_owner() -> None:
    client = ScriptedQualifiedClient(
        open_behavior="transport_error", release_behavior="raise_once"
    )
    env, root = _env_and_root(client)
    secret = b"lost-ack-seed-must-stay-private!"[:32]

    with pytest.raises(BaseExceptionGroup) as caught:
        env.open_fair_stochastic_session(
            root,
            qualification_registry=ExactRegistry(),
            sampling_mode=CONTROLLER_REPRODUCIBLE,
            controller_seed=secret,
        )

    assert client.seed_references == [[0] * 32]
    cleanup = next(
        item
        for item in caught.value.exceptions
        if isinstance(item, StochasticCleanupError)
    )
    rendered = f"{caught.value!r} {cleanup!r} {cleanup.resource!r}"
    assert secret.decode("ascii") not in rendered
    assert not any(session_id in rendered for session_id in client.issued_sessions)
    assert cleanup.retry_cleanup() is True
    assert not client.opened_sessions
    assert client.release_calls == 2

    root.release()
    env.destroy()


def test_registry_denial_happens_after_preflight_before_any_mutating_identity() -> None:
    client = ScriptedQualifiedClient()
    env, root = _env_and_root(client)
    registry = ExactRegistry(allow=False)
    with pytest.raises(PermissionError, match="not authorized"):
        env.open_fair_stochastic_session(root, qualification_registry=registry)
    assert len(registry.calls) == 1
    assert client.preflight_calls == 1
    assert client.private_calls == 0
    assert client.release_calls == 0
    assert not client.issued_sessions
    assert not client.opened_sessions
    assert not env._stochastic_authorizations
    assert not env._stochastic_sessions
    root.release()
    env.destroy()


def test_session_map_is_removed_only_after_validated_release_ack() -> None:
    client = ScriptedQualifiedClient(release_behavior="malformed_once")
    env, root = _env_and_root(client)
    session = env.open_fair_stochastic_session(
        root, qualification_registry=ExactRegistry()
    )
    assert len(env._stochastic_sessions) == 1

    with pytest.raises(StochasticCleanupError) as caught:
        session.release()
    assert len(env._stochastic_sessions) == 1
    assert session.released is False
    assert caught.value.retry_cleanup() is True
    assert not env._stochastic_sessions
    assert session.released is True

    root.release()
    env.destroy()


class CountingFakeBridge(FakeBridgeState):
    def __init__(self) -> None:
        super().__init__()
        self.stochastic_release_calls = 0
        self.private_seed_references: list[list[int] | None] = []

    def call(self, method: str, params: dict[str, Any]) -> Any:
        if method == "battle.sim.fair_stochastic_session_release":
            self.stochastic_release_calls += 1
        return super().call(method, params)

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        seed = params.get("controller_seed")
        self.private_seed_references.append(seed)
        return super().call_private(
            method, params, sensitive_fields=sensitive_fields
        )


def test_fake_open_is_always_unqualified_and_probe_cannot_be_production() -> None:
    fake = CountingFakeBridge()
    env, root = _env_and_root(fake)
    caller_seed = bytearray(b"fake-probe-and-open-seed-value!!"[:32])
    original = bytes(caller_seed)
    registry = ExactRegistry()

    with pytest.raises(PermissionError, match="not authorized"):
        env.open_fair_stochastic_session(
            root,
            qualification_registry=registry,
            sampling_mode=CONTROLLER_REPRODUCIBLE,
            controller_seed=caller_seed,
        )
    assert len(registry.calls) == 1
    assert fake.stochastic_release_calls == 0
    assert fake.private_seed_references[-1] is None
    assert bytes(caller_seed) == original
    assert not env._stochastic_sessions

    probe = env.probe_fair_stochastic(
        root,
        [_action()],
        controller_seed=caller_seed,
    )
    assert isinstance(probe, FairStochasticProbeResult)
    assert not isinstance(probe, FairStochasticBranchResult)
    assert probe.schema == FAIR_STOCHASTIC_PROBE_SCHEMA
    assert probe.complete is False
    assert probe.failure_code == "unsupported_runtime"
    assert probe.real_game_qualified is False
    assert probe.competitive_usable is False
    assert fake.private_seed_references[-1] == [0] * 32
    assert bytes(caller_seed) == original

    capabilities = fake.call("capabilities", {})
    assert capabilities["battle_sim_fair_stochastic_session_open"] is False
    assert capabilities["battle_sim_fair_stochastic_session_open_implemented"] is True
    assert capabilities["battle_sim_fair_stochastic_session_release_implemented"] is True
    assert capabilities["battle_sim_fair_stochastic_branch"] is False
    assert capabilities["battle_sim_fair_stochastic_branch_implemented"] is False
    assert capabilities["battle_sim_fair_stochastic_runtime_preflight_implemented"] is True
    assert capabilities["battle_sim_fair_stochastic_probe_implemented"] is True
    assert capabilities["fair_stochastic_probe_qualified"] is False
    assert capabilities["competitive_search_ready"] is False

    root.release()
    env.destroy()


def test_fake_session_ids_are_owner_bound_idempotent_tombstones_without_aba() -> None:
    fake = FakeBridgeState()
    first_env, first_root = _env_and_root(fake)
    second_env = IsolatedSimulationEnv.create_from_live(fake)

    # A cleanup can arrive after an Open request was lost before reaching the
    # server. The known caller ID itself establishes the owner-bound tombstone.
    lost_request_id = new_fair_stochastic_session_id()
    lost_creation_token = new_fair_stochastic_session_creation_token()
    lost_cleanup = {
        "schema": "soc-fair-stochastic-session-release-request/1",
        "simulation_id": first_env.simulation_id,
        "session_id": lost_request_id,
        "session_creation_token": lost_creation_token,
        "request_id": "release-lost-open",
        "runtime_identity_sha256": "0" * 64,
        "runtime_binding_epoch": "fake-runtime-epoch-1",
    }
    absent = fake.call(
        "battle.sim.fair_stochastic_session_release", lost_cleanup
    )
    assert absent["already_absent"] is True
    assert (
        fake._issued_stochastic_session_owners[lost_request_id]
        == (first_env.simulation_id, lost_cleanup["session_creation_token"])
    )
    stolen_cleanup = deepcopy(lost_cleanup)
    stolen_cleanup["simulation_id"] = second_env.simulation_id
    with pytest.raises(ValueError, match="ownership capability mismatch"):
        fake.call("battle.sim.fair_stochastic_session_release", stolen_cleanup)

    session_id = new_fair_stochastic_session_id()
    session_creation_token = new_fair_stochastic_session_creation_token()
    runtime_wire = fake._fair_stochastic_runtime()
    runtime_digest = canonical_fair_stochastic_runtime_identity_sha256(
        fair_stochastic_runtime_identity(runtime_wire)
    )

    def open_request(seed: list[int]) -> dict[str, Any]:
        return {
            "schema": FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
            "simulation_id": first_env.simulation_id,
            "session_id": session_id,
            "session_creation_token": session_creation_token,
            "root_state_id": first_root._bridge_state_id,
            "preflight": {
                "schema": "soc-fair-stochastic-runtime-preflight-reference/1",
                "preflight_id": "socrl-fair-preflight-" + "1" * 32,
                "root_state_binding_sha256": first_root.state_hash,
                "runtime_identity_sha256": runtime_digest,
                "runtime_binding_epoch": "fake-runtime-epoch-1",
                "recheck_policy": "every_session_rpc",
            },
            "authorization": {
                "schema": "soc-fair-stochastic-qualification-authorization-reference/1",
                "profile": FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
                "authority": "external_operator_registry",
                "sampling_mode": CONTROLLER_REPRODUCIBLE,
                "runtime_identity_sha256": runtime_digest,
                "qualification_evidence_sha256": "e" * 64,
                "operator_authorized": True,
                "bridge_operator_allowlist_required": True,
            },
            "sampling_mode": CONTROLLER_REPRODUCIBLE,
            "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
            "controller_seed": seed,
        }

    first_seed = list(range(32))
    first = fake.call_private(
        "battle.sim.fair_stochastic_session_open",
        open_request(first_seed),
        sensitive_fields=frozenset(
            {"controller_seed", "session_creation_token", "root_state_id"}
        ),
    )
    assert first["opened"] is False
    assert first["reason"] == "backend_unqualified"
    assert first_seed == [0] * 32

    wrong_token_release = {
        "schema": "soc-fair-stochastic-session-release-request/1",
        "simulation_id": first_env.simulation_id,
        "session_id": session_id,
        "session_creation_token": new_fair_stochastic_session_creation_token(),
        "request_id": "wrong-token-release",
        "runtime_identity_sha256": runtime_digest,
        "runtime_binding_epoch": "fake-runtime-epoch-1",
    }
    with pytest.raises(ValueError, match="ownership capability mismatch"):
        fake.call(
            "battle.sim.fair_stochastic_session_release", wrong_token_release
        )
    assert fake._issued_stochastic_session_owners[session_id] == (
        first_env.simulation_id,
        session_creation_token,
    )

    release = {
        "schema": "soc-fair-stochastic-session-release-request/1",
        "simulation_id": first_env.simulation_id,
        "session_id": session_id,
        "session_creation_token": session_creation_token,
        "request_id": "release-1",
        "runtime_identity_sha256": runtime_digest,
        "runtime_binding_epoch": "fake-runtime-epoch-1",
    }
    first_release = fake.call(
        "battle.sim.fair_stochastic_session_release", release
    )
    second_release = fake.call(
        "battle.sim.fair_stochastic_session_release", release
    )
    assert first_release["already_absent"] is True
    assert second_release["already_absent"] is True

    second_seed = list(range(32))
    second = fake.call_private(
        "battle.sim.fair_stochastic_session_open",
        open_request(second_seed),
        sensitive_fields=frozenset(
            {"controller_seed", "session_creation_token", "root_state_id"}
        ),
    )
    assert second["opened"] is False
    assert second["reason"] == "session_id_already_issued"
    assert second_seed == [0] * 32

    cross_owner_release = deepcopy(release)
    cross_owner_release["simulation_id"] = second_env.simulation_id
    with pytest.raises(ValueError, match="ownership capability mismatch"):
        fake.call(
            "battle.sim.fair_stochastic_session_release", cross_owner_release
        )

    first_root.release()
    first_env.destroy()
    second_env.destroy()
