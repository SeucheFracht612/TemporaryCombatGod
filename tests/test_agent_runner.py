from __future__ import annotations

import threading
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace
from types import TracebackType
from typing import Any

import pytest

import soc_rl
from soc_rl.agents import (
    AgentEnvironment,
    DecisionAgent,
    EpisodeRunner,
    FirstLegalTargetSelector,
    LegalActionSet,
    LegalTargetOptions,
    RandomTargetSelector,
    TargetSelector,
)
from soc_rl.client import BridgeClient
from soc_rl.env import BattleEnv
from soc_rl.fake_bridge import FakeBridgeState, make_server
from soc_rl.observation import policy_view
from soc_rl.protocol import BattleActionSet, RemoteError, StepResult

_HOSTILE_AGENT_CALLBACK_SECRET = "agent-callback-hidden-control-7f81c2"


def _assert_secret_unreachable(error: BaseException, secret: str) -> None:
    pending: list[Any] = [error]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        if value is None or id(value) in seen:
            continue
        seen.add(id(value))
        assert secret not in repr(value)
        if isinstance(value, str):
            assert secret not in value
        elif isinstance(value, BaseException):
            pending.extend(value.args)
            pending.extend(vars(value).values())
            pending.extend((value.__cause__, value.__context__, value.__traceback__))
            if isinstance(value, BaseExceptionGroup):
                pending.extend(value.exceptions)
        elif isinstance(value, TracebackType):
            pending.append(value.tb_next)
            pending.extend(value.tb_frame.f_locals.values())
        elif isinstance(value, Mapping):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (list, tuple, set, frozenset)):
            pending.extend(value)


def _assert_policy_boundary_frame_scrubbed(
    error: BaseException, *sensitive_objects: object
) -> None:
    found = False
    current = error.__traceback__
    while current is not None:
        frame = current.tb_frame
        if (
            frame.f_code.co_name == "boundary"
            and frame.f_globals.get("__name__") == "soc_rl._agent_boundary"
        ):
            found = True
            assert frame.f_locals.get("args") == ()
            assert frame.f_locals.get("kwargs") == {}
            assert not any(
                value is sensitive
                for value in frame.f_locals.values()
                for sensitive in sensitive_objects
            )
        current = current.tb_next
    assert found


class _DirectClient:
    def __init__(self, state: FakeBridgeState | None = None) -> None:
        self.state = state or FakeBridgeState()

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return self.state.call(method, dict(params or {}))

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        assert sensitive_fields
        return self.state.call(method, deepcopy(dict(params)))


class _DelegatingEnv:
    def __init__(self, environment: BattleEnv) -> None:
        self.environment = environment
        self.step_calls = 0
        self.target_calls = 0

    def observe(self):
        return self.environment.observe()

    def action_set(self):
        return self.environment.action_set()

    def spell_target_options(self, choice, selected=None):
        self.target_calls += 1
        return self.environment.spell_target_options(choice, selected)

    def step(self, action):
        self.step_calls += 1
        return self.environment.step(action)


class _SpellOnlyAgent:
    def __init__(self) -> None:
        self.roles: list[str] = []

    def select_action(self, observation, legal_actions):
        assert "control" not in observation
        assert "rng_state" not in observation
        assert isinstance(legal_actions, LegalActionSet)
        assert not hasattr(legal_actions, "raw")
        assert not hasattr(legal_actions, "state_hash")
        active_team_ref = observation["turn"]["active_team_ref"]
        self.roles.append(
            next(
                team["role"]
                for team in observation["teams"]
                if team["team_ref"] == active_team_ref
            )
        )
        return deepcopy(legal_actions.spell_actions[0])


class _RecordingFirstTarget:
    def __init__(self) -> None:
        self.calls: list[tuple[int, tuple[dict[str, int], ...]]] = []

    def select_target(self, observation, spell_choice, target_options):
        assert "control" not in observation
        assert isinstance(target_options, LegalTargetOptions)
        assert not hasattr(target_options, "raw")
        assert not hasattr(target_options, "state_hash")
        self.calls.append(
            (target_options.target_index, deepcopy(target_options.selected_targets))
        )
        return deepcopy(target_options.options[0])


class _FirstConcreteAgent:
    def select_action(self, observation, legal_actions):
        return deepcopy(legal_actions.actions[0])


class _EndTurnAgent:
    def select_action(self, observation, legal_actions):
        return next(
            deepcopy(action)
            for action in legal_actions.actions
            if action["type"] == "end_turn"
        )


def _direct_env() -> tuple[FakeBridgeState, BattleEnv]:
    state = FakeBridgeState()
    return state, BattleEnv(_DirectClient(state))  # type: ignore[arg-type]


def _runner(
    environment,
    *,
    agents=None,
    selectors=None,
    step_limit=1,
    stale_limit=0,
):
    return EpisodeRunner(
        environment,
        agents=agents
        or {"attacker": _FirstConcreteAgent(), "defender": _FirstConcreteAgent()},
        target_selectors=selectors or {},
        step_limit=step_limit,
        stale_limit=stale_limit,
    )


