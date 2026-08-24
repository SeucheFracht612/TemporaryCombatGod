from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

import pytest

from soc_rl.actions import validate_action_set, validate_spell_target_options
from soc_rl.decision_binding import generate_controller_session
from soc_rl.fake_bridge import FakeBattle, FakeBridgeState
from soc_rl.observation import (
    AGENT_OBSERVATION_SCHEMA,
    OBSERVATION_SCHEMA,
    policy_view,
    validate_observation,
    validate_spell_catalog,
    validate_troop_ability_catalog,
)
from soc_rl.opaque_identity import (
    opaque_battle_ref_kind,
    validate_commander_ref,
    validate_map_entity_ref,
    validate_team_ref,
    validate_troop_ref,
)


_PRIVATE_KEYS = {
    "battle_identifier",
    "state_hash",
    "decision_token",
    "controller_session",
}
_LEGACY_DYNAMIC_KEYS = {
    "active_team_id",
    "active_troop_id",
    "attacking_team_id",
    "blocking_map_entity_ids",
    "commander_id",
    "commander_ids",
    "current_team_id",
    "current_troop_id",
    "defending_team_id",
    "interaction_map_entity_ids",
    "loser_team_id",
    "map_entity_id",
    "map_entity_ids",
    "occupant_troop_id",
    "owner_team_id",
    "requested_team_id",
    "requested_troop_id",
    "team_id",
    "troop_id",
    "winner_team_id",
}


def _scan_keys(value: object) -> set[str]:
    result: set[str] = set()
    if isinstance(value, Mapping):
        result.update(str(key) for key in value)
        for child in value.values():
            result.update(_scan_keys(child))
    elif isinstance(value, (list, tuple)):
        for child in value:
            result.update(_scan_keys(child))
    return result


def _scan_strings(value: object) -> list[str]:
    result: list[str] = []
    if isinstance(value, Mapping):
        for child in value.values():
            result.extend(_scan_strings(child))
    elif isinstance(value, (list, tuple)):
        for child in value:
            result.extend(_scan_strings(child))
    elif type(value) is str:
        result.append(value)
    return result


