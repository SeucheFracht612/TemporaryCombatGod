from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from soc_rl import (
    AGENT_OBSERVATION_SCHEMA,
    ENGINE_STATE_FORK_SCHEMA,
    ENGINE_STATE_HANDLE_SCHEMA,
    ENGINE_STATE_HASH_SCHEMA,
    EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA,
    EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA,
    EXACT_REPLAY_TRANSITION_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_SCHEMA,
    FIXED_HIDDEN_RNG_EXACT_REPLAY,
    SANITIZED_TRANSITION_SCHEMA,
    AgentObservation,
    DiagnosticObservation,
    DiagnosticTransition,
    EngineState,
    FairStochasticActionOutcomes,
    FairStochasticBranchResult,
    FairStochasticOutcome,
    RollbackCleanupError,
    SanitizedTransitionOutcome,
)
from soc_rl.env import IsolatedSimulationEnv
from soc_rl.fake_bridge import FakeBridgeState
from soc_rl.observation import policy_view


class FakeClient:
    def __init__(self, state: FakeBridgeState | None = None) -> None:
        self.state = state or FakeBridgeState()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        payload = deepcopy(params or {})
        self.calls.append((method, payload))
        return self.state.call(method, payload)

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        assert sensitive_fields
        return self.call(method, dict(params))


class LoseAckClient(FakeClient):
    def __init__(self, state: FakeBridgeState, method: str) -> None:
        super().__init__(state)
        self.method = method
        self.lost = False

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        payload = deepcopy(params or {})
        self.calls.append((method, payload))
        result = self.state.call(method, payload)
        if method == self.method and not self.lost:
            self.lost = True
            raise ConnectionError(f"lost {method} acknowledgement")
        return result


class SequenceClient:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.first_requested_state_id: str | None = None

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, deepcopy(params or {})))
        if (
            self.first_requested_state_id is None
            and isinstance(params, dict)
            and "requested_state_id" in params
        ):
            self.first_requested_state_id = params["requested_state_id"]
        if not self.responses:
            payload = params or {}
            if method == "battle.sim.release_engine_state":
                return {
                    "schema": "soc-engine-state-release/1",
                    "simulation_id": payload["simulation_id"],
                    "state_id": payload["state_id"],
                    "released": True,
                }
            if method == "battle.sim.destroy":
                return {
                    "schema": "soc-isolated-sim-destroy/0.4.4",
                    "simulation_id": payload["simulation_id"],
                    "destroyed": True,
                    "released_snapshots": 0,
                    "source_unchanged": True,
                    "source_json_unchanged": True,
                    "source_bacteria_unchanged": True,
                    "source_rng_unchanged": True,
                }
            raise AssertionError(f"unexpected RPC call: {method}")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        result = deepcopy(response)
        if isinstance(result, dict):
            if result.get("state_id") == "$requested_state_id":
                result["state_id"] = (params or {})["requested_state_id"]
            if result.get("state_id") == "$source_state_id":
                result["state_id"] = (params or {})["state_id"]
            if result.get("state_id") == "$first_requested_state_id":
                result["state_id"] = self.first_requested_state_id
            if result.get("source_state_id") == "$source_state_id":
                result["source_state_id"] = (params or {})["state_id"]
            if result.get("fork_simulation_id") == "$fork_simulation_id":
                result["fork_simulation_id"] = (params or {})[
                    "fork_simulation_id"
                ]
            if result.get("fork_battle_identifier") == "$fork_simulation_id":
                result["fork_battle_identifier"] = (params or {})[
                    "fork_simulation_id"
                ]
        return result


def _assert_owned_fork_cleanup(
    call: tuple[str, dict[str, Any]],
    fork_request: dict[str, Any],
) -> None:
    token = fork_request.get("creation_token")
    assert isinstance(token, str)
    assert token.startswith("socrl-client-claim-")
    assert len(token.removeprefix("socrl-client-claim-")) == 64
    assert call == (
        "battle.sim.destroy",
        {
            "simulation_id": fork_request["fork_simulation_id"],
            "expected_creation_token": token,
        },
    )