def _normalized_action_set(raw: dict[str, Any]) -> BattleActionSet:
    actor = raw.get("actor") or {}
    return BattleActionSet(
        troop_ref=actor.get("troop_ref"),
        team_ref=actor.get("team_ref"),
        commander_ref=actor.get("commander_ref"),
        actions=deepcopy(raw["actions"]),
        spell_actions=deepcopy(raw["spell_actions"]),
        complete=raw["complete"],
        incomplete_reasons=tuple(raw["incomplete_reasons"]),
        raw=deepcopy(raw),
    )


def test_socket_episode_routes_both_teams_and_resolves_spells_stage_by_stage() -> None:
    server = make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    first_agent = _SpellOnlyAgent()
    second_agent = _SpellOnlyAgent()
    first_targets = _RecordingFirstTarget()
    second_targets = _RecordingFirstTarget()
    try:
        with BridgeClient(port=server.server_address[1]) as client:
            base = BattleEnv(client)
            base.reset(seed=123)
            environment = _DelegatingEnv(base)
            episode = EpisodeRunner(
                environment,
                agents={"attacker": first_agent, "defender": second_agent},
                target_selectors={
                    "attacker": first_targets,
                    "defender": second_targets,
                },
                step_limit=10,
                stale_limit=2,
            ).run()
    finally:
        server.shutdown()
        server.server_close()

    assert episode.stop_reason == "terminated"
    assert [transition.role for transition in episode.transitions] == [
        "attacker",
        "defender",
        "attacker",
        "defender",
        "attacker",
    ]
    assert episode.rewards == (0.0, 0.0, 0.0, 0.0, 1.0)
    assert environment.target_calls == 15  # two choices plus final can_cast proof
    assert environment.step_calls == 5
    assert first_agent.roles == ["attacker", "attacker", "attacker"]
    assert second_agent.roles == ["defender", "defender"]
    assert [index for index, _ in first_targets.calls] == [0, 1, 0, 1, 0, 1]
    assert [index for index, _ in second_targets.calls] == [0, 1, 0, 1]
    for transition in episode.transitions:
        assert transition.decision["type"] == "cast_spell_choice"
        assert transition.action["type"] == "cast_spell"
        assert len(transition.target_selections) == 2
        assert "control" not in transition.observation
        assert "control" not in transition.next_observation
        assert not hasattr(transition, "info")
        assert not hasattr(transition.legal_actions, "raw")
        assert not hasattr(transition.legal_actions, "state_hash")
    assert "control" not in episode.final_observation


def test_reference_baselines_conform_to_policy_facing_protocol() -> None:
    state, environment = _direct_env()
    observation = state.battle.observe()
    raw = state.battle.action_set()
    legal = LegalActionSet(tuple(raw["actions"]), tuple(raw["spell_actions"]))

    for agent in (soc_rl.RandomAgent(4), soc_rl.HeuristicAgent()):
        assert isinstance(agent, DecisionAgent)
        assert agent.select_action(policy_view(observation), legal) in legal.decisions

    assert isinstance(FirstLegalTargetSelector(), TargetSelector)
    assert environment.observe()["schema"] == "soc-agent-observation/2"


def test_agent_environment_exposes_only_safe_observe_legal_step_contract() -> None:
    _, low_level = _direct_env()
    environment = AgentEnvironment(low_level, target_selectors={})

    observation = environment.observe()
    legal = environment.legal_actions()
    result = environment.step(deepcopy(legal.actions[0]))

    assert "control" not in observation
    assert isinstance(legal, LegalActionSet)
    assert legal.complete is True
    assert not hasattr(legal, "raw")
    assert not hasattr(legal, "state_hash")
    assert result.status == "accepted"
    assert result.schema == soc_rl.AGENT_STEP_RESULT_SCHEMA
    assert result.reward_perspective_role == "attacker"
    assert result.terminated is False
    assert result.truncated is False
    assert result.transition is not None
    assert result.transition.reward == 0.0
    assert "control" not in result.observation
    assert not hasattr(result.transition, "info")
    for forbidden in ("snapshot", "restore", "clone", "fork", "state_hash"):
        assert not hasattr(environment, forbidden)


