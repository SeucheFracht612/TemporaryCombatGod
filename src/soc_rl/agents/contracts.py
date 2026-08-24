from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypeAlias, runtime_checkable

from ..actions import (
    SPELL_CHOICE_TYPE,
    validate_agent_stale_reason,
    validate_action,
    validate_action_set_incomplete_reason,
    validate_spell_choice,
)
from ..battle_role import BattleRole, BattleRoleBijection, validate_battle_role
from ..observation import AgentObservation, owned_agent_observation
from ..opaque_identity import (
    TeamRef,
    TroopRef,
    validate_team_ref,
    validate_troop_ref,
)

AGENT_EPISODE_SCHEMA = "soc-agent-episode/1"
AGENT_STEP_RESULT_SCHEMA = "soc-agent-step-result/1"
AGENT_TRANSITION_SCHEMA = "soc-agent-transition/1"
LEGAL_ACTION_SET_SCHEMA = "soc-agent-legal-actions/1"
LEGAL_TARGET_OPTIONS_SCHEMA = "soc-agent-legal-targets/1"
POLICY_ENVIRONMENT_SCHEMA = "soc-policy-environment/1"

LegalAction: TypeAlias = dict[str, Any]


@dataclass(frozen=True, slots=True)
class LegalActionSet:
    """Owned, policy-safe view of an authoritative action-set result.

    Race-control fields and the raw RPC payload deliberately do not exist on this
    type. The runner retains those privately while a decision is in flight and never
    calls an agent when ``complete`` is false.
    """

    actions: tuple[dict[str, Any], ...]
    spell_actions: tuple[dict[str, Any], ...]
    complete: bool = True
    incomplete_reasons: tuple[str, ...] = ()
    schema: str = LEGAL_ACTION_SET_SCHEMA

    def __post_init__(self) -> None:
        if self.schema != LEGAL_ACTION_SET_SCHEMA:
            raise ValueError(
                f"unsupported legal-action schema: {self.schema!r}; "
                f"expected {LEGAL_ACTION_SET_SCHEMA!r}"
            )
        concrete = _validated_sequence(self.actions, spell_choices=False)
        spells = _validated_sequence(self.spell_actions, spell_choices=True)
        _require_unique_contract_values(
            (*concrete, *spells), "LegalActionSet decisions"
        )
        if type(self.complete) is not bool:
            raise TypeError("LegalActionSet.complete must be a boolean")
        if not isinstance(self.incomplete_reasons, Sequence) or isinstance(
            self.incomplete_reasons, (str, bytes, bytearray)
        ):
            raise TypeError("LegalActionSet.incomplete_reasons must be a sequence")
        reasons = tuple(self.incomplete_reasons)
        if any(not isinstance(reason, str) or not reason.strip() for reason in reasons):
            raise TypeError(
                "LegalActionSet.incomplete_reasons must contain non-empty strings"
            )
        if reasons != tuple(sorted(set(reasons))):
            raise ValueError(
                "LegalActionSet.incomplete_reasons must be sorted and unique"
            )
        for reason in reasons:
            validate_action_set_incomplete_reason(reason, policy=True)
        if self.complete == bool(reasons):
            raise ValueError(
                "LegalActionSet completeness and incomplete_reasons disagree"
            )
        if not self.complete and (concrete or spells):
            raise ValueError(
                "an incomplete LegalActionSet must not expose candidate actions"
            )
        object.__setattr__(self, "actions", concrete)
        object.__setattr__(self, "spell_actions", spells)
        object.__setattr__(self, "incomplete_reasons", reasons)

    @property
    def decisions(self) -> tuple[dict[str, Any], ...]:
        """All authoritative top-level candidates, in bridge order."""

        return (*self.actions, *self.spell_actions)