def _handle(
    *,
    operation: str = "snapshot",
    state_id: str = "$requested_state_id",
    source_state_id: str | None = None,
    state_hash: str = "a" * 64,
) -> dict[str, Any]:
    return {
        "schema": ENGINE_STATE_HANDLE_SCHEMA,
        "operation": operation,
        "simulation_id": "sim-1",
        "state_id": state_id,
        "state_hash": state_hash,
        "source_state_id": source_state_id,
        "opaque": True,
        "complete": True,
        "policy_visible": False,
        "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
    }


def _forked(
    *,
    source_state_id: str = "$source_state_id",
    fork_simulation_id: str = "$fork_simulation_id",
    source_state_hash: str = "a" * 64,
    fork_state_hash: str = "b" * 64,
) -> dict[str, Any]:
    return {
        "schema": ENGINE_STATE_FORK_SCHEMA,
        "forked": True,
        "source_simulation_id": "sim-1",
        "source_state_id": source_state_id,
        "source_state_hash": source_state_hash,
        "fork_simulation_id": fork_simulation_id,
        "fork_battle_identifier": fork_simulation_id,
        "fork_state_hash": fork_state_hash,
        "source_state_unchanged": True,
        "source_simulation_unchanged": True,
        "source_live_unchanged": True,
        "source_live_json_unchanged": True,
        "source_live_bacteria_unchanged": True,
        "source_live_rng_unchanged": True,
        "serializer_equivalent_except_battle_identifier": True,
        "rng_equal": True,
        "bacteria_equal": True,
        "server_only": True,
        "renderer_attached": False,
        "context_frozen": True,
        "parent_subcontext_detached": True,
        "zenject_tick_detached": True,
        "zenject_late_tick_detached": True,
        "simulation_backend": "claimed-server-battle-container",
        "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
        "runtime_qualification_required": True,
    }


def test_engine_state_snapshot_clone_release_and_sanitized_exact_simulation() -> None:
    client = FakeClient()
    simulation = IsolatedSimulationEnv.create_from_live(client)
    try:
        state = simulation.snapshot()
        clone = state.clone()

        assert isinstance(state, EngineState)
        assert state.schema == ENGINE_STATE_HANDLE_SCHEMA
        assert state.state_hash == simulation.state_hash()
        assert clone.state_hash == state.state_hash
        assert clone is not state
        assert "state_id" not in repr(state)
        assert "state_hash" not in repr(state)
        for forbidden in ("payload", "raw", "rng", "serializer", "bacteria"):
            assert not hasattr(state, forbidden)

        action = simulation.action_set().actions[0]
        with pytest.raises(TypeError, match="qualification_registry"):
            simulation.simulate(state)  # type: ignore[call-arg]
        transition = simulation.simulate_exact(state, action)
        assert client.calls[-1][0] == "battle.sim.engine_state_step"
        assert client.calls[-1][1]["state_id"] == state._bridge_state_id
        assert isinstance(transition, DiagnosticTransition)
        assert transition.schema == EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA
        assert transition.schema != EXACT_REPLAY_TRANSITION_SCHEMA
        assert transition.rng_semantics == FIXED_HIDDEN_RNG_EXACT_REPLAY
        diagnostic_observation = transition.observation
        assert isinstance(diagnostic_observation, DiagnosticObservation)
        assert diagnostic_observation.schema == (
            EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA
        )
        assert not isinstance(diagnostic_observation, AgentObservation)
        assert not isinstance(diagnostic_observation, Mapping)
        assert not hasattr(transition, "outcome")
        assert not hasattr(transition, "reward")
        assert not hasattr(transition, "accepted")
        assert not hasattr(transition, "info")
        assert not hasattr(transition, "state_hash")
        exported = transition.export_diagnostic()
        assert exported["schema"] == EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA
        assert exported["rng_semantics"] == FIXED_HIDDEN_RNG_EXACT_REPLAY
        assert exported["policy_usable"] is False
        assert exported["observation"]["schema"] == (
            EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA
        )
        assert exported["observation"]["rng_semantics"] == (
            FIXED_HIDDEN_RNG_EXACT_REPLAY
        )
        assert exported["observation"]["policy_usable"] is False
        assert exported["reward_perspective_team_ref"] == action["team_ref"]
        assert exported["reward_perspective_role"] == "attacker"
        assert exported["accepted"] is True
        assert "control" not in exported["observation"]
        assert state.state_hash not in json.dumps(exported, sort_keys=True)

        assert clone.release() is True
        assert clone.released is True
        restored = state.restore()
        assert restored["schema"] == AGENT_OBSERVATION_SCHEMA
        assert "control" not in restored
        assert state.release() is True
        assert state.release() is False
        with pytest.raises(RuntimeError, match="already been released"):
            simulation.restore(state)
        with pytest.raises(RuntimeError, match="already been released"):
            simulation.simulate_exact(state, action)
    finally:
        simulation.destroy()