@pytest.mark.parametrize(
    ("operation", "low_level_method"),
    [
        ("observe", "observe"),
        ("legal_actions", "action_set"),
        ("step", "step"),
    ],
)
def test_policy_environment_redacts_remote_errors_from_every_operation(
    operation: str, low_level_method: str
) -> None:
    _, base = _direct_env()

    class FailingEnv(_DelegatingEnv):
        fail_at: str | None = None
        retained: RemoteError | None = None

        def _fail_if_requested(self, method: str) -> None:
            if self.fail_at != method:
                return
            error = RemoteError(
                _HOSTILE_AGENT_CALLBACK_SECRET,
                _HOSTILE_AGENT_CALLBACK_SECRET,
                {
                    "rng_state": _HOSTILE_AGENT_CALLBACK_SECRET,
                    "engine_state": [_HOSTILE_AGENT_CALLBACK_SECRET],
                },
            )
            self.retained = error
            raise error

        def observe(self):
            self._fail_if_requested("observe")
            return super().observe()

        def action_set(self):
            self._fail_if_requested("action_set")
            return super().action_set()

        def step(self, action, **kwargs):
            self._fail_if_requested("step")
            return super().step(action, **kwargs)

    low_level = FailingEnv(base)
    environment = AgentEnvironment(low_level, target_selectors={})
    action: Mapping[str, Any] | None = None
    if operation != "observe":
        environment.observe()
    if operation == "step":
        action = deepcopy(environment.legal_actions().actions[0])
    low_level.fail_at = low_level_method

    with pytest.raises(soc_rl.PolicyEnvironmentError) as caught:
        if operation == "observe":
            environment.observe()
        elif operation == "legal_actions":
            environment.legal_actions()
        else:
            assert action is not None
            environment.step(action)

    assert caught.value.schema == soc_rl.POLICY_ENVIRONMENT_ERROR_SCHEMA
    assert caught.value.operation == operation
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert vars(caught.value) == {"operation": operation}
    _assert_secret_unreachable(caught.value, _HOSTILE_AGENT_CALLBACK_SECRET)
    _assert_policy_boundary_frame_scrubbed(caught.value, environment, low_level)
    assert low_level.retained is not None
    assert low_level.retained.__traceback__ is None
    assert low_level.retained.__cause__ is None
    assert low_level.retained.__context__ is None
    assert vars(low_level.retained) == {}
    _assert_secret_unreachable(
        low_level.retained, _HOSTILE_AGENT_CALLBACK_SECRET
    )


def test_policy_environment_redacts_nested_exception_group_graph() -> None:
    _, base = _direct_env()

    class GroupEnv(_DelegatingEnv):
        retained: ExceptionGroup | None = None

        def action_set(self):
            remote = RemoteError(
                "bridge_failure",
                _HOSTILE_AGENT_CALLBACK_SECRET,
                {"private_runtime": _HOSTILE_AGENT_CALLBACK_SECRET},
            )
            remote.__cause__ = ValueError(_HOSTILE_AGENT_CALLBACK_SECRET)
            inner = ExceptionGroup(
                "nested bridge failures",
                [remote, RuntimeError(_HOSTILE_AGENT_CALLBACK_SECRET)],
            )
            self.retained = ExceptionGroup("bridge failures", [inner])
            raise self.retained

    low_level = GroupEnv(base)
    environment = AgentEnvironment(low_level, target_selectors={})
    environment.observe()

    with pytest.raises(soc_rl.PolicyEnvironmentError) as caught:
        environment.legal_actions()

    assert caught.value.operation == "legal_actions"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    _assert_secret_unreachable(caught.value, _HOSTILE_AGENT_CALLBACK_SECRET)
    _assert_policy_boundary_frame_scrubbed(caught.value, environment, low_level)
    assert low_level.retained is not None
    _assert_secret_unreachable(low_level.retained, _HOSTILE_AGENT_CALLBACK_SECRET)


def test_policy_environment_recreates_existing_closed_error_without_its_graph() -> None:
    _, base = _direct_env()

    class ClosedErrorEnv(_DelegatingEnv):
        retained: soc_rl.IncompleteAgentObservationError | None = None

        def observe(self):
            self.retained = soc_rl.IncompleteAgentObservationError(
                ("terrain_layers",)
            )
            self.retained.__cause__ = RemoteError(
                "bridge_failure",
                _HOSTILE_AGENT_CALLBACK_SECRET,
                {"rng_state": _HOSTILE_AGENT_CALLBACK_SECRET},
            )
            raise self.retained

    low_level = ClosedErrorEnv(base)
    environment = AgentEnvironment(low_level, target_selectors={})

    with pytest.raises(soc_rl.IncompleteAgentObservationError) as caught:
        environment.observe()

    assert caught.value.reasons == ("terrain_layers",)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert low_level.retained is not None
    assert caught.value is not low_level.retained
    _assert_secret_unreachable(caught.value, _HOSTILE_AGENT_CALLBACK_SECRET)
    _assert_secret_unreachable(
        low_level.retained, _HOSTILE_AGENT_CALLBACK_SECRET
    )
    _assert_policy_boundary_frame_scrubbed(caught.value, environment, low_level)


def test_policy_environment_redacts_invalid_step_result_and_validator_frames() -> None:
    _, base = _direct_env()

    class InvalidResultEnv(_DelegatingEnv):
        retained_result: StepResult | None = None

        def step(self, action):
            self.retained_result = super().step(action)
            object.__setattr__(
                self.retained_result, "reward", _HOSTILE_AGENT_CALLBACK_SECRET
            )
            return self.retained_result

    low_level = InvalidResultEnv(base)
    environment = AgentEnvironment(low_level, target_selectors={})
    environment.observe()
    action = deepcopy(environment.legal_actions().actions[0])

    with pytest.raises(soc_rl.PolicyEnvironmentError) as caught:
        environment.step(action)

    assert caught.value.operation == "step"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    _assert_secret_unreachable(caught.value, _HOSTILE_AGENT_CALLBACK_SECRET)
    _assert_policy_boundary_frame_scrubbed(
        caught.value, environment, low_level, action
    )
    assert low_level.retained_result is not None
    assert low_level.retained_result.reward == _HOSTILE_AGENT_CALLBACK_SECRET


