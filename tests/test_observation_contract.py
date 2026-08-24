from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from types import TracebackType
from typing import Any

import pytest

from soc_rl.fake_bridge import FakeBattle
from soc_rl.observation import (
    AGENT_OBSERVATION_ERROR_SCHEMA,
    AGENT_OBSERVATION_SCHEMA,
    AgentObservation,
    AgentObservationError,
    IncompleteAgentObservationError,
    owned_agent_observation,
    policy_view,
    validate_observation,
)

_HOSTILE_OBSERVATION_SECRET = "policy-projection-hidden-control-93dbe1"


def _assert_secret_unreachable(error: BaseException) -> None:
    pending: list[Any] = [error]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        if value is None or id(value) in seen:
            continue
        seen.add(id(value))
        assert _HOSTILE_OBSERVATION_SECRET not in repr(value)
        if isinstance(value, str):
            assert _HOSTILE_OBSERVATION_SECRET not in value
        elif isinstance(value, BaseException):
            pending.extend(value.args)
            pending.extend(vars(value).values())
            pending.extend((value.__cause__, value.__context__, value.__traceback__))
            if isinstance(value, BaseExceptionGroup):
                pending.extend(value.exceptions)
        elif isinstance(value, TracebackType):
            pending.append(value.tb_next)
            pending.extend(value.tb_frame.f_locals.values())
        elif isinstance(value, Mapping):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (list, tuple, set, frozenset)):
            pending.extend(value)


def _observation() -> dict:
    return deepcopy(FakeBattle().observe())


def _mapping_at(root: dict, path: tuple[object, ...]) -> dict:
    value = root
    for component in path:
        value = value[component]  # type: ignore[index,assignment]
    assert isinstance(value, dict)
    return value


@pytest.mark.parametrize(
    ("path", "hidden_key"),
    (
        ((), "rng_state"),
        (("battle",), "utility_score"),
        (("teams", 0), "built_in_ai_target"),
        (("troops", 0), "serializer_reference_id"),
        (("troops", 0, "stats"), "rng_state"),
        (("troops", 0, "essence_generation"), "utility_score"),
        (("commanders", 0), "utility_score"),
        (("commanders", 0, "battle_stats"), "built_in_ai_target"),
        (("commanders", 0, "essence_wallet"), "rng_state"),
        (("board", "cells", 0), "serializer_reference_id"),
        (("board", "cells", 0, "terrain"), "rng_state"),
        (("result",), "utility_score"),
        (("result", "outcomes", 0), "built_in_ai_target"),
        (("result", "casualties", "teams", 0), "serializer_reference_id"),
    ),
)
def test_hidden_policy_fields_are_rejected_at_every_schema_depth(
    path: tuple[object, ...], hidden_key: str
) -> None:
    observation = _observation()
    _mapping_at(observation, path)[hidden_key] = {"secret": 42}

    with pytest.raises((TypeError, ValueError)):
        validate_observation(observation)
    with pytest.raises((TypeError, ValueError)):
        policy_view(observation)


@pytest.mark.parametrize(
    "path",
    (
        (),
        ("battle",),
        ("teams", 0),
        ("troops", 0, "health"),
        ("troops", 0, "essence_generation"),
        ("commanders", 0, "spellcasting"),
        ("commanders", 0, "essence_income"),
        ("board", "cells", 0, "terrain"),
        ("result", "casualties"),
    ),
)
def test_unversioned_unknown_fields_are_rejected_recursively(
    path: tuple[object, ...],
) -> None:
    observation = _observation()
    _mapping_at(observation, path)["future_visible_field"] = 1

    with pytest.raises((TypeError, ValueError)):
        validate_observation(observation)
    with pytest.raises((TypeError, ValueError)):
        policy_view(observation)


def test_policy_projection_is_exact_owned_schema_tree_without_control() -> None:
    observation = _observation()
    expected = deepcopy(observation)
    expected.pop("control")
    expected.pop("completeness")
    expected["schema"] = AGENT_OBSERVATION_SCHEMA
    expected["result"]["casualties"].pop("complete")
    for team in expected["result"]["casualties"]["teams"]:
        team.pop("complete")

    projected = policy_view(observation)

    assert isinstance(projected, AgentObservation)
    assert not isinstance(observation, AgentObservation)
    assert projected == expected
    assert "control" not in projected
    assert "completeness" not in projected
    assert "complete" not in projected["result"]["casualties"]
    assert all(
        "complete" not in team
        for team in projected["result"]["casualties"]["teams"]
    )
    projected["troops"][0]["health"]["stack_total"] = 999
    assert observation["troops"][0]["health"]["stack_total"] != 999


