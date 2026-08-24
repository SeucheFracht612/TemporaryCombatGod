from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import fields, is_dataclass
from typing import Any, Mapping

import pytest

from soc_rl.agents.contracts import LegalActionSet
from soc_rl.agents.runner import AgentEnvironment, EpisodeRunner
from soc_rl.decision_binding import validate_controller_session
from soc_rl.engine_state import SANITIZED_TRANSITION_SCHEMA
from soc_rl.env import IsolatedSimulationEnv, LiveBattleEnv, SimulationBattleEnv
from soc_rl.observation import AgentObservation, owned_agent_observation, policy_view
from soc_rl.protocol import DecisionPointStaleError, ProtocolError

from test_opaque_policy_contracts import (
    TEAM_A,
    _action_set,
    _actor,
    _opaque_observation,
    _spell_choice,
    _wait,
)


class _ScriptedClient:
    def __init__(self, responses: Mapping[str, list[Any]]) -> None:
        self._responses = {
            method: [deepcopy(response) for response in values]
            for method, values in responses.items()
        }
        self.failures: dict[str, int] = defaultdict(int)
        self.private_calls: list[
            tuple[str, dict[str, Any], frozenset[str]]
        ] = []
        self.public_calls: list[tuple[str, dict[str, Any]]] = []

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        owned = deepcopy(dict(params))
        self.private_calls.append((method, owned, sensitive_fields))
        if self.failures[method] > 0:
            self.failures[method] -= 1
            raise ProtocolError("secret transport detail")
        try:
            response = self._responses[method].pop(0)
        except (KeyError, IndexError) as error:
            raise AssertionError(f"unexpected private RPC {method!r}") from error
        return deepcopy(response)

    def call(
        self, method: str, params: Mapping[str, Any] | None = None
    ) -> Any:
        self.public_calls.append((method, deepcopy(dict(params or {}))))
        try:
            response = self._responses[method].pop(0)
        except (KeyError, IndexError) as error:
            raise AssertionError(f"unexpected public RPC {method!r}") from error
        return deepcopy(response)


def _step_payload(
    observation: AgentObservation,
    *,
    accepted: bool = True,
    stale_reason: str | None = None,
) -> dict[str, Any]:
    return {
        "schema": SANITIZED_TRANSITION_SCHEMA,
        "observation": deepcopy(dict(observation)),
        "reward": 0.25,
        "reward_perspective_team_ref": TEAM_A,
        "reward_perspective_role": "attacker",
        "terminated": observation["result"]["terminal"],
        "truncated": False,
        "accepted": accepted,
        "stale_action": not accepted,
        "stale_reason": stale_reason,
    }


def _target_options() -> dict[str, Any]:
    return {
        "schema": "soc-spell-targets/1",
        "actor": _actor(),
        "spell_id": 99,
        "stale": False,
        "stale_reason": None,
        "spell": "FakeTwoTargetSpell",
        "target_count": 2,
        "target_index": 0,
        "target_type": "Tiles",
        "effect_type": "Summon",
        "selected_targets": [],
        "complete": False,
        "can_cast": False,
        "options_complete": True,
        "options": [{"x": 1, "y": 0}],
        "diagnostics": {
            "spell_validation_calls": 1,
            "spell_target_candidate_checks": 1,
            "search_nodes": 1,
        },
    }


def _scan_for_private_values(value: object, private_values: set[str]) -> None:
    if is_dataclass(value) and not isinstance(value, type):
        for field in fields(value):
            _scan_for_private_values(getattr(value, field.name), private_values)
        return
    if isinstance(value, Mapping):
        assert not {
            "control",
            "battle_identifier",
            "state_hash",
            "controller_session",
            "decision_token",
        }.intersection(value)
        for child in value.values():
            _scan_for_private_values(child, private_values)
        return
    if isinstance(value, (tuple, list)):
        for child in value:
            _scan_for_private_values(child, private_values)
        return
    if isinstance(value, str):
        assert value not in private_values
        assert not value.startswith(("ctl_", "dec_"))


