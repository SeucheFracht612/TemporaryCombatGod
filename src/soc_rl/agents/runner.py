from __future__ import annotations

import math
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol

from .._agent_boundary import (
    _agent_error_boundary,
    _invoke_agent_callback,
    _policy_environment_error_boundary,
)
from ..actions import (
    SPELL_CHOICE_TYPE,
    validate_action,
    validate_spell_stale_reason,
    validate_spell_target_options,
    validate_step_stale_reason,
)
from ..battle_role import BattleRole, BattleRoleBijection, validate_battle_role
from ..observation import (
    AgentObservation,
    IncompleteAgentObservationError,
    owned_agent_observation,
)
from ..opaque_identity import TeamRef, TroopRef, validate_team_ref, validate_troop_ref
from ..protocol import (
    BattleActionSet,
    DecisionPointStaleError,
    SpellTargetOptions,
    StepResult,
)
from ._selection import (
    validate_decision_point,
    validated_decisions,
)
from .contracts import (
    AgentStepResult,
    DecisionAgent,
    EpisodeRecord,
    EpisodeStopReason,
    LegalActionSet,
    LegalTargetOptions,
    POLICY_ENVIRONMENT_SCHEMA,
    StaleAttemptRecord,
    TargetSelectionRecord,
    TargetSelector,
    TransitionRecord,
    _validate_limits,
)


class _EpisodeEnvironment(Protocol):
    def observe(self) -> AgentObservation: ...

    def action_set(self) -> BattleActionSet: ...

    def spell_target_options(
        self,
        spell_choice: dict[str, Any],
        selected_targets: list[dict[str, int]] | None = None,
    ) -> SpellTargetOptions: ...

    def step(
        self,
        action: dict[str, Any],
    ) -> StepResult: ...


@dataclass(frozen=True, slots=True)
class _Resolution:
    status: str
    action: dict[str, Any] | None = None
    selections: tuple[TargetSelectionRecord, ...] = ()
    detail: str | None = None