@dataclass(frozen=True, slots=True)
class LegalTargetOptions:
    """Policy-safe next-target mask for one factorized spell stage."""

    spell_id: int
    target_count: int
    target_index: int
    selected_targets: tuple[dict[str, int], ...]
    options: tuple[dict[str, int], ...]
    complete: bool
    can_cast: bool
    schema: str = LEGAL_TARGET_OPTIONS_SCHEMA

    def __post_init__(self) -> None:
        if self.schema != LEGAL_TARGET_OPTIONS_SCHEMA:
            raise ValueError(
                f"unsupported legal-target schema: {self.schema!r}; "
                f"expected {LEGAL_TARGET_OPTIONS_SCHEMA!r}"
            )
        for field_name in ("spell_id", "target_count", "target_index"):
            value = getattr(self, field_name)
            if type(value) is not int:
                raise TypeError(f"LegalTargetOptions.{field_name} must be an integer")
        if self.target_count <= 0:
            raise ValueError("LegalTargetOptions.target_count must be positive")
        if self.target_index < 0 or self.target_index > self.target_count:
            raise ValueError(
                "LegalTargetOptions.target_index must be within the target range"
            )
        if type(self.complete) is not bool or type(self.can_cast) is not bool:
            raise TypeError("LegalTargetOptions completion flags must be booleans")

        selected = _validated_points(self.selected_targets, "selected_targets")
        options = _validated_points(self.options, "options")
        _require_unique_contract_values(options, "LegalTargetOptions.options")
        if self.target_index != len(selected):
            raise ValueError(
                "LegalTargetOptions.target_index must match selected_targets"
            )
        if self.complete != (self.target_index == self.target_count):
            raise ValueError(
                "LegalTargetOptions.complete disagrees with target progress"
            )
        if self.can_cast and not self.complete:
            raise ValueError("LegalTargetOptions.can_cast requires complete targets")
        object.__setattr__(self, "selected_targets", selected)
        object.__setattr__(self, "options", options)


@runtime_checkable
class DecisionAgent(Protocol):
    """Top-level policy over a validated observation and authoritative mask."""

    def select_action(
        self,
        observation: AgentObservation,
        legal_actions: LegalActionSet,
    ) -> Mapping[str, Any]: ...


@runtime_checkable
class TargetSelector(Protocol):
    """Policy for exactly one stage of a factorized spell decision."""

    def select_target(
        self,
        observation: AgentObservation,
        spell_choice: Mapping[str, Any],
        target_options: LegalTargetOptions,
    ) -> Mapping[str, Any]: ...


@dataclass(frozen=True, slots=True)
class TargetSelectionRecord:
    target_options: LegalTargetOptions
    selected_target: dict[str, int]

    def __post_init__(self) -> None:
        if not isinstance(self.target_options, LegalTargetOptions):
            raise TypeError("target_options must be LegalTargetOptions")
        target_options = LegalTargetOptions(
            spell_id=self.target_options.spell_id,
            target_count=self.target_options.target_count,
            target_index=self.target_options.target_index,
            selected_targets=self.target_options.selected_targets,
            options=self.target_options.options,
            complete=self.target_options.complete,
            can_cast=self.target_options.can_cast,
        )
        selected = _validated_point(self.selected_target, "selected_target")
        if selected not in target_options.options:
            raise ValueError("selected_target is not in the authoritative target options")
        object.__setattr__(self, "target_options", target_options)
        object.__setattr__(self, "selected_target", selected)


