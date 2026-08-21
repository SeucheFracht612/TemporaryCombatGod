from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

PROTOCOL_VERSION = "soc-rl/0.1"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47111


class ProtocolError(RuntimeError):
    pass


class RemoteError(RuntimeError):
    def __init__(self, code: str, message: str, data: Any = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class StaleActionError(RuntimeError):
    """Convenience exception for callers that insist on a concrete action.

    New code should generally use ``try_resolve_spell_action`` and inspect its
    structured result instead of relying on exceptions for normal live races.
    """

    def __init__(self, reason: str | None = None, state_hash: str | None = None) -> None:
        message = "battle state changed while resolving spell targets"
        if reason:
            message += f": {reason}"
        super().__init__(message)
        self.reason = reason
        self.state_hash = state_hash


@dataclass(frozen=True, slots=True)
class RpcRequest:
    request_id: str
    method: str
    params: Mapping[str, Any]

    def to_wire(self) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "id": self.request_id,
            "method": self.method,
            "params": dict(self.params),
        }


@dataclass(frozen=True, slots=True)
class StepResult:
    observation: dict[str, Any]
    reward: float
    terminated: bool
    truncated: bool
    info: dict[str, Any]

    @property
    def accepted(self) -> bool:
        return bool(self.info.get("accepted", True))

    @property
    def stale_action(self) -> bool:
        return bool(self.info.get("stale_action", False))


@dataclass(frozen=True, slots=True)
class BattleSnapshot:
    snapshot_id: str
    state_hash: str
    battle_identifier: str | None = None
    payload: Any | None = None


@dataclass(frozen=True, slots=True)
class BattleStatus:
    battle_identifier: str
    state_hash: str
    active: bool
    finalized: bool
    current_troop_id: int | None
    current_team_id: int | None
    round: int | None
    turn: int | None
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class BattleActionSet:
    state_hash: str
    troop_id: int | None
    team_id: int | None
    actions: list[dict[str, Any]]
    spell_actions: list[dict[str, Any]]
    complete: bool
    incomplete_reasons: tuple[str, ...]
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class SpellTargetOptions:
    state_hash: str
    spell_id: int
    target_count: int
    target_index: int
    selected_targets: list[dict[str, int]]
    options: list[dict[str, int]]
    complete: bool
    can_cast: bool
    options_complete: bool
    stale: bool
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class SpellResolutionResult:
    """Result of resolving a factorized spell into a concrete cast action.

    Staleness and bounded-search exhaustion are normal runtime outcomes, not
    exceptions.  Callers can refresh/retry without a traceback and without ever
    submitting an action for an old or only-partially-searched state.
    """

    action: dict[str, Any] | None
    resolved: bool
    stale_action: bool
    stale_reason: str | None
    state_hash: str | None
    incomplete: bool
    incomplete_reason: str | None
    resolution_exhausted: bool = False
    resolution_nodes: int = 0
    raw: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class BranchOutcome:
    run: int
    state_hash: str
    reward: float
    terminated: bool
    truncated: bool
    accepted: bool
    semantic_hash: str | None = None

    def signature(self) -> tuple[str, float, bool, bool, bool]:
        return (
            self.state_hash,
            self.reward,
            self.terminated,
            self.truncated,
            self.accepted,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "run": self.run,
            "state_hash": self.state_hash,
            "reward": self.reward,
            "terminated": self.terminated,
            "truncated": self.truncated,
            "accepted": self.accepted,
            "semantic_hash": self.semantic_hash,
        }


@dataclass(frozen=True, slots=True)
class BranchDeterminismResult:
    """Determinism evidence for repeated execution of one action from one state."""

    action: dict[str, Any]
    base_state_hash: str
    repeats: int
    outcomes: tuple[BranchOutcome, ...]
    restored_hashes: tuple[str, ...]
    deterministic: bool
    base_restored: bool
    elapsed_ms: float
    snapshot_id: str
    semantic_deterministic: bool = False
    nondeterminism_pattern: str | None = None
    state_differences: tuple[dict[str, Any], ...] = ()
    runtime_diagnostics: tuple[dict[str, Any], ...] = ()

    @property
    def successor_hashes(self) -> tuple[str, ...]:
        return tuple(outcome.state_hash for outcome in self.outcomes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "base_state_hash": self.base_state_hash,
            "repeats": self.repeats,
            "successor_hashes": list(self.successor_hashes),
            "restored_hashes": list(self.restored_hashes),
            "outcomes": [outcome.to_dict() for outcome in self.outcomes],
            "deterministic": self.deterministic,
            "base_restored": self.base_restored,
            "elapsed_ms": self.elapsed_ms,
            "snapshot_id": self.snapshot_id,
            "semantic_deterministic": self.semantic_deterministic,
            "nondeterminism_pattern": self.nondeterminism_pattern,
            "state_differences": [dict(item) for item in self.state_differences],
            "runtime_diagnostics": [dict(item) for item in self.runtime_diagnostics],
        }
