from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

OBSERVATION_SCHEMA = "soc-battle/0.5.1"

# These are not legitimate tactical observations. Some are useful bridge/debug
# metadata, but they must never leak into the policy-facing semantic payload.
_FORBIDDEN_SEMANTIC_KEYS = {
    "instance_random_seed",
    "ai",
    "ai_state",
    "blackboard",
    "threat_level",
    "defender_threat_level",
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
    "initiative",
    "map_entities",
    "result",
}


def validate_observation(observation: Mapping[str, Any]) -> None:
    """Validate the public semantic observation contract.

    This deliberately validates the *contract*, not every Songs of Conquest
    mechanic. Fields can be added to nested records in later 0.x releases, but
    hidden/debug data must not silently enter the semantic payload.
    """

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
    if not control.get("battle_identifier") or not control.get("state_hash"):
        raise ValueError("observation.control requires battle_identifier and state_hash")

    board = observation["board"]
    if not isinstance(board, Mapping):
        raise TypeError("observation.board must be an object")
    width = int(board["width"])
    height = int(board["height"])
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
        _validate_terrain_cell(cell)

    for name in ("teams", "troops", "commanders", "initiative", "map_entities"):
        if not isinstance(observation[name], list):
            raise TypeError(f"observation.{name} must be a list")

    team_ids = _unique_int_ids(observation["teams"], "teams")
    troop_ids = _unique_int_ids(observation["troops"], "troops")
    _unique_int_ids(observation["commanders"], "commanders")
    _validate_map_entities(
        observation["map_entities"],
        team_ids=team_ids,
        width=width,
        height=height,
        cells_by_point=cells_by_point,
    )

    for troop in observation["troops"]:
        if int(troop["team_id"]) not in team_ids:
            raise ValueError(f"troop {troop['id']} references unknown team {troop['team_id']}")

    for cell in cells:
        occupant = cell.get("occupant_troop_id")
        if occupant is not None and int(occupant) not in troop_ids:
            raise ValueError(f"board cell references unknown troop {occupant}")

    turn = observation["turn"]
    if not isinstance(turn, Mapping):
        raise TypeError("observation.turn must be an object")
    active_team = turn.get("active_team_id")
    active_troop = turn.get("active_troop_id")
    if active_team is not None and int(active_team) not in team_ids:
        raise ValueError(f"turn references unknown active team {active_team}")
    if active_troop is not None and int(active_troop) not in troop_ids:
        raise ValueError(f"turn references unknown active troop {active_troop}")

    _validate_result(observation, team_ids)

    # 'control' is intentionally excluded: state hashes and identifiers are RPC
    # coordination metadata, not model-visible game information.
    semantic = {k: v for k, v in observation.items() if k != "control"}
    leaks = sorted(_find_forbidden_keys(semantic))
    if leaks:
        raise ValueError(f"semantic observation contains forbidden hidden/debug keys: {leaks}")


def policy_view(observation: Mapping[str, Any]) -> dict[str, Any]:
    """Return the semantic, model-facing part of an observation.

    `control` contains state hashes/identifiers used to make live RPC actions
    race-safe. It should never be fed into an RL policy or value network.
    """

    validate_observation(observation)
    result = deepcopy(dict(observation))
    result.pop("control", None)
    return result


def state_hash(observation: Mapping[str, Any]) -> str:
    """Read the race-control state hash from a normalized observation."""

    control = observation.get("control")
    if not isinstance(control, Mapping) or not control.get("state_hash"):
        raise ValueError("observation has no control.state_hash")
    return str(control["state_hash"])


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
    "map_entity_ids",
    "blocking_map_entity_ids",
    "interaction_map_entity_ids",
)
_BLOCKING_MODES = {"none", "all", "non_partners", "unknown"}


