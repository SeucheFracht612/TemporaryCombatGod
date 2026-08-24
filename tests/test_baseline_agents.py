from __future__ import annotations

from copy import deepcopy

import pytest

from soc_rl.agents import HeuristicAgent, RandomAgent
from soc_rl.fake_bridge import FakeBattle
from soc_rl.observation import AgentObservationError, policy_view
from soc_rl.protocol import BattleActionSet


def _normalized_action_set(raw: dict) -> BattleActionSet:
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


def _decision_point(
    *,
    battle: FakeBattle | None = None,
    actions: list[dict] | None = None,
    spell_actions: list[dict] | None = None,
) -> tuple[dict, BattleActionSet]:
    battle = battle or FakeBattle()
    observation = battle.observe()
    raw = battle.action_set()
    if actions is not None:
        raw["actions"] = deepcopy(actions)
    if spell_actions is not None:
        raw["spell_actions"] = deepcopy(spell_actions)
    raw["concrete_count"] = len(raw["actions"])
    raw["spell_action_count"] = len(raw["spell_actions"])
    raw["count"] = raw["concrete_count"] + raw["spell_action_count"]
    return observation, _normalized_action_set(raw)


def test_random_agent_is_seed_reproducible_over_full_action_set() -> None:
    observation, action_set = _decision_point()
    first = RandomAgent(seed=947)
    second = RandomAgent(seed=947)

    first_sequence = [first.select_action(observation, action_set) for _ in range(20)]
    second_sequence = [second.select_action(observation, action_set) for _ in range(20)]

    assert first_sequence == second_sequence
    assert {item["type"] for item in first_sequence} <= {
        "attack",
        "use_troop_ability",
        "end_turn",
        "cast_spell_choice",
    }


def test_random_agent_accepts_factorized_choice_without_fabricating_targets() -> None:
    battle = FakeBattle()
    choice = battle.spell_choice()
    source = [choice]

    selected = RandomAgent(seed=1).choose_action(source)

    assert selected == choice
    assert selected["type"] == "cast_spell_choice"
    assert "targets" not in selected
    selected["targeting"]["target_count"] = 99
    assert source[0]["targeting"]["target_count"] == 2


@pytest.mark.parametrize("seed", [True, False, 1.5, "1"])
def test_random_agent_rejects_non_integer_seeds(seed: object) -> None:
    with pytest.raises(TypeError, match="seed must be an integer or None"):
        RandomAgent(seed=seed)  # type: ignore[arg-type]


def test_random_agent_compatibility_helper_validates_every_decision() -> None:
    with pytest.raises(TypeError, match=r"decisions\[0\] must be an object"):
        RandomAgent(0).choose_action([None])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="unsupported battle action type"):
        RandomAgent(0).choose_action([{"type": "internal_ai_command"}])
    with pytest.raises(RuntimeError, match="no legal actions"):
        RandomAgent(0).choose_action([])


def test_heuristic_prefers_attack_against_visible_enemy_over_empty_tile() -> None:
    battle = FakeBattle()
    enemy_attack = battle.legal_actions()[0]
    empty_attack = deepcopy(enemy_attack)
    empty_attack["target"] = {"x": 1, "y": 0}
    observation, action_set = _decision_point(
        battle=battle,
        actions=[empty_attack, enemy_attack],
        spell_actions=[],
    )

    selected = HeuristicAgent().select_action(observation, action_set)

    assert selected == enemy_attack


def test_heuristic_move_uses_only_visible_enemy_position() -> None:
    battle = FakeBattle()
    actor = battle.action_set()["actor"]
    common = {
        "type": "move",
        "troop_ref": actor["troop_ref"],
        "team_ref": actor["team_ref"],
    }
    farther = {**common, "to": {"x": 0, "y": 0}}
    closer = {**common, "to": {"x": 1, "y": 0}}
    end_turn = battle.legal_actions()[-1]
    observation, action_set = _decision_point(
        battle=battle,
        actions=[farther, end_turn, closer],
        spell_actions=[],
    )

    selected = HeuristicAgent().select_action(observation, action_set)

    assert selected == closer