def test_exact_simulation_rejects_mislabeled_reward_perspective() -> None:
    class MislabeledRewardClient(FakeClient):
        def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
            result = super().call(method, params)
            if method == "battle.sim.engine_state_step":
                step = result["step"]
                defender = next(
                    team
                    for team in step["observation"]["teams"]
                    if team["role"] == "defender"
                )
                step["reward_perspective_team_ref"] = defender["team_ref"]
                step["reward_perspective_role"] = "defender"
            return result

    client = MislabeledRewardClient()
    simulation = IsolatedSimulationEnv.create_from_live(client)
    try:
        state = simulation.snapshot()
        action = simulation.action_set().actions[0]
        with pytest.raises(
            ValueError,
            match="reward perspective must match the submitted action team",
        ):
            simulation.simulate_exact(state, action)
        assert state.release() is True
    finally:
        simulation.destroy()


def test_engine_state_fork_is_independent_owned_container_from_snapshot() -> None:
    client = FakeClient()
    source = IsolatedSimulationEnv.create_from_live(client)
    fork: IsolatedSimulationEnv | None = None
    try:
        state = source.snapshot()
        snapshot_policy_observation = deepcopy(source.observe())
        live_hash = client.state.battle.state_hash()

        source_action = source.action_set().actions[0]
        source.step(source_action)
        source_current_hash = source.state_hash()

        fork = state.fork(simulation_id="fork-owned-1")
        assert isinstance(fork, IsolatedSimulationEnv)
        assert fork.simulation_id == "fork-owned-1"
        assert fork.creation_info["schema"] == ENGINE_STATE_FORK_SCHEMA
        assert fork.creation_info["source_state_hash"] == state.state_hash
        assert fork.creation_info["fork_state_hash"] != state.state_hash
        fork_observation = fork.observe()
        assert fork_observation == snapshot_policy_observation

        assert source.state_hash() == source_current_hash
        assert client.state.battle.state_hash() == live_hash
        assert state.released is False
        with pytest.raises(ValueError, match="different isolated simulation"):
            fork.restore(state)

        fork_action = fork.action_set().actions[0]
        fork.step(fork_action)
        assert source.state_hash() == source_current_hash
        assert client.state.battle.state_hash() == live_hash

        assert fork.destroy() is True
        fork = None
        assert state.released is False
        with pytest.raises(ValueError, match="already been issued"):
            state.fork(simulation_id="fork-owned-1")
        assert state.clone().release() is True
        assert state.release() is True
    finally:
        if fork is not None:
            fork.destroy()
        source.destroy()


def test_destroying_fork_source_does_not_destroy_destination() -> None:
    client = FakeClient()
    source = IsolatedSimulationEnv.create_from_live(client)
    state = source.snapshot()
    fork = source.fork(state)

    assert source.destroy() is True
    assert state.released is True
    assert fork.simulation_id in client.state.simulations
    assert fork.status().battle_identifier == fork.simulation_id
    assert fork.destroy() is True
    assert client.state.simulations == {}


def test_engine_state_wrong_owner_fails_locally_before_rpc() -> None:
    client = FakeClient()
    first = IsolatedSimulationEnv.create_from_live(client)
    second = IsolatedSimulationEnv.create_from_live(client)
    try:
        state = first.snapshot()
        call_count = len(client.calls)
        with pytest.raises(ValueError, match="different isolated simulation"):
            second.restore(state)
        with pytest.raises(ValueError, match="different isolated simulation"):
            second.clone_state(state)
        with pytest.raises(ValueError, match="different isolated simulation"):
            second.fork(state)
        assert len(client.calls) == call_count
        state.release()
    finally:
        first.destroy()
        second.destroy()


