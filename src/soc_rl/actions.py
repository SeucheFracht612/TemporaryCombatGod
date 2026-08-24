from __future__ import annotations

import math
from typing import Any, Callable, Mapping, TypeVar

from .opaque_identity import (
    CommanderRef,
    TeamRef,
    TroopRef,
    validate_commander_ref,
    validate_team_ref,
    validate_troop_ref,
)

ACTION_SCHEMA = "soc-actions/1"
SPELL_TARGET_SCHEMA = "soc-spell-targets/1"

# These wire codes are deliberately closed.  They are safe control-flow labels,
# not a place for exception messages, reflection details, spell names, ids, or
# other engine-internal diagnostics.  Changing either set requires a schema bump.
ACTION_SET_INCOMPLETE_REASON_SCHEMA = "soc-action-incomplete-reasons/1"
ACTION_SET_INCOMPLETE_REASONS = frozenset(
    {
        "active_actor_unavailable",
        "spell_commander_unavailable",
        "spell_definitions_unavailable",
        "spell_identity_unavailable",
        "spell_metadata_unavailable",
        "spell_target_count_invalid",
        "spell_target_search_exhausted",
        "spell_validation_unavailable",
        "troop_ability_identity_unavailable",
        "troop_ability_metadata_unavailable",
        "troop_ability_validation_unavailable",
    }
)

# The policy facade can additionally synthesize this code when the observation and
# action-set RPCs race.  It is not emitted by battle.action_set itself.
LEGAL_ACTION_SET_INCOMPLETE_REASONS = frozenset(
    {*ACTION_SET_INCOMPLETE_REASONS, "decision_point_stale"}
)

STALE_REASON_SCHEMA = "soc-stale-reasons/1"
STEP_STALE_REASONS = frozenset(
    {
        "battle_terminal",
        "decision_point_stale",
    }
)
SPELL_STALE_REASONS = frozenset(
    {
        "battle_terminal",
        "decision_point_stale",
    }
)
AGENT_STALE_REASONS = STEP_STALE_REASONS

ACTION_TYPES = {
    "move",
    "attack",
    "wait",
    "end_turn",
    "cast_spell",
    "use_troop_ability",
}

SPELL_CHOICE_TYPE = "cast_spell_choice"

_ACTION_FIELDS = {
    "move": frozenset({"type", "troop_ref", "team_ref", "to"}),
    "attack": frozenset({"type", "troop_ref", "team_ref", "target"}),
    "wait": frozenset({"type", "troop_ref", "team_ref"}),
    "end_turn": frozenset({"type", "troop_ref", "team_ref"}),
    "cast_spell": frozenset(
        {
            "type",
            "team_ref",
            "commander_ref",
            "spell_id",
            "spell",
            "targets",
        }
    ),
    "use_troop_ability": frozenset(
        {
            "type",
            "troop_ref",
            "team_ref",
            "ability_id",
            "ability",
            "target",
        }
    ),
}
_SPELL_CHOICE_FIELDS = frozenset(
    {
        "type",
        "team_ref",
        "commander_ref",
        "spell_id",
        "spell",
        "targeting",
    }
)
_SPELL_TARGETING_FIELDS = frozenset(
    {
        "mode",
        "target_count",
        "target_type",
        "effect_type",
        "initial_option_count",
    }
)
_ACTION_SET_FIELDS = frozenset(
    {
        "schema",
        "actor",
        "complete",
        "incomplete_reasons",
        "diagnostics",
        "concrete_count",
        "spell_action_count",
        "count",
        "actions",
        "spell_actions",
    }
)
_ACTION_SET_ACTOR_FIELDS = frozenset(
    {"troop_ref", "team_ref", "commander_ref"}
)
_ACTION_SET_DIAGNOSTIC_COUNTER_FIELDS = frozenset(
    {
        "spell_definitions_seen",
        "spell_validation_calls",
        "spell_target_candidate_checks",
        "troop_ability_validation_calls",
    }
)
_ACTION_SET_DIAGNOSTIC_FIELDS = frozenset(
    {*_ACTION_SET_DIAGNOSTIC_COUNTER_FIELDS, "action_set_ms"}
)

