from __future__ import annotations

import base64
import hashlib
import json
from copy import deepcopy
from dataclasses import fields, is_dataclass
from typing import Any, Mapping

import pytest

from soc_rl.actions import (
    ACTION_SCHEMA,
    SPELL_CHOICE_TYPE,
    SPELL_TARGET_SCHEMA,
    validate_action,
    validate_action_set,
    validate_spell_choice,
    validate_spell_target_options,
)
from soc_rl.agents.contracts import (
    AGENT_EPISODE_SCHEMA,
    AGENT_STEP_RESULT_SCHEMA,
    AGENT_TRANSITION_SCHEMA,
    LEGAL_ACTION_SET_SCHEMA,
    LEGAL_TARGET_OPTIONS_SCHEMA,
    AgentStepResult,
    EpisodeRecord,
    LegalActionSet,
    LegalTargetOptions,
    StaleAttemptRecord,
    TargetSelectionRecord,
    TransitionRecord,
)
from soc_rl.fake_bridge import FakeBattle
from soc_rl.engine_state import (
    ENGINE_STATE_HASH_SCHEMA,
    SANITIZED_TRANSITION_SCHEMA,
    FairStochasticActionOutcomes,
    FairStochasticOutcome,
    SanitizedTransitionOutcome,
)
from soc_rl.observation import (
    AGENT_OBSERVATION_SCHEMA,
    OBSERVATION_SCHEMA,
    SPELL_CATALOG_SCHEMA,
    TROOP_ABILITY_CATALOG_SCHEMA,
    AgentObservation,
    IncompleteAgentObservationError,
    owned_agent_observation,
    policy_view,
    validate_spell_catalog,
    validate_observation,
    validate_troop_ability_catalog,
)


def _ref(prefix: str, number: int) -> str:
    payload = base64.urlsafe_b64encode(number.to_bytes(16, "big")).decode("ascii")
    return prefix + payload.rstrip("=")


TEAM_A = _ref("tm_", 1)
TEAM_B = _ref("tm_", 2)
TROOP_A = _ref("tr_", 10)
TROOP_B = _ref("tr_", 11)
COMMANDER_A = _ref("cmd_", 20)
COMMANDER_B = _ref("cmd_", 21)
DECISION_TOKEN = "dec_AAECAwQFBgcICQoLDA0ODw"