def test_heuristic_returns_factorized_choice_unchanged_when_it_is_best() -> None:
    battle = FakeBattle()
    choice = battle.spell_choice()
    observation, action_set = _decision_point(
        battle=battle,
        actions=[battle.legal_actions()[-1]],
        spell_actions=[choice],
    )

    selected = HeuristicAgent().select_action(observation, action_set)

    assert selected == choice
    assert "targets" not in selected


def test_heuristic_prefers_immediately_concrete_spell_to_factorized_choice() -> None:
    battle = FakeBattle()
    choice = battle.spell_choice()
    concrete = {
        "type": "cast_spell",
        "team_ref": choice["team_ref"],
        "commander_ref": choice["commander_ref"],
        "spell": choice["spell"],
        "spell_id": 101,
        "targets": [{"x": 2, "y": 0}],
    }
    observation, action_set = _decision_point(
        battle=battle,
        actions=[concrete],
        spell_actions=[choice],
    )

    selected = HeuristicAgent().select_action(observation, action_set)

    assert selected == concrete


@pytest.mark.parametrize("agent", [RandomAgent(3), HeuristicAgent()])
def test_baselines_fail_closed_on_incomplete_action_set(agent: object) -> None:
    observation, action_set = _decision_point()
    raw = deepcopy(action_set.raw)
    raw["complete"] = False
    raw["incomplete_reasons"] = ["spell_metadata_unavailable"]
    incomplete = _normalized_action_set(raw)

    with pytest.raises(RuntimeError, match="incomplete action set"):
        agent.select_action(observation, incomplete)  # type: ignore[attr-defined]


@pytest.mark.parametrize("agent", [RandomAgent(3), HeuristicAgent()])
def test_baselines_reject_actor_and_normalized_contract_mismatches(agent: object) -> None:
    observation, action_set = _decision_point()
    other_raw = FakeBattle().action_set()
    other_action_set = _normalized_action_set(other_raw)
    with pytest.raises(ValueError, match="active actor disagree"):
        agent.select_action(observation, other_action_set)  # type: ignore[attr-defined]

    forged = deepcopy(action_set)
    forged.raw["actions"] = deepcopy(forged.raw["actions"][:-1])
    forged.raw["concrete_count"] = len(forged.raw["actions"])
    forged.raw["count"] = (
        forged.raw["concrete_count"] + forged.raw["spell_action_count"]
    )
    with pytest.raises(ValueError, match=r"BattleActionSet\.actions disagrees"):
        agent.select_action(observation, forged)  # type: ignore[attr-defined]


@pytest.mark.parametrize("agent", [RandomAgent(5), HeuristicAgent()])
def test_baselines_reject_hidden_semantic_metadata(agent: object) -> None:
    observation, action_set = _decision_point()
    observation["battle"]["ai_state"] = {"chosen_target": 1}

    with pytest.raises(AgentObservationError, match="details redacted"):
        agent.select_action(observation, action_set)  # type: ignore[attr-defined]


@pytest.mark.parametrize("agent", [RandomAgent(5), HeuristicAgent()])
def test_baselines_integrate_with_exact_policy_projection(agent: object) -> None:
    observation, action_set = _decision_point()
    projected = policy_view(observation)

    assert "control" not in projected
    assert "completeness" not in projected
    assert "complete" not in projected["result"]["casualties"]
    assert all(
        "complete" not in team
        for team in projected["result"]["casualties"]["teams"]
    )
    selected = agent.select_action(observation, action_set)  # type: ignore[attr-defined]
    assert selected in [*action_set.actions, *action_set.spell_actions]


def test_baseline_returns_owned_nested_action_copy() -> None:
    battle = FakeBattle()
    attack = battle.legal_actions()[0]
    observation, action_set = _decision_point(
        battle=battle, actions=[attack], spell_actions=[]
    )

    selected = HeuristicAgent().select_action(observation, action_set)
    selected["target"]["x"] = 99

    assert action_set.actions[0]["target"]["x"] == 2
    assert action_set.raw["actions"][0]["target"]["x"] == 2
