from __future__ import annotations

from copy import deepcopy
import threading

import pytest

from soc_rl.actions import ACTION_SCHEMA, validate_action, validate_action_set, validate_spell_choice
from soc_rl.client import BridgeClient
from soc_rl.env import (
    AttachedSimulationEnv,
    BattleEnv,
    IsolatedSimulationEnv,
    LiveBattleEnv,
    SimulationBattleEnv,
    _json_state_differences,
    _nondeterminism_pattern,
)
from soc_rl.fake_bridge import FakeBattle, make_server
from soc_rl.observation import OBSERVATION_SCHEMA, policy_view, state_hash, validate_observation
from soc_rl.qualification import SimulationQualificationConfig, SimulationQualifier


def start_server():
    server = make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    return server, port


def test_protocol_and_environment_round_trip():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            assert env.ping()["protocol"] == "soc-rl/0.1"
            assert env.capabilities()["battle_step"] is True
            reset = env.reset(seed=123)
            validate_observation(reset.observation)
            assert reset.observation["schema"] == OBSERVATION_SCHEMA
            assert reset.observation["turn"]["turn_index"] == 0
            assert len(reset.observation["troops"]) == 2
            assert len(reset.observation["board"]["cells"]) == 3
            assert reset.observation["result"]["terminal"] is False
            assert reset.observation["result"]["winner_team_id"] is None
            assert reset.observation["result"]["casualties"]["complete"] is True
            action_set = env.action_set()
            assert {a["type"] for a in action_set.actions} == {"attack", "end_turn", "use_troop_ability"}
            assert action_set.complete is True
            assert action_set.incomplete_reasons == ()
            assert len(action_set.spell_actions) == 1
            assert action_set.spell_actions[0]["type"] == "cast_spell_choice"
            assert action_set.raw["schema"] == ACTION_SCHEMA
            result = env.step(
                action_set.actions[0],
                expected_state_hash=action_set.state_hash,
                expected_troop_id=action_set.troop_id,
                expected_team_id=action_set.team_id,
            )
            assert result.accepted is True
            assert result.observation["turn"]["turn_index"] == 1
            assert state_hash(result.observation) != state_hash(reset.observation)
            assert result.info["state_hash_after"] == state_hash(result.observation)
            assert result.info["observation_materialization_passes"] >= 1
            assert result.info["observation_materialization_state_hashes"][-1] == state_hash(
                result.observation
            )
    finally:
        server.shutdown()
        server.server_close()


def test_policy_view_excludes_control_and_hidden_debug_data():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            observation = env.reset(seed=77).observation
            semantic = policy_view(observation)
            assert "control" not in semantic
            assert "instance_random_seed" not in semantic
            assert "state_hash" not in semantic
            assert "ai" not in semantic
            assert semantic["battle"]["attacking_team_id"] == 0
            assert semantic["troops"][0]["team_id"] == 0
    finally:
        server.shutdown()
        server.server_close()



def test_map_semantics_expose_terrain_layers_and_visible_entity_geometry():
    observation = FakeBattle().observe()
    validate_observation(observation)

    assert observation["board"]["map_type"] == "Battle"
    middle = observation["board"]["cells"][1]
    assert middle["terrain"] == {
        "theme_id": 0,
        "type_id": 3,
        "custom_type_id": 0,
        "decoration_id": 0,
        "effect_id": 0,
        "water_id": 0,
        "standalone_decoration_id": 0,
        "road_id": 0,
        "bridge_id": 0,
    }
    assert middle["walkable_static"] is True
    assert middle["map_entity_ids"] == [100]
    assert middle["blocking_map_entity_ids"] == [100]

    barrier = observation["map_entities"][0]
    assert barrier["category"] == "obstacle"
    assert barrier["blocking"] == {"mode": "all", "points": [{"x": 1, "y": 0}]}
    assert barrier["health"] == {"current": 3, "max": 3, "lost": 0}
    assert observation["completeness"]["terrain"] == "layers_and_static_walkability"
    assert observation["completeness"]["map_entities"] == "visible_geometry_identity_health"
    assert "map_entities" not in observation["completeness"]["missing"]