def _opaque_observation(*, terminal: bool = False) -> dict[str, Any]:
    battle = FakeBattle()
    if terminal:
        battle.b_hp = 0
    observation = deepcopy(battle.observe())

    # The fake bridge itself now produces final opaque refs.  Rebind its fresh
    # CSPRNG values to deterministic, still-canonical test refs so assertions can
    # exercise cross-object relationships without depending on ref text.
    if "attacking_team_ref" in observation["battle"]:
        teams_by_role = {team["role"]: team for team in observation["teams"]}
        replacements = {
            teams_by_role["attacker"]["team_ref"]: TEAM_A,
            teams_by_role["defender"]["team_ref"]: TEAM_B,
            observation["troops"][0]["troop_ref"]: TROOP_A,
            observation["troops"][1]["troop_ref"]: TROOP_B,
            observation["commanders"][0]["commander_ref"]: COMMANDER_A,
            observation["commanders"][1]["commander_ref"]: COMMANDER_B,
            observation["map_entities"][0]["map_entity_ref"]: _ref("ent_", 30),
        }

        def replace_refs(value: object) -> object:
            if type(value) is str:
                return replacements.get(value, value)
            if isinstance(value, list):
                return [replace_refs(child) for child in value]
            if isinstance(value, dict):
                return {key: replace_refs(child) for key, child in value.items()}
            return value

        rebound = replace_refs(observation)
        assert isinstance(rebound, dict)
        rebound["control"]["decision_token"] = (
            None if terminal else DECISION_TOKEN
        )
        return rebound

    team_refs = {0: TEAM_A, 1: TEAM_B}
    troop_refs = {0: TROOP_A, 1: TROOP_B}
    commander_refs = {10: COMMANDER_A, 11: COMMANDER_B}
    commander_by_team = {0: COMMANDER_A, 1: COMMANDER_B}
    entity_refs = {
        entity["id"]: _ref("ent_", 30 + int(entity["id"]))
        for entity in observation["map_entities"]
    }

    observation["schema"] = OBSERVATION_SCHEMA
    observation["control"]["decision_token"] = None if terminal else DECISION_TOKEN
    observation["spell_catalog"]["schema"] = SPELL_CATALOG_SCHEMA
    observation["troop_ability_catalog"]["schema"] = TROOP_ABILITY_CATALOG_SCHEMA
    battle_section = observation["battle"]
    battle_section["attacking_team_ref"] = team_refs[
        battle_section.pop("attacking_team_id")
    ]
    battle_section["defending_team_ref"] = team_refs[
        battle_section.pop("defending_team_id")
    ]

    turn = observation["turn"]
    active_team_id = turn.pop("active_team_id")
    active_troop_id = turn.pop("active_troop_id")
    turn["active_team_ref"] = (
        None if active_team_id is None else team_refs[active_team_id]
    )
    turn["active_troop_ref"] = (
        None if active_troop_id is None else troop_refs[active_troop_id]
    )

    for team in observation["teams"]:
        team["team_ref"] = team_refs[team.pop("id")]
    for commander in observation["commanders"]:
        commander_id = commander.pop("id")
        team_id = commander.pop("team_id")
        commander["commander_ref"] = commander_refs[commander_id]
        commander["team_ref"] = team_refs[team_id]
        commander["commander_definition"] = commander.pop("reference")
        spellcasting = commander["spellcasting"]
        if "spells" not in spellcasting:
            unlocked = spellcasting.pop("unlocked_spell_ids")
            affordable = set(spellcasting.pop("affordable_spell_ids"))
            spellcasting["spells"] = [
                {
                    "spell_id": spell_id,
                    "current_tier": 1,
                    "affordable": spell_id in affordable,
                }
                for spell_id in unlocked
            ]
    for troop in observation["troops"]:
        troop_id = troop.pop("id")
        team_id = troop.pop("team_id")
        troop["troop_ref"] = troop_refs[troop_id]
        troop["team_ref"] = team_refs[team_id]
        troop["commander_ref"] = commander_by_team[team_id]
        troop["troop_definition"] = troop.pop("reference")

    for cell in observation["board"]["cells"]:
        occupant = cell.pop("occupant_troop_id")
        cell["occupant_troop_ref"] = (
            None if occupant is None else troop_refs[occupant]
        )
        for old, new in (
            ("map_entity_ids", "map_entity_refs"),
            ("blocking_map_entity_ids", "blocking_map_entity_refs"),
            ("interaction_map_entity_ids", "interaction_map_entity_refs"),
        ):
            cell[new] = [entity_refs[value] for value in cell.pop(old)]

    for entry in observation["initiative"]:
        entry["troop_ref"] = troop_refs[entry.pop("troop_id")]
    for entity in observation["map_entities"]:
        entity_ref = entity_refs[entity.pop("id")]
        owner = entity.pop("owner_team_id")
        entity["map_entity_ref"] = entity_ref
        entity["owner_team_ref"] = None if owner is None else team_refs[owner]

    result = observation["result"]
    for old, new in (
        ("winner_team_id", "winner_team_ref"),
        ("loser_team_id", "loser_team_ref"),
    ):
        value = result.pop(old)
        result[new] = None if value is None else team_refs[value]
    role_by_ref = {TEAM_A: "attacker", TEAM_B: "defender"}
    result["winner_role"] = (
        None
        if result["winner_team_ref"] is None
        else role_by_ref[result["winner_team_ref"]]
    )
    result["loser_role"] = (
        None
        if result["loser_team_ref"] is None
        else role_by_ref[result["loser_team_ref"]]
    )
    for outcome in result["outcomes"]:
        outcome["team_ref"] = team_refs[outcome.pop("team_id")]
    for casualty in result["casualties"]["teams"]:
        casualty["team_ref"] = team_refs[casualty.pop("team_id")]
        casualty["role"] = role_by_ref[casualty["team_ref"]]
    return observation


def _actor() -> dict[str, str]:
    return {
        "troop_ref": TROOP_A,
        "team_ref": TEAM_A,
        "commander_ref": COMMANDER_A,
    }


def _wait() -> dict[str, Any]:
    return {"type": "wait", "troop_ref": TROOP_A, "team_ref": TEAM_A}


def _spell_choice() -> dict[str, Any]:
    return {
        "type": SPELL_CHOICE_TYPE,
        "team_ref": TEAM_A,
        "commander_ref": COMMANDER_A,
        "spell_id": 99,
        "spell": "FakeTwoTargetSpell",
        "targeting": {
            "mode": "factorized",
            "target_count": 2,
            "target_type": "Tiles",
            "effect_type": "Summon",
            "initial_option_count": 3,
        },
    }


