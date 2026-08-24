from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from ..actions import (
    SPELL_CHOICE_TYPE,
    validate_action,
    validate_action_set,
    validate_spell_choice,
)
from ..observation import AgentObservation, owned_agent_observation, policy_view
from ..protocol import BattleActionSet, DecisionPointStaleError
from .contracts import LegalActionSet


def prepare_selection(
    observation: Mapping[str, Any],
    action_set: BattleActionSet | LegalActionSet,
) -> tuple[AgentObservation, list[dict[str, Any]]]:
    """Validate one policy-facing decision point and return owned candidates."""

    if not isinstance(observation, Mapping):
        raise TypeError("agent observation must be an object")
    if isinstance(action_set, LegalActionSet):
        semantic_observation = owned_agent_observation(observation)
        if not action_set.complete:
            raise RuntimeError(
                "refusing to select from an incomplete action set: "
                + "; ".join(action_set.incomplete_reasons)
            )
        candidates = validated_decisions(action_set.decisions)
        if not candidates:
            if semantic_observation["result"]["terminal"]:
                raise RuntimeError("no legal action is available in a terminal battle")
            raise RuntimeError("no legal action is available in this decision state")
        return semantic_observation, candidates
    if not isinstance(action_set, BattleActionSet):
        raise TypeError("agent action_set must be a BattleActionSet or LegalActionSet")

    semantic_observation, candidates = validate_decision_point(observation, action_set)

    if not action_set.complete:
        raise RuntimeError(
            "refusing to select from an incomplete action set: "
            + "; ".join(action_set.incomplete_reasons)
        )

    if not candidates:
        if semantic_observation["result"]["terminal"]:
            raise RuntimeError("no legal action is available in a terminal battle")
        raise RuntimeError("no legal action is available in this decision state")
    return semantic_observation, candidates


def validate_decision_point(
    observation: Mapping[str, Any],
    action_set: BattleActionSet,
) -> tuple[AgentObservation, list[dict[str, Any]]]:
    """Validate public actor coherence without requiring a complete mask.

    Lease, battle and hash coherence is enforced inside the low-level environment
    and bridge.  This runner boundary deliberately has no access to those values.
    Policies receive only the returned projection and a separately owned
    :class:`LegalActionSet`.
    """

    if not isinstance(observation, Mapping):
        raise TypeError("agent observation must be an object")
    if not isinstance(action_set, BattleActionSet):
        raise TypeError("agent action_set must be a BattleActionSet")

    semantic_observation = (
        policy_view(observation)
        if "control" in observation
        else owned_agent_observation(observation)
    )
    _validate_normalized_action_set(action_set)

    turn = semantic_observation["turn"]
    if action_set.troop_ref != turn["active_troop_ref"] or (
        action_set.team_ref != turn["active_team_ref"]
    ):
        raise DecisionPointStaleError(
            "decision_point_stale",
            "observation and action set active actor disagree",
        )
    if action_set.troop_ref is not None:
        active_troop = next(
            (
                troop
                for troop in semantic_observation["troops"]
                if troop["troop_ref"] == action_set.troop_ref
            ),
            None,
        )
        if active_troop is None or (
            active_troop["commander_ref"] != action_set.commander_ref
        ):
            raise DecisionPointStaleError(
                "decision_point_stale",
                "observation and action set active commander disagree",
            )

    candidates = validated_decisions([*action_set.actions, *action_set.spell_actions])
    return semantic_observation, candidates


def validated_decisions(
    decisions: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Validate concrete actions and factorized spell choices without aliasing input."""

    if not isinstance(decisions, Sequence) or isinstance(
        decisions, (str, bytes, bytearray)
    ):
        raise TypeError("legal decisions must be a sequence of objects")

    result: list[dict[str, Any]] = []
    for index, decision in enumerate(decisions):
        if not isinstance(decision, Mapping):
            raise TypeError(f"legal decisions[{index}] must be an object")
        if decision.get("type") == SPELL_CHOICE_TYPE:
            validate_spell_choice(decision)
        else:
            validate_action(decision)
        result.append(deepcopy(dict(decision)))
    return result


def copy_decision(decision: Mapping[str, Any]) -> dict[str, Any]:
    return deepcopy(dict(decision))


def point_key(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, Mapping):
        return None
    x = value.get("x")
    y = value.get("y")
    if (
        not isinstance(x, int)
        or isinstance(x, bool)
        or not isinstance(y, int)
        or isinstance(y, bool)
    ):
        return None
    return x, y


def decision_identity(decision: Mapping[str, Any]) -> tuple[Any, ...]:
    """Stable tie-breaker made only from validated, public action fields."""

    target = point_key(decision.get("target"))
    destination = point_key(decision.get("to"))
    targets = decision.get("targets")
    target_points = (
        tuple(point for value in targets if (point := point_key(value)) is not None)
        if isinstance(targets, list)
        else ()
    )
    targeting = decision.get("targeting")
    target_count = targeting.get("target_count") if isinstance(targeting, Mapping) else None
    return (
        str(decision.get("type", "")),
        _optional_public_int(decision.get("spell_id")),
        _optional_public_int(decision.get("ability_id")),
        _optional_point(destination),
        _optional_point(target),
        target_points,
        _optional_public_int(target_count),
    )


def _validate_normalized_action_set(action_set: BattleActionSet) -> None:
    if not isinstance(action_set.raw, Mapping):
        raise TypeError("BattleActionSet.raw must be an object")
    validate_action_set(action_set.raw)

    raw = action_set.raw
    actor = raw["actor"]
    expected_reasons = tuple(raw["incomplete_reasons"])
    expected_actions = tuple(raw["actions"])
    expected_spell_actions = tuple(raw["spell_actions"])

    normalized_fields = (
        ("troop_ref", action_set.troop_ref, actor["troop_ref"]),
        ("team_ref", action_set.team_ref, actor["team_ref"]),
        ("commander_ref", action_set.commander_ref, actor["commander_ref"]),
        ("actions", action_set.actions, expected_actions),
        ("spell_actions", action_set.spell_actions, expected_spell_actions),
        ("complete", action_set.complete, raw["complete"]),
        ("incomplete_reasons", action_set.incomplete_reasons, expected_reasons),
    )
    for field, normalized, expected in normalized_fields:
        if normalized != expected:
            raise ValueError(f"BattleActionSet.{field} disagrees with its raw contract")


def _optional_public_int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else -1


def _optional_point(value: tuple[int, int] | None) -> tuple[int, int, int]:
    return (0, 0, 0) if value is None else (1, value[0], value[1])
