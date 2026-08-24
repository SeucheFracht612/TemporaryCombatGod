from __future__ import annotations

import hashlib
import json
import threading
from copy import deepcopy

import pytest

from soc_rl.actions import (
    ACTION_SCHEMA,
    validate_action,
    validate_action_set,
    validate_spell_choice,
    validate_spell_target_options,
)
from soc_rl.client import BridgeClient
from soc_rl.engine_state import SIMULATION_METRICS_SCHEMA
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
from soc_rl.observation import (
    AGENT_OBSERVATION_SCHEMA,
    AgentObservation,
    AgentObservationError,
    owned_agent_observation,
    validate_observation,
    validate_spell_catalog,
    validate_troop_ability_catalog,
)
from soc_rl.protocol import BattleActionSet
from soc_rl.qualification import (
    QUALIFICATION_SCHEMA,
    SimulationQualificationConfig,
    SimulationQualifier,
)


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
            assert isinstance(reset.observation, AgentObservation)
            assert owned_agent_observation(reset.observation) == reset.observation
            catalog = env.spell_catalog()
            assert catalog["catalog_id"] == reset.observation["spell_catalog"]["catalog_id"]
            assert len(catalog["spells"]) == reset.observation["spell_catalog"]["spell_count"]
            ability_catalog = env.troop_ability_catalog()
            assert (
                ability_catalog["catalog_id"]
                == reset.observation["troop_ability_catalog"]["catalog_id"]
            )
            assert (
                len(ability_catalog["abilities"])
                == reset.observation["troop_ability_catalog"]["ability_count"]
            )
            assert reset.observation["schema"] == AGENT_OBSERVATION_SCHEMA
            assert reset.observation["turn"]["turn_index"] == 0
            assert len(reset.observation["troops"]) == 2
            assert len(reset.observation["board"]["cells"]) == 3
            assert reset.observation["result"]["terminal"] is False
            assert reset.observation["result"]["winner_team_ref"] is None
            action_set = env.action_set()
            assert {a["type"] for a in action_set.actions} == {"attack", "end_turn", "use_troop_ability"}
            assert action_set.complete is True
            assert action_set.incomplete_reasons == ()
            assert len(action_set.spell_actions) == 1
            assert action_set.spell_actions[0]["type"] == "cast_spell_choice"
            assert action_set.raw["schema"] == ACTION_SCHEMA
            result = env.step(action_set.actions[0])
            assert result.accepted is True
            assert result.observation["turn"]["turn_index"] == 1
            assert result.observation != reset.observation
            assert result.observation["schema"] == AGENT_OBSERVATION_SCHEMA
            assert result.reward_perspective_team_ref == action_set.team_ref
            assert result.reward_perspective_role == "attacker"
    finally:
        server.shutdown()
        server.server_close()


def test_agent_observation_excludes_control_and_hidden_debug_data():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            observation = env.reset(seed=77).observation
            semantic = observation
            assert "control" not in semantic
            assert "instance_random_seed" not in semantic
            assert "state_hash" not in semantic
            assert "ai" not in semantic
            assert semantic["battle"]["attacking_team_ref"] == semantic["teams"][0][
                "team_ref"
            ]
            assert semantic["teams"][0]["role"] == "attacker"
            assert semantic["troops"][0]["team_ref"] == semantic["teams"][0][
                "team_ref"
            ]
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
    entity_ref = observation["map_entities"][0]["map_entity_ref"]
    assert middle["map_entity_refs"] == [entity_ref]
    assert middle["blocking_map_entity_refs"] == [entity_ref]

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
    with pytest.raises(ValueError, match="unreviewed policy category"):
        validate_observation(hidden)

    mismatched = FakeBattle().observe()
    mismatched["board"]["cells"][1]["blocking_map_entity_refs"] = []
    with pytest.raises(ValueError, match="blocking_map_entity_refs disagree"):
        validate_observation(mismatched)

    bad_terrain = FakeBattle().observe()
    del bad_terrain["board"]["cells"][0]["terrain"]["water_id"]
    with pytest.raises(ValueError, match="missing layer ids"):
        validate_observation(bad_terrain)



def test_spell_semantics_expose_commander_skills_and_unlocked_current_tier():
    observation = FakeBattle().observe()
    validate_observation(observation)

    commander = observation["commanders"][0]
    assert "essence" not in commander
    assert commander["essence_income"] == {"Order": 2}
    assert commander["essence_wallet"] == {
        "Order": 2,
        "Creation": 0,
        "Chaos": 0,
        "Arcana": 0,
        "Destruction": 0,
    }
    assert commander["skills"] == [{"id": 1, "skill": "OrderMagic", "level": 1}]
    assert commander["spellcasting"]["spells"] == [
        {"spell_id": 99, "current_tier": 1, "affordable": True}
    ]
    assert commander["battle_stats"]["spell_damage_power_percent"] == 0

    catalog = FakeBattle().spell_catalog()
    validate_spell_catalog(catalog, observation=observation)
    spell = catalog["spells"][0]
    assert observation["spell_catalog"]["catalog_id"] == catalog["catalog_id"]
    assert observation["spell_catalog"]["spell_count"] == 1
    assert spell["spell"] == "FakeTwoTargetSpell"
    assert spell["converted_cost"] == 1
    assert spell["cost"] == [{"essence_id": 1, "essence": "Order", "amount": 1}]
    profile = spell["tiers"][0]
    assert profile["number"] == 1
    assert profile["effect_type"] == "Summon"
    assert profile["target_type"] == "Tiles"
    assert profile["amount_of_targets"] == 2
    assert observation["completeness"]["spells"] == "catalog_reference_plus_commander_spell_state"
    assert "spells" not in observation["completeness"]["missing"]


