from __future__ import annotations

from copy import deepcopy

import pytest

from soc_rl import (
    ACTION_SCHEMA,
    AGENT_OBSERVATION_SCHEMA,
    ENGINE_STATE_STEP_SCHEMA,
    LEGAL_ACTION_SET_SCHEMA,
)
from soc_rl.fake_bridge import (
    FakeBattle,
    FakeBridgeState,
    _FakeOwnerTombstoneCache,
)
from soc_rl.decision_binding import generate_controller_session


def _snapshot_id(number: int) -> str:
    return f"socrl-client-snapshot-{number:032x}"


def _simulation_id(number: int) -> str:
    return f"socrl-client-sim-{number:032x}"


def _engine_state_id(number: int) -> str:
    return f"socrl-client-state-{number:032x}"


def _creation_token(number: int) -> str:
    return f"socrl-client-claim-{number:064x}"


def test_bounded_owner_tombstones_continue_far_beyond_capacity() -> None:
    cache = _FakeOwnerTombstoneCache(11)
    for index in range(10_000):
        cache.touch(f"handle-{index}", "owner", "engine_state")

    metrics = cache.metrics()
    assert metrics == {
        "count": 11,
        "capacity": 11,
        "insertions": 10_000,
        "evictions": 9_989,
        "already_absent_hits": 0,
        "authority_mismatch_rejects": 0,
    }
    assert cache.contains_identifier("handle-0") is False
    assert cache.acknowledge_absent(
        "handle-9999", "wrong-owner", "engine_state"
    ) is False
    assert cache.acknowledge_absent(
        "handle-9999", "owner", "engine_state"
    ) is True
    assert cache.metrics()["authority_mismatch_rejects"] == 1
    assert cache.metrics()["already_absent_hits"] == 1
    assert "handle-9999" not in str(cache.metrics())


def test_fake_handle_domains_are_closed_owner_bound_and_engine_step_only() -> None:
    state = FakeBridgeState()
    first_id = _simulation_id(1)
    second_id = _simulation_id(2)
    state.call(
        "battle.sim.create",
        {"simulation_id": first_id, "creation_token": _creation_token(1)},
    )
    state.call(
        "battle.sim.create",
        {"simulation_id": second_id, "creation_token": _creation_token(2)},
    )
    engine_id = _engine_state_id(1)
    legacy_id = _snapshot_id(1)
    state.call(
        "battle.sim.snapshot",
        {"simulation_id": first_id, "requested_state_id": engine_id},
    )
    state.call(
        "battle.sim.save_state",
        {
            "simulation_id": first_id,
            "include_payload": False,
            "requested_snapshot_id": legacy_id,
        },
    )

    with pytest.raises(ValueError, match="exact SDK CSPRNG namespace"):
        state.call(
            "battle.sim.restore_state",
            {"simulation_id": first_id, "state_id": legacy_id},
        )
    with pytest.raises(ValueError, match="exact SDK CSPRNG namespace"):
        state.call(
            "battle.sim.load_state",
            {"simulation_id": first_id, "snapshot_id": engine_id},
        )
    with pytest.raises(ValueError, match="cross-domain"):
        state.call(
            "battle.sim.create",
            {
                "simulation_id": _engine_state_id(9),
                "creation_token": _creation_token(9),
            },
        )
    with pytest.raises(ValueError, match="bridge-reserved"):
        state.call(
            "battle.sim.create",
            {
                "simulation_id": "socrl-sim-" + "9" * 32,
                "creation_token": _creation_token(10),
            },
        )
    with pytest.raises(ValueError, match="exact SDK CSPRNG namespace"):
        state.call(
            "battle.sim.snapshot",
            {
                "simulation_id": first_id,
                "requested_state_id": "socrl-client-state-" + "A" * 32,
            },
        )

    wrong_owner = state.call(
        "battle.sim.release_engine_state",
        {"simulation_id": second_id, "state_id": engine_id},
    )
    assert wrong_owner["released"] is False
    assert wrong_owner["reason"] == "not_found"
    assert engine_id in state.simulations[first_id].snapshots
    wrong_legacy_owner = state.call(
        "battle.sim.release_state",
        {"simulation_id": second_id, "snapshot_id": legacy_id},
    )
    assert wrong_legacy_owner["released"] is False
    assert wrong_legacy_owner["reason"] == "not_found"
    assert legacy_id in state.simulations[first_id].snapshots

    action = state.simulations[first_id].action_set()["actions"][0]
    stepped = state.call(
        "battle.sim.engine_state_step",
        {
            "simulation_id": first_id,
            "state_id": engine_id,
            "action": action,
            "include_debug_state": False,
        },
    )
    assert stepped["schema"] == ENGINE_STATE_STEP_SCHEMA
    with pytest.raises(ValueError, match="exact SDK CSPRNG namespace"):
        state.call(
            "battle.sim.engine_state_step",
            {
                "simulation_id": first_id,
                "state_id": legacy_id,
                "action": action,
                "include_debug_state": False,
            },
        )

    assert state.call(
        "battle.sim.release_engine_state",
        {"simulation_id": first_id, "state_id": engine_id},
    )["released"] is True
    assert state.call(
        "battle.sim.release_state",
        {"simulation_id": first_id, "snapshot_id": legacy_id},
    )["released"] is True
    metrics = state.call("battle.sim.metrics", {})["handle_tombstones"]
    assert metrics["sdk_engine_state"]["authority_mismatch_rejects"] == 1
    assert metrics["sdk_legacy_snapshot"]["authority_mismatch_rejects"] == 1