@pytest.mark.parametrize("signal", [KeyboardInterrupt(), SystemExit(23)])
def test_policy_environment_does_not_swallow_process_control(
    signal: BaseException,
) -> None:
    _, base = _direct_env()

    class InterruptEnv(_DelegatingEnv):
        def observe(self):
            raise signal

    low_level = InterruptEnv(base)
    environment = AgentEnvironment(low_level, target_selectors={})
    with pytest.raises(type(signal)) as caught:
        environment.observe()

    assert caught.value is signal
    _assert_policy_boundary_frame_scrubbed(caught.value, environment, low_level)


@pytest.mark.parametrize("signal", [KeyboardInterrupt(), SystemExit(29)])
def test_policy_environment_does_not_swallow_selector_process_control(
    signal: BaseException,
) -> None:
    _, base = _direct_env()
    low_level = _DelegatingEnv(base)

    class InterruptSelector:
        def select_target(self, observation, spell_choice, target_options):
            raise signal

    environment = AgentEnvironment(
        low_level, target_selectors={"attacker": InterruptSelector()}
    )
    environment.observe()
    spell = deepcopy(environment.legal_actions().spell_actions[0])

    with pytest.raises(type(signal)) as caught:
        environment.step(spell)

    assert caught.value is signal
    _assert_policy_boundary_frame_scrubbed(
        caught.value, environment, low_level, spell
    )


def test_decision_callback_failure_scrubs_original_and_public_exception_graphs() -> None:
    _, base = _direct_env()

    class RetainingAgent:
        retained: BaseException | None = None

        def select_action(self, observation, legal_actions):
            try:
                raise RuntimeError(_HOSTILE_AGENT_CALLBACK_SECRET)
            except BaseException as error:
                self.retained = error
                raise

    agent = RetainingAgent()
    with pytest.raises(soc_rl.AgentCallbackError) as caught:
        _runner(_DelegatingEnv(base), agents={"attacker": agent}).run()

    assert caught.value.schema == soc_rl.AGENT_CALLBACK_ERROR_SCHEMA
    assert caught.value.callback_kind == "decision_agent"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert agent.retained is not None
    _assert_secret_unreachable(caught.value, _HOSTILE_AGENT_CALLBACK_SECRET)
    _assert_secret_unreachable(agent.retained, _HOSTILE_AGENT_CALLBACK_SECRET)


def test_target_callback_failure_scrubs_spell_authority_and_original_error() -> None:
    _, base = _direct_env()

    class RetainingSelector:
        retained: BaseException | None = None

        def select_target(self, observation, spell_choice, target_options):
            try:
                raise RuntimeError(_HOSTILE_AGENT_CALLBACK_SECRET)
            except BaseException as error:
                self.retained = error
                raise

    selector = RetainingSelector()
    environment = AgentEnvironment(
        _DelegatingEnv(base), target_selectors={"attacker": selector}
    )
    environment.observe()
    legal = environment.legal_actions()

    with pytest.raises(soc_rl.AgentCallbackError) as caught:
        environment.step(deepcopy(legal.spell_actions[0]))

    assert caught.value.callback_kind == "target_selector"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert selector.retained is not None
    _assert_secret_unreachable(caught.value, _HOSTILE_AGENT_CALLBACK_SECRET)
    _assert_secret_unreachable(selector.retained, _HOSTILE_AGENT_CALLBACK_SECRET)


def test_agent_environment_factorized_step_uses_injected_selector() -> None:
    _, low_level = _direct_env()
    environment = AgentEnvironment(
        low_level, target_selectors={"attacker": FirstLegalTargetSelector()}
    )
    environment.observe()
    legal = environment.legal_actions()

    result = environment.step(deepcopy(legal.spell_actions[0]))

    assert result.status == "accepted"
    assert result.transition is not None
    assert result.transition.decision["type"] == "cast_spell_choice"
    assert result.transition.action["type"] == "cast_spell"
    assert len(result.transition.target_selections) == 2


def test_agent_environment_requires_observe_legal_step_order() -> None:
    _, low_level = _direct_env()
    environment = AgentEnvironment(low_level, target_selectors={})
    with pytest.raises(soc_rl.PolicyEnvironmentError) as legal_error:
        environment.legal_actions()
    assert legal_error.value.operation == "legal_actions"
    with pytest.raises(soc_rl.PolicyEnvironmentError) as step_error:
        environment.step({})
    assert step_error.value.operation == "step"


@pytest.mark.parametrize("field", ["step_limit", "stale_limit"])
@pytest.mark.parametrize("value", [True, False, 1.0, "1", None])
def test_runner_limits_require_exact_integers(field: str, value: object) -> None:
    _, environment = _direct_env()
    kwargs = {"step_limit": 1, "stale_limit": 0, field: value}
    with pytest.raises(TypeError, match=field):
        EpisodeRunner(
            environment,
            agents={"attacker": _FirstConcreteAgent()},
            target_selectors={},
            **kwargs,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    ("step_limit", "stale_limit", "message"),
    [(0, 0, "step_limit"), (-1, 0, "step_limit"), (1, -1, "stale_limit")],
)
def test_runner_limits_reject_invalid_ranges(
    step_limit: int, stale_limit: int, message: str
) -> None:
    _, environment = _direct_env()
    with pytest.raises(ValueError, match=message):
        EpisodeRunner(
            environment,
            agents={"attacker": _FirstConcreteAgent()},
            target_selectors={},
            step_limit=step_limit,
            stale_limit=stale_limit,
        )


