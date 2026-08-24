from __future__ import annotations

import json
import math
from copy import deepcopy
from dataclasses import dataclass, field
from types import TracebackType
from typing import TYPE_CHECKING, Any, Literal, Mapping, Protocol, Sequence

from .actions import validate_action, validate_step_stale_reason
from .battle_role import BattleRole, validate_battle_role
from .observation import AgentObservation, owned_agent_observation
from .opaque_identity import TeamRef, validate_team_ref

if TYPE_CHECKING:
    from .env import IsolatedSimulationEnv

ENGINE_STATE_HANDLE_SCHEMA = "soc-engine-state-handle/1"
ENGINE_STATE_RESTORE_SCHEMA = "soc-engine-state-restore/1"
ENGINE_STATE_RELEASE_SCHEMA = "soc-engine-state-release/1"
ENGINE_STATE_HASH_SCHEMA = "soc-engine-state-hash/2"
ENGINE_STATE_FORK_SCHEMA = "soc-engine-state-fork/1"
ENGINE_STATE_STEP_SCHEMA = "soc-engine-state-step/1"
SIMULATION_METRICS_SCHEMA = "soc-sim-metrics/1"
SANITIZED_TRANSITION_SCHEMA = "soc-sanitized-transition-outcome/3"
# Bridge/capability wire pin.  It is deliberately distinct from the Python-only
# nominal diagnostic contracts below.
EXACT_REPLAY_TRANSITION_SCHEMA = "soc-exact-replay-transition/1"
EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA = (
    "soc-exact-replay-diagnostic-observation/1"
)
EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA = (
    "soc-exact-replay-diagnostic-transition/1"
)
FAIR_STOCHASTIC_BRANCH_SCHEMA = "soc-fair-stochastic-branch/1"

FIXED_HIDDEN_RNG_EXACT_REPLAY = "fixed_hidden_rng_exact_replay"
FAIR_STOCHASTIC_MECHANISMS = frozenset(
    {"independent_continuation_samples"}
)
FAIR_STOCHASTIC_SAMPLING_MODES = frozenset(
    {"sealed_competitive", "controller_reproducible"}
)


class _EngineStateOwner(Protocol):
    def _release_engine_state(self, state: "EngineState") -> bool: ...

    def clone_state(self, state: "EngineState") -> "EngineState": ...

    def restore(self, state: "EngineState") -> AgentObservation: ...

    def fork(
        self, state: "EngineState", simulation_id: str | None = None
    ) -> "IsolatedSimulationEnv": ...


class EngineState:
    """Opaque, explicitly owned handle to complete isolated-engine state.

    The bridge owns the SoC serializer payload, Unity RNG cursor, and nonserialized
    Bacteria runtime snapshot.  This Python object deliberately carries none of
    those values and has no serialization helper.  It belongs to exactly one
    ``IsolatedSimulationEnv`` and must be released explicitly.
    """

    __slots__ = (
        "_owner",
        "_owner_token",
        "_state_id",
        "_state_hash",
        "_released",
        "__weakref__",
    )

    def __init__(
        self,
        *,
        _owner: _EngineStateOwner,
        _owner_token: object,
        _state_id: str,
        _state_hash: str,
    ) -> None:
        # Construction is intentionally an implementation detail of the owning
        # environment.  The owner token makes hand-crafted/cross-environment handles
        # fail locally before an RPC can address a bridge resource.
        self._owner = _owner
        self._owner_token = _owner_token
        self._state_id = _state_id
        self._state_hash = _state_hash
        self._released = False

    @property
    def schema(self) -> str:
        return ENGINE_STATE_HANDLE_SCHEMA

    @property
    def state_hash(self) -> str:
        """Hash of the complete hidden engine state; never policy-visible."""

        return self._state_hash

    @property
    def released(self) -> bool:
        return self._released

    def release(self) -> bool:
        """Release bridge storage.  A second call is an explicit no-op."""

        if self._released:
            return False
        return self._owner._release_engine_state(self)

    def clone(self) -> "EngineState":
        """Create an independently releasable logical handle to the same state."""

        return self._owner.clone_state(self)

    def fork(
        self, *, simulation_id: str | None = None
    ) -> "IsolatedSimulationEnv":
        """Create an independently owned server-only simulation from this state."""

        if self._released:
            raise RuntimeError("EngineState has already been released")
        return self._owner.fork(self, simulation_id=simulation_id)

    def restore(self) -> AgentObservation:
        """Restore through the owner and return only a sanitized observation."""

        return self._owner.restore(self)

    def __enter__(self) -> "EngineState":
        if self._released:
            raise RuntimeError("EngineState has already been released")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if not self.release():
            raise RuntimeError("owned EngineState disappeared before explicit release")

    def __repr__(self) -> str:
        # Do not print the bridge handle or complete-state hash into policy/training
        # logs merely because a debugger formats the object.
        status = "released" if self._released else "active"
        return f"EngineState(schema={ENGINE_STATE_HANDLE_SCHEMA!r}, status={status!r})"

    @property
    def _bridge_state_id(self) -> str:
        return self._state_id

    def _mark_released(self) -> None:
        self._released = True