@pytest.mark.parametrize("seed", [True, False, -1, 1.0, "1"])
def test_fake_reset_rejects_non_integer_or_negative_seeds(seed):
    battle = FakeBattle()
    before = battle.state_hash()

    with pytest.raises(ValueError, match="nonnegative integer"):
        battle.reset(seed)

    assert battle.state_hash() == before


def test_fake_reset_rejects_unsupported_scenarios_fail_closed():
    state = FakeBridgeState()

    with pytest.raises(TypeError, match="scenario must be a mapping"):
        state.call("battle.reset", {"seed": 1, "scenario": []})
    with pytest.raises(NotImplementedError, match="does not support scenario"):
        state.call(
            "battle.reset",
            {"seed": 1, "scenario": {"map": "unsupported"}},
        )


def test_fake_reset_releases_live_snapshots_but_rejects_active_simulations():
    state = FakeBridgeState()
    saved = state.call(
        "battle.save_state",
        {
            "include_payload": False,
            "requested_snapshot_id": _snapshot_id(1),
        },
    )

    reset = state.call("battle.reset", {"seed": 9, "scenario": {}})

    assert reset["info"]["released_snapshot_count"] == 1
    assert state.battle.snapshots == {}
    with pytest.raises(KeyError):
        state.call("battle.load_state", {"snapshot_id": saved["snapshot_id"]})

    creation_token = _creation_token(20)
    created = state.call(
        "battle.sim.create",
        {"simulation_id": _simulation_id(20), "creation_token": creation_token},
    )
    live_before = state.battle.state_hash()
    with pytest.raises(RuntimeError, match="isolated simulations are active"):
        state.call("battle.reset", {"seed": 10, "scenario": {}})
    assert state.battle.state_hash() == live_before
    assert created["simulation_id"] in state.simulations

    state.call(
        "battle.sim.destroy",
        {
            "simulation_id": created["simulation_id"],
            "expected_creation_token": creation_token,
        },
    )
    state.call("battle.reset", {"seed": 10, "scenario": {}})
    assert state.battle.seed == 10


def test_fake_caller_owned_snapshot_and_simulation_ids_are_never_reused():
    state = FakeBridgeState()

    first_snapshot = state.call(
        "battle.save_state",
        {
            "include_payload": False,
            "requested_snapshot_id": _snapshot_id(1),
        },
    )["snapshot_id"]
    second_snapshot = state.call(
        "battle.save_state",
        {
            "include_payload": False,
            "requested_snapshot_id": _snapshot_id(2),
        },
    )["snapshot_id"]
    state.call("battle.release_state", {"snapshot_id": first_snapshot})
    state.call("battle.release_state", {"snapshot_id": second_snapshot})
    state.call("battle.reset", {"seed": 0, "scenario": {}})
    third_snapshot = state.call(
        "battle.save_state",
        {
            "include_payload": False,
            "requested_snapshot_id": _snapshot_id(3),
        },
    )["snapshot_id"]

    assert first_snapshot == _snapshot_id(1)
    assert second_snapshot == _snapshot_id(2)
    assert third_snapshot == _snapshot_id(3)
    with pytest.raises(ValueError, match="already been issued"):
        state.call(
            "battle.save_state",
            {
                "include_payload": False,
                "requested_snapshot_id": first_snapshot,
            },
        )

    first_simulation = "caller-simulation-one"
    first_token = _creation_token(30)
    state.call(
        "battle.sim.create",
        {"simulation_id": first_simulation, "creation_token": first_token},
    )
    state.call(
        "battle.sim.destroy",
        {
            "simulation_id": first_simulation,
            "expected_creation_token": first_token,
        },
    )
    second_simulation = "caller-simulation-two"
    state.call(
        "battle.sim.create",
        {
            "simulation_id": second_simulation,
            "creation_token": _creation_token(31),
        },
    )

    with pytest.raises(ValueError, match="already been issued"):
        state.call(
            "battle.sim.create",
            {
                "simulation_id": first_simulation,
                "creation_token": _creation_token(32),
            },
        )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"simulation_id": _simulation_id(35)},
        {"creation_token": _creation_token(35)},
    ],
)
def test_fake_simulation_create_requires_caller_id_and_creation_token(payload):
    state = FakeBridgeState()

    with pytest.raises(ValueError, match="unsupported or missing fields"):
        state.call("battle.sim.create", payload)

    assert state.simulations == {}