def test_map_semantics_reject_hidden_entities_and_footprint_mismatches():
    hidden = FakeBattle().observe()
    hidden["map_entities"][0]["category"] = "ai"
    with pytest.raises(ValueError, match="non-policy category"):
        validate_observation(hidden)

    mismatched = FakeBattle().observe()
    mismatched["board"]["cells"][1]["blocking_map_entity_ids"] = []
    with pytest.raises(ValueError, match="blocking_map_entity_ids disagree"):
        validate_observation(mismatched)

    bad_terrain = FakeBattle().observe()
    del bad_terrain["board"]["cells"][0]["terrain"]["water_id"]
    with pytest.raises(ValueError, match="missing layer ids"):
        validate_observation(bad_terrain)


def test_result_contract_reports_terminal_winner_and_casualties():
    battle = FakeBattle()
    active = battle.observe()
    validate_observation(active)
    assert active["result"]["terminal"] is False
    assert [entry["outcome"] for entry in active["result"]["outcomes"]] == [
        "inconclusive",
        "inconclusive",
    ]

    battle.b_hp = 0
    won = battle.observe()
    validate_observation(won)
    assert won["result"]["terminal"] is True
    assert won["result"]["winner_team_id"] == 0
    assert won["result"]["loser_team_id"] == 1
    assert won["result"]["draw"] is False
    assert [entry["outcome"] for entry in won["result"]["outcomes"]] == [
        "victory",
        "defeat",
    ]
    defender_casualties = next(
        entry for entry in won["result"]["casualties"]["teams"] if entry["team_id"] == 1
    )
    assert defender_casualties["units_before_fight"] == 1
    assert defender_casualties["units_remaining_tracked"] == 0
    assert defender_casualties["units_lost"] == 1

    battle.a_hp = 0
    drawn = battle.observe()
    validate_observation(drawn)
    assert drawn["result"]["draw"] is True
    assert drawn["result"]["winner_team_id"] is None
    assert drawn["result"]["loser_team_id"] is None


def test_result_contract_rejects_inconsistent_winner_metadata():
    observation = FakeBattle().observe()
    bad = deepcopy(observation)
    bad["result"]["winner_team_id"] = 0
    with pytest.raises(ValueError, match="non-terminal result cannot name a winner"):
        validate_observation(bad)

    battle = FakeBattle()
    battle.b_hp = 0
    bad = battle.observe()
    bad["result"]["winner_team_id"] = 1
    bad["result"]["loser_team_id"] = 0
    with pytest.raises(ValueError, match="disagree with team outcomes"):
        validate_observation(bad)

def test_stale_action_is_nonfatal_and_rejected():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=55)
            old = env.action_set()
            env.step(
                old.actions[0],
                expected_state_hash=old.state_hash,
                expected_troop_id=old.troop_id,
                expected_team_id=old.team_id,
            )
            stale = env.step(
                old.actions[0],
                expected_state_hash=old.state_hash,
                expected_troop_id=old.troop_id,
                expected_team_id=old.team_id,
            )
            assert stale.accepted is False
            assert stale.stale_action is True
    finally:
        server.shutdown()
        server.server_close()


def test_live_and_simulation_interfaces_are_separate():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            live = LiveBattleEnv(client)
            sim = AttachedSimulationEnv(client)
            assert not hasattr(live, "load_state")
            assert hasattr(sim, "load_state")
            assert live.status().battle_identifier == "fake-battle"
            assert live.observe()["schema"] == OBSERVATION_SCHEMA
            assert "control" not in live.policy_observation()
            assert live.observe_raw()["schema"] == "fake-battle-raw/1"
    finally:
        server.shutdown()
        server.server_close()