@dataclass(frozen=True, slots=True)
class TransitionRecord:
    """One accepted bridge step with its unmodified bridge reward."""

    index: int
    role: BattleRole
    team_ref: TeamRef
    troop_ref: TroopRef
    reward_perspective_role: BattleRole
    observation: AgentObservation
    legal_actions: LegalActionSet
    decision: dict[str, Any]
    action: dict[str, Any]
    target_selections: tuple[TargetSelectionRecord, ...]
    reward: float
    next_observation: AgentObservation
    terminated: bool
    truncated: bool
    schema: str = field(default=AGENT_TRANSITION_SCHEMA, init=False)

    def __post_init__(self) -> None:
        if type(self.index) is not int:
            raise TypeError("TransitionRecord.index must be an integer")
        if self.index < 0:
            raise ValueError("TransitionRecord.index must be nonnegative")
        role = validate_battle_role(self.role)
        team_ref = validate_team_ref(self.team_ref)
        troop_ref = validate_troop_ref(self.troop_ref)
        reward_perspective_role = validate_battle_role(
            self.reward_perspective_role
        )
        if reward_perspective_role != role:
            raise ValueError(
                "TransitionRecord.reward_perspective_role must equal role"
            )
        if self.schema != AGENT_TRANSITION_SCHEMA:
            raise ValueError("unsupported TransitionRecord schema")
        if not isinstance(self.legal_actions, LegalActionSet):
            raise TypeError("TransitionRecord.legal_actions must be LegalActionSet")
        legal_actions = LegalActionSet(
            actions=self.legal_actions.actions,
            spell_actions=self.legal_actions.spell_actions,
            complete=self.legal_actions.complete,
            incomplete_reasons=self.legal_actions.incomplete_reasons,
        )
        if not legal_actions.complete:
            raise ValueError("TransitionRecord requires a complete LegalActionSet")

        observation = owned_agent_observation(self.observation)
        next_observation = owned_agent_observation(self.next_observation)
        if observation["result"]["terminal"]:
            raise ValueError("TransitionRecord cannot start from a terminal observation")
        roles = _observation_role_bijection(observation)
        if _observation_role_bijection(next_observation) != roles:
            raise ValueError(
                "TransitionRecord observations must preserve one battle-role bijection"
            )
        if roles.team_ref_for_role(role) != team_ref:
            raise ValueError("TransitionRecord role disagrees with team_ref")
        if observation["turn"]["active_team_ref"] != team_ref:
            raise ValueError("TransitionRecord.team_ref disagrees with its observation")
        if observation["turn"]["active_troop_ref"] != troop_ref:
            raise ValueError("TransitionRecord.troop_ref disagrees with its observation")
        decision = _validated_decision(self.decision)
        action = deepcopy(dict(self.action))
        validate_action(action)
        _validate_policy_decision_fields(action)
        typed_selections = _typed_tuple(
            self.target_selections,
            TargetSelectionRecord,
            "TransitionRecord.target_selections",
        )
        selections = tuple(
            TargetSelectionRecord(
                target_options=selection.target_options,
                selected_target=selection.selected_target,
            )
            for selection in typed_selections
        )
        if not any(
            _exact_contract_value(decision, candidate)
            for candidate in legal_actions.decisions
        ):
            raise ValueError(
                "TransitionRecord.decision is not an exact member of legal_actions"
            )
        if decision.get("team_ref") != team_ref:
            raise ValueError("TransitionRecord.team_ref disagrees with its decision")
        if "troop_ref" in decision and decision.get("troop_ref") != troop_ref:
            raise ValueError("TransitionRecord.troop_ref disagrees with its decision")
        active_troop = _troop_for_ref(observation, troop_ref)
        if "commander_ref" in decision and (
            decision.get("commander_ref") != active_troop.get("commander_ref")
        ):
            raise ValueError(
                "TransitionRecord.commander_ref disagrees with its active troop"
            )
        if decision["type"] == SPELL_CHOICE_TYPE:
            _validate_factorized_transition(decision, action, selections)
        else:
            if selections:
                raise ValueError(
                    "a concrete TransitionRecord decision cannot have target selections"
                )
            if not _exact_contract_value(decision, action):
                raise ValueError(
                    "a concrete TransitionRecord action must equal its decision"
                )
        if isinstance(self.reward, bool) or not isinstance(self.reward, (int, float)):
            raise TypeError("TransitionRecord.reward must be a real number")
        reward = float(self.reward)
        if not math.isfinite(reward):
            raise ValueError("TransitionRecord.reward must be finite")
        if type(self.terminated) is not bool or type(self.truncated) is not bool:
            raise TypeError("TransitionRecord terminal flags must be booleans")
        if self.terminated and self.truncated:
            raise ValueError("a transition cannot be both terminated and truncated")
        if self.terminated != next_observation["result"]["terminal"]:
            raise ValueError(
                "TransitionRecord.terminated disagrees with next_observation"
            )

        object.__setattr__(self, "observation", observation)
        object.__setattr__(self, "legal_actions", legal_actions)
        object.__setattr__(self, "next_observation", next_observation)
        object.__setattr__(self, "decision", decision)
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "target_selections", selections)
        object.__setattr__(self, "reward", reward)
        object.__setattr__(self, "role", role)
        object.__setattr__(self, "team_ref", team_ref)
        object.__setattr__(self, "troop_ref", troop_ref)
        object.__setattr__(
            self, "reward_perspective_role", reward_perspective_role
        )