def test_destroy_invalidates_all_outstanding_engine_states() -> None:
    client = FakeClient()
    simulation = IsolatedSimulationEnv.create_from_live(client)
    state = simulation.snapshot()
    clone = state.clone()

    assert simulation.destroy() is True
    assert state.released is True
    assert clone.released is True
    assert state.release() is False


@pytest.mark.parametrize("operation", ["clone", "restore", "branch", "fork"])
def test_fake_engine_state_integrity_failure_is_fail_closed(operation: str) -> None:
    client = FakeClient()
    simulation = IsolatedSimulationEnv.create_from_live(client)
    try:
        state = simulation.snapshot()
        stored = client.state.simulations[simulation.simulation_id].snapshots[
            state._bridge_state_id
        ]
        stored["a_hp"] += 1
        action = simulation.action_set().actions[0]

        with pytest.raises(RuntimeError, match="complete EngineState hash mismatch"):
            if operation == "clone":
                state.clone()
            elif operation == "restore":
                state.restore()
            elif operation == "fork":
                state.fork()
            else:
                simulation.simulate_exact(state, action)
    finally:
        simulation.destroy()


def test_snapshot_rejects_hidden_or_unknown_wire_fields_and_cleans_up() -> None:
    malformed = _handle()
    malformed["unity_rng_state"] = [1, 2, 3, 4]
    client = SequenceClient(malformed)
    simulation = IsolatedSimulationEnv(client, "sim-1")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="unsupported fields"):
        simulation.snapshot()
    requested_state_id = client.calls[0][1]["requested_state_id"]
    assert client.calls == [
        (
            "battle.sim.snapshot",
            {
                "simulation_id": "sim-1",
                "requested_state_id": requested_state_id,
            },
        ),
        (
            "battle.sim.release_engine_state",
            {"simulation_id": "sim-1", "state_id": requested_state_id},
        ),
    ]


def test_clone_returning_source_handle_fails_without_releasing_source() -> None:
    source = _handle()
    invalid_clone = _handle(
        operation="clone",
        state_id="$source_state_id",
        source_state_id="$source_state_id",
    )
    client = SequenceClient(source, invalid_clone)
    simulation = IsolatedSimulationEnv(client, "sim-1")  # type: ignore[arg-type]
    state = simulation.snapshot()

    with pytest.raises(ValueError, match="source handle"):
        simulation.clone_state(state)
    assert state.released is False
    assert [method for method, _ in client.calls] == [
        "battle.sim.snapshot",
        "battle.sim.clone_state",
        "battle.sim.release_engine_state",
    ]


def test_malformed_fork_response_destroys_only_unambiguous_destination() -> None:
    malformed = _forked()
    malformed["hidden_rng"] = 17
    client = SequenceClient(
        _handle(),
        malformed,
        {
            "schema": "soc-isolated-sim-destroy/0.4.4",
            "simulation_id": "fork-1",
            "destroyed": True,
            "released_snapshots": 0,
            "source_unchanged": True,
            "source_json_unchanged": True,
            "source_bacteria_unchanged": True,
            "source_rng_unchanged": True,
        },
    )
    simulation = IsolatedSimulationEnv(client, "sim-1")  # type: ignore[arg-type]
    state = simulation.snapshot()

    with pytest.raises(ValueError, match="unsupported fields"):
        state.fork()
    assert state.released is False
    snapshot_params = client.calls[0][1]
    fork_params = client.calls[1][1]
    assert snapshot_params["requested_state_id"] == state._bridge_state_id
    assert fork_params["simulation_id"] == "sim-1"
    assert fork_params["state_id"] == state._bridge_state_id
    assert fork_params["fork_simulation_id"].startswith("socrl-client-sim-")
    _assert_owned_fork_cleanup(client.calls[2], fork_params)


def test_no_spare_fork_result_is_closed_and_cleans_known_candidate() -> None:
    client = SequenceClient(
        _handle(),
        {
            "schema": ENGINE_STATE_FORK_SCHEMA,
            "forked": False,
            "reason": "no_spare_battlefield",
            "source_simulation_id": "sim-1",
            "source_state_id": "$source_state_id",
            "fork_simulation_id": "$fork_simulation_id",
            "runtime_qualification_required": True,
        },
    )
    simulation = IsolatedSimulationEnv(client, "sim-1")  # type: ignore[arg-type]
    state = simulation.snapshot()

    with pytest.raises(RuntimeError, match="no_spare_battlefield"):
        state.fork()
    assert state.released is False
    assert [method for method, _ in client.calls] == [
        "battle.sim.snapshot",
        "battle.sim.fork",
        "battle.sim.destroy",
    ]


