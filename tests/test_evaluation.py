from __future__ import annotations

import json
import math
from copy import deepcopy

import pytest

from soc_rl.evaluation import (
    EPISODE_ARTIFACT_SCHEMA,
    EVALUATION_ARTIFACT_SCHEMA,
    RUN_METADATA_SCHEMA,
    BattleSideMetrics,
    ComponentMetadata,
    GameRuntimeMetadata,
    LeagueMatch,
    RunMetadata,
    build_episode_artifact,
    build_evaluation_artifact,
    elo_expected_score,
    elo_update,
    league_match_from_episode,
    rate_league,
    rate_league_episodes,
    runtime_schema_versions,
    summarize_episodes,
    validate_episode_artifact,
    validate_evaluation_artifact,
    validate_run_metadata,
    wilson_interval,
)


def _metadata(*, run_id: str = "run-001", seed: int | None = 17) -> RunMetadata:
    return RunMetadata(
        run_id=run_id,
        environment=ComponentMetadata("soc-rl", "0.8.0-dev"),
        game=GameRuntimeMetadata(
            "Songs of Conquest",
            "1.10.4",
            "2022.3.62f3",
            "LinuxPlayer",
        ),
        bridge=ComponentMetadata("SocRlBridge", "0.8.0-dev"),
        schemas=runtime_schema_versions(),
        seed=seed,
    )


def _episode(
    episode_id: str,
    outcome: str,
    *,
    subject_id: str = "candidate",
    opponent_id: str = "baseline",
    subject_metrics: BattleSideMetrics | dict | None = None,
    opponent_metrics: BattleSideMetrics | dict | None = None,
    metadata: RunMetadata | None = None,
) -> dict:
    return build_episode_artifact(
        episode_id=episode_id,
        metadata=metadata or _metadata(),
        subject_id=subject_id,
        opponent_id=opponent_id,
        subject_role="attacker",
        opponent_role="defender",
        outcome=outcome,
        subject_metrics=subject_metrics,
        opponent_metrics=opponent_metrics,
    )


def test_run_metadata_round_trips_as_strict_json_contract():
    metadata = _metadata()
    artifact = metadata.to_dict()

    assert artifact["schema"] == RUN_METADATA_SCHEMA
    assert list(artifact["schemas"]) == sorted(artifact["schemas"])
    assert artifact["schemas"] == {
        "action": "soc-actions/1",
        "agent_episode": "soc-agent-episode/1",
        "agent_step_result": "soc-agent-step-result/1",
        "agent_transition": "soc-agent-transition/1",
        "evaluation": "soc-evaluation/1",
        "evaluation_episode": "soc-evaluation-episode/1",
        "legal_actions": "soc-agent-legal-actions/1",
        "legal_targets": "soc-agent-legal-targets/1",
        "observation": "soc-agent-observation/2",
        "opaque_battle_identity": "soc-opaque-battle-identity/1",
        "policy_environment": "soc-policy-environment/1",
        "protocol": "soc-rl/0.1",
        "run_metadata": "soc-run-metadata/1",
        "sanitized_transition": "soc-sanitized-transition-outcome/3",
        "spell_catalog": "soc-spell-catalog/1",
        "spell_targets": "soc-spell-targets/1",
        "troop_ability_catalog": "soc-troop-ability-catalog/1",
    }
    validate_run_metadata(json.loads(json.dumps(artifact)))
    assert RunMetadata.from_dict(artifact) == metadata


def test_run_metadata_from_runtime_captures_observed_identity_without_support_claims():
    metadata = RunMetadata.from_runtime(
        run_id="runtime-1",
        environment_name="research-env",
        environment_version="7",
        ping={
            "bridge": "SocRlBridge",
            "bridge_version": "0.8",
            "protocol": "soc-rl/0.1",
            "game_version": "1.10.4",
            "unity_version": "2022.3.62f3",
            "runtime_platform": "WindowsPlayer",
            "unrelated_future_ping_field": True,
        },
        schemas={"observation": "soc-battle/example"},
        seed=0,
    )

    assert metadata.game.version == "1.10.4"
    assert metadata.game.unity_version == "2022.3.62f3"
    assert metadata.game.runtime_platform == "WindowsPlayer"
    assert metadata.schemas == {
        "observation": "soc-battle/example",
        "protocol": "soc-rl/0.1",
    }
    assert metadata.seed == 0