@pytest.mark.parametrize("mapping_name", ["agents", "target_selectors"])
def test_runner_rejects_non_string_role_keys(mapping_name: str) -> None:
    _, environment = _direct_env()
    kwargs = {
        "agents": {"attacker": _FirstConcreteAgent()},
        "target_selectors": {},
        mapping_name: {True: _FirstConcreteAgent()},
    }
    with pytest.raises(TypeError, match="battle role must be an exact string"):
        EpisodeRunner(
            environment,
            step_limit=1,
            stale_limit=0,
            **kwargs,  # type: ignore[arg-type]
        )


def test_missing_role_agent_is_structured_without_a_default_side() -> None:
    _, environment = _direct_env()
    episode = EpisodeRunner(
        environment,
        agents={"defender": _FirstConcreteAgent()},
        target_selectors={},
        step_limit=1,
        stale_limit=0,
    ).run()

    assert episode.stop_reason == "unassigned_agent"
    assert episode.transitions == ()


def test_missing_factorized_target_selector_is_structured() -> None:
    _, environment = _direct_env()
    episode = _runner(
        environment,
        agents={"attacker": _SpellOnlyAgent(), "defender": _SpellOnlyAgent()},
        selectors={},
    ).run()

    assert episode.stop_reason == "unassigned_target_selector"
    assert episode.transitions == ()


def test_incomplete_action_set_stops_before_agent_or_step() -> None:
    _, base = _direct_env()

    class IncompleteEnv(_DelegatingEnv):
        def action_set(self):
            result = self.environment.action_set()
            raw = deepcopy(result.raw)
            raw["complete"] = False
            raw["incomplete_reasons"] = ["spell_metadata_unavailable"]
            return _normalized_action_set(raw)

    class CountingAgent(_FirstConcreteAgent):
        calls = 0

        def select_action(self, observation, legal_actions):
            self.calls += 1
            return super().select_action(observation, legal_actions)

    environment = IncompleteEnv(base)
    agent = CountingAgent()
    episode = _runner(environment, agents={"attacker": agent}).run()

    assert episode.stop_reason == "incomplete_action_set"
    assert episode.transitions == ()
    assert agent.calls == 0
    assert environment.step_calls == 0


def test_agent_environment_exposes_incomplete_mask_as_structured_safe_data() -> None:
    _, base = _direct_env()

    class IncompleteEnv(_DelegatingEnv):
        def action_set(self):
            result = self.environment.action_set()
            raw = deepcopy(result.raw)
            raw["complete"] = False
            raw["incomplete_reasons"] = ["spell_metadata_unavailable"]
            return _normalized_action_set(raw)

    low_level = IncompleteEnv(base)
    environment = AgentEnvironment(low_level, target_selectors={})
    environment.observe()
    legal = environment.legal_actions()
    result = environment.step({})

    assert legal.complete is False
    assert legal.actions == ()
    assert legal.spell_actions == ()
    assert legal.decisions == ()
    assert legal.incomplete_reasons == ("spell_metadata_unavailable",)
    assert result.status == "incomplete_action_set"
    assert result.transition is None
    assert low_level.step_calls == 0


def test_incomplete_legal_action_set_cannot_carry_partial_candidates() -> None:
    _, base = _direct_env()
    actions = tuple(base.action_set().actions)

    with pytest.raises(ValueError, match="must not expose candidate actions"):
        LegalActionSet(
            actions=actions,
            spell_actions=(),
            complete=False,
            incomplete_reasons=("spell_metadata_unavailable",),
        )


def test_partial_observation_never_reaches_agent_or_target_selector() -> None:
    state, base = _direct_env()

    class PartialObservationEnv(_DelegatingEnv):
        action_calls = 0

        def observe(self):
            observation = state.battle.observe()
            del observation["control"]
            observation["completeness"]["terrain"] = "partial"
            observation["completeness"]["missing"] = ["terrain_layers"]
            return observation

        def action_set(self):
            self.action_calls += 1
            return super().action_set()

    class SpyAgent:
        calls = 0

        def select_action(self, observation, legal_actions):
            self.calls += 1
            raise AssertionError("partial observation reached DecisionAgent")

    class SpySelector:
        calls = 0

        def select_target(self, observation, spell_choice, target_options):
            self.calls += 1
            raise AssertionError("partial observation reached TargetSelector")

    low_level = PartialObservationEnv(base)
    agent = SpyAgent()
    selector = SpySelector()
    with pytest.raises(soc_rl.IncompleteAgentObservationError) as caught:
        _runner(
            low_level,
            agents={"attacker": agent},
            selectors={"attacker": selector},
        ).run()

    assert caught.value.reasons == ("terrain_layers",)
    assert agent.calls == 0
    assert selector.calls == 0
    assert low_level.action_calls == 0
    assert low_level.target_calls == 0
    assert low_level.step_calls == 0

    facade = AgentEnvironment(low_level, target_selectors={"attacker": selector})
    with pytest.raises(soc_rl.IncompleteAgentObservationError):
        facade.observe()
    with pytest.raises(soc_rl.PolicyEnvironmentError) as caught:
        facade.legal_actions()
    assert caught.value.operation == "legal_actions"
    assert selector.calls == 0