def test_state_restore_is_deterministic():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=999)
            first_actions = env.action_set()
            env.step(
                first_actions.actions[0],
                expected_state_hash=first_actions.state_hash,
                expected_troop_id=first_actions.troop_id,
                expected_team_id=first_actions.team_id,
            )
            snapshot = env.save_state()
            assert snapshot.battle_identifier == "fake-battle"

            branch = env.action_set()
            first = env.step(
                branch.actions[0],
                expected_state_hash=branch.state_hash,
                expected_troop_id=branch.troop_id,
                expected_team_id=branch.team_id,
            )
            first_obs = first.observation

            env.load_state(snapshot.snapshot_id)
            branch_again = env.action_set()
            second = env.step(
                branch_again.actions[0],
                expected_state_hash=branch_again.state_hash,
                expected_troop_id=branch_again.troop_id,
                expected_team_id=branch_again.team_id,
            )
            assert second.observation == first_obs
            assert env.release_state(snapshot.snapshot_id) is True
    finally:
        server.shutdown()
        server.server_close()


def test_spell_and_ability_action_schema():
    spell = {
        "type": "cast_spell",
        "team_id": 0,
        "spell_id": 7,
        "spell": "ExampleSpell",
        "targets": [{"x": 1, "y": 0}, {"x": 2, "y": 0}],
    }
    ability = {
        "type": "use_troop_ability",
        "troop_id": 3,
        "team_id": 0,
        "ability_id": 12,
        "ability": "ExampleAbility",
        "target": {"x": 1, "y": 0},
    }
    validate_action(spell)
    validate_action(ability)
    factorized = {
        "type": "cast_spell_choice",
        "team_id": 0,
        "spell_id": 8,
        "spell": "ExplosiveSeeds",
        "targeting": {
            "mode": "factorized",
            "target_count": 3,
            "target_type": "Tiles",
            "effect_type": "Summon",
            "options_rpc": "battle.spell_target_options",
            "initial_option_count": 12,
        },
    }
    validate_spell_choice(factorized)
    validate_action_set(
        {
            "schema": ACTION_SCHEMA,
            "battle_identifier": "battle",
            "state_hash": "abc",
            "actor": {"troop_id": 3, "team_id": 0},
            "complete": True,
            "incomplete_reasons": [],
            "concrete_count": 2,
            "spell_action_count": 1,
            "count": 3,
            "actions": [spell, ability],
            "spell_actions": [factorized],
        }
    )



def test_spell_resolution_stale_is_structured_not_exceptional():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=1234)
            old = env.action_set()
            fake_spell_choice = {
                "type": "cast_spell_choice",
                "team_id": old.team_id,
                "spell_id": 99,
                "spell": "FakeTwoTargetSpell",
                "targeting": {
                    "mode": "factorized",
                    "target_count": 2,
                    "target_type": "Tiles",
                    "effect_type": "Summon",
                    "options_rpc": "battle.spell_target_options",
                    "initial_option_count": 3,
                },
            }
            # Advance the battle after the choice/hash was obtained.
            env.step(
                old.actions[0],
                expected_state_hash=old.state_hash,
                expected_troop_id=old.troop_id,
                expected_team_id=old.team_id,
            )
            resolution = env.try_resolve_spell_action(
                fake_spell_choice,
                expected_state_hash=old.state_hash,
            )
            assert resolution.resolved is False
            assert resolution.action is None
            assert resolution.stale_action is True
            assert resolution.stale_reason == "state_hash_changed"
            assert resolution.incomplete is False
    finally:
        server.shutdown()
        server.server_close()


