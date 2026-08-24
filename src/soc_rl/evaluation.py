from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from statistics import NormalDist
from types import MappingProxyType
from typing import Any, Literal

from .actions import ACTION_SCHEMA, SPELL_TARGET_SCHEMA
from .agents.contracts import (
    AGENT_EPISODE_SCHEMA,
    AGENT_STEP_RESULT_SCHEMA,
    AGENT_TRANSITION_SCHEMA,
    LEGAL_ACTION_SET_SCHEMA,
    LEGAL_TARGET_OPTIONS_SCHEMA,
    POLICY_ENVIRONMENT_SCHEMA,
)
from .battle_role import BattleRole, validate_battle_role
from .engine_state import SANITIZED_TRANSITION_SCHEMA
from .observation import (
    AGENT_OBSERVATION_SCHEMA,
    SPELL_CATALOG_SCHEMA,
    TROOP_ABILITY_CATALOG_SCHEMA,
)
from .opaque_identity import OPAQUE_BATTLE_IDENTITY_SCHEMA
from .protocol import PROTOCOL_VERSION

RUN_METADATA_SCHEMA = "soc-run-metadata/1"
EPISODE_ARTIFACT_SCHEMA = "soc-evaluation-episode/1"
EVALUATION_ARTIFACT_SCHEMA = "soc-evaluation/1"

BattleOutcome = Literal["win", "draw", "loss"]
_BATTLE_OUTCOMES = frozenset(("win", "draw", "loss"))


@dataclass(frozen=True, slots=True)
class ComponentMetadata:
    """Stable name/version identity for an environment or bridge component."""

    name: str
    version: str

    def __post_init__(self) -> None:
        _nonempty_string(self.name, "component.name")
        _nonempty_string(self.version, "component.version")

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "version": self.version}


@dataclass(frozen=True, slots=True)
class GameRuntimeMetadata:
    """Observed game/runtime identity, without making a support claim."""

    name: str
    version: str
    unity_version: str
    runtime_platform: str

    def __post_init__(self) -> None:
        _nonempty_string(self.name, "game.name")
        _nonempty_string(self.version, "game.version")
        _nonempty_string(self.unity_version, "game.unity_version")
        _nonempty_string(self.runtime_platform, "game.runtime_platform")

    def to_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "version": self.version,
            "unity_version": self.unity_version,
            "runtime_platform": self.runtime_platform,
        }