def test_live_decision_calls_keep_one_private_session_and_retry_exactly_once() -> None:
    wire = _opaque_observation()
    nominal = policy_view(wire)
    client = _ScriptedClient(
        {
            "battle.observe": [wire],
            "battle.action_set": [_action_set()],
            "battle.step": [_step_payload(nominal)],
        }
    )
    client.failures["battle.action_set"] = 1
    client.failures["battle.step"] = 1
    environment = LiveBattleEnv(client)  # type: ignore[arg-type]

    observed = environment.observe()
    actions = environment.action_set()
    result = environment.step(actions.actions[0])

    assert observed == nominal
    assert "control" not in observed
    observe_call = client.private_calls[0]
    session = observe_call[1]["controller_session"]
    validate_controller_session(session)
    assert observe_call == (
        "battle.observe",
        {"controller_session": session},
        frozenset({"controller_session"}),
    )

    action_calls = [
        call for call in client.private_calls if call[0] == "battle.action_set"
    ]
    step_calls = [call for call in client.private_calls if call[0] == "battle.step"]
    assert len(action_calls) == 2
    assert len(step_calls) == 2
    assert action_calls[0] == action_calls[1]
    assert step_calls[0] == step_calls[1]
    for method, params, sensitive in (*action_calls, *step_calls):
        assert params["controller_session"] == session
        assert params["battle_identifier"] == wire["control"]["battle_identifier"]
        assert params["decision_token"] == wire["control"]["decision_token"]
        assert "expected" not in params
        assert "state_hash" not in params
        assert sensitive == frozenset({"controller_session", "decision_token"})
        if method == "battle.action_set":
            assert set(params) == {
                "controller_session",
                "battle_identifier",
                "decision_token",
            }
        else:
            assert set(params) == {
                "controller_session",
                "battle_identifier",
                "decision_token",
                "action",
            }

    private_values = {str(session), str(wire["control"]["decision_token"])}
    _scan_for_private_values(actions, private_values)
    _scan_for_private_values(result, private_values)
    assert private_values.isdisjoint(repr(environment).split())


def test_spell_targets_use_only_opaque_actor_and_private_lease_fields() -> None:
    wire = _opaque_observation()
    client = _ScriptedClient(
        {
            "battle.observe": [wire],
            "battle.spell_target_options": [_target_options()],
        }
    )
    environment = LiveBattleEnv(client)  # type: ignore[arg-type]
    environment.observe()

    result = environment.spell_target_options(_spell_choice(), [])

    assert result.team_ref == TEAM_A
    method, params, sensitive = client.private_calls[-1]
    assert method == "battle.spell_target_options"
    assert set(params) == {
        "controller_session",
        "battle_identifier",
        "decision_token",
        "team_ref",
        "commander_ref",
        "spell_id",
        "selected_targets",
    }
    assert params["team_ref"] == _spell_choice()["team_ref"]
    assert params["commander_ref"] == _spell_choice()["commander_ref"]
    assert sensitive == frozenset({"controller_session", "decision_token"})


def test_terminal_observation_synthesizes_empty_mask_without_action_lease_rpc() -> None:
    wire = _opaque_observation(terminal=True)
    client = _ScriptedClient({"battle.observe": [wire]})
    environment = LiveBattleEnv(client)  # type: ignore[arg-type]

    observation = environment.observe()
    action_set = environment.action_set()

    assert observation["result"]["terminal"] is True
    assert action_set.complete is True
    assert action_set.actions == ()
    assert action_set.spell_actions == ()
    assert action_set.troop_ref is None
    assert action_set.team_ref is None
    assert action_set.commander_ref is None
    assert [method for method, _, _ in client.private_calls] == ["battle.observe"]


def test_controller_restore_invalidates_lease_without_receiving_session_authority() -> None:
    wire = _opaque_observation()
    nominal = policy_view(wire)
    client = _ScriptedClient(
        {
            "battle.observe": [wire, wire],
            "battle.load_state": [wire],
            "battle.action_set": [_action_set()],
        }
    )
    environment = SimulationBattleEnv(client)  # type: ignore[arg-type]
    environment.observe()

    restored = environment.load_state("snapshot-test")
    action_set = environment.action_set()

    assert restored == nominal
    assert action_set.complete is True
    assert client.public_calls == [
        ("battle.load_state", {"snapshot_id": "snapshot-test"})
    ]
    assert "controller_session" not in client.public_calls[0][1]
    assert [call[0] for call in client.private_calls] == [
        "battle.observe",
        "battle.observe",
        "battle.action_set",
    ]


def test_step_parser_rejects_legacy_control_or_open_info_fields() -> None:
    wire = _opaque_observation()
    nominal = policy_view(wire)
    for field, value in (
        ("state_hash", "hidden"),
        ("decision_token", wire["control"]["decision_token"]),
        ("reward_perspective_team_id", 0),
        ("info", {}),
    ):
        malformed = _step_payload(nominal)
        malformed[field] = value
        client = _ScriptedClient(
            {"battle.observe": [wire], "battle.step": [malformed]}
        )
        environment = LiveBattleEnv(client)  # type: ignore[arg-type]
        environment.observe()
        with pytest.raises(ValueError, match="unsupported fields"):
            environment.step(_wait())