def _read_point(
    value: Any,
    label: str,
    width: int,
    height: int,
) -> tuple[int, int]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be an object")
    try:
        x = int(value["x"])
        y = int(value["y"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} requires integer x/y") from exc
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


def _validate_terrain_cell(cell: Mapping[str, Any]) -> None:
    _validate_non_bool_int(cell.get("elevation"), "board cell elevation", maximum=255)
    if not isinstance(cell.get("walkable_static"), bool):
        raise TypeError("board cell walkable_static must be a bool")

    terrain = cell.get("terrain")
    if not isinstance(terrain, Mapping):
        raise TypeError("board cell terrain must be an object")
    missing = [field for field in _TERRAIN_LAYER_FIELDS if field not in terrain]
    if missing:
        raise ValueError(f"board cell terrain is missing layer ids: {missing}")
    for field in _TERRAIN_LAYER_FIELDS:
        _validate_non_bool_int(terrain[field], f"board cell terrain.{field}", maximum=255)

    for field in _MAP_ENTITY_CELL_FIELDS:
        _validate_sorted_unique_ids(cell.get(field), f"board cell {field}")


def _validate_map_entities(
    entities: list[Any],
    *,
    team_ids: set[int],
    width: int,
    height: int,
    cells_by_point: Mapping[tuple[int, int], Mapping[str, Any]],
) -> None:
    entity_ids = _unique_int_ids(entities, "map_entities")
    expected_all: dict[tuple[int, int], set[int]] = {point: set() for point in cells_by_point}
    expected_blocking: dict[tuple[int, int], set[int]] = {point: set() for point in cells_by_point}
    expected_interaction: dict[tuple[int, int], set[int]] = {point: set() for point in cells_by_point}

    for entity in entities:
        if not isinstance(entity, Mapping):
            raise TypeError("map entity must be an object")
        entity_id = _validate_non_bool_int(entity.get("id"), "map entity id")
        _validate_non_bool_int(
            entity.get("blueprint_id"), f"map entity {entity_id} blueprint_id", maximum=65535
        )
        name_key = entity.get("name_key")
        if name_key is not None and (not isinstance(name_key, str) or not name_key.strip()):
            raise ValueError(f"map entity {entity_id} name_key must be null or a non-empty string")
        category = entity.get("category")
        if not isinstance(category, str) or not category.strip():
            raise ValueError(f"map entity {entity_id} category must be a non-empty string")
        if category in {"ai", "utility", "developer", "hidden", "trigger"}:
            raise ValueError(f"map entity {entity_id} exposes non-policy category {category!r}")
        if entity.get("enabled") is not True or entity.get("visible") is not True:
            raise ValueError(f"map entity {entity_id} must be enabled and player-visible")

        position = _read_point(entity.get("position"), f"map entity {entity_id} position", width, height)
        expected_all[position].add(entity_id)

        owner = entity.get("owner_team_id")
        if owner is not None:
            owner_id = _validate_non_bool_int(owner, f"map entity {entity_id} owner_team_id")
            if owner_id not in team_ids:
                raise ValueError(f"map entity {entity_id} references unknown owner team {owner_id}")

        blocking = entity.get("blocking")
        if not isinstance(blocking, Mapping):
            raise TypeError(f"map entity {entity_id} blocking must be an object")
        mode = blocking.get("mode")
        if mode not in _BLOCKING_MODES:
            raise ValueError(f"map entity {entity_id} has unsupported blocking mode {mode!r}")
        blocking_points = _validate_point_list(
            blocking.get("points"), f"map entity {entity_id} blocking.points", width, height
        )
        if mode == "none" and blocking_points:
            raise ValueError(f"map entity {entity_id} blocking.mode=none cannot have blocking points")
        for point in blocking_points:
            expected_all[point].add(entity_id)
            expected_blocking[point].add(entity_id)

        interaction_points = _validate_point_list(
            entity.get("interaction_points"),
            f"map entity {entity_id} interaction_points",
            width,
            height,
        )
        for point in interaction_points:
            expected_all[point].add(entity_id)
            expected_interaction[point].add(entity_id)

        health = entity.get("health")
        if health is not None:
            if not isinstance(health, Mapping):
                raise TypeError(f"map entity {entity_id} health must be null or an object")
            maximum = _validate_non_bool_int(health.get("max"), f"map entity {entity_id} health.max")
            lost = _validate_non_bool_int(health.get("lost"), f"map entity {entity_id} health.lost")
            current = _validate_non_bool_int(health.get("current"), f"map entity {entity_id} health.current")
            if current != max(0, maximum - lost):
                raise ValueError(f"map entity {entity_id} health.current disagrees with max/lost")

    for point, cell in cells_by_point.items():
        actual_all = set(
            _validate_sorted_unique_ids(cell["map_entity_ids"], f"board cell {point} map_entity_ids")
        )
        actual_blocking = set(
            _validate_sorted_unique_ids(
                cell["blocking_map_entity_ids"], f"board cell {point} blocking_map_entity_ids"
            )
        )
        actual_interaction = set(
            _validate_sorted_unique_ids(
                cell["interaction_map_entity_ids"],
                f"board cell {point} interaction_map_entity_ids",
            )
        )
        if not actual_all <= entity_ids or not actual_blocking <= entity_ids or not actual_interaction <= entity_ids:
            raise ValueError(f"board cell {point} references unknown map entity")
        if actual_all != expected_all[point]:
            raise ValueError(f"board cell {point} map_entity_ids disagree with map_entities geometry")
        if actual_blocking != expected_blocking[point]:
            raise ValueError(
                f"board cell {point} blocking_map_entity_ids disagree with map_entities geometry"
            )
        if actual_interaction != expected_interaction[point]:
            raise ValueError(
                f"board cell {point} interaction_map_entity_ids disagree with map_entities geometry"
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


def _validate_result(observation: Mapping[str, Any], team_ids: set[int]) -> None:
    result = observation["result"]
    if not isinstance(result, Mapping):
        raise TypeError("observation.result must be an object")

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
    if finalized != bool(battle.get("finalized")):
        raise ValueError("observation.result.finalized must match observation.battle.finalized")
    if finalized and not terminal:
        raise ValueError("a finalized battle result must be terminal")
    attacker_id = int(battle["attacking_team_id"])
    defender_id = int(battle["defending_team_id"])
    if attacker_id not in team_ids or defender_id not in team_ids:
        raise ValueError("battle attacker/defender ids must reference observation.teams")

    outcomes = result.get("outcomes")
    if not isinstance(outcomes, list):
        raise TypeError("observation.result.outcomes must be a list")
    by_team: dict[int, str] = {}
    for entry in outcomes:
        if not isinstance(entry, Mapping):
            raise TypeError("observation.result.outcomes entries must be objects")
        team_id = int(entry["team_id"])
        if team_id not in team_ids:
            raise ValueError(f"result outcome references unknown team {team_id}")
        if team_id in by_team:
            raise ValueError(f"duplicate result outcome for team {team_id}")
        outcome = str(entry.get("outcome", ""))
        if outcome not in _ALLOWED_BATTLE_OUTCOMES:
            raise ValueError(f"unsupported battle outcome {outcome!r}")
        role = entry.get("role")
        expected_role = "attacker" if team_id == attacker_id else "defender" if team_id == defender_id else "other"
        if role != expected_role:
            raise ValueError(
                f"result outcome for team {team_id} has role {role!r}; expected {expected_role!r}"
            )
        for count_name in ("alive_stacks", "units_remaining"):
            count = entry.get(count_name)
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise ValueError(f"result outcome {count_name} must be a non-negative integer")
        by_team[team_id] = outcome

    if set(by_team) != {attacker_id, defender_id}:
        raise ValueError("result.outcomes must contain exactly attacker and defender")

    attacker_outcome = by_team[attacker_id]
    defender_outcome = by_team[defender_id]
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

    winner = result.get("winner_team_id")
    loser = result.get("loser_team_id")
    if winner is not None:
        winner = int(winner)
        if winner not in team_ids:
            raise ValueError(f"result references unknown winner team {winner}")
    if loser is not None:
        loser = int(loser)
        if loser not in team_ids:
            raise ValueError(f"result references unknown loser team {loser}")
    if winner is not None and winner == loser:
        raise ValueError("result winner and loser cannot be the same team")

    if draw:
        if not terminal or attacker_outcome != "draw" or defender_outcome != "draw":
            raise ValueError("result.draw=true requires a terminal draw/draw outcome")
        if winner is not None or loser is not None:
            raise ValueError("draw result cannot have winner_team_id or loser_team_id")
    elif terminal:
        if winner is None or loser is None:
            raise ValueError("terminal non-draw result requires winner_team_id and loser_team_id")
        if by_team[winner] not in {"victory", "walkover"} or by_team[loser] != "defeat":
            raise ValueError("result winner/loser ids disagree with team outcomes")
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
    seen: set[int] = set()
    team_completeness: list[bool] = []
    for entry in casualty_teams:
        if not isinstance(entry, Mapping):
            raise TypeError("observation.result.casualties.teams entries must be objects")
        team_id = int(entry["team_id"])
        if team_id not in team_ids:
            raise ValueError(f"casualty summary references unknown team {team_id}")
        if team_id in seen:
            raise ValueError(f"duplicate casualty summary for team {team_id}")
        seen.add(team_id)
        if not isinstance(entry.get("complete"), bool):
            raise TypeError("casualty team complete must be a bool")
        team_complete = bool(entry["complete"])
        team_completeness.append(team_complete)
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
    if seen != {attacker_id, defender_id}:
        raise ValueError("result.casualties.teams must contain exactly attacker and defender")
    if bool(casualties["complete"]) != all(team_completeness):
        raise ValueError("result.casualties.complete must match per-team completeness")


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


def _unique_int_ids(records: list[Any], section: str) -> set[int]:
    result: set[int] = set()
    for record in records:
        if not isinstance(record, Mapping):
            raise TypeError(f"observation.{section} entries must be objects")
        if "id" not in record:
            raise ValueError(f"observation.{section} entry is missing id")
        identifier = int(record["id"])
        if identifier in result:
            raise ValueError(f"duplicate {section} id: {identifier}")
        result.add(identifier)
    return result