def test_malformed_cleanup_never_releases_existing_or_wrong_envelope_handle() -> None:
    source = _handle()
    wrong_envelope = _handle(state_id="other-state")
    wrong_envelope["simulation_id"] = "other-simulation"
    collision = _handle(state_id="$first_requested_state_id")
    malformed_release_ack = {
        "schema": "soc-engine-state-release/1",
        "simulation_id": "sim-1",
        "state_id": "wrong-cleanup-target",
        "released": True,
    }
    client = SequenceClient(
        source,
        wrong_envelope,
        malformed_release_ack,
        malformed_release_ack,
    )
    simulation = IsolatedSimulationEnv(client, "sim-1")  # type: ignore[arg-type]
    state = simulation.snapshot()

    with pytest.raises(RollbackCleanupError) as caught:
        simulation.snapshot()
    cleanup = caught.value
    assert cleanup.resource_kind == "engine_state"
    assert isinstance(cleanup.primary_error, ValueError)
    assert "owned simulation" in str(cleanup.primary_error)
    assert isinstance(cleanup.cleanup_error, ValueError)
    assert cleanup.resolved is False
    first_cleanup_target = client.calls[2][1]["state_id"]
    assert first_cleanup_target == client.calls[1][1]["requested_state_id"]
    assert client.calls[3][1]["state_id"] == first_cleanup_target
    assert first_cleanup_target != state._bridge_state_id

    assert cleanup.retry_cleanup() is True
    assert cleanup.resolved is True
    assert cleanup.retry_cleanup() is False
    assert client.calls[4][1]["state_id"] == first_cleanup_target

    client.responses.append(collision)
    with pytest.raises(ValueError, match="reused an active"):
        simulation.snapshot()
    assert state.released is False
    assert [method for method, _ in client.calls] == [
        "battle.sim.snapshot",
        "battle.sim.snapshot",
        "battle.sim.release_engine_state",
        "battle.sim.release_engine_state",
        "battle.sim.release_engine_state",
        "battle.sim.snapshot",
        "battle.sim.release_engine_state",
    ]
    assert client.calls[6][1]["state_id"] == client.calls[5][1][
        "requested_state_id"
    ]
    assert all(
        params["state_id"] != state._bridge_state_id
        for method, params in (
            client.calls[2],
            client.calls[3],
            client.calls[4],
            client.calls[6],
        )
    )


def test_snapshot_lost_ack_releases_exact_caller_owned_id_without_a_handle() -> None:
    bridge = FakeBridgeState()
    setup_client = FakeClient(bridge)
    simulation = IsolatedSimulationEnv.create_from_live(setup_client)
    client = LoseAckClient(bridge, "battle.sim.snapshot")
    simulation.client = client  # type: ignore[assignment]
    try:
        with pytest.raises(ConnectionError, match="lost battle.sim.snapshot"):
            simulation.snapshot()

        snapshot_params = client.calls[0][1]
        requested_state_id = snapshot_params["requested_state_id"]
        assert requested_state_id.startswith("socrl-client-state-")
        assert client.calls[1] == (
            "battle.sim.release_engine_state",
            {
                "simulation_id": simulation.simulation_id,
                "state_id": requested_state_id,
            },
        )
        assert bridge.simulations[simulation.simulation_id].snapshots == {}
        with pytest.raises(ValueError, match="already been issued"):
            bridge.call(
                "battle.sim.snapshot",
                {
                    "simulation_id": simulation.simulation_id,
                    "requested_state_id": requested_state_id,
                },
            )
    finally:
        simulation.destroy()