@pytest.mark.parametrize("mutation", ["extra", "nested"])
def test_agent_decision_must_be_an_exact_authoritative_member(mutation: str) -> None:
    _, base = _direct_env()
    environment = _DelegatingEnv(base)

    class ForgingAgent:
        def select_action(self, observation, legal_actions):
            result = deepcopy(legal_actions.actions[0])
            if mutation == "extra":
                result["engine_hint"] = "not-authoritative"
            else:
                result["target"]["x"] = 1
            return result

    with pytest.raises(ValueError, match="exact member"):
        _runner(environment, agents={"attacker": ForgingAgent()}).run()
    assert environment.step_calls == 0


def test_agent_cannot_mutate_its_legal_view_into_authority() -> None:
    _, base = _direct_env()
    environment = _DelegatingEnv(base)

    class MutatingAgent:
        def select_action(self, observation, legal_actions):
            legal_actions.actions[0]["engine_hint"] = True
            return legal_actions.actions[0]

    with pytest.raises(ValueError, match="exact member"):
        _runner(environment, agents={"attacker": MutatingAgent()}).run()
    assert environment.step_calls == 0


def test_unknown_action_metadata_is_rejected_before_it_can_reach_a_policy() -> None:
    _, base = _direct_env()

    class HiddenActionEnv(_DelegatingEnv):
        def action_set(self):
            result = self.environment.action_set()
            raw = deepcopy(result.raw)
            raw["actions"][0]["rng_roll"] = 0.75
            return _normalized_action_set(raw)

    class SpyAgent(_FirstConcreteAgent):
        calls = 0

        def select_action(self, observation, legal_actions):
            self.calls += 1
            return super().select_action(observation, legal_actions)

    agent = SpyAgent()
    with pytest.raises(ValueError, match="closed contract"):
        _runner(HiddenActionEnv(base), agents={"attacker": agent}).run()
    assert agent.calls == 0


def test_action_set_boundary_rejects_hidden_nested_wire_metadata() -> None:
    state, _ = _direct_env()
    raw = state.battle.action_set()
    raw["actions"][0]["target"]["rng_roll"] = 19

    with pytest.raises(ValueError, match="exactly x and y"):
        _normalized_action_set(raw)


def test_policy_masks_reject_duplicate_decisions_and_target_options() -> None:
    state = FakeBridgeState()
    action = state.battle.legal_actions()[0]
    with pytest.raises(ValueError, match="exact-structurally unique"):
        LegalActionSet(actions=(action, deepcopy(action)), spell_actions=())
    with pytest.raises(ValueError, match="exact-structurally unique"):
        LegalTargetOptions(
            spell_id=99,
            target_count=2,
            target_index=0,
            selected_targets=(),
            options=({"x": 0, "y": 0}, {"x": 0, "y": 0}),
            complete=False,
            can_cast=False,
        )


def test_deep_copied_exact_decision_is_accepted() -> None:
    _, base = _direct_env()
    episode = _runner(_DelegatingEnv(base)).run()
    assert len(episode.transitions) == 1
    assert episode.stop_reason == "step_limit"


def test_observation_action_set_race_is_structured_before_agent_exposure() -> None:
    _, base = _direct_env()
    mismatched = FakeBridgeState().battle.action_set()

    class MismatchEnv(_DelegatingEnv):
        def action_set(self):
            return _normalized_action_set(mismatched)

    class CountingAgent(_FirstConcreteAgent):
        calls = 0

        def select_action(self, observation, legal_actions):
            self.calls += 1
            return super().select_action(observation, legal_actions)

    agent = CountingAgent()
    episode = _runner(MismatchEnv(base), agents={"attacker": agent}).run()
    assert episode.stop_reason == "stale_limit"
    assert episode.stale_attempts[0].phase == "decision_point"
    assert episode.stale_attempts[0].reason == "decision_point_stale"
    assert agent.calls == 0


def test_agent_environment_returns_decision_point_race_as_incomplete_mask() -> None:
    _, base = _direct_env()
    mismatched = FakeBridgeState().battle.action_set()

    class MismatchOnceEnv(_DelegatingEnv):
        mismatched = False

        def action_set(self):
            if self.mismatched:
                return self.environment.action_set()
            self.mismatched = True
            return _normalized_action_set(mismatched)

    environment = AgentEnvironment(MismatchOnceEnv(base), target_selectors={})
    environment.observe()
    legal = environment.legal_actions()
    result = environment.step({})

    assert legal.complete is False
    assert legal.incomplete_reasons == ("decision_point_stale",)
    assert result.status == "incomplete_action_set"


