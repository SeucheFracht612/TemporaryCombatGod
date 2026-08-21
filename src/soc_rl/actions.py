from __future__ import annotations

from typing import Any, Mapping

ACTION_SCHEMA = "soc-actions/0.4.2-factorized1"
SPELL_TARGET_SCHEMA = "soc-spell-targets/0.4.2-factorized1"

ACTION_TYPES = {
    "move",
    "attack",
    "wait",
    "end_turn",
    "cast_spell",
    "use_troop_ability",
}

SPELL_CHOICE_TYPE = "cast_spell_choice"


def validate_action(action: Mapping[str, Any]) -> None:
    if not isinstance(action, Mapping):
        raise TypeError("battle action must be an object")
    action_type = action.get("type")
    if action_type not in ACTION_TYPES:
        raise ValueError(f"unsupported battle action type: {action_type!r}")

    if action_type in {"move", "attack", "wait", "end_turn", "use_troop_ability"}:
        _required_int(action, "troop_id")
        _required_int(action, "team_id")

    if action_type == "move":
        _point(action.get("to"), "move.to")
    elif action_type == "attack":
        _point(action.get("target"), "attack.target")
    elif action_type == "cast_spell":
        _required_int(action, "team_id")
        _required_int(action, "spell_id")
        targets = action.get("targets")
        if not isinstance(targets, list):
            raise TypeError("cast_spell.targets must be a list")
        for index, target in enumerate(targets):
            _point(target, f"cast_spell.targets[{index}]")
    elif action_type == "use_troop_ability":
        if "ability_id" in action and action["ability_id"] is not None:
            _required_int(action, "ability_id")
        target = action.get("target")
        if target is not None:
            _point(target, "use_troop_ability.target")


def validate_spell_choice(choice: Mapping[str, Any]) -> None:
    if not isinstance(choice, Mapping):
        raise TypeError("spell action choice must be an object")
    if choice.get("type") != SPELL_CHOICE_TYPE:
        raise ValueError(f"unsupported spell action choice type: {choice.get('type')!r}")
    _required_int(choice, "team_id")
    _required_int(choice, "spell_id")
    targeting = choice.get("targeting")
    if not isinstance(targeting, Mapping):
        raise TypeError("cast_spell_choice.targeting must be an object")
    if targeting.get("mode") != "factorized":
        raise ValueError("cast_spell_choice.targeting.mode must be 'factorized'")
    count = _required_int(targeting, "target_count")
    if count <= 0:
        raise ValueError("factorized spell choice target_count must be positive")
    if targeting.get("options_rpc") != "battle.spell_target_options":
        raise ValueError("unsupported spell target options RPC")
    initial_option_count = targeting.get("initial_option_count")
    if initial_option_count is not None:
        if not isinstance(initial_option_count, int) or isinstance(initial_option_count, bool):
            raise TypeError("cast_spell_choice.targeting.initial_option_count must be an integer")
        if initial_option_count <= 0:
            raise ValueError("cast_spell_choice.targeting.initial_option_count must be positive")

    # Kept optional for wire compatibility with the first factorized prototype.
    # New bridges omit example_targets so battle.action_set never performs a full
    # multi-target completion search.
    example = targeting.get("example_targets", [])
    if not isinstance(example, list):
        raise TypeError("cast_spell_choice.targeting.example_targets must be a list")
    if example and len(example) != count:
        raise ValueError("spell choice example_targets length must match target_count")
    for index, target in enumerate(example):
        _point(target, f"cast_spell_choice.targeting.example_targets[{index}]")


def validate_spell_target_options(options: Mapping[str, Any]) -> None:
    if options.get("schema") != SPELL_TARGET_SCHEMA:
        raise ValueError(
            f"unsupported spell-target schema: {options.get('schema')!r}; expected {SPELL_TARGET_SCHEMA!r}"
        )
    _required_int(options, "spell_id")
    if not isinstance(options.get("stale"), bool):
        raise TypeError("spell target options stale must be a boolean")
    if options.get("stale"):
        return
    _required_int(options, "target_count")
    _required_int(options, "target_index")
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


def validate_action_set(action_set: Mapping[str, Any]) -> None:
    if action_set.get("schema") != ACTION_SCHEMA:
        raise ValueError(
            f"unsupported action schema: {action_set.get('schema')!r}; expected {ACTION_SCHEMA!r}"
        )
    if not action_set.get("battle_identifier"):
        raise ValueError("action set requires battle_identifier")
    if not action_set.get("state_hash"):
        raise ValueError("action set requires state_hash")

    actor = action_set.get("actor")
    if actor is not None and not isinstance(actor, Mapping):
        raise TypeError("action set actor must be an object or null")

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

    expected_count = len(actions) + len(spell_actions)
    if int(action_set.get("count", expected_count)) != expected_count:
        raise ValueError("action set count does not match concrete + spell choices")
    if int(action_set.get("concrete_count", len(actions))) != len(actions):
        raise ValueError("action set concrete_count does not match actions length")
    if int(action_set.get("spell_action_count", len(spell_actions))) != len(spell_actions):
        raise ValueError("action set spell_action_count does not match spell_actions length")

    complete = action_set.get("complete")
    if not isinstance(complete, bool):
        raise TypeError("action set complete must be a boolean")
    reasons = action_set.get("incomplete_reasons", [])
    if not isinstance(reasons, list) or any(not isinstance(reason, str) for reason in reasons):
        raise TypeError("action set incomplete_reasons must be a list of strings")
    if complete and reasons:
        raise ValueError("complete action set cannot have incomplete_reasons")


def _required_int(value: Mapping[str, Any], key: str) -> int:
    if key not in value or value[key] is None:
        raise ValueError(f"action requires {key}")
    try:
        return int(value[key])
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{key} must be an integer") from exc


def _point(value: Any, label: str) -> None:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be an object with x/y")
    for axis in ("x", "y"):
        if axis not in value:
            raise ValueError(f"{label} requires {axis}")
        try:
            int(value[axis])
        except (TypeError, ValueError) as exc:
            raise TypeError(f"{label}.{axis} must be an integer") from exc