def test_fake_active_destroy_requires_matching_creation_token() -> None:
    state = FakeBridgeState()
    simulation_id = _simulation_id(36)
    creation_token = _creation_token(36)
    state.call(
        "battle.sim.create",
        {"simulation_id": simulation_id, "creation_token": creation_token},
    )

    with pytest.raises(ValueError, match="unsupported or missing fields"):
        state.call("battle.sim.destroy", {"simulation_id": simulation_id})
    assert simulation_id in state.simulations

    wrong_owner = state.call(
        "battle.sim.destroy",
        {
            "simulation_id": simulation_id,
            "expected_creation_token": _creation_token(37),
        },
    )
    assert wrong_owner["destroyed"] is False
    assert wrong_owner["reason"] == "ownership_mismatch"
    assert simulation_id in state.simulations

    destroyed = state.call(
        "battle.sim.destroy",
        {
            "simulation_id": simulation_id,
            "expected_creation_token": creation_token,
        },
    )
    assert destroyed["destroyed"] is True
    assert simulation_id not in state.simulations


@pytest.mark.parametrize("missing_field", ["fork_simulation_id", "creation_token"])
def test_fake_fork_requires_caller_destination_claim(missing_field: str) -> None:
    state = FakeBridgeState()
    source_id = _simulation_id(38)
    state.call(
        "battle.sim.create",
        {"simulation_id": source_id, "creation_token": _creation_token(38)},
    )
    state_id = _engine_state_id(38)
    state.call(
        "battle.sim.snapshot",
        {"simulation_id": source_id, "requested_state_id": state_id},
    )
    source_hash = state.simulations[source_id].state_hash()
    live_hash = state.battle.state_hash()
    payload = {
        "simulation_id": source_id,
        "state_id": state_id,
        "fork_simulation_id": _simulation_id(39),
        "creation_token": _creation_token(39),
    }
    payload.pop(missing_field)

    with pytest.raises(ValueError, match="unsupported or missing fields"):
        state.call("battle.sim.fork", payload)

    assert set(state.simulations) == {source_id}
    assert state.simulations[source_id].state_hash() == source_hash
    assert state.battle.state_hash() == live_hash


@pytest.mark.parametrize("invalid", [1, True, "", " ", "sim id", "\tsim"])
def test_fake_rejects_invalid_simulation_handles_without_coercion(invalid):
    state = FakeBridgeState()

    with pytest.raises((TypeError, ValueError), match="simulation_id"):
        state.call(
            "battle.sim.create",
            {"simulation_id": invalid, "creation_token": _creation_token(40)},
        )

    created = state.call(
        "battle.sim.create",
        {"simulation_id": _simulation_id(40), "creation_token": _creation_token(41)},
    )
    for method in ("battle.sim.status", "battle.sim.drift_diagnostics"):
        with pytest.raises((TypeError, ValueError), match="simulation_id"):
            state.call(method, {"simulation_id": invalid})
    with pytest.raises((TypeError, ValueError), match="simulation_id"):
        state.call(
            "battle.sim.destroy",
            {
                "simulation_id": invalid,
                "expected_creation_token": _creation_token(41),
            },
        )
    assert created["simulation_id"] in state.simulations