@dataclass(frozen=True, slots=True)
class RunMetadata:
    """Reusable runtime metadata shared by evaluation and replay artifacts.

    This type deliberately contains no episode, action, reward, scenario, or
    hosting fields.  Artifact-specific contracts embed its JSON representation.
    """

    run_id: str
    environment: ComponentMetadata
    game: GameRuntimeMetadata
    bridge: ComponentMetadata
    schemas: Mapping[str, str]
    seed: int | None = None

    def __post_init__(self) -> None:
        _nonempty_string(self.run_id, "run_metadata.run_id")
        if not isinstance(self.environment, ComponentMetadata):
            raise TypeError("run_metadata.environment must be ComponentMetadata")
        if not isinstance(self.game, GameRuntimeMetadata):
            raise TypeError("run_metadata.game must be GameRuntimeMetadata")
        if not isinstance(self.bridge, ComponentMetadata):
            raise TypeError("run_metadata.bridge must be ComponentMetadata")
        if self.seed is not None:
            _non_bool_int(self.seed, "run_metadata.seed")
        object.__setattr__(
            self,
            "schemas",
            MappingProxyType(_schema_versions(self.schemas, "run_metadata.schemas")),
        )

    @classmethod
    def from_runtime(
        cls,
        *,
        run_id: str,
        environment_name: str,
        environment_version: str,
        ping: Mapping[str, Any],
        schemas: Mapping[str, str] | None = None,
        seed: int | None = None,
        game_name: str = "Songs of Conquest",
    ) -> RunMetadata:
        """Build metadata from the public bridge ping response.

        ``runtime_platform`` records what ran; it does not imply that the
        platform or game build is certified or supported.
        """

        if not isinstance(ping, Mapping):
            raise TypeError("ping must be an object")
        protocol = _nonempty_string(ping.get("protocol"), "ping.protocol")
        schema_versions = (
            runtime_schema_versions()
            if schemas is None
            else _schema_versions(schemas, "schemas")
        )
        schema_protocol = schema_versions.get("protocol")
        if schema_protocol is not None and schema_protocol != protocol:
            raise ValueError(
                "schemas.protocol must match the protocol reported by bridge ping"
            )
        schema_versions["protocol"] = protocol
        return cls(
            run_id=run_id,
            environment=ComponentMetadata(environment_name, environment_version),
            game=GameRuntimeMetadata(
                name=game_name,
                version=_nonempty_string(ping.get("game_version"), "ping.game_version"),
                unity_version=_nonempty_string(
                    ping.get("unity_version"), "ping.unity_version"
                ),
                runtime_platform=_nonempty_string(
                    ping.get("runtime_platform"), "ping.runtime_platform"
                ),
            ),
            bridge=ComponentMetadata(
                name=_nonempty_string(ping.get("bridge"), "ping.bridge"),
                version=_nonempty_string(
                    ping.get("bridge_version"), "ping.bridge_version"
                ),
            ),
            schemas=schema_versions,
            seed=seed,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> RunMetadata:
        raw = _mapping(value, "run_metadata")
        _exact_keys(
            raw,
            required={
                "schema",
                "run_id",
                "environment",
                "game",
                "bridge",
                "schemas",
                "seed",
            },
            path="run_metadata",
        )
        if raw["schema"] != RUN_METADATA_SCHEMA:
            raise ValueError(
                f"unsupported run metadata schema: {raw['schema']!r}; "
                f"expected {RUN_METADATA_SCHEMA!r}"
            )
        environment = _component_from_dict(
            raw["environment"], "run_metadata.environment"
        )
        bridge = _component_from_dict(raw["bridge"], "run_metadata.bridge")
        game_raw = _mapping(raw["game"], "run_metadata.game")
        _exact_keys(
            game_raw,
            required={"name", "version", "unity_version", "runtime_platform"},
            path="run_metadata.game",
        )
        seed = raw["seed"]
        if seed is not None:
            _non_bool_int(seed, "run_metadata.seed")
        return cls(
            run_id=_nonempty_string(raw["run_id"], "run_metadata.run_id"),
            environment=environment,
            game=GameRuntimeMetadata(
                name=_nonempty_string(game_raw["name"], "run_metadata.game.name"),
                version=_nonempty_string(
                    game_raw["version"], "run_metadata.game.version"
                ),
                unity_version=_nonempty_string(
                    game_raw["unity_version"], "run_metadata.game.unity_version"
                ),
                runtime_platform=_nonempty_string(
                    game_raw["runtime_platform"],
                    "run_metadata.game.runtime_platform",
                ),
            ),
            bridge=bridge,
            schemas=_schema_versions(raw["schemas"], "run_metadata.schemas"),
            seed=seed,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": RUN_METADATA_SCHEMA,
            "run_id": self.run_id,
            "environment": self.environment.to_dict(),
            "game": self.game.to_dict(),
            "bridge": self.bridge.to_dict(),
            "schemas": dict(self.schemas),
            "seed": self.seed,
        }


@dataclass(frozen=True, slots=True)
class BattleSideMetrics:
    """Optional, directly observed before/remaining values for one battle side."""

    units_before: int | None = None
    units_remaining: int | None = None
    army_value_before: float | None = None
    army_value_remaining: float | None = None

    def __post_init__(self) -> None:
        units_before, units_remaining = _optional_count_pair(
            self.units_before,
            self.units_remaining,
            "battle_side.units",
        )
        value_before, value_remaining = _optional_number_pair(
            self.army_value_before,
            self.army_value_remaining,
            "battle_side.army_value",
        )
        object.__setattr__(self, "units_before", units_before)
        object.__setattr__(self, "units_remaining", units_remaining)
        object.__setattr__(self, "army_value_before", value_before)
        object.__setattr__(self, "army_value_remaining", value_remaining)

    @classmethod
    def from_dict(
        cls,
        value: Mapping[str, Any],
        *,
        path: str = "battle_side",
        allow_missing: bool = False,
    ) -> BattleSideMetrics:
        raw = _mapping(value, path)
        fields = {
            "units_before",
            "units_remaining",
            "army_value_before",
            "army_value_remaining",
        }
        _exact_keys(
            raw,
            required=set() if allow_missing else fields,
            optional=fields if allow_missing else set(),
            path=path,
        )
        return cls(
            units_before=raw.get("units_before"),
            units_remaining=raw.get("units_remaining"),
            army_value_before=raw.get("army_value_before"),
            army_value_remaining=raw.get("army_value_remaining"),
        )

    def to_dict(self) -> dict[str, int | float | None]:
        return {
            "units_before": self.units_before,
            "units_remaining": self.units_remaining,
            "army_value_before": self.army_value_before,
            "army_value_remaining": self.army_value_remaining,
        }


@dataclass(frozen=True, slots=True)
class BinomialConfidenceInterval:
    method: str
    confidence: float
    successes: int
    trials: int
    lower: float
    upper: float

    def __post_init__(self) -> None:
        if self.method != "wilson":
            raise ValueError("confidence interval method must be 'wilson'")
        _validate_binomial_counts(self.successes, self.trials)
        _confidence(self.confidence)
        lower = _probability(self.lower, "confidence_interval.lower")
        upper = _probability(self.upper, "confidence_interval.upper")
        if lower > upper:
            raise ValueError("confidence interval lower cannot exceed upper")

    def to_dict(self) -> dict[str, int | float | str]:
        return {
            "method": self.method,
            "confidence": self.confidence,
            "successes": self.successes,
            "trials": self.trials,
            "lower": self.lower,
            "upper": self.upper,
        }


@dataclass(frozen=True, slots=True)
class EloUpdate:
    rating_a: float
    rating_b: float
    expected_a: float
    expected_b: float
    score_a: float
    score_b: float
    delta_a: float
    delta_b: float
    updated_a: float
    updated_b: float

    def __post_init__(self) -> None:
        rating_a = _finite_number(self.rating_a, "elo_update.rating_a")
        rating_b = _finite_number(self.rating_b, "elo_update.rating_b")
        expected_a = _probability(self.expected_a, "elo_update.expected_a")
        expected_b = _probability(self.expected_b, "elo_update.expected_b")
        score_a = _probability(self.score_a, "elo_update.score_a")
        score_b = _probability(self.score_b, "elo_update.score_b")
        delta_a = _finite_number(self.delta_a, "elo_update.delta_a")
        delta_b = _finite_number(self.delta_b, "elo_update.delta_b")
        updated_a = _finite_number(self.updated_a, "elo_update.updated_a")
        updated_b = _finite_number(self.updated_b, "elo_update.updated_b")
        if expected_b != 1.0 - expected_a:
            raise ValueError("elo_update expected scores must sum to one")
        if score_b != 1.0 - score_a:
            raise ValueError("elo_update scores must sum to one")
        if delta_b != -delta_a:
            raise ValueError("elo_update deltas must be zero-sum")
        if updated_a != rating_a + delta_a or updated_b != rating_b + delta_b:
            raise ValueError(
                "elo_update updated ratings must match ratings plus deltas"
            )

    def to_dict(self) -> dict[str, float]:
        return {
            "rating_a": self.rating_a,
            "rating_b": self.rating_b,
            "expected_a": self.expected_a,
            "expected_b": self.expected_b,
            "score_a": self.score_a,
            "score_b": self.score_b,
            "delta_a": self.delta_a,
            "delta_b": self.delta_b,
            "updated_a": self.updated_a,
            "updated_b": self.updated_b,
        }


@dataclass(frozen=True, slots=True)
class LeagueMatch:
    participant_a: str
    participant_b: str
    outcome_a: BattleOutcome

    def __post_init__(self) -> None:
        _nonempty_string(self.participant_a, "league_match.participant_a")
        _nonempty_string(self.participant_b, "league_match.participant_b")
        if self.participant_a == self.participant_b:
            raise ValueError("a league match requires two distinct participants")
        _battle_outcome(self.outcome_a, "league_match.outcome_a")

    @property
    def score_a(self) -> float:
        return _outcome_score(self.outcome_a)


@dataclass(frozen=True, slots=True)
class LeagueStanding:
    participant_id: str
    rating: float
    played: int
    wins: int
    draws: int
    losses: int

    def __post_init__(self) -> None:
        _nonempty_string(self.participant_id, "league_standing.participant_id")
        _finite_number(self.rating, "league_standing.rating")
        played = _nonnegative_int(self.played, "league_standing.played")
        wins = _nonnegative_int(self.wins, "league_standing.wins")
        draws = _nonnegative_int(self.draws, "league_standing.draws")
        losses = _nonnegative_int(self.losses, "league_standing.losses")
        if wins + draws + losses != played:
            raise ValueError("league_standing W/D/L counts must sum to played")

    def to_dict(self) -> dict[str, int | float | str]:
        return {
            "participant_id": self.participant_id,
            "rating": self.rating,
            "played": self.played,
            "wins": self.wins,
            "draws": self.draws,
            "losses": self.losses,
        }


def runtime_schema_versions() -> dict[str, str]:
    """Return the public contract versions known to this Python runtime."""

    return {
        "action": ACTION_SCHEMA,
        "agent_episode": AGENT_EPISODE_SCHEMA,
        "agent_step_result": AGENT_STEP_RESULT_SCHEMA,
        "agent_transition": AGENT_TRANSITION_SCHEMA,
        "evaluation": EVALUATION_ARTIFACT_SCHEMA,
        "evaluation_episode": EPISODE_ARTIFACT_SCHEMA,
        "legal_actions": LEGAL_ACTION_SET_SCHEMA,
        "legal_targets": LEGAL_TARGET_OPTIONS_SCHEMA,
        "observation": AGENT_OBSERVATION_SCHEMA,
        "opaque_battle_identity": OPAQUE_BATTLE_IDENTITY_SCHEMA,
        "policy_environment": POLICY_ENVIRONMENT_SCHEMA,
        "protocol": PROTOCOL_VERSION,
        "run_metadata": RUN_METADATA_SCHEMA,
        "sanitized_transition": SANITIZED_TRANSITION_SCHEMA,
        "spell_catalog": SPELL_CATALOG_SCHEMA,
        "spell_targets": SPELL_TARGET_SCHEMA,
        "troop_ability_catalog": TROOP_ABILITY_CATALOG_SCHEMA,
    }


def validate_run_metadata(value: Mapping[str, Any]) -> None:
    RunMetadata.from_dict(value)


def build_episode_artifact(
    *,
    episode_id: str,
    metadata: RunMetadata | Mapping[str, Any],
    subject_id: str,
    opponent_id: str,
    subject_role: BattleRole,
    opponent_role: BattleRole,
    outcome: BattleOutcome,
    subject_metrics: BattleSideMetrics | Mapping[str, Any] | None = None,
    opponent_metrics: BattleSideMetrics | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one canonical completed-battle episode artifact.

    The outcome is always from the subject's perspective and is independent of
    any reward signal.  Optional casualty and army-value inputs are recorded
    only when a complete before/remaining pair is supplied.
    """

    run_metadata = _run_metadata(metadata)
    episode_id = _nonempty_string(episode_id, "episode.episode_id")
    subject_id = _nonempty_string(subject_id, "episode.participants.subject.id")
    opponent_id = _nonempty_string(opponent_id, "episode.participants.opponent.id")
    subject_role = validate_battle_role(subject_role)
    opponent_role = validate_battle_role(opponent_role)
    if subject_role == opponent_role:
        raise ValueError("episode subject and opponent roles must differ")
    outcome = _battle_outcome(outcome, "episode.outcome")
    subject_side = _side_metrics(subject_metrics, "episode.battle.subject")
    opponent_side = _side_metrics(opponent_metrics, "episode.battle.opponent")
    return {
        "schema": EPISODE_ARTIFACT_SCHEMA,
        "episode_id": episode_id,
        "metadata": run_metadata.to_dict(),
        "participants": {
            "subject": {"id": subject_id, "role": subject_role},
            "opponent": {"id": opponent_id, "role": opponent_role},
        },
        "outcome": outcome,
        "battle": {
            "subject": subject_side.to_dict(),
            "opponent": opponent_side.to_dict(),
        },
    }


def validate_episode_artifact(value: Mapping[str, Any]) -> None:
    raw = _mapping(value, "episode")
    _exact_keys(
        raw,
        required={
            "schema",
            "episode_id",
            "metadata",
            "participants",
            "outcome",
            "battle",
        },
        path="episode",
    )
    if raw["schema"] != EPISODE_ARTIFACT_SCHEMA:
        raise ValueError(
            f"unsupported episode schema: {raw['schema']!r}; "
            f"expected {EPISODE_ARTIFACT_SCHEMA!r}"
        )
    _nonempty_string(raw["episode_id"], "episode.episode_id")
    RunMetadata.from_dict(_mapping(raw["metadata"], "episode.metadata"))
    participants = _mapping(raw["participants"], "episode.participants")
    _exact_keys(
        participants,
        required={"subject", "opponent"},
        path="episode.participants",
    )
    subject = _participant(participants["subject"], "episode.participants.subject")
    opponent = _participant(participants["opponent"], "episode.participants.opponent")
    if subject["role"] == opponent["role"]:
        raise ValueError("episode subject and opponent roles must differ")
    _battle_outcome(raw["outcome"], "episode.outcome")
    battle = _mapping(raw["battle"], "episode.battle")
    _exact_keys(battle, required={"subject", "opponent"}, path="episode.battle")
    BattleSideMetrics.from_dict(
        _mapping(battle["subject"], "episode.battle.subject"),
        path="episode.battle.subject",
    )
    BattleSideMetrics.from_dict(
        _mapping(battle["opponent"], "episode.battle.opponent"),
        path="episode.battle.opponent",
    )


def summarize_episodes(
    episodes: Iterable[Mapping[str, Any]],
    *,
    subject_id: str | None = None,
    confidence: float = 0.95,
) -> dict[str, Any]:
    """Return deterministic W/D/L, casualty, and army-value metrics.

    Episodes are canonicalized and sorted by ``episode_id`` before floating
    reductions, so results do not depend on the caller's iterable order.
    """

    confidence = _confidence(confidence)
    canonical = _canonical_episodes(episodes)
    if not canonical:
        raise ValueError("at least one episode is required")
    _require_unique_episode_ids(canonical)
    inferred_subject = canonical[0]["participants"]["subject"]["id"]
    subject_id = (
        inferred_subject
        if subject_id is None
        else _nonempty_string(subject_id, "subject_id")
    )
    for episode in canonical:
        if episode["participants"]["subject"]["id"] != subject_id:
            raise ValueError("all episodes must use the evaluation subject_id")

    outcomes = [episode["outcome"] for episode in canonical]
    wins = outcomes.count("win")
    draws = outcomes.count("draw")
    losses = outcomes.count("loss")
    count = len(canonical)
    rates = {
        "win": wins / count,
        "draw": draws / count,
        "loss": losses / count,
        "score": (wins + 0.5 * draws) / count,
    }
    return {
        "episodes": count,
        "wins": wins,
        "draws": draws,
        "losses": losses,
        "rates": rates,
        "intervals": {
            "win": wilson_interval(wins, count, confidence=confidence).to_dict(),
            "draw": wilson_interval(draws, count, confidence=confidence).to_dict(),
            "loss": wilson_interval(losses, count, confidence=confidence).to_dict(),
        },
        "casualties": {
            side: _resource_summary(canonical, side, "units", integer=True)
            for side in ("subject", "opponent")
        },
        "army_value": {
            side: _resource_summary(canonical, side, "army_value", integer=False)
            for side in ("subject", "opponent")
        },
    }


def build_evaluation_artifact(
    *,
    evaluation_id: str,
    metadata: RunMetadata | Mapping[str, Any],
    subject_id: str,
    episodes: Iterable[Mapping[str, Any]],
    confidence: float = 0.95,
) -> dict[str, Any]:
    run_metadata = _run_metadata(metadata)
    evaluation_id = _nonempty_string(evaluation_id, "evaluation.evaluation_id")
    subject_id = _nonempty_string(subject_id, "evaluation.subject_id")
    confidence = _confidence(confidence)
    canonical = _canonical_episodes(episodes)
    if not canonical:
        raise ValueError("evaluation requires at least one episode")
    ids = [episode["episode_id"] for episode in canonical]
    if len(ids) != len(set(ids)):
        raise ValueError("evaluation episode_id values must be unique")
    for episode in canonical:
        if RunMetadata.from_dict(episode["metadata"]) != run_metadata:
            raise ValueError("episode metadata must match evaluation metadata")
        if episode["participants"]["subject"]["id"] != subject_id:
            raise ValueError("episode subject id must match evaluation subject_id")
    return {
        "schema": EVALUATION_ARTIFACT_SCHEMA,
        "evaluation_id": evaluation_id,
        "metadata": run_metadata.to_dict(),
        "subject_id": subject_id,
        "confidence": confidence,
        "episodes": canonical,
        "metrics": summarize_episodes(
            canonical,
            subject_id=subject_id,
            confidence=confidence,
        ),
    }


def validate_evaluation_artifact(value: Mapping[str, Any]) -> None:
    raw = _mapping(value, "evaluation")
    _exact_keys(
        raw,
        required={
            "schema",
            "evaluation_id",
            "metadata",
            "subject_id",
            "confidence",
            "episodes",
            "metrics",
        },
        path="evaluation",
    )
    if raw["schema"] != EVALUATION_ARTIFACT_SCHEMA:
        raise ValueError(
            f"unsupported evaluation schema: {raw['schema']!r}; "
            f"expected {EVALUATION_ARTIFACT_SCHEMA!r}"
        )
    _nonempty_string(raw["evaluation_id"], "evaluation.evaluation_id")
    metadata = RunMetadata.from_dict(_mapping(raw["metadata"], "evaluation.metadata"))
    subject_id = _nonempty_string(raw["subject_id"], "evaluation.subject_id")
    confidence = _confidence(raw["confidence"])
    episodes_raw = raw["episodes"]
    if not isinstance(episodes_raw, list):
        raise TypeError("evaluation.episodes must be a list")
    canonical = _canonical_episodes(episodes_raw)
    if not canonical:
        raise ValueError("evaluation requires at least one episode")
    ids = [episode["episode_id"] for episode in canonical]
    input_ids = [episode["episode_id"] for episode in episodes_raw]
    if input_ids != ids:
        raise ValueError("evaluation episodes must be sorted by episode_id")
    if len(ids) != len(set(ids)):
        raise ValueError("evaluation episode_id values must be unique")
    for episode in canonical:
        if RunMetadata.from_dict(episode["metadata"]) != metadata:
            raise ValueError("episode metadata must match evaluation metadata")
        if episode["participants"]["subject"]["id"] != subject_id:
            raise ValueError("episode subject id must match evaluation subject_id")
    metrics = _mapping(raw["metrics"], "evaluation.metrics")
    _validate_evaluation_metrics(metrics)
    expected = summarize_episodes(
        canonical,
        subject_id=subject_id,
        confidence=confidence,
    )
    if metrics != expected:
        raise ValueError("evaluation.metrics do not match the embedded episodes")


def wilson_interval(
    successes: int,
    trials: int,
    *,
    confidence: float = 0.95,
) -> BinomialConfidenceInterval:
    """Compute a two-sided Wilson score interval without a SciPy dependency."""

    successes, trials = _validate_binomial_counts(successes, trials)
    confidence = _confidence(confidence)
    quantile = (1.0 + confidence) / 2.0
    if quantile >= 1.0:
        raise ValueError("confidence is too close to 1 to represent a finite interval")
    z = NormalDist().inv_cdf(quantile)
    try:
        sample_size = float(trials)
        probability = successes / trials
    except OverflowError as exc:
        raise ValueError(
            "trials are too large for finite confidence calculations"
        ) from exc
    if not math.isfinite(sample_size) or not math.isfinite(probability):
        raise ValueError("binomial counts must support finite confidence calculations")
    z_squared = z * z
    denominator = 1.0 + z_squared / sample_size
    center = (probability + z_squared / (2.0 * sample_size)) / denominator
    radius = (
        z
        * math.sqrt(
            probability * (1.0 - probability) / sample_size
            + z_squared / (4.0 * sample_size * sample_size)
        )
        / denominator
    )
    return BinomialConfidenceInterval(
        method="wilson",
        confidence=confidence,
        successes=successes,
        trials=trials,
        # The closed-form calculation can leave a few positive/negative ulps at
        # the mathematical 0/1 boundaries.  Canonicalize those exact cases so
        # serialized evidence is stable and never suggests impossible support.
        lower=0.0 if successes == 0 else max(0.0, center - radius),
        upper=1.0 if successes == trials else min(1.0, center + radius),
    )


def elo_expected_score(
    rating: float,
    opponent_rating: float,
    *,
    scale: float = 400.0,
) -> float:
    """Return a numerically stable base-10 Elo expectation."""

    rating = _finite_number(rating, "rating")
    opponent_rating = _finite_number(opponent_rating, "opponent_rating")
    scale = _positive_number(scale, "scale")
    exponent = math.log(10.0) * (opponent_rating - rating) / scale
    if exponent >= 0.0:
        inverse = math.exp(-exponent)
        return inverse / (1.0 + inverse)
    forward = math.exp(exponent)
    return 1.0 / (1.0 + forward)


def elo_update(
    rating_a: float,
    rating_b: float,
    score_a: float,
    *,
    k_factor: float = 32.0,
    scale: float = 400.0,
) -> EloUpdate:
    """Apply one simultaneous, zero-sum Elo update."""

    rating_a = _finite_number(rating_a, "rating_a")
    rating_b = _finite_number(rating_b, "rating_b")
    score_a = _probability(score_a, "score_a")
    k_factor = _positive_number(k_factor, "k_factor")
    scale = _positive_number(scale, "scale")
    expected_a = elo_expected_score(rating_a, rating_b, scale=scale)
    delta_a = _finite_number(k_factor * (score_a - expected_a), "Elo delta")
    updated_a = _finite_number(rating_a + delta_a, "updated rating_a")
    updated_b = _finite_number(rating_b - delta_a, "updated rating_b")
    return EloUpdate(
        rating_a=rating_a,
        rating_b=rating_b,
        expected_a=expected_a,
        expected_b=1.0 - expected_a,
        score_a=score_a,
        score_b=1.0 - score_a,
        delta_a=delta_a,
        delta_b=-delta_a,
        updated_a=updated_a,
        updated_b=updated_b,
    )


def league_match_from_episode(value: Mapping[str, Any]) -> LeagueMatch:
    validate_episode_artifact(value)
    participants = value["participants"]
    return LeagueMatch(
        participant_a=participants["subject"]["id"],
        participant_b=participants["opponent"]["id"],
        outcome_a=value["outcome"],
    )


def rate_league(
    matches: Iterable[LeagueMatch],
    *,
    initial_ratings: Mapping[str, float] | None = None,
    default_rating: float = 1000.0,
    k_factor: float = 32.0,
    scale: float = 400.0,
) -> tuple[LeagueStanding, ...]:
    """Rate an explicitly ordered match sequence and return stable standings.

    Elo is sequence-dependent by definition.  This function preserves the
    caller's match order and makes the final ordering deterministic by rating,
    then participant id.
    """

    if isinstance(matches, (str, bytes, Mapping, set, frozenset)):
        raise TypeError("matches must be an explicitly ordered iterable of LeagueMatch")
    match_list = list(matches)
    for index, match in enumerate(match_list):
        if not isinstance(match, LeagueMatch):
            raise TypeError(f"matches[{index}] must be LeagueMatch")
    default_rating = _finite_number(default_rating, "default_rating")
    k_factor = _positive_number(k_factor, "k_factor")
    scale = _positive_number(scale, "scale")

    ratings: dict[str, float] = {}
    if initial_ratings is not None:
        if not isinstance(initial_ratings, Mapping):
            raise TypeError("initial_ratings must be an object")
        for raw_id, raw_rating in initial_ratings.items():
            participant_id = _nonempty_string(raw_id, "initial_ratings participant id")
            ratings[participant_id] = _finite_number(
                raw_rating, f"initial_ratings[{participant_id!r}]"
            )

    records: dict[str, dict[str, int]] = {
        participant_id: {"wins": 0, "draws": 0, "losses": 0}
        for participant_id in ratings
    }
    for match in match_list:
        for participant_id in (match.participant_a, match.participant_b):
            ratings.setdefault(participant_id, default_rating)
            records.setdefault(participant_id, {"wins": 0, "draws": 0, "losses": 0})
        update = elo_update(
            ratings[match.participant_a],
            ratings[match.participant_b],
            match.score_a,
            k_factor=k_factor,
            scale=scale,
        )
        ratings[match.participant_a] = update.updated_a
        ratings[match.participant_b] = update.updated_b
        if match.outcome_a == "win":
            records[match.participant_a]["wins"] += 1
            records[match.participant_b]["losses"] += 1
        elif match.outcome_a == "loss":
            records[match.participant_a]["losses"] += 1
            records[match.participant_b]["wins"] += 1
        else:
            records[match.participant_a]["draws"] += 1
            records[match.participant_b]["draws"] += 1

    standings = [
        LeagueStanding(
            participant_id=participant_id,
            rating=rating,
            played=sum(records[participant_id].values()),
            wins=records[participant_id]["wins"],
            draws=records[participant_id]["draws"],
            losses=records[participant_id]["losses"],
        )
        for participant_id, rating in ratings.items()
    ]
    return tuple(
        sorted(standings, key=lambda item: (-item.rating, item.participant_id))
    )


def rate_league_episodes(
    episodes: Iterable[Mapping[str, Any]],
    **kwargs: Any,
) -> tuple[LeagueStanding, ...]:
    """Rate artifacts in canonical ``episode_id`` order."""

    canonical = _canonical_episodes(episodes)
    _require_unique_episode_ids(canonical)
    return rate_league(
        (league_match_from_episode(episode) for episode in canonical),
        **kwargs,
    )


def _canonical_episodes(
    episodes: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if isinstance(episodes, (str, bytes, Mapping)):
        raise TypeError("episodes must be an iterable of episode objects")
    result: list[dict[str, Any]] = []
    for index, episode in enumerate(episodes):
        if not isinstance(episode, Mapping):
            raise TypeError(f"episodes[{index}] must be an object")
        validate_episode_artifact(episode)
        participants = episode["participants"]
        battle = episode["battle"]
        result.append(
            build_episode_artifact(
                episode_id=episode["episode_id"],
                metadata=episode["metadata"],
                subject_id=participants["subject"]["id"],
                opponent_id=participants["opponent"]["id"],
                subject_role=participants["subject"]["role"],
                opponent_role=participants["opponent"]["role"],
                outcome=episode["outcome"],
                subject_metrics=battle["subject"],
                opponent_metrics=battle["opponent"],
            )
        )
    return sorted(result, key=lambda episode: episode["episode_id"])


def _resource_summary(
    episodes: list[dict[str, Any]],
    side: str,
    prefix: str,
    *,
    integer: bool,
) -> dict[str, Any]:
    values: list[tuple[int | float, int | float]] = []
    for episode in episodes:
        metrics = episode["battle"][side]
        before = metrics[f"{prefix}_before"]
        remaining = metrics[f"{prefix}_remaining"]
        if before is not None:
            values.append((before, remaining))
    if not values:
        return {
            "samples": 0,
            "total_before": None,
            "total_remaining": None,
            "total_lost": None,
            "mean_lost": None,
            "fraction_samples": 0,
            "mean_loss_fraction": None,
        }

    losses: list[int | float]
    if integer:
        total_before: int | float = sum(int(before) for before, _ in values)
        total_remaining: int | float = sum(int(remaining) for _, remaining in values)
        losses = [int(before) - int(remaining) for before, remaining in values]
    else:
        total_before = _finite_sum(
            (float(before) for before, _ in values),
            f"{prefix} total_before",
        )
        total_remaining = _finite_sum(
            (float(remaining) for _, remaining in values),
            f"{prefix} total_remaining",
        )
        losses = [float(before) - float(remaining) for before, remaining in values]
    total_lost = total_before - total_remaining
    fractions = [
        (before - remaining) / before for before, remaining in values if before > 0
    ]
    return {
        "samples": len(values),
        "total_before": total_before,
        "total_remaining": total_remaining,
        "total_lost": total_lost,
        "mean_lost": _finite_sum(
            (float(loss) for loss in losses),
            f"{prefix} total loss",
        )
        / len(losses),
        "fraction_samples": len(fractions),
        "mean_loss_fraction": (
            _finite_sum(fractions, f"{prefix} loss fractions") / len(fractions)
            if fractions
            else None
        ),
    }


def _require_unique_episode_ids(episodes: list[dict[str, Any]]) -> None:
    ids = [episode["episode_id"] for episode in episodes]
    if len(ids) != len(set(ids)):
        raise ValueError("episode_id values must be unique")


def _validate_evaluation_metrics(value: Mapping[str, Any]) -> None:
    _exact_keys(
        value,
        required={
            "episodes",
            "wins",
            "draws",
            "losses",
            "rates",
            "intervals",
            "casualties",
            "army_value",
        },
        path="evaluation.metrics",
    )
    episodes = _positive_int(value["episodes"], "evaluation.metrics.episodes")
    counts = [
        _nonnegative_int(value[name], f"evaluation.metrics.{name}")
        for name in ("wins", "draws", "losses")
    ]
    if sum(counts) != episodes:
        raise ValueError("evaluation W/D/L counts must sum to episodes")
    rates = _mapping(value["rates"], "evaluation.metrics.rates")
    _exact_keys(
        rates,
        required={"win", "draw", "loss", "score"},
        path="evaluation.metrics.rates",
    )
    for name in ("win", "draw", "loss", "score"):
        _probability(rates[name], f"evaluation.metrics.rates.{name}")
    intervals = _mapping(value["intervals"], "evaluation.metrics.intervals")
    _exact_keys(
        intervals, required={"win", "draw", "loss"}, path="evaluation.metrics.intervals"
    )
    for name in ("win", "draw", "loss"):
        interval = _mapping(intervals[name], f"evaluation.metrics.intervals.{name}")
        _validate_interval(interval, f"evaluation.metrics.intervals.{name}")
    for category, integer in (("casualties", True), ("army_value", False)):
        sides = _mapping(value[category], f"evaluation.metrics.{category}")
        _exact_keys(
            sides,
            required={"subject", "opponent"},
            path=f"evaluation.metrics.{category}",
        )
        for side in ("subject", "opponent"):
            _validate_resource_summary(
                _mapping(sides[side], f"evaluation.metrics.{category}.{side}"),
                f"evaluation.metrics.{category}.{side}",
                integer=integer,
            )


def _validate_interval(value: Mapping[str, Any], path: str) -> None:
    _exact_keys(
        value,
        required={"method", "confidence", "successes", "trials", "lower", "upper"},
        path=path,
    )
    successes, trials = _validate_binomial_counts(value["successes"], value["trials"])
    confidence = _confidence(value["confidence"])
    if value["method"] != "wilson":
        raise ValueError(f"{path}.method must be 'wilson'")
    _probability(value["lower"], f"{path}.lower")
    _probability(value["upper"], f"{path}.upper")
    expected = wilson_interval(successes, trials, confidence=confidence).to_dict()
    if value != expected:
        raise ValueError(f"{path} does not match its Wilson inputs")


def _validate_resource_summary(
    value: Mapping[str, Any], path: str, *, integer: bool
) -> None:
    _exact_keys(
        value,
        required={
            "samples",
            "total_before",
            "total_remaining",
            "total_lost",
            "mean_lost",
            "fraction_samples",
            "mean_loss_fraction",
        },
        path=path,
    )
    samples = _nonnegative_int(value["samples"], f"{path}.samples")
    fraction_samples = _nonnegative_int(
        value["fraction_samples"], f"{path}.fraction_samples"
    )
    if fraction_samples > samples:
        raise ValueError(f"{path}.fraction_samples cannot exceed samples")
    measured = ("total_before", "total_remaining", "total_lost", "mean_lost")
    if samples == 0:
        if any(value[name] is not None for name in measured):
            raise ValueError(f"{path} totals must be null when samples is zero")
        if fraction_samples != 0 or value["mean_loss_fraction"] is not None:
            raise ValueError(f"{path} fraction metrics must be empty without samples")
        return
    before: int | float
    remaining: int | float
    lost: int | float
    if integer:
        before = _nonnegative_int(value["total_before"], f"{path}.total_before")
        remaining = _nonnegative_int(
            value["total_remaining"], f"{path}.total_remaining"
        )
        lost = _nonnegative_int(value["total_lost"], f"{path}.total_lost")
    else:
        before = _nonnegative_number(value["total_before"], f"{path}.total_before")
        remaining = _nonnegative_number(
            value["total_remaining"], f"{path}.total_remaining"
        )
        lost = _nonnegative_number(value["total_lost"], f"{path}.total_lost")
    if remaining > before or lost != before - remaining:
        raise ValueError(f"{path} before/remaining/lost totals disagree")
    _nonnegative_number(value["mean_lost"], f"{path}.mean_lost")
    if fraction_samples == 0:
        if value["mean_loss_fraction"] is not None:
            raise ValueError(
                f"{path}.mean_loss_fraction must be null without fractions"
            )
    else:
        _probability(value["mean_loss_fraction"], f"{path}.mean_loss_fraction")


def _run_metadata(value: RunMetadata | Mapping[str, Any]) -> RunMetadata:
    if isinstance(value, RunMetadata):
        return value
    return RunMetadata.from_dict(_mapping(value, "metadata"))


def _component_from_dict(value: Any, path: str) -> ComponentMetadata:
    raw = _mapping(value, path)
    _exact_keys(raw, required={"name", "version"}, path=path)
    return ComponentMetadata(
        _nonempty_string(raw["name"], f"{path}.name"),
        _nonempty_string(raw["version"], f"{path}.version"),
    )


def _side_metrics(
    value: BattleSideMetrics | Mapping[str, Any] | None,
    path: str,
) -> BattleSideMetrics:
    if value is None:
        return BattleSideMetrics()
    if isinstance(value, BattleSideMetrics):
        return value
    return BattleSideMetrics.from_dict(
        _mapping(value, path), path=path, allow_missing=True
    )


def _participant(value: Any, path: str) -> dict[str, str]:
    raw = _mapping(value, path)
    _exact_keys(raw, required={"id", "role"}, path=path)
    return {
        "id": _nonempty_string(raw["id"], f"{path}.id"),
        "role": validate_battle_role(raw["role"]),
    }


def _optional_count_pair(
    before: Any, remaining: Any, path: str
) -> tuple[int | None, int | None]:
    if (before is None) != (remaining is None):
        raise ValueError(
            f"{path}_before and {path}_remaining must both be null or integers"
        )
    if before is None:
        return None, None
    before = _nonnegative_int(before, f"{path}_before")
    remaining = _nonnegative_int(remaining, f"{path}_remaining")
    if remaining > before:
        raise ValueError(f"{path}_remaining cannot exceed {path}_before")
    return before, remaining


def _optional_number_pair(
    before: Any, remaining: Any, path: str
) -> tuple[float | None, float | None]:
    if (before is None) != (remaining is None):
        raise ValueError(
            f"{path}_before and {path}_remaining must both be null or numbers"
        )
    if before is None:
        return None, None
    before = _nonnegative_number(before, f"{path}_before")
    remaining = _nonnegative_number(remaining, f"{path}_remaining")
    if remaining > before:
        raise ValueError(f"{path}_remaining cannot exceed {path}_before")
    return before, remaining


def _schema_versions(value: Any, path: str) -> dict[str, str]:
    raw = _mapping(value, path)
    if not raw:
        raise ValueError(f"{path} must not be empty")
    result: dict[str, str] = {}
    for raw_name, raw_version in raw.items():
        name = _nonempty_string(raw_name, f"{path} key")
        version = _nonempty_string(raw_version, f"{path}[{name!r}]")
        result[name] = version
    return dict(sorted(result.items()))


def _validate_binomial_counts(successes: Any, trials: Any) -> tuple[int, int]:
    successes = _nonnegative_int(successes, "successes")
    trials = _positive_int(trials, "trials")
    if successes > trials:
        raise ValueError("successes cannot exceed trials")
    return successes, trials


def _finite_sum(values: Iterable[float], path: str) -> float:
    try:
        result = math.fsum(values)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{path} must have a finite aggregate") from exc
    if not math.isfinite(result):
        raise ValueError(f"{path} must have a finite aggregate")
    return 0.0 if result == 0.0 else result


def _battle_outcome(value: Any, path: str) -> BattleOutcome:
    if not isinstance(value, str):
        raise TypeError(f"{path} must be a string")
    if value not in _BATTLE_OUTCOMES:
        raise ValueError(f"{path} must be one of {sorted(_BATTLE_OUTCOMES)}")
    return value  # type: ignore[return-value]


def _outcome_score(value: BattleOutcome) -> float:
    return {"win": 1.0, "draw": 0.5, "loss": 0.0}[value]


def _confidence(value: Any) -> float:
    result = _finite_number(value, "confidence")
    if not 0.0 < result < 1.0:
        raise ValueError("confidence must be between 0 and 1")
    return result


def _probability(value: Any, path: str) -> float:
    result = _finite_number(value, path)
    if not 0.0 <= result <= 1.0:
        raise ValueError(f"{path} must be between 0 and 1")
    return result


def _positive_number(value: Any, path: str) -> float:
    result = _finite_number(value, path)
    if result <= 0.0:
        raise ValueError(f"{path} must be positive")
    return result


def _nonnegative_number(value: Any, path: str) -> float:
    result = _finite_number(value, path)
    if result < 0.0:
        raise ValueError(f"{path} must be non-negative")
    return result


def _finite_number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{path} must be a number")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{path} must be finite") from exc
    if not math.isfinite(result):
        raise ValueError(f"{path} must be finite")
    return 0.0 if result == 0.0 else result


def _positive_int(value: Any, path: str) -> int:
    result = _non_bool_int(value, path)
    if result <= 0:
        raise ValueError(f"{path} must be positive")
    return result


def _nonnegative_int(value: Any, path: str) -> int:
    result = _non_bool_int(value, path)
    if result < 0:
        raise ValueError(f"{path} must be non-negative")
    return result


def _non_bool_int(value: Any, path: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{path} must be an integer")
    return value


def _nonempty_string(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{path} must be a string")
    if not value.strip():
        raise ValueError(f"{path} must be non-empty")
    if value != value.strip():
        raise ValueError(f"{path} must not contain surrounding whitespace")
    return value


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    return value


def _exact_keys(
    value: Mapping[str, Any],
    *,
    required: set[str],
    path: str,
    optional: set[str] | None = None,
) -> None:
    optional = optional or set()
    non_string_keys = [key for key in value if not isinstance(key, str)]
    if non_string_keys:
        raise TypeError(f"{path} field names must be strings")
    actual = set(value)
    missing = sorted(required - actual)
    extra = sorted(actual - required - optional)
    if missing:
        raise ValueError(f"{path} is missing required fields: {missing}")
    if extra:
        raise ValueError(f"{path} contains unsupported fields: {extra}")


__all__ = [
    "EPISODE_ARTIFACT_SCHEMA",
    "EVALUATION_ARTIFACT_SCHEMA",
    "RUN_METADATA_SCHEMA",
    "BattleOutcome",
    "BattleSideMetrics",
    "BinomialConfidenceInterval",
    "ComponentMetadata",
    "EloUpdate",
    "GameRuntimeMetadata",
    "LeagueMatch",
    "LeagueStanding",
    "RunMetadata",
    "build_episode_artifact",
    "build_evaluation_artifact",
    "elo_expected_score",
    "elo_update",
    "league_match_from_episode",
    "rate_league",
    "rate_league_episodes",
    "runtime_schema_versions",
    "summarize_episodes",
    "validate_episode_artifact",
    "validate_evaluation_artifact",
    "validate_run_metadata",
    "wilson_interval",
]