_DIAGNOSTIC_OBSERVATION_CONSTRUCTION_TOKEN = object()
_DIAGNOSTIC_TRANSITION_CONSTRUCTION_TOKEN = object()


class DiagnosticObservation:
    """Opaque fixed-hidden-RNG observation for controller diagnostics only.

    This type deliberately implements neither :class:`Mapping` nor
    :class:`AgentObservation`.  Exact-replay futures therefore cannot be passed to
    a policy/value boundary through normal observation ownership or duck typing.
    A controller must call :meth:`export_diagnostic` explicitly to inspect a fresh
    JSON-compatible diagnostic mapping.
    """

    __slots__ = ("_observation",)

    def __init__(
        self,
        observation: AgentObservation,
        *,
        _construction_token: object | None = None,
    ) -> None:
        if (
            _construction_token
            is not _DIAGNOSTIC_OBSERVATION_CONSTRUCTION_TOKEN
        ):
            raise TypeError(
                "DiagnosticObservation instances are created by exact replay"
            )
        self._observation = owned_agent_observation(observation)

    @classmethod
    def _from_exact_replay(
        cls, observation: AgentObservation
    ) -> "DiagnosticObservation":
        return cls(
            observation,
            _construction_token=_DIAGNOSTIC_OBSERVATION_CONSTRUCTION_TOKEN,
        )

    @property
    def schema(self) -> str:
        return EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA

    @property
    def rng_semantics(self) -> str:
        return FIXED_HIDDEN_RNG_EXACT_REPLAY

    def export_diagnostic(self) -> dict[str, Any]:
        """Explicitly export an owned controller-inspection mapping.

        The semantic copy itself uses the diagnostic schema and retains fixed-RNG
        provenance plus ``policy_usable=false``.  The export therefore contains no
        nested ready-made ``AgentObservation`` that could be extracted and accepted
        by a policy ownership boundary.
        """

        exported = deepcopy(dict(self._observation))
        exported["schema"] = EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA
        exported["rng_semantics"] = FIXED_HIDDEN_RNG_EXACT_REPLAY
        exported["policy_usable"] = False
        return exported

    def _owned_copy(self) -> "DiagnosticObservation":
        return DiagnosticObservation._from_exact_replay(self._observation)

    def __repr__(self) -> str:
        return (
            "DiagnosticObservation("
            f"schema={EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA!r}, "
            "policy_usable=False)"
        )


