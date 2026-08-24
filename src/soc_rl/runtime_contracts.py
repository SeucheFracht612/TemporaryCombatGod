"""Public capability contracts for policy, engine ownership, and fair search."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from .agents.contracts import (
    POLICY_ENVIRONMENT_SCHEMA,
    AgentStepResult,
    LegalActionSet,
)
from .engine_state import EngineState
from .observation import AgentObservation

if TYPE_CHECKING:
    from .stochastic import (
        FairStochasticQualificationRegistry,
        FairStochasticSession,
        OwnedFairStochasticBranch,
        StochasticSamplingMode,
    )


@runtime_checkable
class PolicyEnvironment(Protocol):
    """The complete capability surface available to a policy-facing caller.

    Snapshot handles, restore/fork operations, complete-state hashes, raw RPCs, and
    stochastic controller resources intentionally are absent.
    """

    policy_environment_schema: str

    def observe(self) -> AgentObservation: ...

    def legal_actions(self) -> LegalActionSet: ...

    def step(self, action: Mapping[str, Any]) -> AgentStepResult: ...


@runtime_checkable
class EngineController(Protocol):
    """Ownership-safe complete-state controls, separate from policy callbacks."""

    def snapshot(self) -> EngineState: ...

    def restore(self, state: EngineState) -> AgentObservation: ...

    def clone(self, state: EngineState) -> EngineState: ...

    def fork(
        self,
        state: EngineState,
        simulation_id: str | None = None,
    ) -> "EngineController": ...

    def state_hash(self) -> str: ...

    def simulate(
        self,
        state: EngineState,
        *,
        qualification_registry: "FairStochasticQualificationRegistry",
        sampling_mode: "StochasticSamplingMode" = ...,
        controller_seed: bytes | bytearray | memoryview | None = None,
    ) -> "FairStochasticSession": ...


@runtime_checkable
class FairSearchNode(Protocol):
    """Policy-safe view of one qualified stochastic continuation.

    The node exposes complete observations and masks plus fair branching.  It has no
    exact hidden-RNG replay, EngineState, restore, or complete-state hash capability.
    """

    def observe(self) -> AgentObservation: ...

    def legal_actions(self) -> LegalActionSet: ...

    def fair_branch(
        self,
        actions: Sequence[Mapping[str, Any]],
        *,
        samples_per_action: int = 1,
        sample_set_id: str | None = None,
    ) -> "OwnedFairStochasticBranch": ...


__all__ = [
    "EngineController",
    "FairSearchNode",
    "POLICY_ENVIRONMENT_SCHEMA",
    "PolicyEnvironment",
]