def test_simulation_branch_determinism_restores_base_and_releases_snapshot():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            assert isinstance(env, SimulationBattleEnv)
            env.reset(seed=2026)
            action_set = env.action_set()
            attack = next(action for action in action_set.actions if action["type"] == "attack")

            result = env.check_branch_determinism(
                attack,
                repeats=5,
                expected_troop_id=action_set.troop_id,
                expected_team_id=action_set.team_id,
            )

            assert result.deterministic is True
            assert result.base_restored is True
            assert result.semantic_deterministic is True
            assert result.nondeterminism_pattern is None
            assert result.state_differences == ()
            assert len(result.outcomes) == 5
            assert len(set(result.successor_hashes)) == 1
            assert env.status().state_hash == result.base_state_hash

            # The branch helper owns temporary snapshot lifecycle and releases it.
            released_again = client.call(
                "battle.release_state", {"snapshot_id": result.snapshot_id}
            )
            assert released_again["released"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_spell_resolution_budget_exhaustion_is_structured():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=4321)
            action_set = env.action_set()
            fake_spell_choice = {
                "type": "cast_spell_choice",
                "team_id": action_set.team_id,
                "spell_id": 99,
                "spell": "FakeTwoTargetSpell",
                "targeting": {
                    "mode": "factorized",
                    "target_count": 2,
                    "target_type": "Tiles",
                    "effect_type": "Summon",
                    "options_rpc": "battle.spell_target_options",
                    "initial_option_count": 3,
                },
            }
            resolution = env.try_resolve_spell_action(
                fake_spell_choice,
                expected_state_hash=action_set.state_hash,
                max_nodes=1,
                timeout=1.0,
            )
            assert resolution.resolved is False
            assert resolution.stale_action is False
            assert resolution.resolution_exhausted is True
            assert resolution.resolution_nodes == 1
    finally:
        server.shutdown()
        server.server_close()


def test_bridge_side_spell_resolution_returns_concrete_action_without_round_trips():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=2027)
            action_set = env.action_set()
            choice = action_set.spell_actions[0]

            resolution = env.resolve_spell_choice(
                choice,
                expected_state_hash=action_set.state_hash,
                max_nodes=64,
                timeout=0.5,
            )

            assert resolution.resolved is True
            assert resolution.stale_action is False
            assert resolution.resolution_exhausted is False
            assert resolution.action is not None
            assert resolution.action["type"] == "cast_spell"
            assert len(resolution.action["targets"]) == 2
            assert resolution.raw["schema"] == "soc-spell-resolution/0.4.3.3"
    finally:
        server.shutdown()
        server.server_close()


def test_spell_and_troop_ability_are_branch_deterministic_in_simulation_contract():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=2028)
            action_set = env.action_set()

            ability = next(
                action
                for action in action_set.actions
                if action["type"] == "use_troop_ability"
            )
            spell_resolution = env.resolve_spell_choice(
                action_set.spell_actions[0],
                expected_state_hash=action_set.state_hash,
            )
            assert spell_resolution.action is not None

            ability_result = env.check_branch_determinism(
                ability,
                repeats=4,
                expected_troop_id=action_set.troop_id,
                expected_team_id=action_set.team_id,
            )
            spell_result = env.check_branch_determinism(
                spell_resolution.action,
                repeats=4,
                expected_troop_id=action_set.troop_id,
                expected_team_id=action_set.team_id,
            )

            assert ability_result.deterministic is True
            assert spell_result.deterministic is True
            assert ability_result.base_restored is True
            assert spell_result.base_restored is True
            assert len(set(ability_result.successor_hashes)) == 1
            assert len(set(spell_result.successor_hashes)) == 1
            assert env.status().state_hash == action_set.state_hash
    finally:
        server.shutdown()
        server.server_close()


def test_bridge_side_spell_resolution_stale_is_structured():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=2029)
            old = env.action_set()
            env.step(
                old.actions[0],
                expected_state_hash=old.state_hash,
                expected_troop_id=old.troop_id,
                expected_team_id=old.team_id,
            )

            resolution = env.resolve_spell_choice(
                old.spell_actions[0],
                expected_state_hash=old.state_hash,
            )

            assert resolution.resolved is False
            assert resolution.action is None
            assert resolution.stale_action is True
            assert resolution.stale_reason == "state_hash_changed"
    finally:
        server.shutdown()
        server.server_close()