def test_spell_semantics_reject_cross_reference_and_cost_inconsistency():
    bad_affordable = FakeBattle().observe()
    bad_affordable["commanders"][0]["spellcasting"]["spells"][0][
        "affordable"
    ] = "yes"
    with pytest.raises(TypeError, match="affordable must be a bool"):
        validate_observation(bad_affordable)

    bad_reference = FakeBattle().observe()
    bad_reference["spell_catalog"]["catalog_id"] = "not-a-hash"
    with pytest.raises(ValueError, match="SHA-256"):
        validate_observation(bad_reference)

    observation = FakeBattle().observe()
    bad_cost = FakeBattle().spell_catalog()
    bad_cost["spells"][0]["converted_cost"] = 2
    with pytest.raises(ValueError, match="converted_cost .* disagrees with cost sum"):
        validate_spell_catalog(bad_cost, observation=observation)

    bad_commander = deepcopy(observation)
    bad_commander["commanders"][0]["spellcasting"]["spells"][0]["spell_id"] = 98
    with pytest.raises(ValueError, match="missing commander-referenced spell ids"):
        validate_spell_catalog(FakeBattle().spell_catalog(), observation=bad_commander)

    duplicate_assignment = FakeBattle().spell_catalog()
    duplicate_assignment["spells"][0]["tiers"].append(
        deepcopy(duplicate_assignment["spells"][0]["tiers"][0])
    )
    with pytest.raises(ValueError, match="sorted unique tier numbers"):
        validate_spell_catalog(duplicate_assignment)



def test_troop_ability_semantics_expose_catalog_and_troop_state():
    observation = FakeBattle().observe()
    validate_observation(observation)

    troop = observation["troops"][0]
    assert troop["troop_ability"] == {
        "ability_id": 12,
        "ability": "FakeFocusedStrike",
        "activated": False,
    }
    assert observation["completeness"]["troop_abilities"] == (
        "catalog_reference_plus_troop_state"
    )
    assert "troop_abilities" not in observation["completeness"]["missing"]

    catalog = FakeBattle().troop_ability_catalog()
    validate_troop_ability_catalog(catalog, observation=observation)
    assert observation["troop_ability_catalog"]["catalog_id"] == catalog["catalog_id"]
    ability = catalog["abilities"][0]
    assert ability["ability_id"] == 12
    assert ability["ability"] == "FakeFocusedStrike"
    assert ability["category"] == "SummonMapEntity"
    assert ability["targeting"] == "EnemyWithinRadius3"
    assert ability["movement_cost"] == 0
    assert ability["ends_turn"] is True
    assert ability["bacterias"] == [
        {
            "bacteria_id": 101,
            "bacteria": "FakeAbilityBuff",
            "duration": {"type_id": 1, "type": "BattleRound", "value": 2},
        }
    ]
    assert ability["summon"] == {
        "kind": "map_entity",
        "blueprint_id": 7,
        "blueprint": "FakeBarrier",
        "scaling_id": 0,
        "scaling": "TroopSize",
        "hp_per_stack_size": 3,
    }


def test_troop_ability_semantics_reject_bad_crossrefs_and_summon_shapes():
    observation = FakeBattle().observe()
    bad_ref = deepcopy(observation)
    bad_ref["troops"][0]["troop_ability"]["ability_id"] = 999
    bad_ref["troops"][0]["troop_ability"]["ability"] = "Unknown"
    catalog = FakeBattle().troop_ability_catalog()
    with pytest.raises(ValueError, match="missing currently referenced ids"):
        validate_troop_ability_catalog(catalog, observation=bad_ref)

    bad_summon = FakeBattle().troop_ability_catalog()
    bad_summon["abilities"][0]["summon"] = None
    with pytest.raises(ValueError, match="requires map_entity summon metadata"):
        validate_troop_ability_catalog(bad_summon, observation=observation)

    inconsistent = FakeBattle().observe()
    inconsistent["completeness"]["troop_abilities"] = "partial"
    with pytest.raises(ValueError, match="missing troop_abilities disagree"):
        validate_observation(inconsistent)

    partial = FakeBattle().observe()
    partial["completeness"]["troop_abilities"] = "partial"
    partial["completeness"]["missing"] = ["troop_abilities"]
    partial["troops"][0]["troop_ability"] = {
        "ability_id": None,
        "ability": None,
        "activated": False,
    }
    validate_observation(partial)