def test_agent_observation_is_nominal_owned_and_top_level_read_only() -> None:
    projected = policy_view(_observation())

    assert type({}) is dict
    assert not isinstance(dict(projected), AgentObservation)
    with pytest.raises(TypeError, match="created by policy_view"):
        AgentObservation(dict(projected))
    with pytest.raises(TypeError, match="read-only"):
        projected["future"] = 1

    owned = owned_agent_observation(projected)
    assert isinstance(owned, AgentObservation)
    assert owned == projected
    assert owned is not projected
    owned["troops"][0]["health"]["stack_total"] = 999
    assert projected["troops"][0]["health"]["stack_total"] != 999


@pytest.mark.parametrize("injected_key", ("rng_state", "future_visible_field"))
def test_owned_agent_observation_revalidates_mutated_nested_values(
    injected_key: str,
) -> None:
    projected = policy_view(_observation())
    projected["troops"][0]["stats"][injected_key] = {"secret": 42}

    with pytest.raises((TypeError, ValueError)):
        owned_agent_observation(projected)


@pytest.mark.parametrize(
    ("field", "missing_reason"),
    (
        ("terrain", "terrain_layers"),
        ("map_entities", "map_entity_geometry"),
        ("troops", "troops"),
        ("commanders", "commander_semantics"),
        ("spells", "spells"),
        ("troop_abilities", "troop_abilities"),
        ("battle_result", "battle_result"),
    ),
)
def test_partial_wire_observation_is_valid_controller_data_but_not_policy_input(
    field: str, missing_reason: str
) -> None:
    observation = _observation()
    observation["completeness"][field] = "partial"
    observation["completeness"]["missing"] = [missing_reason]
    if field == "battle_result":
        observation["result"]["casualties"]["complete"] = False
        for team in observation["result"]["casualties"]["teams"]:
            team["complete"] = False
            team["tracked_stacks"] = None
            team["units_before_fight"] = None
            team["units_remaining_tracked"] = None
            team["units_lost"] = None

    validate_observation(observation)
    with pytest.raises(IncompleteAgentObservationError) as caught:
        policy_view(observation)

    assert caught.value.reasons == (missing_reason,)
    assert caught.value.reason_codes == (missing_reason,)
    assert not hasattr(caught.value, "observation")


def test_policy_projection_errors_retain_no_wire_or_control_payload() -> None:
    class HostileProjectionInput:
        def __init__(self, *, partial: bool) -> None:
            self.payload = _observation()
            self.payload["control"]["state_hash"] = _HOSTILE_OBSERVATION_SECRET
            if partial:
                self.payload["completeness"]["terrain"] = "partial"
                self.payload["completeness"]["missing"] = ["terrain_layers"]
            else:
                self.payload["battle"][_HOSTILE_OBSERVATION_SECRET] = True

        def project(self) -> AgentObservation:
            # Keep hostile wire data behind an ordinary controller object so the
            # caller test frame itself does not become an intentional raw owner.
            return policy_view(self.payload)

    with pytest.raises(IncompleteAgentObservationError) as incomplete:
        HostileProjectionInput(partial=True).project()

    assert incomplete.value.__cause__ is None
    assert incomplete.value.__context__ is None
    _assert_secret_unreachable(incomplete.value)

    with pytest.raises(AgentObservationError) as invalid:
        HostileProjectionInput(partial=False).project()

    assert invalid.value.schema == AGENT_OBSERVATION_ERROR_SCHEMA
    assert invalid.value.__cause__ is None
    assert invalid.value.__context__ is None
    _assert_secret_unreachable(invalid.value)


def test_control_metadata_is_closed_and_never_projected() -> None:
    observation = _observation()
    assert "control" not in policy_view(observation)

    observation["control"]["rng_state"] = [1, 2, 3]
    with pytest.raises(ValueError, match=r"observation\.control\.rng_state"):
        validate_observation(observation)
    with pytest.raises(AgentObservationError, match="details redacted"):
        policy_view(observation)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    (
        (
            ("map_entities", 0, "category"),
            "future_renderer_helper",
            "unreviewed policy category",
        ),
        (
            ("troops", 0, "statuses"),
            ["FutureInternalStatus"],
            "unreviewed statuses",
        ),
        (
            ("troops", 0, "restrictions"),
            ["FutureInternalRestriction"],
            "unreviewed restrictions",
        ),
        (
            ("commanders", 0, "battle_stats", "statuses"),
            ["FutureInternalStatus"],
            "unreviewed statuses",
        ),
    ),
)
def test_unreviewed_runtime_enums_never_become_policy_features(
    path: tuple[object, ...], value: object, message: str
) -> None:
    observation = _observation()
    target: object = observation
    for component in path[:-1]:
        target = target[component]  # type: ignore[index]
    target[path[-1]] = value  # type: ignore[index]

    with pytest.raises(ValueError, match=message):
        validate_observation(observation)
    with pytest.raises(AgentObservationError, match="details redacted"):
        policy_view(observation)