_SPELL_TARGET_COMMON_FIELDS = frozenset(
    {
        "schema",
        "actor",
        "spell_id",
        "stale",
        "stale_reason",
        "complete",
        "can_cast",
        "options_complete",
        "selected_targets",
        "options",
    }
)
_SPELL_TARGET_ACTIVE_FIELDS = frozenset(
    {
        *_SPELL_TARGET_COMMON_FIELDS,
        "spell",
        "target_count",
        "target_index",
        "target_type",
        "effect_type",
        "diagnostics",
    }
)
_SPELL_TARGET_DIAGNOSTIC_FIELDS = frozenset(
    {
        "spell_validation_calls",
        "spell_target_candidate_checks",
        "search_nodes",
    }
)

_RefT = TypeVar("_RefT", TeamRef, TroopRef, CommanderRef)


def validate_action(action: Mapping[str, Any]) -> None:
    if not isinstance(action, Mapping):
        raise TypeError("battle action must be an object")
    action_type = action.get("type")
    if action_type not in ACTION_TYPES:
        raise ValueError(f"unsupported battle action type: {action_type!r}")
    _require_exact_fields(action, _ACTION_FIELDS[action_type], f"{action_type} action")

    if action_type in {"move", "attack", "wait", "end_turn", "use_troop_ability"}:
        _required_ref(action, "troop_ref", validate_troop_ref)
        _required_ref(action, "team_ref", validate_team_ref)

    if action_type == "move":
        _point(action.get("to"), "move.to")
    elif action_type == "attack":
        _point(action.get("target"), "attack.target")
    elif action_type == "cast_spell":
        _required_ref(action, "team_ref", validate_team_ref)
        _required_ref(action, "commander_ref", validate_commander_ref)
        _required_int(action, "spell_id")
        _optional_identifier(action, "spell", "cast_spell")
        targets = action.get("targets")
        if not isinstance(targets, list):
            raise TypeError("cast_spell.targets must be a list")
        for index, target in enumerate(targets):
            _point(target, f"cast_spell.targets[{index}]")
    elif action_type == "use_troop_ability":
        if "ability_id" in action and action["ability_id"] is not None:
            _required_int(action, "ability_id")
        _optional_identifier(action, "ability", "use_troop_ability")
        target = action.get("target")
        if target is not None:
            _point(target, "use_troop_ability.target")


def validate_spell_choice(choice: Mapping[str, Any]) -> None:
    if not isinstance(choice, Mapping):
        raise TypeError("spell action choice must be an object")
    if choice.get("type") != SPELL_CHOICE_TYPE:
        raise ValueError(f"unsupported spell action choice type: {choice.get('type')!r}")
    _require_exact_fields(choice, _SPELL_CHOICE_FIELDS, "cast_spell_choice")
    _required_ref(choice, "team_ref", validate_team_ref)
    _required_ref(choice, "commander_ref", validate_commander_ref)
    _required_int(choice, "spell_id")
    _optional_identifier(choice, "spell", "cast_spell_choice")
    targeting = choice.get("targeting")
    if not isinstance(targeting, Mapping):
        raise TypeError("cast_spell_choice.targeting must be an object")
    if set(targeting) != _SPELL_TARGETING_FIELDS:
        missing = sorted(_SPELL_TARGETING_FIELDS - set(targeting))
        unknown = sorted(set(targeting) - _SPELL_TARGETING_FIELDS)
        raise ValueError(
            "cast_spell_choice.targeting fields do not match the closed "
            f"contract (missing={missing}, unknown={unknown})"
        )
    if targeting.get("mode") != "factorized":
        raise ValueError("cast_spell_choice.targeting.mode must be 'factorized'")
    count = _required_int(targeting, "target_count")
    if count <= 0:
        raise ValueError("factorized spell choice target_count must be positive")
    for field in ("target_type", "effect_type"):
        value = targeting.get(field)
        if not isinstance(value, str) or not value.strip() or value == "Unknown":
            raise ValueError(f"cast_spell_choice.targeting.{field} requires stable metadata")
    initial_option_count = targeting["initial_option_count"]
    if not isinstance(initial_option_count, int) or isinstance(initial_option_count, bool):
        raise TypeError("cast_spell_choice.targeting.initial_option_count must be an integer")
    if initial_option_count <= 0:
        raise ValueError("cast_spell_choice.targeting.initial_option_count must be positive")


