from __future__ import annotations

import random
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from ..actions import validate_spell_choice
from ..observation import AgentObservation, owned_agent_observation
from .contracts import LegalTargetOptions


class FirstLegalTargetSelector:
    """Deterministic reference selector returning the first authoritative option."""

    def select_target(
        self,
        observation: AgentObservation,
        spell_choice: Mapping[str, Any],
        target_options: LegalTargetOptions,
    ) -> dict[str, int]:
        owned_agent_observation(observation)
        validate_spell_choice(spell_choice)
        _require_selectable(spell_choice, target_options)
        return deepcopy(target_options.options[0])


class RandomTargetSelector:
    """Uniform reference selector over one authoritative target-mask stage."""

    def __init__(self, seed: int | None = None) -> None:
        if seed is not None and type(seed) is not int:
            raise TypeError("random-target-selector seed must be an integer or None")
        self._rng = random.Random(seed)

    def select_target(
        self,
        observation: AgentObservation,
        spell_choice: Mapping[str, Any],
        target_options: LegalTargetOptions,
    ) -> dict[str, int]:
        owned_agent_observation(observation)
        validate_spell_choice(spell_choice)
        _require_selectable(spell_choice, target_options)
        return deepcopy(self._rng.choice(target_options.options))


def _require_selectable(
    spell_choice: Mapping[str, Any], target_options: LegalTargetOptions
) -> None:
    if not isinstance(target_options, LegalTargetOptions):
        raise TypeError("target_options must be LegalTargetOptions")
    if target_options.spell_id != spell_choice["spell_id"]:
        raise ValueError("target_options spell_id disagrees with spell_choice")
    if target_options.target_count != spell_choice["targeting"]["target_count"]:
        raise ValueError("target_options target_count disagrees with spell_choice")
    if target_options.complete:
        raise RuntimeError("a complete spell target list has no next target")
    if not target_options.options:
        raise RuntimeError("no legal spell target is available")