def test_troop_ability_catalog_validates_server_summon_semantics():
    catalog = FakeBattle().troop_ability_catalog()

    map_summon = {
        "ability_id": 13,
        "ability": "FakeBarricade",
        "name_key": "TroopAbilities/FakeBarricade/Name",
        "description_key": "TroopAbilities/FakeBarricade/Description",
        "category_id": 3,
        "category": "SummonMapEntity",
        "targeting_id": 0,
        "targeting": "None",
        "movement_cost": 1,
        "ends_turn": True,
        "can_be_aborted": False,
        "triggers_reload": False,
        "bacterias": [],
        "summon": {
            "kind": "map_entity",
            "blueprint_id": 7,
            "blueprint": "BattlePalisades",
            "scaling_id": 0,
            "scaling": "TroopSize",
            "hp_per_stack_size": 3,
        },
    }
    troop_summon = {
        "ability_id": 14,
        "ability": "FakeSummonTroop",
        "name_key": "TroopAbilities/FakeSummonTroop/Name",
        "description_key": "TroopAbilities/FakeSummonTroop/Description",
        "category_id": 4,
        "category": "SummonTroop",
        "targeting_id": 0,
        "targeting": "None",
        "movement_cost": 1,
        "ends_turn": True,
        "can_be_aborted": False,
        "triggers_reload": False,
        "bacterias": [],
        "summon": {
            "kind": "troop",
            "troop": {
                "faction_index": 2,
                "unit_index": 0,
                "size": 4,
                "upgrade_type": "Vanilla",
            },
        },
    }
    catalog["abilities"].extend([map_summon, troop_summon])
    catalog["abilities"].sort(key=lambda item: item["ability_id"])
    catalog["catalog_id"] = hashlib.sha256(
        json.dumps(
            catalog["abilities"], sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    validate_troop_ability_catalog(catalog)

    wrong_map_shape = deepcopy(catalog)
    wrong_map_shape["abilities"][1]["summon"].pop("scaling")
    with pytest.raises(ValueError, match=r"missing required fields: \['scaling'\]"):
        validate_troop_ability_catalog(wrong_map_shape)

    wrong_troop_shape = deepcopy(catalog)
    wrong_troop_shape["abilities"][2]["summon"]["troop"].pop("size")
    with pytest.raises(ValueError, match=r"missing required fields: \['size'\]"):
        validate_troop_ability_catalog(wrong_troop_shape)


def test_commander_semantics_reject_ambiguous_legacy_essence():
    observation = FakeBattle().observe()
    observation["commanders"][0]["essence"] = {"Order": 2}
    with pytest.raises(ValueError, match="ambiguous legacy essence"):
        validate_observation(observation)


def test_commander_semantics_partial_mode_is_explicit_and_fail_closed():
    partial = FakeBattle().observe()
    partial["completeness"]["commanders"] = "partial"
    partial["completeness"]["missing"] = ["commander_semantics"]
    partial["commanders"][0]["essence_wallet"] = {}
    partial["commanders"][0]["battle_stats"]["offense"] = None
    validate_observation(partial)

    inconsistent = FakeBattle().observe()
    inconsistent["completeness"]["commanders"] = "partial"
    with pytest.raises(ValueError, match="missing commander_semantics disagree"):
        validate_observation(inconsistent)


def test_spell_semantics_partial_mode_is_explicit_and_fail_closed():
    partial = FakeBattle().observe()
    partial["completeness"]["spells"] = "partial"
    partial["completeness"]["missing"] = ["spells"]
    partial["spell_catalog"]["spell_count"] = 0
    partial["commanders"][0]["spellcasting"]["spells"] = []
    validate_observation(partial)

    inconsistent = FakeBattle().observe()
    inconsistent["completeness"]["spells"] = "partial"
    with pytest.raises(ValueError, match="missing spells disagree"):
        validate_observation(inconsistent)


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
    attacker = next(team for team in won["teams"] if team["role"] == "attacker")
    defender = next(team for team in won["teams"] if team["role"] == "defender")
    assert won["result"]["winner_team_ref"] == attacker["team_ref"]
    assert won["result"]["loser_team_ref"] == defender["team_ref"]
    assert won["result"]["winner_role"] == "attacker"
    assert won["result"]["loser_role"] == "defender"
    assert won["result"]["draw"] is False
    assert [entry["outcome"] for entry in won["result"]["outcomes"]] == [
        "victory",
        "defeat",
    ]
    defender_casualties = next(
        entry
        for entry in won["result"]["casualties"]["teams"]
        if entry["role"] == "defender"
    )
    assert defender_casualties["units_before_fight"] == 1
    assert defender_casualties["units_remaining_tracked"] == 0
    assert defender_casualties["units_lost"] == 1

    battle.a_hp = 0
    drawn = battle.observe()
    validate_observation(drawn)
    assert drawn["result"]["draw"] is True
    assert drawn["result"]["winner_team_ref"] is None
    assert drawn["result"]["loser_team_ref"] is None


def test_result_contract_rejects_inconsistent_winner_metadata():
    observation = FakeBattle().observe()
    bad = deepcopy(observation)
    bad["result"]["winner_team_ref"] = bad["teams"][0]["team_ref"]
    bad["result"]["winner_role"] = "attacker"
    with pytest.raises(ValueError, match="non-terminal result cannot name a winner"):
        validate_observation(bad)

    battle = FakeBattle()
    battle.b_hp = 0
    bad = battle.observe()
    bad["result"]["winner_team_ref"], bad["result"]["loser_team_ref"] = (
        bad["result"]["loser_team_ref"],
        bad["result"]["winner_team_ref"],
    )
    bad["result"]["winner_role"] = "defender"
    bad["result"]["loser_role"] = "attacker"
    with pytest.raises(ValueError, match="disagree with team outcomes"):
        validate_observation(bad)

def test_stale_action_is_nonfatal_and_rejected():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=55)
            old = env.action_set()
            env.step(old.actions[0])
            stale = env.step(old.actions[0])
            assert stale.accepted is False
            assert stale.stale_action is True
            assert stale.stale_reason == "decision_point_stale"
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
            assert live.observe()["schema"] == AGENT_OBSERVATION_SCHEMA
            policy_observation = live.policy_observation()
            assert isinstance(policy_observation, AgentObservation)
            assert "control" not in policy_observation
            assert live.observe_raw()["schema"] == "soc-battle-raw/2"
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
            env.step(first_actions.actions[0])
            snapshot = env.save_state()
            assert snapshot.battle_identifier == "fake-battle"

            branch = env.action_set()
            first = env.step(branch.actions[0])
            first_obs = first.observation

            env.load_state(snapshot.snapshot_id)
            branch_again = env.action_set()
            second = env.step(branch_again.actions[0])
            assert second.observation == first_obs
            assert env.release_state(snapshot.snapshot_id) is True
    finally:
        server.shutdown()
        server.server_close()


def test_spell_and_ability_action_schema():
    battle = FakeBattle()
    choice = battle.spell_choice()
    assert "options_rpc" not in choice["targeting"]
    spell = {
        "type": "cast_spell",
        "team_ref": choice["team_ref"],
        "commander_ref": choice["commander_ref"],
        "spell_id": 7,
        "spell": "ExampleSpell",
        "targets": [{"x": 1, "y": 0}, {"x": 2, "y": 0}],
    }
    ability = next(
        action
        for action in battle.action_set()["actions"]
        if action["type"] == "use_troop_ability"
    )
    validate_action(spell)
    validate_action(ability)
    factorized = choice
    validate_spell_choice(factorized)
    validate_action_set(battle.action_set())


def test_action_integer_fields_reject_bools_and_coercible_values():
    battle = FakeBattle()
    attack = deepcopy(battle.action_set()["actions"][0])

    ability = next(
        deepcopy(action)
        for action in battle.action_set()["actions"]
        if action["type"] == "use_troop_ability"
    )
    ability["ability_id"] = True
    with pytest.raises(TypeError, match="ability_id must be an integer"):
        validate_action(ability)

    spell = battle.spell_choice()
    spell["spell_id"] = "99"
    with pytest.raises(TypeError, match="spell_id must be an integer"):
        validate_spell_choice(spell)

    invalid_point = deepcopy(attack)
    invalid_point["target"]["x"] = False
    with pytest.raises(TypeError, match=r"target\.x must be an integer"):
        validate_action(invalid_point)


def test_policy_actions_reject_unknown_top_level_and_nested_metadata() -> None:
    action = FakeBattle().action_set()["actions"][0]
    hidden = deepcopy(action)
    hidden["rng_roll"] = 0.25
    with pytest.raises(ValueError, match="closed contract"):
        validate_action(hidden)

    nested = deepcopy(action)
    nested["target"]["engine_object_id"] = 77
    with pytest.raises(ValueError, match="exactly x and y"):
        validate_action(nested)

    choice = FakeBattle().spell_choice()
    choice["targeting"]["options_rpc"] = "battle.spell_target_options"
    with pytest.raises(ValueError, match="closed contract"):
        validate_spell_choice(choice)


def test_action_and_target_masks_reject_exact_duplicates() -> None:
    action_set = FakeBattle().action_set()
    action_set["actions"].append(deepcopy(action_set["actions"][0]))
    action_set["concrete_count"] += 1
    action_set["count"] += 1
    with pytest.raises(ValueError, match="exact-structurally unique"):
        validate_action_set(action_set)

    target_options = FakeBattle().spell_target_options([])
    target_options["options"].append(deepcopy(target_options["options"][0]))
    with pytest.raises(ValueError, match="exact-structurally unique"):
        validate_spell_target_options(target_options)


def test_action_set_reasons_reject_exception_or_identity_text() -> None:
    action_set = FakeBattle().action_set()
    action_set["complete"] = False
    action_set["incomplete_reasons"] = [
        "spell_validation_unavailable:SecretSpell#37 MissingMethodException"
    ]
    with pytest.raises(ValueError, match="unsupported action-set incomplete reason"):
        validate_action_set(action_set)


def test_action_set_identity_and_completeness_are_fail_closed():
    action_set = FakeBattle().action_set()
    validate_action_set(action_set)

    mismatched_team = deepcopy(action_set)
    mismatched_team["actions"][0]["team_ref"] = FakeBattle().action_set()["actor"][
        "team_ref"
    ]
    with pytest.raises(ValueError, match="team_ref does not match action set actor"):
        validate_action_set(mismatched_team)

    mismatched_troop = deepcopy(action_set)
    mismatched_troop["actions"][0]["troop_ref"] = FakeBattle().action_set()["actor"][
        "troop_ref"
    ]
    with pytest.raises(ValueError, match="troop_ref does not match action set actor"):
        validate_action_set(mismatched_troop)

    mismatched_spell_team = deepcopy(action_set)
    mismatched_spell_team["spell_actions"][0]["team_ref"] = FakeBattle().action_set()[
        "actor"
    ]["team_ref"]
    with pytest.raises(ValueError, match=r"spell_actions\[0\]\.team_ref"):
        validate_action_set(mismatched_spell_team)

    missing_ability_identity = deepcopy(action_set)
    ability = next(
        action
        for action in missing_ability_identity["actions"]
        if action["type"] == "use_troop_ability"
    )
    ability["ability_id"] = None
    # A nullable identity remains representable for a deliberately incomplete mask,
    # but a complete mask must bind the authoritative current ability.
    validate_action(ability)
    with pytest.raises(ValueError, match="require ability_id"):
        validate_action_set(missing_ability_identity)
    missing_ability_identity["complete"] = False
    missing_ability_identity["incomplete_reasons"] = [
        "troop_ability_identity_unavailable"
    ]
    validate_action_set(missing_ability_identity)

    unexplained_partial = deepcopy(action_set)
    unexplained_partial["complete"] = False
    with pytest.raises(ValueError, match="requires at least one incomplete reason"):
        validate_action_set(unexplained_partial)

    bool_count = deepcopy(action_set)
    bool_count["count"] = True
    with pytest.raises(TypeError, match="count must be an integer"):
        validate_action_set(bool_count)

    terminal_set = {
        "schema": ACTION_SCHEMA,
        "actor": {
            "troop_ref": None,
            "team_ref": None,
            "commander_ref": None,
        },
        "complete": True,
        "incomplete_reasons": [],
        "diagnostics": {
            "spell_definitions_seen": 0,
            "spell_validation_calls": 0,
            "spell_target_candidate_checks": 0,
            "troop_ability_validation_calls": 0,
            "action_set_ms": 0.0,
        },
        "concrete_count": 0,
        "spell_action_count": 0,
        "count": 0,
        "actions": [],
        "spell_actions": [],
    }
    validate_action_set(terminal_set)
    terminal_set["actions"] = [deepcopy(action_set["actions"][0])]
    terminal_set["concrete_count"] = 1
    terminal_set["count"] = 1
    with pytest.raises(ValueError, match="without an actor"):
        validate_action_set(terminal_set)


def test_action_set_envelope_actor_and_diagnostics_are_closed() -> None:
    action_set = FakeBattle().action_set()

    for path, field in (
        ((), "engine_hint"),
        (("actor",), "runtime_troop"),
        (("diagnostics",), "exception_message"),
    ):
        invalid = deepcopy(action_set)
        target = invalid
        for component in path:
            target = target[component]
        target[field] = "hidden"
        with pytest.raises(ValueError, match="fields do not match"):
            validate_action_set(invalid)

    null_actor = deepcopy(action_set)
    null_actor["actor"] = None
    with pytest.raises(TypeError, match="actor must be an object"):
        validate_action_set(null_actor)

    terminal_battle = FakeBattle()
    terminal_battle.b_hp = 0
    terminal_action_set = terminal_battle.action_set()
    validate_action_set(terminal_action_set)
    assert terminal_action_set["actor"] == {
        "troop_ref": None,
        "team_ref": None,
        "commander_ref": None,
    }

    for path, field in (
        ((), "diagnostics"),
        (("actor",), "team_ref"),
        (("diagnostics",), "spell_definitions_seen"),
    ):
        invalid = deepcopy(action_set)
        target = invalid
        for component in path:
            target = target[component]
        target.pop(field)
        with pytest.raises(ValueError, match="fields do not match"):
            validate_action_set(invalid)


@pytest.mark.parametrize("value", [True, -1, 0.5, "1"])
def test_action_set_diagnostic_counters_require_nonnegative_integers(value) -> None:
    action_set = FakeBattle().action_set()
    action_set["diagnostics"]["spell_validation_calls"] = value
    expected = "must be nonnegative" if value == -1 else "must be an integer"
    with pytest.raises((TypeError, ValueError), match=expected):
        validate_action_set(action_set)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, "must be a number"),
        ("0.1", "must be a number"),
        (-0.1, "must be nonnegative"),
        (float("inf"), "must be finite"),
        (float("nan"), "must be finite"),
    ],
)
def test_action_set_elapsed_diagnostic_requires_finite_nonnegative_number(
    value, expected
) -> None:
    action_set = FakeBattle().action_set()
    action_set["diagnostics"]["action_set_ms"] = value
    with pytest.raises((TypeError, ValueError), match=expected):
        validate_action_set(action_set)