def test_terminal_decision_point_refresh_returns_structured_terminal_step() -> None:
    state, base = _direct_env()
    mismatched = FakeBridgeState().battle.action_set()

    class TerminalRaceEnv(_DelegatingEnv):
        def action_set(self):
            state.battle.b_hp = 0
            return _normalized_action_set(mismatched)

    low_level = TerminalRaceEnv(base)
    environment = AgentEnvironment(low_level, target_selectors={})
    environment.observe()
    legal = environment.legal_actions()
    result = environment.step({})

    assert legal.complete is True
    assert legal.decisions == ()
    assert result.status == "terminated"
    assert result.terminated is True
    assert result.truncated is False
    assert result.detail == "battle_terminal"
    assert low_level.step_calls == 0


def test_runner_submits_no_private_race_preconditions() -> None:
    _, base = _direct_env()

    class PreconditionsEnv(_DelegatingEnv):
        submitted: dict[str, Any] | None = None

        def step(self, action):
            self.submitted = deepcopy(action)
            return super().step(action)

    environment = PreconditionsEnv(base)
    _runner(environment).run()
    assert environment.submitted is not None
    assert not {
        "state_hash",
        "controller_session",
        "decision_token",
    }.intersection(environment.submitted)


def test_target_selector_must_choose_exactly_from_each_authoritative_mask() -> None:
    _, base = _direct_env()
    environment = _DelegatingEnv(base)

    class ForgingSelector:
        def select_target(self, observation, spell_choice, target_options):
            return {"x": 99, "y": 0}

    with pytest.raises(ValueError, match="exact member"):
        _runner(
            environment,
            agents={"attacker": _SpellOnlyAgent()},
            selectors={"attacker": ForgingSelector()},
        ).run()
    assert environment.step_calls == 0


def test_target_selector_cannot_mutate_its_mask_into_authority() -> None:
    _, base = _direct_env()
    environment = _DelegatingEnv(base)

    class MutatingSelector:
        def select_target(self, observation, spell_choice, target_options):
            target_options.options[0]["x"] = 99
            return target_options.options[0]

    with pytest.raises(ValueError, match="exact member"):
        _runner(
            environment,
            agents={"attacker": _SpellOnlyAgent()},
            selectors={"attacker": MutatingSelector()},
        ).run()
    assert environment.step_calls == 0


def test_agent_environment_rejects_reentrant_selector_before_bridge_step() -> None:
    _, base = _direct_env()
    low_level = _DelegatingEnv(base)
    environment: AgentEnvironment

    class ReentrantSelector:
        def select_target(self, observation, spell_choice, target_options):
            environment.observe()
            return target_options.options[0]

    environment = AgentEnvironment(
        low_level, target_selectors={"attacker": ReentrantSelector()}
    )
    environment.observe()
    legal = environment.legal_actions()

    with pytest.raises(soc_rl.AgentCallbackError) as caught:
        environment.step(legal.spell_actions[0])
    assert caught.value.callback_kind == "target_selector"
    assert low_level.step_calls == 0
    with pytest.raises(soc_rl.PolicyEnvironmentError) as step_error:
        environment.step(legal.actions[0])
    assert step_error.value.operation == "step"


def test_incomplete_spell_mask_is_a_structured_fail_closed_result() -> None:
    state = FakeBridgeState()

    class IncompleteClient(_DirectClient):
        def call_private(self, method, params, *, sensitive_fields):
            result = super().call_private(
                method, params, sensitive_fields=sensitive_fields
            )
            if method == "battle.spell_target_options" and not result["stale"]:
                result = deepcopy(result)
                result["options_complete"] = False
            return result

    environment = _DelegatingEnv(BattleEnv(IncompleteClient(state)))  # type: ignore[arg-type]
    episode = _runner(
        environment,
        agents={"attacker": _SpellOnlyAgent()},
        selectors={"attacker": FirstLegalTargetSelector()},
    ).run()

    assert episode.stop_reason == "incomplete_spell_targets"
    assert episode.transitions == ()
    assert environment.step_calls == 0


def test_stale_target_query_is_recorded_and_retried_without_consuming_a_step() -> None:
    state, base = _direct_env()

    class RaceOnceEnv(_DelegatingEnv):
        raced = False

        def spell_target_options(self, choice, selected=None):
            if not self.raced:
                self.raced = True
                state.battle.step(state.battle.legal_actions()[-1])
            return super().spell_target_options(choice, selected)

    environment = RaceOnceEnv(base)
    episode = _runner(
        environment,
        agents={"attacker": _SpellOnlyAgent(), "defender": _SpellOnlyAgent()},
        selectors={
            "attacker": FirstLegalTargetSelector(),
            "defender": FirstLegalTargetSelector(),
        },
        step_limit=1,
        stale_limit=1,
    ).run()

    assert episode.stop_reason == "step_limit"
    assert len(episode.transitions) == 1
    assert len(episode.stale_attempts) == 1
    stale = episode.stale_attempts[0]
    assert stale.phase == "spell_target_options"
    assert stale.reward is None
    assert "control" not in stale.observation


