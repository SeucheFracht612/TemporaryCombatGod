"""Compile-only checks for CombatGod's public capability boundaries.

This module is checked by mypy in CI.  It is deliberately not a runtime test: the
function bodies express the types an integration is allowed to rely on.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, assert_type

from soc_rl.agents.contracts import AgentStepResult, LegalActionSet
from soc_rl.agents.runner import AgentEnvironment
from soc_rl.engine_state import EngineState
from soc_rl.env import IsolatedSimulationEnv
from soc_rl.observation import AgentObservation
from soc_rl.runtime_contracts import (
    EngineController,
    FairSearchNode,
    PolicyEnvironment,
)
from soc_rl.stochastic import (
    FairStochasticQualificationRegistry,
    FairStochasticSession,
    OwnedFairStochasticBranch,
    StochasticContinuation,
)


def policy_surface(
    environment: PolicyEnvironment,
    action: Mapping[str, Any],
) -> None:
    observation = environment.observe()
    legal_actions = environment.legal_actions()
    transition = environment.step(action)

    assert_type(observation, AgentObservation)
    assert_type(legal_actions, LegalActionSet)
    assert_type(transition, AgentStepResult)
    assert_type(transition.observation, AgentObservation)


def controller_surface(
    controller: EngineController,
    registry: FairStochasticQualificationRegistry,
) -> None:
    state = controller.snapshot()
    cloned = controller.clone(state)
    forked = controller.fork(state)
    restored = controller.restore(state)

    assert_type(state, EngineState)
    assert_type(cloned, EngineState)
    assert_type(forked, EngineController)
    assert_type(restored, AgentObservation)
    assert_type(controller.state_hash(), str)
    assert_type(
        controller.simulate(state, qualification_registry=registry),
        FairStochasticSession,
    )


def fair_node_surface(
    node: FairSearchNode,
    actions: Sequence[Mapping[str, Any]],
) -> None:
    observation = node.observe()
    legal_actions = node.legal_actions()
    branches = node.fair_branch(actions, samples_per_action=2)

    assert_type(observation, AgentObservation)
    assert_type(legal_actions, LegalActionSet)
    assert_type(branches, OwnedFairStochasticBranch)


def nominal_observation_surface(observation: AgentObservation) -> None:
    mapping: Mapping[str, Any] = observation
    assert_type(mapping, Mapping[str, Any])
    assert_type(observation.contract_schema, str)


def concrete_capability_assignments(
    policy: AgentEnvironment,
    controller: IsolatedSimulationEnv,
    fair_node: StochasticContinuation,
) -> None:
    policy_contract: PolicyEnvironment = policy
    controller_contract: EngineController = controller
    fair_node_contract: FairSearchNode = fair_node

    assert_type(policy_contract, PolicyEnvironment)
    assert_type(controller_contract, EngineController)
    assert_type(fair_node_contract, FairSearchNode)
