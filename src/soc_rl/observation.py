from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from collections.abc import Callable
from functools import wraps
from typing import Any, Literal, Mapping, ParamSpec, TypeAlias, TypeVar, cast

from ._agent_boundary import _SanitizedAgentError, _scrub_exception
from .battle_role import BattleRole, BattleRoleBijection, validate_battle_role
from .decision_binding import validate_decision_token
from .opaque_identity import (
    CommanderRef,
    MapEntityRef,
    TeamRef,
    TroopRef,
    validate_commander_ref,
    validate_map_entity_ref,
    validate_team_ref,
    validate_troop_ref,
)

OBSERVATION_SCHEMA = "soc-battle/1"
RAW_OBSERVATION_SCHEMA = "soc-battle-raw/2"
AGENT_OBSERVATION_SCHEMA = "soc-agent-observation/2"
INCOMPLETE_AGENT_OBSERVATION_SCHEMA = "soc-incomplete-agent-observation/1"
AGENT_OBSERVATION_ERROR_SCHEMA = "soc-agent-observation-error/1"
SPELL_CATALOG_SCHEMA = "soc-spell-catalog/1"
TROOP_ABILITY_CATALOG_SCHEMA = "soc-troop-ability-catalog/1"

IncompleteAgentObservationReason: TypeAlias = Literal[
    "terrain_layers",
    "map_entity_geometry",
    "troops",
    "commander_semantics",
    "spells",
    "troop_abilities",
    "battle_result",
]
INCOMPLETE_AGENT_OBSERVATION_REASONS = frozenset(
    {
        "terrain_layers",
        "map_entity_geometry",
        "troops",
        "commander_semantics",
        "spells",
        "troop_abilities",
        "battle_result",
    }
)


class AgentObservationError(ValueError, _SanitizedAgentError):
    """A policy observation could not be safely validated or projected."""

    schema = AGENT_OBSERVATION_ERROR_SCHEMA

    def __init__(self) -> None:
        super().__init__("AgentObservation is unavailable; details redacted")

    def _sanitized_copy(self) -> "AgentObservationError":
        return AgentObservationError()


class IncompleteAgentObservationError(ValueError, _SanitizedAgentError):
    """A valid wire observation is not complete enough for policy/value use.

    The exception deliberately retains only closed semantic reason codes.  It does
    not retain the wire envelope, race-control values, or partially observed data.
    """

    schema = INCOMPLETE_AGENT_OBSERVATION_SCHEMA

    def __init__(self, reasons: tuple[IncompleteAgentObservationReason, ...]) -> None:
        reason_codes = tuple(reasons)
        if not reason_codes:
            raise ValueError("incomplete AgentObservation requires at least one reason")
        if reason_codes != tuple(sorted(set(reason_codes))):
            raise ValueError(
                "incomplete AgentObservation reasons must be sorted and unique"
            )
        if any(
            reason not in INCOMPLETE_AGENT_OBSERVATION_REASONS
            for reason in reason_codes
        ):
            raise ValueError("unsupported incomplete AgentObservation reason")
        self.reasons = reason_codes
        self.reason_codes = reason_codes
        super().__init__(
            "AgentObservation is unavailable because player-legal semantics are "
            f"incomplete: {', '.join(reason_codes)}"
        )

    def _sanitized_copy(self) -> "IncompleteAgentObservationError":
        return IncompleteAgentObservationError(self.reasons)


_P = ParamSpec("_P")
_R = TypeVar("_R")
_RefT = TypeVar("_RefT", TeamRef, TroopRef, CommanderRef, MapEntityRef)


