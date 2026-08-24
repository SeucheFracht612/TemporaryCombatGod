"""Strict, offline validation and aggregation of simulation qualification evidence.

The live qualifier produces a position-scoped report.  This module is the release
boundary: it distrusts saved JSON, re-derives every top-level correctness/search
claim, and only combines canonical reports whose fixture and runtime identities are
explicit.  It intentionally does not define which project-owned scenarios exist.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .actions import ACTION_TYPES
from .env import _simulation_metrics_from_raw
from .evaluation import RunMetadata, runtime_schema_versions
from .opaque_identity import validate_team_ref, validate_troop_ref
from .qualification import (
    COMPETITIVE_SEARCH_READINESS_STATUS,
    QUALIFICATION_SCHEMA,
    SimulationQualificationConfig,
    _branch_report_is_qualified,
    _evidence_identifier,
    _growth,
    _qualification_action_coverage,
    _query_sequence_probes_are_verified,
    _resource_leak_report,
    _restore_probe_is_verified,
    _search_ready_profile_report,
    _trajectory_item_signature,
    _tree_target_node_count,
)


QUALIFICATION_SUITE_SCHEMA = "soc-sim-qualification-suite/0.5.5"
QUALIFICATION_SUITE_PROFILE = "soc-isolated-exact-replay-release-evidence/1"

_PHASE_NAMES = frozenset(
    ("quiescence", "lifecycle", "action_families", "trajectory", "tree", "parallel")
)
_REPORT_KEYS = frozenset(
    {
        "schema",
        "fixture_id",
        "metadata",
        "runtime_evidence",
        "verified",
        "configured_checks_passed",
        "configured_correctness_checks_passed",
        "exact_replay_ready",
        "simulation_search_ready",
        "position_simulation_search_ready",
        "stochastic_rng_sampling_qualified",
        "competitive_search_ready",
        "competitive_search_readiness_status",
        "competitive_search_unmet_requirements",
        "search_ready",
        "position_search_ready",
        "search_ready_scope",
        "canonical_search_ready_profile_met",
        "canonical_search_ready_configuration_met",
        "canonical_search_ready_evidence_met",
        "canonical_exact_replay_profile_met",
        "canonical_exact_replay_configuration_met",
        "canonical_exact_replay_evidence_met",
        "exact_replay_profile",
        "search_ready_profile",
        "root_action_types_available",
        "root_action_types_qualified",
        "trajectory_action_types_exercised",
        "trajectory_action_types_qualified",
        "tree_action_types_exercised",
        "tree_action_types_qualified",
        "run_action_types_qualified",
        "run_action_types_missing",
        "run_action_coverage_complete",
        "required_action_types",
        "required_action_types_missing",
        "required_action_coverage_complete",
        "global_regression_coverage_complete",
        "global_regression_coverage_status",
        "global_action_types_not_present_in_position",
        "deprecated_fields",
        "configuration",
        "live_battle",
        "resource_leaks",
        "memory",
        "performance",
        "metrics_before",
        "metrics_after",
        "phases",
        "elapsed_ms",
    }
)
_CONFIGURATION_KEYS = frozenset(
    {
        "cycles",
        "branch_repeats",
        "trajectory_depth",
        "trajectory_repeats",
        "tree_depth",
        "tree_branching",
        "tree_max_nodes",
        "parallel_sims_requested",
        "spell_resolution_max_nodes",
        "spell_resolution_timeout",
        "memory_growth_limit_mb",
        "required_action_types",
        "quiescence_checks",
        "quiescence_interval",
    }
)
_METRICS_KEYS = frozenset(
    {
        "schema",
        "simulation_count",
        "active_simulation_count",
        "cleanup_pending_simulation_count",
        "faulted_simulation_count",
        "frozen_simulation_count",
        "snapshot_count",
        "simulation_snapshot_count",
        "live_snapshot_count",
        "active_battle_count",
        "simulation_backend_fault",
        "suppressed_client_dispatch_messages_total",
        "handle_tombstones",
        "opaque_identity_registry",
        "decision_lease_registry",
        "managed_heap_bytes",
        "working_set_bytes",
        "private_memory_bytes",
        "timestamp_utc",
        "gc_collections",
    }
)


def validate_qualification_report(
    value: Mapping[str, Any],
    *,
    require_canonical: bool = False,
    require_fixture_id: bool = False,
) -> None:
    """Validate an untrusted saved qualification report without coercion.

    Validation is intentionally schema-exact.  In particular, an older report that
    happened to spell ``search_ready`` as true cannot be upgraded by interpretation.
    """

    report = _mapping(value, "qualification report")
    if report.get("schema") != QUALIFICATION_SCHEMA:
        raise ValueError(
            f"unsupported qualification schema: {report.get('schema')!r}; "
            f"expected {QUALIFICATION_SCHEMA!r}"
        )
    _exact_keys(report, _REPORT_KEYS, "qualification report")

    fixture_id = report["fixture_id"]
    if fixture_id is not None:
        _evidence_identifier(fixture_id, "qualification report.fixture_id")
    elif require_fixture_id:
        raise ValueError("qualification report.fixture_id is required for suite evidence")

    metadata = RunMetadata.from_dict(
        _mapping(report["metadata"], "qualification report.metadata")
    )
    if metadata.schemas.get("qualification") != QUALIFICATION_SCHEMA:
        raise ValueError(
            "qualification report.metadata.schemas.qualification must match the report schema"
        )
    expected_schemas = runtime_schema_versions()
    expected_schemas["qualification"] = QUALIFICATION_SCHEMA
    _expect_json(
        dict(metadata.schemas),
        expected_schemas,
        "qualification report.metadata.schemas",
    )
    _expect(metadata.environment.name, "soc-rl", "qualification report.metadata.environment.name")
    _expect(metadata.game.name, "Songs of Conquest", "qualification report.metadata.game.name")
    _validate_runtime_evidence(report["runtime_evidence"], metadata)

    configuration = _qualification_configuration(report["configuration"])
    phases = _mapping(report["phases"], "qualification report.phases")
    _exact_keys(phases, _PHASE_NAMES, "qualification report.phases")
    _validate_quiescence_phase(phases["quiescence"], configuration)
    _validate_lifecycle_phase(phases["lifecycle"], configuration)
    _validate_action_families_phase(phases["action_families"], configuration)
    _validate_trajectory_phase(phases["trajectory"], configuration)
    _validate_tree_phase(phases["tree"], configuration)
    _validate_parallel_phase(phases["parallel"], configuration)

    metrics_before = _validate_metrics(report["metrics_before"], "metrics_before")
    metrics_after = _validate_metrics(report["metrics_after"], "metrics_after")

    live = _mapping(report["live_battle"], "qualification report.live_battle")
    _exact_keys(
        live,
        {"battle_identifier", "before_hash", "after_hash", "unchanged"},
        "qualification report.live_battle",
    )
    _nonempty_string(live["battle_identifier"], "live_battle.battle_identifier")
    before_hash = _nonempty_string(live["before_hash"], "live_battle.before_hash")
    after_hash = _nonempty_string(live["after_hash"], "live_battle.after_hash")
    live_unchanged = before_hash == after_hash
    _expect(live["unchanged"], live_unchanged, "live_battle.unchanged")

    expected_leaks = _resource_leak_report(
        dict(metrics_before),
        dict(metrics_after),
        baseline_snapshot_count=metrics_before["snapshot_count"],
    )
    _expect_json(report["resource_leaks"], expected_leaks, "resource_leaks")
    expected_memory = _memory_report(configuration, metrics_before, metrics_after)
    _expect_json(report["memory"], expected_memory, "memory")
    _validate_performance(report["performance"])
    _nonnegative_number(report["elapsed_ms"], "qualification report.elapsed_ms")

    action_coverage = _qualification_action_coverage(
        dict(_mapping(phases["action_families"], "phases.action_families")),
        dict(_mapping(phases["trajectory"], "phases.trajectory")),
        configuration.required_action_types,
        tree=dict(_mapping(phases["tree"], "phases.tree")),
    )
    for field, expected in action_coverage.items():
        _expect_json(report[field], expected, field)

    expected_global_missing = sorted(
        ACTION_TYPES - set(action_coverage["root_action_types_available"])
    )
    _expect_json(
        report["global_action_types_not_present_in_position"],
        expected_global_missing,
        "global_action_types_not_present_in_position",
    )
    _expect(report["global_regression_coverage_complete"], None, "global_regression_coverage_complete")
    _expect(
        report["global_regression_coverage_status"],
        "not_assessed_by_single_position_run",
        "global_regression_coverage_status",
    )
    _expect_json(
        report["deprecated_fields"],
        {
            "global_action_types_not_present_in_position": (
                "Root-only availability alias; use root_action_types_available."
            ),
            "search_ready_profile": (
                "Compatibility alias; use exact_replay_profile."
            ),
            "canonical_search_ready_profile_met": (
                "Compatibility alias; use canonical_exact_replay_profile_met."
            ),
            "canonical_search_ready_configuration_met": (
                "Compatibility alias; use canonical_exact_replay_configuration_met."
            ),
            "canonical_search_ready_evidence_met": (
                "Compatibility alias; use canonical_exact_replay_evidence_met."
            ),
        },
        "deprecated_fields",
    )

    expected_profile = _search_ready_profile_report(
        configuration,
        phases={name: dict(_mapping(phases[name], f"phases.{name}")) for name in _PHASE_NAMES},
    )
    _expect_json(report["search_ready_profile"], expected_profile, "search_ready_profile")
    _expect_json(report["exact_replay_profile"], expected_profile, "exact_replay_profile")
    phase_verified = all(
        _required_bool(
            _mapping(phases[name], f"phases.{name}").get("verified"),
            f"phases.{name}.verified",
        )
        for name in _PHASE_NAMES
    )
    configured_correctness = bool(
        phase_verified
        and expected_leaks["verified"]
        and live_unchanged
        and expected_memory["stable"]
    )
    configured_checks = bool(
        configured_correctness
        and action_coverage["required_action_coverage_complete"]
    )
    real_game = _mapping(
        report["runtime_evidence"], "qualification report.runtime_evidence"
    )["real_game"]
    exact_replay_ready = bool(
        configured_checks and expected_profile["met"] and real_game
    )
    stochastic_rng_sampling_qualified = False
    competitive_search_ready = bool(
        exact_replay_ready and stochastic_rng_sampling_qualified
    )

    for field, expected in (
        ("verified", configured_checks),
        ("configured_checks_passed", configured_checks),
        ("configured_correctness_checks_passed", configured_correctness),
        ("exact_replay_ready", exact_replay_ready),
        ("simulation_search_ready", exact_replay_ready),
        ("position_simulation_search_ready", exact_replay_ready),
        (
            "stochastic_rng_sampling_qualified",
            stochastic_rng_sampling_qualified,
        ),
        ("competitive_search_ready", competitive_search_ready),
        ("search_ready", competitive_search_ready),
        ("position_search_ready", competitive_search_ready),
        ("canonical_search_ready_profile_met", expected_profile["met"]),
        (
            "canonical_search_ready_configuration_met",
            expected_profile["configuration_met"],
        ),
        ("canonical_search_ready_evidence_met", expected_profile["evidence_met"]),
        ("canonical_exact_replay_profile_met", expected_profile["met"]),
        (
            "canonical_exact_replay_configuration_met",
            expected_profile["configuration_met"],
        ),
        (
            "canonical_exact_replay_evidence_met",
            expected_profile["evidence_met"],
        ),
    ):
        _expect(report[field], expected, field)
    _expect(
        report["search_ready_scope"],
        "competitive_search_current_game_build_and_position",
        "search_ready_scope",
    )
    _expect(
        report["competitive_search_readiness_status"],
        COMPETITIVE_SEARCH_READINESS_STATUS,
        "competitive_search_readiness_status",
    )
    _expect_json(
        report["competitive_search_unmet_requirements"],
        ["stochastic_rng_sampling_qualified"],
        "competitive_search_unmet_requirements",
    )

    if require_canonical and not expected_profile["configuration_met"]:
        raise ValueError(
            "qualification report does not use the canonical exact-replay configuration"
        )


def load_qualification_report(
    path: str | Path,
    *,
    require_canonical: bool = False,
    require_fixture_id: bool = False,
) -> dict[str, Any]:
    """Load strict JSON from disk and validate it as current qualification evidence."""

    source = Path(path).expanduser()
    try:
        value = json.loads(source.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"could not load qualification report {source}: {exc}") from exc
    report = dict(_mapping(value, f"qualification report {source}"))
    validate_qualification_report(
        report,
        require_canonical=require_canonical,
        require_fixture_id=require_fixture_id,
    )
    return report


def aggregate_qualification_suite(
    reports: Iterable[Mapping[str, Any]],
    *,
    required_action_types: Iterable[str] = ACTION_TYPES,
) -> dict[str, Any]:
    """Build deterministic cross-fixture release evidence from canonical reports.

    The caller supplies fixture identifiers in the individual reports.  No scenario
    name or support matrix is invented here.  Non-canonical reports are rejected;
    canonical runs that failed real runtime checks remain visible and make the suite
    fail closed.
    """

    required_items = list(required_action_types)
    if not all(isinstance(item, str) for item in required_items):
        raise TypeError("required_action_types must contain only strings")
    unknown_required = set(required_items) - ACTION_TYPES
    if unknown_required:
        raise ValueError(f"unknown required action types: {sorted(unknown_required)}")
    if len(required_items) != len(set(required_items)):
        raise ValueError("required_action_types must not contain duplicates")
    required = set(required_items)
    materialized = [dict(_mapping(report, "qualification suite report")) for report in reports]
    if not materialized:
        raise ValueError("qualification suite requires at least one report")

    fixtures: list[dict[str, Any]] = []
    seen_fixture_ids: set[str] = set()
    seen_run_ids: set[str] = set()
    runtime_identities: list[dict[str, Any]] = []
    qualified_actions: set[str] = set()
    all_position_ready = True
    all_real_game = True

    for report in materialized:
        validate_qualification_report(
            report, require_canonical=True, require_fixture_id=True
        )
        fixture_id = _evidence_identifier(report["fixture_id"], "fixture_id")
        if fixture_id in seen_fixture_ids:
            raise ValueError(f"duplicate qualification fixture_id: {fixture_id!r}")
        seen_fixture_ids.add(fixture_id)

        metadata = RunMetadata.from_dict(report["metadata"])
        if metadata.run_id in seen_run_ids:
            raise ValueError(f"duplicate qualification run_id: {metadata.run_id!r}")
        seen_run_ids.add(metadata.run_id)
        identity = _runtime_identity(metadata)
        runtime_identities.append(identity)

        position_ready = report["position_simulation_search_ready"] is True
        real_game = report["runtime_evidence"]["real_game"] is True
        if not real_game:
            raise ValueError(
                f"qualification fixture {fixture_id!r} is not real-game evidence"
            )
        report_actions = set(report["run_action_types_qualified"])
        if position_ready and real_game:
            qualified_actions.update(report_actions)
        all_position_ready = all_position_ready and position_ready
        all_real_game = all_real_game and real_game
        fixtures.append(
            {
                "fixture_id": fixture_id,
                "run_id": metadata.run_id,
                "report_digest_sha256": _report_digest(report),
                "runtime_identity": identity,
                "battle_identifier": report["live_battle"]["battle_identifier"],
                "position_simulation_search_ready": position_ready,
                "position_search_ready": report["position_search_ready"],
                "real_game_evidence": real_game,
                "report_action_types_qualified": sorted(report_actions),
                "suite_action_types_credited": (
                    sorted(report_actions) if position_ready and real_game else []
                ),
                "report": report,
            }
        )

    fixtures.sort(key=lambda item: item["fixture_id"])
    runtime_identity_consistent = all(
        _json_exact_equal(runtime_identities[0], identity)
        for identity in runtime_identities[1:]
    )
    missing_actions = required - qualified_actions
    global_coverage = not missing_actions
    exact_replay_complete = bool(
        all_position_ready
        and all_real_game
        and runtime_identity_consistent
        and global_coverage
    )
    unmet: list[str] = []
    if not all_position_ready:
        unmet.append("all_fixtures_position_simulation_search_ready")
    if not all_real_game:
        unmet.append("all_fixtures_real_game_evidence")
    if not runtime_identity_consistent:
        unmet.append("runtime_identity_consistent")
    if not global_coverage:
        unmet.append("required_action_coverage_complete")

    suite = {
        "schema": QUALIFICATION_SUITE_SCHEMA,
        "profile": QUALIFICATION_SUITE_PROFILE,
        "exact_replay_ready": exact_replay_complete,
        "simulation_search_ready": exact_replay_complete,
        "stochastic_rng_sampling_qualified": False,
        "competitive_search_ready": False,
        "competitive_search_readiness_status": (
            COMPETITIVE_SEARCH_READINESS_STATUS
        ),
        "competitive_search_unmet_requirements": [
            "stochastic_rng_sampling_qualified"
        ],
        "search_ready": False,
        "release_evidence_complete": exact_replay_complete,
        "canonical_reports_only": True,
        "fixture_count": len(fixtures),
        "fixture_ids": [item["fixture_id"] for item in fixtures],
        "fixtures": fixtures,
        "required_action_types": sorted(required),
        "action_types_qualified": sorted(qualified_actions),
        "action_types_missing": sorted(missing_actions),
        "global_regression_coverage_complete": global_coverage,
        "all_fixtures_position_simulation_search_ready": all_position_ready,
        "all_fixtures_real_game_evidence": all_real_game,
        "runtime_identity_consistent": runtime_identity_consistent,
        "runtime_identity": runtime_identities[0] if runtime_identity_consistent else None,
        "unmet_requirements": unmet,
    }
    validate_qualification_suite(suite)
    return suite


def load_qualification_suite(path: str | Path) -> dict[str, Any]:
    """Load and validate a self-contained qualification suite artifact."""

    source = Path(path).expanduser()
    try:
        value = json.loads(
            source.read_text(encoding="utf-8"), object_pairs_hook=_unique_object
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"could not load qualification suite {source}: {exc}") from exc
    suite = dict(_mapping(value, f"qualification suite {source}"))
    validate_qualification_suite(suite)
    return suite


def validate_qualification_suite(value: Mapping[str, Any]) -> None:
    """Validate a persisted suite artifact and re-derive all aggregate claims."""

    suite = _mapping(value, "qualification suite")
    if suite.get("schema") != QUALIFICATION_SUITE_SCHEMA:
        raise ValueError(
            f"unsupported qualification suite schema: {suite.get('schema')!r}; "
            f"expected {QUALIFICATION_SUITE_SCHEMA!r}"
        )
    keys = {
        "schema",
        "profile",
        "exact_replay_ready",
        "simulation_search_ready",
        "stochastic_rng_sampling_qualified",
        "competitive_search_ready",
        "competitive_search_readiness_status",
        "competitive_search_unmet_requirements",
        "search_ready",
        "release_evidence_complete",
        "canonical_reports_only",
        "fixture_count",
        "fixture_ids",
        "fixtures",
        "required_action_types",
        "action_types_qualified",
        "action_types_missing",
        "global_regression_coverage_complete",
        "all_fixtures_position_simulation_search_ready",
        "all_fixtures_real_game_evidence",
        "runtime_identity_consistent",
        "runtime_identity",
        "unmet_requirements",
    }
    _exact_keys(suite, keys, "qualification suite")
    _expect(suite["profile"], QUALIFICATION_SUITE_PROFILE, "qualification suite.profile")
    _expect(suite["canonical_reports_only"], True, "canonical_reports_only")
    fixtures = _list(suite["fixtures"], "qualification suite.fixtures")
    if not fixtures:
        raise ValueError("qualification suite.fixtures must not be empty")
    fixture_count = _nonnegative_int(suite["fixture_count"], "fixture_count")
    _expect(fixture_count, len(fixtures), "fixture_count")
    required = _action_type_set(suite["required_action_types"], "required_action_types")
    qualified = _action_type_set(suite["action_types_qualified"], "action_types_qualified")
    missing = required - qualified
    _expect_json(suite["action_types_missing"], sorted(missing), "action_types_missing")

    expected_fixture_ids: list[str] = []
    credited_union: set[str] = set()
    position_flags: list[bool] = []
    real_flags: list[bool] = []
    seen_runs: set[str] = set()
    fixture_runtime_identities: list[dict[str, Any]] = []
    for index, raw_fixture in enumerate(fixtures):
        path = f"qualification suite.fixtures[{index}]"
        fixture = _mapping(raw_fixture, path)
        _exact_keys(
            fixture,
            {
                "fixture_id",
                "run_id",
                "report_digest_sha256",
                "runtime_identity",
                "battle_identifier",
                "position_simulation_search_ready",
                "position_search_ready",
                "real_game_evidence",
                "report_action_types_qualified",
                "suite_action_types_credited",
                "report",
            },
            path,
        )
        fixture_id = _evidence_identifier(fixture["fixture_id"], f"{path}.fixture_id")
        run_id = _evidence_identifier(fixture["run_id"], f"{path}.run_id")
        digest = _nonempty_string(fixture["report_digest_sha256"], f"{path}.report_digest_sha256")
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"{path}.report_digest_sha256 must be lowercase SHA-256 hex")
        _nonempty_string(fixture["battle_identifier"], f"{path}.battle_identifier")
        if run_id in seen_runs:
            raise ValueError(f"qualification suite contains duplicate run_id {run_id!r}")
        seen_runs.add(run_id)
        report = _mapping(fixture["report"], f"{path}.report")
        validate_qualification_report(
            report, require_canonical=True, require_fixture_id=True
        )
        metadata = RunMetadata.from_dict(report["metadata"])
        _expect(report["fixture_id"], fixture_id, f"{path}.report.fixture_id")
        _expect(metadata.run_id, run_id, f"{path}.report.metadata.run_id")
        _expect(
            _report_digest(report), digest, f"{path}.report_digest_sha256"
        )
        identity = _runtime_identity(metadata)
        _validate_runtime_identity(fixture["runtime_identity"])
        _expect_json(fixture["runtime_identity"], identity, f"{path}.runtime_identity")
        fixture_runtime_identities.append(identity)
        _expect(
            fixture["battle_identifier"],
            report["live_battle"]["battle_identifier"],
            f"{path}.battle_identifier",
        )
        position_ready = report["position_simulation_search_ready"] is True
        real_game = report["runtime_evidence"]["real_game"] is True
        _expect(
            fixture["position_simulation_search_ready"],
            position_ready,
            f"{path}.position_simulation_search_ready",
        )
        _expect(
            fixture["position_search_ready"],
            report["position_search_ready"],
            f"{path}.position_search_ready",
        )
        _expect(
            fixture["real_game_evidence"],
            real_game,
            f"{path}.real_game_evidence",
        )
        report_actions = set(report["run_action_types_qualified"])
        _expect_json(
            fixture["report_action_types_qualified"],
            sorted(report_actions),
            f"{path}.report_action_types_qualified",
        )
        credited = _action_type_set(
            fixture["suite_action_types_credited"],
            f"{path}.suite_action_types_credited",
        )
        expected_credited = report_actions if position_ready and real_game else set()
        _expect_json(
            fixture["suite_action_types_credited"],
            sorted(expected_credited),
            f"{path}.suite_action_types_credited",
        )
        credited_union.update(credited)
        position_flags.append(position_ready)
        real_flags.append(real_game)
        expected_fixture_ids.append(fixture_id)

    if expected_fixture_ids != sorted(expected_fixture_ids):
        raise ValueError("qualification suite.fixtures must be sorted by fixture_id")
    if len(set(expected_fixture_ids)) != len(expected_fixture_ids):
        raise ValueError("qualification suite contains duplicate fixture_id")
    _expect_json(suite["fixture_ids"], expected_fixture_ids, "fixture_ids")
    _expect_json(suite["action_types_qualified"], sorted(credited_union), "action_types_qualified")
    all_ready = all(position_flags)
    all_real = all(real_flags)
    runtime_consistent = all(
        _json_exact_equal(fixture_runtime_identities[0], identity)
        for identity in fixture_runtime_identities[1:]
    )
    _expect(
        suite["runtime_identity_consistent"],
        runtime_consistent,
        "runtime_identity_consistent",
    )
    if runtime_consistent:
        _validate_runtime_identity(suite["runtime_identity"])
        _expect_json(
            suite["runtime_identity"],
            fixture_runtime_identities[0],
            "runtime_identity",
        )
    elif suite["runtime_identity"] is not None:
        raise ValueError("runtime_identity must be null when runtime identities differ")
    coverage = not missing
    complete = bool(all_ready and all_real and runtime_consistent and coverage)
    expected_unmet: list[str] = []
    if not all_ready:
        expected_unmet.append("all_fixtures_position_simulation_search_ready")
    if not all_real:
        expected_unmet.append("all_fixtures_real_game_evidence")
    if not runtime_consistent:
        expected_unmet.append("runtime_identity_consistent")
    if not coverage:
        expected_unmet.append("required_action_coverage_complete")
    for field, expected in (
        ("all_fixtures_position_simulation_search_ready", all_ready),
        ("all_fixtures_real_game_evidence", all_real),
        ("global_regression_coverage_complete", coverage),
        ("release_evidence_complete", complete),
        ("exact_replay_ready", complete),
        ("simulation_search_ready", complete),
        ("stochastic_rng_sampling_qualified", False),
        ("competitive_search_ready", False),
        ("search_ready", False),
    ):
        _expect(suite[field], expected, field)
    _expect(
        suite["competitive_search_readiness_status"],
        COMPETITIVE_SEARCH_READINESS_STATUS,
        "competitive_search_readiness_status",
    )
    _expect_json(
        suite["competitive_search_unmet_requirements"],
        ["stochastic_rng_sampling_qualified"],
        "competitive_search_unmet_requirements",
    )
    _expect_json(suite["unmet_requirements"], expected_unmet, "unmet_requirements")


def _qualification_configuration(value: Any) -> SimulationQualificationConfig:
    raw = _mapping(value, "qualification report.configuration")
    _exact_keys(raw, _CONFIGURATION_KEYS, "qualification report.configuration")
    required = _action_type_list(raw["required_action_types"], "configuration.required_action_types")
    config = SimulationQualificationConfig(
        cycles=raw["cycles"],
        branch_repeats=raw["branch_repeats"],
        trajectory_depth=raw["trajectory_depth"],
        trajectory_repeats=raw["trajectory_repeats"],
        tree_depth=raw["tree_depth"],
        tree_branching=raw["tree_branching"],
        tree_max_nodes=raw["tree_max_nodes"],
        parallel_sims=raw["parallel_sims_requested"],
        spell_resolution_max_nodes=raw["spell_resolution_max_nodes"],
        spell_resolution_timeout=raw["spell_resolution_timeout"],
        memory_growth_limit_mb=raw["memory_growth_limit_mb"],
        required_action_types=tuple(required),
        quiescence_checks=raw["quiescence_checks"],
        quiescence_interval=raw["quiescence_interval"],
    )
    config.validate()
    return config


def _validate_runtime_evidence(value: Any, metadata: RunMetadata) -> None:
    runtime = _mapping(value, "qualification report.runtime_evidence")
    _exact_keys(
        runtime,
        {"kind", "game_bound", "qualification_fixture", "real_game"},
        "qualification report.runtime_evidence",
    )
    game_bound = _required_bool(runtime["game_bound"], "runtime_evidence.game_bound")
    fixture = _required_bool(
        runtime["qualification_fixture"], "runtime_evidence.qualification_fixture"
    )
    real_game = _required_bool(runtime["real_game"], "runtime_evidence.real_game")
    expected_real_game = bool(
        game_bound and not fixture and metadata.bridge.name == "SocRlBridge"
    )
    _expect(real_game, expected_real_game, "runtime_evidence.real_game")
    _expect(
        runtime["kind"],
        "real_game" if expected_real_game else "test_fixture_or_unbound",
        "runtime_evidence.kind",
    )


def _validate_quiescence_phase(value: Any, config: SimulationQualificationConfig) -> None:
    phase = _mapping(value, "phases.quiescence")
    keys = {
        "verified", "context_frozen", "stable_without_commands", "stable_after_action",
        "semantic_stable_after_action", "post_action_checked", "post_action_accepted",
        "post_action_issue", "post_action", "checks", "interval_seconds", "hashes",
        "post_action_hashes", "post_action_semantic_hashes", "step_observation_state_hash",
        "step_reported_state_hash", "step_immediate_state_hash",
        "step_reported_hash_consistent", "step_immediate_hash_consistent",
        "observation_materialization", "drift_diagnostics",
        "suppressed_client_dispatch_messages", "last_suppressed_client_dispatch_messages",
        "live_unchanged",
    }
    _exact_keys(phase, keys, "phases.quiescence")
    _expect(phase["checks"], config.quiescence_checks, "phases.quiescence.checks")
    _expect(phase["interval_seconds"], config.quiescence_interval, "phases.quiescence.interval_seconds")
    hashes = _string_list(phase["hashes"], "phases.quiescence.hashes")
    post_hashes = _string_list(phase["post_action_hashes"], "phases.quiescence.post_action_hashes")
    semantic_hashes = _string_list(
        phase["post_action_semantic_hashes"], "phases.quiescence.post_action_semantic_hashes"
    )
    idle_stable = len(hashes) == config.quiescence_checks and len(set(hashes)) == 1
    post_stable = len(post_hashes) == config.quiescence_checks + 1 and len(set(post_hashes)) == 1
    semantic_stable = len(semantic_hashes) >= 2 and len(set(semantic_hashes)) == 1
    _expect(phase["stable_without_commands"], idle_stable, "phases.quiescence.stable_without_commands")
    _expect(phase["stable_after_action"], post_stable, "phases.quiescence.stable_after_action")
    _expect(
        phase["semantic_stable_after_action"], semantic_stable,
        "phases.quiescence.semantic_stable_after_action",
    )
    bools = {
        name: _required_bool(phase[name], f"phases.quiescence.{name}")
        for name in (
            "context_frozen", "post_action_checked", "post_action_accepted",
            "step_reported_hash_consistent", "step_immediate_hash_consistent", "live_unchanged",
        )
    }
    for field in ("suppressed_client_dispatch_messages", "last_suppressed_client_dispatch_messages"):
        _nonnegative_int(phase[field], f"phases.quiescence.{field}")
    expected_verified = bool(
        bools["context_frozen"] and idle_stable and bools["post_action_accepted"]
        and post_stable and semantic_stable and bools["step_reported_hash_consistent"]
        and bools["step_immediate_hash_consistent"] and bools["live_unchanged"]
        and phase["post_action_issue"] is None
    )
    _expect(phase["verified"], expected_verified, "phases.quiescence.verified")
    if expected_verified:
        if phase["post_action"] is None or not bools["post_action_checked"]:
            raise ValueError("verified quiescence must include the exercised post_action")
        observed = _nonempty_string(
            phase["step_observation_state_hash"], "phases.quiescence.step_observation_state_hash"
        )
        _expect(phase["step_reported_state_hash"], observed, "phases.quiescence.step_reported_state_hash")
        _expect(phase["step_immediate_state_hash"], observed, "phases.quiescence.step_immediate_state_hash")
        drift = _mapping(phase["drift_diagnostics"], "phases.quiescence.drift_diagnostics")
        _expect(drift.get("drifted"), False, "phases.quiescence.drift_diagnostics.drifted")
        _expect(drift.get("semantic_drifted"), False, "phases.quiescence.drift_diagnostics.semantic_drifted")


def _validate_lifecycle_phase(value: Any, config: SimulationQualificationConfig) -> None:
    phase = _mapping(value, "phases.lifecycle")
    _exact_keys(
        phase,
        {"verified", "requested_cycles", "completed_cycles", "failures", "source_hash_consistent"},
        "phases.lifecycle",
    )
    requested = _nonnegative_int(phase["requested_cycles"], "phases.lifecycle.requested_cycles")
    completed = _nonnegative_int(phase["completed_cycles"], "phases.lifecycle.completed_cycles")
    failures = _list(phase["failures"], "phases.lifecycle.failures")
    consistent = _required_bool(phase["source_hash_consistent"], "phases.lifecycle.source_hash_consistent")
    _expect(requested, config.cycles, "phases.lifecycle.requested_cycles")
    expected = not failures and completed == config.cycles and consistent
    _expect(phase["verified"], expected, "phases.lifecycle.verified")


def _validate_action_families_phase(value: Any, config: SimulationQualificationConfig) -> None:
    phase = _mapping(value, "phases.action_families")
    verified = _required_bool(phase.get("verified"), "phases.action_families.verified")
    if "tests" not in phase:
        _exact_keys(
            phase,
            {"verified", "reason", "incomplete_reasons"},
            "phases.action_families",
        )
        if verified:
            raise ValueError("incomplete action-family phase cannot be verified")
        _list(phase["incomplete_reasons"], "phases.action_families.incomplete_reasons")
        return
    keys = {
        "verified", "root_action_types_available", "root_action_types_tested",
        "root_action_types_qualified", "root_action_types_unqualified", "root_coverage_complete",
        "available_action_types", "tested_action_types", "known_action_types_not_available",
        "coverage_complete_for_position", "required_action_types",
        "root_required_action_coverage_complete", "root_required_action_types_missing",
        "required_coverage_complete", "required_action_types_missing", "deprecated_fields",
        "deterministic", "live_unchanged", "resolution_issues", "tests",
    }
    _exact_keys(phase, keys, "phases.action_families")
    available = set(_action_type_list(phase["root_action_types_available"], "root_action_types_available"))
    tested = set(_action_type_list(phase["root_action_types_tested"], "root_action_types_tested"))
    tests = _mapping(phase["tests"], "phases.action_families.tests")
    test_types = set(tests)
    if not test_types <= ACTION_TYPES:
        raise ValueError("phases.action_families.tests contains unknown action types")
    qualified: set[str] = set()
    branch_deterministic = True
    for action_type, raw_branch in tests.items():
        branch = _mapping(raw_branch, f"phases.action_families.tests.{action_type}")
        _exact_keys(
            branch,
            {
                "action", "repeats", "base_state_hash", "base_restored",
                "restored_hashes", "successor_hashes", "deterministic",
                "semantic_deterministic", "outcomes", "snapshot_id", "elapsed_ms",
                "runtime_diagnostics", "nondeterminism_pattern", "state_differences",
            },
            f"phases.action_families.tests.{action_type}",
        )
        for field in ("deterministic", "semantic_deterministic", "base_restored"):
            _required_bool(branch.get(field), f"phases.action_families.tests.{action_type}.{field}")
        repeats = _nonnegative_int(branch.get("repeats"), f"phases.action_families.tests.{action_type}.repeats")
        outcomes = _list(branch.get("outcomes"), f"phases.action_families.tests.{action_type}.outcomes")
        for index, outcome_raw in enumerate(outcomes):
            outcome = _mapping(outcome_raw, f"branch outcomes[{index}]")
            _exact_keys(
                outcome,
                {"run", "state_hash", "semantic_hash", "reward", "terminated", "truncated", "accepted"},
                f"branch outcomes[{index}]",
            )
            _nonnegative_int(outcome["run"], f"branch outcomes[{index}].run")
            _nonempty_string(outcome["state_hash"], f"branch outcomes[{index}].state_hash")
            _nonempty_string(outcome["semantic_hash"], f"branch outcomes[{index}].semantic_hash")
            _finite_number(outcome["reward"], f"branch outcomes[{index}].reward")
            _required_bool(outcome["terminated"], f"branch outcomes[{index}].terminated")
            _required_bool(outcome["truncated"], f"branch outcomes[{index}].truncated")
            _required_bool(outcome.get("accepted"), f"branch outcomes[{index}].accepted")
        if repeats != config.branch_repeats:
            raise ValueError(f"branch repeats for {action_type} do not match configuration")
        if _branch_report_is_qualified(dict(branch)):
            qualified.add(action_type)
        branch_deterministic = branch_deterministic and bool(
            branch["deterministic"] and branch["semantic_deterministic"] and branch["base_restored"]
        )
    _expect_json(phase["root_action_types_tested"], sorted(test_types), "root_action_types_tested")
    _expect_json(phase["tested_action_types"], sorted(test_types), "tested_action_types")
    _expect_json(phase["root_action_types_qualified"], sorted(qualified), "root_action_types_qualified")
    _expect_json(phase["root_action_types_unqualified"], sorted(available - qualified), "root_action_types_unqualified")
    _expect_json(phase["available_action_types"], sorted(available), "available_action_types")
    _expect_json(phase["known_action_types_not_available"], sorted(ACTION_TYPES - available), "known_action_types_not_available")
    if tested != test_types or not tested <= available:
        raise ValueError("root tested action types must equal tests and be available")
    issues = _list(phase["resolution_issues"], "phases.action_families.resolution_issues")
    coverage = available <= qualified and not issues
    required = set(config.required_action_types)
    required_complete = required <= qualified
    live = _required_bool(phase["live_unchanged"], "phases.action_families.live_unchanged")
    for field, expected in (
        ("root_coverage_complete", coverage),
        ("coverage_complete_for_position", coverage),
        ("deterministic", branch_deterministic),
        ("root_required_action_coverage_complete", required_complete),
        ("required_coverage_complete", required_complete),
        ("verified", bool(tests) and coverage and branch_deterministic and live),
    ):
        _expect(phase[field], expected, f"phases.action_families.{field}")
    _expect_json(phase["required_action_types"], sorted(required), "action_families.required_action_types")
    _expect_json(phase["root_required_action_types_missing"], sorted(required - qualified), "root_required_action_types_missing")
    _expect_json(phase["required_action_types_missing"], sorted(required - qualified), "action_families.required_action_types_missing")


def _validate_trajectory_phase(value: Any, config: SimulationQualificationConfig) -> None:
    phase = _mapping(value, "phases.trajectory")
    keys = {
        "verified", "deterministic", "base_restored", "root_hash_coherent",
        "root_semantic_hash", "generated_steps", "requested_steps", "minimum_steps_required",
        "ended_terminal", "generation_issue", "inter_step_drift", "trajectory", "replay_runs",
        "restore_probe", "restore_probe_verified", "query_sequence_probes",
        "query_sequence_probes_verified", "live_unchanged", "trajectory_action_types_exercised",
        "trajectory_action_types_qualified", "trajectory_action_types_unqualified",
    }
    _exact_keys(phase, keys, "phases.trajectory")
    trajectory = _list(phase["trajectory"], "phases.trajectory.trajectory")
    generated = _nonnegative_int(phase["generated_steps"], "phases.trajectory.generated_steps")
    _expect(generated, len(trajectory), "phases.trajectory.generated_steps")
    _expect(phase["requested_steps"], config.trajectory_depth, "phases.trajectory.requested_steps")
    minimum = min(3, config.trajectory_depth)
    _expect(phase["minimum_steps_required"], minimum, "phases.trajectory.minimum_steps_required")
    exercised: set[str] = set()
    expected_hashes: list[Any] = []
    expected_semantic: list[Any] = []
    expected_signatures: list[dict[str, Any]] = []
    for index, item_raw in enumerate(trajectory):
        item = _mapping(item_raw, f"phases.trajectory.trajectory[{index}]")
        _exact_keys(
            item,
            {"index", "before_hash", "actor", "action", "after_hash", "semantic_hash", "reward", "terminated", "truncated", "accepted"},
            f"phases.trajectory.trajectory[{index}]",
        )
        _expect(item["index"], index, f"trajectory[{index}].index")
        _nonempty_string(item["before_hash"], f"trajectory[{index}].before_hash")
        _nonempty_string(item["after_hash"], f"trajectory[{index}].after_hash")
        _nonempty_string(item["semantic_hash"], f"trajectory[{index}].semantic_hash")
        _finite_number(item["reward"], f"trajectory[{index}].reward")
        for field in ("terminated", "truncated", "accepted"):
            _required_bool(item[field], f"trajectory[{index}].{field}")
        actor = _mapping(item["actor"], f"trajectory[{index}].actor")
        _exact_keys(
            actor,
            {"troop_ref", "team_ref"},
            f"trajectory[{index}].actor",
        )
        validate_troop_ref(actor["troop_ref"])
        validate_team_ref(actor["team_ref"])
        action = _mapping(item.get("action"), f"trajectory[{index}].action")
        action_type = action.get("type")
        if action_type in ACTION_TYPES:
            exercised.add(action_type)
        expected_hashes.append(item.get("after_hash"))
        expected_semantic.append(item.get("semantic_hash"))
        expected_signatures.append(_trajectory_item_signature(dict(item)))
    replay_runs = _list(phase["replay_runs"], "phases.trajectory.replay_runs")
    _expect(len(replay_runs), config.trajectory_repeats, "phases.trajectory.replay_runs length")
    deterministic = bool(trajectory)
    for index, raw_replay in enumerate(replay_runs):
        replay = _mapping(raw_replay, f"phases.trajectory.replay_runs[{index}]")
        _exact_keys(
            replay,
            {"run", "hashes", "semantic_hashes", "step_signatures", "failure", "mismatch_diagnostics"},
            f"phases.trajectory.replay_runs[{index}]",
        )
        _expect(replay["run"], index, f"phases.trajectory.replay_runs[{index}].run")
        _list(replay["mismatch_diagnostics"], f"phases.trajectory.replay_runs[{index}].mismatch_diagnostics")
        deterministic = deterministic and bool(
            replay.get("failure") is None
            and _json_exact_equal(replay.get("hashes"), expected_hashes)
            and _json_exact_equal(replay.get("semantic_hashes"), expected_semantic)
            and _json_exact_equal(replay.get("step_signatures"), expected_signatures)
        )
    _expect(phase["deterministic"], deterministic, "phases.trajectory.deterministic")
    restore_probe = _list(phase["restore_probe"], "phases.trajectory.restore_probe")
    for index, raw_probe in enumerate(restore_probe):
        probe = _mapping(raw_probe, f"phases.trajectory.restore_probe[{index}]")
        _exact_keys(
            probe,
            {"restore_index", "state_hash", "semantic_hash", "state_hash_matches_root", "semantic_hash_matches_root", "post_query_state_hash", "post_query_state_hash_matches_root", "highest_child_id", "semantic_differences_from_first"},
            f"phases.trajectory.restore_probe[{index}]",
        )
        _expect(probe["restore_index"], index, f"restore_probe[{index}].restore_index")
        for field in ("state_hash_matches_root", "semantic_hash_matches_root", "post_query_state_hash_matches_root"):
            _required_bool(probe[field], f"restore_probe[{index}].{field}")
        _list(probe["semantic_differences_from_first"], f"restore_probe[{index}].semantic_differences_from_first")
    restore_verified = _restore_probe_is_verified(restore_probe)
    _expect(phase["restore_probe_verified"], restore_verified, "phases.trajectory.restore_probe_verified")
    probes = _list(phase["query_sequence_probes"], "phases.trajectory.query_sequence_probes")
    for index, probe_raw in enumerate(probes):
        probe = _mapping(probe_raw, f"query_sequence_probes[{index}]")
        _exact_keys(
            probe,
            {"mode", "steps", "error", "verified", "context_frozen", "initial_queries_preserved_state", "initial_semantic_hash", "initial_semantic_matches_root", "initial_highest_child_id"},
            f"query_sequence_probes[{index}]",
        )
        _required_bool(probe.get("verified"), f"query_sequence_probes[{index}].verified")
        for field in ("context_frozen", "initial_queries_preserved_state", "initial_semantic_matches_root"):
            _required_bool(probe[field], f"query_sequence_probes[{index}].{field}")
        steps = _list(probe["steps"], f"query_sequence_probes[{index}].steps")
        for step_index, raw_step in enumerate(steps):
            step = _mapping(raw_step, f"query_sequence_probes[{index}].steps[{step_index}]")
            _exact_keys(
                step,
                {"step_index", "action_type", "spell", "accepted", "semantic_hash", "expected_step_signature", "observed_step_signature", "matches_expected", "pre_step_queries_preserved_state", "highest_child_id"},
                f"query_sequence_probes[{index}].steps[{step_index}]",
            )
            _expect(step["step_index"], step_index, f"query_sequence_probes[{index}].steps[{step_index}].step_index")
            for field in ("accepted", "matches_expected", "pre_step_queries_preserved_state"):
                _required_bool(step[field], f"query_sequence_probes[{index}].steps[{step_index}].{field}")
    probes_verified = _query_sequence_probes_are_verified(probes)
    _expect(phase["query_sequence_probes_verified"], probes_verified, "phases.trajectory.query_sequence_probes_verified")
    bools = {
        field: _required_bool(phase[field], f"phases.trajectory.{field}")
        for field in ("base_restored", "root_hash_coherent", "live_unchanged")
    }
    expected_verified = bool(
        deterministic and generated >= minimum and bools["base_restored"]
        and bools["root_hash_coherent"] and restore_verified
        and phase["generation_issue"] is None and probes_verified and bools["live_unchanged"]
    )
    _expect(phase["verified"], expected_verified, "phases.trajectory.verified")
    _expect_json(phase["trajectory_action_types_exercised"], sorted(exercised), "trajectory_action_types_exercised")
    _expect_json(phase["trajectory_action_types_qualified"], sorted(exercised) if expected_verified else [], "trajectory_action_types_qualified")
    _expect_json(phase["trajectory_action_types_unqualified"], [] if expected_verified else sorted(exercised), "trajectory_action_types_unqualified")
    ended = bool(trajectory and _mapping(trajectory[-1], "trajectory[-1]").get("terminated") is True)
    _expect(phase["ended_terminal"], ended, "phases.trajectory.ended_terminal")


def _validate_tree_phase(value: Any, config: SimulationQualificationConfig) -> None:
    phase = _mapping(value, "phases.tree")
    keys = {
        "verified", "deterministic", "stress_complete", "target_nodes", "target_depth",
        "target_branching", "root_restored", "live_unchanged", "tree_action_types_exercised",
        "tree_action_types_qualified", "first", "second",
    }
    _exact_keys(phase, keys, "phases.tree")
    runs = [_validate_tree_run(phase[name], f"phases.tree.{name}") for name in ("first", "second")]
    deterministic = _json_exact_equal(runs[0]["signature"], runs[1]["signature"])
    target_nodes = _tree_target_node_count(config.tree_depth, config.tree_branching, config.tree_max_nodes)
    target_branching = min(config.tree_branching, max(1, config.tree_max_nodes - 1))
    stress = all(
        run["nodes"] >= target_nodes and run["max_depth"] >= config.tree_depth
        and run["min_branching_observed"] >= target_branching
        for run in runs
    )
    _expect(phase["target_nodes"], target_nodes, "phases.tree.target_nodes")
    _expect(phase["target_depth"], config.tree_depth, "phases.tree.target_depth")
    _expect(phase["target_branching"], target_branching, "phases.tree.target_branching")
    _expect(phase["deterministic"], deterministic, "phases.tree.deterministic")
    _expect(phase["stress_complete"], stress, "phases.tree.stress_complete")
    root = _required_bool(phase["root_restored"], "phases.tree.root_restored")
    live = _required_bool(phase["live_unchanged"], "phases.tree.live_unchanged")
    expected = deterministic and all(run["completed"] for run in runs) and stress and root and live
    _expect(phase["verified"], expected, "phases.tree.verified")
    exercised = set(runs[0]["action_types"]) | set(runs[1]["action_types"])
    _expect_json(phase["tree_action_types_exercised"], sorted(exercised), "tree_action_types_exercised")
    _expect_json(phase["tree_action_types_qualified"], sorted(exercised) if expected else [], "tree_action_types_qualified")


def _validate_tree_run(value: Any, path: str) -> dict[str, Any]:
    run = _mapping(value, path)
    keys = {
        "completed", "nodes", "edges", "leaves", "max_depth", "action_types", "failures",
        "rejected_steps", "resolution_issues", "expanded_branch_counts",
        "min_branching_observed", "max_branching_observed", "signature", "elapsed_ms",
    }
    _exact_keys(run, keys, path)
    result = dict(run)
    result["completed"] = _required_bool(run["completed"], f"{path}.completed")
    for field in ("nodes", "edges", "leaves", "max_depth", "min_branching_observed", "max_branching_observed"):
        result[field] = _nonnegative_int(run[field], f"{path}.{field}")
    result["action_types"] = _action_type_list(run["action_types"], f"{path}.action_types")
    failures = _list(run["failures"], f"{path}.failures")
    _expect(result["completed"], not failures, f"{path}.completed")
    counts = [_nonnegative_int(item, f"{path}.expanded_branch_counts") for item in _list(run["expanded_branch_counts"], f"{path}.expanded_branch_counts")]
    _expect(result["min_branching_observed"], min(counts) if counts else 0, f"{path}.min_branching_observed")
    _expect(result["max_branching_observed"], max(counts) if counts else 0, f"{path}.max_branching_observed")
    _list(run["signature"], f"{path}.signature")
    _nonnegative_number(run["elapsed_ms"], f"{path}.elapsed_ms")
    return result


def _validate_parallel_phase(value: Any, config: SimulationQualificationConfig) -> None:
    phase = _mapping(value, "phases.parallel")
    verified = _required_bool(phase.get("verified"), "phases.parallel.verified")
    if "requested_capacity_met" not in phase:
        _exact_keys(phase, {"verified", "capacity", "requested", "creation_errors"}, "phases.parallel")
        _expect(phase["capacity"], 0, "phases.parallel.capacity")
        _expect(phase["requested"], config.parallel_sims, "phases.parallel.requested")
        _list(phase["creation_errors"], "phases.parallel.creation_errors")
        if verified:
            raise ValueError("empty parallel phase cannot be verified")
        return
    keys = {
        "verified", "capacity", "requested", "requested_capacity_met", "isolation_verified",
        "contexts_frozen", "mutation_observed", "peer_hashes_before", "peer_hashes_after",
        "all_peers_unchanged", "live_unchanged", "initial_state_hashes", "creation_errors",
    }
    _exact_keys(phase, keys, "phases.parallel")
    capacity = _nonnegative_int(phase["capacity"], "phases.parallel.capacity")
    _expect(phase["requested"], config.parallel_sims, "phases.parallel.requested")
    capacity_met = capacity >= config.parallel_sims
    _expect(phase["requested_capacity_met"], capacity_met, "phases.parallel.requested_capacity_met")
    isolation = _required_bool(phase["isolation_verified"], "phases.parallel.isolation_verified")
    contexts = _required_bool(phase["contexts_frozen"], "phases.parallel.contexts_frozen")
    live = _required_bool(phase["live_unchanged"], "phases.parallel.live_unchanged")
    peer_before = _string_list(phase["peer_hashes_before"], "phases.parallel.peer_hashes_before")
    peer_after = _string_list(phase["peer_hashes_after"], "phases.parallel.peer_hashes_after")
    peers_unchanged = peer_before == peer_after
    _expect(phase["all_peers_unchanged"], peers_unchanged, "phases.parallel.all_peers_unchanged")
    initial = _string_list(phase["initial_state_hashes"], "phases.parallel.initial_state_hashes")
    _expect(len(initial), capacity, "phases.parallel.initial_state_hashes length")
    if capacity >= 2:
        _expect(phase["mutation_observed"], True, "phases.parallel.mutation_observed")
        if len(peer_before) != capacity - 1:
            raise ValueError("parallel peer hashes must cover every non-mutated container")
    elif phase["mutation_observed"] is not None:
        raise ValueError("single-container parallel diagnostic must not claim a mutation probe")
    expected = isolation and live and capacity_met
    _expect(verified, expected, "phases.parallel.verified")
    if verified and not contexts:
        raise ValueError("verified parallel phase requires frozen contexts")


def _validate_metrics(value: Any, path: str) -> dict[str, Any]:
    raw = _mapping(value, f"qualification report.{path}")
    _exact_keys(raw, _METRICS_KEYS, f"qualification report.{path}")
    return _simulation_metrics_from_raw(dict(raw))


def _memory_report(
    config: SimulationQualificationConfig,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
) -> dict[str, Any]:
    limit = int(config.memory_growth_limit_mb * 1024 * 1024)
    working = _growth(before.get("working_set_bytes"), after.get("working_set_bytes"))
    private = _growth(before.get("private_memory_bytes"), after.get("private_memory_bytes"))
    managed = _growth(before.get("managed_heap_bytes"), after.get("managed_heap_bytes"))
    complete = working is not None and private is not None and managed is not None
    stable = bool(
        working is not None
        and private is not None
        and managed is not None
        and working <= limit
        and private <= limit
    )
    return {
        "stable": stable,
        "metrics_complete": complete,
        "growth_limit_bytes": limit,
        "working_set_growth_bytes": working,
        "private_memory_growth_bytes": private,
        "managed_heap_growth_bytes": managed,
        "note": "working/private memory are process-level diagnostics; structural leak counts remain authoritative",
    }


def _validate_performance(value: Any) -> None:
    performance = _mapping(value, "qualification report.performance")
    for name, raw_sample in performance.items():
        _nonempty_string(name, "performance sample name")
        sample = _mapping(raw_sample, f"performance.{name}")
        _exact_keys(sample, {"count", "min_ms", "max_ms", "mean_ms", "p50_ms", "p95_ms"}, f"performance.{name}")
        _nonnegative_int(sample["count"], f"performance.{name}.count")
        for field in ("min_ms", "max_ms", "mean_ms", "p50_ms", "p95_ms"):
            _nonnegative_number(sample[field], f"performance.{name}.{field}")


def _runtime_identity(metadata: RunMetadata) -> dict[str, Any]:
    value = metadata.to_dict()
    return {
        "environment": value["environment"],
        "game": value["game"],
        "bridge": value["bridge"],
        "schemas": value["schemas"],
    }


def _validate_runtime_identity(value: Any) -> None:
    identity = _mapping(value, "qualification suite.runtime_identity")
    _exact_keys(identity, {"environment", "game", "bridge", "schemas"}, "qualification suite.runtime_identity")
    for component in ("environment", "bridge"):
        item = _mapping(identity[component], f"runtime_identity.{component}")
        _exact_keys(item, {"name", "version"}, f"runtime_identity.{component}")
        _nonempty_string(item["name"], f"runtime_identity.{component}.name")
        _nonempty_string(item["version"], f"runtime_identity.{component}.version")
    game = _mapping(identity["game"], "runtime_identity.game")
    _exact_keys(game, {"name", "version", "unity_version", "runtime_platform"}, "runtime_identity.game")
    for field in game:
        _nonempty_string(game[field], f"runtime_identity.game.{field}")
    schemas = _mapping(identity["schemas"], "runtime_identity.schemas")
    if not schemas:
        raise ValueError("runtime_identity.schemas must not be empty")
    for name, schema in schemas.items():
        _nonempty_string(name, "runtime_identity.schemas key")
        _nonempty_string(schema, f"runtime_identity.schemas.{name}")


def _report_digest(report: Mapping[str, Any]) -> str:
    payload = json.dumps(
        report,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object field: {key!r}")
        result[key] = value
    return result


def _action_type_set(value: Iterable[str], path: str) -> set[str]:
    return set(_action_type_list(value, path))


def _action_type_list(value: Any, path: str) -> list[str]:
    items = _list(value, path)
    result: list[str] = []
    for index, item in enumerate(items):
        if not isinstance(item, str):
            raise TypeError(f"{path}[{index}] must be a string")
        if item not in ACTION_TYPES:
            raise ValueError(f"{path}[{index}] is an unknown action type: {item!r}")
        result.append(item)
    if result != sorted(result):
        raise ValueError(f"{path} must be sorted")
    if len(result) != len(set(result)):
        raise ValueError(f"{path} must not contain duplicates")
    return result


def _string_list(value: Any, path: str) -> list[str]:
    items = _list(value, path)
    return [_nonempty_string(item, f"{path}[{index}]") for index, item in enumerate(items)]


def _list(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{path} must be an array")
    return value


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    return value


def _exact_keys(value: Mapping[str, Any], expected: Iterable[str], path: str) -> None:
    if any(not isinstance(key, str) for key in value):
        raise TypeError(f"{path} field names must be strings")
    expected_set = set(expected)
    missing = sorted(expected_set - set(value))
    extra = sorted(set(value) - expected_set)
    if missing:
        raise ValueError(f"{path} is missing required fields: {missing}")
    if extra:
        raise ValueError(f"{path} contains unsupported fields: {extra}")


def _required_bool(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{path} must be a boolean")
    return value


def _nonnegative_int(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    if value < 0:
        raise ValueError(f"{path} must be non-negative")
    return value


def _nonnegative_number(value: Any, path: str) -> float:
    result = _finite_number(value, path)
    if result < 0:
        raise ValueError(f"{path} must be non-negative")
    return result


def _finite_number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{path} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{path} must be finite")
    return result


def _nonempty_string(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{path} must be a string")
    if not value or value != value.strip():
        raise ValueError(f"{path} must be non-empty without surrounding whitespace")
    return value


def _expect(actual: Any, expected: Any, path: str) -> None:
    if type(actual) is not type(expected) or actual != expected:
        raise ValueError(f"{path} is inconsistent: expected {expected!r}, got {actual!r}")


def _expect_json(actual: Any, expected: Any, path: str) -> None:
    if not _json_exact_equal(actual, expected):
        raise ValueError(f"{path} is inconsistent with derived qualification evidence")


def _json_exact_equal(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return set(left) == set(right) and all(
            _json_exact_equal(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _json_exact_equal(a, b) for a, b in zip(left, right)
        )
    return bool(left == right)


__all__ = [
    "QUALIFICATION_SUITE_PROFILE",
    "QUALIFICATION_SUITE_SCHEMA",
    "aggregate_qualification_suite",
    "load_qualification_report",
    "load_qualification_suite",
    "validate_qualification_report",
    "validate_qualification_suite",
]