def _catalog_id(entries: list[dict[str, Any]]) -> str:
    payload = json.dumps(
        entries,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _static_spell_catalog() -> dict[str, Any]:
    spells = [
        {
            "spell_id": 99,
            "spell": "FakeBolt",
            "name_key": "Spells/FakeBolt/Name",
            "description_key": "Spells/FakeBolt/Description",
            "converted_cost": 1,
            "cost": [{"essence_id": 1, "essence": "Order", "amount": 1}],
            "tiers": [
                {
                    "number": 1,
                    "effect_type": "AddBacteria",
                    "target_type": "Enemy",
                    "instant": False,
                    "amount_of_targets": 1,
                    "circle_radius": 1,
                    "include_tiles_occupied_by_troops": False,
                    "chain_times": 0,
                    "chain_distance": 0,
                    "relative_target_tiles": [{"x": 0, "y": 0}],
                    "target_bacteria": None,
                    "teleport": None,
                    "summon": None,
                    "bacterias": [
                        {
                            "bacteria_id": 1,
                            "bacteria": "FakeSpellDamage",
                            "duration": {
                                "type_id": 0,
                                "type": "Once",
                                "value": 0,
                            },
                        }
                    ],
                }
            ],
        }
    ]
    return {
        "schema": SPELL_CATALOG_SCHEMA,
        "catalog_id": _catalog_id(spells),
        "complete": True,
        "spells": spells,
    }


def _static_ability_catalog() -> dict[str, Any]:
    abilities = [
        {
            "ability_id": 12,
            "ability": "FakeSummon",
            "name_key": "TroopAbilities/FakeSummon/Name",
            "description_key": "TroopAbilities/FakeSummon/Description",
            "category_id": 3,
            "category": "SummonMapEntity",
            "targeting_id": 1,
            "targeting": "AnyHex",
            "movement_cost": 0,
            "ends_turn": True,
            "can_be_aborted": False,
            "triggers_reload": False,
            "bacterias": [],
            "summon": {
                "kind": "map_entity",
                "blueprint_id": 7,
                "blueprint": "FakeTotem",
                "scaling_id": 0,
                "scaling": "TroopSize",
                "hp_per_stack_size": 2,
            },
        }
    ]
    return {
        "schema": TROOP_ABILITY_CATALOG_SCHEMA,
        "catalog_id": _catalog_id(abilities),
        "complete": True,
        "abilities": abilities,
    }


def _action_set(
    *,
    actions: list[dict[str, Any]] | None = None,
    spell_actions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    actions = [_wait()] if actions is None else actions
    spell_actions = [] if spell_actions is None else spell_actions
    return {
        "schema": ACTION_SCHEMA,
        "actor": _actor(),
        "complete": True,
        "incomplete_reasons": [],
        "diagnostics": {
            "spell_definitions_seen": 1,
            "spell_validation_calls": 1,
            "spell_target_candidate_checks": 3,
            "troop_ability_validation_calls": 1,
            "action_set_ms": 0.25,
        },
        "concrete_count": len(actions),
        "spell_action_count": len(spell_actions),
        "count": len(actions) + len(spell_actions),
        "actions": actions,
        "spell_actions": spell_actions,
    }


def test_full_opaque_observation_projects_owned_closed_policy_schema() -> None:
    wire = _opaque_observation()
    validate_observation(wire)
    projected = policy_view(wire)

    assert isinstance(projected, AgentObservation)
    assert projected.contract_schema == AGENT_OBSERVATION_SCHEMA
    assert projected["schema"] == AGENT_OBSERVATION_SCHEMA
    assert "control" not in projected
    assert "completeness" not in projected
    assert projected["teams"][0]["team_ref"] == TEAM_A
    assert projected["teams"][1]["team_ref"] == TEAM_B
    assert projected["commanders"][0]["spellcasting"]["spells"] == [
        {"spell_id": 99, "current_tier": 1, "affordable": True}
    ]
    owned = owned_agent_observation(projected)
    owned["troops"][0]["stack_size"] = 999
    assert projected["troops"][0]["stack_size"] != 999


def test_static_catalogs_are_closed_control_free_and_cross_bound() -> None:
    observation = _opaque_observation()
    spell_catalog = _static_spell_catalog()
    ability_catalog = _static_ability_catalog()
    observation["spell_catalog"].update(
        catalog_id=spell_catalog["catalog_id"],
        spell_count=len(spell_catalog["spells"]),
    )
    observation["troop_ability_catalog"].update(
        catalog_id=ability_catalog["catalog_id"],
        ability_count=len(ability_catalog["abilities"]),
    )

    validate_spell_catalog(spell_catalog, observation=observation)
    validate_troop_ability_catalog(ability_catalog, observation=observation)
    assert "control" not in spell_catalog
    assert "control" not in ability_catalog
    assert spell_catalog["spells"][0]["tiers"][0]["number"] == 1
    assert ability_catalog["abilities"][0]["summon"]["blueprint_id"] == 7


def test_static_catalogs_reject_dynamic_assignments_legacy_names_and_bad_digest() -> None:
    spell_catalog = _static_spell_catalog()
    leaked = deepcopy(spell_catalog)
    leaked["control"] = {"battle_identifier": "private"}
    with pytest.raises(ValueError, match="unknown fields"):
        validate_spell_catalog(leaked)

    dynamic = deepcopy(spell_catalog)
    dynamic["spells"][0]["current_tiers"] = [
        {"tier": dynamic["spells"][0]["tiers"][0], "commander_ids": [10]}
    ]
    with pytest.raises(ValueError, match="unknown fields"):
        validate_spell_catalog(dynamic)

    bad_digest = deepcopy(spell_catalog)
    bad_digest["spells"][0]["spell"] = "ChangedWithoutDigest"
    with pytest.raises(ValueError, match="canonical static entries"):
        validate_spell_catalog(bad_digest)

    ability_catalog = _static_ability_catalog()
    legacy_summon = deepcopy(ability_catalog)
    summon = legacy_summon["abilities"][0]["summon"]
    summon["map_entity_id"] = summon.pop("blueprint_id")
    with pytest.raises(ValueError, match="missing required fields"):
        validate_troop_ability_catalog(legacy_summon)


def test_static_spell_catalog_checks_visible_current_tier_without_refs() -> None:
    observation = _opaque_observation()
    catalog = _static_spell_catalog()
    observation["spell_catalog"].update(
        catalog_id=catalog["catalog_id"], spell_count=1
    )
    observation["commanders"][0]["spellcasting"]["spells"][0][
        "current_tier"
    ] = 2

    with pytest.raises(ValueError, match="missing active tiers"):
        validate_spell_catalog(catalog, observation=observation)


def test_partial_opaque_wire_never_becomes_an_agent_observation() -> None:
    observation = _opaque_observation()
    observation["completeness"]["terrain"] = "partial"
    observation["completeness"]["missing"] = ["terrain_layers"]
    validate_observation(observation)
    with pytest.raises(IncompleteAgentObservationError) as caught:
        policy_view(observation)
    assert caught.value.reasons == ("terrain_layers",)


def test_all_pre_cutover_core_schemas_fail_closed() -> None:
    observation = _opaque_observation()
    observation["schema"] = "soc-battle/0.5.3"
    with pytest.raises(ValueError, match="unsupported observation schema"):
        validate_observation(observation)

    projected = dict(policy_view(_opaque_observation()))
    projected["schema"] = "soc-agent-observation/1"
    with pytest.raises(ValueError):
        owned_agent_observation(projected)

    action_set = _action_set()
    action_set["schema"] = "soc-actions/0.4.2-factorized2"
    with pytest.raises(ValueError, match="unsupported action schema"):
        validate_action_set(action_set)

    target_options = {
        "schema": "soc-spell-targets/0.4.2-factorized1",
        "actor": _actor(),
        "spell_id": 99,
        "stale": True,
        "stale_reason": "decision_point_stale",
        "complete": False,
        "can_cast": False,
        "options_complete": False,
        "selected_targets": [],
        "options": [],
    }
    with pytest.raises(ValueError, match="unsupported spell-target schema"):
        validate_spell_target_options(target_options)

    with pytest.raises(ValueError, match="unsupported legal-action schema"):
        LegalActionSet(actions=(), spell_actions=(), schema="soc-agent-legal-actions/0.2")
    with pytest.raises(ValueError, match="unsupported legal-target schema"):
        LegalTargetOptions(
            spell_id=99,
            target_count=1,
            target_index=0,
            selected_targets=(),
            options=(),
            complete=False,
            can_cast=False,
            schema="soc-agent-legal-targets/0.2",
        )


@pytest.mark.parametrize(
    ("path", "value"),
    (
        (("teams", 0, "team_ref"), 0),
        (("teams", 0, "team_ref"), True),
        (("teams", 0, "team_ref"), TROOP_A),
        (("troops", 0, "troop_ref"), TEAM_A),
        (("troops", 0, "commander_ref"), TROOP_A),
        (("commanders", 0, "commander_ref"), TEAM_A),
        (("map_entities", 0, "map_entity_ref"), COMMANDER_A),
        (("control", "decision_token"), "dec_not-canonical"),
    ),
)
def test_observation_rejects_noncanonical_and_wrong_kind_refs(
    path: tuple[object, ...], value: object
) -> None:
    observation = _opaque_observation()
    target: Any = observation
    for component in path[:-1]:
        target = target[component]
    target[path[-1]] = value
    with pytest.raises((TypeError, ValueError)):
        validate_observation(observation)


@pytest.mark.parametrize(
    ("path", "legacy_field", "value"),
    (
        (("battle",), "attacking_team_id", 0),
        (("turn",), "active_troop_id", 0),
        (("teams", 0), "id", 0),
        (("troops", 0), "team_id", 0),
        (("troops", 0), "reference", "legacy"),
        (("commanders", 0), "id", 10),
        (("board", "cells", 0), "occupant_troop_id", 0),
        (("map_entities", 0), "owner_team_id", 0),
        (("result",), "winner_team_id", None),
        (("result", "casualties", "teams", 0), "team_id", 0),
    ),
)
def test_observation_explicitly_rejects_legacy_dynamic_fields(
    path: tuple[object, ...], legacy_field: str, value: object
) -> None:
    observation = _opaque_observation()
    target: Any = observation
    for component in path:
        target = target[component]
    target[legacy_field] = value
    with pytest.raises(ValueError, match="fields outside"):
        validate_observation(observation)


def test_observation_cross_validates_refs_roles_and_relations() -> None:
    mutations = []
    wrong_active_team = _opaque_observation()
    wrong_active_team["turn"]["active_team_ref"] = TEAM_B
    mutations.append(wrong_active_team)
    wrong_occupancy = _opaque_observation()
    wrong_occupancy["board"]["cells"][0]["occupant_troop_ref"] = None
    mutations.append(wrong_occupancy)
    wrong_commander_team = _opaque_observation()
    wrong_commander_team["troops"][0]["commander_ref"] = COMMANDER_B
    mutations.append(wrong_commander_team)
    wrong_initiative = _opaque_observation()
    wrong_initiative["initiative"][0]["troop_ref"] = _ref("tr_", 999)
    mutations.append(wrong_initiative)
    wrong_role = _opaque_observation()
    wrong_role["result"]["outcomes"][0]["role"] = "defender"
    mutations.append(wrong_role)
    half_winner = _opaque_observation(terminal=True)
    half_winner["result"]["winner_role"] = None
    mutations.append(half_winner)

    for observation in mutations:
        with pytest.raises((TypeError, ValueError)):
            validate_observation(observation)


def test_decision_token_and_terminal_actor_nullability_are_closed() -> None:
    terminal = _opaque_observation(terminal=True)
    validate_observation(terminal)
    assert terminal["control"]["decision_token"] is None
    assert terminal["turn"]["active_team_ref"] is None
    assert terminal["turn"]["active_troop_ref"] is None

    invalid_terminal = _opaque_observation(terminal=True)
    invalid_terminal["control"]["decision_token"] = DECISION_TOKEN
    with pytest.raises(ValueError, match="decision_token must be null"):
        validate_observation(invalid_terminal)

    invalid_active = _opaque_observation()
    invalid_active["control"]["decision_token"] = None
    with pytest.raises(ValueError, match="requires control.decision_token"):
        validate_observation(invalid_active)

    missing_terminal_field = _opaque_observation(terminal=True)
    missing_terminal_field["control"].pop("decision_token")
    with pytest.raises(ValueError, match="missing required fields"):
        validate_observation(missing_terminal_field)


def test_policy_projection_contains_no_control_or_legacy_dynamic_identity_keys() -> None:
    projected = policy_view(_opaque_observation())
    forbidden = {
        "control",
        "completeness",
        "battle_identifier",
        "state_hash",
        "decision_token",
        "attacking_team_id",
        "defending_team_id",
        "active_team_id",
        "active_troop_id",
        "occupant_troop_id",
        "owner_team_id",
        "winner_team_id",
        "loser_team_id",
        "troop_id",
        "team_id",
        "commander_id",
        "map_entity_id",
    }

    def scan(value: object) -> None:
        if isinstance(value, Mapping):
            assert not forbidden.intersection(value)
            for child in value.values():
                scan(child)
        elif isinstance(value, list):
            for child in value:
                scan(child)

    scan(projected)


def test_ref_text_order_is_never_a_public_ordering_requirement() -> None:
    observation = _opaque_observation()
    high_team = _ref("tm_", (1 << 128) - 1)
    low_team = _ref("tm_", 0)

    def replace(value: object) -> object:
        if type(value) is str:
            return {TEAM_A: high_team, TEAM_B: low_team}.get(value, value)
        if isinstance(value, list):
            return [replace(child) for child in value]
        if isinstance(value, dict):
            return {key: replace(child) for key, child in value.items()}
        return value

    randomized = replace(observation)
    assert isinstance(randomized, dict)
    validate_observation(randomized)
    projected = policy_view(randomized)
    assert projected["teams"][0]["team_ref"] == high_team
    assert projected["teams"][1]["team_ref"] == low_team


@pytest.mark.parametrize(
    "action",
    (
        {"type": "move", "troop_ref": TROOP_A, "team_ref": TEAM_A, "to": {"x": 1, "y": 0}},
        {"type": "attack", "troop_ref": TROOP_A, "team_ref": TEAM_A, "target": {"x": 2, "y": 0}},
        _wait(),
        {"type": "end_turn", "troop_ref": TROOP_A, "team_ref": TEAM_A},
        {
            "type": "cast_spell",
            "team_ref": TEAM_A,
            "commander_ref": COMMANDER_A,
            "spell_id": 99,
            "spell": "FakeTwoTargetSpell",
            "targets": [{"x": 0, "y": 0}, {"x": 1, "y": 0}],
        },
        {
            "type": "use_troop_ability",
            "troop_ref": TROOP_A,
            "team_ref": TEAM_A,
            "ability_id": 12,
            "ability": "FakeFocusedStrike",
            "target": {"x": 2, "y": 0},
        },
    ),
)
def test_all_concrete_action_families_use_opaque_actor_refs(
    action: dict[str, Any]
) -> None:
    validate_action(action)


def test_action_set_and_spell_choice_are_closed_and_actor_bound() -> None:
    choice = _spell_choice()
    validate_spell_choice(choice)
    action_set = _action_set(spell_actions=[choice])
    validate_action_set(action_set)

    for forbidden in ("battle_identifier", "state_hash", "decision_token"):
        invalid = deepcopy(action_set)
        invalid[forbidden] = "private"
        with pytest.raises(ValueError):
            validate_action_set(invalid)

    wrong_team = deepcopy(action_set)
    wrong_team["actions"][0]["team_ref"] = TEAM_B
    with pytest.raises(ValueError, match="does not match"):
        validate_action_set(wrong_team)
    wrong_commander = deepcopy(action_set)
    wrong_commander["spell_actions"][0]["commander_ref"] = COMMANDER_B
    with pytest.raises(ValueError, match="does not match"):
        validate_action_set(wrong_commander)
    legacy = deepcopy(action_set)
    legacy["actions"][0]["troop_id"] = 0
    with pytest.raises(ValueError, match="unknown=.*troop_id"):
        validate_action_set(legacy)
    duplicate = _action_set(actions=[_wait(), deepcopy(_wait())])
    with pytest.raises(ValueError, match="exact-structurally unique"):
        validate_action_set(duplicate)


def test_terminal_empty_action_set_requires_no_invented_actor() -> None:
    action_set = _action_set(actions=[], spell_actions=[])
    action_set["actor"] = {
        "troop_ref": None,
        "team_ref": None,
        "commander_ref": None,
    }
    validate_action_set(action_set)


def test_spell_target_wire_is_control_free_closed_and_actor_bound() -> None:
    options = {
        "schema": SPELL_TARGET_SCHEMA,
        "actor": _actor(),
        "spell_id": 99,
        "stale": False,
        "stale_reason": None,
        "spell": "FakeTwoTargetSpell",
        "target_count": 2,
        "target_index": 0,
        "target_type": "Tiles",
        "effect_type": "Summon",
        "selected_targets": [],
        "complete": False,
        "can_cast": False,
        "options_complete": True,
        "options": [{"x": 1, "y": 0}, {"x": 0, "y": 0}],
        "diagnostics": {
            "spell_validation_calls": 1,
            "spell_target_candidate_checks": 2,
            "search_nodes": 2,
        },
    }
    validate_spell_target_options(options)

    wrong_kind = deepcopy(options)
    wrong_kind["actor"]["commander_ref"] = TROOP_A
    with pytest.raises(ValueError):
        validate_spell_target_options(wrong_kind)
    legacy = deepcopy(options)
    legacy["state_hash"] = "private"
    with pytest.raises(ValueError):
        validate_spell_target_options(legacy)
    duplicate = deepcopy(options)
    duplicate["options"].append(deepcopy(duplicate["options"][0]))
    with pytest.raises(ValueError, match="exact-structurally unique"):
        validate_spell_target_options(duplicate)


def test_nominal_transition_step_and_episode_use_roles_and_refs() -> None:
    observation = policy_view(_opaque_observation())
    legal = LegalActionSet(actions=(_wait(),), spell_actions=())
    transition = TransitionRecord(
        index=0,
        role="attacker",
        team_ref=TEAM_A,
        troop_ref=TROOP_A,
        reward_perspective_role="attacker",
        observation=observation,
        legal_actions=legal,
        decision=_wait(),
        action=_wait(),
        target_selections=(),
        reward=0.25,
        next_observation=observation,
        terminated=False,
        truncated=False,
    )
    step = AgentStepResult(
        status="accepted",
        observation=observation,
        transition=transition,
        reward_perspective_role="attacker",
    )
    episode = EpisodeRecord(
        transitions=(transition,),
        stale_attempts=(),
        final_observation=observation,
        stop_reason="step_limit",
        stop_detail="test",
        step_limit=1,
        stale_limit=1,
    )

    assert transition.schema == AGENT_TRANSITION_SCHEMA
    assert step.schema == AGENT_STEP_RESULT_SCHEMA
    assert episode.schema == AGENT_EPISODE_SCHEMA
    assert legal.schema == LEGAL_ACTION_SET_SCHEMA
    assert transition.role == transition.reward_perspective_role == "attacker"
    assert transition.team_ref == TEAM_A
    assert transition.troop_ref == TROOP_A


def test_nominal_factorized_transition_binds_commander_and_target_prefixes() -> None:
    observation = policy_view(_opaque_observation())
    choice = _spell_choice()
    legal = LegalActionSet(actions=(), spell_actions=(choice,))
    first_options = LegalTargetOptions(
        spell_id=99,
        target_count=2,
        target_index=0,
        selected_targets=(),
        options=({"x": 0, "y": 0},),
        complete=False,
        can_cast=False,
    )
    second_options = LegalTargetOptions(
        spell_id=99,
        target_count=2,
        target_index=1,
        selected_targets=({"x": 0, "y": 0},),
        options=({"x": 1, "y": 0},),
        complete=False,
        can_cast=False,
    )
    selections = (
        TargetSelectionRecord(first_options, {"x": 0, "y": 0}),
        TargetSelectionRecord(second_options, {"x": 1, "y": 0}),
    )
    action = {
        "type": "cast_spell",
        "team_ref": TEAM_A,
        "commander_ref": COMMANDER_A,
        "spell_id": 99,
        "spell": "FakeTwoTargetSpell",
        "targets": [{"x": 0, "y": 0}, {"x": 1, "y": 0}],
    }
    transition = TransitionRecord(
        index=0,
        role="attacker",
        team_ref=TEAM_A,
        troop_ref=TROOP_A,
        reward_perspective_role="attacker",
        observation=observation,
        legal_actions=legal,
        decision=choice,
        action=action,
        target_selections=selections,
        reward=0.0,
        next_observation=observation,
        terminated=False,
        truncated=False,
    )
    assert transition.target_selections[1].selected_target == {"x": 1, "y": 0}
    assert first_options.schema == LEGAL_TARGET_OPTIONS_SCHEMA


def test_nominal_records_reject_wrong_roles_refs_and_preserve_one_bijection() -> None:
    observation = policy_view(_opaque_observation())
    legal = LegalActionSet(actions=(_wait(),), spell_actions=())
    kwargs = {
        "index": 0,
        "role": "attacker",
        "team_ref": TEAM_A,
        "troop_ref": TROOP_A,
        "reward_perspective_role": "attacker",
        "observation": observation,
        "legal_actions": legal,
        "decision": _wait(),
        "action": _wait(),
        "target_selections": (),
        "reward": 0.0,
        "next_observation": observation,
        "terminated": False,
        "truncated": False,
    }
    for field, value in (
        ("role", 0),
        ("team_ref", 0),
        ("team_ref", TROOP_A),
        ("troop_ref", TEAM_A),
        ("reward_perspective_role", "defender"),
    ):
        invalid = dict(kwargs)
        invalid[field] = value
        with pytest.raises((TypeError, ValueError)):
            TransitionRecord(**invalid)  # type: ignore[arg-type]

    stale = StaleAttemptRecord(
        index=0,
        phase="step",
        role="attacker",
        team_ref=TEAM_A,
        reason="decision_point_stale",
        observation=observation,
        reward=0.0,
    )
    assert AgentStepResult(
        status="stale",
        observation=observation,
        stale_attempt=stale,
        detail="decision_point_stale",
        reward_perspective_role="attacker",
    ).reward_perspective_role == "attacker"

    transition = TransitionRecord(**kwargs)  # type: ignore[arg-type]
    other_wire = _opaque_observation()
    replacements = {
        TEAM_A: _ref("tm_", 101),
        TEAM_B: _ref("tm_", 102),
    }

    def rebind(value: object) -> object:
        if type(value) is str:
            return replacements.get(value, value)
        if isinstance(value, list):
            return [rebind(child) for child in value]
        if isinstance(value, dict):
            return {key: rebind(child) for key, child in value.items()}
        return value

    rebound = rebind(other_wire)
    assert isinstance(rebound, dict)
    other_observation = policy_view(rebound)
    with pytest.raises(ValueError, match="one battle-role bijection"):
        EpisodeRecord(
            transitions=(transition,),
            stale_attempts=(),
            final_observation=other_observation,
            stop_reason="step_limit",
            stop_detail="test",
            step_limit=1,
            stale_limit=1,
        )


def test_nominal_policy_records_have_no_private_control_material_recursively() -> None:
    observation = policy_view(_opaque_observation())
    legal = LegalActionSet(actions=(_wait(),), spell_actions=())
    transition = TransitionRecord(
        index=0,
        role="attacker",
        team_ref=TEAM_A,
        troop_ref=TROOP_A,
        reward_perspective_role="attacker",
        observation=observation,
        legal_actions=legal,
        decision=_wait(),
        action=_wait(),
        target_selections=(),
        reward=0.0,
        next_observation=observation,
        terminated=False,
        truncated=False,
    )

    forbidden_keys = {
        "control",
        "state_hash",
        "battle_identifier",
        "controller_session",
        "decision_token",
    }

    def scan(value: object) -> None:
        if is_dataclass(value) and not isinstance(value, type):
            for field in fields(value):
                scan(getattr(value, field.name))
        elif isinstance(value, Mapping):
            assert not forbidden_keys.intersection(value)
            for child in value.values():
                scan(child)
        elif isinstance(value, (tuple, list)):
            for child in value:
                scan(child)
        elif isinstance(value, str):
            assert not value.startswith("dec_")

    scan(transition)


def test_sanitized_transition_v3_binds_reward_ref_to_semantic_role() -> None:
    observation = policy_view(_opaque_observation())
    outcome = SanitizedTransitionOutcome(
        observation=observation,
        reward=0.25,
        reward_perspective_team_ref=TEAM_A,
        reward_perspective_role="attacker",
        terminated=False,
        truncated=False,
        accepted=True,
        stale_action=False,
    )

    assert outcome.schema == SANITIZED_TRANSITION_SCHEMA
    assert outcome.reward_perspective_team_ref == TEAM_A
    assert outcome.reward_perspective_role == "attacker"
    assert ENGINE_STATE_HASH_SCHEMA == "soc-engine-state-hash/2"


def test_sanitized_transition_rejects_unknown_ref_wrong_role_and_legacy_id() -> None:
    observation = policy_view(_opaque_observation())
    common: dict[str, Any] = {
        "observation": observation,
        "reward": 0.0,
        "terminated": False,
        "truncated": False,
        "accepted": True,
        "stale_action": False,
    }

    with pytest.raises(ValueError, match="exactly one observed team"):
        SanitizedTransitionOutcome(
            **common,
            reward_perspective_team_ref=_ref("tm_", 999),
            reward_perspective_role="attacker",
        )
    with pytest.raises(ValueError, match="semantic role disagree"):
        SanitizedTransitionOutcome(
            **common,
            reward_perspective_team_ref=TEAM_A,
            reward_perspective_role="defender",
        )
    with pytest.raises(TypeError):
        SanitizedTransitionOutcome(
            **common,
            reward_perspective_team_id=0,
            reward_perspective_role="attacker",
        )


def test_fair_outcomes_bind_each_sample_to_submitted_action_team_ref() -> None:
    observation = policy_view(_opaque_observation())
    transition = SanitizedTransitionOutcome(
        observation=observation,
        reward=0.0,
        reward_perspective_team_ref=TEAM_A,
        reward_perspective_role="attacker",
        terminated=False,
        truncated=False,
        accepted=True,
        stale_action=False,
    )
    sample = FairStochasticOutcome(transition)

    branch = FairStochasticActionOutcomes(action=_wait(), outcomes=(sample,))
    assert branch.outcomes[0].transition.reward_perspective_team_ref == TEAM_A

    wrong_team_action = dict(_wait())
    wrong_team_action["team_ref"] = TEAM_B
    with pytest.raises(ValueError, match="submitted action team"):
        FairStochasticActionOutcomes(
            action=wrong_team_action,
            outcomes=(sample,),
        )
