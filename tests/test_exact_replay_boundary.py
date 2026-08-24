from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

import pytest

import soc_rl
from soc_rl import (
    EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA,
    EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA,
    EXACT_REPLAY_TRANSITION_SCHEMA,
    AgentEnvironment,
    AgentObservation,
    AgentObservationError,
    DiagnosticObservation,
    DiagnosticTransition,
    PolicyEnvironmentError,
    SanitizedTransitionOutcome,
    owned_agent_observation,
    policy_view,
)
from soc_rl.env import BattleEnv, IsolatedSimulationEnv
from soc_rl.fake_bridge import FakeBridgeState
from soc_rl.gymnasium_env import CombatGodGymnasiumEnv, EpisodeReferenceIndex


class _DirectClient:
    def __init__(self) -> None:
        self.state = FakeBridgeState()

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return self.state.call(method, deepcopy(dict(params or {})))

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        assert sensitive_fields
        return self.state.call(method, deepcopy(dict(params)))


def _exact_diagnostic() -> tuple[DiagnosticTransition, AgentObservation]:
    client = _DirectClient()
    simulation = IsolatedSimulationEnv.create_from_live(client)  # type: ignore[arg-type]
    try:
        state = simulation.snapshot()
        action = simulation.action_set().actions[0]
        diagnostic = simulation.simulate_exact(state, action)
        ordinary = simulation.observe()
        state.release()
        return diagnostic, ordinary
    finally:
        simulation.destroy()


def test_exact_replay_is_nominal_and_requires_explicit_diagnostic_export() -> None:
    transition, _ = _exact_diagnostic()

    assert not hasattr(soc_rl, "ExactReplayTransition")
    assert isinstance(transition, DiagnosticTransition)
    assert not isinstance(transition, Mapping)
    assert transition.schema == EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA
    assert transition.schema != EXACT_REPLAY_TRANSITION_SCHEMA
    assert not hasattr(transition, "outcome")
    assert not hasattr(transition, "reward")
    assert not hasattr(transition, "accepted")

    observation = transition.observation
    assert isinstance(observation, DiagnosticObservation)
    assert not isinstance(observation, Mapping)
    assert not isinstance(observation, AgentObservation)
    assert observation.schema == EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA
    assert not hasattr(observation, "items")
    assert not hasattr(observation, "__getitem__")

    first = transition.export_diagnostic()
    assert first["schema"] == EXACT_REPLAY_DIAGNOSTIC_TRANSITION_SCHEMA
    assert first["policy_usable"] is False
    assert first["observation"]["schema"] == (
        EXACT_REPLAY_DIAGNOSTIC_OBSERVATION_SCHEMA
    )
    assert first["observation"]["policy_usable"] is False
    assert "control" not in first["observation"]

    first["observation"]["turn"]["round"] = -999
    second = transition.export_diagnostic()
    assert second["observation"]["turn"]["round"] != -999


@pytest.mark.parametrize("use_export", [False, True])
def test_policy_observation_ownership_rejects_exact_diagnostics(
    use_export: bool,
) -> None:
    transition, _ = _exact_diagnostic()
    candidate: object = (
        transition.observation.export_diagnostic()
        if use_export
        else transition.observation
    )

    for boundary in (owned_agent_observation, policy_view):
        with pytest.raises(AgentObservationError) as caught:
            boundary(candidate)  # type: ignore[arg-type]
        assert caught.value.__cause__ is None
        assert caught.value.__context__ is None


def test_bridge_exact_replay_wire_schema_is_not_a_nominal_diagnostic_schema() -> None:
    transition, ordinary = _exact_diagnostic()

    assert EXACT_REPLAY_TRANSITION_SCHEMA == "soc-exact-replay-transition/1"
    assert transition.schema != EXACT_REPLAY_TRANSITION_SCHEMA
    wire_declaration = {"schema": EXACT_REPLAY_TRANSITION_SCHEMA}
    assert not isinstance(wire_declaration, DiagnosticTransition)
    with pytest.raises(AgentObservationError):
        owned_agent_observation(wire_declaration)
    with pytest.raises(TypeError, match="created by exact replay"):
        DiagnosticObservation(ordinary)
    active_team_ref = ordinary["turn"]["active_team_ref"]
    active_role = next(
        team["role"]
        for team in ordinary["teams"]
        if team["team_ref"] == active_team_ref
    )
    with pytest.raises(TypeError, match="created by exact replay"):
        DiagnosticTransition(
            observation=ordinary,
            reward=0.0,
            reward_perspective_team_ref=active_team_ref,
            reward_perspective_role=active_role,
            terminated=False,
            truncated=False,
            accepted=True,
            stale_action=False,
            stale_reason=None,
        )


def _reachable_mappings(value: object) -> list[Mapping[str, Any]]:
    found: list[Mapping[str, Any]] = []
    pending = [value]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, Mapping):
            found.append(current)
            pending.extend(current.values())
        elif isinstance(current, (list, tuple)):
            pending.extend(current)
    return found