@pytest.mark.parametrize(
    "missing",
    [
        "bridge",
        "bridge_version",
        "protocol",
        "game_version",
        "unity_version",
        "runtime_platform",
    ],
)
def test_run_metadata_from_runtime_requires_complete_runtime_identity(missing):
    ping = {
        "bridge": "SocRlBridge",
        "bridge_version": "0.8",
        "protocol": "soc-rl/0.1",
        "game_version": "1.10.4",
        "unity_version": "2022.3",
        "runtime_platform": "LinuxPlayer",
    }
    del ping[missing]

    with pytest.raises((TypeError, ValueError), match=missing):
        RunMetadata.from_runtime(
            run_id="runtime-1",
            environment_name="env",
            environment_version="1",
            ping=ping,
        )


def test_run_metadata_rejects_protocol_disagreement_and_unknown_contract_fields():
    with pytest.raises(ValueError, match="schemas.protocol"):
        RunMetadata.from_runtime(
            run_id="runtime-1",
            environment_name="env",
            environment_version="1",
            ping={
                "bridge": "bridge",
                "bridge_version": "1",
                "protocol": "protocol/2",
                "game_version": "game",
                "unity_version": "unity",
                "runtime_platform": "runtime",
            },
            schemas={"protocol": "protocol/1"},
        )

    artifact = _metadata().to_dict()
    artifact["host_url"] = "https://not-part-of-the-contract.invalid"
    with pytest.raises(ValueError, match="unsupported fields"):
        validate_run_metadata(artifact)


@pytest.mark.parametrize("value", [True, False])
def test_run_metadata_seed_rejects_bool_as_int(value):
    with pytest.raises(TypeError, match="seed"):
        RunMetadata(
            run_id="run",
            environment=ComponentMetadata("env", "1"),
            game=GameRuntimeMetadata("game", "1", "unity", "runtime"),
            bridge=ComponentMetadata("bridge", "1"),
            schemas={"observation": "schema/1"},
            seed=value,
        )


def test_episode_artifact_is_reward_independent_and_json_round_trippable():
    artifact = _episode(
        "episode-1",
        "win",
        subject_metrics={"units_before": 10, "units_remaining": 7},
        opponent_metrics=BattleSideMetrics(
            units_before=12,
            units_remaining=0,
            army_value_before=250.0,
            army_value_remaining=0.0,
        ),
    )

    assert artifact["schema"] == EPISODE_ARTIFACT_SCHEMA
    assert artifact["outcome"] == "win"
    assert "reward" not in artifact
    assert artifact["battle"]["subject"]["army_value_before"] is None
    validate_episode_artifact(json.loads(json.dumps(artifact)))


@pytest.mark.parametrize(
    "kwargs, error",
    [
        ({"subject_role": True}, "role"),
        ({"opponent_role": False}, "role"),
        ({"subject_role": "attacker", "opponent_role": "attacker"}, "must differ"),
        ({"outcome": "unknown"}, "outcome"),
        ({"episode_id": " episode "}, "whitespace"),
    ],
)
def test_episode_builder_rejects_ambiguous_control_fields(kwargs, error):
    inputs = {
        "episode_id": "episode",
        "metadata": _metadata(),
        "subject_id": "subject",
        "opponent_id": "opponent",
        "subject_role": "attacker",
        "opponent_role": "defender",
        "outcome": "draw",
    }
    inputs.update(kwargs)
    with pytest.raises((TypeError, ValueError), match=error):
        build_episode_artifact(**inputs)