def test_legal_actions_refuses_an_incomplete_mask():
    raw = FakeBattle().action_set()
    raw["complete"] = False
    raw["incomplete_reasons"] = ["spell_metadata_unavailable"]
    actor = raw["actor"]
    env = LiveBattleEnv(None)  # type: ignore[arg-type]
    env.action_set = lambda: BattleActionSet(  # type: ignore[method-assign]
        troop_ref=actor["troop_ref"],
        team_ref=actor["team_ref"],
        commander_ref=actor["commander_ref"],
        actions=tuple(raw["actions"]),
        spell_actions=tuple(raw["spell_actions"]),
        complete=False,
        incomplete_reasons=("spell_metadata_unavailable",),
        raw=raw,
    )
    with pytest.raises(RuntimeError, match="partial legal actions"):
        env.legal_actions()


def test_observation_integer_fields_reject_bools_instead_of_aliasing_zero_or_one():
    paths = (
        ("board", "width"),
        ("board", "cells", 0, "position", "x"),
        ("teams", 0, "faction_index"),
        ("turn", "turn_index"),
        ("result", "outcomes", 0, "alive_stacks"),
    )
    for path in paths:
        invalid = FakeBattle().observe()
        parent = invalid
        for component in path[:-1]:
            parent = parent[component]
        parent[path[-1]] = False
        with pytest.raises(TypeError, match="must be an integer"):
            validate_observation(invalid)


