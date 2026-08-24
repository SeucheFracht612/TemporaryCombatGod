"""Compile-only checks for opaque-ref policy records and role perspectives."""

from __future__ import annotations

from typing import assert_type

from soc_rl.agents.contracts import LegalActionSet, TransitionRecord
from soc_rl.battle_role import BattleRole
from soc_rl.observation import AgentObservation
from soc_rl.opaque_identity import TeamRef, TroopRef


def opaque_transition_surface(
    observation: AgentObservation,
    legal_actions: LegalActionSet,
    team_ref: TeamRef,
    troop_ref: TroopRef,
    role: BattleRole,
) -> None:
    action = {
        "type": "wait",
        "team_ref": team_ref,
        "troop_ref": troop_ref,
    }
    transition = TransitionRecord(
        index=0,
        role=role,
        team_ref=team_ref,
        troop_ref=troop_ref,
        reward_perspective_role=role,
        observation=observation,
        legal_actions=legal_actions,
        decision=action,
        action=action,
        target_selections=(),
        reward=0.0,
        next_observation=observation,
        terminated=False,
        truncated=False,
    )

    assert_type(transition.team_ref, TeamRef)
    assert_type(transition.troop_ref, TroopRef)
    assert_type(transition.role, BattleRole)
    assert_type(transition.reward_perspective_role, BattleRole)

