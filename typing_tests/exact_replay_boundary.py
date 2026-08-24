"""Compile-only checks for the exact-replay nominal diagnostic boundary."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, assert_type

from soc_rl.engine_state import (
    DiagnosticObservation,
    DiagnosticTransition,
    EngineState,
    SanitizedTransitionOutcome,
)
from soc_rl.env import IsolatedSimulationEnv
from soc_rl.observation import AgentObservation


def exact_replay_surface(
    controller: IsolatedSimulationEnv,
    state: EngineState,
    action: Mapping[str, Any],
) -> None:
    transition = controller.simulate_exact(state, action)

    assert_type(transition, DiagnosticTransition)
    assert_type(transition.observation, DiagnosticObservation)
    assert_type(transition.export_diagnostic(), dict[str, Any])
    assert_type(
        transition.observation.export_diagnostic(),
        dict[str, Any],
    )


def fair_stochastic_surface(outcome: SanitizedTransitionOutcome) -> None:
    assert_type(outcome.observation, AgentObservation)