class EpisodeRunner:
    """Architecture-neutral episode orchestration over public bridge contracts.

    The environment's race-control data remains private to this object.  Decision
    agents receive only ``AgentObservation`` and ``LegalActionSet``; target selectors
    receive the same observation and one sanitized next-target mask.  The runner does
    not define tensors, rewards, networking, self-play, or a search algorithm.
    """

    def __init__(
        self,
        environment: _EpisodeEnvironment,
        *,
        agents: Mapping[BattleRole, DecisionAgent],
        target_selectors: Mapping[BattleRole, TargetSelector],
        step_limit: int,
        stale_limit: int,
    ) -> None:
        _validate_limits(step_limit, stale_limit)
        self._validate_environment(environment)
        self._environment = environment
        self._agents = _validated_role_mapping(
            agents, method="select_action", label="agents", require_nonempty=True
        )
        self._target_selectors = _validated_role_mapping(
            target_selectors,
            method="select_target",
            label="target_selectors",
            require_nonempty=False,
        )
        self._step_limit = step_limit
        self._stale_limit = stale_limit

    @_agent_error_boundary
    def run(self) -> EpisodeRecord:
        transitions: list[TransitionRecord] = []
        stale_attempts: list[StaleAttemptRecord] = []

        wire_observation = self._environment.observe()
        semantic = owned_agent_observation(wire_observation)
        if semantic["result"]["terminal"]:
            return self._record(
                transitions,
                stale_attempts,
                semantic,
                "terminated",
                "battle was terminal before the first decision",
            )

        while True:
            try:
                action_set = self._environment.action_set()
                semantic, authoritative_candidates = validate_decision_point(
                    wire_observation, action_set
                )
            except DecisionPointStaleError as exc:
                previous_semantic = owned_agent_observation(wire_observation)
                previous_team_ref = previous_semantic["turn"]["active_team_ref"]
                if previous_team_ref is None:
                    raise ValueError(
                        "a non-terminal decision-point race requires an active team"
                    ) from exc
                previous_role = _role_bijection(previous_semantic).role_for_team_ref(
                    previous_team_ref
                )
                wire_observation = self._environment.observe()
                semantic = owned_agent_observation(wire_observation)
                stale_attempts.append(
                    StaleAttemptRecord(
                        index=len(stale_attempts),
                        phase="decision_point",
                        role=previous_role,
                        team_ref=previous_team_ref,
                        reason=exc.reason,
                        observation=semantic,
                        reward=None,
                    )
                )
                if semantic["result"]["terminal"]:
                    return self._record(
                        transitions,
                        stale_attempts,
                        semantic,
                        "terminated",
                        "battle became terminal while refreshing legal decisions",
                    )
                if len(stale_attempts) > self._stale_limit:
                    return self._record(
                        transitions,
                        stale_attempts,
                        semantic,
                        "stale_limit",
                        "decision-point refresh exceeded the stale retry limit",
                    )
                continue
            semantic = owned_agent_observation(semantic)

            if semantic["result"]["terminal"]:
                return self._record(
                    transitions,
                    stale_attempts,
                    semantic,
                    "terminated",
                    "battle became terminal before a decision was submitted",
                )
            if not action_set.complete:
                return self._record(
                    transitions,
                    stale_attempts,
                    semantic,
                    "incomplete_action_set",
                    "; ".join(action_set.incomplete_reasons),
                )
            if not authoritative_candidates:
                return self._record(
                    transitions,
                    stale_attempts,
                    semantic,
                    "no_legal_decision",
                    "complete non-terminal action set contained no candidates",
                )

            team_ref = action_set.team_ref
            troop_ref = action_set.troop_ref
            if team_ref is None or troop_ref is None:
                raise ValueError("an actionable decision requires actor refs")
            role = _role_bijection(semantic).role_for_team_ref(team_ref)
            agent = self._agents.get(role)
            if agent is None:
                return self._record(
                    transitions,
                    stale_attempts,
                    semantic,
                    "unassigned_agent",
                    f"no DecisionAgent was injected for role {role}",
                )

            # Keep a pristine copy for exact membership checks.  Both arguments given
            # to policy code are separately owned, so adversarial mutation cannot
            # alter the authority snapshot or transition record.
            authoritative_actions = tuple(deepcopy(action_set.actions))
            authoritative_spells = tuple(deepcopy(action_set.spell_actions))
            policy_actions = LegalActionSet(
                actions=authoritative_actions,
                spell_actions=authoritative_spells,
            )
            selected_raw = _invoke_agent_callback(
                "decision_agent",
                agent.select_action,
                owned_agent_observation(semantic),
                policy_actions,
            )
            decision = _require_exact_decision(
                selected_raw, (*authoritative_actions, *authoritative_spells)
            )

            target_selections: tuple[TargetSelectionRecord, ...] = ()
            action = deepcopy(decision)
            if decision["type"] == SPELL_CHOICE_TYPE:
                selector = self._target_selectors.get(role)
                if selector is None:
                    return self._record(
                        transitions,
                        stale_attempts,
                        semantic,
                        "unassigned_target_selector",
                        f"no TargetSelector was injected for role {role}",
                    )
                resolution = _resolve_spell(
                    self._environment,
                    semantic,
                    decision,
                    selector,
                    action_set,
                )
                if resolution.status == "stale":
                    if resolution.detail is None:
                        raise ValueError(
                            "stale spell resolution requires a closed stale reason"
                        )
                    wire_observation = self._environment.observe()
                    semantic = owned_agent_observation(wire_observation)
                    stale_attempts.append(
                        StaleAttemptRecord(
                            index=len(stale_attempts),
                            phase="spell_target_options",
                            role=role,
                            team_ref=team_ref,
                            reason=resolution.detail,
                            observation=semantic,
                            reward=None,
                        )
                    )
                    if semantic["result"]["terminal"]:
                        return self._record(
                            transitions,
                            stale_attempts,
                            semantic,
                            "terminated",
                            "battle became terminal during spell target selection",
                        )
                    if len(stale_attempts) > self._stale_limit:
                        return self._record(
                            transitions,
                            stale_attempts,
                            semantic,
                            "stale_limit",
                            "spell target selection exceeded the stale retry limit",
                        )
                    continue
                if resolution.status == "incomplete":
                    return self._record(
                        transitions,
                        stale_attempts,
                        semantic,
                        "incomplete_spell_targets",
                        resolution.detail,
                    )
                if resolution.status == "no_legal_target":
                    return self._record(
                        transitions,
                        stale_attempts,
                        semantic,
                        "no_legal_spell_target",
                        resolution.detail,
                    )
                if resolution.status != "resolved" or resolution.action is None:
                    raise RuntimeError("unknown internal spell-resolution result")
                action = resolution.action
                target_selections = resolution.selections

            validate_action(action)
            result = self._environment.step(deepcopy(action))
            _validate_step_result(
                result,
                expected_reward_team_ref=team_ref,
                expected_reward_role=role,
            )
            next_semantic = owned_agent_observation(result.observation)

            if result.stale_action:
                stale_reason = result.stale_reason
                if stale_reason is None:
                    raise ValueError("stale StepResult requires a closed stale reason")
                stale_attempts.append(
                    StaleAttemptRecord(
                        index=len(stale_attempts),
                        phase="step",
                        role=role,
                        team_ref=team_ref,
                        reason=stale_reason,
                        observation=next_semantic,
                        reward=result.reward,
                    )
                )
                wire_observation = result.observation
                if result.terminated:
                    return self._record(
                        transitions,
                        stale_attempts,
                        next_semantic,
                        "terminated",
                        "battle became terminal before the selected step was accepted",
                    )
                if len(stale_attempts) > self._stale_limit:
                    return self._record(
                        transitions,
                        stale_attempts,
                        next_semantic,
                        "stale_limit",
                        "battle steps exceeded the stale retry limit",
                    )
                continue

            transition = TransitionRecord(
                index=len(transitions),
                role=role,
                team_ref=team_ref,
                troop_ref=troop_ref,
                reward_perspective_role=result.reward_perspective_role,
                observation=semantic,
                legal_actions=LegalActionSet(
                    actions=authoritative_actions,
                    spell_actions=authoritative_spells,
                ),
                decision=decision,
                action=action,
                target_selections=target_selections,
                reward=result.reward,
                next_observation=next_semantic,
                terminated=result.terminated,
                truncated=result.truncated,
            )
            transitions.append(transition)
            wire_observation = result.observation

            # Terminal/truncation are outcomes of the accepted boundary step and
            # therefore take precedence over an exactly reached step budget.
            if result.terminated:
                return self._record(
                    transitions,
                    stale_attempts,
                    next_semantic,
                    "terminated",
                    None,
                )
            if result.truncated:
                return self._record(
                    transitions,
                    stale_attempts,
                    next_semantic,
                    "truncated",
                    None,
                )
            if len(transitions) >= self._step_limit:
                return self._record(
                    transitions,
                    stale_attempts,
                    next_semantic,
                    "step_limit",
                    "accepted transition limit reached",
                )
            # The low-level environment acquires the successor lease lazily before
            # the next action set.  This preserves the exact observation paired
            # with the accepted reward while still turning any intervening live
            # progress into a closed decision_point_stale retry.

    def _record(
        self,
        transitions: list[TransitionRecord],
        stale_attempts: list[StaleAttemptRecord],
        final_observation: AgentObservation,
        stop_reason: EpisodeStopReason,
        detail: str | None,
    ) -> EpisodeRecord:
        return EpisodeRecord(
            transitions=tuple(transitions),
            stale_attempts=tuple(stale_attempts),
            final_observation=final_observation,
            stop_reason=stop_reason,
            stop_detail=detail,
            step_limit=self._step_limit,
            stale_limit=self._stale_limit,
        )

    @staticmethod
    def _validate_environment(environment: Any) -> None:
        for method in ("observe", "action_set", "spell_target_options", "step"):
            if not callable(getattr(environment, method, None)):
                raise TypeError(f"environment.{method} must be callable")