@dataclass(frozen=True, slots=True)
class StaleAttemptRecord:
    """Expected live-state race which did not become an accepted transition."""

    index: int
    phase: Literal["decision_point", "spell_target_options", "step"]
    role: BattleRole
    team_ref: TeamRef
    reason: str
    observation: AgentObservation
    reward: float | None = None

    def __post_init__(self) -> None:
        if type(self.index) is not int or self.index < 0:
            raise ValueError("StaleAttemptRecord.index must be a nonnegative integer")
        if self.phase not in {"decision_point", "spell_target_options", "step"}:
            raise ValueError("unsupported stale-attempt phase")
        role = validate_battle_role(self.role)
        team_ref = validate_team_ref(self.team_ref)
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("StaleAttemptRecord.reason must be non-empty")
        validate_agent_stale_reason(self.reason)
        observation = owned_agent_observation(self.observation)
        if _observation_role_bijection(observation).team_ref_for_role(role) != team_ref:
            raise ValueError("StaleAttemptRecord role disagrees with team_ref")
        reward = self.reward
        if reward is not None:
            if isinstance(reward, bool) or not isinstance(reward, (int, float)):
                raise TypeError("StaleAttemptRecord.reward must be a real number or None")
            reward = float(reward)
            if not math.isfinite(reward):
                raise ValueError("StaleAttemptRecord.reward must be finite")
        object.__setattr__(self, "observation", observation)
        object.__setattr__(self, "reward", reward)
        object.__setattr__(self, "role", role)
        object.__setattr__(self, "team_ref", team_ref)


AgentStepStatus: TypeAlias = Literal[
    "accepted",
    "terminated",
    "stale",
    "incomplete_action_set",
    "incomplete_spell_targets",
    "no_legal_spell_target",
    "unassigned_target_selector",
]

_AGENT_STEP_STATUSES = {
    "accepted",
    "terminated",
    "stale",
    "incomplete_action_set",
    "incomplete_spell_targets",
    "no_legal_spell_target",
    "unassigned_target_selector",
}


@dataclass(frozen=True, slots=True)
class AgentStepResult:
    """Safe one-step facade result; expected races are data, not exceptions."""

    status: AgentStepStatus
    observation: AgentObservation
    transition: TransitionRecord | None = None
    stale_attempt: StaleAttemptRecord | None = None
    detail: str | None = None
    reward_perspective_role: BattleRole | None = None
    terminated: bool = field(init=False)
    truncated: bool = field(init=False)
    schema: str = field(default=AGENT_STEP_RESULT_SCHEMA, init=False)

    def __post_init__(self) -> None:
        if self.status not in _AGENT_STEP_STATUSES:
            raise ValueError(f"unsupported agent step status: {self.status!r}")
        if self.schema != AGENT_STEP_RESULT_SCHEMA:
            raise ValueError("unsupported AgentStepResult schema")
        observation = owned_agent_observation(self.observation)
        if self.detail is not None and (
            not isinstance(self.detail, str) or not self.detail.strip()
        ):
            raise ValueError("AgentStepResult.detail must be non-empty or None")
        perspective = self.reward_perspective_role
        if perspective is not None:
            perspective = validate_battle_role(perspective)
        if self.status == "accepted":
            if not isinstance(self.transition, TransitionRecord):
                raise ValueError("accepted AgentStepResult requires a transition")
            transition = _owned_transition_record(self.transition)
            if self.stale_attempt is not None:
                raise ValueError("accepted AgentStepResult cannot contain a stale attempt")
            if transition.next_observation != observation:
                raise ValueError(
                    "accepted AgentStepResult observation must equal "
                    "transition.next_observation"
                )
            if perspective != transition.reward_perspective_role:
                raise ValueError(
                    "accepted AgentStepResult reward perspective must equal its transition"
                )
            object.__setattr__(self, "transition", transition)
        elif self.status == "terminated":
            if not observation["result"]["terminal"]:
                raise ValueError(
                    "terminated AgentStepResult requires a terminal observation"
                )
            if self.transition is not None or self.stale_attempt is not None:
                raise ValueError(
                    "terminated AgentStepResult cannot contain transition records"
                )
            if self.detail != "battle_terminal":
                raise ValueError(
                    "terminated AgentStepResult.detail must be 'battle_terminal'"
                )
            if perspective is not None:
                raise ValueError(
                    "terminated AgentStepResult cannot declare a reward perspective"
                )
        elif self.status == "stale":
            if not isinstance(self.stale_attempt, StaleAttemptRecord):
                raise ValueError("stale AgentStepResult requires a stale attempt")
            stale_attempt = _owned_stale_attempt_record(self.stale_attempt)
            if self.transition is not None:
                raise ValueError("stale AgentStepResult cannot contain a transition")
            if stale_attempt.observation != observation:
                raise ValueError(
                    "stale AgentStepResult observation must equal stale-attempt observation"
                )
            if self.detail != stale_attempt.reason:
                raise ValueError(
                    "stale AgentStepResult.detail must equal its closed stale reason"
                )
            expected_perspective = (
                stale_attempt.role
                if stale_attempt.reward is not None
                else None
            )
            if perspective != expected_perspective:
                raise ValueError(
                    "stale AgentStepResult reward perspective disagrees with its stale attempt"
                )
            object.__setattr__(self, "stale_attempt", stale_attempt)
        elif self.transition is not None or self.stale_attempt is not None:
            raise ValueError("failed AgentStepResult cannot contain transition records")
        elif perspective is not None:
            raise ValueError(
                "non-transition AgentStepResult cannot declare a reward perspective"
            )
        terminated = bool(observation["result"]["terminal"])
        if terminated and self.status not in {"accepted", "stale", "terminated"}:
            raise ValueError(
                "terminal AgentStepResult observation requires an accepted, stale, "
                "or terminated status"
            )
        truncated = bool(
            self.transition.truncated if self.transition is not None else False
        )
        object.__setattr__(self, "observation", observation)
        object.__setattr__(self, "reward_perspective_role", perspective)
        object.__setattr__(self, "terminated", terminated)
        object.__setattr__(self, "truncated", truncated)

    @property
    def accepted(self) -> bool:
        return self.status == "accepted"