def _lease(
    state: FakeBridgeState,
) -> tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]:
    controller_session = str(generate_controller_session())
    observation = state.call_private(
        "battle.observe",
        {"controller_session": controller_session},
        sensitive_fields=frozenset({"controller_session"}),
    )
    control = observation["control"]
    private = {
        "controller_session": controller_session,
        "battle_identifier": control["battle_identifier"],
        "decision_token": control["decision_token"],
    }
    action_set = state.call_private(
        "battle.action_set",
        private,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    return controller_session, observation, private, action_set


def _semantic_alias_normalized(observation: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize refs from canonical public order without inspecting ref text."""

    owned = deepcopy(dict(observation))
    aliases: dict[str, str] = {}
    for team in owned["teams"]:
        aliases[team["team_ref"]] = "team:" + team["role"]
    for commander in owned["commanders"]:
        role = next(
            team["role"]
            for team in owned["teams"]
            if team["team_ref"] == commander["team_ref"]
        )
        aliases[commander["commander_ref"]] = "commander:" + role
    troop_count_by_role = {"attacker": 0, "defender": 0}
    for troop in owned["troops"]:
        role = next(
            team["role"]
            for team in owned["teams"]
            if team["team_ref"] == troop["team_ref"]
        )
        index = troop_count_by_role[role]
        troop_count_by_role[role] += 1
        aliases[troop["troop_ref"]] = f"troop:{role}:{index}"
    for index, entity in enumerate(owned["map_entities"]):
        aliases[entity["map_entity_ref"]] = f"entity:{index}"

    def replace(value: object) -> object:
        if type(value) is str:
            return aliases.get(value, value)
        if isinstance(value, list):
            return [replace(child) for child in value]
        if isinstance(value, dict):
            return {key: replace(child) for key, child in value.items()}
        return value

    normalized = replace(owned)
    assert isinstance(normalized, dict)
    return normalized


def test_fake_observation_uses_random_disjoint_opaque_refs_and_closed_roles() -> None:
    first = FakeBattle()
    second = FakeBattle()
    observation = first.observe()
    other = second.observe()

    validate_observation(observation)
    assert observation["schema"] == OBSERVATION_SCHEMA
    assert [team["role"] for team in observation["teams"]] == [
        "attacker",
        "defender",
    ]
    assert observation["battle"]["attacking_team_ref"] == observation["teams"][0][
        "team_ref"
    ]
    assert observation["battle"]["defending_team_ref"] == observation["teams"][1][
        "team_ref"
    ]

    refs = [
        *(team["team_ref"] for team in observation["teams"]),
        *(troop["troop_ref"] for troop in observation["troops"]),
        *(commander["commander_ref"] for commander in observation["commanders"]),
        *(entity["map_entity_ref"] for entity in observation["map_entities"]),
    ]
    assert len(refs) == len(set(refs))
    assert {opaque_battle_ref_kind(ref) for ref in refs} == {
        "team_ref",
        "troop_ref",
        "commander_ref",
        "map_entity_ref",
    }
    for team in observation["teams"]:
        validate_team_ref(team["team_ref"])
    for troop in observation["troops"]:
        validate_troop_ref(troop["troop_ref"])
    for commander in observation["commanders"]:
        validate_commander_ref(commander["commander_ref"])
    for entity in observation["map_entities"]:
        validate_map_entity_ref(entity["map_entity_ref"])

    assert {team["team_ref"] for team in observation["teams"]}.isdisjoint(
        {team["team_ref"] for team in other["teams"]}
    )
    assert first.state_hash() != second.state_hash()
    assert _semantic_alias_normalized(first.agent_observation()) == (
        _semantic_alias_normalized(second.agent_observation())
    )


def test_nominal_fake_values_contain_no_private_or_legacy_dynamic_control() -> None:
    state = FakeBridgeState()
    _, observation, private, action_set = _lease(state)
    action = deepcopy(action_set["actions"][0])
    transition = state.call_private(
        "battle.step",
        {**private, "action": action},
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    nominal = policy_view(observation)

    assert nominal["schema"] == AGENT_OBSERVATION_SCHEMA
    for value in (nominal, action_set, transition):
        keys = _scan_keys(value)
        assert not (_PRIVATE_KEYS & keys)
        assert not (_LEGACY_DYNAMIC_KEYS & keys)
        assert all(not text.startswith(("dec_", "ctl_")) for text in _scan_strings(value))


def test_fake_catalogs_are_static_closed_and_use_blueprint_semantics() -> None:
    battle = FakeBattle()
    observation = battle.observe()
    spells = battle.spell_catalog()
    abilities = battle.troop_ability_catalog()

    validate_spell_catalog(spells, observation=observation)
    validate_troop_ability_catalog(abilities, observation=observation)
    for catalog in (spells, abilities):
        keys = _scan_keys(catalog)
        assert not (_PRIVATE_KEYS & keys)
        assert not ({"team_id", "troop_id", "commander_id", "map_entity_id"} & keys)
        assert not any(
            text.startswith(("tm_", "tr_", "cmd_", "ent_", "dec_", "ctl_"))
            for text in _scan_strings(catalog)
        )
    assert spells["spells"][0]["tiers"][0]["number"] == 1
    assert all(
        commander["spellcasting"]["spells"]
        == [{"spell_id": 99, "current_tier": 1, "affordable": True}]
        for commander in observation["commanders"]
    )
    summon = abilities["abilities"][0]["summon"]
    assert summon["kind"] == "map_entity"
    assert summon["blueprint_id"] == 7
    assert "map_entity_id" not in summon


def test_fake_private_session_is_request_only_and_strictly_validated() -> None:
    state = FakeBridgeState()
    controller_session, observation, _, _ = _lease(state)
    assert controller_session not in _scan_strings(observation)

    for invalid in (None, "", "ctl_not-canonical", True):
        with pytest.raises(RuntimeError, match="details redacted"):
            state.call_private(
                "battle.observe",
                {"controller_session": invalid},
                sensitive_fields=frozenset({"controller_session"}),
            )
    with pytest.raises(ValueError, match="sensitive-field contract"):
        state.call_private(
            "battle.observe",
            {"controller_session": controller_session},
            sensitive_fields=frozenset(),
        )


def test_action_set_retry_is_deep_owned_and_does_not_reenumerate() -> None:
    state = FakeBridgeState()
    _, _, private, action_set = _lease(state)
    expected = deepcopy(action_set)
    action_set["actions"][0]["target"]["x"] = 1

    retry = state.call_private(
        "battle.action_set",
        private,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    validate_action_set(retry)
    assert retry == expected
    metrics = state._decision_leases.metrics()
    assert metrics["bound_action_set_count"] == 1
    assert metrics["bound_member_count"] == action_set["count"]


def test_factorized_targets_require_an_exact_bound_spell_member() -> None:
    state = FakeBridgeState()
    _, observation, private, action_set = _lease(state)
    choice = action_set["spell_actions"][0]
    defender_commander = observation["commanders"][1]["commander_ref"]
    payload = {
        **private,
        "team_ref": choice["team_ref"],
        "commander_ref": defender_commander,
        "spell_id": choice["spell_id"],
        "selected_targets": [],
    }
    stale = state.call_private(
        "battle.spell_target_options",
        payload,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    validate_spell_target_options(stale)
    assert stale["stale"] is True
    assert stale["stale_reason"] == "decision_point_stale"
    assert all(value is None for value in stale["actor"].values())

    payload["commander_ref"] = choice["commander_ref"]
    current = state.call_private(
        "battle.spell_target_options",
        payload,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    validate_spell_target_options(current)
    assert current["stale"] is False
    assert current["options"]


def test_step_retry_executes_once_and_does_not_disturb_successor_lease() -> None:
    state = FakeBridgeState()
    controller_session, _, private, action_set = _lease(state)
    action = deepcopy(action_set["actions"][0])
    request = {**private, "action": action}
    first = state.call_private(
        "battle.step",
        request,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    assert state.battle.turn == 1

    successor = state.call_private(
        "battle.observe",
        {"controller_session": controller_session},
        sensitive_fields=frozenset({"controller_session"}),
    )
    successor_private = {
        "controller_session": controller_session,
        "battle_identifier": successor["control"]["battle_identifier"],
        "decision_token": successor["control"]["decision_token"],
    }
    successor_actions = state.call_private(
        "battle.action_set",
        successor_private,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )

    replay = state.call_private(
        "battle.step",
        request,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    assert replay == first
    assert state.battle.turn == 1
    assert state.call_private(
        "battle.action_set",
        successor_private,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    ) == successor_actions
    metrics = state._decision_leases.metrics()
    assert metrics["completed_execution_count"] == 1
    assert metrics["replayed_result_count"] == 1
    assert metrics["active_lease_count"] == 1


def test_terminal_lost_ack_replays_without_reconstructing_an_actor() -> None:
    state = FakeBridgeState()
    state.battle.b_hp = 1
    _, _, private, action_set = _lease(state)
    action = next(
        deepcopy(candidate)
        for candidate in action_set["actions"]
        if candidate["type"] == "use_troop_ability"
    )
    request = {**private, "action": action}
    first = state.call_private(
        "battle.step",
        request,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    assert first["terminated"] is True
    assert first["observation"]["turn"]["active_troop_ref"] is None
    assert state.battle.actor_refs() == {
        "troop_ref": None,
        "team_ref": None,
        "commander_ref": None,
    }

    replay = state.call_private(
        "battle.step",
        request,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    assert replay == first
    assert state.battle.turn == 1
    assert state._decision_leases.metrics()["completed_execution_count"] == 1


def test_wrong_owner_battle_token_and_member_share_one_generic_rejection() -> None:
    state = FakeBridgeState()
    _, _, private, action_set = _lease(state)
    messages: list[str] = []
    wrong_requests = [
        {**private, "controller_session": str(generate_controller_session())},
        {**private, "battle_identifier": "another-battle"},
        {**private, "decision_token": "dec_AAECAwQFBgcICQoLDA0ODw"},
    ]
    for request in wrong_requests:
        with pytest.raises(RuntimeError) as captured:
            state.call("battle.action_set", request)
        messages.append(str(captured.value))
    assert messages == ["Decision lease request was rejected."] * 3

    changed = deepcopy(action_set["actions"][0])
    changed["target"] = {"x": 1, "y": 0}
    rejected = state.call_private(
        "battle.step",
        {**private, "action": changed},
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    assert rejected["accepted"] is False
    assert rejected["stale_reason"] == "decision_point_stale"
    assert state.battle.turn == 0
    assert state.call_private(
        "battle.action_set",
        private,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    ) == action_set


def test_reset_invalidates_lease_and_returns_only_nominal_observation() -> None:
    state = FakeBridgeState()
    _, _, private, _ = _lease(state)
    reset = state.call("battle.reset", {"seed": 4, "scenario": {}})
    assert reset["observation"]["schema"] == AGENT_OBSERVATION_SCHEMA
    assert not (_PRIVATE_KEYS & _scan_keys(reset["observation"]))
    with pytest.raises(RuntimeError, match="Decision lease request was rejected"):
        state.call("battle.action_set", private)


def test_metrics_v1_account_for_identity_and_lease_ownership_without_labels() -> None:
    state = FakeBridgeState()
    _lease(state)
    metrics = state.call("battle.sim.metrics", {})
    assert metrics["schema"] == "soc-sim-metrics/1"
    identities = metrics["opaque_identity_registry"]
    leases = metrics["decision_lease_registry"]
    assert identities["authority_count"] == 1
    assert identities["active_binding_count"] == 7
    assert identities["estimated_owned_bytes"] > 0
    assert set(leases) == {
        "active_lease_count",
        "active_lease_capacity",
        "terminal_entry_count",
        "terminal_entry_capacity",
        "bound_member_count",
        "bound_member_capacity",
        "maximum_members_per_lease",
        "high_water_active_lease_count",
        "high_water_terminal_entry_count",
        "high_water_bound_member_count",
        "issued_lease_count",
        "bound_action_set_count",
        "consumed_lease_count",
        "completed_execution_count",
        "replayed_result_count",
        "invalidated_lease_count",
        "terminal_eviction_count",
        "generic_rejection_count",
        "resource_limit_rejection_count",
        "identifier_collision_retry_count",
        "execution_failure_count",
        "payload_clone_failure_count",
        "payload_cleanup_failure_count",
    }
    assert leases["active_lease_count"] == 1
    assert leases["bound_member_count"] > 0
    assert 0 < leases["active_lease_capacity"] < 1_000_000
    assert 0 < leases["terminal_entry_capacity"] < 1_000_000
    assert 0 < leases["bound_member_capacity"] < 1_000_000
    assert (
        0
        < leases["maximum_members_per_lease"]
        <= leases["bound_member_capacity"]
    )
    assert not any(
        text.startswith(("tm_", "tr_", "cmd_", "ent_", "dec_", "ctl_"))
        for text in _scan_strings(metrics)
    )


def test_decision_lease_metrics_track_the_csharp_semantic_lifecycle() -> None:
    state = FakeBridgeState()
    controller_session, _, first_private, first_actions = _lease(state)
    bound = state._decision_leases.metrics()
    assert bound["active_lease_count"] == 1
    assert bound["bound_member_count"] == first_actions["count"]
    assert bound["high_water_active_lease_count"] == 1
    assert bound["high_water_bound_member_count"] == first_actions["count"]

    successor = state.call_private(
        "battle.observe",
        {"controller_session": controller_session},
        sensitive_fields=frozenset({"controller_session"}),
    )
    successor_private = {
        "controller_session": controller_session,
        "battle_identifier": successor["control"]["battle_identifier"],
        "decision_token": successor["control"]["decision_token"],
    }
    invalidated = state._decision_leases.metrics()
    assert invalidated["issued_lease_count"] == 2
    assert invalidated["invalidated_lease_count"] == 1
    assert invalidated["terminal_entry_count"] == 1
    assert invalidated["bound_member_count"] == 0

    successor_actions = state.call_private(
        "battle.action_set",
        successor_private,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    request = {
        **successor_private,
        "action": deepcopy(successor_actions["actions"][0]),
    }
    state.call_private(
        "battle.step",
        request,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    state.call_private(
        "battle.step",
        request,
        sensitive_fields=frozenset({"controller_session", "decision_token"}),
    )
    completed = state._decision_leases.metrics()
    assert completed["active_lease_count"] == 0
    assert completed["terminal_entry_count"] == 2
    assert completed["consumed_lease_count"] == 1
    assert completed["completed_execution_count"] == 1
    assert completed["replayed_result_count"] == 1
    assert completed["issued_lease_count"] == (
        completed["active_lease_count"]
        + completed["consumed_lease_count"]
        + completed["invalidated_lease_count"]
    )
    assert completed["terminal_entry_count"] + completed[
        "terminal_eviction_count"
    ] == completed["consumed_lease_count"] + completed["invalidated_lease_count"]

    with pytest.raises(RuntimeError, match="details redacted"):
        state.call_private(
            "battle.action_set",
            first_private,
            sensitive_fields=frozenset(
                {"controller_session", "decision_token"}
            ),
        )
    assert state._decision_leases.metrics()["generic_rejection_count"] == 1