class AgentEnvironment:
    """Safe one-decision facade over a low-level live or simulation environment.

    ``observe`` returns only an ``AgentObservation``; ``legal_actions`` returns an
    owned ``LegalActionSet`` without control or raw fields; and ``step`` returns a
    structured ``AgentStepResult`` whose accepted case owns a ``TransitionRecord``.
    Snapshot/restore/fork and state hashes intentionally are not part of this facade.
    Arbitrary low-level failures leave these methods only as a closed
    ``PolicyEnvironmentError``; already-closed policy errors keep their public type.
    """

    policy_environment_schema = POLICY_ENVIRONMENT_SCHEMA

    def __init__(
        self,
        environment: _EpisodeEnvironment,
        *,
        target_selectors: Mapping[BattleRole, TargetSelector],
    ) -> None:
        EpisodeRunner._validate_environment(environment)
        self._environment = environment
        self._target_selectors = _validated_role_mapping(
            target_selectors,
            method="select_target",
            label="target_selectors",
            require_nonempty=False,
        )
        self._observation: AgentObservation | None = None
        self._action_set: BattleActionSet | None = None
        self._actions: tuple[dict[str, Any], ...] = ()
        self._spell_actions: tuple[dict[str, Any], ...] = ()
        self._legal_incomplete_reasons: tuple[str, ...] = ()
        self._transition_index = 0
        self._stale_index = 0
        self._step_in_progress = False

    @_policy_environment_error_boundary("observe")
    def observe(self) -> AgentObservation:
        self._reject_reentrant_call("observe")
        self._invalidate_observation()
        observation = owned_agent_observation(self._environment.observe())
        self._observation = observation
        return owned_agent_observation(observation)

    @_policy_environment_error_boundary("legal_actions")
    def legal_actions(self) -> LegalActionSet:
        self._reject_reentrant_call("legal_actions")
        if self._observation is None:
            raise RuntimeError("observe() must be called before legal_actions()")
        try:
            action_set = self._environment.action_set()
            semantic, _ = validate_decision_point(self._observation, action_set)
        except IncompleteAgentObservationError:
            self._invalidate_observation()
            raise
        except DecisionPointStaleError:
            try:
                observation = owned_agent_observation(self._environment.observe())
            except IncompleteAgentObservationError:
                self._invalidate_observation()
                raise
            self._observation = observation
            self._clear_actions()
            if self._observation["result"]["terminal"]:
                return LegalActionSet(actions=(), spell_actions=())
            self._legal_incomplete_reasons = ("decision_point_stale",)
            return LegalActionSet(
                actions=(),
                spell_actions=(),
                complete=False,
                incomplete_reasons=self._legal_incomplete_reasons,
            )
        self._observation = owned_agent_observation(semantic)
        self._action_set = action_set
        if action_set.complete:
            self._legal_incomplete_reasons = ()
            self._actions = tuple(deepcopy(action_set.actions))
            self._spell_actions = tuple(deepcopy(action_set.spell_actions))
        else:
            # A partial authoritative enumeration may contain useful controller
            # diagnostics, but no candidate from it is a policy-legal action.
            self._legal_incomplete_reasons = tuple(action_set.incomplete_reasons)
            self._actions = ()
            self._spell_actions = ()
        return LegalActionSet(
            actions=self._actions,
            spell_actions=self._spell_actions,
            complete=action_set.complete,
            incomplete_reasons=action_set.incomplete_reasons,
        )

    @_policy_environment_error_boundary("step")
    def step(self, action: Mapping[str, Any]) -> AgentStepResult:
        self._reject_reentrant_call("step")
        self._step_in_progress = True
        try:
            return self._step_once(action)
        except IncompleteAgentObservationError:
            self._invalidate_observation()
            raise
        except BaseException:
            # A callback failure must invalidate the cached decision point.  In
            # particular a reentrant selector is rejected before any bridge step.
            self._clear_actions()
            raise
        finally:
            self._step_in_progress = False

    def _step_once(self, action: Mapping[str, Any]) -> AgentStepResult:
        if self._observation is not None and self._observation["result"]["terminal"]:
            observation = owned_agent_observation(self._observation)
            self._clear_actions()
            return AgentStepResult(
                status="terminated",
                observation=observation,
                detail="battle_terminal",
            )
        if self._legal_incomplete_reasons and self._observation is not None:
            result = AgentStepResult(
                status="incomplete_action_set",
                observation=self._observation,
                detail="; ".join(self._legal_incomplete_reasons),
            )
            self._clear_actions()
            return result
        if self._action_set is None or self._observation is None:
            raise RuntimeError("legal_actions() must be called before step()")
        action_set = self._action_set
        observation = owned_agent_observation(self._observation)
        authoritative_actions = tuple(deepcopy(self._actions))
        authoritative_spells = tuple(deepcopy(self._spell_actions))

        if not action_set.complete:
            result = AgentStepResult(
                status="incomplete_action_set",
                observation=observation,
                detail="; ".join(action_set.incomplete_reasons),
            )
            self._clear_actions()
            return result

        decision = _require_exact_decision(
            action, (*authoritative_actions, *authoritative_spells)
        )
        team_ref = action_set.team_ref
        troop_ref = action_set.troop_ref
        if team_ref is None or troop_ref is None:
            raise ValueError("an actionable decision requires actor refs")
        role = _role_bijection(observation).role_for_team_ref(team_ref)

        concrete = deepcopy(decision)
        target_selections: tuple[TargetSelectionRecord, ...] = ()
        if decision["type"] == SPELL_CHOICE_TYPE:
            selector = self._target_selectors.get(role)
            if selector is None:
                result = AgentStepResult(
                    status="unassigned_target_selector",
                    observation=observation,
                    detail=f"no TargetSelector was injected for role {role}",
                )
                self._clear_actions()
                return result
            resolution = _resolve_spell(
                self._environment, observation, decision, selector, action_set
            )
            if resolution.status == "stale":
                if resolution.detail is None:
                    raise ValueError(
                        "stale spell resolution requires a closed stale reason"
                    )
                return self._stale_target_result(role, team_ref, resolution.detail)
            if resolution.status == "incomplete":
                result = AgentStepResult(
                    status="incomplete_spell_targets",
                    observation=observation,
                    detail=resolution.detail,
                )
                self._clear_actions()
                return result
            if resolution.status == "no_legal_target":
                result = AgentStepResult(
                    status="no_legal_spell_target",
                    observation=observation,
                    detail=resolution.detail,
                )
                self._clear_actions()
                return result
            if resolution.status != "resolved" or resolution.action is None:
                raise RuntimeError("unknown internal spell-resolution result")
            concrete = resolution.action
            target_selections = resolution.selections

        step_result = self._environment.step(deepcopy(concrete))
        _validate_step_result(
            step_result,
            expected_reward_team_ref=team_ref,
            expected_reward_role=role,
        )
        next_observation = owned_agent_observation(step_result.observation)
        self._observation = next_observation

        if step_result.stale_action:
            stale_reason = step_result.stale_reason
            if stale_reason is None:
                raise ValueError("stale StepResult requires a closed stale reason")
            stale = StaleAttemptRecord(
                index=self._stale_index,
                phase="step",
                role=role,
                team_ref=team_ref,
                reason=stale_reason,
                observation=next_observation,
                reward=step_result.reward,
            )
            self._stale_index += 1
            self._clear_actions()
            return AgentStepResult(
                status="stale",
                observation=next_observation,
                stale_attempt=stale,
                detail=stale.reason,
                reward_perspective_role=role,
            )

        transition = TransitionRecord(
            index=self._transition_index,
            role=role,
            team_ref=team_ref,
            troop_ref=troop_ref,
            reward_perspective_role=step_result.reward_perspective_role,
            observation=observation,
            legal_actions=LegalActionSet(
                actions=authoritative_actions,
                spell_actions=authoritative_spells,
            ),
            decision=decision,
            action=concrete,
            target_selections=target_selections,
            reward=step_result.reward,
            next_observation=next_observation,
            terminated=step_result.terminated,
            truncated=step_result.truncated,
        )
        self._transition_index += 1
        self._clear_actions()
        return AgentStepResult(
            status="accepted",
            observation=next_observation,
            transition=transition,
            reward_perspective_role=role,
        )

    def _stale_target_result(
        self, role: BattleRole, team_ref: TeamRef, reason: str
    ) -> AgentStepResult:
        try:
            observation = owned_agent_observation(self._environment.observe())
        except IncompleteAgentObservationError:
            self._invalidate_observation()
            raise
        self._observation = observation
        stale = StaleAttemptRecord(
            index=self._stale_index,
            phase="spell_target_options",
            role=role,
            team_ref=team_ref,
            reason=reason,
            observation=observation,
            reward=None,
        )
        self._stale_index += 1
        self._clear_actions()
        return AgentStepResult(
            status="stale",
            observation=observation,
            stale_attempt=stale,
            detail=stale.reason,
        )

    def _reject_reentrant_call(self, method: str) -> None:
        if self._step_in_progress:
            raise RuntimeError(
                f"AgentEnvironment.{method} cannot be called reentrantly during step()"
            )

    def _clear_actions(self) -> None:
        self._action_set = None
        self._actions = ()
        self._spell_actions = ()
        self._legal_incomplete_reasons = ()

    def _invalidate_observation(self) -> None:
        self._observation = None
        self._clear_actions()