def test_branch_state_diff_diagnostics_are_bounded_and_path_specific():
    left = {"troops": [{"id": 1, "hp": 10}], "runtime": {"modifier": 0}}
    right = {"troops": [{"id": 1, "hp": 9}], "runtime": {"modifier": 1}, "extra": True}

    diffs = _json_state_differences(left, right, max_differences=8)
    paths = {item["path"] for item in diffs}

    assert "$.troops[0].hp" in paths
    assert "$.runtime.modifier" in paths
    assert "$.extra" in paths
    assert _nondeterminism_pattern(["A", "B", "B", "B"]) == "first_run_only"
    assert _nondeterminism_pattern(["A", "B", "C"]) == "all_unique"
    assert _nondeterminism_pattern(["A", "A", "A"]) is None


def test_isolated_simulation_clone_step_branch_and_destroy():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            live = BattleEnv(client)
            live.reset(seed=2026)
            live_before = live.status().state_hash

            with IsolatedSimulationEnv.create_from_live(client) as sim:
                assert sim.creation_info["created"] is True
                assert sim.creation_info["source_unchanged"] is True
                assert live.status().state_hash == live_before

                action_set = sim.action_set()
                assert action_set.complete is True
                attack = next(a for a in action_set.actions if a["type"] == "attack")

                branch = sim.check_branch_determinism(
                    attack,
                    repeats=4,
                    expected_troop_id=action_set.troop_id,
                    expected_team_id=action_set.team_id,
                )
                assert branch.deterministic is True
                assert branch.base_restored is True
                assert len(set(branch.successor_hashes)) == 1
                assert live.status().state_hash == live_before

                step = sim.step(
                    attack,
                    expected_state_hash=action_set.state_hash,
                    expected_troop_id=action_set.troop_id,
                    expected_team_id=action_set.team_id,
                )
                assert step.accepted is True
                assert step.info["state_hash_after"] == state_hash(step.observation)
                assert sim.status().state_hash != action_set.state_hash
                assert live.status().state_hash == live_before

            listing = IsolatedSimulationEnv.list_simulations(client)
            assert listing["count"] == 0
            assert live.status().state_hash == live_before
    finally:
        server.shutdown()
        server.server_close()


def test_isolated_simulation_resource_ownership_does_not_destroy_other_simulations():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            live = BattleEnv(client)
            live.reset(seed=9)
            sim_a = IsolatedSimulationEnv.create_from_live(client, simulation_id="sim-a")
            sim_b = IsolatedSimulationEnv.create_from_live(client, simulation_id="sim-b")
            try:
                listing = IsolatedSimulationEnv.list_simulations(client)
                assert {item["simulation_id"] for item in listing["simulations"]} == {"sim-a", "sim-b"}
                assert sim_a.destroy() is True
                listing = IsolatedSimulationEnv.list_simulations(client)
                assert {item["simulation_id"] for item in listing["simulations"]} == {"sim-b"}
                assert sim_b.status().active is True
            finally:
                sim_a.destroy()
                sim_b.destroy()
            assert IsolatedSimulationEnv.list_simulations(client)["count"] == 0
    finally:
        server.shutdown()
        server.server_close()



