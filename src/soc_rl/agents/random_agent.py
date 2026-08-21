from __future__ import annotations

import random
from typing import Any, Sequence


class RandomAgent:
    def __init__(self, seed: int | None = None) -> None:
        self._rng = random.Random(seed)

    def choose_action(self, legal_actions: Sequence[dict[str, Any]]) -> dict[str, Any]:
        if not legal_actions:
            raise RuntimeError("no legal actions available in non-terminal state")
        return dict(self._rng.choice(legal_actions))