@pytest.mark.parametrize("invalid", [1, True, "", " ", "snapshot id", "\tsnapshot"])
def test_fake_rejects_invalid_snapshot_handles_without_coercion(invalid):
    state = FakeBridgeState()
    action = state.battle.action_set()["actions"][0]

    for method, params in (
        ("battle.load_state", {"snapshot_id": invalid}),
        ("battle.release_state", {"snapshot_id": invalid}),
        (
            "battle.branch_step",
            {"snapshot_id": invalid, "action": action, "expected": {}},
        ),
    ):
        with pytest.raises((TypeError, ValueError), match="snapshot_id"):
            state.call(method, params)


def test_fake_simulation_identity_and_source_hash_remain_stable_after_step():
    state = FakeBridgeState()
    state.call("battle.reset", {"seed": 27, "scenario": {}})
    created = state.call(
        "battle.sim.create",
        {"simulation_id": _simulation_id(50), "creation_token": _creation_token(50)},
    )
    simulation_id = created["simulation_id"]
    source_state_hash = created["source_state_hash"]

    status = state.call("battle.sim.status", {"simulation_id": simulation_id})
    controller_session = str(generate_controller_session())
    observation = state.call_private(
        "battle.sim.observe",
        {
            "simulation_id": simulation_id,
            "controller_session": controller_session,
        },
        sensitive_fields=frozenset({"controller_session"}),
    )
    control = observation["control"]
    private = {
        "simulation_id": simulation_id,
        "controller_session": controller_session,
        "battle_identifier": control["battle_identifier"],
        "decision_token": control["decision_token"],
    }
    action_set = state.call_private(
        "battle.sim.action_set",
        private,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )

    assert status["battle_identifier"] == simulation_id
    assert observation["control"]["battle_identifier"] == simulation_id
    assert "battle_identifier" not in action_set

    action = deepcopy(action_set["actions"][0])
    state.call_private(
        "battle.sim.step",
        {
            **private,
            "action": action,
        },
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    listing = state.call("battle.sim.list", {})["simulations"]
    listed = next(item for item in listing if item["simulation_id"] == simulation_id)

    assert listed["source_state_hash"] == source_state_hash
    assert listed["state_hash"] != source_state_hash


def test_fake_reward_uses_the_acting_team_perspective():
    battle = FakeBattle()
    battle.turn = 1
    battle.a_hp = 1
    ability = next(
        action
        for action in battle.legal_actions()
        if action["type"] == "use_troop_ability"
    )

    result = battle.step(ability)

    assert result["terminated"] is True
    assert result["truncated"] is False
    assert result["reward"] == 1.0
    assert result["observation"]["result"]["winner_role"] == "defender"


def test_fake_turn_limit_is_truncation_not_tactical_terminal():
    battle = FakeBattle()
    battle.turn = battle.turn_limit - 1
    end_turn = next(
        action for action in battle.legal_actions() if action["type"] == "end_turn"
    )

    result = battle.step(end_turn)

    assert result["terminated"] is False
    assert result["truncated"] is True
    assert result["reward"] == 0.0
    assert result["observation"]["result"]["terminal"] is False
    assert battle.status()["is_active"] is True
    assert battle.status()["is_finalized"] is False
    assert battle.action_set()["count"] > 0


def test_fake_capabilities_do_not_claim_real_game_search_readiness():
    capabilities = FakeBridgeState().call("capabilities", {})

    assert capabilities["search_ready"] is False
    assert capabilities["qualification_fixture"] is True
    assert capabilities["search_readiness_requires_real_game_qualification"] is True
    assert capabilities["agent_observation_schema"] == AGENT_OBSERVATION_SCHEMA
    assert capabilities["legal_action_set_schema"] == LEGAL_ACTION_SET_SCHEMA
    assert capabilities["action_set_wire_schema"] == ACTION_SCHEMA


def test_fake_troops_exercise_the_complete_public_identity_shape():
    troops = FakeBattle().observe()["troops"]

    for troop in troops:
        assert {
            "faction_index",
            "unit_index",
            "upgrade_type",
            "formation_index",
            "essence_generation",
        } <= set(troop)
        assert isinstance(troop["essence_generation"], dict)


def test_fake_status_board_dimensions_match_observation_contract():
    battle = FakeBattle()
    status_board = battle.status()["board"]
    observation_board = battle.observe()["board"]

    assert status_board == {
        "width": observation_board["width"],
        "height": observation_board["height"],
    }
    assert status_board == battle.board_dimensions()