def _agent_observation_boundary(
    operation: Callable[_P, _R],
) -> Callable[_P, _R]:
    """Discard malformed wire details before a policy projection error escapes."""

    @wraps(operation)
    def boundary(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        replacement: BaseException | None = None
        try:
            return operation(*args, **kwargs)
        except Exception as error:
            if isinstance(error, _SanitizedAgentError):
                replacement = error._sanitized_copy()
            else:
                replacement = AgentObservationError()
            _scrub_exception(error)

        # Raise only after leaving the except block so the replacement has neither
        # cause nor context.  The input may be an entire controller wire envelope;
        # remove it from this final traceback frame before raising.
        args = cast(Any, ())
        kwargs = cast(Any, {})
        if replacement is not None:
            raise replacement from None
        raise AssertionError("unreachable observation boundary state")

    return boundary


_AGENT_OBSERVATION_CONSTRUCTION_TOKEN = object()


class AgentObservation(dict[str, Any]):
    """Nominal, validated mapping containing only complete player-legal semantics.

    Instances are created by :func:`policy_view`; a plain ``dict`` is never an
    ``AgentObservation`` merely because it has a similar shape.  The top-level
    mapping is read-only.  Nested values remain ordinary JSON containers for
    ergonomic model preprocessing, and every public handoff receives an owned copy.
    """

    __slots__ = ()

    def __init__(
        self,
        value: Mapping[str, Any],
        *,
        _construction_token: object | None = None,
    ) -> None:
        if _construction_token is not _AGENT_OBSERVATION_CONSTRUCTION_TOKEN:
            raise TypeError("AgentObservation instances are created by policy_view()")
        dict.__init__(self, deepcopy(dict(value)))

    @classmethod
    def _from_validated(cls, value: Mapping[str, Any]) -> "AgentObservation":
        return cls(
            value,
            _construction_token=_AGENT_OBSERVATION_CONSTRUCTION_TOKEN,
        )

    @property
    def contract_schema(self) -> str:
        return AGENT_OBSERVATION_SCHEMA

    def copy(self) -> "AgentObservation":
        return AgentObservation._from_validated(self)

    def __copy__(self) -> "AgentObservation":
        return self.copy()

    def __deepcopy__(self, memo: dict[int, Any]) -> "AgentObservation":
        existing = memo.get(id(self))
        if isinstance(existing, AgentObservation):
            return existing
        copied = AgentObservation._from_validated(deepcopy(dict(self), memo))
        memo[id(self)] = copied
        return copied

    @staticmethod
    def _read_only(*_args: Any, **_kwargs: Any) -> None:
        raise TypeError("AgentObservation is a read-only mapping")

    __setitem__ = _read_only
    __delitem__ = _read_only
    clear = _read_only
    pop = _read_only
    setdefault = _read_only
    update = _read_only
    # A single variadic guard intentionally implements both overloads of dict.__ior__;
    # typeshed cannot express an overloaded mutator that unconditionally raises.
    __ior__ = _read_only  # type: ignore[assignment]

    def popitem(self) -> tuple[str, Any]:
        raise TypeError("AgentObservation is a read-only mapping")

# These are not legitimate tactical observations. Some are useful bridge/debug
# metadata, but they must never leak into the policy-facing semantic payload.
_FORBIDDEN_SEMANTIC_KEYS = {
    "battle_identifier",
    "state_hash",
    "decision_token",
    "instance_random_seed",
    "random_seed",
    "rng_state",
    "ai",
    "ai_state",
    "built_in_ai_target",
    "blackboard",
    "utility_score",
    "threat_level",
    "defender_threat_level",
    "serializer_reference_id",
    "serializer_ref_id",
    "client_id",
    "client_ids",
    "synced_clients",
    "spectating_clients",
}

_REQUIRED_TOP_LEVEL = {
    "schema",
    "control",
    "battle",
    "board",
    "turn",
    "teams",
    "troops",
    "commanders",
    "spell_catalog",
    "troop_ability_catalog",
    "initiative",
    "map_entities",
    "result",
    "completeness",
}


# ``soc-battle/1`` is the closed controller/wire schema and
# ``soc-agent-observation/2`` is its closed policy projection. Adding a semantic
# field requires a new applicable schema identifier, so silently forwarding an
# unknown nested field is never forward compatibility: it is an unversioned
# contract change and potentially a hidden-information leak. This tree is used both
# to reject unknown wire fields and to independently rebuild the policy payload from
# known fields only.
_POLICY_LEAF = object()
_POINT_POLICY_FIELDS = {"x": _POLICY_LEAF, "y": _POLICY_LEAF}
_ESSENCE_POLICY_FIELDS = {
    "Order": _POLICY_LEAF,
    "Creation": _POLICY_LEAF,
    "Chaos": _POLICY_LEAF,
    "Arcana": _POLICY_LEAF,
    "Destruction": _POLICY_LEAF,
}
_TERRAIN_POLICY_FIELDS = {
    "theme_id": _POLICY_LEAF,
    "type_id": _POLICY_LEAF,
    "custom_type_id": _POLICY_LEAF,
    "decoration_id": _POLICY_LEAF,
    "effect_id": _POLICY_LEAF,
    "water_id": _POLICY_LEAF,
    "standalone_decoration_id": _POLICY_LEAF,
    "road_id": _POLICY_LEAF,
    "bridge_id": _POLICY_LEAF,
}
_BOARD_CELL_POLICY_FIELDS = {
    "position": _POINT_POLICY_FIELDS,
    "elevation": _POLICY_LEAF,
    "walkable_static": _POLICY_LEAF,
    "terrain": _TERRAIN_POLICY_FIELDS,
    "occupant_troop_ref": _POLICY_LEAF,
    "map_entity_refs": (_POLICY_LEAF,),
    "blocking_map_entity_refs": (_POLICY_LEAF,),
    "interaction_map_entity_refs": (_POLICY_LEAF,),
}
_TEAM_POLICY_FIELDS = {
    "team_ref": _POLICY_LEAF,
    "role": _POLICY_LEAF,
    "name": _POLICY_LEAF,
    "faction_index": _POLICY_LEAF,
    "alive": _POLICY_LEAF,
}
_TROOP_POLICY_FIELDS = {
    "troop_ref": _POLICY_LEAF,
    "team_ref": _POLICY_LEAF,
    "commander_ref": _POLICY_LEAF,
    "troop_definition": _POLICY_LEAF,
    "faction_index": _POLICY_LEAF,
    "unit_index": _POLICY_LEAF,
    "upgrade_type": _POLICY_LEAF,
    "formation_index": _POLICY_LEAF,
    "position": _POINT_POLICY_FIELDS,
    "alive": _POLICY_LEAF,
    "stack_size": _POLICY_LEAF,
    "health": {
        "current_unit": _POLICY_LEAF,
        "stack_total": _POLICY_LEAF,
        "max_per_unit": _POLICY_LEAF,
    },
    "action_economy": {
        "moves_left": _POLICY_LEAF,
        "moves_taken": _POLICY_LEAF,
        "attacks_left": _POLICY_LEAF,
        "attacks_made": _POLICY_LEAF,
        "retaliations_left": _POLICY_LEAF,
        "retaliations_made": _POLICY_LEAF,
    },
    "stats": {
        "initiative": _POLICY_LEAF,
        "movement": _POLICY_LEAF,
        "defense": _POLICY_LEAF,
        "melee_offense": _POLICY_LEAF,
        "ranged_offense": _POLICY_LEAF,
    },
    "essence_generation": _ESSENCE_POLICY_FIELDS,
    "statuses": (_POLICY_LEAF,),
    "restrictions": (_POLICY_LEAF,),
    "troop_ability": {
        "ability_id": _POLICY_LEAF,
        "ability": _POLICY_LEAF,
        "activated": _POLICY_LEAF,
    },
}
_COMMANDER_POLICY_FIELDS = {
    "commander_ref": _POLICY_LEAF,
    "team_ref": _POLICY_LEAF,
    "commander_definition": _POLICY_LEAF,
    "faction_index": _POLICY_LEAF,
    "level": _POLICY_LEAF,
    "alive": _POLICY_LEAF,
    "position": _POINT_POLICY_FIELDS,
    "essence_income": _ESSENCE_POLICY_FIELDS,
    "essence_wallet": _ESSENCE_POLICY_FIELDS,
    "skills": (
        {"id": _POLICY_LEAF, "skill": _POLICY_LEAF, "level": _POLICY_LEAF},
    ),
    "battle_stats": {
        "offense": _POLICY_LEAF,
        "defense": _POLICY_LEAF,
        "spell_damage_power_percent": _POLICY_LEAF,
        "essence_leech": _POLICY_LEAF,
        "statuses": (_POLICY_LEAF,),
    },
    "spellcasting": {
        "spells_cast_during_current_troop": _POLICY_LEAF,
        "spells_cast_during_current_battle_round": _POLICY_LEAF,
        # This order is the authoritative spellbook order.  ``spell_id`` is a
        # static semantic identifier; current tier and affordability are live,
        # player-visible commander state and therefore do not belong in the
        # static catalog digest.
        "spells": (
            {
                "spell_id": _POLICY_LEAF,
                "current_tier": _POLICY_LEAF,
                "affordable": _POLICY_LEAF,
            },
        ),
    },
}
_INITIATIVE_POLICY_FIELDS = {
    "index": _POLICY_LEAF,
    "troop_ref": _POLICY_LEAF,
    "round": _POLICY_LEAF,
    "has_waited": _POLICY_LEAF,
    "starting_position": _POINT_POLICY_FIELDS,
}
_MAP_ENTITY_POLICY_FIELDS = {
    "map_entity_ref": _POLICY_LEAF,
    "blueprint_id": _POLICY_LEAF,
    "name_key": _POLICY_LEAF,
    "category": _POLICY_LEAF,
    "position": _POINT_POLICY_FIELDS,
    "enabled": _POLICY_LEAF,
    "visible": _POLICY_LEAF,
    "owner_team_ref": _POLICY_LEAF,
    "blocking": {"mode": _POLICY_LEAF, "points": (_POINT_POLICY_FIELDS,)},
    "interaction_points": (_POINT_POLICY_FIELDS,),
    "health": {
        "current": _POLICY_LEAF,
        "max": _POLICY_LEAF,
        "lost": _POLICY_LEAF,
    },
}
_OUTCOME_POLICY_FIELDS = {
    "team_ref": _POLICY_LEAF,
    "role": _POLICY_LEAF,
    "outcome": _POLICY_LEAF,
    "alive_stacks": _POLICY_LEAF,
    "units_remaining": _POLICY_LEAF,
}
_CASUALTY_TEAM_POLICY_FIELDS = {
    "team_ref": _POLICY_LEAF,
    "role": _POLICY_LEAF,
    "complete": _POLICY_LEAF,
    "tracked_stacks": _POLICY_LEAF,
    "units_before_fight": _POLICY_LEAF,
    "units_remaining_tracked": _POLICY_LEAF,
    "units_lost": _POLICY_LEAF,
}
_POLICY_OBSERVATION_FIELDS: dict[str, Any] = {
    "schema": _POLICY_LEAF,
    "battle": {
        "active": _POLICY_LEAF,
        "finalized": _POLICY_LEAF,
        "quick_battle": _POLICY_LEAF,
        "attacking_team_ref": _POLICY_LEAF,
        "defending_team_ref": _POLICY_LEAF,
    },
    "board": {
        "width": _POLICY_LEAF,
        "height": _POLICY_LEAF,
        "map_type": _POLICY_LEAF,
        "cells": (_BOARD_CELL_POLICY_FIELDS,),
    },
    "turn": {
        "round": _POLICY_LEAF,
        "turn_index": _POLICY_LEAF,
        "active_team_ref": _POLICY_LEAF,
        "active_troop_ref": _POLICY_LEAF,
    },
    "teams": (_TEAM_POLICY_FIELDS,),
    "troops": (_TROOP_POLICY_FIELDS,),
    "commanders": (_COMMANDER_POLICY_FIELDS,),
    "spell_catalog": {
        "schema": _POLICY_LEAF,
        "catalog_id": _POLICY_LEAF,
        "spell_count": _POLICY_LEAF,
    },
    "troop_ability_catalog": {
        "schema": _POLICY_LEAF,
        "catalog_id": _POLICY_LEAF,
        "ability_count": _POLICY_LEAF,
    },
    "initiative": (_INITIATIVE_POLICY_FIELDS,),
    "map_entities": (_MAP_ENTITY_POLICY_FIELDS,),
    "result": {
        "terminal": _POLICY_LEAF,
        "finalized": _POLICY_LEAF,
        "winner_team_ref": _POLICY_LEAF,
        "winner_role": _POLICY_LEAF,
        "loser_team_ref": _POLICY_LEAF,
        "loser_role": _POLICY_LEAF,
        "draw": _POLICY_LEAF,
        "outcomes": (_OUTCOME_POLICY_FIELDS,),
        "casualties": {
            "complete": _POLICY_LEAF,
            "teams": (_CASUALTY_TEAM_POLICY_FIELDS,),
        },
    },
    "completeness": {
        "terrain": _POLICY_LEAF,
        "map_entities": _POLICY_LEAF,
        "troops": _POLICY_LEAF,
        "commanders": _POLICY_LEAF,
        "spells": _POLICY_LEAF,
        "troop_abilities": _POLICY_LEAF,
        "battle_result": _POLICY_LEAF,
        "missing": (_POLICY_LEAF,),
    },
}
_OBSERVATION_WIRE_FIELDS = {
    **_POLICY_OBSERVATION_FIELDS,
    "control": {
        "battle_identifier": _POLICY_LEAF,
        "state_hash": _POLICY_LEAF,
        "decision_token": _POLICY_LEAF,
    },
}

# Completeness is controller evidence used to decide whether a policy observation
# may exist at all.  Once every semantic section is qualified, forwarding those
# diagnostics would create two shapes for the same policy state and invite models to
# key on bridge/reflection quality.  Per-team casualty ``complete`` flags are equally
# redundant once ``battle_result`` has passed the complete profile.
_AGENT_CASUALTY_TEAM_FIELDS = {
    key: spec
    for key, spec in _CASUALTY_TEAM_POLICY_FIELDS.items()
    if key != "complete"
}
_AGENT_RESULT_FIELDS = dict(_POLICY_OBSERVATION_FIELDS["result"])
_AGENT_RESULT_FIELDS["casualties"] = {
    "teams": (_AGENT_CASUALTY_TEAM_FIELDS,),
}
_AGENT_OBSERVATION_FIELDS = dict(_POLICY_OBSERVATION_FIELDS)
_AGENT_OBSERVATION_FIELDS["result"] = _AGENT_RESULT_FIELDS
del _AGENT_OBSERVATION_FIELDS["completeness"]

_COMPLETE_OBSERVATION_PROFILE = {
    "terrain": "layers_and_static_walkability",
    "map_entities": "visible_geometry_identity_health",
    "troops": "core",
    "commanders": "identity_essence_income_wallet_skills_and_battle_stats",
    "spells": "catalog_reference_plus_commander_spell_state",
    "troop_abilities": "catalog_reference_plus_troop_state",
    "battle_result": "outcome_and_casualties",
    "missing": [],
}
_INCOMPLETE_REASON_BY_PROFILE_FIELD: dict[
    str, IncompleteAgentObservationReason
] = {
    "terrain": "terrain_layers",
    "map_entities": "map_entity_geometry",
    "troops": "troops",
    "commanders": "commander_semantics",
    "spells": "spells",
    "troop_abilities": "troop_abilities",
    "battle_result": "battle_result",
}


def validate_observation(observation: Mapping[str, Any]) -> None:
    """Validate the public semantic observation contract.

    This deliberately validates the versioned project contract rather than every
    Songs of Conquest mechanic. Unknown fields are rejected recursively: additions
    require a new schema identifier and cannot silently enter the policy payload.
    """

    if not isinstance(observation, Mapping):
        raise TypeError("observation must be an object")
    if observation.get("schema") != OBSERVATION_SCHEMA:
        raise ValueError(
            f"unsupported observation schema: {observation.get('schema')!r}; "
            f"expected {OBSERVATION_SCHEMA!r}"
        )

    missing = sorted(_REQUIRED_TOP_LEVEL - set(observation))
    if missing:
        raise ValueError(f"observation is missing required sections: {missing}")

    control = observation["control"]
    if not isinstance(control, Mapping):
        raise TypeError("observation.control must be an object")
    _require_fields(
        control,
        ("battle_identifier", "state_hash", "decision_token"),
        "observation.control",
    )
    _validate_nonempty_string(
        control.get("battle_identifier"), "observation.control.battle_identifier"
    )
    _validate_nonempty_string(
        control.get("state_hash"), "observation.control.state_hash"
    )
    raw_decision_token = control.get("decision_token")
    if raw_decision_token is not None:
        validate_decision_token(raw_decision_token)

    completeness = observation["completeness"]
    if not isinstance(completeness, Mapping):
        raise TypeError("observation.completeness must be an object")
    terrain_partial = completeness.get("terrain") == "partial"

    board = observation["board"]
    if not isinstance(board, Mapping):
        raise TypeError("observation.board must be an object")
    _require_fields(board, ("width", "height", "map_type", "cells"), "observation.board")
    width = _validate_non_bool_int(board.get("width"), "observation.board.width")
    height = _validate_non_bool_int(board.get("height"), "observation.board.height")
    if width <= 0 or height <= 0:
        raise ValueError("board dimensions must be positive")
    cells = board.get("cells")
    if not isinstance(cells, list):
        raise TypeError("observation.board.cells must be a list")
    if len(cells) != width * height:
        raise ValueError(
            f"board.cells must contain exactly width*height entries; "
            f"got {len(cells)} for {width}x{height}"
        )

    map_type = board.get("map_type")
    if not isinstance(map_type, str) or not map_type.strip():
        raise ValueError("observation.board.map_type must be a non-empty string")

    positions: set[tuple[int, int]] = set()
    cells_by_point: dict[tuple[int, int], Mapping[str, Any]] = {}
    for cell in cells:
        if not isinstance(cell, Mapping):
            raise TypeError("board cell must be an object")
        point = _read_point(cell.get("position"), "board cell position", width, height)
        if point in positions:
            raise ValueError(f"duplicate board cell position: {point}")
        positions.add(point)
        cells_by_point[point] = cell
        _validate_terrain_cell(cell, partial=terrain_partial)

    for name in ("teams", "troops", "commanders", "initiative", "map_entities"):
        if not isinstance(observation[name], list):
            raise TypeError(f"observation.{name} must be a list")

    missing_semantics = completeness.get("missing")
    if not isinstance(missing_semantics, list) or any(
        not isinstance(item, str) or not item for item in missing_semantics
    ):
        raise TypeError("observation.completeness.missing must be a list of strings")
    if missing_semantics != sorted(set(missing_semantics)):
        raise ValueError("observation.completeness.missing must be sorted unique")
    unknown_missing = sorted(
        set(missing_semantics) - INCOMPLETE_AGENT_OBSERVATION_REASONS
    )
    if unknown_missing:
        raise ValueError(
            "observation.completeness.missing contains unsupported semantic "
            f"markers: {unknown_missing}"
        )
    commander_mode = completeness.get("commanders")
    spell_mode = completeness.get("spells")
    troop_ability_mode = completeness.get("troop_abilities")
    terrain_mode = completeness.get("terrain")
    map_entity_mode = completeness.get("map_entities")
    troop_mode = completeness.get("troops")
    battle_result_mode = completeness.get("battle_result")
    if terrain_mode not in {"layers_and_static_walkability", "partial"}:
        raise ValueError(f"unsupported completeness.terrain mode {terrain_mode!r}")
    if map_entity_mode not in {"visible_geometry_identity_health", "partial"}:
        raise ValueError(
            f"unsupported completeness.map_entities mode {map_entity_mode!r}"
        )
    if troop_mode not in {"core", "partial"}:
        raise ValueError(f"unsupported completeness.troops mode {troop_mode!r}")
    if battle_result_mode not in {"outcome_and_casualties", "partial"}:
        raise ValueError(
            f"unsupported completeness.battle_result mode {battle_result_mode!r}"
        )
    if commander_mode not in {"identity_essence_income_wallet_skills_and_battle_stats", "partial"}:
        raise ValueError(f"unsupported completeness.commanders mode {commander_mode!r}")
    if spell_mode not in {"catalog_reference_plus_commander_spell_state", "partial"}:
        raise ValueError(f"unsupported completeness.spells mode {spell_mode!r}")
    if troop_ability_mode not in {"catalog_reference_plus_troop_state", "partial"}:
        raise ValueError(
            f"unsupported completeness.troop_abilities mode {troop_ability_mode!r}"
        )
    commander_semantics_complete = commander_mode != "partial"
    spell_semantics_complete = spell_mode != "partial"
    troop_ability_semantics_complete = troop_ability_mode != "partial"
    completeness_pairs = (
        (terrain_mode != "partial", "terrain_layers", "terrain"),
        (map_entity_mode != "partial", "map_entity_geometry", "map_entities"),
        (troop_mode != "partial", "troops", "troops"),
        (battle_result_mode != "partial", "battle_result", "battle_result"),
    )
    for complete, marker, label in completeness_pairs:
        if complete == (marker in missing_semantics):
            raise ValueError(
                f"completeness.{label} and missing {marker} disagree"
            )
    if commander_semantics_complete == ("commander_semantics" in missing_semantics):
        raise ValueError("completeness.commanders and missing commander_semantics disagree")
    if spell_semantics_complete == ("spells" in missing_semantics):
        raise ValueError("completeness.spells and missing spells disagree")
    if troop_ability_semantics_complete == ("troop_abilities" in missing_semantics):
        raise ValueError(
            "completeness.troop_abilities and missing troop_abilities disagree"
        )

    team_refs = _unique_refs(
        observation["teams"], "teams", "team_ref", validate_team_ref
    )
    troop_refs = _unique_refs(
        observation["troops"], "troops", "troop_ref", validate_troop_ref
    )
    commander_refs = _unique_refs(
        observation["commanders"],
        "commanders",
        "commander_ref",
        validate_commander_ref,
    )
    attacking_team_ref, defending_team_ref = _validate_battle(
        observation["battle"], team_refs
    )
    role_bijection = BattleRoleBijection(
        attacker_team_ref=attacking_team_ref,
        defender_team_ref=defending_team_ref,
    )
    teams_by_ref = _validate_teams(
        observation["teams"],
        roles=role_bijection,
    )
    commanders_by_ref = _validate_commanders(
        observation["commanders"],
        team_refs,
        roles=role_bijection,
        width=width,
        height=height,
        complete=commander_semantics_complete,
    )
    _validate_spell_catalog_reference(
        observation["spell_catalog"],
        commanders_by_ref,
        complete=spell_semantics_complete,
    )
    troops_by_ref = _validate_troops(
        observation["troops"],
        team_refs,
        commanders_by_ref=commanders_by_ref,
        width=width,
        height=height,
        complete=troop_mode != "partial",
        ability_complete=troop_ability_semantics_complete,
    )
    _validate_troop_ability_catalog_reference(
        observation["troop_ability_catalog"],
        troops_by_ref,
        complete=troop_ability_semantics_complete,
    )
    _validate_map_entities(
        observation["map_entities"],
        team_refs=team_refs,
        width=width,
        height=height,
        cells_by_point=cells_by_point,
    )

    occupied_troops: dict[TroopRef, tuple[int, int]] = {}
    for cell in cells:
        cell_point = _read_point(
            cell.get("position"), "board cell position", width, height
        )
        occupant = cell.get("occupant_troop_ref")
        if occupant is not None:
            occupant_ref = validate_troop_ref(occupant)
            if occupant_ref not in troop_refs:
                raise ValueError("board cell references an unknown troop")
            if occupant_ref in occupied_troops:
                raise ValueError(
                    "one troop occupies multiple board cells"
                )
            occupied_troops[occupant_ref] = cell_point

    for troop_ref, troop in troops_by_ref.items():
        position = troop.get("position")
        troop_point = (
            None
            if position is None
            else _read_point(position, "troop position", width, height)
        )
        if troop.get("alive") is True and troop_point is not None:
            if occupied_troops.get(troop_ref) != troop_point:
                raise ValueError(
                    "alive troop position disagrees with board occupancy"
                )
        if troop_ref in occupied_troops:
            if troop.get("alive") is not True or troop_point != occupied_troops[troop_ref]:
                raise ValueError(
                    "board occupancy disagrees with troop state"
                )

    turn = observation["turn"]
    if not isinstance(turn, Mapping):
        raise TypeError("observation.turn must be an object")
    _require_fields(
        turn,
        ("round", "turn_index", "active_team_ref", "active_troop_ref"),
        "observation.turn",
    )
    _validate_non_bool_int(turn.get("round"), "observation.turn.round")
    _validate_non_bool_int(turn.get("turn_index"), "observation.turn.turn_index")
    active_team = turn.get("active_team_ref")
    active_troop = turn.get("active_troop_ref")
    if (active_team is None) != (active_troop is None):
        raise ValueError(
            "observation.turn active_team_ref and active_troop_ref must both be null or both be set"
        )
    active_team_ref: TeamRef | None = None
    active_troop_ref: TroopRef | None = None
    if active_team is not None:
        active_team_ref = validate_team_ref(active_team)
        if active_team_ref not in team_refs:
            raise ValueError("turn references an unknown active team")
    if active_troop is not None:
        active_troop_ref = validate_troop_ref(active_troop)
        if active_troop_ref not in troop_refs:
            raise ValueError("turn references an unknown active troop")

    if active_troop_ref is not None and active_team_ref is not None:
        active_troop_record = troops_by_ref[active_troop_ref]
        if active_troop_record["team_ref"] != active_team_ref:
            raise ValueError("turn active troop and active team disagree")
        if active_troop_record.get("alive") is not True:
            raise ValueError("turn active troop must be alive")

    _validate_initiative(
        observation["initiative"],
        troop_refs=troop_refs,
        width=width,
        height=height,
    )

    _validate_result(
        observation,
        team_refs,
        roles=role_bijection,
        teams_by_ref=teams_by_ref,
        troops_by_ref=troops_by_ref,
        troops_complete=troop_mode != "partial",
        battle_result_complete=battle_result_mode != "partial",
    )

    terminal = bool(observation["result"]["terminal"])
    if terminal:
        if active_team_ref is not None or active_troop_ref is not None:
            raise ValueError("terminal observation cannot have an active actor")
        if raw_decision_token is not None:
            raise ValueError("terminal observation control.decision_token must be null")
    else:
        if active_team_ref is None or active_troop_ref is None:
            raise ValueError("nonterminal observation requires a complete active actor")
        if raw_decision_token is None:
            raise ValueError("nonterminal observation requires control.decision_token")

    # 'control' is intentionally excluded: state hashes and identifiers are RPC
    # coordination metadata, not model-visible game information.
    semantic = {k: v for k, v in observation.items() if k != "control"}
    leaks = sorted(_find_forbidden_keys(semantic))
    if leaks:
        raise ValueError(f"semantic observation contains forbidden hidden/debug keys: {leaks}")

    unknown_fields = _unknown_schema_paths(
        observation,
        _OBSERVATION_WIRE_FIELDS,
        "observation",
    )
    if unknown_fields:
        raise ValueError(
            f"observation contains fields outside {OBSERVATION_SCHEMA}: "
            f"{unknown_fields}"
        )


@_agent_observation_boundary
def policy_view(observation: Mapping[str, Any]) -> AgentObservation:
    """Construct a complete nominal observation for policy/value consumers.

    The low-level wire validator accepts explicitly marked partial observations so a
    controller can diagnose bridge/runtime support.  This policy boundary does not:
    it raises :class:`IncompleteAgentObservationError` before any partial value can
    be represented as ``AgentObservation``.  Race-control and completeness
    diagnostics are removed from the returned closed mapping.
    """

    validate_observation(observation)
    reasons = _incomplete_agent_observation_reasons(observation)
    if reasons:
        raise IncompleteAgentObservationError(reasons)
    # Build a fresh object from the agent schema instead of copying the wire
    # envelope and deleting known sections.  This remains a safe projection even if
    # a future validator regression accidentally becomes lax.
    projected = _project_schema(
        observation, _AGENT_OBSERVATION_FIELDS, "observation"
    )
    # The policy projection is a distinct public contract, not a control-stripped
    # instance of the controller wire schema.
    projected["schema"] = AGENT_OBSERVATION_SCHEMA
    return AgentObservation._from_validated(projected)


@_agent_observation_boundary
def owned_agent_observation(
    observation: Mapping[str, Any],
) -> AgentObservation:
    """Validate and return an independently owned nominal AgentObservation.

    Controller-produced semantic envelopes without ``control`` are accepted for
    compatibility with sanitized simulation transports, but they are revalidated
    through the full wire profile.  A raw envelope containing ``control`` is never
    accepted at this policy-to-policy ownership boundary.
    """

    if not isinstance(observation, Mapping):
        raise TypeError("agent observation must be an object")
    if "control" in observation:
        raise ValueError("agent observation must not contain control metadata")
    candidate = deepcopy(dict(observation))
    if "completeness" in candidate:
        wire = candidate
        compare_exact_projection = False
    else:
        wire = _wire_from_agent_projection(candidate)
        compare_exact_projection = True
    wire["control"] = {
        "battle_identifier": "agent-observation-validation",
        "state_hash": "agent-observation-validation",
        "decision_token": (
            None
            if bool(wire["result"]["terminal"])
            else "dec_AAECAwQFBgcICQoLDA0ODw"
        ),
    }
    projected = policy_view(wire)
    if compare_exact_projection and dict(projected) != candidate:
        raise ValueError("agent observation is not the exact policy projection")
    return projected


def _incomplete_agent_observation_reasons(
    observation: Mapping[str, Any],
) -> tuple[IncompleteAgentObservationReason, ...]:
    completeness = observation["completeness"]
    if not isinstance(completeness, Mapping):
        raise TypeError("observation.completeness must be an object")
    reasons = {
        reason
        for field, reason in _INCOMPLETE_REASON_BY_PROFILE_FIELD.items()
        if completeness.get(field) != _COMPLETE_OBSERVATION_PROFILE[field]
    }
    missing = completeness.get("missing")
    if isinstance(missing, list):
        reasons.update(missing)
    return tuple(sorted(reasons))


def _wire_from_agent_projection(
    observation: Mapping[str, Any],
) -> dict[str, Any]:
    wire = deepcopy(dict(observation))
    if wire.get("schema") != AGENT_OBSERVATION_SCHEMA:
        raise ValueError(
            f"agent observation schema must be {AGENT_OBSERVATION_SCHEMA!r}"
        )
    wire["schema"] = OBSERVATION_SCHEMA
    wire["completeness"] = deepcopy(_COMPLETE_OBSERVATION_PROFILE)
    result = wire.get("result")
    if not isinstance(result, Mapping):
        raise TypeError("agent observation.result must be an object")
    result = dict(result)
    wire["result"] = result
    casualties = result.get("casualties")
    if not isinstance(casualties, Mapping):
        raise TypeError("agent observation.result.casualties must be an object")
    casualties = dict(casualties)
    result["casualties"] = casualties
    casualty_teams = casualties.get("teams")
    if not isinstance(casualty_teams, list):
        raise TypeError(
            "agent observation.result.casualties.teams must be a list"
        )
    casualties["complete"] = True
    completed_teams: list[Any] = []
    for entry in casualty_teams:
        if not isinstance(entry, Mapping):
            raise TypeError("agent observation casualty team must be an object")
        completed = dict(entry)
        completed["complete"] = True
        completed_teams.append(completed)
    casualties["teams"] = completed_teams
    return wire


def state_hash(observation: Mapping[str, Any]) -> str:
    """Read the race-control state hash from a normalized observation."""

    control = observation.get("control")
    if not isinstance(control, Mapping) or not control.get("state_hash"):
        raise ValueError("observation has no control.state_hash")
    return str(control["state_hash"])


def _unknown_schema_paths(value: Any, spec: Any, path: str) -> list[str]:
    if value is None or spec is _POLICY_LEAF:
        return []
    if isinstance(spec, Mapping):
        if not isinstance(value, Mapping):
            return []
        unknown_paths = [_field_path(path, key) for key in value if key not in spec]
        for key, child_spec in spec.items():
            if key in value:
                unknown_paths.extend(
                    _unknown_schema_paths(
                        value[key],
                        child_spec,
                        _field_path(path, key),
                    )
                )
        return sorted(unknown_paths)
    if isinstance(spec, tuple):
        if not isinstance(value, list):
            return []
        item_spec = spec[0]
        unknown_paths = []
        for index, item in enumerate(value):
            unknown_paths.extend(
                _unknown_schema_paths(item, item_spec, f"{path}[{index}]")
            )
        return sorted(unknown_paths)
    raise AssertionError(f"invalid policy schema descriptor at {path}")


def _project_schema(value: Any, spec: Any, path: str) -> Any:
    if value is None:
        return None
    if spec is _POLICY_LEAF:
        if isinstance(value, (Mapping, list, tuple, set)):
            raise ValueError(f"{path} must be a scalar policy value")
        return deepcopy(value)
    if isinstance(spec, Mapping):
        if not isinstance(value, Mapping):
            raise TypeError(f"{path} must be an object")
        return {
            key: _project_schema(value[key], child_spec, _field_path(path, key))
            for key, child_spec in spec.items()
            if key in value
        }
    if isinstance(spec, tuple):
        if not isinstance(value, list):
            raise TypeError(f"{path} must be a list")
        item_spec = spec[0]
        return [
            _project_schema(item, item_spec, f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    raise AssertionError(f"invalid policy schema descriptor at {path}")


def _field_path(path: str, key: Any) -> str:
    return f"{path}.{key}" if isinstance(key, str) else f"{path}[{key!r}]"




def _validate_number(value: Any, label: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise TypeError(f"{label} must be numeric")
    number = float(value)
    if number != number or number in {float("inf"), float("-inf")}:
        raise ValueError(f"{label} must be finite")
    return number


def _validate_optional_nonempty_string(value: Any, label: str) -> None:
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ValueError(f"{label} must be null or a non-empty string")


def _validate_nonempty_string(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    if not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _validate_sha256_hex(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or value != value.lower()
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise ValueError(f"{label} must be canonical lowercase SHA-256 hex")
    return value


def _static_catalog_id(entries: list[Any]) -> str:
    """Digest a static catalog entry list using its public canonical JSON form."""

    document = json.dumps(
        entries,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(document).hexdigest()


def _require_fields(value: Mapping[str, Any], fields: tuple[str, ...], label: str) -> None:
    missing = [field for field in fields if field not in value]
    if missing:
        raise ValueError(f"{label} is missing required fields: {missing}")


def _require_exact_fields(
    value: Mapping[str, Any], fields: tuple[str, ...], label: str
) -> None:
    """Require one closed mapping shape for a versioned public contract."""

    _require_fields(value, fields, label)
    unknown = sorted(set(value) - set(fields))
    if unknown:
        raise ValueError(f"{label} contains unknown fields: {unknown}")


def _validate_optional_non_bool_int(
    value: Any,
    label: str,
    *,
    maximum: int | None = None,
) -> int | None:
    if value is None:
        return None
    return _validate_non_bool_int(value, label, maximum=maximum)


def _validate_optional_number(value: Any, label: str, *, minimum: float | None = None) -> float | None:
    if value is None:
        return None
    number = _validate_number(value, label)
    if minimum is not None and number < minimum:
        raise ValueError(f"{label} must be >= {minimum}")
    return number


def _validate_string_list(value: Any, label: str) -> None:
    if not isinstance(value, list):
        raise TypeError(f"{label} must be a list")
    for item in value:
        if not isinstance(item, str):
            raise TypeError(f"{label} entries must be strings")
        if not item.strip():
            raise ValueError(f"{label} entries must be non-empty strings")


def _validate_battle(
    battle: Any, team_refs: set[TeamRef]
) -> tuple[TeamRef, TeamRef]:
    if not isinstance(battle, Mapping):
        raise TypeError("observation.battle must be an object")
    _require_fields(
        battle,
        (
            "active",
            "finalized",
            "quick_battle",
            "attacking_team_ref",
            "defending_team_ref",
        ),
        "observation.battle",
    )
    for field in ("active", "finalized", "quick_battle"):
        if not isinstance(battle[field], bool):
            raise TypeError(f"observation.battle.{field} must be a bool")
    if battle["active"] and battle["finalized"]:
        raise ValueError("observation.battle cannot be both active and finalized")

    attacking_team_ref = validate_team_ref(battle["attacking_team_ref"])
    defending_team_ref = validate_team_ref(battle["defending_team_ref"])
    if attacking_team_ref == defending_team_ref:
        raise ValueError("battle attacker and defender must be different teams")
    if attacking_team_ref not in team_refs or defending_team_ref not in team_refs:
        raise ValueError("battle attacker/defender refs must reference observation.teams")
    return attacking_team_ref, defending_team_ref


def _validate_teams(
    teams: list[Any], *, roles: BattleRoleBijection
) -> dict[TeamRef, Mapping[str, Any]]:
    if len(teams) != 2:
        raise ValueError("observation.teams must contain exactly attacker and defender")
    by_ref: dict[TeamRef, Mapping[str, Any]] = {}
    for index, team in enumerate(teams):
        if not isinstance(team, Mapping):
            raise TypeError("team must be an object")
        _require_fields(
            team,
            ("team_ref", "role", "name", "faction_index", "alive"),
            "team",
        )
        team_ref = validate_team_ref(team["team_ref"])
        role = validate_battle_role(team["role"])
        expected_role: BattleRole = "attacker" if index == 0 else "defender"
        if role != expected_role:
            raise ValueError("teams must use canonical attacker/defender role order")
        if roles.team_ref_for_role(role) != team_ref:
            raise ValueError("team role disagrees with battle role binding")
        by_ref[team_ref] = team
        _validate_optional_nonempty_string(team["name"], "team name")
        _validate_optional_non_bool_int(
            team["faction_index"], "team faction_index"
        )
        if not isinstance(team["alive"], bool):
            raise TypeError("team alive must be a bool")
    return by_ref


def _validate_commanders(
    commanders: list[Any],
    team_refs: set[TeamRef],
    *,
    roles: BattleRoleBijection,
    width: int,
    height: int,
    complete: bool,
) -> dict[CommanderRef, Mapping[str, Any]]:
    by_ref: dict[CommanderRef, Mapping[str, Any]] = {}
    last_role_index = -1
    for commander_index, commander in enumerate(commanders):
        if not isinstance(commander, Mapping):
            raise TypeError("commander must be an object")
        _require_fields(
            commander,
            (
                "commander_ref",
                "team_ref",
                "commander_definition",
                "faction_index",
                "level",
                "alive",
                "position",
                "essence_income",
                "essence_wallet",
                "skills",
                "battle_stats",
                "spellcasting",
            ),
            "commander",
        )
        commander_ref = validate_commander_ref(commander.get("commander_ref"))
        team_ref = validate_team_ref(commander.get("team_ref"))
        if team_ref not in team_refs:
            raise ValueError("commander references an unknown team")
        role = roles.role_for_team_ref(team_ref)
        role_index = 0 if role == "attacker" else 1
        if role_index < last_role_index:
            raise ValueError("commanders must use attacker/defender team-role order")
        last_role_index = role_index
        by_ref[commander_ref] = commander
        label = f"commander[{commander_index}]"

        _validate_optional_nonempty_string(
            commander["commander_definition"], f"{label} commander_definition"
        )
        _validate_optional_non_bool_int(
            commander["faction_index"], f"{label} faction_index"
        )
        _validate_optional_non_bool_int(
            commander["level"], f"{label} level"
        )
        if complete:
            for field in (
                "commander_definition",
                "faction_index",
                "level",
                "alive",
            ):
                if commander[field] is None:
                    raise ValueError(f"complete {label} requires {field}")
        alive = commander["alive"]
        if alive is not None and not isinstance(alive, bool):
            raise TypeError(f"{label} alive must be a bool or null")
        if commander["position"] is not None:
            _read_point(
                commander["position"],
                f"{label} position",
                width,
                height,
            )

        if "essence" in commander:
            raise ValueError(
                f"{label} uses ambiguous legacy essence; use essence_income and essence_wallet"
            )
        for essence_field in ("essence_income", "essence_wallet"):
            essence = commander.get(essence_field)
            if not isinstance(essence, Mapping):
                raise TypeError(f"{label} {essence_field} must be an object")
            unknown_essences = sorted(
                (key for key in essence if key not in _ESSENCE_POLICY_FIELDS),
                key=repr,
            )
            if unknown_essences:
                raise ValueError(
                    f"{label} {essence_field} has unknown essence "
                    f"types {unknown_essences}"
                )
            if not essence and complete:
                raise ValueError(f"{label} {essence_field} must not be empty when complete")
            for essence_name, amount in essence.items():
                if not isinstance(essence_name, str) or not essence_name.strip():
                    raise ValueError(
                        f"{label} {essence_field} names must be non-empty strings"
                    )
                _validate_non_bool_int(
                    amount, f"{label} {essence_field} {essence_name}", minimum=0
                )

        skills = commander.get("skills")
        if not isinstance(skills, list):
            raise TypeError(f"{label} skills must be a list")
        skill_ids: list[int] = []
        for skill in skills:
            if not isinstance(skill, Mapping):
                raise TypeError(f"{label} skill must be an object")
            skill_id = _validate_non_bool_int(skill.get("id"), f"{label} skill id")
            skill_name = skill.get("skill")
            if not isinstance(skill_name, str) or not skill_name.strip():
                raise ValueError(f"{label} skill {skill_id} requires a name")
            _validate_non_bool_int(skill.get("level"), f"{label} skill {skill_id} level", minimum=1)
            skill_ids.append(skill_id)
        if skill_ids != sorted(set(skill_ids)):
            raise ValueError(f"{label} skills must use sorted unique ids")

        battle_stats = commander.get("battle_stats")
        if not isinstance(battle_stats, Mapping):
            raise TypeError(f"{label} battle_stats must be an object")
        for field in ("offense", "defense", "spell_damage_power_percent", "essence_leech"):
            value = battle_stats.get(field)
            if value is None and not complete:
                continue
            _validate_number(value, f"{label} battle_stats.{field}")
        statuses = battle_stats.get("statuses")
        if not isinstance(statuses, list) or any(
            not isinstance(item, str) or not item.strip() for item in statuses
        ):
            raise TypeError(f"{label} battle_stats.statuses must be strings")
        if statuses != sorted(set(statuses)):
            raise ValueError(f"{label} battle_stats.statuses must be sorted unique")
        unknown_statuses = sorted(set(statuses) - _POLICY_BACTERIA_OWNER_STATUSES)
        if unknown_statuses:
            raise ValueError(
                f"{label} exposes unreviewed statuses "
                f"{unknown_statuses}"
            )

        spellcasting = commander.get("spellcasting")
        if not isinstance(spellcasting, Mapping):
            raise TypeError(f"{label} spellcasting must be an object")
        for field in (
            "spells_cast_during_current_troop",
            "spells_cast_during_current_battle_round",
        ):
            _validate_non_bool_int(
                spellcasting.get(field), f"{label} spellcasting.{field}"
            )
        spell_states = spellcasting.get("spells")
        if not isinstance(spell_states, list):
            raise TypeError(f"{label} spellcasting.spells must be a list")
        spell_ids: list[int] = []
        for spell_index, spell_state in enumerate(spell_states):
            if not isinstance(spell_state, Mapping):
                raise TypeError(
                    f"{label} spellcasting.spells[{spell_index}] must be an object"
                )
            spell_id = _validate_non_bool_int(
                spell_state.get("spell_id"),
                f"{label} spellcasting.spells[{spell_index}].spell_id",
                maximum=65535,
            )
            _validate_non_bool_int(
                spell_state.get("current_tier"),
                f"{label} spellcasting.spells[{spell_index}].current_tier",
                minimum=1,
            )
            if type(spell_state.get("affordable")) is not bool:
                raise TypeError(
                    f"{label} spellcasting.spells[{spell_index}].affordable "
                    "must be a bool"
                )
            spell_ids.append(spell_id)
        if len(spell_ids) != len(set(spell_ids)):
            raise ValueError(
                f"{label} spellcasting.spells must use unique spell ids"
            )
    return by_ref


def _validate_troops(
    troops: list[Any],
    team_refs: set[TeamRef],
    *,
    commanders_by_ref: Mapping[CommanderRef, Mapping[str, Any]],
    width: int,
    height: int,
    complete: bool,
    ability_complete: bool,
) -> dict[TroopRef, Mapping[str, Any]]:
    by_ref: dict[TroopRef, Mapping[str, Any]] = {}
    for troop_id, troop in enumerate(troops):
        if not isinstance(troop, Mapping):
            raise TypeError("troop must be an object")
        _require_fields(
            troop,
            (
                "troop_ref",
                "team_ref",
                "commander_ref",
                "troop_definition",
                "faction_index",
                "unit_index",
                "upgrade_type",
                "formation_index",
                "position",
                "alive",
                "stack_size",
                "health",
                "action_economy",
                "stats",
                "essence_generation",
                "statuses",
                "restrictions",
                "troop_ability",
            ),
            "troop",
        )
        troop_ref = validate_troop_ref(troop.get("troop_ref"))
        team_ref = validate_team_ref(troop.get("team_ref"))
        if team_ref not in team_refs:
            raise ValueError(f"troop {troop_id} references an unknown team")
        raw_commander_ref = troop.get("commander_ref")
        if raw_commander_ref is not None:
            commander_ref = validate_commander_ref(raw_commander_ref)
            commander = commanders_by_ref.get(commander_ref)
            if commander is None:
                raise ValueError(f"troop {troop_id} references an unknown commander")
            if commander["team_ref"] != team_ref:
                raise ValueError(f"troop {troop_id} commander belongs to another team")
        by_ref[troop_ref] = troop

        _validate_optional_nonempty_string(
            troop["troop_definition"], f"troop {troop_id} troop_definition"
        )
        for field in ("faction_index", "unit_index", "formation_index"):
            _validate_optional_non_bool_int(
                troop[field], f"troop {troop_id} {field}"
            )
        _validate_optional_nonempty_string(
            troop["upgrade_type"], f"troop {troop_id} upgrade_type"
        )
        if complete:
            for field in (
                "troop_definition",
                "faction_index",
                "unit_index",
                "upgrade_type",
            ):
                if troop[field] is None:
                    raise ValueError(
                        f"complete troop {troop_id} requires {field}"
                    )
        if troop["position"] is not None:
            _read_point(
                troop["position"], f"troop {troop_id} position", width, height
            )
        if not isinstance(troop["alive"], bool):
            raise TypeError(f"troop {troop_id} alive must be a bool")
        stack_size = _validate_optional_non_bool_int(
            troop["stack_size"], f"troop {troop_id} stack_size"
        )
        if complete and stack_size is None:
            raise ValueError(
                f"complete troop {troop_id} requires stack_size"
            )
        if stack_size is not None and troop["alive"] != (stack_size > 0):
            raise ValueError(
                f"troop {troop_id} alive must agree with non-null stack_size"
            )

        health = troop["health"]
        if not isinstance(health, Mapping):
            raise TypeError(f"troop {troop_id} health must be an object")
        _require_fields(
            health,
            ("current_unit", "max_per_unit", "stack_total"),
            f"troop {troop_id} health",
        )
        current_unit = _validate_optional_non_bool_int(
            health["current_unit"], f"troop {troop_id} health.current_unit"
        )
        stack_total = _validate_optional_non_bool_int(
            health["stack_total"], f"troop {troop_id} health.stack_total"
        )
        maximum = _validate_optional_number(
            health["max_per_unit"],
            f"troop {troop_id} health.max_per_unit",
            minimum=0,
        )
        if current_unit is not None and maximum is not None and current_unit > maximum:
            raise ValueError(
                f"troop {troop_id} current-unit health exceeds max_per_unit"
            )
        if current_unit is not None and stack_total is not None and current_unit > stack_total:
            raise ValueError(
                f"troop {troop_id} current-unit health exceeds stack_total"
            )

        action_economy = troop["action_economy"]
        if not isinstance(action_economy, Mapping):
            raise TypeError(f"troop {troop_id} action_economy must be an object")
        economy_fields = (
            "moves_left",
            "moves_taken",
            "attacks_left",
            "attacks_made",
            "retaliations_left",
            "retaliations_made",
        )
        _require_fields(
            action_economy, economy_fields, f"troop {troop_id} action_economy"
        )
        for field in economy_fields:
            _validate_optional_non_bool_int(
                action_economy[field], f"troop {troop_id} action_economy.{field}"
            )

        stats = troop["stats"]
        if not isinstance(stats, Mapping):
            raise TypeError(f"troop {troop_id} stats must be an object")
        stat_fields = (
            "initiative",
            "movement",
            "defense",
            "melee_offense",
            "ranged_offense",
        )
        _require_fields(stats, stat_fields, f"troop {troop_id} stats")
        for field in stat_fields:
            _validate_optional_number(stats[field], f"troop {troop_id} stats.{field}")

        essence_generation = troop["essence_generation"]
        if not isinstance(essence_generation, Mapping):
            raise TypeError(f"troop {troop_id} essence_generation must be an object")
        unknown_essences = sorted(
            (key for key in essence_generation if key not in _ESSENCE_POLICY_FIELDS),
            key=repr,
        )
        if unknown_essences:
            raise ValueError(
                f"troop {troop_id} essence_generation has unknown essence types "
                f"{unknown_essences}"
            )
        for essence_name, amount in essence_generation.items():
            _validate_nonempty_string(
                essence_name, f"troop {troop_id} essence_generation name"
            )
            _validate_non_bool_int(
                amount,
                f"troop {troop_id} essence_generation {essence_name}",
            )

        _validate_string_list(troop["statuses"], f"troop {troop_id} statuses")
        unknown_statuses = sorted(
            set(troop["statuses"]) - _POLICY_BACTERIA_OWNER_STATUSES
        )
        if unknown_statuses:
            raise ValueError(
                f"troop {troop_id} exposes unreviewed statuses {unknown_statuses}"
            )
        _validate_string_list(
            troop["restrictions"], f"troop {troop_id} restrictions"
        )
        unknown_restrictions = sorted(
            set(troop["restrictions"]) - _POLICY_BATTLE_TROOP_RESTRICTIONS
        )
        if unknown_restrictions:
            raise ValueError(
                f"troop {troop_id} exposes unreviewed restrictions "
                f"{unknown_restrictions}"
            )

        ability = troop.get("troop_ability")
        if not isinstance(ability, Mapping):
            raise TypeError(f"troop {troop_id} troop_ability must be an object")
        if not isinstance(ability.get("activated"), bool):
            raise TypeError(f"troop {troop_id} troop_ability.activated must be a bool")
        ability_id = ability.get("ability_id")
        ability_name = ability.get("ability")
        if ability_id is None:
            if ability_name is not None:
                raise ValueError(
                    f"troop {troop_id} has null ability_id but non-null ability name"
                )
            if ability_complete and ability.get("activated"):
                raise ValueError(
                    f"troop {troop_id} cannot have an activated ability without an ability id"
                )
        else:
            _validate_non_bool_int(ability_id, f"troop {troop_id} troop_ability.ability_id")
            if not isinstance(ability_name, str) or not ability_name.strip():
                raise ValueError(f"troop {troop_id} troop ability requires a stable name")
    return by_ref


def _validate_initiative(
    initiative: list[Any],
    *,
    troop_refs: set[TroopRef],
    width: int,
    height: int,
) -> None:
    for expected_index, entry in enumerate(initiative):
        if not isinstance(entry, Mapping):
            raise TypeError("initiative entry must be an object")
        _require_fields(
            entry,
            ("index", "troop_ref", "round", "has_waited", "starting_position"),
            "initiative entry",
        )
        index = _validate_non_bool_int(entry["index"], "initiative index")
        if index != expected_index:
            raise ValueError(
                "initiative indexes must be contiguous and match queue order"
            )
        troop_ref = validate_troop_ref(entry["troop_ref"])
        if troop_ref not in troop_refs:
            raise ValueError(
                f"initiative {index} references an unknown troop"
            )
        _validate_non_bool_int(entry["round"], f"initiative {index} round")
        if not isinstance(entry["has_waited"], bool):
            raise TypeError(f"initiative {index} has_waited must be a bool")
        _read_point(
            entry["starting_position"],
            f"initiative {index} starting_position",
            width,
            height,
        )


_TROOP_ABILITY_CATEGORIES = {
    "Default",
    "Song",
    "Bacteria",
    "SummonMapEntity",
    "SummonTroop",
}
_TROOP_ABILITY_TARGETING = {
    "None",
    "AnyHex",
    "AnyHexAndAdjacentHexes",
    "AnyHexAndRadius2",
    "EmptyReachableHex",
    "EmptyAdjacentHex",
    "AnyAdjacentHexAndElevationNeighbours",
    "ConeRange3",
    "EnemyWithinRadius3",
    "WalkableHexWithinMovementRange",
    "EnemyWithinRootSpread",
    "AnyWalkableHexAndAdjacentHexes",
    "EnemyWithinRange",
    "EmptyHexWithinRange",
}
_TROOP_ABILITY_SUMMON_SCALING = {"TroopSize", "CommanderLevel"}


def _validate_troop_ability_catalog_reference(
    reference: Any,
    troops_by_id: Mapping[TroopRef, Mapping[str, Any]],
    *,
    complete: bool,
) -> None:
    if not isinstance(reference, Mapping):
        raise TypeError("observation.troop_ability_catalog must be an object")
    if reference.get("schema") != TROOP_ABILITY_CATALOG_SCHEMA:
        raise ValueError(
            "unsupported troop ability catalog schema reference "
            f"{reference.get('schema')!r}; expected {TROOP_ABILITY_CATALOG_SCHEMA!r}"
        )
    _validate_sha256_hex(
        reference.get("catalog_id"),
        "observation.troop_ability_catalog.catalog_id",
    )
    ability_count = _validate_non_bool_int(
        reference.get("ability_count"),
        "observation.troop_ability_catalog.ability_count",
    )
    has_ability = any(
        troop["troop_ability"].get("ability_id") is not None
        for troop in troops_by_id.values()
    )
    if complete and has_ability and ability_count <= 0:
        raise ValueError("complete troop ability catalog cannot be empty with referenced abilities")


def _validate_bacteria_metadata(entries: Any, label: str) -> None:
    if not isinstance(entries, list):
        raise TypeError(f"{label} must be a list")
    ids: list[int] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise TypeError(f"{label} entry must be an object")
        _require_exact_fields(
            entry, ("bacteria_id", "bacteria", "duration"), f"{label} entry"
        )
        bacteria_id = _validate_non_bool_int(entry.get("bacteria_id"), f"{label} bacteria_id")
        bacteria = entry.get("bacteria")
        if not isinstance(bacteria, str) or not bacteria.strip():
            raise ValueError(f"{label} bacteria requires a stable name")
        duration = entry.get("duration")
        if not isinstance(duration, Mapping):
            raise TypeError(f"{label} bacteria duration must be an object")
        _require_exact_fields(
            duration, ("type_id", "type", "value"), f"{label} duration"
        )
        _validate_non_bool_int(duration.get("type_id"), f"{label} duration.type_id")
        duration_type = duration.get("type")
        if not isinstance(duration_type, str) or not duration_type.strip():
            raise ValueError(f"{label} duration.type requires a stable name")
        _validate_non_bool_int(duration.get("value"), f"{label} duration.value")
        ids.append(bacteria_id)
    if ids != sorted(ids):
        raise ValueError(f"{label} must be sorted by bacteria id")


def validate_troop_ability_catalog(
    catalog: Mapping[str, Any],
    *,
    observation: Mapping[str, Any] | None = None,
) -> None:
    if not isinstance(catalog, Mapping):
        raise TypeError("troop ability catalog must be an object")
    if catalog.get("schema") != TROOP_ABILITY_CATALOG_SCHEMA:
        raise ValueError(
            f"unsupported troop ability catalog schema: {catalog.get('schema')!r}; "
            f"expected {TROOP_ABILITY_CATALOG_SCHEMA!r}"
        )
    _require_exact_fields(
        catalog,
        ("schema", "catalog_id", "complete", "abilities"),
        "troop ability catalog",
    )
    catalog_id = _validate_sha256_hex(
        catalog.get("catalog_id"), "troop ability catalog.catalog_id"
    )
    if not isinstance(catalog.get("complete"), bool):
        raise TypeError("troop ability catalog complete must be a bool")
    abilities = catalog.get("abilities")
    if not isinstance(abilities, list):
        raise TypeError("troop ability catalog abilities must be a list")

    current_ability_ids: set[int] | None = None
    if observation is not None:
        validate_observation(observation)
        reference = observation["troop_ability_catalog"]
        if reference["catalog_id"] != catalog_id:
            raise ValueError("troop ability catalog id does not match observation reference")
        if _validate_non_bool_int(
            reference.get("ability_count"),
            "observation.troop_ability_catalog.ability_count",
        ) != len(abilities):
            raise ValueError("troop ability catalog count does not match observation reference")
        current_ability_ids = {
            _validate_non_bool_int(
                troop["troop_ability"]["ability_id"],
                "observation troop ability_id",
            )
            for troop in observation["troops"]
            if troop["troop_ability"].get("ability_id") is not None
        }

    ability_ids: list[int] = []
    catalog_ids: set[int] = set()
    for ability in abilities:
        if not isinstance(ability, Mapping):
            raise TypeError("troop ability catalog entry must be an object")
        _require_exact_fields(
            ability,
            (
                "ability_id",
                "ability",
                "name_key",
                "description_key",
                "category_id",
                "category",
                "targeting_id",
                "targeting",
                "movement_cost",
                "ends_turn",
                "can_be_aborted",
                "triggers_reload",
                "bacterias",
                "summon",
            ),
            "troop ability catalog entry",
        )
        ability_id = _validate_non_bool_int(
            ability.get("ability_id"), "troop ability id", maximum=65535
        )
        ability_ids.append(ability_id)
        catalog_ids.add(ability_id)
        ability_name = ability.get("ability")
        if not isinstance(ability_name, str) or not ability_name.strip():
            raise ValueError(f"troop ability {ability_id} requires a stable name")
        _validate_optional_nonempty_string(
            ability.get("name_key"), f"troop ability {ability_id} name_key"
        )
        _validate_optional_nonempty_string(
            ability.get("description_key"), f"troop ability {ability_id} description_key"
        )
        _validate_non_bool_int(ability.get("category_id"), f"troop ability {ability_id} category_id")
        category = ability.get("category")
        if category not in _TROOP_ABILITY_CATEGORIES:
            raise ValueError(f"troop ability {ability_id} has unsupported category {category!r}")
        _validate_non_bool_int(ability.get("targeting_id"), f"troop ability {ability_id} targeting_id")
        targeting = ability.get("targeting")
        if targeting not in _TROOP_ABILITY_TARGETING:
            raise ValueError(f"troop ability {ability_id} has unsupported targeting {targeting!r}")
        _validate_non_bool_int(
            ability.get("movement_cost"), f"troop ability {ability_id} movement_cost"
        )
        for field in ("ends_turn", "can_be_aborted", "triggers_reload"):
            if not isinstance(ability.get(field), bool):
                raise TypeError(f"troop ability {ability_id} {field} must be a bool")
        _validate_bacteria_metadata(
            ability.get("bacterias"), f"troop ability {ability_id} bacterias"
        )

        summon = ability.get("summon")
        if category == "SummonMapEntity":
            if not isinstance(summon, Mapping) or summon.get("kind") != "map_entity":
                raise ValueError(
                    f"troop ability {ability_id} SummonMapEntity requires map_entity summon metadata"
                )
            _require_exact_fields(
                summon,
                (
                    "kind",
                    "blueprint_id",
                    "blueprint",
                    "scaling_id",
                    "scaling",
                    "hp_per_stack_size",
                ),
                f"troop ability {ability_id} summon",
            )
            _validate_non_bool_int(
                summon.get("blueprint_id"),
                f"troop ability {ability_id} summon.blueprint_id",
            )
            if not isinstance(summon.get("blueprint"), str) or not summon["blueprint"].strip():
                raise ValueError(f"troop ability {ability_id} summon.blueprint requires a name")
            _validate_non_bool_int(
                summon.get("scaling_id"), f"troop ability {ability_id} summon scaling_id"
            )
            if summon.get("scaling") not in _TROOP_ABILITY_SUMMON_SCALING:
                raise ValueError(
                    f"troop ability {ability_id} has unsupported summon scaling {summon.get('scaling')!r}"
                )
            _validate_non_bool_int(
                summon.get("hp_per_stack_size"),
                f"troop ability {ability_id} summon hp_per_stack_size",
            )
        elif category == "SummonTroop":
            if not isinstance(summon, Mapping) or summon.get("kind") != "troop":
                raise ValueError(
                    f"troop ability {ability_id} SummonTroop requires troop summon metadata"
                )
            troop = summon.get("troop")
            if not isinstance(troop, Mapping):
                raise TypeError(f"troop ability {ability_id} summon.troop must be an object")
            _require_exact_fields(
                summon,
                ("kind", "troop"),
                f"troop ability {ability_id} summon",
            )
            _require_exact_fields(
                troop,
                ("faction_index", "unit_index", "size", "upgrade_type"),
                f"troop ability {ability_id} summon.troop",
            )
            _validate_non_bool_int(
                troop.get("faction_index"), f"troop ability {ability_id} summon faction_index"
            )
            _validate_non_bool_int(
                troop.get("unit_index"), f"troop ability {ability_id} summon unit_index"
            )
            _validate_non_bool_int(
                troop.get("size"), f"troop ability {ability_id} summon size"
            )
            if not isinstance(troop.get("upgrade_type"), str) or not troop["upgrade_type"].strip():
                raise ValueError(f"troop ability {ability_id} summon upgrade_type requires a name")
        elif summon is not None:
            raise ValueError(
                f"troop ability {ability_id} category {category} must not carry summon metadata"
            )

    if ability_ids != sorted(set(ability_ids)):
        raise ValueError("troop ability catalog ids must be sorted unique")
    if current_ability_ids is not None and not current_ability_ids.issubset(catalog_ids):
        missing = sorted(current_ability_ids - catalog_ids)
        raise ValueError(f"troop ability catalog is missing currently referenced ids {missing}")
    if catalog_id != _static_catalog_id(abilities):
        raise ValueError(
            "troop ability catalog_id does not match canonical static entries"
        )


_SPELL_EFFECT_TYPES = {"AddBacteria", "Teleport", "Summon"}
_SPELL_TARGET_TYPES = {
    "Empty", "Friendly", "Enemy", "AllFriendlies", "AllEnemies", "RangedFriendly",
    "RangedEnemy", "AllRangedFriendlies", "AllRangedEnemies", "AllWithBacteriaType",
    "FriendlyCommander", "EnemyCommander", "Tiles", "AllTroops", "TilesInCircle",
    "Troop", "EveryTile",
}


def _validate_spell_catalog_reference(
    reference: Any,
    commanders_by_id: Mapping[CommanderRef, Mapping[str, Any]],
    *,
    complete: bool,
) -> None:
    if not isinstance(reference, Mapping):
        raise TypeError("observation.spell_catalog must be an object")
    if reference.get("schema") != SPELL_CATALOG_SCHEMA:
        raise ValueError(
            f"unsupported spell catalog schema reference {reference.get('schema')!r}; "
            f"expected {SPELL_CATALOG_SCHEMA!r}"
        )
    _validate_sha256_hex(
        reference.get("catalog_id"), "observation.spell_catalog.catalog_id"
    )
    spell_count = _validate_non_bool_int(
        reference.get("spell_count"), "observation.spell_catalog.spell_count"
    )
    if complete and spell_count <= 0 and any(
        commander["spellcasting"]["spells"] for commander in commanders_by_id.values()
    ):
        raise ValueError("complete spell catalog cannot have zero entries with unlocked spells")


def validate_spell_catalog(
    catalog: Mapping[str, Any],
    *,
    observation: Mapping[str, Any] | None = None,
) -> None:
    if not isinstance(catalog, Mapping):
        raise TypeError("spell catalog must be an object")
    if catalog.get("schema") != SPELL_CATALOG_SCHEMA:
        raise ValueError(
            f"unsupported spell catalog schema: {catalog.get('schema')!r}; "
            f"expected {SPELL_CATALOG_SCHEMA!r}"
        )
    _require_exact_fields(
        catalog,
        ("schema", "catalog_id", "complete", "spells"),
        "spell catalog",
    )
    catalog_id = _validate_sha256_hex(
        catalog.get("catalog_id"), "spell catalog.catalog_id"
    )
    if not isinstance(catalog.get("complete"), bool):
        raise TypeError("spell catalog complete must be a bool")
    spells = catalog.get("spells")
    if not isinstance(spells, list):
        raise TypeError("spell catalog spells must be a list")

    declared_spell_tiers: dict[int, set[int]] | None = None
    if observation is not None:
        validate_observation(observation)
        reference = observation["spell_catalog"]
        if reference["catalog_id"] != catalog_id:
            raise ValueError("spell catalog id does not match observation reference")
        if _validate_non_bool_int(
            reference.get("spell_count"), "observation.spell_catalog.spell_count"
        ) != len(spells):
            raise ValueError("spell catalog count does not match observation reference")
        declared_spell_tiers = {}
        for commander in observation["commanders"]:
            for state in commander["spellcasting"]["spells"]:
                spell_id = _validate_non_bool_int(
                    state.get("spell_id"), "observation commander spell_id"
                )
                current_tier = _validate_non_bool_int(
                    state.get("current_tier"),
                    "observation commander current_tier",
                    minimum=1,
                )
                declared_spell_tiers.setdefault(spell_id, set()).add(current_tier)

    spell_ids: list[int] = []
    catalog_tiers: dict[int, set[int]] = {}
    for spell in spells:
        if not isinstance(spell, Mapping):
            raise TypeError("spell catalog entry must be an object")
        _require_exact_fields(
            spell,
            (
                "spell_id",
                "spell",
                "name_key",
                "description_key",
                "converted_cost",
                "cost",
                "tiers",
            ),
            "spell catalog entry",
        )
        spell_id = _validate_non_bool_int(spell.get("spell_id"), "spell id", maximum=65535)
        spell_ids.append(spell_id)
        spell_name = spell.get("spell")
        if not isinstance(spell_name, str) or not spell_name.strip():
            raise ValueError(f"spell {spell_id} requires a stable spell name")
        _validate_optional_nonempty_string(spell.get("name_key"), f"spell {spell_id} name_key")
        _validate_optional_nonempty_string(
            spell.get("description_key"), f"spell {spell_id} description_key"
        )
        converted_cost = _validate_non_bool_int(
            spell.get("converted_cost"), f"spell {spell_id} converted_cost"
        )
        cost = spell.get("cost")
        if not isinstance(cost, list):
            raise TypeError(f"spell {spell_id} cost must be a list")
        cost_ids: list[int] = []
        total_cost = 0
        for entry in cost:
            if not isinstance(entry, Mapping):
                raise TypeError(f"spell {spell_id} cost entry must be an object")
            _require_exact_fields(
                entry,
                ("essence_id", "essence", "amount"),
                f"spell {spell_id} cost entry",
            )
            essence_id = _validate_non_bool_int(
                entry.get("essence_id"), f"spell {spell_id} cost essence_id"
            )
            essence_name = entry.get("essence")
            if not isinstance(essence_name, str) or not essence_name.strip():
                raise ValueError(f"spell {spell_id} cost essence requires a name")
            amount = _validate_non_bool_int(entry.get("amount"), f"spell {spell_id} cost amount")
            cost_ids.append(essence_id)
            total_cost += amount
        if cost_ids != sorted(set(cost_ids)):
            raise ValueError(f"spell {spell_id} cost must use sorted unique essence ids")
        if total_cost != converted_cost:
            raise ValueError(
                f"spell {spell_id} converted_cost {converted_cost} disagrees with cost sum {total_cost}"
            )

        tiers = spell.get("tiers")
        if not isinstance(tiers, list):
            raise TypeError(f"spell {spell_id} tiers must be a list")
        if catalog["complete"] and not tiers:
            raise ValueError(f"complete spell {spell_id} requires at least one tier")
        tier_numbers: list[int] = []
        for tier in tiers:
            _validate_spell_tier(spell_id, tier)
            tier_number = _validate_non_bool_int(
                tier.get("number"), f"spell {spell_id} tier.number", minimum=1
            )
            tier_numbers.append(tier_number)
        if tier_numbers != sorted(set(tier_numbers)):
            raise ValueError(f"spell {spell_id} tiers must use sorted unique tier numbers")
        catalog_tiers[spell_id] = set(tier_numbers)

    if spell_ids != sorted(set(spell_ids)):
        raise ValueError("spell catalog must use deterministic unique spell_id ordering")

    if declared_spell_tiers is not None:
        missing_spells = sorted(set(declared_spell_tiers) - set(catalog_tiers))
        if missing_spells:
            raise ValueError(
                "spell catalog is missing commander-referenced spell ids "
                f"{missing_spells}"
            )
        for spell_id, current_tiers in declared_spell_tiers.items():
            unknown_tiers = sorted(current_tiers - catalog_tiers[spell_id])
            if unknown_tiers:
                raise ValueError(
                    f"spell {spell_id} catalog is missing active tiers {unknown_tiers}"
                )
    if catalog_id != _static_catalog_id(spells):
        raise ValueError("spell catalog_id does not match canonical static entries")

def _validate_spell_tier(spell_id: int, tier: Any) -> None:
    if not isinstance(tier, Mapping):
        raise TypeError(f"spell {spell_id} tier must be an object")
    _require_exact_fields(
        tier,
        (
            "number",
            "effect_type",
            "target_type",
            "instant",
            "amount_of_targets",
            "circle_radius",
            "include_tiles_occupied_by_troops",
            "chain_times",
            "chain_distance",
            "relative_target_tiles",
            "target_bacteria",
            "teleport",
            "summon",
            "bacterias",
        ),
        f"spell {spell_id} tier",
    )
    _validate_non_bool_int(tier.get("number"), f"spell {spell_id} tier.number", minimum=1)
    effect_type = tier.get("effect_type")
    target_type = tier.get("target_type")
    if effect_type not in _SPELL_EFFECT_TYPES:
        raise ValueError(f"spell {spell_id} has unsupported effect_type {effect_type!r}")
    if target_type not in _SPELL_TARGET_TYPES:
        raise ValueError(f"spell {spell_id} has unsupported target_type {target_type!r}")
    if not isinstance(tier.get("instant"), bool):
        raise TypeError(f"spell {spell_id} tier.instant must be a bool")
    for field in ("amount_of_targets", "circle_radius", "chain_times", "chain_distance"):
        _validate_non_bool_int(tier.get(field), f"spell {spell_id} tier.{field}")
    if not isinstance(tier.get("include_tiles_occupied_by_troops"), bool):
        raise TypeError(f"spell {spell_id} include_tiles_occupied_by_troops must be a bool")

    offsets = tier.get("relative_target_tiles")
    if not isinstance(offsets, list):
        raise TypeError(f"spell {spell_id} relative_target_tiles must be a list")
    for offset in offsets:
        if not isinstance(offset, Mapping):
            raise TypeError(f"spell {spell_id} relative target offset must be an object")
        _require_exact_fields(
            offset, ("x", "y"), f"spell {spell_id} relative target offset"
        )
        for axis in ("x", "y"):
            if not isinstance(offset.get(axis), int) or isinstance(offset.get(axis), bool):
                raise TypeError(f"spell {spell_id} relative target {axis} must be an integer")

    target_bacteria = tier.get("target_bacteria")
    if target_type == "AllWithBacteriaType":
        if not isinstance(target_bacteria, Mapping):
            raise TypeError(f"spell {spell_id} AllWithBacteriaType requires target_bacteria")
        _require_exact_fields(
            target_bacteria, ("id", "name"), f"spell {spell_id} target_bacteria"
        )
        _validate_non_bool_int(target_bacteria.get("id"), f"spell {spell_id} target_bacteria.id")
        if not isinstance(target_bacteria.get("name"), str) or not target_bacteria["name"].strip():
            raise ValueError(f"spell {spell_id} target_bacteria requires a name")
    elif target_bacteria is not None:
        raise ValueError(f"spell {spell_id} target_bacteria only applies to AllWithBacteriaType")

    teleport = tier.get("teleport")
    if effect_type == "Teleport":
        if not isinstance(teleport, Mapping):
            raise TypeError(f"spell {spell_id} teleport metadata is required")
        _require_exact_fields(
            teleport, ("max_range", "destination"), f"spell {spell_id} teleport"
        )
        _validate_non_bool_int(teleport.get("max_range"), f"spell {spell_id} teleport.max_range")
        if not isinstance(teleport.get("destination"), str) or not teleport["destination"].strip():
            raise ValueError(f"spell {spell_id} teleport.destination requires a name")
    elif teleport is not None:
        raise ValueError(f"spell {spell_id} teleport metadata only applies to Teleport")

    summon = tier.get("summon")
    if effect_type == "Summon":
        if not isinstance(summon, Mapping):
            raise TypeError(f"spell {spell_id} summon metadata is required")
        _require_exact_fields(
            summon, ("blueprint_id", "blueprint"), f"spell {spell_id} summon"
        )
        _validate_non_bool_int(summon.get("blueprint_id"), f"spell {spell_id} summon.blueprint_id")
        if not isinstance(summon.get("blueprint"), str) or not summon["blueprint"].strip():
            raise ValueError(f"spell {spell_id} summon.blueprint requires a name")
    elif summon is not None:
        raise ValueError(f"spell {spell_id} summon metadata only applies to Summon")

    bacterias = tier.get("bacterias")
    if not isinstance(bacterias, list):
        raise TypeError(f"spell {spell_id} bacterias must be a list")
    for bacteria in bacterias:
        if not isinstance(bacteria, Mapping):
            raise TypeError(f"spell {spell_id} bacteria must be an object")
        _require_exact_fields(
            bacteria,
            ("bacteria_id", "bacteria", "duration"),
            f"spell {spell_id} bacteria",
        )
        _validate_non_bool_int(bacteria.get("bacteria_id"), f"spell {spell_id} bacteria_id")
        if not isinstance(bacteria.get("bacteria"), str) or not bacteria["bacteria"].strip():
            raise ValueError(f"spell {spell_id} bacteria requires a name")
        duration = bacteria.get("duration")
        if not isinstance(duration, Mapping):
            raise TypeError(f"spell {spell_id} bacteria duration must be an object")
        _require_exact_fields(
            duration,
            ("type_id", "type", "value"),
            f"spell {spell_id} bacteria duration",
        )
        _validate_non_bool_int(duration.get("type_id"), f"spell {spell_id} duration.type_id")
        if not isinstance(duration.get("type"), str) or not duration["type"].strip():
            raise ValueError(f"spell {spell_id} bacteria duration requires a type name")
        _validate_non_bool_int(duration.get("value"), f"spell {spell_id} duration.value")

_TERRAIN_LAYER_FIELDS = (
    "theme_id",
    "type_id",
    "custom_type_id",
    "decoration_id",
    "effect_id",
    "water_id",
    "standalone_decoration_id",
    "road_id",
    "bridge_id",
)
_MAP_ENTITY_CELL_FIELDS = (
    "map_entity_refs",
    "blocking_map_entity_refs",
    "interaction_map_entity_refs",
)
_BLOCKING_MODES = {"none", "all", "non_partners", "unknown"}
_POLICY_MAP_ENTITY_CATEGORIES = frozenset(
    {
        "pickup",
        "effect",
        "town",
        "hostile",
        "artifact",
        "resource_generator",
        "settlement",
        "objective",
        "obstacle",
        "troop_dwelling",
        "artistic",
        "merchant",
        "story",
        "town_wall_gate",
        "town_wall_garrison",
        "experience",
        "spell",
        "building",
        "build_site",
        "uncategorized",
        "unlisted",
    }
)
_POLICY_BACTERIA_OWNER_STATUSES = frozenset(
    {
        "Human",
        "Faey",
        "Undead",
        "Musician",
        "Rana",
        "Beast",
        "Harima",
        "Garrison",
        "Ranged",
        "Vildra",
        "Roots",
    }
)
_POLICY_BATTLE_TROOP_RESTRICTIONS = frozenset(
    {
        "Reloading",
        "CantRetaliate",
        "Invulnerable",
        "CantBeRetaliatedOn",
        "MagicImmunity",
        "IgnoresZoneOfControl",
    }
)


def _read_point(
    value: Any,
    label: str,
    width: int,
    height: int,
) -> tuple[int, int]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be an object")
    if "x" not in value or "y" not in value:
        raise ValueError(f"{label} requires integer x/y")
    x = _validate_non_bool_int(value["x"], f"{label}.x")
    y = _validate_non_bool_int(value["y"], f"{label}.y")
    point = (x, y)
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(f"{label} is out of bounds: {point}")
    return point


def _validate_non_bool_int(
    value: Any,
    label: str,
    *,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{label} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">={minimum}"
        raise ValueError(f"{label} must be in range {bounds}")
    return value


def _validate_sorted_unique_ids(value: Any, label: str) -> list[int]:
    if not isinstance(value, list):
        raise TypeError(f"{label} must be a list")
    ids = [_validate_non_bool_int(item, f"{label} entry") for item in value]
    if ids != sorted(set(ids)):
        raise ValueError(f"{label} must contain sorted unique ids")
    return ids


def _validate_terrain_cell(cell: Mapping[str, Any], *, partial: bool) -> None:
    _require_fields(
        cell,
        (
            "position",
            "elevation",
            "walkable_static",
            "terrain",
            "occupant_troop_ref",
            *_MAP_ENTITY_CELL_FIELDS,
        ),
        "board cell",
    )
    if partial:
        _validate_optional_non_bool_int(
            cell.get("elevation"), "board cell elevation", maximum=255
        )
        if cell.get("walkable_static") is not None and not isinstance(
            cell.get("walkable_static"), bool
        ):
            raise TypeError("partial board cell walkable_static must be a bool or null")
    else:
        _validate_non_bool_int(
            cell.get("elevation"), "board cell elevation", maximum=255
        )
        if not isinstance(cell.get("walkable_static"), bool):
            raise TypeError("board cell walkable_static must be a bool")

    terrain = cell.get("terrain")
    if not isinstance(terrain, Mapping):
        raise TypeError("board cell terrain must be an object")
    missing = [field for field in _TERRAIN_LAYER_FIELDS if field not in terrain]
    if missing:
        raise ValueError(f"board cell terrain is missing layer ids: {missing}")
    for field in _TERRAIN_LAYER_FIELDS:
        if partial:
            _validate_optional_non_bool_int(
                terrain[field], f"board cell terrain.{field}", maximum=255
            )
        else:
            _validate_non_bool_int(
                terrain[field], f"board cell terrain.{field}", maximum=255
            )

    occupant = cell.get("occupant_troop_ref")
    if occupant is not None:
        validate_troop_ref(occupant)
    for field in _MAP_ENTITY_CELL_FIELDS:
        _validate_ref_list(
            cell.get(field),
            f"board cell {field}",
            validate_map_entity_ref,
        )


def _validate_map_entities(
    entities: list[Any],
    *,
    team_refs: set[TeamRef],
    width: int,
    height: int,
    cells_by_point: Mapping[tuple[int, int], Mapping[str, Any]],
) -> None:
    entity_refs = _unique_refs(
        entities,
        "map_entities",
        "map_entity_ref",
        validate_map_entity_ref,
    )
    expected_all: dict[tuple[int, int], set[MapEntityRef]] = {
        point: set() for point in cells_by_point
    }
    expected_blocking: dict[tuple[int, int], set[MapEntityRef]] = {
        point: set() for point in cells_by_point
    }
    expected_interaction: dict[tuple[int, int], set[MapEntityRef]] = {
        point: set() for point in cells_by_point
    }

    for entity_index, entity in enumerate(entities):
        if not isinstance(entity, Mapping):
            raise TypeError("map entity must be an object")
        _require_fields(
            entity,
            (
                "map_entity_ref",
                "blueprint_id",
                "name_key",
                "category",
                "position",
                "enabled",
                "visible",
                "owner_team_ref",
                "blocking",
                "interaction_points",
                "health",
            ),
            "map entity",
        )
        entity_ref = validate_map_entity_ref(entity.get("map_entity_ref"))
        label = f"map entity[{entity_index}]"
        _validate_non_bool_int(
            entity.get("blueprint_id"), f"{label} blueprint_id", maximum=65535
        )
        name_key = entity.get("name_key")
        if name_key is not None and (not isinstance(name_key, str) or not name_key.strip()):
            raise ValueError(f"{label} name_key must be null or a non-empty string")
        category = entity.get("category")
        if not isinstance(category, str) or not category.strip():
            raise ValueError(f"{label} category must be a non-empty string")
        if category not in _POLICY_MAP_ENTITY_CATEGORIES:
            raise ValueError(
                f"{label} exposes an unreviewed policy category "
                f"{category!r}"
            )
        if entity.get("enabled") is not True or entity.get("visible") is not True:
            raise ValueError(f"{label} must be enabled and player-visible")

        position = _read_point(entity.get("position"), f"{label} position", width, height)
        expected_all[position].add(entity_ref)

        owner = entity.get("owner_team_ref")
        if owner is not None:
            owner_ref = validate_team_ref(owner)
            if owner_ref not in team_refs:
                raise ValueError(f"{label} references an unknown owner team")

        blocking = entity.get("blocking")
        if not isinstance(blocking, Mapping):
            raise TypeError(f"{label} blocking must be an object")
        mode = blocking.get("mode")
        if mode not in _BLOCKING_MODES:
            raise ValueError(f"{label} has unsupported blocking mode {mode!r}")
        blocking_points = _validate_point_list(
            blocking.get("points"), f"{label} blocking.points", width, height
        )
        if mode == "none" and blocking_points:
            raise ValueError(f"{label} blocking.mode=none cannot have blocking points")
        for point in blocking_points:
            expected_all[point].add(entity_ref)
            expected_blocking[point].add(entity_ref)

        interaction_points = _validate_point_list(
            entity.get("interaction_points"),
            f"{label} interaction_points",
            width,
            height,
        )
        for point in interaction_points:
            expected_all[point].add(entity_ref)
            expected_interaction[point].add(entity_ref)

        health = entity.get("health")
        if health is not None:
            if not isinstance(health, Mapping):
                raise TypeError(f"{label} health must be null or an object")
            maximum = _validate_non_bool_int(health.get("max"), f"{label} health.max")
            lost = _validate_non_bool_int(health.get("lost"), f"{label} health.lost")
            current = _validate_non_bool_int(health.get("current"), f"{label} health.current")
            if current != max(0, maximum - lost):
                raise ValueError(f"{label} health.current disagrees with max/lost")

    for point, cell in cells_by_point.items():
        actual_all = set(
            _validate_ref_list(
                cell["map_entity_refs"],
                f"board cell {point} map_entity_refs",
                validate_map_entity_ref,
            )
        )
        actual_blocking = set(
            _validate_ref_list(
                cell["blocking_map_entity_refs"],
                f"board cell {point} blocking_map_entity_refs",
                validate_map_entity_ref,
            )
        )
        actual_interaction = set(
            _validate_ref_list(
                cell["interaction_map_entity_refs"],
                f"board cell {point} interaction_map_entity_refs",
                validate_map_entity_ref,
            )
        )
        if (
            not actual_all <= entity_refs
            or not actual_blocking <= entity_refs
            or not actual_interaction <= entity_refs
        ):
            raise ValueError(f"board cell {point} references unknown map entity")
        if actual_all != expected_all[point]:
            raise ValueError(f"board cell {point} map_entity_refs disagree with map_entities geometry")
        if actual_blocking != expected_blocking[point]:
            raise ValueError(
                f"board cell {point} blocking_map_entity_refs disagree with map_entities geometry"
            )
        if actual_interaction != expected_interaction[point]:
            raise ValueError(
                f"board cell {point} interaction_map_entity_refs disagree with map_entities geometry"
            )


def _validate_point_list(
    value: Any, label: str, width: int, height: int
) -> list[tuple[int, int]]:
    if not isinstance(value, list):
        raise TypeError(f"{label} must be a list")
    points = [_read_point(item, f"{label} entry", width, height) for item in value]
    if len(points) != len(set(points)):
        raise ValueError(f"{label} must not contain duplicate points")
    if points != sorted(points, key=lambda point: (point[1], point[0])):
        raise ValueError(f"{label} must use deterministic y/x ordering")
    return points


_ALLOWED_BATTLE_OUTCOMES = {"inconclusive", "victory", "defeat", "draw", "walkover"}


def _validate_result(
    observation: Mapping[str, Any],
    team_refs: set[TeamRef],
    *,
    roles: BattleRoleBijection,
    teams_by_ref: Mapping[TeamRef, Mapping[str, Any]],
    troops_by_ref: Mapping[TroopRef, Mapping[str, Any]],
    troops_complete: bool,
    battle_result_complete: bool,
) -> None:
    result = observation["result"]
    if not isinstance(result, Mapping):
        raise TypeError("observation.result must be an object")
    _require_fields(
        result,
        (
            "terminal",
            "finalized",
            "winner_team_ref",
            "winner_role",
            "loser_team_ref",
            "loser_role",
            "draw",
            "outcomes",
            "casualties",
        ),
        "observation.result",
    )

    terminal = result.get("terminal")
    finalized = result.get("finalized")
    draw = result.get("draw")
    if not isinstance(terminal, bool):
        raise TypeError("observation.result.terminal must be a bool")
    if not isinstance(finalized, bool):
        raise TypeError("observation.result.finalized must be a bool")
    if not isinstance(draw, bool):
        raise TypeError("observation.result.draw must be a bool")

    battle = observation["battle"]
    if not isinstance(battle, Mapping):
        raise TypeError("observation.battle must be an object")
    battle_active = battle.get("active")
    if not isinstance(battle_active, bool):
        raise TypeError("observation.battle.active must be a bool")
    if not battle_active and not terminal:
        raise ValueError(
            "observation.battle.active=false requires "
            "observation.result.terminal=true"
        )
    battle_finalized = battle.get("finalized")
    if not isinstance(battle_finalized, bool):
        raise TypeError("observation.battle.finalized must be a bool")
    if finalized != battle_finalized:
        raise ValueError("observation.result.finalized must match observation.battle.finalized")
    if finalized and not terminal:
        raise ValueError("a finalized battle result must be terminal")
    attacker_ref = validate_team_ref(battle.get("attacking_team_ref"))
    defender_ref = validate_team_ref(battle.get("defending_team_ref"))
    if attacker_ref not in team_refs or defender_ref not in team_refs:
        raise ValueError("battle attacker/defender refs must reference observation.teams")

    outcomes = result.get("outcomes")
    if not isinstance(outcomes, list):
        raise TypeError("observation.result.outcomes must be a list")
    by_team: dict[TeamRef, str] = {}
    counts_by_team: dict[TeamRef, tuple[int, int]] = {}
    for outcome_index, entry in enumerate(outcomes):
        if not isinstance(entry, Mapping):
            raise TypeError("observation.result.outcomes entries must be objects")
        team_ref = validate_team_ref(entry.get("team_ref"))
        if team_ref not in team_refs:
            raise ValueError("result outcome references an unknown team")
        if team_ref in by_team:
            raise ValueError("duplicate result outcome for one team")
        outcome = str(entry.get("outcome", ""))
        if outcome not in _ALLOWED_BATTLE_OUTCOMES:
            raise ValueError(f"unsupported battle outcome {outcome!r}")
        role = entry.get("role")
        expected_role = roles.role_for_team_ref(team_ref)
        if role != expected_role:
            raise ValueError(
                "result outcome role disagrees with its team ref"
            )
        canonical_role: BattleRole = (
            "attacker" if outcome_index == 0 else "defender"
        )
        if role != canonical_role:
            raise ValueError("result outcomes must use attacker/defender role order")
        alive_stacks = _validate_non_bool_int(
            entry.get("alive_stacks"), "result outcome alive_stacks"
        )
        units_remaining = _validate_non_bool_int(
            entry.get("units_remaining"), "result outcome units_remaining"
        )
        if alive_stacks == 0 and units_remaining > 0:
            raise ValueError(
                "result outcome cannot report zero "
                "alive_stacks with positive units_remaining"
            )
        if alive_stacks > units_remaining:
            raise ValueError(
                "result outcome cannot have more "
                "alive_stacks than units_remaining"
            )
        if teams_by_ref[team_ref]["alive"] != (alive_stacks > 0):
            raise ValueError(
                "team alive must agree with result outcome alive_stacks"
            )
        by_team[team_ref] = outcome
        counts_by_team[team_ref] = (alive_stacks, units_remaining)

    if set(by_team) != {attacker_ref, defender_ref}:
        raise ValueError("result.outcomes must contain exactly attacker and defender")

    if troops_complete:
        aggregated_counts = {
            attacker_ref: [0, 0],
            defender_ref: [0, 0],
        }
        for troop in troops_by_ref.values():
            team_ref = troop["team_ref"]
            if team_ref not in aggregated_counts:
                continue
            stack_size = troop["stack_size"]
            if stack_size is None:
                raise ValueError(
                    "complete troop records require stack_size for result aggregation"
                )
            if stack_size > 0:
                aggregated_counts[team_ref][0] += 1
                aggregated_counts[team_ref][1] += stack_size
        for team_ref, (alive_stacks, units_remaining) in counts_by_team.items():
            aggregated_stacks, aggregated_units = aggregated_counts[team_ref]
            if alive_stacks != aggregated_stacks:
                raise ValueError(
                    "result outcome alive_stacks must equal "
                    f"complete troop aggregate {aggregated_stacks}"
                )
            if units_remaining != aggregated_units:
                raise ValueError(
                    "result outcome units_remaining must equal "
                    f"complete troop aggregate {aggregated_units}"
                )

    attacker_outcome = by_team[attacker_ref]
    defender_outcome = by_team[defender_ref]
    if "walkover" not in {attacker_outcome, defender_outcome}:
        attacker_alive = counts_by_team[attacker_ref][0] > 0
        defender_alive = counts_by_team[defender_ref][0] > 0
        if attacker_alive and defender_alive:
            expected_terminal = False
            expected_draw = False
            expected_outcomes = ("inconclusive", "inconclusive")
        elif attacker_alive:
            expected_terminal = True
            expected_draw = False
            expected_outcomes = ("victory", "defeat")
        elif defender_alive:
            expected_terminal = True
            expected_draw = False
            expected_outcomes = ("defeat", "victory")
        else:
            expected_terminal = True
            expected_draw = True
            expected_outcomes = ("draw", "draw")
        if terminal != expected_terminal:
            raise ValueError(
                "non-walkover result.terminal must be derived from aggregated "
                "living stacks"
            )
        if draw != expected_draw:
            raise ValueError(
                "non-walkover result.draw must be derived from aggregated "
                "living stacks"
            )
        if (attacker_outcome, defender_outcome) != expected_outcomes:
            raise ValueError(
                "non-walkover battle outcomes must be derived from aggregated "
                "living stacks"
            )

    if terminal:
        valid_terminal_pair = (
            (attacker_outcome in {"victory", "walkover"} and defender_outcome == "defeat")
            or (defender_outcome in {"victory", "walkover"} and attacker_outcome == "defeat")
            or (attacker_outcome == defender_outcome == "draw")
        )
        if not valid_terminal_pair:
            raise ValueError(
                "terminal result requires victory/defeat, walkover/defeat, or draw/draw outcomes"
            )
    elif attacker_outcome != "inconclusive" or defender_outcome != "inconclusive":
        raise ValueError("non-terminal result must be inconclusive for both teams")

    winner = result.get("winner_team_ref")
    winner_role = result.get("winner_role")
    loser = result.get("loser_team_ref")
    loser_role = result.get("loser_role")
    if winner is not None:
        winner = validate_team_ref(winner)
        if winner not in team_refs:
            raise ValueError("result references an unknown winner team")
        if validate_battle_role(winner_role) != roles.role_for_team_ref(winner):
            raise ValueError("result winner_role disagrees with winner_team_ref")
    elif winner_role is not None:
        raise ValueError("result winner ref and role must both be null or both be set")
    if loser is not None:
        loser = validate_team_ref(loser)
        if loser not in team_refs:
            raise ValueError("result references an unknown loser team")
        if validate_battle_role(loser_role) != roles.role_for_team_ref(loser):
            raise ValueError("result loser_role disagrees with loser_team_ref")
    elif loser_role is not None:
        raise ValueError("result loser ref and role must both be null or both be set")
    if winner is not None and winner == loser:
        raise ValueError("result winner and loser cannot be the same team")

    if draw:
        if not terminal or attacker_outcome != "draw" or defender_outcome != "draw":
            raise ValueError("result.draw=true requires a terminal draw/draw outcome")
        if winner is not None or loser is not None:
            raise ValueError("draw result cannot have winner or loser refs")
    elif terminal:
        if winner is None or loser is None:
            raise ValueError("terminal non-draw result requires winner and loser refs")
        if by_team[winner] not in {"victory", "walkover"} or by_team[loser] != "defeat":
            raise ValueError("result winner/loser refs disagree with team outcomes")
    elif winner is not None or loser is not None:
        raise ValueError("non-terminal result cannot name a winner or loser")

    casualties = result.get("casualties")
    if not isinstance(casualties, Mapping):
        raise TypeError("observation.result.casualties must be an object")
    if not isinstance(casualties.get("complete"), bool):
        raise TypeError("observation.result.casualties.complete must be a bool")
    casualty_teams = casualties.get("teams")
    if not isinstance(casualty_teams, list):
        raise TypeError("observation.result.casualties.teams must be a list")
    seen: set[TeamRef] = set()
    team_completeness: list[bool] = []
    for casualty_index, entry in enumerate(casualty_teams):
        if not isinstance(entry, Mapping):
            raise TypeError("observation.result.casualties.teams entries must be objects")
        team_ref = validate_team_ref(entry.get("team_ref"))
        if team_ref not in team_refs:
            raise ValueError("casualty summary references an unknown team")
        if team_ref in seen:
            raise ValueError("duplicate casualty summary for one team")
        seen.add(team_ref)
        role = validate_battle_role(entry.get("role"))
        if role != roles.role_for_team_ref(team_ref):
            raise ValueError("casualty summary role disagrees with its team ref")
        canonical_role = "attacker" if casualty_index == 0 else "defender"
        if role != canonical_role:
            raise ValueError("casualty summaries must use attacker/defender role order")
        if not isinstance(entry.get("complete"), bool):
            raise TypeError("casualty team complete must be a bool")
        team_complete = bool(entry["complete"])
        team_completeness.append(team_complete)
        counts: dict[str, int | None] = {}
        for count_name in (
            "tracked_stacks",
            "units_before_fight",
            "units_remaining_tracked",
            "units_lost",
        ):
            count = entry.get(count_name)
            if count is not None and (
                not isinstance(count, int) or isinstance(count, bool) or count < 0
            ):
                raise ValueError(f"casualty {count_name} must be null or a non-negative integer")
            if team_complete and count is None:
                raise ValueError(f"complete casualty summary requires {count_name}")
            counts[count_name] = count
        if team_complete:
            tracked_stacks = counts["tracked_stacks"]
            units_before = counts["units_before_fight"]
            units_remaining_tracked = counts["units_remaining_tracked"]
            units_lost = counts["units_lost"]
            assert tracked_stacks is not None
            assert units_before is not None
            assert units_remaining_tracked is not None
            assert units_lost is not None
            if units_remaining_tracked > units_before:
                raise ValueError(
                    "complete casualty summary requires "
                    "units_remaining_tracked <= units_before_fight"
                )
            expected_lost = units_before - units_remaining_tracked
            if units_lost != expected_lost:
                raise ValueError(
                    "complete casualty summary requires "
                    "units_lost == units_before_fight - units_remaining_tracked"
                )
            if tracked_stacks > units_before or (
                tracked_stacks == 0 and units_before > 0
            ):
                raise ValueError(
                    "complete casualty summary has "
                    "implausible tracked_stacks"
                )
            if units_remaining_tracked > counts_by_team[team_ref][1]:
                raise ValueError(
                    "complete casualty summary cannot "
                    "track more remaining units than the result outcome"
                )
    if seen != {attacker_ref, defender_ref}:
        raise ValueError("result.casualties.teams must contain exactly attacker and defender")
    if bool(casualties["complete"]) != all(team_completeness):
        raise ValueError("result.casualties.complete must match per-team completeness")
    if battle_result_complete and casualties["complete"] is not True:
        raise ValueError(
            "completeness.battle_result='outcome_and_casualties' requires "
            "result.casualties.complete=true; incomplete casualties require "
            "completeness.battle_result='partial' and missing battle_result"
        )


def _find_forbidden_keys(value: Any, path: str = "") -> set[str]:
    found: set[str] = set()
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key)
            normalized = key_text.lower().lstrip("_")
            child_path = f"{path}.{key_text}" if path else key_text
            if normalized in _FORBIDDEN_SEMANTIC_KEYS or "blackboard" in normalized:
                found.add(child_path)
            found.update(_find_forbidden_keys(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.update(_find_forbidden_keys(child, f"{path}[{index}]"))
    return found


def _validate_ref_list(
    value: Any,
    label: str,
    validator: Callable[[object], _RefT],
) -> list[_RefT]:
    if not isinstance(value, list):
        raise TypeError(f"{label} must be a list")
    result = [validator(item) for item in value]
    if len(result) != len(set(result)):
        raise ValueError(f"{label} must contain unique references")
    return result


def _unique_refs(
    records: list[Any],
    section: str,
    field: str,
    validator: Callable[[object], _RefT],
) -> set[_RefT]:
    result: set[_RefT] = set()
    for record in records:
        if not isinstance(record, Mapping):
            raise TypeError(f"observation.{section} entries must be objects")
        if field not in record:
            raise ValueError(f"observation.{section} entry is missing {field}")
        reference = validator(record[field])
        if reference in result:
            raise ValueError(f"observation.{section} contains a duplicate {field}")
        result.add(reference)
    return result