@pytest.mark.parametrize(
    ("path", "value", "error", "message"),
    (
        (("battle", "active"), 1, TypeError, "battle.active must be a bool"),
        (("teams", 0, "alive"), 1, TypeError, "team alive must be a bool"),
        (
            ("troops", 0, "action_economy", "moves_left"),
            False,
            TypeError,
            "must be an integer",
        ),
        (
            ("troops", 0, "stats", "initiative"),
            float("inf"),
            ValueError,
            "must be finite",
        ),
        (
            ("troops", 0, "essence_generation", "Order"),
            True,
            TypeError,
            "must be an integer",
        ),
        (
            ("initiative", 0, "has_waited"),
            0,
            TypeError,
            "has_waited must be a bool",
        ),
    ),
)
def test_observation_rejects_invalid_core_field_types(path, value, error, message):
    observation = _observation()
    target = observation
    for component in path[:-1]:
        target = target[component]
    target[path[-1]] = value

    with pytest.raises(error, match=message):
        validate_observation(observation)


def test_observation_cross_checks_actor_team_and_board_occupancy():
    wrong_team = _observation()
    wrong_team["turn"]["active_team_ref"] = wrong_team["teams"][1]["team_ref"]
    with pytest.raises(ValueError, match="active troop and active team disagree"):
        validate_observation(wrong_team)

    half_actor = _observation()
    half_actor["turn"]["active_team_ref"] = None
    with pytest.raises(ValueError, match="must both be null or both be set"):
        validate_observation(half_actor)

    wrong_occupant = _observation()
    wrong_occupant["board"]["cells"][0]["occupant_troop_ref"] = None
    with pytest.raises(ValueError, match="position disagrees with board occupancy"):
        validate_observation(wrong_occupant)


def test_observation_rejects_team_role_and_initiative_order_mismatches():
    wrong_role = _observation()
    wrong_role["teams"][0]["role"] = "defender"
    with pytest.raises(ValueError, match="canonical attacker/defender role order"):
        validate_observation(wrong_role)

    skipped_queue_index = _observation()
    skipped_queue_index["initiative"][0]["index"] = 2
    with pytest.raises(ValueError, match="contiguous"):
        validate_observation(skipped_queue_index)


def test_observation_completeness_modes_agree_with_missing_markers():
    observation = _observation()
    observation["completeness"]["terrain"] = "partial"
    with pytest.raises(ValueError, match="missing terrain_layers disagree"):
        validate_observation(observation)

    observation["completeness"]["missing"] = ["terrain_layers"]
    validate_observation(observation)


@pytest.mark.parametrize(
    "field",
    ("troop_definition", "faction_index", "unit_index", "upgrade_type"),
)
def test_complete_troop_semantics_require_reference_identity_fields(field: str):
    observation = _observation()
    observation["troops"][0][field] = None

    with pytest.raises(ValueError, match=rf"complete troop .* requires {field}"):
        validate_observation(observation)

    observation["completeness"]["troops"] = "partial"
    observation["completeness"]["missing"] = ["troops"]
    validate_observation(observation)


def test_initial_formation_is_nullable_even_for_complete_troop_semantics():
    observation = _observation()
    observation["troops"][0]["formation_index"] = None

    validate_observation(observation)


def test_explicit_partial_terrain_accepts_null_reflection_fields_only_with_marker():
    observation = _observation()
    observation["completeness"]["terrain"] = "partial"
    observation["completeness"]["missing"] = ["terrain_layers"]
    observation["board"]["cells"][0]["elevation"] = None
    observation["board"]["cells"][0]["walkable_static"] = None
    observation["board"]["cells"][0]["terrain"]["water_id"] = None

    validate_observation(observation)

    observation["completeness"]["terrain"] = "layers_and_static_walkability"
    observation["completeness"]["missing"] = []
    with pytest.raises(TypeError, match="must be an integer"):
        validate_observation(observation)