def test_simulation_metrics_report_structural_resource_counts():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            live = BattleEnv(client)
            live.reset(seed=3030)
            before = IsolatedSimulationEnv.metrics(client)
            assert before["schema"] == "soc-sim-metrics/0.4.5"
            assert before["simulation_count"] == 0
            assert before["snapshot_count"] == 0

            sim = IsolatedSimulationEnv.create_from_live(client)
            snapshot = sim.save_state()
            during = IsolatedSimulationEnv.metrics(client)
            assert during["simulation_count"] == 1
            assert during["simulation_snapshot_count"] == 1
            assert during["snapshot_count"] == 1

            sim.release_state(snapshot.snapshot_id)
            sim.destroy()
            after = IsolatedSimulationEnv.metrics(client)
            assert after["simulation_count"] == 0
            assert after["snapshot_count"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_isolated_simulation_qualification_stresses_lifecycle_trajectory_tree_and_parallelism():
    server, port = start_server()
    try:
        with BridgeClient(port=port, timeout=30) as client:
            live = BattleEnv(client)
            live.reset(seed=4040)
            live_before = live.status().state_hash
            config = SimulationQualificationConfig(
                cycles=6,
                branch_repeats=3,
                trajectory_depth=4,
                trajectory_repeats=3,
                tree_depth=2,
                tree_branching=2,
                tree_max_nodes=12,
                parallel_sims=2,
                memory_growth_limit_mb=32,
            )
            report = SimulationQualifier(live, config).run()

            assert report["verified"] is True
            assert report["search_ready"] is True
            assert report["live_battle"]["unchanged"] is True
            assert report["resource_leaks"]["verified"] is True
            assert report["memory"]["stable"] is True
            assert all(phase["verified"] for phase in report["phases"].values())
            assert report["phases"]["quiescence"]["stable_without_commands"] is True
            assert report["phases"]["quiescence"]["stable_after_action"] is True
            assert report["phases"]["quiescence"]["step_reported_hash_consistent"] is True
            assert report["phases"]["quiescence"]["step_immediate_hash_consistent"] is True
            assert (
                report["phases"]["quiescence"]["step_observation_state_hash"]
                == report["phases"]["quiescence"]["step_reported_state_hash"]
                == report["phases"]["quiescence"]["step_immediate_state_hash"]
            )
            assert report["phases"]["quiescence"]["drift_diagnostics"]["drifted"] is False
            assert report["phases"]["quiescence"]["drift_diagnostics"]["semantic_drifted"] is False
            assert report["phases"]["quiescence"]["drift_diagnostics"]["state_differences"] == []
            assert report["phases"]["lifecycle"]["completed_cycles"] == 6
            assert report["phases"]["trajectory"]["generated_steps"] >= 3
            assert report["phases"]["tree"]["deterministic"] is True
            assert report["phases"]["parallel"]["capacity"] == 2
            assert IsolatedSimulationEnv.list_simulations(client)["count"] == 0
            assert IsolatedSimulationEnv.metrics(client)["snapshot_count"] == 0
            assert live.status().state_hash == live_before
    finally:
        server.shutdown()
        server.server_close()


def test_quiescence_rejects_a_step_observation_with_a_stale_control_hash(monkeypatch):
    original_step = FakeBattle.step

    def mismatched_step(self, action, expected=None):
        result = original_step(self, action, expected)
        if result["info"].get("accepted", True):
            result["observation"]["control"]["state_hash"] = "0" * 64
        return result

    monkeypatch.setattr(FakeBattle, "step", mismatched_step)
    server, port = start_server()
    try:
        with BridgeClient(port=port, timeout=30) as client:
            live = BattleEnv(client)
            live.reset(seed=4545)
            report = SimulationQualifier(
                live,
                SimulationQualificationConfig(
                    cycles=1,
                    branch_repeats=2,
                    trajectory_depth=1,
                    trajectory_repeats=2,
                    tree_depth=1,
                    tree_branching=1,
                    tree_max_nodes=2,
                    parallel_sims=1,
                    quiescence_checks=2,
                    quiescence_interval=0.001,
                ),
            ).check_quiescence()

            assert report["verified"] is False
            assert report["stable_after_action"] is False
            assert report["post_action_issue"] == "step_observation_state_hash_mismatch"
            assert report["step_reported_hash_consistent"] is False
            assert report["step_immediate_hash_consistent"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_qualification_can_require_specific_regression_action_families():
    server, port = start_server()
    try:
        with BridgeClient(port=port, timeout=30) as client:
            live = BattleEnv(client)
            live.reset(seed=5050)
            config = SimulationQualificationConfig(
                cycles=1,
                branch_repeats=2,
                trajectory_depth=3,
                trajectory_repeats=2,
                tree_depth=1,
                tree_branching=1,
                tree_max_nodes=4,
                parallel_sims=1,
                required_action_types=("move",),
            )
            report = SimulationQualifier(live, config).run()
            assert report["verified"] is False
            phase = report["phases"]["action_families"]
            assert phase["required_coverage_complete"] is False
            assert phase["required_action_types_missing"] == ["move"]
            assert IsolatedSimulationEnv.list_simulations(client)["count"] == 0
    finally:
        server.shutdown()
        server.server_close()
