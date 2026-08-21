from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

OBSERVATION_SCHEMA = "soc-battle/0.4.1"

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

    positions: set[tuple[int, int]] = set()
    for cell in cells:
        if not isinstance(cell, Mapping):
            raise TypeError("board cell must be an object")
        position = cell.get("position")
        if not isinstance(position, Mapping):
            raise TypeError("board cell position must be an object")
        point = (int(position["x"]), int(position["y"]))
        if not (0 <= point[0] < width and 0 <= point[1] < height):
            raise ValueError(f"board cell is out of bounds: {point}")
        if point in positions:
            raise ValueError(f"duplicate board cell position: {point}")
        positions.add(point)

    for name in ("teams", "troops", "commanders", "initiative"):
        if not isinstance(observation[name], list):
            raise TypeError(f"observation.{name} must be a list")

    team_ids = _unique_int_ids(observation["teams"], "teams")
    troop_ids = _unique_int_ids(observation["troops"], "troops")
    _unique_int_ids(observation["commanders"], "commanders")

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