def _mark_casualties_incomplete(observation: dict) -> None:
    casualties = observation["result"]["casualties"]
    casualties["complete"] = False
    incomplete_team = casualties["teams"][0]
    incomplete_team["complete"] = False
    incomplete_team["tracked_stacks"] = None
    incomplete_team["units_before_fight"] = None
    incomplete_team["units_remaining_tracked"] = None
    incomplete_team["units_lost"] = None


def test_complete_battle_result_requires_complete_casualties():
    observation = _observation()
    _mark_casualties_incomplete(observation)

    with pytest.raises(
        ValueError,
        match=r"outcome_and_casualties.*requires result\.casualties\.complete=true",
    ):
        validate_observation(observation)


def test_incomplete_casualties_require_marked_partial_battle_result():
    observation = _observation()
    _mark_casualties_incomplete(observation)
    observation["completeness"]["battle_result"] = "partial"

    with pytest.raises(ValueError, match="missing battle_result disagree"):
        validate_observation(observation)

    observation["completeness"]["missing"] = ["battle_result"]
    validate_observation(observation)


def test_complete_casualties_remain_valid_in_complete_battle_result_mode():
    observation = _observation()

    assert observation["completeness"]["battle_result"] == (
        "outcome_and_casualties"
    )
    assert observation["result"]["casualties"]["complete"] is True
    validate_observation(observation)


def test_result_outcome_counts_match_complete_troop_aggregates():
    wrong_units = _observation()
    wrong_units["result"]["outcomes"][0]["units_remaining"] = 2
    with pytest.raises(ValueError, match="units_remaining must equal.*troop aggregate"):
        validate_observation(wrong_units)

    wrong_stacks = _observation()
    wrong_stacks["result"]["outcomes"][0].update(
        alive_stacks=2,
        units_remaining=2,
    )
    with pytest.raises(ValueError, match="alive_stacks must equal.*troop aggregate"):
        validate_observation(wrong_stacks)


def test_result_outcome_counts_agree_with_team_alive_and_basic_stack_math():
    wrong_team_alive = _observation()
    wrong_team_alive["teams"][0]["alive"] = False
    with pytest.raises(ValueError, match="alive must agree with result outcome"):
        validate_observation(wrong_team_alive)

    zero_stacks_with_units = _observation()
    zero_stacks_with_units["completeness"]["troops"] = "partial"
    zero_stacks_with_units["completeness"]["missing"] = ["troops"]
    zero_stacks_with_units["troops"][0]["stack_size"] = None
    zero_stacks_with_units["result"]["outcomes"][0]["alive_stacks"] = 0
    with pytest.raises(ValueError, match="zero alive_stacks with positive"):
        validate_observation(zero_stacks_with_units)


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        (
            {
                "units_before_fight": 1,
                "units_remaining_tracked": 2,
                "units_lost": 0,
            },
            "units_remaining_tracked <= units_before_fight",
        ),
        (
            {
                "units_before_fight": 2,
                "units_remaining_tracked": 1,
                "units_lost": 0,
            },
            "units_lost == units_before_fight - units_remaining_tracked",
        ),
        (
            {
                "tracked_stacks": 2,
                "units_before_fight": 1,
            },
            "implausible tracked_stacks",
        ),
        (
            {
                "tracked_stacks": 0,
                "units_before_fight": 1,
            },
            "implausible tracked_stacks",
        ),
    ],
)
def test_complete_casualties_require_consistent_arithmetic_and_stack_counts(
    updates: dict, message: str
):
    observation = _observation()
    observation["result"]["casualties"]["teams"][0].update(updates)

    with pytest.raises(ValueError, match=message):
        validate_observation(observation)


def test_complete_casualties_cannot_exceed_total_outcome_units():
    observation = _observation()
    observation["result"]["casualties"]["teams"][0].update(
        units_before_fight=2,
        units_remaining_tracked=2,
        units_lost=0,
    )

    with pytest.raises(ValueError, match="more remaining units than the result outcome"):
        validate_observation(observation)