@pytest.mark.parametrize(
    "kwargs, error",
    [
        ({"units_before": True, "units_remaining": 0}, "integer"),
        ({"units_before": 4, "units_remaining": None}, "both be null"),
        ({"units_before": 4, "units_remaining": 5}, "cannot exceed"),
        ({"army_value_before": math.nan, "army_value_remaining": 0}, "finite"),
        ({"army_value_before": 2, "army_value_remaining": False}, "number"),
        ({"army_value_before": 2, "army_value_remaining": 3}, "cannot exceed"),
    ],
)
def test_battle_side_metrics_strictly_validate_optional_pairs(kwargs, error):
    with pytest.raises((TypeError, ValueError), match=error):
        BattleSideMetrics(**kwargs)


def test_episode_validator_rejects_unknown_and_noncanonical_side_fields():
    artifact = _episode("episode-1", "draw")
    artifact["battle"]["subject"]["guessed_strength"] = 99
    with pytest.raises(ValueError, match="unsupported fields"):
        validate_episode_artifact(artifact)

    artifact = _episode("episode-1", "draw")
    del artifact["battle"]["opponent"]["units_before"]
    with pytest.raises(ValueError, match="missing required fields"):
        validate_episode_artifact(artifact)


def test_evaluation_aggregates_wdl_casualties_army_value_and_wilson_intervals():
    episodes = [
        _episode(
            "c",
            "loss",
            subject_metrics=BattleSideMetrics(10, 0, 100.0, 0.0),
            opponent_metrics=BattleSideMetrics(8, 4, 80.0, 45.0),
        ),
        _episode(
            "a",
            "win",
            subject_metrics=BattleSideMetrics(10, 7, 100.0, 70.0),
            opponent_metrics=BattleSideMetrics(8, 0, 80.0, 0.0),
        ),
        _episode(
            "b",
            "draw",
            subject_metrics=BattleSideMetrics(10, 2),
            opponent_metrics=BattleSideMetrics(8, 1),
        ),
    ]

    artifact = build_evaluation_artifact(
        evaluation_id="eval-1",
        metadata=_metadata(),
        subject_id="candidate",
        episodes=episodes,
    )
    metrics = artifact["metrics"]

    assert artifact["schema"] == EVALUATION_ARTIFACT_SCHEMA
    assert [episode["episode_id"] for episode in artifact["episodes"]] == [
        "a",
        "b",
        "c",
    ]
    assert (metrics["wins"], metrics["draws"], metrics["losses"]) == (1, 1, 1)
    assert metrics["rates"] == {
        "win": pytest.approx(1 / 3),
        "draw": pytest.approx(1 / 3),
        "loss": pytest.approx(1 / 3),
        "score": 0.5,
    }
    assert metrics["casualties"]["subject"] == {
        "samples": 3,
        "total_before": 30,
        "total_remaining": 9,
        "total_lost": 21,
        "mean_lost": 7.0,
        "fraction_samples": 3,
        "mean_loss_fraction": pytest.approx(0.7),
    }
    assert metrics["army_value"]["subject"]["samples"] == 2
    assert metrics["army_value"]["subject"]["total_lost"] == 130.0
    assert metrics["army_value"]["opponent"]["total_lost"] == 115.0
    assert metrics["intervals"]["win"]["method"] == "wilson"
    validate_evaluation_artifact(json.loads(json.dumps(artifact)))


def test_evaluation_metrics_are_deterministic_across_episode_input_order():
    episodes = [
        _episode("003", "loss", subject_metrics=BattleSideMetrics(3, 0, 0.3, 0.0)),
        _episode("001", "win", subject_metrics=BattleSideMetrics(3, 2, 0.1, 0.1)),
        _episode("002", "win", subject_metrics=BattleSideMetrics(3, 1, 0.2, 0.1)),
    ]

    forward = summarize_episodes(episodes)
    reverse = summarize_episodes(reversed(episodes))

    assert forward == reverse


def test_missing_optional_battle_metrics_remain_explicitly_unavailable():
    metrics = summarize_episodes([_episode("a", "win"), _episode("b", "loss")])

    for category in ("casualties", "army_value"):
        for side in ("subject", "opponent"):
            assert metrics[category][side] == {
                "samples": 0,
                "total_before": None,
                "total_remaining": None,
                "total_lost": None,
                "mean_lost": None,
                "fraction_samples": 0,
                "mean_loss_fraction": None,
            }