def validate_spell_target_options(options: Mapping[str, Any]) -> None:
    if not isinstance(options, Mapping):
        raise TypeError("spell target options must be an object")
    if options.get("schema") != SPELL_TARGET_SCHEMA:
        raise ValueError(
            f"unsupported spell-target schema: {options.get('schema')!r}; expected {SPELL_TARGET_SCHEMA!r}"
        )
    _required_int(options, "spell_id")
    if not isinstance(options.get("stale"), bool):
        raise TypeError("spell target options stale must be a boolean")
    stale = bool(options["stale"])
    _require_exact_fields(
        options,
        _SPELL_TARGET_COMMON_FIELDS if stale else _SPELL_TARGET_ACTIVE_FIELDS,
        "spell target options",
    )

    actor = options.get("actor")
    if not isinstance(actor, Mapping):
        raise TypeError("spell target options actor must be an object")
    actor_troop_ref, actor_team_ref, actor_commander_ref = _validate_actor(actor)

    if not isinstance(options.get("complete"), bool):
        raise TypeError("spell target options complete must be a boolean")
    if not isinstance(options.get("can_cast"), bool):
        raise TypeError("spell target options can_cast must be a boolean")
    if not isinstance(options.get("options_complete"), bool):
        raise TypeError("spell target options options_complete must be a boolean")
    selected = options.get("selected_targets")
    if not isinstance(selected, list):
        raise TypeError("spell target options selected_targets must be a list")
    for index, target in enumerate(selected):
        _point(target, f"spell_target_options.selected_targets[{index}]")
    candidates = options.get("options")
    if not isinstance(candidates, list):
        raise TypeError("spell target options options must be a list")
    for index, target in enumerate(candidates):
        _point(target, f"spell_target_options.options[{index}]")
    _require_exactly_unique(candidates, "spell target options")

    if stale:
        stale_reason = options.get("stale_reason")
        if not isinstance(stale_reason, str) or not stale_reason.strip():
            raise ValueError("stale spell target options require stale_reason")
        validate_spell_stale_reason(stale_reason)
        if options["complete"] or options["can_cast"] or options["options_complete"]:
            raise ValueError("stale spell target options cannot report a complete mask")
        if candidates:
            raise ValueError("stale spell target options cannot contain candidates")
        if any(
            value is not None
            for value in (actor_troop_ref, actor_team_ref, actor_commander_ref)
        ) and actor_commander_ref is None:
            raise ValueError("stale spell target actor must be all-null or complete")
        return

    if options.get("stale_reason") is not None:
        raise ValueError("non-stale spell target options stale_reason must be null")
    if (
        actor_troop_ref is None
        or actor_team_ref is None
        or actor_commander_ref is None
    ):
        raise ValueError("non-stale spell target options require a complete actor")

    target_count = _required_int(options, "target_count")
    target_index = _required_int(options, "target_index")
    if target_count <= 0:
        raise ValueError("spell target options target_count must be positive")
    if target_index != len(selected) or target_index > target_count:
        raise ValueError(
            "spell target options target_index must match selected_targets and not exceed target_count"
        )
    if options["complete"] != (target_index == target_count):
        raise ValueError("spell target options complete flag disagrees with target progress")
    if options["can_cast"] and not options["complete"]:
        raise ValueError("spell target options can_cast requires a complete target list")
    for field in ("spell", "target_type", "effect_type"):
        value = options.get(field)
        if not isinstance(value, str) or not value.strip() or value == "Unknown":
            raise ValueError(f"spell target options {field} requires stable metadata")
    diagnostics = options.get("diagnostics")
    if not isinstance(diagnostics, Mapping):
        raise TypeError("spell target options diagnostics must be an object")
    _require_exact_fields(
        diagnostics,
        _SPELL_TARGET_DIAGNOSTIC_FIELDS,
        "spell target options diagnostics",
    )
    for field in _SPELL_TARGET_DIAGNOSTIC_FIELDS:
        if _required_int(diagnostics, field) < 0:
            raise ValueError(f"spell target options diagnostics {field} must be nonnegative")