def test_no_mapping_reachable_from_diagnostic_export_is_policy_acceptable() -> None:
    transition, _ = _exact_diagnostic()
    exported = transition.export_diagnostic()
    mappings = _reachable_mappings(exported)

    assert exported["observation"] in mappings
    for candidate in mappings:
        for boundary in (owned_agent_observation, policy_view):
            with pytest.raises(AgentObservationError):
                boundary(candidate)


class _DiagnosticObserveEnvironment:
    def __init__(self, observation: DiagnosticObservation) -> None:
        self._observation = observation

    def observe(self) -> DiagnosticObservation:
        return self._observation

    def action_set(self) -> None:
        raise AssertionError("action_set must not be reached")

    def spell_target_options(self) -> None:
        raise AssertionError("spell_target_options must not be reached")

    def step(self) -> None:
        raise AssertionError("step must not be reached")


def test_agent_environment_rejects_diagnostic_observation_with_closed_error() -> None:
    transition, _ = _exact_diagnostic()
    environment = AgentEnvironment(
        _DiagnosticObserveEnvironment(transition.observation),  # type: ignore[arg-type]
        target_selectors={},
    )

    with pytest.raises(AgentObservationError) as caught:
        environment.observe()
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert "exact-replay" not in str(caught.value)


class _DiagnosticStepEnvironment:
    def __init__(self, diagnostic: DiagnosticTransition) -> None:
        self._delegate = BattleEnv(_DirectClient())  # type: ignore[arg-type]
        self._diagnostic = diagnostic

    def observe(self) -> dict[str, Any]:
        return self._delegate.observe()

    def action_set(self) -> Any:
        return self._delegate.action_set()

    def spell_target_options(self, *args: Any, **kwargs: Any) -> Any:
        return self._delegate.spell_target_options(*args, **kwargs)

    def step(self, *args: Any, **kwargs: Any) -> DiagnosticTransition:
        return self._diagnostic


def test_agent_environment_rejects_diagnostic_transition_with_closed_error() -> None:
    transition, _ = _exact_diagnostic()
    environment = AgentEnvironment(
        _DiagnosticStepEnvironment(transition),  # type: ignore[arg-type]
        target_selectors={},
    )
    environment.observe()
    legal = environment.legal_actions()

    with pytest.raises(PolicyEnvironmentError) as caught:
        environment.step(legal.decisions[0])
    assert caught.value.operation == "step"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


class _DiagnosticEncoder:
    schema = "tests-exact-diagnostic-encoder/1"

    def __init__(self, result: object) -> None:
        self._result = result

    def encode(
        self,
        observation: AgentObservation,
        reference_index: EpisodeReferenceIndex,
    ) -> object:
        assert all(
            reference_index.index_for(team["team_ref"]) >= 0
            for team in observation["teams"]
        )
        return self._result


class _NeverReachedSpace:
    def contains(self, value: object) -> bool:
        raise AssertionError("space.contains must not receive a diagnostic value")


@pytest.mark.parametrize(
    "diagnostic_kind",
    [
        "transition",
        "transition_export",
        "observation",
        "observation_export",
    ],
)
def test_gym_observation_encoder_output_rejects_exact_diagnostics(
    diagnostic_kind: str,
) -> None:
    transition, ordinary = _exact_diagnostic()
    results: dict[str, object] = {
        "transition": transition,
        "transition_export": transition.export_diagnostic(),
        "observation": transition.observation,
        "observation_export": transition.observation.export_diagnostic(),
    }
    result = results[diagnostic_kind]
    adapter = object.__new__(CombatGodGymnasiumEnv)
    adapter._observation_encoder = _DiagnosticEncoder(result)
    adapter.observation_space = _NeverReachedSpace()
    reference_index = EpisodeReferenceIndex(
        team_refs=tuple(team["team_ref"] for team in ordinary["teams"]),
        troop_refs=tuple(troop["troop_ref"] for troop in ordinary["troops"]),
        commander_refs=tuple(
            commander["commander_ref"] for commander in ordinary["commanders"]
        ),
        map_entity_refs=tuple(
            entity["map_entity_ref"] for entity in ordinary["map_entities"]
        ),
    )

    expected = (
        "forbidden policy key 'rng_semantics'"
        if diagnostic_kind.endswith("_export")
        else "diagnostic"
    )
    with pytest.raises((TypeError, ValueError), match=expected):
        adapter._encode_observation(ordinary, reference_index)


def test_fair_sanitized_transition_remains_an_agent_observation_contract() -> None:
    _, ordinary = _exact_diagnostic()
    active_team_ref = ordinary["turn"]["active_team_ref"]
    active_role = next(
        team["role"]
        for team in ordinary["teams"]
        if team["team_ref"] == active_team_ref
    )
    outcome = SanitizedTransitionOutcome(
        observation=ordinary,
        reward=0.0,
        reward_perspective_team_ref=active_team_ref,
        reward_perspective_role=active_role,
        terminated=False,
        truncated=False,
        accepted=True,
        stale_action=False,
    )

    assert isinstance(outcome.observation, AgentObservation)
    assert isinstance(outcome.observation, Mapping)
