from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from ..protocol import BattleActionSet
from ._selection import copy_decision, point_key, prepare_selection
from .contracts import LegalActionSet


class HeuristicAgent:
    """Simple deterministic baseline using only the public semantic contracts.

    It prefers attacks, troop abilities, spells, forward movement, waiting, then
    ending the turn.  Offensive target ties prefer the visibly weakest enemy stack;
    movement ties use Manhattan distance between the exposed ``x``/``y`` coordinates
    as a deterministic coordinate proxy.  This is not claimed to be Songs of
    Conquest hex-path distance.  It reads no raw serializer state, RNG, built-in AI
    metadata, or inferred legality.

    A factorized spell remains a ``cast_spell_choice`` for the environment's
    authoritative resolver.  No target completion is fabricated by this agent.
    """

    def select_action(
        self,
        observation: Mapping[str, Any],
        action_set: BattleActionSet | LegalActionSet,
    ) -> dict[str, Any]:
        semantic, candidates = prepare_selection(observation, action_set)
        context = _VisibleBattleContext(semantic)
        # Bridge order is the final tie-break.  Opaque references deliberately do
        # not participate in ordering: changing a battle's random reference
        # allocation must not change this semantic baseline's decision.
        _, selected = min(
            enumerate(candidates),
            key=lambda indexed: (*context.score(indexed[1]), indexed[0]),
        )
        return copy_decision(selected)


class _VisibleBattleContext:
    _TYPE_PRIORITY: ClassVar[dict[str, int]] = {
        "attack": 0,
        "use_troop_ability": 1,
        "cast_spell": 2,
        "cast_spell_choice": 3,
        "move": 4,
        "wait": 5,
        "end_turn": 6,
    }

    def __init__(self, observation: Mapping[str, Any]) -> None:
        acting_team_ref = observation["turn"]["active_team_ref"]
        self._acting_role = next(
            team["role"]
            for team in observation["teams"]
            if team["team_ref"] == acting_team_ref
        )
        self._team_roles = {
            team["team_ref"]: team["role"] for team in observation["teams"]
        }
        self._troops: dict[str, Mapping[str, Any]] = {}
        self._troop_order: dict[str, int] = {}
        self._occupants: dict[tuple[int, int], str] = {}
        self._enemy_positions: tuple[tuple[int, int], ...] = ()

        for index, troop in enumerate(observation["troops"]):
            troop_ref = troop["troop_ref"]
            self._troops[troop_ref] = troop
            self._troop_order[troop_ref] = index
        for cell in observation["board"]["cells"]:
            position = point_key(cell.get("position"))
            occupant = cell.get("occupant_troop_ref")
            if position is not None and isinstance(occupant, str):
                self._occupants[position] = occupant

        enemy_positions: list[tuple[int, int]] = []
        for troop in self._troops.values():
            if (
                troop.get("alive") is True
                and self._team_roles[troop["team_ref"]] != self._acting_role
                and (position := point_key(troop.get("position"))) is not None
            ):
                enemy_positions.append(position)
        self._enemy_positions = tuple(enemy_positions)

    def score(self, decision: Mapping[str, Any]) -> tuple[Any, ...]:
        action_type = str(decision["type"])
        priority = self._TYPE_PRIORITY[action_type]
        target_score = self._target_score(decision)
        movement_score = self._movement_score(decision)
        concrete_spell_score = 0 if action_type == "cast_spell" else 1
        return (
            priority,
            target_score,
            movement_score,
            concrete_spell_score,
        )

    def _target_score(self, decision: Mapping[str, Any]) -> tuple[int, int, int]:
        points: list[tuple[int, int]] = []
        target = point_key(decision.get("target"))
        if target is not None:
            points.append(target)
        targets = decision.get("targets")
        if isinstance(targets, list):
            points.extend(
                point for value in targets if (point := point_key(value)) is not None
            )

        visible_enemy_scores: list[tuple[int, int, int]] = []
        for point in points:
            troop_ref = self._occupants.get(point)
            if troop_ref is None:
                continue
            troop = self._troops.get(troop_ref)
            if (
                troop is None
                or self._team_roles[troop["team_ref"]] == self._acting_role
            ):
                continue
            health = troop.get("health")
            stack_total = health.get("stack_total") if isinstance(health, Mapping) else None
            stack_size = troop.get("stack_size")
            visible_enemy_scores.append(
                (
                    _nonnegative_public_int(stack_total, fallback=2**31 - 1),
                    _nonnegative_public_int(stack_size, fallback=2**31 - 1),
                    self._troop_order[troop_ref],
                )
            )
        return min(visible_enemy_scores, default=(2**31 - 1, 2**31 - 1, 2**31 - 1))

    def _movement_score(self, decision: Mapping[str, Any]) -> int:
        if decision.get("type") != "move":
            return 0
        destination = point_key(decision.get("to"))
        if destination is None or not self._enemy_positions:
            return 2**31 - 1
        x, y = destination
        return min(abs(x - ex) + abs(y - ey) for ex, ey in self._enemy_positions)


def _nonnegative_public_int(value: Any, *, fallback: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return fallback
