from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from soc_rl.env import IsolatedSimulationEnv, LiveBattleEnv, SimulationBattleEnv
from soc_rl.fake_bridge import FakeBattle
from soc_rl.observation import policy_view


class StaticClient:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, params))
        return deepcopy(self.result)

    def call_private(
        self,
        method: str,
        params: dict[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        assert sensitive_fields
        self.calls.append((method, deepcopy(params)))
        if method.endswith(".observe"):
            return FakeBattle().observe()
        return deepcopy(self.result)


def _valid_status() -> dict[str, Any]:
    actor = FakeBattle().action_set()["actor"]
    return {
        "schema": "soc-battle-status/1",
        "battle_identifier": "battle-1",
        "state_hash": "state-hash",
        "is_active": True,
        "is_finalized": False,
        "round": 2,
        "turn": 3,
        "actor": deepcopy(actor),
        "board": {"width": 12, "height": 10},
    }


def _valid_step() -> dict[str, Any]:
    battle = FakeBattle()
    return battle.step(battle.legal_actions()[0])


def _valid_action() -> dict[str, Any]:
    return FakeBattle().action_set()["actions"][0]


def _live_and_isolated(result: Any):
    return (
        LiveBattleEnv(StaticClient(result)),  # type: ignore[arg-type]
        IsolatedSimulationEnv(  # type: ignore[arg-type]
            StaticClient(result), "simulation-1"
        ),
    )


def test_live_and_isolated_status_share_strict_parser() -> None:
    raw = _valid_status()
    for env in _live_and_isolated(raw):
        status = env.status()
        assert status.battle_identifier == "battle-1"
        assert status.state_hash == "state-hash"
        assert status.active is True
        assert status.finalized is False
        assert status.current_troop_ref == raw["actor"]["troop_ref"]
        assert status.current_team_ref == raw["actor"]["team_ref"]
        assert status.current_commander_ref == raw["actor"]["commander_ref"]
        assert status.round == 2
        assert status.turn == 3


@pytest.mark.parametrize(
    ("path", "value", "error"),
    [
        (("battle_identifier",), 123, TypeError),
        (("state_hash",), False, TypeError),
        (("is_active",), "true", TypeError),
        (("is_finalized",), 0, TypeError),
        (("round",), True, TypeError),
        (("turn",), "3", TypeError),
        (("actor", "troop_ref"), "7", ValueError),
        (("actor", "team_ref"), False, TypeError),
        (("actor", "commander_ref"), 7, TypeError),
        (("board", "width"), "12", TypeError),
    ],
)
def test_status_rejects_coercible_field_types_on_all_paths(
    path: tuple[str, ...], value: Any, error: type[Exception]
) -> None:
    raw = _valid_status()
    target = raw
    for component in path[:-1]:
        target = target[component]
    target[path[-1]] = value

    for env in _live_and_isolated(raw):
        with pytest.raises(error):
            env.status()


def test_status_requires_coherent_actor_identity() -> None:
    raw = _valid_status()
    raw["actor"]["team_ref"] = None

    for env in _live_and_isolated(raw):
        with pytest.raises(ValueError, match="inconsistent nullability"):
            env.status()


def test_live_and_isolated_step_share_closed_stale_parser() -> None:
    raw = _valid_step()
    raw["accepted"] = False
    raw["stale_action"] = True
    raw["stale_reason"] = "decision_point_stale"

    for env in _live_and_isolated(raw):
        result = env.step(_valid_action())
        assert result.accepted is False
        assert result.stale_action is True
        assert result.stale_reason == "decision_point_stale"
        assert not hasattr(result, "info")


def test_step_parser_rejects_unknown_stale_reason_and_reward_perspective() -> None:
    raw = _valid_step()
    raw.update(
        accepted=False,
        stale_action=True,
        stale_reason="MissingMethodException: SecretMember",
    )
    for env in _live_and_isolated(raw):
        with pytest.raises(ValueError, match="unsupported battle-step stale reason"):
            env.step(_valid_action())

    raw = _valid_step()
    raw["reward_perspective_team_ref"] = "0"
    for env in _live_and_isolated(raw):
        with pytest.raises(ValueError, match="team_ref"):
            env.step(_valid_action())


@pytest.mark.parametrize(
    ("field", "value", "error", "message"),
    [
        ("reward", True, TypeError, "reward must be a real number"),
        ("reward", "0.0", TypeError, "reward must be a real number"),
        ("reward", float("nan"), ValueError, "reward must be finite"),
        ("reward", float("inf"), ValueError, "reward must be finite"),
        ("reward", 10**400, ValueError, "reward must be finite"),
        ("terminated", 0, TypeError, "terminated must be a boolean"),
        ("terminated", "false", TypeError, "terminated must be a boolean"),
        ("truncated", 1, TypeError, "truncated must be a boolean"),
    ],
)
def test_step_rejects_coercible_and_nonfinite_core_fields_on_all_paths(
    field: str, value: Any, error: type[Exception], message: str
) -> None:
    raw = _valid_step()
    raw[field] = value

    for env in _live_and_isolated(raw):
        with pytest.raises(error, match=message):
            env.step(_valid_action())


@pytest.mark.parametrize("accepted", [0, 1, "false", None])
def test_step_requires_exact_accepted_boolean(accepted: Any) -> None:
    raw = _valid_step()
    raw["accepted"] = accepted

    for env in _live_and_isolated(raw):
        with pytest.raises(TypeError, match="accepted must be a boolean"):
            env.step(_valid_action())


def test_missing_step_accepted_flag_fails_closed() -> None:
    raw = _valid_step()
    raw.pop("accepted")

    for env in _live_and_isolated(raw):
        with pytest.raises(ValueError, match="missing required fields.*accepted"):
            env.step(_valid_action())


@pytest.mark.parametrize(
    ("terminated", "observation_terminal"),
    [(True, False), (False, True)],
)
def test_step_termination_must_match_observation_result(
    terminated: bool, observation_terminal: bool
) -> None:
    raw = _valid_step()
    if observation_terminal:
        battle = FakeBattle()
        battle.b_hp = 0
        raw["observation"] = policy_view(battle.observe())
        attacker = next(
            team for team in raw["observation"]["teams"] if team["role"] == "attacker"
        )
        raw["reward_perspective_team_ref"] = attacker["team_ref"]
        raw["reward_perspective_role"] = "attacker"
    raw["terminated"] = terminated

    for env in _live_and_isolated(raw):
        with pytest.raises(
            ValueError,
            match=r"terminated disagrees with its observation",
        ):
            env.step(_valid_action())


def test_step_cannot_be_both_terminated_and_truncated() -> None:
    battle = FakeBattle()
    battle.b_hp = 0
    raw = _valid_step()
    raw["observation"] = policy_view(battle.observe())
    attacker = next(
        team for team in raw["observation"]["teams"] if team["role"] == "attacker"
    )
    raw["reward_perspective_team_ref"] = attacker["team_ref"]
    raw["reward_perspective_role"] = "attacker"
    raw["terminated"] = True
    raw["truncated"] = True

    for env in _live_and_isolated(raw):
        with pytest.raises(ValueError, match="cannot terminate and truncate"):
            env.step(_valid_action())


@pytest.mark.parametrize(
    ("accepted", "stale_action", "stale_reason", "message"),
    [
        (True, True, "state_hash_changed", "must be opposites"),
        (False, False, None, "must be opposites"),
        (False, True, None, "presence must agree with stale_action"),
        (True, False, "state_hash_changed", "presence must agree with stale_action"),
    ],
)
def test_step_acceptance_and_staleness_flags_must_be_coherent(
    accepted: bool,
    stale_action: bool,
    stale_reason: str | None,
    message: str,
) -> None:
    raw = _valid_step()
    raw.update(
        accepted=accepted,
        stale_action=stale_action,
        stale_reason=stale_reason,
    )

    for env in _live_and_isolated(raw):
        with pytest.raises(ValueError, match=message):
            env.step(_valid_action())


@pytest.mark.parametrize("stale_action", [0, 1, "false", None])
def test_step_requires_exact_stale_action_boolean(stale_action: Any) -> None:
    raw = _valid_step()
    raw["stale_action"] = stale_action

    for env in _live_and_isolated(raw):
        with pytest.raises(TypeError, match="stale_action must be a boolean"):
            env.step(_valid_action())


def test_missing_step_stale_action_flag_fails_closed() -> None:
    raw = _valid_step()
    raw.pop("stale_action")

    for env in _live_and_isolated(raw):
        with pytest.raises(ValueError, match="missing required fields.*stale_action"):
            env.step(_valid_action())


def test_terminal_stale_rejection_and_nonterminal_truncation_are_valid() -> None:
    terminal_battle = FakeBattle()
    terminal_battle.a_hp = 0
    terminal_raw = terminal_battle.step(_valid_action())

    truncated_battle = FakeBattle()
    truncated_battle.turn = truncated_battle.turn_limit - 1
    end_turn = next(
        action
        for action in truncated_battle.legal_actions()
        if action["type"] == "end_turn"
    )
    truncated_raw = truncated_battle.step(end_turn)

    for raw in (terminal_raw, truncated_raw):
        for env in _live_and_isolated(raw):
            parsed = env.step(_valid_action())
            assert parsed.terminated is raw["terminated"]
            assert parsed.truncated is raw["truncated"]
            assert parsed.accepted is raw["accepted"]


def test_attached_and_isolated_branch_steps_use_common_step_parser() -> None:
    raw = {
        "step": _valid_step(),
        "snapshot_id": "snapshot-1",
        "base_state_hash": "base-hash",
        "simulation_id": "simulation-1",
        "entry_state_hash": "entry-hash",
        "branch_base_state_hash": "base-hash",
        "base_restored": True,
        "rng_state_restored": True,
        "presentation_suppressed": True,
        "source_live_unchanged": True,
        "source_live_json_unchanged": True,
        "source_live_bacteria_unchanged": True,
        "source_live_rng_unchanged": True,
        "rng_semantics": "fixed_hidden_rng_exact_replay",
    }
    raw["step"]["reward"] = "0.0"
    action = _valid_action()

    attached = SimulationBattleEnv(StaticClient(raw))  # type: ignore[arg-type]
    isolated = IsolatedSimulationEnv(  # type: ignore[arg-type]
        StaticClient(raw), "simulation-1"
    )
    for env in (attached, isolated):
        with pytest.raises(TypeError, match="reward must be a real number"):
            env.simulate_step("snapshot-1", action)


def test_branch_control_flags_are_not_truthiness_coerced() -> None:
    raw = {
        "step": _valid_step(),
        "snapshot_id": "snapshot-1",
        "base_state_hash": "base-hash",
        "simulation_id": "simulation-1",
        "entry_state_hash": "entry-hash",
        "branch_base_state_hash": "base-hash",
        "base_restored": "true",
        "rng_state_restored": True,
        "presentation_suppressed": True,
        "source_live_unchanged": True,
        "source_live_json_unchanged": True,
        "source_live_bacteria_unchanged": True,
        "source_live_rng_unchanged": True,
        "rng_semantics": "fixed_hidden_rng_exact_replay",
    }
    action = _valid_action()

    attached = SimulationBattleEnv(StaticClient(raw))  # type: ignore[arg-type]
    isolated = IsolatedSimulationEnv(  # type: ignore[arg-type]
        StaticClient(raw), "simulation-1"
    )
    for env in (attached, isolated):
        with pytest.raises(TypeError, match="base_restored must be a boolean"):
            env.simulate_step("snapshot-1", action)