@dataclass(frozen=True, slots=True)
class SanitizedTransitionOutcome:
    """Architecture-neutral transition data safe to keep beside policy input.

    Reward is the bridge's finite, unmodified scalar.  This contract does not define
    shaping, tensors, a value target, or a model architecture.  Engine handles,
    state hashes, raw serializer data, RNG data, and bridge diagnostics are absent.
    """

    observation: AgentObservation
    reward: float
    reward_perspective_team_ref: TeamRef
    reward_perspective_role: BattleRole
    terminated: bool
    truncated: bool
    accepted: bool
    stale_action: bool
    stale_reason: str | None = None
    schema: str = field(default=SANITIZED_TRANSITION_SCHEMA, init=False)

    def __post_init__(self) -> None:
        observation = owned_agent_observation(self.observation)
        if isinstance(self.reward, bool) or not isinstance(self.reward, (int, float)):
            raise TypeError("SanitizedTransitionOutcome.reward must be a real number")
        reward = float(self.reward)
        if not math.isfinite(reward):
            raise ValueError("SanitizedTransitionOutcome.reward must be finite")
        perspective_ref, perspective_role = _validated_reward_perspective(
            observation,
            self.reward_perspective_team_ref,
            self.reward_perspective_role,
            "SanitizedTransitionOutcome",
        )
        for name in ("terminated", "truncated", "accepted", "stale_action"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"SanitizedTransitionOutcome.{name} must be a boolean")
        if self.terminated and self.truncated:
            raise ValueError("a sanitized transition cannot terminate and truncate")
        if self.terminated != observation["result"]["terminal"]:
            raise ValueError(
                "SanitizedTransitionOutcome.terminated disagrees with its observation"
            )
        if self.accepted == self.stale_action:
            raise ValueError("accepted and stale_action must be opposites")
        if self.stale_reason is not None and (
            not isinstance(self.stale_reason, str) or not self.stale_reason.strip()
        ):
            raise ValueError("stale_reason must be a non-empty string or None")
        if self.stale_action != (self.stale_reason is not None):
            raise ValueError("stale_reason presence must agree with stale_action")
        if self.stale_reason is not None:
            validate_step_stale_reason(self.stale_reason)
        object.__setattr__(self, "observation", observation)
        object.__setattr__(self, "reward", reward)
        object.__setattr__(self, "reward_perspective_team_ref", perspective_ref)
        object.__setattr__(self, "reward_perspective_role", perspective_role)


class DiagnosticTransition:
    """Nominal fixed-hidden-RNG transition for controller diagnostics only.

    Outcome fields are not exposed as transition properties.  The only observation
    property is itself an opaque :class:`DiagnosticObservation`; inspecting reward,
    terminal state, acceptance, or semantic observation data requires the explicit
    :meth:`export_diagnostic` operation.
    """

    __slots__ = (
        "_observation",
        "_reward",
        "_reward_perspective_team_ref",
        "_reward_perspective_role",
        "_terminated",
        "_truncated",
        "_accepted",
        "_stale_action",
        "_stale_reason",
    )

    def __init__(
        self,
        *,
        observation: AgentObservation,
        reward: float,
        reward_perspective_team_ref: TeamRef,
        reward_perspective_role: BattleRole,
        terminated: bool,
        truncated: bool,
        accepted: bool,
        stale_action: bool,
        stale_reason: str | None,
        _construction_token: object | None = None,
    ) -> None:
        if _construction_token is not _DIAGNOSTIC_TRANSITION_CONSTRUCTION_TOKEN:
            raise TypeError(
                "DiagnosticTransition instances are created by exact replay"
            )
        owned_observation = owned_agent_observation(observation)
        if isinstance(reward, bool) or not isinstance(reward, (int, float)):
            raise TypeError("DiagnosticTransition.reward must be a real number")
        finite_reward = float(reward)
        if not math.isfinite(finite_reward):
            raise ValueError("DiagnosticTransition.reward must be finite")
        perspective_ref, perspective_role = _validated_reward_perspective(
            owned_observation,
            reward_perspective_team_ref,
            reward_perspective_role,
            "DiagnosticTransition",
        )
        flags = {
            "terminated": terminated,
            "truncated": truncated,
            "accepted": accepted,
            "stale_action": stale_action,
        }
        for name, value in flags.items():
            if type(value) is not bool:
                raise TypeError(f"DiagnosticTransition.{name} must be a boolean")
        if terminated and truncated:
            raise ValueError("a diagnostic transition cannot terminate and truncate")
        if terminated != owned_observation["result"]["terminal"]:
            raise ValueError(
                "DiagnosticTransition.terminated disagrees with its observation"
            )
        if accepted == stale_action:
            raise ValueError("accepted and stale_action must be opposites")
        if stale_reason is not None and (
            not isinstance(stale_reason, str) or not stale_reason.strip()
        ):
            raise ValueError("stale_reason must be a non-empty string or None")
        if stale_action != (stale_reason is not None):
            raise ValueError("stale_reason presence must agree with stale_action")
        if stale_reason is not None:
            validate_step_stale_reason(stale_reason)

        self._observation = DiagnosticObservation._from_exact_replay(
            owned_observation
        )
        self._reward = finite_reward
        self._reward_perspective_team_ref = perspective_ref
        self._reward_perspective_role = perspective_role
        self._terminated = terminated
        self._truncated = truncated
        self._accepted = accepted
        self._stale_action = stale_action
        self._stale_reason = stale_reason

    @classmethod
    def _from_exact_replay(
        cls,
        *,
        observation: AgentObservation,
        reward: float,
        reward_perspective_team_ref: TeamRef,
        reward_perspective_role: BattleRole,
        terminated: bool,
        truncated: bool,
        accepted: bool,
        stale_action: bool,
        stale_reason: str | None,
    ) -> "DiagnosticTransition":
        return cls(
            observation=observation,
            reward=reward,
            reward_perspective_team_ref=reward_perspective_team_ref,
            reward_perspective_role=reward_perspective_role,
            terminated=terminated,
            truncated=truncated,
            accepted=accepted,
            stale_action=stale_action,
            stale_reason=stale_reason,
            _construction_token=_DIAGNOSTIC_TRANSITION_CONSTRUCTION_TOKEN,
        )

    @property
    def schema(self) -> str:
        return EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA

    @property
    def rng_semantics(self) -> str:
        return FIXED_HIDDEN_RNG_EXACT_REPLAY

    @property
    def observation(self) -> DiagnosticObservation:
        return self._observation._owned_copy()

    def export_diagnostic(self) -> dict[str, Any]:
        """Explicitly export an owned controller-inspection envelope."""

        return {
            "schema": EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA,
            "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
            "policy_usable": False,
            "observation": self._observation.export_diagnostic(),
            "reward": self._reward,
            "reward_perspective_team_ref": self._reward_perspective_team_ref,
            "reward_perspective_role": self._reward_perspective_role,
            "terminated": self._terminated,
            "truncated": self._truncated,
            "accepted": self._accepted,
            "stale_action": self._stale_action,
            "stale_reason": self._stale_reason,
        }

    def __repr__(self) -> str:
        return (
            "DiagnosticTransition("
            f"schema={EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA!r}, "
            f"rng_semantics={FIXED_HIDDEN_RNG_EXACT_REPLAY!r}, "
            "policy_usable=False)"
        )