def test_clone_lost_ack_releases_clone_id_and_preserves_source_handle() -> None:
    bridge = FakeBridgeState()
    setup_client = FakeClient(bridge)
    simulation = IsolatedSimulationEnv.create_from_live(setup_client)
    source = simulation.snapshot()
    client = LoseAckClient(bridge, "battle.sim.clone_state")
    simulation.client = client  # type: ignore[assignment]
    try:
        with pytest.raises(ConnectionError, match="lost battle.sim.clone_state"):
            source.clone()
        clone_params = client.calls[0][1]
        requested_clone_id = clone_params["requested_state_id"]
        assert client.calls[1][1]["state_id"] == requested_clone_id
        assert set(bridge.simulations[simulation.simulation_id].snapshots) == {
            source._bridge_state_id
        }
        assert source.released is False
    finally:
        simulation.destroy()


def test_release_lost_ack_retries_via_owner_bound_already_absent_tombstone() -> None:
    bridge = FakeBridgeState()
    setup_client = FakeClient(bridge)
    simulation = IsolatedSimulationEnv.create_from_live(setup_client)
    state = simulation.snapshot()
    client = LoseAckClient(bridge, "battle.sim.release_engine_state")
    simulation.client = client  # type: ignore[assignment]
    try:
        with pytest.raises(ConnectionError, match="lost battle.sim.release_engine_state"):
            state.release()
        assert state.released is False
        assert state.release() is True
        assert state.released is True
        assert client.calls[0][1] == client.calls[1][1]
    finally:
        simulation.destroy()


def test_fork_lost_ack_destroys_exact_known_destination_and_tombstones_it() -> None:
    bridge = FakeBridgeState()
    setup_client = FakeClient(bridge)
    source = IsolatedSimulationEnv.create_from_live(setup_client)
    state = source.snapshot()
    client = LoseAckClient(bridge, "battle.sim.fork")
    source.client = client  # type: ignore[assignment]
    try:
        with pytest.raises(ConnectionError, match="lost battle.sim.fork"):
            state.fork()
        fork_id = client.calls[0][1]["fork_simulation_id"]
        _assert_owned_fork_cleanup(client.calls[1], client.calls[0][1])
        assert set(bridge.simulations) == {source.simulation_id}
        with pytest.raises(ValueError, match="already been issued"):
            state.fork(simulation_id=fork_id)
    finally:
        source.destroy()


def test_fork_collision_cleanup_cannot_destroy_existing_destination() -> None:
    bridge = FakeBridgeState()
    client = FakeClient(bridge)
    source = IsolatedSimulationEnv.create_from_live(client)
    existing = IsolatedSimulationEnv.create_from_live(
        client, simulation_id="occupied-fork-destination"
    )
    state = source.snapshot()
    try:
        existing_hash = existing.state_hash()
        with pytest.raises(ValueError, match="already active"):
            state.fork(simulation_id=existing.simulation_id)

        assert existing.simulation_id in bridge.simulations
        cleanup_method, cleanup_payload = client.calls[-1]
        assert cleanup_method == "battle.sim.destroy"
        assert cleanup_payload["simulation_id"] == existing.simulation_id
        assert cleanup_payload["expected_creation_token"] != (
            existing._creation_token
        )
        assert existing.state_hash() == existing_hash
    finally:
        state.release()
        source.destroy()
        existing.destroy()


def test_fair_stochastic_contract_and_capabilities_fail_closed() -> None:
    client = FakeClient()
    simulation = IsolatedSimulationEnv.create_from_live(client)
    try:
        capabilities = simulation.capabilities()
        assert capabilities["engine_state_schema"] == ENGINE_STATE_HANDLE_SCHEMA
        assert capabilities["engine_state_hash_schema"] == ENGINE_STATE_HASH_SCHEMA
        assert capabilities["battle_sim_snapshot"] is True
        assert capabilities["battle_sim_clone_state"] is True
        assert capabilities["battle_sim_fork"] is True
        assert capabilities["battle_sim_fork_schema"] == ENGINE_STATE_FORK_SCHEMA
        assert capabilities["battle_sim_fork_status"] == "verified_fake_only"
        assert capabilities["battle_sim_restore_state"] is True
        assert capabilities["battle_sim_engine_state_hash"] is True
        assert capabilities["fair_stochastic_branch_schema"] == FAIR_STOCHASTIC_BRANCH_SCHEMA
        assert capabilities["battle_sim_fair_stochastic_branch"] is False
        assert capabilities["battle_sim_fair_stochastic_branch_implemented"] is False
        assert capabilities["battle_sim_fair_stochastic_runtime_preflight_implemented"] is True
        assert capabilities["stochastic_branch_sampling"] is False
        assert capabilities["chance_outcome_model"] is False
        assert capabilities["competitive_search_ready"] is False

        state = simulation.snapshot()
        action = simulation.action_set().actions[0]
        before = len(client.calls)
        with pytest.raises(NotImplementedError, match=FAIR_STOCHASTIC_BRANCH_SCHEMA):
            simulation.fair_stochastic_branch(state, [action])
        # Capability false is enforced locally; hidden seed/cursor parameters do not
        # exist and no speculative bridge implementation is invoked.
        assert len(client.calls) == before
        state.release()
    finally:
        simulation.destroy()