def test_stale_step_reward_is_recorded_and_zero_stale_limit_stops() -> None:
    state, base = _direct_env()

    class RaceStepEnv(_DelegatingEnv):
        raced = False

        def step(self, action, **kwargs):
            if not self.raced:
                self.raced = True
                state.battle.step(state.battle.legal_actions()[-1])
            return super().step(action, **kwargs)

    environment = RaceStepEnv(base)
    episode = _runner(environment, stale_limit=0).run()

    assert episode.stop_reason == "stale_limit"
    assert episode.transitions == ()
    assert len(episode.stale_attempts) == 1
    assert episode.stale_attempts[0].phase == "step"
    assert episode.stale_attempts[0].reward == 0.0


def test_agent_environment_returns_stale_as_safe_structured_transition_result() -> None:
    state, base = _direct_env()

    class RaceStepEnv(_DelegatingEnv):
        raced = False

        def step(self, action, **kwargs):
            if not self.raced:
                self.raced = True
                state.battle.step(state.battle.legal_actions()[-1])
            return super().step(action, **kwargs)

    environment = AgentEnvironment(RaceStepEnv(base), target_selectors={})
    environment.observe()
    legal = environment.legal_actions()
    result = environment.step(legal.actions[0])

    assert result.status == "stale"
    assert result.transition is None
    assert result.stale_attempt is not None
    assert result.stale_attempt.reward == 0.0
    assert "control" not in result.observation
    assert not hasattr(result.stale_attempt, "state_hash")


def test_policy_stale_record_rejects_engine_exception_text() -> None:
    observation = policy_view(FakeBridgeState().battle.observe())
    with pytest.raises(ValueError, match="unsupported agent stale reason"):
        soc_rl.StaleAttemptRecord(
            index=0,
            phase="step",
            role="attacker",
            team_ref=observation["turn"]["active_team_ref"],
            reason="MissingMethodException: SecretInternalMember",
            observation=observation,
            reward=0.0,
        )


def test_bridge_reward_is_preserved_without_shaping_or_perspective_flip() -> None:
    _, base = _direct_env()

    class RewardEnv(_DelegatingEnv):
        def step(self, action, **kwargs):
            result = super().step(action, **kwargs)
            return replace(result, reward=-7.25)

    episode = _runner(RewardEnv(base)).run()
    assert episode.rewards == (-7.25,)
    assert episode.transitions[0].reward_perspective_role == "attacker"
    assert episode.transitions[0].schema == soc_rl.AGENT_TRANSITION_SCHEMA


def test_initial_terminal_and_accepted_truncation_are_structured() -> None:
    terminal_state, terminal_env = _direct_env()
    terminal_state.battle.b_hp = 0
    terminal = _runner(terminal_env).run()
    assert terminal.stop_reason == "terminated"
    assert terminal.transitions == ()

    truncated_state, truncated_env = _direct_env()
    truncated_state.battle.turn = 19
    truncated = _runner(
        truncated_env,
        agents={"defender": _EndTurnAgent()},
        step_limit=1,
    ).run()
    assert truncated.stop_reason == "truncated"
    assert len(truncated.transitions) == 1
    assert truncated.transitions[0].truncated is True


def test_random_and_first_legal_target_selectors_are_owned_reference_baselines() -> None:
    state, _ = _direct_env()
    observation = policy_view(state.battle.observe())
    spell = state.battle.spell_choice()
    options = LegalTargetOptions(
        spell_id=99,
        target_count=2,
        target_index=0,
        selected_targets=(),
        options=({"x": 0, "y": 0}, {"x": 1, "y": 0}),
        complete=False,
        can_cast=False,
    )
    first = FirstLegalTargetSelector().select_target(observation, spell, options)
    first["x"] = 99
    assert options.options[0]["x"] == 0

    left = RandomTargetSelector(41)
    right = RandomTargetSelector(41)
    assert [left.select_target(observation, spell, options) for _ in range(12)] == [
        right.select_target(observation, spell, options) for _ in range(12)
    ]


@pytest.mark.parametrize("seed", [True, False, 1.5, "1"])
def test_random_target_selector_rejects_non_integer_seeds(seed: object) -> None:
    with pytest.raises(TypeError, match="seed must be an integer or None"):
        RandomTargetSelector(seed)  # type: ignore[arg-type]


def test_agent_runner_contracts_are_top_level_public_exports() -> None:
    assert soc_rl.AgentEnvironment is AgentEnvironment
    assert soc_rl.EpisodeRunner is EpisodeRunner
    assert soc_rl.LegalActionSet is LegalActionSet
    assert soc_rl.LegalTargetOptions is LegalTargetOptions
    assert soc_rl.DecisionAgent is DecisionAgent
    assert soc_rl.TargetSelector is TargetSelector
    assert LegalActionSet(actions=(), spell_actions=()).schema == (
        "soc-agent-legal-actions/1"
    )
    assert soc_rl.LEGAL_TARGET_OPTIONS_SCHEMA == "soc-agent-legal-targets/1"
    assert soc_rl.AGENT_EPISODE_SCHEMA == "soc-agent-episode/1"
    assert soc_rl.AGENT_TRANSITION_SCHEMA == "soc-agent-transition/1"
    assert soc_rl.AGENT_STEP_RESULT_SCHEMA == "soc-agent-step-result/1"