def test_zero_starting_value_does_not_invent_a_loss_fraction():
    metrics = summarize_episodes(
        [
            _episode(
                "empty-side",
                "loss",
                subject_metrics=BattleSideMetrics(0, 0, 0.0, 0.0),
            )
        ]
    )

    assert metrics["casualties"]["subject"]["fraction_samples"] == 0
    assert metrics["casualties"]["subject"]["mean_loss_fraction"] is None
    assert metrics["army_value"]["subject"]["fraction_samples"] == 0


def test_evaluation_rejects_duplicate_ids_metadata_or_subject_mismatch():
    first = _episode("same", "win")
    duplicate = _episode("same", "loss")
    with pytest.raises(ValueError, match="unique"):
        build_evaluation_artifact(
            evaluation_id="eval",
            metadata=_metadata(),
            subject_id="candidate",
            episodes=[first, duplicate],
        )

    with pytest.raises(ValueError, match="unique"):
        summarize_episodes([first, duplicate])

    other_run = _episode("other", "loss", metadata=_metadata(run_id="other"))
    with pytest.raises(ValueError, match="metadata"):
        build_evaluation_artifact(
            evaluation_id="eval",
            metadata=_metadata(),
            subject_id="candidate",
            episodes=[first, other_run],
        )

    other_subject = _episode("other", "loss", subject_id="different")
    with pytest.raises(ValueError, match="subject"):
        build_evaluation_artifact(
            evaluation_id="eval",
            metadata=_metadata(),
            subject_id="candidate",
            episodes=[first, other_subject],
        )


def test_evaluation_validator_detects_reordering_and_metric_tampering():
    artifact = build_evaluation_artifact(
        evaluation_id="eval",
        metadata=_metadata(),
        subject_id="candidate",
        episodes=[_episode("a", "win"), _episode("b", "loss")],
    )
    reordered = deepcopy(artifact)
    reordered["episodes"].reverse()
    with pytest.raises(ValueError, match="sorted"):
        validate_evaluation_artifact(reordered)

    tampered = deepcopy(artifact)
    tampered["metrics"]["wins"] = 2
    tampered["metrics"]["losses"] = 0
    with pytest.raises(ValueError, match="embedded episodes"):
        validate_evaluation_artifact(tampered)

    tampered_interval = deepcopy(artifact)
    tampered_interval["metrics"]["intervals"]["win"]["upper"] = 1.0
    with pytest.raises(ValueError, match="Wilson inputs"):
        validate_evaluation_artifact(tampered_interval)


def test_evaluation_validator_rejects_bool_as_counts_even_when_equal_to_ints():
    artifact = build_evaluation_artifact(
        evaluation_id="eval",
        metadata=_metadata(),
        subject_id="candidate",
        episodes=[_episode("a", "win")],
    )
    artifact["metrics"]["wins"] = True
    with pytest.raises(TypeError, match="wins"):
        validate_evaluation_artifact(artifact)


def test_wilson_interval_matches_known_reference_and_handles_boundaries():
    interval = wilson_interval(56, 100)
    assert interval.lower == pytest.approx(0.4622810, abs=1e-6)
    assert interval.upper == pytest.approx(0.6532797, abs=1e-6)

    none = wilson_interval(0, 10)
    all_success = wilson_interval(10, 10)
    assert none.lower == 0.0
    assert 0.0 < none.upper < 1.0
    assert 0.0 < all_success.lower < 1.0
    assert all_success.upper == 1.0


@pytest.mark.parametrize(
    "successes,trials,confidence,error",
    [
        (True, 1, 0.95, TypeError),
        (0, False, 0.95, TypeError),
        (2, 1, 0.95, ValueError),
        (0, 0, 0.95, ValueError),
        (0, 1, True, TypeError),
        (0, 1, math.nan, ValueError),
        (0, 1, 1.0, ValueError),
    ],
)
def test_wilson_interval_rejects_invalid_inputs(successes, trials, confidence, error):
    with pytest.raises(error):
        wilson_interval(successes, trials, confidence=confidence)