def test_walkover_outcome_does_not_override_aggregated_living_counts():
    battle = FakeBattle()
    battle.a_hp = 0
    battle.b_hp = 0
    observation = battle.observe()
    attacker_ref = observation["battle"]["attacking_team_ref"]
    defender_ref = observation["battle"]["defending_team_ref"]
    observation["result"].update(
        winner_team_ref=attacker_ref,
        winner_role="attacker",
        loser_team_ref=defender_ref,
        loser_role="defender",
        draw=False,
    )
    observation["result"]["outcomes"][0]["outcome"] = "walkover"
    observation["result"]["outcomes"][1]["outcome"] = "defeat"

    assert observation["teams"][0]["alive"] is False
    assert observation["result"]["outcomes"][0]["alive_stacks"] == 0
    assert observation["result"]["outcomes"][0]["units_remaining"] == 0
    validate_observation(observation)


def test_non_walkover_cannot_claim_victory_while_both_teams_are_alive():
    observation = _observation()
    attacker_ref = observation["battle"]["attacking_team_ref"]
    defender_ref = observation["battle"]["defending_team_ref"]
    observation["battle"].update(active=False, finalized=True)
    observation["turn"].update(active_team_ref=None, active_troop_ref=None)
    observation["control"]["decision_token"] = None
    observation["result"].update(
        terminal=True,
        finalized=True,
        winner_team_ref=attacker_ref,
        winner_role="attacker",
        loser_team_ref=defender_ref,
        loser_role="defender",
    )
    observation["result"]["outcomes"][0]["outcome"] = "victory"
    observation["result"]["outcomes"][1]["outcome"] = "defeat"

    with pytest.raises(ValueError, match="terminal must be derived.*living stacks"):
        validate_observation(observation)


def test_non_walkover_cannot_remain_inconclusive_after_team_elimination():
    battle = FakeBattle()
    battle.b_hp = 0
    observation = battle.observe()
    observation["battle"].update(active=True, finalized=False)
    observation["result"].update(
        terminal=False,
        finalized=False,
        winner_team_ref=None,
        winner_role=None,
        loser_team_ref=None,
        loser_role=None,
        draw=False,
    )
    observation["result"]["outcomes"][0]["outcome"] = "inconclusive"
    observation["result"]["outcomes"][1]["outcome"] = "inconclusive"

    with pytest.raises(ValueError, match="terminal must be derived.*living stacks"):
        validate_observation(observation)


@pytest.mark.parametrize(
    ("a_hp", "b_hp", "terminal", "draw", "outcomes"),
    [
        (5, 5, False, False, ["inconclusive", "inconclusive"]),
        (5, 0, True, False, ["victory", "defeat"]),
        (0, 5, True, False, ["defeat", "victory"]),
        (0, 0, True, True, ["draw", "draw"]),
    ],
)
def test_non_walkover_result_is_derived_from_living_stack_aggregates(
    a_hp: int,
    b_hp: int,
    terminal: bool,
    draw: bool,
    outcomes: list[str],
):
    battle = FakeBattle()
    battle.a_hp = a_hp
    battle.b_hp = b_hp
    observation = battle.observe()

    assert observation["result"]["terminal"] is terminal
    assert observation["result"]["draw"] is draw
    assert [
        entry["outcome"] for entry in observation["result"]["outcomes"]
    ] == outcomes
    validate_observation(observation)


def test_walkover_pair_is_an_explicit_living_stack_derivation_exception():
    observation = _observation()
    attacker_ref = observation["battle"]["attacking_team_ref"]
    defender_ref = observation["battle"]["defending_team_ref"]
    observation["battle"].update(active=False, finalized=True)
    observation["turn"].update(active_team_ref=None, active_troop_ref=None)
    observation["control"]["decision_token"] = None
    observation["result"].update(
        terminal=True,
        finalized=True,
        winner_team_ref=attacker_ref,
        winner_role="attacker",
        loser_team_ref=defender_ref,
        loser_role="defender",
        draw=False,
    )
    observation["result"]["outcomes"][0]["outcome"] = "walkover"
    observation["result"]["outcomes"][1]["outcome"] = "defeat"

    assert all(team["alive"] for team in observation["teams"])
    validate_observation(observation)


def test_inactive_battle_requires_terminal_result():
    observation = _observation()
    observation["battle"]["active"] = False

    with pytest.raises(
        ValueError,
        match=r"battle\.active=false requires observation\.result\.terminal=true",
    ):
        validate_observation(observation)


def test_terminal_result_may_precede_battle_becoming_inactive():
    battle = FakeBattle()
    battle.b_hp = 0
    observation = battle.observe()
    observation["battle"].update(active=True, finalized=False)
    observation["result"]["finalized"] = False

    assert observation["result"]["terminal"] is True
    validate_observation(observation)