def validate_action_set(action_set: Mapping[str, Any]) -> None:
    if not isinstance(action_set, Mapping):
        raise TypeError("action set must be an object")
    _require_exact_fields(action_set, _ACTION_SET_FIELDS, "action set")
    if action_set.get("schema") != ACTION_SCHEMA:
        raise ValueError(
            f"unsupported action schema: {action_set.get('schema')!r}; expected {ACTION_SCHEMA!r}"
        )
    actor = action_set.get("actor")
    if not isinstance(actor, Mapping):
        raise TypeError("action set actor must be an object")
    actor_troop_ref, actor_team_ref, actor_commander_ref = _validate_actor(actor)

    diagnostics = action_set.get("diagnostics")
    if not isinstance(diagnostics, Mapping):
        raise TypeError("action set diagnostics must be an object")
    _require_exact_fields(
        diagnostics,
        _ACTION_SET_DIAGNOSTIC_FIELDS,
        "action set diagnostics",
    )
    for field in _ACTION_SET_DIAGNOSTIC_COUNTER_FIELDS:
        if _required_int(diagnostics, field) < 0:
            raise ValueError(f"action set diagnostics {field} must be nonnegative")
    action_set_ms = diagnostics["action_set_ms"]
    if not isinstance(action_set_ms, (int, float)) or isinstance(action_set_ms, bool):
        raise TypeError("action set diagnostics action_set_ms must be a number")
    if not math.isfinite(action_set_ms):
        raise ValueError("action set diagnostics action_set_ms must be finite")
    if action_set_ms < 0:
        raise ValueError("action set diagnostics action_set_ms must be nonnegative")

    complete = action_set.get("complete")
    if not isinstance(complete, bool):
        raise TypeError("action set complete must be a boolean")
    reasons = action_set.get("incomplete_reasons")
    if not isinstance(reasons, list) or any(
        not isinstance(reason, str) or not reason.strip() for reason in reasons
    ):
        raise TypeError(
            "action set incomplete_reasons must be a list of non-empty strings"
        )
    if complete and reasons:
        raise ValueError("complete action set cannot have incomplete_reasons")
    if not complete and not reasons:
        raise ValueError("incomplete action set requires at least one incomplete reason")
    if reasons != sorted(set(reasons)):
        raise ValueError("action set incomplete_reasons must be sorted unique")
    for reason in reasons:
        validate_action_set_incomplete_reason(reason)

    actions = action_set.get("actions")
    if not isinstance(actions, list):
        raise TypeError("action set actions must be a list")
    for action in actions:
        validate_action(action)

    spell_actions = action_set.get("spell_actions", [])
    if not isinstance(spell_actions, list):
        raise TypeError("action set spell_actions must be a list")
    for choice in spell_actions:
        validate_spell_choice(choice)
    _require_exactly_unique(
        [*actions, *spell_actions], "action-set decisions"
    )

    if actor_troop_ref is None and (actions or spell_actions):
        raise ValueError("action set without an actor cannot contain actions")
    if actor_troop_ref is not None and actor_team_ref is not None:
        for index, action in enumerate(actions):
            action_team_ref = _required_ref(
                action, "team_ref", validate_team_ref
            )
            if action_team_ref != actor_team_ref:
                raise ValueError(
                    f"actions[{index}].team_ref does not match action set actor"
                )
            if action.get("type") == "cast_spell":
                action_commander_ref = _required_ref(
                    action, "commander_ref", validate_commander_ref
                )
                if actor_commander_ref is None:
                    raise ValueError("spell action requires an actor commander_ref")
                if action_commander_ref != actor_commander_ref:
                    raise ValueError(
                        f"actions[{index}].commander_ref does not match action set actor"
                    )
            else:
                action_troop_ref = _required_ref(
                    action, "troop_ref", validate_troop_ref
                )
                if action_troop_ref != actor_troop_ref:
                    raise ValueError(
                        f"actions[{index}].troop_ref does not match action set actor"
                    )
            if (
                complete
                and action.get("type") == "use_troop_ability"
                and action.get("ability_id") is None
            ):
                raise ValueError(
                    "complete action set troop-ability actions require ability_id"
                )
        for index, choice in enumerate(spell_actions):
            if _required_ref(choice, "team_ref", validate_team_ref) != actor_team_ref:
                raise ValueError(
                    f"spell_actions[{index}].team_ref does not match action set actor"
                )
            choice_commander_ref = _required_ref(
                choice, "commander_ref", validate_commander_ref
            )
            if actor_commander_ref is None:
                raise ValueError("spell action choice requires an actor commander_ref")
            if choice_commander_ref != actor_commander_ref:
                raise ValueError(
                    f"spell_actions[{index}].commander_ref does not match action set actor"
                )

    if actor_commander_ref is None and any(
        action.get("type") == "cast_spell" for action in actions
    ):
        raise ValueError("cast-spell actions require an actor commander_ref")

    expected_count = len(actions) + len(spell_actions)
    if _required_int(action_set, "count") != expected_count:
        raise ValueError("action set count does not match concrete + spell choices")
    if _required_int(action_set, "concrete_count") != len(actions):
        raise ValueError("action set concrete_count does not match actions length")
    if _required_int(action_set, "spell_action_count") != len(spell_actions):
        raise ValueError("action set spell_action_count does not match spell_actions length")