def test_elo_expectation_and_update_are_simultaneous_and_zero_sum():
    assert elo_expected_score(1000, 1000) == 0.5
    assert elo_expected_score(1200, 1000) == pytest.approx(0.7597469)

    update = elo_update(1000, 1000, 1.0, k_factor=32)
    assert update.updated_a == 1016.0
    assert update.updated_b == 984.0
    assert update.delta_a == -update.delta_b
    assert update.updated_a + update.updated_b == 2000.0

    draw = elo_update(1200, 1000, 0.5)
    assert draw.updated_a < 1200
    assert draw.updated_b > 1000


def test_elo_expectation_is_stable_for_extreme_finite_rating_differences():
    assert elo_expected_score(1e300, -1e300) == 1.0
    assert elo_expected_score(-1e300, 1e300) == 0.0


@pytest.mark.parametrize(
    "call",
    [
        lambda: elo_expected_score(True, 1000),
        lambda: elo_expected_score(1000, math.inf),
        lambda: elo_expected_score(1000, 1000, scale=False),
        lambda: elo_update(1000, 1000, True),
        lambda: elo_update(1000, 1000, 1.1),
        lambda: elo_update(1000, 1000, 1, k_factor=0),
    ],
)
def test_elo_utilities_reject_bool_nonfinite_and_out_of_range_numbers(call):
    with pytest.raises((TypeError, ValueError)):
        call()


def test_elo_update_rejects_a_finite_input_that_would_overflow_the_rating():
    with pytest.raises(ValueError, match="updated rating_a"):
        elo_update(1.79e308, 1.79e308, 1.0, k_factor=1e308)


def test_league_rates_ordered_matches_and_reports_wdl_records():
    standings = rate_league(
        [
            LeagueMatch("alpha", "beta", "win"),
            LeagueMatch("alpha", "gamma", "draw"),
            LeagueMatch("beta", "gamma", "loss"),
        ],
        initial_ratings={"observer": 900},
    )
    by_id = {entry.participant_id: entry for entry in standings}

    assert by_id["alpha"].played == 2
    assert (by_id["alpha"].wins, by_id["alpha"].draws, by_id["alpha"].losses) == (
        1,
        1,
        0,
    )
    assert (by_id["beta"].wins, by_id["beta"].draws, by_id["beta"].losses) == (0, 0, 2)
    assert by_id["gamma"].played == 2
    assert by_id["observer"].played == 0
    assert list(standings) == sorted(
        standings, key=lambda item: (-item.rating, item.participant_id)
    )


def test_league_episode_adapter_uses_subject_perspective_and_stable_id_order():
    win = _episode("b", "win", subject_id="alpha", opponent_id="beta")
    loss = _episode("a", "loss", subject_id="alpha", opponent_id="gamma")

    match = league_match_from_episode(win)
    assert match == LeagueMatch("alpha", "beta", "win")
    from_episodes = rate_league_episodes([win, loss])
    explicit_sorted = rate_league(
        [LeagueMatch("alpha", "gamma", "loss"), LeagueMatch("alpha", "beta", "win")]
    )
    assert from_episodes == explicit_sorted


def test_league_rejects_self_matches_and_bool_ratings():
    with pytest.raises(ValueError, match="distinct"):
        LeagueMatch("mirror", "mirror", "draw")
    with pytest.raises(TypeError, match="initial_ratings"):
        rate_league([], initial_ratings={"agent": True})
    with pytest.raises(TypeError, match="ordered"):
        rate_league({LeagueMatch("a", "b", "draw")})


def test_contracts_reject_non_string_object_field_names_cleanly():
    artifact = _metadata().to_dict()
    artifact[1] = "invalid JSON object key"
    with pytest.raises(TypeError, match="field names"):
        validate_run_metadata(artifact)
