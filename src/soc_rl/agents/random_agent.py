from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from typing import Any

from ..protocol import BattleActionSet
from ._selection import copy_decision, prepare_selection, validated_decisions
from .contracts import LegalActionSet


class RandomAgent:
    """Uniform baseline over the complete, authoritative top-level action set.

    A selected result can be either a concrete battle action or a factorized
    ``cast_spell_choice``.  The latter must be passed to the environment's spell
    resolver; the agent never invents target tuples or bypasses SoC legality.
    Equal integer seeds produce equal decision sequences for equal inputs.
    """

    def __init__(self, seed: int | None = None) -> None:
        _validate_seed(seed)
        self._rng = random.Random(seed)

    def select_action(
        self,
        observation: Mapping[str, Any],
        action_set: BattleActionSet | LegalActionSet,
    ) -> dict[str, Any]:
        """Select from a validated observation/action-set decision point."""

        _, candidates = prepare_selection(observation, action_set)
        return copy_decision(self._rng.choice(candidates))

    def choose_action(
        self, legal_actions: Sequence[Mapping[str, Any]]
    ) -> dict[str, Any]:
        """Choose from an already-scoped sequence of legal top-level decisions.

        This compatibility helper validates each concrete action or factorized spell
        choice.  New policy code should prefer :meth:`select_action`, which also
        proves observation/state/actor coherence and action-set completeness.
        """

        candidates = validated_decisions(legal_actions)
        if not candidates:
            raise RuntimeError("no legal actions available in non-terminal state")
        return copy_decision(self._rng.choice(candidates))


def _validate_seed(seed: int | None) -> None:
    if seed is not None and (not isinstance(seed, int) or isinstance(seed, bool)):
        raise TypeError("random-agent seed must be an integer or None")