def test_lazy_live_refresh_surfaces_generic_stale_without_rewriting_transition() -> None:
    wire = _opaque_observation()
    settled = policy_view(wire)
    refreshed_wire = deepcopy(wire)
    refreshed_wire["teams"][0]["name"] = "A-visible-refresh"
    repeated_refresh = deepcopy(refreshed_wire)
    client = _ScriptedClient(
        {
            "battle.observe": [
                wire,
                refreshed_wire,
                repeated_refresh,
                repeated_refresh,
            ],
            "battle.action_set": [_action_set()],
            "battle.step": [_step_payload(settled)],
        }
    )
    low_level = LiveBattleEnv(client)  # type: ignore[arg-type]
    environment = AgentEnvironment(low_level, target_selectors={})

    environment.observe()
    legal = environment.legal_actions()
    accepted = environment.step(legal.actions[0])
    transition = accepted.transition
    assert transition is not None
    assert transition.next_observation == settled

    stale_mask = environment.legal_actions()
    assert stale_mask == LegalActionSet(
        actions=(),
        spell_actions=(),
        complete=False,
        incomplete_reasons=("decision_point_stale",),
    )
    assert transition.next_observation == settled
    assert environment.observe()["teams"][0]["name"] == "A-visible-refresh"


def test_isolated_refresh_mismatch_fails_closed_as_timing_violation() -> None:
    wire = _opaque_observation()
    settled = policy_view(wire)
    refreshed = deepcopy(wire)
    refreshed["teams"][0]["name"] = "unexpected-isolated-drift"
    client = _ScriptedClient(
        {
            "battle.sim.observe": [wire, refreshed],
            "battle.sim.action_set": [_action_set()],
            "battle.sim.step": [_step_payload(settled)],
        }
    )
    environment = IsolatedSimulationEnv(client, "sim-test")  # type: ignore[arg-type]

    environment.observe()
    action_set = environment.action_set()
    result = environment.step(action_set.actions[0])
    assert result.observation == settled

    with pytest.raises(ProtocolError, match="changed between settled step"):
        environment.action_set()
    refresh_call = client.private_calls[-1]
    assert refresh_call[0] == "battle.sim.observe"
    assert refresh_call[1]["simulation_id"] == "sim-test"


class _FirstAgent:
    def select_action(
        self, observation: AgentObservation, legal_actions: LegalActionSet
    ) -> Mapping[str, Any]:
        return legal_actions.actions[0]


def test_episode_runner_assigns_agents_and_rewards_by_semantic_role() -> None:
    wire = _opaque_observation()
    terminal = policy_view(_opaque_observation(terminal=True))
    client = _ScriptedClient(
        {
            "battle.observe": [wire],
            "battle.action_set": [_action_set()],
            "battle.step": [_step_payload(terminal)],
        }
    )
    environment = LiveBattleEnv(client)  # type: ignore[arg-type]
    episode = EpisodeRunner(
        environment,
        agents={"attacker": _FirstAgent()},
        target_selectors={},
        step_limit=2,
        stale_limit=1,
    ).run()

    assert episode.stop_reason == "terminated"
    assert len(episode.transitions) == 1
    transition = episode.transitions[0]
    assert transition.role == "attacker"
    assert transition.reward_perspective_role == "attacker"
    assert transition.team_ref == TEAM_A

    with pytest.raises(ValueError, match="battle role"):
        EpisodeRunner(
            environment,
            agents={TEAM_A: _FirstAgent()},  # type: ignore[dict-item]
            target_selectors={},
            step_limit=2,
            stale_limit=1,
        )


def test_episode_runner_records_live_successor_race_without_rewriting_step() -> None:
    wire = _opaque_observation()
    settled = policy_view(wire)
    refreshed = deepcopy(wire)
    refreshed["teams"][0]["name"] = "intervening-visible-progress"
    terminal = _opaque_observation(terminal=True)
    client = _ScriptedClient(
        {
            "battle.observe": [wire, refreshed, terminal],
            "battle.action_set": [_action_set()],
            "battle.step": [_step_payload(settled)],
        }
    )
    environment = LiveBattleEnv(client)  # type: ignore[arg-type]
    episode = EpisodeRunner(
        environment,
        agents={"attacker": _FirstAgent()},
        target_selectors={},
        step_limit=2,
        stale_limit=1,
    ).run()

    assert episode.stop_reason == "terminated"
    assert len(episode.transitions) == 1
    assert episode.transitions[0].next_observation == settled
    assert len(episode.stale_attempts) == 1
    assert episode.stale_attempts[0].phase == "decision_point"
    assert episode.stale_attempts[0].reason == "decision_point_stale"


def test_low_level_lazy_refresh_uses_closed_decision_stale_signal() -> None:
    wire = _opaque_observation()
    settled = owned_agent_observation(policy_view(wire))
    refreshed = deepcopy(wire)
    refreshed["turn"]["round"] += 1
    client = _ScriptedClient(
        {
            "battle.observe": [wire, refreshed],
            "battle.action_set": [_action_set()],
            "battle.step": [_step_payload(settled)],
        }
    )
    environment = LiveBattleEnv(client)  # type: ignore[arg-type]
    environment.observe()
    environment.action_set()
    environment.step(_wait())

    with pytest.raises(DecisionPointStaleError) as caught:
        environment.action_set()
    assert caught.value.reason == "decision_point_stale"
    assert "state" not in vars(caught.value)