def test_spell_queries_forward_team_identity_for_live_and_isolated_envs():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            live = BattleEnv(client)
            live.reset(seed=1234)
            with IsolatedSimulationEnv.create_from_live(client) as sim:
                for env in (live, sim):
                    observation = env.observe()
                    action_set = env.action_set()
                    choice = deepcopy(action_set.spell_actions[0])
                    other_team = next(
                        team
                        for team in observation["teams"]
                        if team["team_ref"] != action_set.team_ref
                    )
                    other_commander = next(
                        commander
                        for commander in observation["commanders"]
                        if commander["team_ref"] == other_team["team_ref"]
                    )
                    choice["team_ref"] = other_team["team_ref"]
                    choice["commander_ref"] = other_commander["commander_ref"]

                    options = env.spell_target_options(choice)
                    assert options.stale is True
                    assert options.raw["stale_reason"] == "decision_point_stale"
                    assert "requested_team_ref" not in options.raw

                    resolution = env.resolve_spell_choice(choice)
                    assert resolution.resolved is False
                    assert resolution.stale_action is True
                    assert resolution.stale_reason == "decision_point_stale"
                    assert "requested_team_ref" not in resolution.raw
    finally:
        server.shutdown()
        server.server_close()


def test_fake_step_matches_structured_actor_and_ability_staleness():
    battle = FakeBattle()
    observation = battle.observe()
    action_set = battle.action_set()

    wrong_troop = deepcopy(action_set["actions"][0])
    wrong_troop["troop_ref"] = observation["troops"][1]["troop_ref"]
    with pytest.raises(ValueError, match="illegal troop"):
        battle.step(wrong_troop)

    wrong_team = deepcopy(action_set["actions"][0])
    wrong_team["team_ref"] = observation["teams"][1]["team_ref"]
    with pytest.raises(ValueError, match="illegal action"):
        battle.step(wrong_team)

    ability = next(
        deepcopy(action)
        for action in action_set["actions"]
        if action["type"] == "use_troop_ability"
    )
    ability["ability_id"] = 13
    rejected = battle.step(ability)
    assert rejected["accepted"] is False
    assert rejected["stale_action"] is True
    assert rejected["stale_reason"] == "decision_point_stale"
    assert "current_ability_id" not in rejected
    assert "requested_ability_id" not in rejected

    compatible_ability = deepcopy(ability)
    compatible_ability["ability_id"] = None
    accepted = battle.step(compatible_ability)
    assert accepted["accepted"] is True

    battle.a_hp = 0
    terminal = battle.step(action_set["actions"][0])
    assert terminal["terminated"] is True
    assert terminal["stale_reason"] == "battle_terminal"