def _required_int(value: Mapping[str, Any], key: str) -> int:
    if key not in value or value[key] is None:
        raise ValueError(f"action requires {key}")
    result = value[key]
    if not isinstance(result, int) or isinstance(result, bool):
        raise TypeError(f"{key} must be an integer")
    return result


def _required_ref(
    value: Mapping[str, Any],
    key: str,
    validator: Callable[[object], _RefT],
) -> _RefT:
    if key not in value or value[key] is None:
        raise ValueError(f"action requires {key}")
    return validator(value[key])


def _validate_actor(
    actor: Mapping[str, Any],
) -> tuple[TroopRef | None, TeamRef | None, CommanderRef | None]:
    _require_exact_fields(actor, _ACTION_SET_ACTOR_FIELDS, "action actor")
    raw_troop_ref = actor.get("troop_ref")
    raw_team_ref = actor.get("team_ref")
    raw_commander_ref = actor.get("commander_ref")
    if raw_troop_ref is None and raw_team_ref is None and raw_commander_ref is None:
        return None, None, None
    if raw_troop_ref is None or raw_team_ref is None:
        raise ValueError(
            "action actor troop_ref and team_ref must both be null or both be set"
        )
    troop_ref = validate_troop_ref(raw_troop_ref)
    team_ref = validate_team_ref(raw_team_ref)
    commander_ref = (
        None
        if raw_commander_ref is None
        else validate_commander_ref(raw_commander_ref)
    )
    return troop_ref, team_ref, commander_ref


def _point(value: Any, label: str) -> None:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be an object with x/y")
    if set(value) != {"x", "y"}:
        raise ValueError(f"{label} must contain exactly x and y")
    for axis in ("x", "y"):
        if axis not in value:
            raise ValueError(f"{label} requires {axis}")
        if not isinstance(value[axis], int) or isinstance(value[axis], bool):
            raise TypeError(f"{label}.{axis} must be an integer")


def validate_action_set_incomplete_reason(
    reason: str, *, policy: bool = False
) -> None:
    allowed = (
        LEGAL_ACTION_SET_INCOMPLETE_REASONS
        if policy
        else ACTION_SET_INCOMPLETE_REASONS
    )
    if reason not in allowed:
        raise ValueError(
            f"unsupported {'policy ' if policy else ''}action-set incomplete reason: "
            f"{reason!r}"
        )


def validate_step_stale_reason(reason: str) -> None:
    if reason not in STEP_STALE_REASONS:
        raise ValueError(f"unsupported battle-step stale reason: {reason!r}")


def validate_spell_stale_reason(reason: str) -> None:
    if reason not in SPELL_STALE_REASONS:
        raise ValueError(f"unsupported spell stale reason: {reason!r}")


def validate_agent_stale_reason(reason: str) -> None:
    if reason not in AGENT_STALE_REASONS:
        raise ValueError(f"unsupported agent stale reason: {reason!r}")


def _require_exact_fields(
    value: Mapping[str, Any], expected: frozenset[str], label: str
) -> None:
    missing = sorted(expected - set(value))
    unknown = sorted(set(value) - expected)
    if missing or unknown:
        raise ValueError(
            f"{label} fields do not match the closed contract "
            f"(missing={missing}, unknown={unknown})"
        )


def _optional_identifier(
    value: Mapping[str, Any], key: str, label: str
) -> None:
    if key not in value or value[key] is None:
        return
    identifier = value[key]
    if not isinstance(identifier, str) or not identifier.strip():
        raise ValueError(f"{label}.{key} must be a non-empty string or null")


def _require_exactly_unique(values: list[Any], label: str) -> None:
    for index, value in enumerate(values):
        if any(_exact_value(value, previous) for previous in values[:index]):
            raise ValueError(f"{label} must be exact-structurally unique")


def _exact_value(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, Mapping):
        return left.keys() == right.keys() and all(
            _exact_value(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _exact_value(a, b) for a, b in zip(left, right, strict=True)
        )
    return bool(left == right)
