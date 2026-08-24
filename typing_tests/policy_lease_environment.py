"""Compile-only checks for the nominal lease-bound environment cutover."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, assert_type

from soc_rl.agents.contracts import AgentStepResult, LegalActionSet, TargetSelector
from soc_rl.agents.runner import AgentEnvironment
from soc_rl.battle_role import BattleRole
from soc_rl.env import LiveBattleEnv
from soc_rl.observation import AgentObservation
from soc_rl.opaque_identity import CommanderRef, TeamRef, TroopRef
from soc_rl.protocol import BattleActionSet, SpellTargetOptions, StepResult


def low_level_policy_transport(
    environment: LiveBattleEnv,
    action: dict[str, Any],
    spell_choice: dict[str, Any],
) -> None:
    observation = environment.observe()
    action_set = environment.action_set()
    target_options = environment.spell_target_options(spell_choice)
    transition = environment.step(action)

    assert_type(observation, AgentObservation)
    assert_type(action_set, BattleActionSet)
    assert_type(action_set.team_ref, TeamRef | None)
    assert_type(action_set.troop_ref, TroopRef | None)
    assert_type(action_set.commander_ref, CommanderRef | None)
    assert_type(target_options, SpellTargetOptions)
    assert_type(transition, StepResult)
    assert_type(transition.observation, AgentObservation)
    assert_type(transition.reward_perspective_team_ref, TeamRef)
    assert_type(transition.reward_perspective_role, BattleRole)


def nominal_agent_facade(
    environment: LiveBattleEnv,
    selectors: Mapping[BattleRole, TargetSelector],
    action: Mapping[str, Any],
) -> None:
    facade = AgentEnvironment(environment, target_selectors=selectors)
    observation = facade.observe()
    legal_actions = facade.legal_actions()
    result = facade.step(action)

    assert_type(observation, AgentObservation)
    assert_type(legal_actions, LegalActionSet)
    assert_type(result, AgentStepResult)
    assert_type(result.reward_perspective_role, BattleRole | None)