EpisodeStopReason: TypeAlias = Literal[
    "terminated",
    "truncated",
    "step_limit",
    "stale_limit",
    "incomplete_action_set",
    "incomplete_spell_targets",
    "no_legal_decision",
    "no_legal_spell_target",
    "unassigned_agent",
    "unassigned_target_selector",
]

_STOP_REASONS = {
    "terminated",
    "truncated",
    "step_limit",
    "stale_limit",
    "incomplete_action_set",
    "incomplete_spell_targets",
    "no_legal_decision",
    "no_legal_spell_target",
    "unassigned_agent",
    "unassigned_target_selector",
}


@dataclass(frozen=True, slots=True)
class EpisodeRecord:
    transitions: tuple[TransitionRecord, ...]
    stale_attempts: tuple[StaleAttemptRecord, ...]
    final_observation: AgentObservation
    stop_reason: EpisodeStopReason
    stop_detail: str | None
    step_limit: int
    stale_limit: int
    schema: str = field(default=AGENT_EPISODE_SCHEMA, init=False)

    def __post_init__(self) -> None:
        typed_transitions = _typed_tuple(
            self.transitions, TransitionRecord, "EpisodeRecord.transitions"
        )
        transitions = tuple(
            _owned_transition_record(transition)
            for transition in typed_transitions
        )
        typed_stale_attempts = _typed_tuple(
            self.stale_attempts, StaleAttemptRecord, "EpisodeRecord.stale_attempts"
        )
        stale_attempts = tuple(
            _owned_stale_attempt_record(attempt)
            for attempt in typed_stale_attempts
        )
        final_observation = owned_agent_observation(self.final_observation)
        episode_roles = _observation_role_bijection(final_observation)
        lineage_observations = [
            *(record.observation for record in transitions),
            *(record.next_observation for record in transitions),
            *(record.observation for record in stale_attempts),
        ]
        if any(
            _observation_role_bijection(observation) != episode_roles
            for observation in lineage_observations
        ):
            raise ValueError(
                "EpisodeRecord observations must preserve one battle-role bijection"
            )
        if self.stop_reason not in _STOP_REASONS:
            raise ValueError(f"unsupported episode stop reason: {self.stop_reason!r}")
        if self.stop_detail is not None and (
            not isinstance(self.stop_detail, str) or not self.stop_detail.strip()
        ):
            raise ValueError("EpisodeRecord.stop_detail must be non-empty or None")
        _validate_limits(self.step_limit, self.stale_limit)
        if len(transitions) > self.step_limit:
            raise ValueError("episode has more transitions than its step limit")
        if tuple(record.index for record in transitions) != tuple(
            range(len(transitions))
        ):
            raise ValueError("EpisodeRecord transition indices must be contiguous")
        if tuple(record.index for record in stale_attempts) != tuple(
            range(len(stale_attempts))
        ):
            raise ValueError("EpisodeRecord stale-attempt indices must be contiguous")
        final_terminal = final_observation["result"]["terminal"]
        if (self.stop_reason == "terminated") != final_terminal:
            raise ValueError(
                "EpisodeRecord terminated stop reason disagrees with final_observation"
            )
        if self.stop_reason == "truncated" and (
            not transitions or not transitions[-1].truncated
        ):
            raise ValueError("truncated EpisodeRecord requires a truncated transition")
        if self.stop_reason == "step_limit" and len(transitions) != self.step_limit:
            raise ValueError("step-limit EpisodeRecord must reach its transition limit")
        if self.stop_reason == "stale_limit" and len(stale_attempts) <= self.stale_limit:
            raise ValueError("stale-limit EpisodeRecord must exceed its retry limit")
        object.__setattr__(self, "transitions", transitions)
        object.__setattr__(self, "stale_attempts", stale_attempts)
        object.__setattr__(self, "final_observation", final_observation)

    @property
    def terminated(self) -> bool:
        return self.stop_reason == "terminated"

    @property
    def truncated(self) -> bool:
        return self.stop_reason == "truncated"

    @property
    def rewards(self) -> tuple[float, ...]:
        """Raw, unshaped bridge rewards for accepted transitions."""

        return tuple(transition.reward for transition in self.transitions)