def test_fair_stochastic_result_requires_independence_and_real_game_qualification() -> None:
    fake = FakeBridgeState().battle
    observation = policy_view(fake.observe())
    attacker_ref = observation["battle"]["attacking_team_ref"]
    outcome = SanitizedTransitionOutcome(
        observation=observation,
        reward=0.0,
        reward_perspective_team_ref=attacker_ref,
        reward_perspective_role="attacker",
        terminated=False,
        truncated=False,
        accepted=True,
        stale_action=False,
    )
    assert outcome.schema == SANITIZED_TRANSITION_SCHEMA
    branch = FairStochasticActionOutcomes(
        action=fake.action_set()["actions"][0],
        outcomes=(FairStochasticOutcome(outcome),),
    )

    with pytest.raises(ValueError, match="independent of hidden live RNG"):
        FairStochasticBranchResult(
            mechanism="independent_continuation_samples",
            branches=(branch,),
            live_hidden_rng_independent=False,
            real_game_qualified=True,
        )
    with pytest.raises(ValueError, match="real-game qualified"):
        FairStochasticBranchResult(
            mechanism="independent_continuation_samples",
            branches=(branch,),
            live_hidden_rng_independent=True,
            real_game_qualified=False,
        )


def test_fair_stochastic_action_outcomes_bind_reward_perspective_to_action() -> None:
    fake = FakeBridgeState().battle
    observation = policy_view(fake.observe())
    defender_ref = observation["battle"]["defending_team_ref"]
    mismatched = SanitizedTransitionOutcome(
        observation=observation,
        reward=0.0,
        reward_perspective_team_ref=defender_ref,
        reward_perspective_role="defender",
        terminated=False,
        truncated=False,
        accepted=True,
        stale_action=False,
    )

    with pytest.raises(ValueError, match="reward perspective"):
        FairStochasticActionOutcomes(
            action=fake.action_set()["actions"][0],
            outcomes=(FairStochasticOutcome(mismatched),),
        )


def test_sanitized_transition_rejects_unregistered_stale_reason() -> None:
    observation = policy_view(FakeBridgeState().battle.observe())
    attacker_ref = observation["battle"]["attacking_team_ref"]
    with pytest.raises(ValueError, match="unsupported battle-step stale reason"):
        SanitizedTransitionOutcome(
            observation=observation,
            reward=0.0,
            reward_perspective_team_ref=attacker_ref,
            reward_perspective_role="attacker",
            terminated=False,
            truncated=False,
            accepted=False,
            stale_action=True,
            stale_reason="ReflectionException: SecretSeed",
        )


def test_sanitized_transition_terminal_flag_matches_policy_observation() -> None:
    observation = policy_view(FakeBridgeState().battle.observe())
    attacker_ref = observation["battle"]["attacking_team_ref"]

    with pytest.raises(ValueError, match="terminated disagrees"):
        SanitizedTransitionOutcome(
            observation=observation,
            reward=0.0,
            reward_perspective_team_ref=attacker_ref,
            reward_perspective_role="attacker",
            terminated=True,
            truncated=False,
            accepted=True,
            stale_action=False,
        )

    terminal_battle = FakeBridgeState().battle
    terminal_battle.b_hp = 0
    observation = policy_view(terminal_battle.observe())
    attacker_ref = observation["battle"]["attacking_team_ref"]
    assert observation["result"]["terminal"] is True
    with pytest.raises(ValueError, match="terminated disagrees"):
        SanitizedTransitionOutcome(
            observation=observation,
            reward=0.0,
            reward_perspective_team_ref=attacker_ref,
            reward_perspective_role="attacker",
            terminated=False,
            truncated=False,
            accepted=True,
            stale_action=False,
        )


