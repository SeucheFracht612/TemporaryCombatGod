from __future__ import annotations

from copy import deepcopy
import threading
from typing import Any

import pytest

from soc_rl.client import BridgeClient
from soc_rl.env import IsolatedSimulationEnv
from soc_rl.fake_bridge import FakeBridgeState, make_server
from soc_rl.protocol import BatchBranchResult


def _simulation_claim(number: int) -> dict[str, str]:
    return {
        "simulation_id": f"socrl-client-sim-{number:032x}",
        "creation_token": f"socrl-client-claim-{number:064x}",
    }


def _start_server():
    server = make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def test_batch_branch_evaluates_ordered_siblings_without_mutating_roots() -> None:
    server, port = _start_server()
    try:
        with BridgeClient(port=port) as client:
            live_before = client.call("battle.status")["state_hash"]
            with IsolatedSimulationEnv.create_from_live(client) as simulation:
                root_before = simulation.status().state_hash
                action_set = simulation.action_set()
                snapshot = simulation.save_state()
                actions = list(action_set.actions[:3])

                result = simulation.batch_simulate_steps(
                    snapshot.snapshot_id,
                    actions,
                )

                assert isinstance(result, BatchBranchResult)
                assert len(result.steps) == len(actions)
                assert result.branch_base_state_hash == snapshot.state_hash
                assert result.entry_state_hash == root_before
                assert result.rng_semantics == "fixed_hidden_rng_exact_replay"
                assert result.bridge_elapsed_ms >= 0.0
                assert result.rpc_wall_ms >= result.bridge_elapsed_ms
                assert all(step.accepted for step in result.steps)
                assert simulation.status().state_hash == root_before
                assert client.call("battle.status")["state_hash"] == live_before
                assert simulation.release_state(snapshot.snapshot_id) is True
    finally:
        server.shutdown()
        server.server_close()


class _NoCallClient:
    def call(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("invalid batch input must be rejected before RPC")


@pytest.mark.parametrize("actions", ([], [object()], [{}], [{}] * 33))
def test_batch_branch_rejects_invalid_actions_before_rpc(actions: list[Any]) -> None:
    env = IsolatedSimulationEnv(_NoCallClient(), "sim-1")  # type: ignore[arg-type]

    with pytest.raises((TypeError, ValueError)):
        env.batch_simulate_steps("snapshot-1", actions)


@pytest.mark.parametrize("value", (True, 1.0, "1", -1))
def test_batch_branch_rejects_removed_numeric_actor_precondition(value: Any) -> None:
    state = FakeBridgeState()
    state.call("battle.sim.create", _simulation_claim(1))
    simulation_id = next(iter(state.simulations))
    simulation = state.simulations[simulation_id]
    action = simulation.action_set()["actions"][0]
    env = IsolatedSimulationEnv(_NoCallClient(), simulation_id)  # type: ignore[arg-type]

    with pytest.raises((TypeError, ValueError)):
        env.batch_simulate_steps(
            "snapshot-1", [action], expected_troop_id=value
        )


class _StaticClient:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = value

    def call(self, _method: str, _params: dict[str, Any]) -> Any:
        return deepcopy(self.value)


def _valid_batch() -> tuple[str, str, dict[str, Any], dict[str, Any]]:
    state = FakeBridgeState()
    created = state.call("battle.sim.create", _simulation_claim(2))
    simulation_id = created["simulation_id"]
    save = state.call(
        "battle.sim.save_state",
        {
            "simulation_id": simulation_id,
            "include_payload": False,
            "requested_snapshot_id": "socrl-client-snapshot-" + "1" * 32,
        },
    )
    action = state.simulations[simulation_id].action_set()["actions"][0]
    raw = state.call(
        "battle.sim.batch_branch_step",
        {
            "simulation_id": simulation_id,
            "snapshot_id": save["snapshot_id"],
            "actions": [action],
            "expected": {},
            "include_debug_state": False,
        },
    )
    return simulation_id, save["snapshot_id"], action, raw


@pytest.mark.parametrize(
    "mutate",
    (
        lambda raw: raw.update(schema="old"),
        lambda raw: raw.update(count=2),
        lambda raw: raw.update(base_restored=False),
        lambda raw: raw.update(rng_semantics="independent_rng_sample"),
        lambda raw: raw["branches"][0].update(rng_semantics="unknown"),
        lambda raw: raw["branches"][0].update(source_live_rng_unchanged=False),
        lambda raw: raw["branches"][0].update(entry_state_hash="different"),
    ),
)
def test_batch_branch_response_proofs_fail_closed(mutate) -> None:
    simulation_id, snapshot_id, action, raw = _valid_batch()
    mutate(raw)
    env = IsolatedSimulationEnv(  # type: ignore[arg-type]
        _StaticClient(raw), simulation_id
    )

    with pytest.raises((TypeError, ValueError)):
        env.batch_simulate_steps(snapshot_id, [action])


def test_fake_capabilities_publish_bounded_batch_support() -> None:
    capabilities = FakeBridgeState().call("capabilities", {})

    assert capabilities["battle_sim_batch_branch_step"] is True
    assert capabilities["battle_sim_batch_branch_step_max"] == 32
    assert capabilities["exact_replay_rng_mode"] == "fixed_hidden_rng_exact_replay"
    assert capabilities["stochastic_branch_sampling"] is False
    assert capabilities["chance_outcome_model"] is False
    assert capabilities["competitive_search_ready"] is False
