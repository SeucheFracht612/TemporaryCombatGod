from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Mapping

from .actions import (
    validate_action_set,
    validate_agent_stale_reason,
    validate_spell_target_options,
)
from .battle_role import BattleRole
from .engine_state import SanitizedTransitionOutcome
from .opaque_identity import CommanderRef, TeamRef, TroopRef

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

    def __init__(self, reason: str | None = None) -> None:
        message = "battle state changed while resolving spell targets"
        if reason:
            message += f": {reason}"
        super().__init__(message)
        self.reason = reason


class DecisionPointStaleError(ValueError):
    """Closed signal for a public observation/lease refresh race."""

    def __init__(self, reason: str, message: str) -> None:
        validate_agent_stale_reason(reason)
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class RpcRequest:
    request_id: str
    method: str
    params: Mapping[str, Any]

    def __post_init__(self) -> None:
        for value, path in (
            (self.request_id, "request id"),
            (self.method, "request method"),
        ):
            if not isinstance(value, str):
                raise TypeError(f"{path} must be a string")
            if not value.strip():
                raise ValueError(f"{path} must be non-empty")
        if not isinstance(self.params, Mapping):
            raise TypeError("request params must be an object")
        if any(not isinstance(key, str) for key in self.params):
            raise TypeError("request params keys must be strings")

    def to_wire(self) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "id": self.request_id,
            "method": self.method,
            "params": dict(self.params),
        }


# The transport step result is exactly the closed, policy-safe nominal transition
# contract.  Keeping this alias preserves the convenient public name without
# introducing a second, subtly different parser or an arbitrary ``info`` bag.
StepResult = SanitizedTransitionOutcome


@dataclass(frozen=True, slots=True)
class BatchBranchResult:
    """Ordered isolated child evaluations performed in one bridge dispatch."""

    simulation_id: str
    snapshot_id: str
    entry_state_hash: str
    branch_base_state_hash: str
    rng_semantics: str
    steps: tuple[StepResult, ...]
    bridge_elapsed_ms: float
    rpc_wall_ms: float
    raw: dict[str, Any]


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
    current_troop_ref: TroopRef | None
    current_team_ref: TeamRef | None
    current_commander_ref: CommanderRef | None
    round: int | None
    turn: int | None
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class BattleActionSet:
    troop_ref: TroopRef | None
    team_ref: TeamRef | None
    commander_ref: CommanderRef | None
    actions: tuple[dict[str, Any], ...]
    spell_actions: tuple[dict[str, Any], ...]
    complete: bool
    incomplete_reasons: tuple[str, ...]
    raw: dict[str, Any]

    def __post_init__(self) -> None:
        raw = deepcopy(self.raw)
        validate_action_set(raw)
        actor = raw["actor"]
        expected = (
            actor["troop_ref"],
            actor["team_ref"],
            actor["commander_ref"],
            tuple(raw["actions"]),
            tuple(raw["spell_actions"]),
            raw["complete"],
            tuple(raw["incomplete_reasons"]),
        )
        actual = (
            self.troop_ref,
            self.team_ref,
            self.commander_ref,
            tuple(self.actions),
            tuple(self.spell_actions),
            self.complete,
            tuple(self.incomplete_reasons),
        )
        if actual != expected:
            raise ValueError("BattleActionSet fields disagree with its raw contract")
        object.__setattr__(self, "actions", tuple(deepcopy(raw["actions"])))
        object.__setattr__(
            self, "spell_actions", tuple(deepcopy(raw["spell_actions"]))
        )
        object.__setattr__(
            self, "incomplete_reasons", tuple(raw["incomplete_reasons"])
        )
        object.__setattr__(self, "raw", raw)


@dataclass(frozen=True, slots=True)
class SpellTargetOptions:
    troop_ref: TroopRef | None
    team_ref: TeamRef | None
    commander_ref: CommanderRef | None
    spell_id: int
    target_count: int | None
    target_index: int | None
    selected_targets: tuple[dict[str, int], ...]
    options: tuple[dict[str, int], ...]
    complete: bool
    can_cast: bool
    options_complete: bool
    stale: bool
    stale_reason: str | None
    raw: dict[str, Any]

    def __post_init__(self) -> None:
        raw = deepcopy(self.raw)
        validate_spell_target_options(raw)
        actor = raw["actor"]
        expected_target_count = None if self.stale else raw["target_count"]
        expected_target_index = None if self.stale else raw["target_index"]
        expected = (
            actor["troop_ref"],
            actor["team_ref"],
            actor["commander_ref"],
            raw["spell_id"],
            expected_target_count,
            expected_target_index,
            tuple(raw["selected_targets"]),
            tuple(raw["options"]),
            raw["complete"],
            raw["can_cast"],
            raw["options_complete"],
            raw["stale"],
            raw["stale_reason"],
        )
        actual = (
            self.troop_ref,
            self.team_ref,
            self.commander_ref,
            self.spell_id,
            self.target_count,
            self.target_index,
            tuple(self.selected_targets),
            tuple(self.options),
            self.complete,
            self.can_cast,
            self.options_complete,
            self.stale,
            self.stale_reason,
        )
        if actual != expected:
            raise ValueError("SpellTargetOptions fields disagree with its raw contract")
        object.__setattr__(
            self, "selected_targets", tuple(deepcopy(raw["selected_targets"]))
        )
        object.__setattr__(self, "options", tuple(deepcopy(raw["options"])))
        object.__setattr__(self, "raw", raw)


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