def test_spell_resolution_stale_is_structured_not_exceptional():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=1234)
            old = env.action_set()
            spell_choice = deepcopy(old.spell_actions[0])
            # Advance the battle after the choice and decision lease were obtained.
            env.step(old.actions[0])
            resolution = env.try_resolve_spell_action(spell_choice)
            assert resolution.resolved is False
            assert resolution.action is None
            assert resolution.stale_action is True
            assert resolution.stale_reason == "decision_point_stale"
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
            spell_choice = deepcopy(action_set.spell_actions[0])
            resolution = env.try_resolve_spell_action(
                spell_choice,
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
                max_nodes=64,
                timeout=0.5,
            )

            assert resolution.resolved is True
            assert resolution.stale_action is False
            assert resolution.resolution_exhausted is False
            assert resolution.action is not None
            assert resolution.action["type"] == "cast_spell"
            assert len(resolution.action["targets"]) == 2
            assert resolution.raw["schema"] == "soc-spell-targets/1"
    finally:
        server.shutdown()
        server.server_close()


def test_spell_and_troop_ability_are_branch_deterministic_in_simulation_contract():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            env = BattleEnv(client)
            env.reset(seed=2028)
            base_hash = env.status().state_hash
            action_set = env.action_set()

            ability = next(
                action
                for action in action_set.actions
                if action["type"] == "use_troop_ability"
            )
            spell_resolution = env.resolve_spell_choice(
                action_set.spell_actions[0],
            )
            assert spell_resolution.action is not None

            ability_result = env.check_branch_determinism(
                ability,
                repeats=4,
            )
            spell_result = env.check_branch_determinism(
                spell_resolution.action,
                repeats=4,
            )

            assert ability_result.deterministic is True
            assert spell_result.deterministic is True
            assert ability_result.base_restored is True
            assert spell_result.base_restored is True
            assert len(set(ability_result.successor_hashes)) == 1
            assert len(set(spell_result.successor_hashes)) == 1
            assert env.status().state_hash == base_hash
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
            env.step(old.actions[0])

            resolution = env.resolve_spell_choice(old.spell_actions[0])

            assert resolution.resolved is False
            assert resolution.action is None
            assert resolution.stale_action is True
            assert resolution.stale_reason == "decision_point_stale"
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

                sim_observation = sim.observe()
                sim_catalog = sim.spell_catalog()
                assert sim_catalog["catalog_id"] == sim_observation["spell_catalog"]["catalog_id"]
                sim_ability_catalog = sim.troop_ability_catalog()
                assert (
                    sim_ability_catalog["catalog_id"]
                    == sim_observation["troop_ability_catalog"]["catalog_id"]
                )

                action_set = sim.action_set()
                assert action_set.complete is True
                attack = next(a for a in action_set.actions if a["type"] == "attack")

                branch = sim.check_branch_determinism(
                    attack,
                    repeats=4,
                )
                assert branch.deterministic is True
                assert branch.base_restored is True
                assert len(set(branch.successor_hashes)) == 1
                assert live.status().state_hash == live_before

                # Controller-side exact replay invalidates decision authority.  A
                # policy step must acquire a fresh observation/action lease.
                sim.observe()
                refreshed_actions = sim.action_set()
                attack = next(
                    action
                    for action in refreshed_actions.actions
                    if action["type"] == "attack"
                )
                sim_before = sim.status().state_hash
                step = sim.step(attack)
                assert step.accepted is True
                assert step.observation["schema"] == AGENT_OBSERVATION_SCHEMA
                assert sim.status().state_hash != sim_before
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
            assert before["schema"] == SIMULATION_METRICS_SCHEMA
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
            assert report["configured_checks_passed"] is True
            assert report["search_ready"] is False
            assert report["canonical_search_ready_profile_met"] is False
            assert "cycles" in report["search_ready_profile"]["unmet_requirements"]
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
            assert report["phases"]["trajectory"]["restore_probe_verified"] is True
            assert (
                report["phases"]["trajectory"]["query_sequence_probes_verified"]
                is True
            )
            assert report["trajectory_action_types_qualified"]
            assert set(report["run_action_types_qualified"]) == (
                set(report["root_action_types_qualified"])
                | set(report["trajectory_action_types_qualified"])
                | set(report["tree_action_types_qualified"])
            )
            assert report["global_regression_coverage_complete"] is None
            assert report["global_regression_coverage_status"] == (
                "not_assessed_by_single_position_run"
            )
            assert report["phases"]["tree"]["deterministic"] is True
            assert report["phases"]["tree"]["stress_complete"] is True
            tree_edge = next(
                item
                for item in report["phases"]["tree"]["first"]["signature"]
                if item.get("accepted") is True
            )
            assert {
                "state_hash",
                "semantic_hash",
                "reward",
                "terminated",
                "truncated",
                "accepted",
            } <= set(tree_edge)
            assert report["phases"]["parallel"]["capacity"] == 2
            assert IsolatedSimulationEnv.list_simulations(client)["count"] == 0
            assert IsolatedSimulationEnv.metrics(client)["snapshot_count"] == 0
            assert live.status().state_hash == live_before
    finally:
        server.shutdown()
        server.server_close()


