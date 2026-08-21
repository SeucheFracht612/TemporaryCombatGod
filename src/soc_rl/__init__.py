"""Public Python API for the SoC-CombatGod research platform."""

from .actions import (
    ACTION_SCHEMA,
    ACTION_TYPES,
    SPELL_TARGET_SCHEMA,
    validate_action,
    validate_action_set,
    validate_spell_choice,
    validate_spell_target_options,
)
from .client import BridgeClient
from .env import AttachedSimulationEnv, BattleEnv, IsolatedSimulationEnv, LiveBattleEnv, SimulationBattleEnv
from .observation import OBSERVATION_SCHEMA, policy_view, state_hash, validate_observation
from .qualification import SimulationQualificationConfig, SimulationQualifier
from .protocol import (
    BattleActionSet,
    BattleSnapshot,
    BattleStatus,
    BranchDeterminismResult,
    BranchOutcome,
    SpellResolutionResult,
    SpellTargetOptions,
    StaleActionError,
    StepResult,
)

__all__ = [
    "AttachedSimulationEnv",
    "IsolatedSimulationEnv",
    "BattleActionSet",
    "BattleEnv",
    "BattleSnapshot",
    "BattleStatus",
    "BranchDeterminismResult",
    "BranchOutcome",
    "BridgeClient",
    "LiveBattleEnv",
    "SimulationBattleEnv",
    "SimulationQualificationConfig",
    "SimulationQualifier",
    "SpellResolutionResult",
    "SpellTargetOptions",
    "StaleActionError",
    "OBSERVATION_SCHEMA",
    "ACTION_SCHEMA",
    "SPELL_TARGET_SCHEMA",
    "StepResult",
    "policy_view",
    "state_hash",
    "validate_observation",
    "validate_action",
    "validate_action_set",
    "validate_spell_choice",
    "validate_spell_target_options",
]