@dataclass(frozen=True, slots=True)
class FairStochasticOutcome:
    """One independently sampled, sanitized future outcome."""

    transition: SanitizedTransitionOutcome

    def __post_init__(self) -> None:
        if not isinstance(self.transition, SanitizedTransitionOutcome):
            raise TypeError("FairStochasticOutcome.transition must be sanitized")
        object.__setattr__(
            self, "transition", _owned_sanitized_transition(self.transition)
        )


@dataclass(frozen=True, slots=True)
class FairStochasticActionOutcomes:
    """Sanitized stochastic outcomes for one semantic action."""

    action: dict[str, Any]
    outcomes: tuple[FairStochasticOutcome, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.action, Mapping):
            raise TypeError("FairStochasticActionOutcomes.action must be an object")
        action = deepcopy(dict(self.action))
        validate_action(action)
        if not isinstance(self.outcomes, Sequence) or isinstance(
            self.outcomes, (str, bytes, bytearray)
        ):
            raise TypeError("FairStochasticActionOutcomes.outcomes must be a sequence")
        outcomes = tuple(self.outcomes)
        if not outcomes or any(
            not isinstance(outcome, FairStochasticOutcome) for outcome in outcomes
        ):
            raise ValueError("FairStochasticActionOutcomes requires typed outcomes")
        perspective_team_ref = validate_team_ref(action["team_ref"])
        if any(
            outcome.transition.reward_perspective_team_ref != perspective_team_ref
            for outcome in outcomes
        ):
            raise ValueError(
                "fair stochastic reward perspective must match the submitted action team"
            )
        perspective_roles = {
            outcome.transition.reward_perspective_role for outcome in outcomes
        }
        if len(perspective_roles) != 1:
            raise ValueError(
                "fair stochastic samples must agree on the semantic reward role"
            )
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "outcomes", outcomes)


FairStochasticMechanism = Literal["independent_continuation_samples"]
FairStochasticSamplingMode = Literal[
    "sealed_competitive", "controller_reproducible"
]