def test_csharp_contract_uses_explicit_canonical_complete_state_hash() -> None:
    source = (
        Path(__file__).parents[1]
        / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.cs"
    ).read_text(encoding="utf-8")

    assert "CompleteEngineStateHash" in source
    assert 'AppendCanonicalHashPart(canonical, "soc_serializer", state.Serialized)' in source
    assert 'AppendCanonicalHashPart(canonical, "unity_rng", unityRandom)' in source
    assert 'AppendCanonicalHashPart(canonical, "bacteria_runtime", bacteria)' in source
    assert "GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)" in source
    assert "refusing a heuristic RNG fingerprint" in source
    assert (
        "RequireOwnedSimulationLegacySnapshot(\n"
        "                record, snapshotId, \"battle.sim.branch_step\")"
        in source
    )
    assert 'case "battle.sim.engine_state_step"' in source
    engine_step_start = source.index("private object SimulationEngineStateStep")
    engine_step_end = source.index(
        "private object SimulationOwnedStateStep", engine_step_start
    )
    engine_step = source[engine_step_start:engine_step_end]
    assert "RequireOwnedEngineStateSnapshot(" in engine_step
    assert '"battle.sim.engine_state_step"' in engine_step
    assert "EngineStateStepSchema" in engine_step
    assert 'case "battle.sim.fork"' in source
    assert "VerifyForkSerializerIdentifierRewrite" in source
    assert "IsSerializedBattleIdentifierProperty(property.Key)" in source
    assert 'propertyName, "_battleIdentifier", StringComparison.Ordinal' in source
    assert "RequireExactEngineStateEquality" in source
    assert 'battle_sim_fork = true' in source
    assert 'battle_sim_fork_status = "implementation_available_runtime_qualification_required"' in source
    assert 'BridgeGeneratedSimulationIdPrefix = "socrl-sim-"' in source
    assert "RequireCallerSelectedSimulationIdentifier(" in source
    assert "battle_sim_fair_stochastic_branch = false" in source


def test_csharp_fork_outer_transaction_failure_cleans_published_destination() -> None:
    source = (
        Path(__file__).parents[1]
        / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.cs"
    ).read_text(encoding="utf-8")

    fork_start = source.index("private object SimulationForkEngineState")
    fork_end = source.index(
        "private SnapshotRecord RestoreEngineStateIntoFork", fork_start
    )
    fork_contract = source[fork_start:fork_end]
    assert "rollbackExternalResources: () =>" in fork_contract
    assert "_simulations.TryGetValue(forkId" in fork_contract
    assert "DestroyIsolatedSimulation(" in fork_contract

    transaction_start = source.index("private T RunSimulationTransaction<T>")
    transaction_end = source.index(
        "private static void MarkSimulationFaulted", transaction_start
    )
    transaction = source[transaction_start:transaction_end]
    external_cleanup = transaction.index("rollbackExternalResources?.Invoke()")
    final_queue_rollback = transaction.index(
        "RestoreSimulationDispatchQueueBaseline(", external_cleanup
    )
    assert external_cleanup < final_queue_rollback


def test_csharp_fork_id_collision_never_grants_cleanup_authority() -> None:
    source = (
        Path(__file__).parents[1]
        / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.cs"
    ).read_text(encoding="utf-8")
    fork_start = source.index("private object SimulationForkEngineState")
    fork_end = source.index(
        "private SnapshotRecord RestoreEngineStateIntoFork", fork_start
    )
    fork_contract = source[fork_start:fork_end]

    collision = fork_contract.index("if (_simulations.ContainsKey(forkId))")
    transaction = fork_contract.index("return RunSimulationTransaction(")
    assert collision < transaction
    assert "An ID collision is not destination ownership" in fork_contract
    assert fork_contract.count("destinationRecord != null") >= 2
    assert fork_contract.count("ReferenceEquals(destination, destinationRecord)") >= 1
    assert fork_contract.count(
        "ReferenceEquals(ownedDestination, destinationRecord)"
    ) >= 1