def _validate_limits(step_limit: int, stale_limit: int) -> None:
    if type(step_limit) is not int:
        raise TypeError("step_limit must be an integer")
    if step_limit <= 0:
        raise ValueError("step_limit must be positive")
    if type(stale_limit) is not int:
        raise TypeError("stale_limit must be an integer")
    if stale_limit < 0:
        raise ValueError("stale_limit must be nonnegative")


def _observation_role_bijection(
    observation: Mapping[str, Any],
) -> BattleRoleBijection:
    battle = observation.get("battle")
    if not isinstance(battle, Mapping):
        raise TypeError("agent observation battle must be an object")
    return BattleRoleBijection(
        attacker_team_ref=validate_team_ref(battle.get("attacking_team_ref")),
        defender_team_ref=validate_team_ref(battle.get("defending_team_ref")),
    )


def _troop_for_ref(
    observation: Mapping[str, Any], troop_ref: TroopRef
) -> Mapping[str, Any]:
    troops = observation.get("troops")
    if not isinstance(troops, list):
        raise TypeError("agent observation troops must be a list")
    for troop in troops:
        if isinstance(troop, Mapping) and troop.get("troop_ref") == troop_ref:
            return troop
    raise ValueError("TransitionRecord troop_ref is absent from its observation")


def _validated_sequence(
    values: Sequence[Mapping[str, Any]], *, spell_choices: bool
) -> tuple[dict[str, Any], ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise TypeError("legal decisions must be a sequence")
    result: list[dict[str, Any]] = []
    for index, value in enumerate(values):
        if not isinstance(value, Mapping):
            raise TypeError(f"legal decisions[{index}] must be an object")
        owned = deepcopy(dict(value))
        if spell_choices:
            validate_spell_choice(owned)
        else:
            if owned.get("type") == SPELL_CHOICE_TYPE:
                raise ValueError("factorized spell choices belong in spell_actions")
            validate_action(owned)
        _validate_policy_decision_fields(owned)
        result.append(owned)
    return tuple(result)


def _validated_decision(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("decision must be an object")
    result = deepcopy(dict(value))
    if result.get("type") == SPELL_CHOICE_TYPE:
        validate_spell_choice(result)
    else:
        validate_action(result)
    _validate_policy_decision_fields(result)
    return result


def _validated_points(
    values: Sequence[Mapping[str, Any]], path: str
) -> tuple[dict[str, int], ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise TypeError(f"LegalTargetOptions.{path} must be a sequence")
    return tuple(
        _validated_point(value, f"LegalTargetOptions.{path}[{index}]")
        for index, value in enumerate(values)
    )


def _validated_point(value: Mapping[str, Any], path: str) -> dict[str, int]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    if set(value) != {"x", "y"}:
        raise ValueError(f"{path} must contain exactly x and y")
    if type(value["x"]) is not int or type(value["y"]) is not int:
        raise TypeError(f"{path}.x and .y must be integers")
    return {"x": value["x"], "y": value["y"]}


_DECISION_FIELDS = {
    "move": {"type", "troop_ref", "team_ref", "to"},
    "attack": {"type", "troop_ref", "team_ref", "target"},
    "wait": {"type", "troop_ref", "team_ref"},
    "end_turn": {"type", "troop_ref", "team_ref"},
    "cast_spell": {
        "type",
        "team_ref",
        "commander_ref",
        "spell_id",
        "spell",
        "targets",
    },
    "use_troop_ability": {
        "type",
        "troop_ref",
        "team_ref",
        "ability_id",
        "ability",
        "target",
    },
    SPELL_CHOICE_TYPE: {
        "type",
        "team_ref",
        "commander_ref",
        "spell_id",
        "spell",
        "targeting",
    },
}
_TARGETING_FIELDS = {
    "mode",
    "target_count",
    "target_type",
    "effect_type",
    "initial_option_count",
}


def _validate_policy_decision_fields(decision: dict[str, Any]) -> None:
    action_type = decision["type"]
    allowed = _DECISION_FIELDS[action_type]
    unknown = sorted(set(decision) - allowed)
    if unknown:
        raise ValueError(
            f"policy legal action {action_type!r} contains unknown fields: {unknown}"
        )
    for name in ("spell", "ability"):
        if name in decision and decision[name] is not None and (
            not isinstance(decision[name], str) or not decision[name].strip()
        ):
            raise ValueError(f"policy legal action {name} must be non-empty or null")

    point_fields: list[tuple[str, Any]] = []
    if action_type == "move":
        point_fields.append(("to", decision["to"]))
    elif action_type in {"attack", "use_troop_ability"}:
        target = decision.get("target")
        if target is not None:
            point_fields.append(("target", target))
    elif action_type == "cast_spell":
        point_fields.extend(
            (f"targets[{index}]", point)
            for index, point in enumerate(decision["targets"])
        )
    elif action_type == SPELL_CHOICE_TYPE:
        targeting = decision["targeting"]
        if set(targeting) != _TARGETING_FIELDS:
            raise ValueError(
                "policy spell targeting fields must exactly match the closed "
                "factorized contract"
            )
    for path, point in point_fields:
        _validated_point(point, f"policy legal action.{path}")


def _validate_factorized_transition(
    decision: dict[str, Any],
    action: dict[str, Any],
    selections: tuple[TargetSelectionRecord, ...],
) -> None:
    if action.get("type") != "cast_spell":
        raise ValueError("a factorized decision must execute as cast_spell")
    for field in ("team_ref", "commander_ref", "spell_id", "spell"):
        if not _exact_contract_value(action.get(field), decision.get(field)):
            raise ValueError(f"factorized transition {field} changed during resolution")
    target_count = decision["targeting"]["target_count"]
    if len(selections) != target_count:
        raise ValueError("factorized transition target selection count disagrees")
    selected: list[dict[str, int]] = []
    for index, selection in enumerate(selections):
        options = selection.target_options
        if options.target_index != index or not _exact_contract_value(
            list(options.selected_targets), selected
        ):
            raise ValueError("factorized transition target-selection prefix disagrees")
        selected.append(selection.selected_target)
    if not _exact_contract_value(action.get("targets"), selected):
        raise ValueError("factorized transition action targets disagree with selections")


def _exact_contract_value(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _exact_contract_value(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _exact_contract_value(a, b) for a, b in zip(left, right, strict=True)
        )
    return bool(left == right)


def _require_unique_contract_values(values: Sequence[Any], path: str) -> None:
    for index, value in enumerate(values):
        if any(
            _exact_contract_value(value, previous) for previous in values[:index]
        ):
            raise ValueError(f"{path} must be exact-structurally unique")


def _typed_tuple(values: Any, expected_type: type, path: str) -> tuple[Any, ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise TypeError(f"{path} must be a sequence")
    result = tuple(values)
    if any(not isinstance(value, expected_type) for value in result):
        raise TypeError(f"{path} contains the wrong record type")
    return result


def _owned_transition_record(record: TransitionRecord) -> TransitionRecord:
    return TransitionRecord(
        index=record.index,
        role=record.role,
        team_ref=record.team_ref,
        troop_ref=record.troop_ref,
        reward_perspective_role=record.reward_perspective_role,
        observation=record.observation,
        legal_actions=record.legal_actions,
        decision=record.decision,
        action=record.action,
        target_selections=record.target_selections,
        reward=record.reward,
        next_observation=record.next_observation,
        terminated=record.terminated,
        truncated=record.truncated,
    )


def _owned_stale_attempt_record(record: StaleAttemptRecord) -> StaleAttemptRecord:
    return StaleAttemptRecord(
        index=record.index,
        phase=record.phase,
        role=record.role,
        team_ref=record.team_ref,
        reason=record.reason,
        observation=record.observation,
        reward=record.reward,
    )