@dataclass(frozen=True, slots=True)
class FairStochasticBranchResult:
    """Handle-free result from a qualified non-clairvoyant branch backend.

    This public value deliberately contains no continuation/session handle, seed,
    state hash, probability for independent samples, or bridge diagnostic.  Owned
    continuations live in :mod:`soc_rl.stochastic` and cannot be passed to a
    policy/value callback as part of this object.
    """

    mechanism: FairStochasticMechanism
    branches: tuple[FairStochasticActionOutcomes, ...]
    live_hidden_rng_independent: bool
    real_game_qualified: bool
    sampling_mode: FairStochasticSamplingMode = "sealed_competitive"
    competitive_eligible: bool = True
    schema: str = field(default=FAIR_STOCHASTIC_BRANCH_SCHEMA, init=False)

    def __post_init__(self) -> None:
        if self.mechanism not in FAIR_STOCHASTIC_MECHANISMS:
            raise ValueError(f"unsupported fair stochastic mechanism: {self.mechanism!r}")
        if self.sampling_mode not in FAIR_STOCHASTIC_SAMPLING_MODES:
            raise ValueError(
                f"unsupported fair stochastic sampling mode: {self.sampling_mode!r}"
            )
        if not isinstance(self.branches, Sequence) or isinstance(
            self.branches, (str, bytes, bytearray)
        ):
            raise TypeError("FairStochasticBranchResult.branches must be a sequence")
        branches = tuple(self.branches)
        if not branches or any(
            not isinstance(branch, FairStochasticActionOutcomes) for branch in branches
        ):
            raise ValueError("FairStochasticBranchResult requires typed branches")
        if type(self.live_hidden_rng_independent) is not bool:
            raise TypeError("live_hidden_rng_independent must be a boolean")
        if self.live_hidden_rng_independent is not True:
            raise ValueError("a fair stochastic result must be independent of hidden live RNG")
        if type(self.real_game_qualified) is not bool:
            raise TypeError("real_game_qualified must be a boolean")
        if self.real_game_qualified is not True:
            raise ValueError("a fair stochastic result must be real-game qualified")
        if type(self.competitive_eligible) is not bool:
            raise TypeError("competitive_eligible must be a boolean")
        expected_competitive = self.sampling_mode == "sealed_competitive"
        if self.competitive_eligible is not expected_competitive:
            raise ValueError(
                "competitive_eligible must be true only for sealed_competitive"
            )

        seen_actions: set[str] = set()
        for branch in branches:
            action_identity = _fair_action_identity(branch.action)
            if action_identity in seen_actions:
                raise ValueError("fair stochastic branches must name unique actions")
            seen_actions.add(action_identity)
            if any(not outcome.transition.accepted for outcome in branch.outcomes):
                raise ValueError(
                    "fair stochastic results may contain only accepted transitions"
                )
            if any(outcome.transition.truncated for outcome in branch.outcomes):
                raise ValueError(
                    "fair stochastic results must fail closed instead of truncating"
                )
        object.__setattr__(self, "branches", branches)


def _fair_action_identity(action: Mapping[str, Any]) -> str:
    semantic = deepcopy(dict(action))
    semantic.pop("spell", None)
    semantic.pop("ability", None)
    return json.dumps(
        semantic,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _owned_sanitized_transition(
    outcome: SanitizedTransitionOutcome,
) -> SanitizedTransitionOutcome:
    return SanitizedTransitionOutcome(
        observation=outcome.observation,
        reward=outcome.reward,
        reward_perspective_team_ref=outcome.reward_perspective_team_ref,
        reward_perspective_role=outcome.reward_perspective_role,
        terminated=outcome.terminated,
        truncated=outcome.truncated,
        accepted=outcome.accepted,
        stale_action=outcome.stale_action,
        stale_reason=outcome.stale_reason,
    )


def _validated_reward_perspective(
    observation: AgentObservation,
    team_ref: object,
    role: object,
    owner: str,
) -> tuple[TeamRef, BattleRole]:
    """Bind one reward perspective to the observation's closed role bijection."""

    validated_ref = validate_team_ref(team_ref)
    validated_role = validate_battle_role(role)
    matches = [
        team
        for team in observation["teams"]
        if team["team_ref"] == validated_ref
    ]
    if len(matches) != 1:
        raise ValueError(
            f"{owner}.reward_perspective_team_ref must name exactly one observed team"
        )
    if matches[0]["role"] != validated_role:
        raise ValueError(
            f"{owner} reward perspective ref and semantic role disagree"
        )
    return validated_ref, validated_role