def test_quiescence_rejects_a_transition_with_forbidden_policy_metadata(monkeypatch):
    original_step = FakeBattle.step

    def mismatched_step(self, action, expected=None):
        result = original_step(self, action, expected)
        if result.get("accepted", True):
            result["observation"]["state_hash"] = "0" * 64
        return result

    monkeypatch.setattr(FakeBattle, "step", mismatched_step)
    server, port = start_server()
    try:
        with BridgeClient(port=port, timeout=30) as client:
            live = BattleEnv(client)
            live.reset(seed=4545)
            with pytest.raises(
                AgentObservationError,
                match="AgentObservation is unavailable; details redacted",
            ):
                SimulationQualifier(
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
    finally:
        server.shutdown()
        server.server_close()


def test_canonical_configuration_does_not_override_insufficient_runtime_evidence():
    server, port = start_server()
    try:
        with BridgeClient(port=port, timeout=30) as client:
            live = BattleEnv(client)
            live.reset(seed=4949)

            report = SimulationQualifier(live, SimulationQualificationConfig()).run()

            assert report["schema"] == QUALIFICATION_SCHEMA
            assert report["configured_checks_passed"] is True
            assert report["canonical_search_ready_configuration_met"] is True
            assert report["canonical_search_ready_evidence_met"] is False
            assert report["canonical_search_ready_profile_met"] is False
            assert report["search_ready"] is False
            assert report["search_ready_profile"]["unmet_requirements"] == [
                "trajectory_generated_steps"
            ]
            assert report["global_regression_coverage_complete"] is None
            assert report["global_regression_coverage_status"] == (
                "not_assessed_by_single_position_run"
            )
    finally:
        server.shutdown()
        server.server_close()


def test_terminal_one_step_trajectory_does_not_satisfy_multi_step_qualification(monkeypatch):
    original_reset = FakeBattle.reset

    def reset_to_one_hit_battle(self, seed):
        original_reset(self, seed)
        self.a_hp = 1
        self.b_hp = 1
        return self.observe()

    monkeypatch.setattr(FakeBattle, "reset", reset_to_one_hit_battle)
    server, port = start_server()
    try:
        with BridgeClient(port=port, timeout=30) as client:
            live = BattleEnv(client)
            live.reset(seed=4950)
            report = SimulationQualifier(
                live,
                SimulationQualificationConfig(
                    cycles=1,
                    branch_repeats=2,
                    trajectory_depth=8,
                    trajectory_repeats=2,
                    tree_depth=1,
                    tree_branching=1,
                    tree_max_nodes=2,
                    parallel_sims=1,
                    quiescence_checks=2,
                    quiescence_interval=0.001,
                ),
            ).run()

            trajectory = report["phases"]["trajectory"]
            assert trajectory["generated_steps"] == 1
            assert trajectory["ended_terminal"] is True
            assert trajectory["minimum_steps_required"] == 3
            assert trajectory["deterministic"] is True
            assert trajectory["verified"] is False
            assert report["configured_checks_passed"] is False
            assert report["search_ready"] is False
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
            assert report["configured_correctness_checks_passed"] is True
            assert report["required_action_coverage_complete"] is False
            assert report["required_action_types_missing"] == ["move"]
            phase = report["phases"]["action_families"]
            assert phase["required_coverage_complete"] is False
            assert phase["required_action_types_missing"] == ["move"]
            assert IsolatedSimulationEnv.list_simulations(client)["count"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_observation_profiler_is_available_for_live_and_isolated_simulation():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            live = LiveBattleEnv(client)
            live_profile = live.observation_profile(samples=3)
            assert live_profile["schema"] == "soc-observation-profile/0.5.2.5"
            assert live_profile["samples"] == 3
            assert "stable_pass" in live_profile["summary"]

            with IsolatedSimulationEnv.create_from_live(client) as sim:
                sim_profile = sim.observation_profile(samples=2)
                assert sim_profile["schema"] == "soc-observation-profile/0.5.2.5"
                assert sim_profile["samples"] == 2
                assert "commanders" in sim_profile["summary"]["stable_pass"]
    finally:
        server.shutdown()
        server.server_close()


def test_isolated_step_profiler_restores_root_and_reports_stage_timings():
    server, port = start_server()
    try:
        with BridgeClient(port=port) as client:
            BattleEnv(client).reset(seed=6060)
            with IsolatedSimulationEnv.create_from_live(client) as sim:
                before = sim.status().state_hash
                action_set = sim.action_set()
                action = min(
                    action_set.actions,
                    key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")),
                )
                profile = sim.step_profile(
                    action,
                    samples=3,
                )
                assert profile["schema"] == "soc-simulation-step-profile/0.5.3.2"
                assert profile["samples"] == 3
                assert len(profile["captures"]) == 3
                assert "settle" in profile["summary"]
                assert "network_cleanup" in profile["summary"]
                assert sim.status().state_hash == before
    finally:
        server.shutdown()
        server.server_close()