def _resolve_spell(
    environment: _EpisodeEnvironment,
    observation: AgentObservation,
    spell_choice: dict[str, Any],
    selector: TargetSelector,
    action_set: BattleActionSet,
) -> _Resolution:
    selected: list[dict[str, int]] = []
    records: list[TargetSelectionRecord] = []
    target_count = spell_choice["targeting"]["target_count"]

    # The final query after the last selection is required: only that authoritative
    # response proves the chosen tuple can actually be cast.
    for _ in range(target_count + 1):
        result = environment.spell_target_options(
            deepcopy(spell_choice),
            deepcopy(selected),
        )
        _validate_spell_options(result)
        if result.stale:
            reason = result.raw["stale_reason"]
            if not isinstance(reason, str):
                raise TypeError("spell target stale_reason must be a string")
            validate_spell_stale_reason(reason)
            return _Resolution(
                "stale",
                detail=reason,
            )

        _validate_spell_context(result, spell_choice, selected, action_set)
        if not result.options_complete:
            return _Resolution(
                "incomplete",
                detail="spell_target_options returned an incomplete legal mask",
            )

        authoritative_options = tuple(deepcopy(result.options))
        if result.target_count is None or result.target_index is None:
            raise ValueError("non-stale spell targets require target progress")
        safe_options = LegalTargetOptions(
            spell_id=result.spell_id,
            target_count=result.target_count,
            target_index=result.target_index,
            selected_targets=tuple(result.selected_targets),
            options=authoritative_options,
            complete=result.complete,
            can_cast=result.can_cast,
        )
        if result.complete:
            if authoritative_options:
                raise ValueError(
                    "complete spell target options must not contain next targets"
                )
            if not result.can_cast:
                return _Resolution(
                    "no_legal_target",
                    detail="selected spell target tuple cannot be cast",
                )
            action: dict[str, Any] = {
                "type": "cast_spell",
                "team_ref": spell_choice["team_ref"],
                "commander_ref": spell_choice["commander_ref"],
                "spell_id": spell_choice["spell_id"],
                "spell": spell_choice.get("spell"),
                "targets": deepcopy(selected),
            }
            validate_action(action)
            return _Resolution("resolved", action=action, selections=tuple(records))

        if not authoritative_options:
            return _Resolution(
                "no_legal_target",
                detail="authoritative next-target mask was empty",
            )

        # Give the selector a separately owned mask and compare its result to the
        # pristine options captured above.
        selector_options = LegalTargetOptions(
            spell_id=safe_options.spell_id,
            target_count=safe_options.target_count,
            target_index=safe_options.target_index,
            selected_targets=safe_options.selected_targets,
            options=safe_options.options,
            complete=safe_options.complete,
            can_cast=safe_options.can_cast,
        )
        selected_raw = _invoke_agent_callback(
            "target_selector",
            selector.select_target,
            owned_agent_observation(observation),
            deepcopy(spell_choice),
            selector_options,
        )
        selected_target = _require_exact_target(selected_raw, authoritative_options)
        record_options = LegalTargetOptions(
            spell_id=safe_options.spell_id,
            target_count=safe_options.target_count,
            target_index=safe_options.target_index,
            selected_targets=safe_options.selected_targets,
            options=authoritative_options,
            complete=safe_options.complete,
            can_cast=safe_options.can_cast,
        )
        records.append(
            TargetSelectionRecord(
                target_options=record_options,
                selected_target=selected_target,
            )
        )
        selected.append(selected_target)

    raise ValueError("spell target options did not complete within target_count stages")


def _validated_role_mapping(
    values: Mapping[BattleRole, Any],
    *,
    method: str,
    label: str,
    require_nonempty: bool,
) -> dict[BattleRole, Any]:
    if not isinstance(values, Mapping):
        raise TypeError(f"{label} must be a battle-role mapping")
    if require_nonempty and not values:
        raise ValueError(f"{label} must contain at least one team assignment")
    result: dict[BattleRole, Any] = {}
    for raw_role, value in values.items():
        role = validate_battle_role(raw_role)
        if not callable(getattr(value, method, None)):
            raise TypeError(f"{label}[{role!r}].{method} must be callable")
        result[role] = value
    return result


def _require_exact_decision(
    value: Any, candidates: tuple[dict[str, Any], ...]
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("DecisionAgent.select_action must return an object")
    try:
        decision = validated_decisions([value])[0]
    except ValueError as exc:
        raise ValueError(
            "DecisionAgent result is not an exact member of the authoritative candidates"
        ) from exc
    if not any(_exact_value(decision, candidate) for candidate in candidates):
        raise ValueError(
            "DecisionAgent result is not an exact member of the authoritative candidates"
        )
    return decision


def _require_exact_target(
    value: Any, candidates: tuple[dict[str, int], ...]
) -> dict[str, int]:
    if not isinstance(value, Mapping):
        raise TypeError("TargetSelector.select_target must return an object")
    if set(value) != {"x", "y"}:
        raise ValueError("TargetSelector result must contain exactly x and y")
    if type(value["x"]) is not int or type(value["y"]) is not int:
        raise TypeError("TargetSelector result coordinates must be integers")
    selected = {"x": value["x"], "y": value["y"]}
    if not any(_exact_value(selected, candidate) for candidate in candidates):
        raise ValueError(
            "TargetSelector result is not an exact member of the authoritative options"
        )
    return selected


def _exact_value(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _exact_value(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _exact_value(a, b) for a, b in zip(left, right, strict=True)
        )
    return bool(left == right)


def _validate_spell_options(result: Any) -> None:
    if not isinstance(result, SpellTargetOptions):
        raise TypeError("spell_target_options must return SpellTargetOptions")
    if not isinstance(result.raw, Mapping):
        raise TypeError("SpellTargetOptions.raw must be an object")
    validate_spell_target_options(result.raw)
    raw = result.raw
    normalized: tuple[tuple[str, Any, Any], ...] = (
        ("troop_ref", result.troop_ref, raw["actor"]["troop_ref"]),
        ("team_ref", result.team_ref, raw["actor"]["team_ref"]),
        ("commander_ref", result.commander_ref, raw["actor"]["commander_ref"]),
        ("spell_id", result.spell_id, raw["spell_id"]),
        ("selected_targets", result.selected_targets, tuple(raw["selected_targets"])),
        ("options", result.options, tuple(raw["options"])),
        ("complete", result.complete, raw["complete"]),
        ("can_cast", result.can_cast, raw["can_cast"]),
        ("options_complete", result.options_complete, raw["options_complete"]),
        ("stale", result.stale, raw["stale"]),
    )
    if not result.stale:
        normalized += (
            ("target_count", result.target_count, raw["target_count"]),
            ("target_index", result.target_index, raw["target_index"]),
        )
    for field, value, expected in normalized:
        if not _exact_value(value, expected):
            raise ValueError(
                f"SpellTargetOptions.{field} disagrees with its raw contract"
            )


def _validate_spell_context(
    result: SpellTargetOptions,
    spell_choice: dict[str, Any],
    selected: list[dict[str, int]],
    action_set: BattleActionSet,
) -> None:
    if result.spell_id != spell_choice["spell_id"]:
        raise ValueError("spell target options spell_id disagrees with the choice")
    if result.target_count != spell_choice["targeting"]["target_count"]:
        raise ValueError("spell target options target_count disagrees with the choice")
    if result.target_index != len(selected) or not _exact_value(
        list(result.selected_targets), selected
    ):
        raise ValueError("spell target options selected-target prefix disagrees")
    if result.troop_ref != action_set.troop_ref:
        raise ValueError("spell target options actor troop disagrees")
    if result.team_ref != action_set.team_ref or (
        result.team_ref != spell_choice["team_ref"]
    ):
        raise ValueError("spell target options actor team disagrees")
    if result.commander_ref != action_set.commander_ref or (
        result.commander_ref != spell_choice["commander_ref"]
    ):
        raise ValueError("spell target options actor commander disagrees")


def _validate_step_result(
    result: Any,
    *,
    expected_reward_team_ref: TeamRef,
    expected_reward_role: BattleRole,
) -> None:
    if not isinstance(result, StepResult):
        raise TypeError("environment.step must return StepResult")
    if isinstance(result.reward, bool) or not isinstance(result.reward, (int, float)):
        raise TypeError("StepResult.reward must be a real number")
    if not math.isfinite(float(result.reward)):
        raise ValueError("StepResult.reward must be finite")
    if type(result.terminated) is not bool or type(result.truncated) is not bool:
        raise TypeError("StepResult terminal flags must be booleans")
    if result.terminated and result.truncated:
        raise ValueError("StepResult cannot be both terminated and truncated")
    if type(result.accepted) is not bool or type(result.stale_action) is not bool:
        raise TypeError("StepResult accepted/stale flags must be booleans")
    if result.accepted == result.stale_action:
        raise ValueError("StepResult accepted and stale_action must be opposites")
    if result.reward_perspective_team_ref != expected_reward_team_ref:
        raise ValueError(
            "StepResult reward perspective ref disagrees with the acting team"
        )
    if result.reward_perspective_role != expected_reward_role:
        raise ValueError(
            "StepResult reward perspective role disagrees with the acting role"
        )
    if result.stale_action:
        reason = result.stale_reason
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("stale StepResult requires a non-empty reason")
        validate_step_stale_reason(reason)
    policy = owned_agent_observation(result.observation)
    if result.terminated != policy["result"]["terminal"]:
        raise ValueError("StepResult.terminated disagrees with its observation")


def _role_bijection(observation: Mapping[str, Any]) -> BattleRoleBijection:
    battle = observation["battle"]
    return BattleRoleBijection(
        attacker_team_ref=validate_team_ref(battle["attacking_team_ref"]),
        defender_team_ref=validate_team_ref(battle["defending_team_ref"]),
    )
