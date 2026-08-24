"""External, non-authorizing fair-stochastic qualification runner.

Production fair-stochastic sessions require operator-installed evidence.  Such a
session therefore cannot be used to create the evidence that authorizes it.  This
module breaks that cycle with a deliberately narrower qualification-only backend:
it can run probes and one unpublished measurement transaction, but it can never
return or adopt a production session/continuation handle.

The bridge supplies measurements, not qualification claims.  Python derives all
ten gates from paired digests, counters, raw distributions and recursively scanned
policy artifacts.  The resulting report is detailed external-check material; it
is never qualification evidence and this module never modifies a registry.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Protocol, TypeVar, cast, runtime_checkable

from .actions import ACTION_TYPES, validate_action
from .agents.contracts import LegalActionSet
from .engine_state import (
    FAIR_STOCHASTIC_BRANCH_SCHEMA,
    SANITIZED_TRANSITION_SCHEMA,
    EngineState,
    SanitizedTransitionOutcome,
)
from .env import IsolatedSimulationEnv
from .observation import owned_agent_observation
from .qualification_evidence import validate_qualification_report
from .stochastic import (
    CONTROLLER_REPRODUCIBILITY_SEED_BYTES,
    CONTROLLER_REPRODUCIBLE,
    FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX,
    FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
    INDEPENDENT_CONTINUATION_SAMPLES,
    MAX_FAIR_BRANCH_ACTIONS,
    MAX_FAIR_OUTCOMES_PER_CALL,
    MAX_FAIR_SAMPLES_PER_ACTION,
    SEALED_COMPETITIVE,
    FairStochasticProbeResult,
    FairStochasticRuntimeIdentity,
    FairStochasticRuntimePreflight,
    StochasticSamplingMode,
    canonical_fair_stochastic_runtime_identity_sha256,
    fair_stochastic_preflight_reference,
    fair_stochastic_runtime_identity,
    new_fair_stochastic_preflight_id,
    scrub_controller_seed_material,
    validate_fair_stochastic_probe,
    validate_fair_stochastic_runtime_preflight,
    validate_fair_stochastic_runtime_preflight_request,
)
from .stochastic_frame_qualification import (
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_PREFIX,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_PHASES,
    FrameQualificationPhase,
    FairStochasticFrameQualificationAbortResult,
    FairStochasticFrameQualificationBeginResult,
    FairStochasticFrameQualificationCheckResult,
    FairStochasticFrameQualificationFinalizeResult,
    FairStochasticFrameQualificationLeaseCredentials,
    new_fair_stochastic_frame_qualification_lease_credentials,
    scrub_fair_stochastic_frame_qualification_request_secrets,
    validate_fair_stochastic_frame_qualification_abort_request,
    validate_fair_stochastic_frame_qualification_abort_response,
    validate_fair_stochastic_frame_qualification_begin_request,
    validate_fair_stochastic_frame_qualification_begin_response,
    validate_fair_stochastic_frame_qualification_check_request,
    validate_fair_stochastic_frame_qualification_check_response,
    validate_fair_stochastic_frame_qualification_finalize_request,
    validate_fair_stochastic_frame_qualification_finalize_response,
)
from .stochastic_qualification import (
    FAIR_STOCHASTIC_QUALIFICATION_GATES,
    fair_stochastic_runtime_is_evidence_eligible,
)


FAIR_STOCHASTIC_QUALIFICATION_PLAN_SCHEMA = (
    "soc-fair-stochastic-qualification-plan/1"
)
FAIR_STOCHASTIC_QUALIFICATION_INPUT_SCHEMA = (
    "soc-fair-stochastic-qualification-input/2"
)
FAIR_STOCHASTIC_QUALIFICATION_RUN_REQUEST_SCHEMA = (
    "soc-fair-stochastic-qualification-run-request/2"
)
FAIR_STOCHASTIC_QUALIFICATION_CORE_REPORT_SCHEMA = (
    "soc-fair-stochastic-qualification-core-report/4"
)
FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA = (
    "soc-fair-stochastic-qualification-run-report/4"
)
FAIR_STOCHASTIC_FRAME_QUALIFICATION_EVIDENCE_SCHEMA = (
    "soc-fair-stochastic-frame-qualification-evidence/1"
)
FAIR_STOCHASTIC_EXACT_SIMULATION_RUNTIME_BINDING_SCHEMA = (
    "soc-fair-stochastic-exact-simulation-runtime-binding/1"
)
FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID = (
    "soc-rl.fair-stochastic-qualification-runner:4"
)
POLICY_SEMANTIC_NORMALIZATION_SCHEMA = (
    "soc-policy-semantic-normalization/1"
)
FAIR_STOCHASTIC_QUALIFICATION_RUN_ID_PREFIX = "socrl-fair-qualification-"

_SAMPLING_MODES: tuple[StochasticSamplingMode, ...] = (
    cast(StochasticSamplingMode, CONTROLLER_REPRODUCIBLE),
    cast(StochasticSamplingMode, SEALED_COMPETITIVE),
)
_FRAME_QUALIFICATION_PHASES: tuple[FrameQualificationPhase, ...] = cast(
    tuple[FrameQualificationPhase, ...],
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_PHASES,
)
_RUNTIME_PHASES = (
    "entry",
    "rng_coverage",
    "sibling_fairness",
    "reproducibility",
    "distribution_checks",
    "complete_state_continuation",
    "isolation_and_settling",
    "tree_lifecycle_stress",
    "live_safety",
    "atomicity",
    "policy_leakage",
    "exit",
)
_RNG_CHANNELS = (
    "unity_random",
    "instance_random_seed",
    "system_random",
    "ambient_helper",
)
_POLICY_ARTIFACT_KINDS = (
    "agent_observation",
    "legal_action_set",
    "sanitized_transition",
    "fair_branch_result",
)
_PUBLIC_ACTION_FAMILIES = tuple(sorted(ACTION_TYPES))
_FAILURE_INJECTIONS = (
    "action_execution",
    "lost_ack_retry",
    "malformed_response_rollback",
    "response_publication",
    "sanitization",
    "serialization",
    "settling",
)
_RESOURCE_FIELDS = (
    "server_battles",
    "snapshots",
    "continuations",
    "subscribers",
    "tickables",
    "late_tickables",
    "dispatch_queue_entries",
    "registry_entries",
    "opaque_identity_active_bindings",
    "opaque_identity_retired_bindings",
    "opaque_identity_issued_bindings",
    "opaque_identity_estimated_owned_bytes",
    "checkpoint_bytes",
    "inflight_operations",
)
_PRODUCTION_LIFECYCLE_FIELDS = (
    "active_sessions",
    "active_continuations",
    "request_ledger_entries",
    "request_ledger_bytes",
    "active_checkpoint_bytes",
    "inflight_operations",
    "session_tombstone_count",
    "session_tombstone_capacity",
    "session_tombstone_insertions",
    "session_tombstone_evictions",
    "session_already_absent_hits",
    "session_authority_mismatch_rejects",
    "request_tombstone_count",
    "request_tombstone_high_water",
    "request_tombstone_capacity_per_session",
    "request_tombstone_insertions",
    "request_tombstone_evictions",
    "request_already_absent_hits",
    "request_authority_mismatch_rejects",
    "continuation_tombstone_count",
    "continuation_tombstone_high_water",
    "continuation_tombstone_capacity_per_session",
    "continuation_tombstone_insertions",
    "continuation_tombstone_evictions",
    "continuation_already_absent_hits",
    "continuation_authority_mismatch_rejects",
    "high_water_active_sessions",
    "high_water_active_continuations",
    "high_water_checkpoint_bytes",
    "high_water_inflight_operations",
    "compacted_terminal_request_count",
    "total_branch_requests",
    "total_samples",
    "ownership_mismatch_rejections",
)
_PRODUCTION_ACTIVE_RESOURCE_FIELDS = (
    "active_sessions",
    "active_continuations",
    "request_ledger_entries",
    "request_ledger_bytes",
    "active_checkpoint_bytes",
    "inflight_operations",
    "request_tombstone_count",
    "continuation_tombstone_count",
)
_PRODUCTION_MONOTONIC_COUNTER_FIELDS = (
    "session_tombstone_insertions",
    "session_tombstone_evictions",
    "session_already_absent_hits",
    "session_authority_mismatch_rejects",
    "request_tombstone_high_water",
    "request_tombstone_insertions",
    "request_tombstone_evictions",
    "request_already_absent_hits",
    "request_authority_mismatch_rejects",
    "continuation_tombstone_high_water",
    "continuation_tombstone_insertions",
    "continuation_tombstone_evictions",
    "continuation_already_absent_hits",
    "continuation_authority_mismatch_rejects",
    "high_water_active_sessions",
    "high_water_active_continuations",
    "high_water_checkpoint_bytes",
    "high_water_inflight_operations",
    "compacted_terminal_request_count",
    "total_branch_requests",
    "total_samples",
    "ownership_mismatch_rejections",
)
_RUNTIME_COMPONENT_DIGEST_FIELDS = (
    "callsite_manifest_sha256",
    "bridge_binary_sha256",
    "game_files_manifest_sha256",
    "mod_harmony_topology_sha256",
    "native_runtime_manifest_sha256",
    "content_addon_manifest_sha256",
    "prf_contract_sha256",
    "rng_control_profile_sha256",
    "engine_state_contract_sha256",
    "observation_contract_sha256",
    "legal_action_contract_sha256",
    "sanitized_transition_contract_sha256",
    "settling_contract_sha256",
    "runtime_topology_sha256",
)

# These minima are evidence-quality floors, not wire limits.  A caller may run a
# smaller diagnostic plan, but the corresponding gates then remain closed.
MIN_TRAJECTORY_DEPTH = 8
MIN_TRAJECTORY_REPEATS = 3
MIN_TREE_DEPTH = 3
MIN_TREE_BRANCHING = 2
MIN_TREE_NODES = 15
MIN_LIFECYCLE_CYCLES = 100
MIN_FRAME_CHECKS = 5
MIN_HIDDEN_SOURCE_PAIRS = 2
MIN_POLICY_ARTIFACTS_PER_KIND = 1

MAX_QUALIFICATION_REPORT_BYTES = 64 * 1024 * 1024
MAX_QUALIFICATION_WIRE_DEPTH = 64
MAX_QUALIFICATION_WIRE_NODES = 500_000
MAX_QUALIFICATION_MEASUREMENT_ROWS = 100_000
QUALIFICATION_WORK_BUDGET_PROFILE = (
    "soc-fair-stochastic-qualification-work-budget/1"
)
MAX_QUALIFICATION_SAMPLE_EXECUTIONS = 50_000
MAX_QUALIFICATION_SETTLE_PASS_EXECUTIONS = 5_000_000
MAX_QUALIFICATION_STABILITY_CAPTURES = 50_000
MAX_QUALIFICATION_RNG_TRACE_ROWS_ACROSS_MODES = 8_192
FRAME_QUALIFICATION_TIMEOUT_SECONDS = 30.0
FRAME_QUALIFICATION_POLL_INTERVAL_SECONDS = 0.01
MAX_FRAME_QUALIFICATION_POLL_ATTEMPTS = 4_096

_FrameRpcResultT = TypeVar("_FrameRpcResultT")


class _FrameQualificationTimeout(RuntimeError):
    """Internal control-flow marker; never serialized into qualification evidence."""


def _retry_frame_rpc_after_lost_ack(
    operation: Callable[[], _FrameRpcResultT],
) -> _FrameRpcResultT:
    """Retry one owner-bound idempotent frame RPC after an unknown ACK outcome."""

    try:
        return operation()
    except Exception:
        return operation()

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_UTC_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_REPORT_CONSTRUCTION_TOKEN = object()

QualificationExecutionStatus = Literal[
    "completed", "ineligible_runtime", "backend_unavailable"
]

CANONICAL_SANITIZED_TRANSITION_SHA256_PROJECTION = (
    "canonical_sanitized_transition_sha256"
)
UNMATCHED_DISTRIBUTION_BIN_LABEL = "unmatched"


@dataclass(frozen=True, slots=True)
class DistributionQualificationSpec:
    """Action-bound expectation over policy-visible sanitized transitions.

    Every non-null digest names one exact canonical
    :class:`SanitizedTransitionOutcome`.  The final null digest is a mandatory
    catch-all, so a bridge cannot silently discard an outcome that was absent from
    the preregistration.  Classification never reads EngineState or RNG state.
    """

    case_id: str
    sampling_mode: StochasticSamplingMode
    action_sha256: str
    bin_labels: tuple[str, ...]
    sanitized_transition_sha256_bins: tuple[str | None, ...]
    expected_probability_ppm: tuple[int, ...]
    minimum_samples: int
    maximum_total_variation_ppm: int
    outcome_projection: str = field(
        default=CANONICAL_SANITIZED_TRANSITION_SHA256_PROJECTION,
        init=False,
    )

    def __post_init__(self) -> None:
        _identifier(self.case_id, "distribution spec case_id")
        _sampling_mode(self.sampling_mode, "distribution spec sampling_mode")
        _sha256(self.action_sha256, "distribution spec action_sha256")
        labels = _unique_text_tuple(self.bin_labels, "distribution spec bin_labels")
        if not isinstance(self.sanitized_transition_sha256_bins, Sequence) or isinstance(
            self.sanitized_transition_sha256_bins,
            (str, bytes, bytearray),
        ):
            raise TypeError(
                "distribution spec sanitized_transition_sha256_bins must be a sequence"
            )
        transition_bins = tuple(self.sanitized_transition_sha256_bins)
        probabilities = _integer_tuple(
            self.expected_probability_ppm,
            "distribution spec expected_probability_ppm",
            minimum=0,
        )
        if (
            len(labels) < 2
            or len(labels) != len(transition_bins)
            or len(labels) != len(probabilities)
        ):
            raise ValueError("distribution spec requires matching multi-bin vectors")
        if labels[-1] != UNMATCHED_DISTRIBUTION_BIN_LABEL:
            raise ValueError("distribution spec final bin label must be 'unmatched'")
        if transition_bins[-1] is not None or any(
            value is None for value in transition_bins[:-1]
        ):
            raise ValueError(
                "distribution spec requires exactly one final null unmatched bin"
            )
        known_transition_bins = tuple(cast(str, value) for value in transition_bins[:-1])
        for index, digest in enumerate(known_transition_bins):
            _sha256(
                digest,
                f"distribution spec sanitized_transition_sha256_bins[{index}]",
            )
        if len(known_transition_bins) != len(set(known_transition_bins)):
            raise ValueError("distribution transition digests must be unique")
        if sum(probabilities) != 1_000_000:
            raise ValueError("distribution probabilities must sum to 1,000,000 ppm")
        _positive_int(self.minimum_samples, "distribution spec minimum_samples")
        if self.minimum_samples < 100:
            raise ValueError("distribution spec minimum_samples must be at least 100")
        _nonnegative_int(
            self.maximum_total_variation_ppm,
            "distribution spec maximum_total_variation_ppm",
        )
        if self.maximum_total_variation_ppm > 1_000_000:
            raise ValueError("distribution total-variation threshold exceeds one")
        object.__setattr__(self, "bin_labels", labels)
        object.__setattr__(
            self,
            "sanitized_transition_sha256_bins",
            transition_bins,
        )
        object.__setattr__(self, "expected_probability_ppm", probabilities)

    def to_wire(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "sampling_mode": self.sampling_mode,
            "action_sha256": self.action_sha256,
            "outcome_projection": self.outcome_projection,
            "bin_labels": list(self.bin_labels),
            "sanitized_transition_sha256_bins": list(
                self.sanitized_transition_sha256_bins
            ),
            "expected_probability_ppm": list(self.expected_probability_ppm),
            "minimum_samples": self.minimum_samples,
            "maximum_total_variation_ppm": self.maximum_total_variation_ppm,
        }


@dataclass(frozen=True, slots=True)
class FairStochasticQualificationPlan:
    """Closed qualification plan echoed by the unpublished bridge transaction."""

    samples_per_action: int = 4
    trajectory_depth: int = MIN_TRAJECTORY_DEPTH
    trajectory_repeats: int = MIN_TRAJECTORY_REPEATS
    tree_depth: int = MIN_TREE_DEPTH
    tree_branching: int = 3
    tree_max_nodes: int = 40
    lifecycle_cycles: int = MIN_LIFECYCLE_CYCLES
    frame_checks: int = MIN_FRAME_CHECKS
    settle_pass_limit: int = 256
    distribution_specs: tuple[DistributionQualificationSpec, ...] = ()
    failure_injections: tuple[str, ...] = _FAILURE_INJECTIONS
    sampling_modes: tuple[StochasticSamplingMode, ...] = _SAMPLING_MODES
    schema: str = field(default=FAIR_STOCHASTIC_QUALIFICATION_PLAN_SCHEMA, init=False)

    def __post_init__(self) -> None:
        _positive_int(self.samples_per_action, "qualification plan samples_per_action")
        if self.samples_per_action > MAX_FAIR_SAMPLES_PER_ACTION:
            raise ValueError("qualification samples_per_action exceeds the wire limit")
        for name in (
            "trajectory_depth",
            "trajectory_repeats",
            "tree_depth",
            "tree_branching",
            "tree_max_nodes",
            "lifecycle_cycles",
            "frame_checks",
            "settle_pass_limit",
        ):
            _positive_int(getattr(self, name), f"qualification plan {name}")
        if self.tree_max_nodes < self.tree_depth + 1:
            raise ValueError("qualification tree_max_nodes cannot cover tree_depth")
        specs = tuple(self.distribution_specs)
        if any(not isinstance(item, DistributionQualificationSpec) for item in specs):
            raise TypeError("distribution_specs must contain typed specifications")
        keys = [(item.case_id, item.sampling_mode) for item in specs]
        if keys != sorted(set(keys)):
            raise ValueError("distribution_specs must be unique and canonically sorted")
        failures = tuple(self.failure_injections)
        if failures != tuple(sorted(set(failures))):
            raise ValueError("failure_injections must be sorted and unique")
        if set(failures) - set(_FAILURE_INJECTIONS):
            raise ValueError("qualification plan contains an unsupported fault")
        modes = tuple(self.sampling_modes)
        if modes != _SAMPLING_MODES:
            raise ValueError("qualification /1 must exercise both sampling modes")
        object.__setattr__(self, "distribution_specs", specs)
        object.__setattr__(self, "failure_injections", failures)
        object.__setattr__(self, "sampling_modes", modes)

    @property
    def evidence_quality_minima_met(self) -> bool:
        return bool(
            self.trajectory_depth >= MIN_TRAJECTORY_DEPTH
            and self.trajectory_repeats >= MIN_TRAJECTORY_REPEATS
            and self.tree_depth >= MIN_TREE_DEPTH
            and self.tree_branching >= MIN_TREE_BRANCHING
            and self.tree_max_nodes >= MIN_TREE_NODES
            and self.lifecycle_cycles >= MIN_LIFECYCLE_CYCLES
            and self.frame_checks >= MIN_FRAME_CHECKS
            and set(self.failure_injections) == set(_FAILURE_INJECTIONS)
            and {spec.sampling_mode for spec in self.distribution_specs}
            == set(_SAMPLING_MODES)
        )

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "sampling_modes": list(self.sampling_modes),
            "samples_per_action": self.samples_per_action,
            "trajectory_depth": self.trajectory_depth,
            "trajectory_repeats": self.trajectory_repeats,
            "tree_depth": self.tree_depth,
            "tree_branching": self.tree_branching,
            "tree_max_nodes": self.tree_max_nodes,
            "lifecycle_cycles": self.lifecycle_cycles,
            "frame_checks": self.frame_checks,
            "settle_pass_limit": self.settle_pass_limit,
            "distribution_specs": [item.to_wire() for item in self.distribution_specs],
            "failure_injections": list(self.failure_injections),
        }


def _qualification_work_estimate(
    plan: FairStochasticQualificationPlan,
    *,
    action_count: int,
) -> dict[str, int]:
    """Return the canonical /1 conservative cross-field work estimate."""

    if not isinstance(plan, FairStochasticQualificationPlan):
        raise TypeError("qualification work estimate requires a typed plan")
    if type(action_count) is not int or not 2 <= action_count <= MAX_FAIR_BRANCH_ACTIONS:
        raise ValueError("qualification work estimate action_count is out of range")
    distribution_samples = sum(
        spec.minimum_samples for spec in plan.distribution_specs
    )
    lost_ack_extra = int("lost_ack_retry" in plan.failure_injections)
    sample_executions = (
        2 * action_count
        + 8
        + 6 * (action_count - 1) * plan.samples_per_action
        + 2 * plan.trajectory_repeats * plan.trajectory_depth
        + 2
        + distribution_samples
        + 4 * plan.trajectory_repeats * plan.trajectory_depth
        + 2
        + 2 * plan.lifecycle_cycles * (plan.tree_max_nodes + 2)
        + 2
        + 2 * (len(plan.failure_injections) + lost_ack_extra)
        + 2 * (action_count + 1)
        + 4
    )
    return {
        "sample_executions": sample_executions,
        "settle_pass_executions": sample_executions * plan.settle_pass_limit,
        "stability_captures": (
            4 * plan.trajectory_repeats * plan.trajectory_depth
            + 4 * plan.frame_checks
        ),
        "measurement_rows": (
            MAX_QUALIFICATION_RNG_TRACE_ROWS_ACROSS_MODES
            + 4
            + 2 * (action_count - 1) * plan.samples_per_action
            + plan.trajectory_repeats
            + 3
            + len(plan.distribution_specs)
            + 2 * plan.trajectory_repeats * plan.trajectory_depth
            + 4
            + 2
            + 2
            + 2 * len(plan.failure_injections)
            + 8
            + 2
        ),
    }


def _validate_qualification_work_budget(
    plan: FairStochasticQualificationPlan,
    *,
    action_count: int,
) -> None:
    estimate = _qualification_work_estimate(plan, action_count=action_count)
    limits = {
        "sample_executions": MAX_QUALIFICATION_SAMPLE_EXECUTIONS,
        "settle_pass_executions": MAX_QUALIFICATION_SETTLE_PASS_EXECUTIONS,
        "stability_captures": MAX_QUALIFICATION_STABILITY_CAPTURES,
        "measurement_rows": MAX_QUALIFICATION_MEASUREMENT_ROWS,
    }
    for counter, limit in limits.items():
        if estimate[counter] > limit:
            raise ValueError(
                f"{QUALIFICATION_WORK_BUDGET_PROFILE} {counter} estimate "
                f"{estimate[counter]} exceeds {limit}"
            )


@dataclass(frozen=True, slots=True, init=False)
class FairStochasticQualificationInput:
    """Immutable fixture-bound actions plus their closed preregistered plan."""

    _actions_json: bytes = field(repr=False)
    fixture_id: str
    latent_visibility_inventory_sha256: str
    plan: FairStochasticQualificationPlan
    schema: str = field(default=FAIR_STOCHASTIC_QUALIFICATION_INPUT_SCHEMA, init=False)

    def __init__(
        self,
        actions: Sequence[Mapping[str, Any]],
        plan: FairStochasticQualificationPlan,
        *,
        fixture_id: str,
        latent_visibility_inventory_sha256: str,
    ) -> None:
        if not isinstance(plan, FairStochasticQualificationPlan):
            raise TypeError("qualification input plan must be typed")
        validated_fixture_id = _identifier(
            fixture_id,
            "qualification input fixture_id",
        )
        inventory_digest = _sha256(
            latent_visibility_inventory_sha256,
            "qualification input latent_visibility_inventory_sha256",
        )
        owned = _owned_actions(actions)
        if len(owned) < 2:
            raise ValueError("qualification input requires at least two actions")
        if len(owned) * plan.samples_per_action > MAX_FAIR_OUTCOMES_PER_CALL:
            raise ValueError("qualification input probe action/sample product exceeds /1")
        _validate_distribution_action_bindings(plan, owned)
        _validate_qualification_work_budget(plan, action_count=len(owned))
        object.__setattr__(self, "_actions_json", _canonical_json(list(owned)))
        object.__setattr__(self, "fixture_id", validated_fixture_id)
        object.__setattr__(
            self,
            "latent_visibility_inventory_sha256",
            inventory_digest,
        )
        object.__setattr__(self, "plan", plan)
        object.__setattr__(self, "schema", FAIR_STOCHASTIC_QUALIFICATION_INPUT_SCHEMA)

    @property
    def actions(self) -> tuple[dict[str, Any], ...]:
        decoded = json.loads(self._actions_json.decode("utf-8"))
        return tuple(cast(dict[str, Any], action) for action in decoded)

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "fixture_id": self.fixture_id,
            "latent_visibility_inventory_sha256": (
                self.latent_visibility_inventory_sha256
            ),
            "actions": list(self.actions),
            "plan": self.plan.to_wire(),
        }


@runtime_checkable
class QualificationOnlyFairStochasticBackend(Protocol):
    """Privileged qualification surface with no production resource adoption.

    Implementations may address one private root EngineState internally.  They may
    return only typed probes and a closed aggregate measurement report: never a
    FairStochasticSession, continuation descriptor, or reusable branch handle.
    """

    def qualification_runtime_preflight(self) -> FairStochasticRuntimePreflight: ...

    def qualification_probe(
        self,
        actions: Sequence[Mapping[str, Any]],
        *,
        controller_seed: bytearray,
        samples_per_action: int,
    ) -> FairStochasticProbeResult: ...

    def qualification_run(
        self,
        *,
        qualification_run_id: str,
        fixture_id: str,
        latent_visibility_inventory_sha256: str,
        preflight: FairStochasticRuntimePreflight,
        actions: Sequence[Mapping[str, Any]],
        controller_seed: bytearray,
        plan: FairStochasticQualificationPlan,
    ) -> Mapping[str, Any]: ...

    def qualification_frame_begin(
        self,
        *,
        qualification_run_id: str,
        preflight: FairStochasticRuntimePreflight,
        actions: Sequence[Mapping[str, Any]],
        sampling_mode: StochasticSamplingMode,
        phase: FrameQualificationPhase,
        controller_seed: bytearray | None,
        required_check_count: int,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
    ) -> FairStochasticFrameQualificationBeginResult: ...

    def qualification_frame_check(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        expected_check_index: int,
        required_check_count: int,
        previous_frame_count: int,
    ) -> FairStochasticFrameQualificationCheckResult: ...

    def qualification_frame_finalize(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        required_check_count: int,
    ) -> FairStochasticFrameQualificationFinalizeResult: ...

    def qualification_frame_abort(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
    ) -> FairStochasticFrameQualificationAbortResult: ...


class IsolatedFairStochasticQualificationBackend:
    """Qualification-only adapter for one isolated environment/root state.

    The corresponding C# ``qualification_run`` RPC is intentionally not a
    production capability.  Older bridges reject it and the runner records a
    fail-closed ``backend_unavailable`` report.
    """

    __slots__ = ("_env", "_root")

    def __init__(self, env: IsolatedSimulationEnv, root: EngineState) -> None:
        if not isinstance(env, IsolatedSimulationEnv):
            raise TypeError("env must be IsolatedSimulationEnv")
        env._require_owned_engine_state(root)
        self._env = env
        self._root = root

    def qualification_runtime_preflight(self) -> FairStochasticRuntimePreflight:
        root = self._env._require_owned_engine_state(self._root)
        preflight_id = new_fair_stochastic_preflight_id()
        request = {
            "schema": "soc-fair-stochastic-runtime-preflight-request/1",
            "simulation_id": self._env.simulation_id,
            "preflight_id": preflight_id,
            "root_state_id": root._bridge_state_id,
        }
        validate_fair_stochastic_runtime_preflight_request(request)
        return self._env._private_sim_call(
            "fair_stochastic_runtime_preflight",
            request,
            sensitive_fields=frozenset({"root_state_id"}),
            parse_response=lambda response: (
                validate_fair_stochastic_runtime_preflight(
                    response,
                    simulation_id=self._env.simulation_id,
                    preflight_id=preflight_id,
                    root_state_id=root._bridge_state_id,
                )
            ),
        )

    def qualification_probe(
        self,
        actions: Sequence[Mapping[str, Any]],
        *,
        controller_seed: bytearray,
        samples_per_action: int,
    ) -> FairStochasticProbeResult:
        return self._env.probe_fair_stochastic(
            self._root,
            [deepcopy(dict(action)) for action in actions],
            controller_seed=controller_seed,
            samples_per_action=samples_per_action,
        )

    def qualification_run(
        self,
        *,
        qualification_run_id: str,
        fixture_id: str,
        latent_visibility_inventory_sha256: str,
        preflight: FairStochasticRuntimePreflight,
        actions: Sequence[Mapping[str, Any]],
        controller_seed: bytearray,
        plan: FairStochasticQualificationPlan,
    ) -> Mapping[str, Any]:
        root = self._env._require_owned_engine_state(self._root)
        _qualification_run_id(qualification_run_id)
        validated_fixture_id = _identifier(
            fixture_id,
            "qualification fixture_id",
        )
        inventory_digest = _sha256(
            latent_visibility_inventory_sha256,
            "qualification latent_visibility_inventory_sha256",
        )
        if preflight.simulation_id != self._env.simulation_id:
            raise ValueError("qualification preflight belongs to another simulation")
        seed_wire = list(controller_seed)
        request = {
            "schema": FAIR_STOCHASTIC_QUALIFICATION_RUN_REQUEST_SCHEMA,
            "qualification_run_id": qualification_run_id,
            "fixture_id": validated_fixture_id,
            "latent_visibility_inventory_sha256": inventory_digest,
            "simulation_id": self._env.simulation_id,
            "root_state_id": root._bridge_state_id,
            "preflight": fair_stochastic_preflight_reference(preflight),
            "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
            "controller_seed": seed_wire,
            "actions": [deepcopy(dict(action)) for action in actions],
            "plan": plan.to_wire(),
        }
        try:
            validate_fair_stochastic_qualification_run_request(request)
            return self._env._private_sim_call(
                "fair_stochastic_qualification_run",
                request,
                sensitive_fields=frozenset({"root_state_id", "controller_seed"}),
                parse_response=lambda response: (
                    validate_fair_stochastic_qualification_core_report(
                        response,
                        qualification_run_id=qualification_run_id,
                        fixture_id=validated_fixture_id,
                        latent_visibility_inventory_sha256=inventory_digest,
                        simulation_id=self._env.simulation_id,
                        preflight=preflight,
                        plan=plan,
                        actions=actions,
                    )
                ),
            )
        finally:
            scrub_controller_seed_material(seed_wire)

    def qualification_frame_begin(
        self,
        *,
        qualification_run_id: str,
        preflight: FairStochasticRuntimePreflight,
        actions: Sequence[Mapping[str, Any]],
        sampling_mode: StochasticSamplingMode,
        phase: FrameQualificationPhase,
        controller_seed: bytearray | None,
        required_check_count: int,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
    ) -> FairStochasticFrameQualificationBeginResult:
        root = self._env._require_owned_engine_state(self._root)
        seed_wire = None if controller_seed is None else list(controller_seed)
        request: dict[str, Any] = {
            "schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA,
            "qualification_run_id": qualification_run_id,
            "simulation_id": self._env.simulation_id,
            "lease_id": credentials.lease_id,
            "cleanup_capability": credentials.cleanup_capability,
            "root_state_id": root._bridge_state_id,
            "preflight": fair_stochastic_preflight_reference(preflight),
            "sampling_mode": sampling_mode,
            "phase": phase,
            "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
            "controller_seed": seed_wire,
            "actions": [deepcopy(dict(action)) for action in actions],
            "required_check_count": required_check_count,
        }
        try:
            validate_fair_stochastic_frame_qualification_begin_request(request)
            return self._env._private_sim_call(
                "fair_stochastic_qualification_frame_begin",
                request,
                sensitive_fields=frozenset(
                    {
                        "lease_id",
                        "cleanup_capability",
                        "root_state_id",
                        "controller_seed",
                    }
                ),
                parse_response=lambda response: (
                    validate_fair_stochastic_frame_qualification_begin_response(
                        response,
                        simulation_id=self._env.simulation_id,
                        lease_id=credentials.lease_id,
                        expected_phase=phase,
                        required_check_count=required_check_count,
                    )
                ),
            )
        finally:
            scrub_fair_stochastic_frame_qualification_request_secrets(request)

    def qualification_frame_check(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        expected_check_index: int,
        required_check_count: int,
        previous_frame_count: int,
    ) -> FairStochasticFrameQualificationCheckResult:
        request = self._frame_control_request(
            FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA,
            credentials,
        )
        request["expected_check_index"] = expected_check_index
        try:
            validate_fair_stochastic_frame_qualification_check_request(
                request,
                required_check_count=required_check_count,
            )
            return self._env._private_sim_call(
                "fair_stochastic_qualification_frame_check",
                request,
                sensitive_fields=frozenset({"lease_id", "cleanup_capability"}),
                parse_response=lambda response: (
                    validate_fair_stochastic_frame_qualification_check_response(
                        response,
                        simulation_id=self._env.simulation_id,
                        lease_id=credentials.lease_id,
                        expected_phase=phase,
                        expected_check_index=expected_check_index,
                        required_check_count=required_check_count,
                        previous_frame_count=previous_frame_count,
                    )
                ),
            )
        finally:
            scrub_fair_stochastic_frame_qualification_request_secrets(request)

    def qualification_frame_finalize(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        required_check_count: int,
    ) -> FairStochasticFrameQualificationFinalizeResult:
        request = self._frame_control_request(
            FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA,
            credentials,
        )
        try:
            validate_fair_stochastic_frame_qualification_finalize_request(request)
            return self._env._private_sim_call(
                "fair_stochastic_qualification_frame_finalize",
                request,
                sensitive_fields=frozenset({"lease_id", "cleanup_capability"}),
                parse_response=lambda response: (
                    validate_fair_stochastic_frame_qualification_finalize_response(
                        response,
                        simulation_id=self._env.simulation_id,
                        lease_id=credentials.lease_id,
                        expected_phase=phase,
                        required_check_count=required_check_count,
                    )
                ),
            )
        finally:
            scrub_fair_stochastic_frame_qualification_request_secrets(request)

    def qualification_frame_abort(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
    ) -> FairStochasticFrameQualificationAbortResult:
        request = self._frame_control_request(
            FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA,
            credentials,
        )
        try:
            validate_fair_stochastic_frame_qualification_abort_request(request)
            return self._env._private_sim_call(
                "fair_stochastic_qualification_frame_abort",
                request,
                sensitive_fields=frozenset({"lease_id", "cleanup_capability"}),
                parse_response=lambda response: (
                    validate_fair_stochastic_frame_qualification_abort_response(
                        response,
                        simulation_id=self._env.simulation_id,
                        lease_id=credentials.lease_id,
                        expected_phase=phase,
                    )
                ),
            )
        finally:
            scrub_fair_stochastic_frame_qualification_request_secrets(request)

    def _frame_control_request(
        self,
        schema: str,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
    ) -> dict[str, Any]:
        return {
            "schema": schema,
            "simulation_id": self._env.simulation_id,
            "lease_id": credentials.lease_id,
            "cleanup_capability": credentials.cleanup_capability,
        }


@dataclass(frozen=True, slots=True)
class FairStochasticQualificationRunReport:
    """Validated report plus canonical digest; never an authorization object."""

    document: Mapping[str, Any]
    report_sha256: str
    _construction_token: object = field(repr=False, compare=False, default=None)

    def __post_init__(self) -> None:
        if self._construction_token is not _REPORT_CONSTRUCTION_TOKEN:
            raise TypeError("qualification reports are created by the closed validator")
        object.__setattr__(
            self,
            "document",
            _freeze_json(deepcopy(dict(self.document))),
        )

    @property
    def all_gates_passed(self) -> bool:
        return bool(self.document["all_gates_passed"])

    @property
    def evidence_candidate_eligible(self) -> bool:
        return bool(self.document["evidence_candidate_eligible"])

    def to_dict(self) -> dict[str, Any]:
        return cast(dict[str, Any], _thaw_json(self.document))


class FairStochasticQualificationRunner:
    """Run probes/core measurements and derive all ten qualification gates."""

    def __init__(
        self,
        backend: QualificationOnlyFairStochasticBackend,
        *,
        plan: FairStochasticQualificationPlan | None = None,
        runner_id: str = FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID,
    ) -> None:
        for method in (
            "qualification_runtime_preflight",
            "qualification_probe",
            "qualification_run",
            "qualification_frame_begin",
            "qualification_frame_check",
            "qualification_frame_finalize",
            "qualification_frame_abort",
        ):
            if not callable(getattr(backend, method, None)):
                raise TypeError(f"qualification backend is missing {method}()")
        _expect(
            runner_id,
            FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID,
            "qualification runner_id",
        )
        self._backend = backend
        self._plan = plan or FairStochasticQualificationPlan()
        self._runner_id = runner_id

    def run(
        self,
        actions: Sequence[Mapping[str, Any]],
        *,
        fixture_id: str,
        latent_visibility_inventory_sha256: str,
        exact_simulation_report: Mapping[str, Any],
        exact_simulation_runtime_binding: Mapping[str, Any] | None = None,
        controller_seed: bytes | bytearray | memoryview | None = None,
        qualification_run_id: str | None = None,
    ) -> FairStochasticQualificationRunReport:
        """Execute a non-authorizing run and return a strictly validated report."""

        owned_actions = _owned_actions(actions)
        expected_fixture_id = _identifier(
            fixture_id,
            "qualification fixture_id",
        )
        inventory_digest = _sha256(
            latent_visibility_inventory_sha256,
            "qualification latent_visibility_inventory_sha256",
        )
        if len(owned_actions) < 2:
            raise ValueError("qualification requires at least two distinct actions")
        _validate_distribution_action_bindings(self._plan, owned_actions)
        _validate_qualification_work_budget(
            self._plan,
            action_count=len(owned_actions),
        )
        if len(owned_actions) * self._plan.samples_per_action > MAX_FAIR_OUTCOMES_PER_CALL:
            raise ValueError("probe action/sample product exceeds the /1 limit")
        exact = _owned_json_tree(exact_simulation_report, "exact simulation report")
        validate_qualification_report(
            exact,
            require_canonical=True,
            require_fixture_id=True,
        )
        if exact["fixture_id"] != expected_fixture_id:
            raise ValueError(
                "qualification input fixture_id does not match exact-simulation evidence"
            )
        exact_binding_input = (
            None
            if exact_simulation_runtime_binding is None
            else _owned_json_tree(
                exact_simulation_runtime_binding,
                "exact simulation runtime binding",
            )
        )
        run_id = (
            new_fair_stochastic_qualification_run_id()
            if qualification_run_id is None
            else _qualification_run_id(qualification_run_id)
        )
        seed = _owned_controller_seed(controller_seed)
        try:
            preflight = self._backend.qualification_runtime_preflight()
            if not isinstance(preflight, FairStochasticRuntimePreflight):
                raise TypeError("qualification backend returned an invalid preflight")
            eligible = fair_stochastic_runtime_is_evidence_eligible(preflight.runtime)
            exact_binding: dict[str, Any] | None
            if eligible:
                if exact_binding_input is None:
                    raise ValueError(
                        "real-game stochastic qualification requires a complete "
                        "exact-simulation runtime binding"
                    )
                exact_binding = validate_exact_simulation_runtime_binding(
                    exact_binding_input,
                    exact_simulation_report=exact,
                    runtime=preflight.runtime,
                )
            else:
                exact_binding = None
            execution_status: QualificationExecutionStatus
            probes: list[dict[str, Any]] = []
            core: dict[str, Any] | None = None
            frame_qualification: list[dict[str, Any]] = []
            if not eligible:
                execution_status = "ineligible_runtime"
            else:
                try:
                    probe_action_count = min(
                        len(owned_actions) - 1,
                        max(1, MAX_FAIR_OUTCOMES_PER_CALL // self._plan.samples_per_action - 1),
                    )
                    baseline_actions = owned_actions[:probe_action_count]
                    probe_orders = (
                        baseline_actions,
                        tuple(reversed(baseline_actions)),
                        owned_actions[: probe_action_count + 1],
                    )
                    for order in probe_orders:
                        probe_seed = bytearray(seed)
                        try:
                            probe = self._backend.qualification_probe(
                                order,
                                controller_seed=probe_seed,
                                samples_per_action=self._plan.samples_per_action,
                            )
                        finally:
                            scrub_controller_seed_material(probe_seed)
                        if not isinstance(probe, FairStochasticProbeResult):
                            raise TypeError("qualification backend returned an invalid probe")
                        probes.append(_probe_to_wire(probe))

                    core_seed = bytearray(seed)
                    try:
                        raw_core = self._backend.qualification_run(
                            qualification_run_id=run_id,
                            fixture_id=expected_fixture_id,
                            latent_visibility_inventory_sha256=inventory_digest,
                            preflight=preflight,
                            actions=owned_actions,
                            controller_seed=core_seed,
                            plan=self._plan,
                        )
                    finally:
                        scrub_controller_seed_material(core_seed)
                    core = validate_fair_stochastic_qualification_core_report(
                        raw_core,
                        qualification_run_id=run_id,
                        fixture_id=expected_fixture_id,
                        latent_visibility_inventory_sha256=inventory_digest,
                        simulation_id=preflight.simulation_id,
                        preflight=preflight,
                        plan=self._plan,
                        actions=owned_actions,
                    )
                    frame_qualification = self._run_frame_qualification_matrix(
                        qualification_run_id=run_id,
                        preflight=preflight,
                        actions=owned_actions,
                        controller_seed=seed,
                    )
                    execution_status = "completed"
                except (NotImplementedError, RuntimeError):
                    # Private transports redact details by design.  Preserve only a
                    # closed availability result, never an exception/seed echo.
                    probes = []
                    core = None
                    frame_qualification = []
                    execution_status = "backend_unavailable"

            document = _build_report_document(
                runner_id=self._runner_id,
                qualification_run_id=run_id,
                fixture_id=expected_fixture_id,
                latent_visibility_inventory_sha256=inventory_digest,
                execution_status=execution_status,
                preflight=preflight,
                plan=self._plan,
                actions=owned_actions,
                exact_simulation_report=exact,
                exact_simulation_runtime_binding=exact_binding,
                probes=probes,
                core_report=core,
                frame_qualification=frame_qualification,
            )
            return validate_fair_stochastic_qualification_run_report(document)
        finally:
            scrub_controller_seed_material(seed)

    def _run_frame_qualification_matrix(
        self,
        *,
        qualification_run_id: str,
        preflight: FairStochasticRuntimePreflight,
        actions: Sequence[Mapping[str, Any]],
        controller_seed: bytearray,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for mode in _SAMPLING_MODES:
            for phase in _FRAME_QUALIFICATION_PHASES:
                rows.append(
                    self._run_frame_qualification_case(
                        qualification_run_id=qualification_run_id,
                        preflight=preflight,
                        actions=actions,
                        sampling_mode=mode,
                        phase=phase,
                        controller_seed=controller_seed,
                    )
                )
        return rows

    def _run_frame_qualification_case(
        self,
        *,
        qualification_run_id: str,
        preflight: FairStochasticRuntimePreflight,
        actions: Sequence[Mapping[str, Any]],
        sampling_mode: StochasticSamplingMode,
        phase: FrameQualificationPhase,
        controller_seed: bytearray,
    ) -> dict[str, Any]:
        credentials = new_fair_stochastic_frame_qualification_lease_credentials()
        begin: FairStochasticFrameQualificationBeginResult | None = None
        accepted_checks: list[FairStochasticFrameQualificationCheckResult] = []
        finalize: FairStochasticFrameQualificationFinalizeResult | None = None
        abort: FairStochasticFrameQualificationAbortResult | None = None
        begin_replay_verified = False
        check_replays_verified = True
        finalize_replay_verified = False
        abort_replay_verified = False
        failure_code: str | None = None
        case_seed = (
            bytearray(controller_seed)
            if sampling_mode == CONTROLLER_REPRODUCIBLE
            else None
        )
        try:
            begin = _retry_frame_rpc_after_lost_ack(
                lambda: self._backend.qualification_frame_begin(
                    qualification_run_id=qualification_run_id,
                    preflight=preflight,
                    actions=actions,
                    sampling_mode=sampling_mode,
                    phase=phase,
                    controller_seed=case_seed,
                    required_check_count=self._plan.frame_checks,
                    credentials=credentials,
                )
            )
            begin_retry = _retry_frame_rpc_after_lost_ack(
                lambda: self._backend.qualification_frame_begin(
                    qualification_run_id=qualification_run_id,
                    preflight=preflight,
                    actions=actions,
                    sampling_mode=sampling_mode,
                    phase=phase,
                    controller_seed=case_seed,
                    required_check_count=self._plan.frame_checks,
                    credentials=credentials,
                )
            )
            begin_replay_verified = (
                _frame_begin_semantic_evidence(begin)
                == _frame_begin_semantic_evidence(begin_retry)
            )
            if begin.status == "no_nonterminal_continuation":
                failure_code = "no_nonterminal_continuation"
            else:
                previous_frame = begin.begin_frame_count
                deadline = time.monotonic() + FRAME_QUALIFICATION_TIMEOUT_SECONDS
                poll_attempts = 0
                for expected_index in range(1, self._plan.frame_checks + 1):
                    while True:
                        poll_attempts += 1
                        if (
                            poll_attempts > MAX_FRAME_QUALIFICATION_POLL_ATTEMPTS
                            or time.monotonic() >= deadline
                        ):
                            raise _FrameQualificationTimeout(
                                "frame qualification did not observe enough Unity frames"
                            )
                        check = _retry_frame_rpc_after_lost_ack(
                            lambda: self._backend.qualification_frame_check(
                                credentials=credentials,
                                phase=phase,
                                expected_check_index=expected_index,
                                required_check_count=self._plan.frame_checks,
                                previous_frame_count=previous_frame,
                            )
                        )
                        if check.status == "pending_frame_advance":
                            time.sleep(FRAME_QUALIFICATION_POLL_INTERVAL_SECONDS)
                            continue
                        replay = _retry_frame_rpc_after_lost_ack(
                            lambda: self._backend.qualification_frame_check(
                                credentials=credentials,
                                phase=phase,
                                expected_check_index=expected_index,
                                required_check_count=self._plan.frame_checks,
                                previous_frame_count=previous_frame,
                            )
                        )
                        check_replays_verified = bool(
                            check_replays_verified
                            and _frame_check_evidence(check)
                            == _frame_check_evidence(replay)
                        )
                        accepted_checks.append(check)
                        previous_frame = check.frame_count
                        break

                finalize = _retry_frame_rpc_after_lost_ack(
                    lambda: self._backend.qualification_frame_finalize(
                        credentials=credentials,
                        phase=phase,
                        required_check_count=self._plan.frame_checks,
                    )
                )
                finalize_retry = _retry_frame_rpc_after_lost_ack(
                    lambda: self._backend.qualification_frame_finalize(
                        credentials=credentials,
                        phase=phase,
                        required_check_count=self._plan.frame_checks,
                    )
                )
                finalize_replay_verified = bool(
                    _frame_finalize_semantic_evidence(finalize)
                    == _frame_finalize_semantic_evidence(finalize_retry)
                )
                if finalize.result_code != "finalized":
                    failure_code = finalize.result_code
        except _FrameQualificationTimeout:
            failure_code = failure_code or "insufficient_frames"
        except Exception:
            failure_code = failure_code or "backend_unavailable"
        finally:
            if case_seed is not None:
                scrub_controller_seed_material(case_seed)
            try:
                abort = _retry_frame_rpc_after_lost_ack(
                    lambda: self._backend.qualification_frame_abort(
                        credentials=credentials,
                        phase=phase,
                    )
                )
                if abort.result_code == "cleanup_failed":
                    failure_code = failure_code or "cleanup_failed"
                abort_retry = _retry_frame_rpc_after_lost_ack(
                    lambda: self._backend.qualification_frame_abort(
                        credentials=credentials,
                        phase=phase,
                    )
                )
                if abort_retry.result_code == "cleanup_failed":
                    failure_code = failure_code or "cleanup_failed"
                abort_replay_verified = _frame_abort_replay_is_idempotent(
                    abort,
                    abort_retry,
                )
                abort = abort_retry
            except Exception:
                failure_code = failure_code or "backend_unavailable"

        cleanup_complete = bool(
            (abort is not None and abort.cleanup_complete)
            or (finalize is not None and finalize.cleanup_complete)
            or (begin is not None and begin.cleanup_complete)
        )
        if not begin_replay_verified or not check_replays_verified:
            failure_code = failure_code or "idempotence_unverified"
        if begin is not None and begin.status == "holding" and finalize is not None:
            if not finalize_replay_verified:
                failure_code = failure_code or "idempotence_unverified"
        if not abort_replay_verified:
            failure_code = failure_code or "idempotence_unverified"
        if not cleanup_complete:
            failure_code = failure_code or "cleanup_failed"

        row = {
            "schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_EVIDENCE_SCHEMA,
            "case_id": f"frame-{sampling_mode}-{phase}",
            "sampling_mode": sampling_mode,
            "phase": phase,
            "begin": None if begin is None else _frame_begin_evidence(begin),
            "accepted_checks": [
                _frame_check_evidence(check) for check in accepted_checks
            ],
            "finalize": (
                None if finalize is None else _frame_finalize_evidence(finalize)
            ),
            "abort": None if abort is None else _frame_abort_evidence(abort),
            "begin_replay_verified": begin_replay_verified,
            "check_replays_verified": check_replays_verified,
            "finalize_replay_verified": finalize_replay_verified,
            "abort_replay_verified": abort_replay_verified,
            "cleanup_complete": cleanup_complete,
            "failure_code": failure_code,
        }
        _validate_frame_qualification_evidence_row(
            row,
            required_check_count=self._plan.frame_checks,
        )
        return row


def new_fair_stochastic_qualification_run_id() -> str:
    return FAIR_STOCHASTIC_QUALIFICATION_RUN_ID_PREFIX + secrets.token_hex(16)


def canonical_qualification_action_sha256(action: Mapping[str, Any]) -> str:
    """Digest one closed semantic action for distribution preregistration."""

    if not isinstance(action, Mapping):
        raise TypeError("qualification action must be an object")
    owned = deepcopy(dict(action))
    validate_action(owned)
    return _canonical_sha256(owned)


def canonical_sanitized_transition_sha256(
    transition: SanitizedTransitionOutcome,
) -> str:
    """Digest exactly the policy-visible transition classification domain."""

    if not isinstance(transition, SanitizedTransitionOutcome):
        raise TypeError("transition must be a SanitizedTransitionOutcome")
    return _canonical_sha256(_sanitized_transition_to_wire(transition))


def _frame_begin_evidence(
    value: FairStochasticFrameQualificationBeginResult,
) -> dict[str, Any]:
    return {
        "schema": value.schema,
        "status": value.status,
        "required_check_count": value.required_check_count,
        "accepted_check_count": value.accepted_check_count,
        "begin_frame_count": value.begin_frame_count,
        "cleanup_complete": value.cleanup_complete,
        "terminal_cache_metrics": dict(value.terminal_cache_metrics),
    }


def _frame_begin_semantic_evidence(
    value: FairStochasticFrameQualificationBeginResult,
) -> dict[str, Any]:
    evidence = _frame_begin_evidence(value)
    evidence.pop("terminal_cache_metrics")
    return evidence


def _frame_check_evidence(
    value: FairStochasticFrameQualificationCheckResult,
) -> dict[str, Any]:
    return {
        "schema": value.schema,
        "status": value.status,
        "check_index": value.check_index,
        "frame_count": value.frame_count,
        "frame_counter_wrapped": value.frame_counter_wrapped,
        "accepted_check_count": value.accepted_check_count,
        "reactive_queue_depth": value.reactive_queue_depth,
        "shared_dispatch_queue_depth": value.shared_dispatch_queue_depth,
        "complete_engine_state_unchanged": value.complete_engine_state_unchanged,
        "queues_empty": value.queues_empty,
        "runtime_binding_unchanged": value.runtime_binding_unchanged,
        "live_state_unchanged": value.live_state_unchanged,
        "topology_unchanged": value.topology_unchanged,
    }


def _frame_finalize_evidence(
    value: FairStochasticFrameQualificationFinalizeResult,
) -> dict[str, Any]:
    return {
        "schema": value.schema,
        "result_code": value.result_code,
        "finalized": value.finalized,
        "already_absent": value.already_absent,
        "required_check_count": value.required_check_count,
        "accepted_check_count": value.accepted_check_count,
        "distinct_frame_count": value.distinct_frame_count,
        "begin_frame_count": value.begin_frame_count,
        "last_frame_count": value.last_frame_count,
        "frame_counter_wrapped": value.frame_counter_wrapped,
        "reactive_queue_depth": value.reactive_queue_depth,
        "shared_dispatch_queue_depth": value.shared_dispatch_queue_depth,
        "complete_engine_state_unchanged": value.complete_engine_state_unchanged,
        "queues_empty": value.queues_empty,
        "runtime_binding_unchanged": value.runtime_binding_unchanged,
        "live_state_unchanged": value.live_state_unchanged,
        "topology_unchanged": value.topology_unchanged,
        "continuation_observe_count": value.continuation_observe_count,
        "continuation_legal_actions_count": value.continuation_legal_actions_count,
        "continuation_release_count": value.continuation_release_count,
        "branch_commit_count": value.branch_commit_count,
        "branch_rollback_count": value.branch_rollback_count,
        "session_release_count": value.session_release_count,
        "idempotent_retry_count": value.idempotent_retry_count,
        "cleanup_complete": value.cleanup_complete,
        "production_lifecycle_before": (
            None
            if value.production_lifecycle_before is None
            else dict(value.production_lifecycle_before)
        ),
        "production_lifecycle_after": (
            None
            if value.production_lifecycle_after is None
            else dict(value.production_lifecycle_after)
        ),
        "terminal_cache_metrics": dict(value.terminal_cache_metrics),
    }


def _frame_finalize_semantic_evidence(
    value: FairStochasticFrameQualificationFinalizeResult,
) -> dict[str, Any]:
    evidence = _frame_finalize_evidence(value)
    evidence.pop("terminal_cache_metrics")
    return evidence


def _frame_abort_evidence(
    value: FairStochasticFrameQualificationAbortResult,
) -> dict[str, Any]:
    return {
        "schema": value.schema,
        "result_code": value.result_code,
        "aborted": value.aborted,
        "already_absent": value.already_absent,
        "cleanup_complete": value.cleanup_complete,
        "terminal_cache_metrics": dict(value.terminal_cache_metrics),
    }


def _frame_abort_semantic_evidence(
    value: FairStochasticFrameQualificationAbortResult,
) -> dict[str, Any]:
    evidence = _frame_abort_evidence(value)
    evidence.pop("terminal_cache_metrics")
    return evidence


def _frame_abort_replay_is_idempotent(
    first: FairStochasticFrameQualificationAbortResult,
    second: FairStochasticFrameQualificationAbortResult,
) -> bool:
    return bool(
        first.cleanup_complete
        and second.cleanup_complete
        and first.result_code in {"aborted", "already_absent"}
        and second.result_code == "already_absent"
    )


_REDACTED_FRAME_VALIDATION_SIMULATION_ID = "report-redacted-frame-simulation"
_REDACTED_FRAME_VALIDATION_LEASE_ID = (
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_PREFIX + "0" * 32
)
_FRAME_FAILURE_CODES = (
    "backend_unavailable",
    "no_nonterminal_continuation",
    "insufficient_frames",
    "proof_failed",
    "cleanup_failed",
    "idempotence_unverified",
)


def _frame_redacted_wire(
    value: Mapping[str, Any],
    *,
    phase: FrameQualificationPhase,
) -> dict[str, Any]:
    result = deepcopy(dict(value))
    result["simulation_id"] = _REDACTED_FRAME_VALIDATION_SIMULATION_ID
    result["lease_id"] = _REDACTED_FRAME_VALIDATION_LEASE_ID
    result["phase"] = phase
    return result


def _validate_frame_qualification_evidence(
    value: Any,
    *,
    required_check_count: int,
    allow_empty: bool,
) -> list[dict[str, Any]]:
    rows_raw = _sequence(value, "report.frame_qualification")
    if not rows_raw:
        if allow_empty:
            return []
        raise ValueError("completed qualification requires frame evidence")
    expected_coordinates = [
        (mode, phase)
        for mode in _SAMPLING_MODES
        for phase in _FRAME_QUALIFICATION_PHASES
    ]
    if len(rows_raw) != len(expected_coordinates):
        raise ValueError("frame qualification must cover both phases and modes")
    rows: list[dict[str, Any]] = []
    for index, (row_value, coordinate) in enumerate(
        zip(rows_raw, expected_coordinates, strict=True)
    ):
        row = _owned_json_tree(
            row_value,
            f"report.frame_qualification[{index}]",
        )
        _validate_frame_qualification_evidence_row(
            row,
            required_check_count=required_check_count,
        )
        if (row["sampling_mode"], row["phase"]) != coordinate:
            raise ValueError("frame qualification rows are not canonically ordered")
        rows.append(row)
    return rows


def _validate_frame_qualification_evidence_row(
    value: Mapping[str, Any],
    *,
    required_check_count: int,
) -> None:
    row = _mapping(value, "frame qualification evidence")
    _exact_keys(
        row,
        {
            "schema",
            "case_id",
            "sampling_mode",
            "phase",
            "begin",
            "accepted_checks",
            "finalize",
            "abort",
            "begin_replay_verified",
            "check_replays_verified",
            "finalize_replay_verified",
            "abort_replay_verified",
            "cleanup_complete",
            "failure_code",
        },
        "frame qualification evidence",
    )
    _expect(
        row["schema"],
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_EVIDENCE_SCHEMA,
        "frame qualification evidence.schema",
    )
    mode = _sampling_mode(
        row["sampling_mode"],
        "frame qualification evidence.sampling_mode",
    )
    phase = cast(
        FrameQualificationPhase,
        _enum(
            row["phase"],
            _FRAME_QUALIFICATION_PHASES,
            "frame qualification evidence.phase",
        ),
    )
    _expect(
        row["case_id"],
        f"frame-{mode}-{phase}",
        "frame qualification evidence.case_id",
    )
    for field_name in (
        "begin_replay_verified",
        "check_replays_verified",
        "finalize_replay_verified",
        "abort_replay_verified",
        "cleanup_complete",
    ):
        _boolean(row[field_name], f"frame qualification evidence.{field_name}")
    failure_code = row["failure_code"]
    if failure_code is not None:
        _enum(
            failure_code,
            _FRAME_FAILURE_CODES,
            "frame qualification evidence.failure_code",
        )
    if _policy_leak_paths(row):
        raise ValueError("frame qualification evidence contains controller-only material")

    begin_value = row["begin"]
    begin: FairStochasticFrameQualificationBeginResult | None = None
    if begin_value is not None:
        begin = validate_fair_stochastic_frame_qualification_begin_response(
            _frame_redacted_wire(_mapping(begin_value, "frame begin evidence"), phase=phase),
            simulation_id=_REDACTED_FRAME_VALIDATION_SIMULATION_ID,
            lease_id=_REDACTED_FRAME_VALIDATION_LEASE_ID,
            expected_phase=phase,
            required_check_count=required_check_count,
        )

    checks_raw = _sequence(
        row["accepted_checks"],
        "frame qualification evidence.accepted_checks",
    )
    if len(checks_raw) > required_check_count:
        raise ValueError("frame qualification contains too many accepted checks")
    previous_frame = begin.begin_frame_count if begin is not None else None
    for index, check_value in enumerate(checks_raw, start=1):
        if previous_frame is None:
            raise ValueError("frame checks require a successful begin")
        check = validate_fair_stochastic_frame_qualification_check_response(
            _frame_redacted_wire(
                _mapping(check_value, "frame check evidence"),
                phase=phase,
            ),
            simulation_id=_REDACTED_FRAME_VALIDATION_SIMULATION_ID,
            lease_id=_REDACTED_FRAME_VALIDATION_LEASE_ID,
            expected_phase=phase,
            expected_check_index=index,
            required_check_count=required_check_count,
            previous_frame_count=previous_frame,
        )
        if check.status != "accepted":
            raise ValueError("saved frame evidence may contain only accepted checks")
        previous_frame = check.frame_count

    finalize_value = row["finalize"]
    finalize: FairStochasticFrameQualificationFinalizeResult | None = None
    if finalize_value is not None:
        finalize = validate_fair_stochastic_frame_qualification_finalize_response(
            _frame_redacted_wire(
                _mapping(finalize_value, "frame finalize evidence"),
                phase=phase,
            ),
            simulation_id=_REDACTED_FRAME_VALIDATION_SIMULATION_ID,
            lease_id=_REDACTED_FRAME_VALIDATION_LEASE_ID,
            expected_phase=phase,
            required_check_count=required_check_count,
        )
        if begin is None or finalize.begin_frame_count != begin.begin_frame_count:
            raise ValueError("frame finalize/begin coordinates disagree")
        if finalize.accepted_check_count != len(checks_raw):
            raise ValueError("frame finalize/check counts disagree")
        if checks_raw and finalize.last_frame_count != previous_frame:
            raise ValueError("frame finalize/check frame counts disagree")

    abort_value = row["abort"]
    abort: FairStochasticFrameQualificationAbortResult | None = None
    if abort_value is not None:
        abort = validate_fair_stochastic_frame_qualification_abort_response(
            _frame_redacted_wire(
                _mapping(abort_value, "frame abort evidence"),
                phase=phase,
            ),
            simulation_id=_REDACTED_FRAME_VALIDATION_SIMULATION_ID,
            lease_id=_REDACTED_FRAME_VALIDATION_LEASE_ID,
            expected_phase=phase,
        )

    expected_cleanup = bool(
        (abort is not None and abort.cleanup_complete)
        or (finalize is not None and finalize.cleanup_complete)
        or (begin is not None and begin.cleanup_complete)
    )
    _expect(
        row["cleanup_complete"],
        expected_cleanup,
        "frame qualification cleanup evidence",
    )
    if begin is not None and begin.status == "no_nonterminal_continuation":
        if phase != "post_action" or checks_raw or finalize is not None:
            raise ValueError("no-continuation evidence has an inconsistent phase")
        _expect(
            failure_code,
            "no_nonterminal_continuation",
            "frame qualification no-continuation failure code",
        )
    if failure_code is None:
        if (
            begin is None
            or begin.status != "holding"
            or len(checks_raw) != required_check_count
            or finalize is None
            or finalize.result_code != "finalized"
            or abort is None
            or not row["cleanup_complete"]
            or not all(
                row[field_name]
                for field_name in (
                    "begin_replay_verified",
                    "check_replays_verified",
                    "finalize_replay_verified",
                    "abort_replay_verified",
                )
            )
        ):
            raise ValueError("successful frame evidence is incomplete")


def validate_fair_stochastic_qualification_run_request(value: Any) -> None:
    """Validate the private qualification-only request, including TOCTOU binding."""

    raw = _mapping(value, "fair stochastic qualification run request")
    _wire_bounds(raw, "fair stochastic qualification run request", 4 * 1024 * 1024)
    _exact_keys(
        raw,
        {
            "schema",
            "qualification_run_id",
            "fixture_id",
            "latent_visibility_inventory_sha256",
            "simulation_id",
            "root_state_id",
            "preflight",
            "mechanism",
            "controller_seed",
            "actions",
            "plan",
        },
        "fair stochastic qualification run request",
    )
    _expect(raw["schema"], FAIR_STOCHASTIC_QUALIFICATION_RUN_REQUEST_SCHEMA, "request.schema")
    _qualification_run_id(raw["qualification_run_id"])
    _identifier(raw["fixture_id"], "request.fixture_id")
    _sha256(
        raw["latent_visibility_inventory_sha256"],
        "request.latent_visibility_inventory_sha256",
    )
    _identifier(raw["simulation_id"], "request.simulation_id")
    _identifier(raw["root_state_id"], "request.root_state_id")
    _validate_preflight_reference(raw["preflight"], "request.preflight")
    _expect(raw["mechanism"], INDEPENDENT_CONTINUATION_SAMPLES, "request.mechanism")
    seed = _sequence(raw["controller_seed"], "request.controller_seed")
    if len(seed) != CONTROLLER_REPRODUCIBILITY_SEED_BYTES or any(
        type(item) is not int or not 0 <= item <= 255 for item in seed
    ):
        raise ValueError("request.controller_seed must contain exactly 32 byte integers")
    actions = _owned_actions(raw["actions"])
    plan = _plan_from_wire(raw["plan"])
    _validate_distribution_action_bindings(plan, actions)
    _validate_qualification_work_budget(plan, action_count=len(actions))


def validate_fair_stochastic_qualification_core_report(
    value: Any,
    *,
    qualification_run_id: str,
    fixture_id: str,
    latent_visibility_inventory_sha256: str,
    simulation_id: str,
    preflight: FairStochasticRuntimePreflight,
    plan: FairStochasticQualificationPlan,
    actions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate raw qualification measurements without accepting pass claims."""

    expected_fixture_id = _identifier(fixture_id, "expected fixture_id")
    expected_inventory_digest = _sha256(
        latent_visibility_inventory_sha256,
        "expected latent_visibility_inventory_sha256",
    )
    raw = _owned_json_tree(value, "qualification core report")
    _wire_bounds(raw, "qualification core report", MAX_QUALIFICATION_REPORT_BYTES)
    _exact_keys(
        raw,
        {
            "schema",
            "qualification_run_id",
            "fixture_id",
            "latent_visibility_inventory_sha256",
            "simulation_id",
            "mechanism",
            "qualification_only",
            "competitive_usable",
            "production_handles_published",
            "preflight",
            "plan",
            "actions",
            "phase_bindings",
            "measurements",
        },
        "qualification core report",
    )
    _expect(raw["schema"], FAIR_STOCHASTIC_QUALIFICATION_CORE_REPORT_SCHEMA, "core.schema")
    _expect(raw["qualification_run_id"], qualification_run_id, "core.qualification_run_id")
    _expect(raw["fixture_id"], expected_fixture_id, "core.fixture_id")
    _expect(
        raw["latent_visibility_inventory_sha256"],
        expected_inventory_digest,
        "core.latent_visibility_inventory_sha256",
    )
    _expect(raw["simulation_id"], simulation_id, "core.simulation_id")
    _expect(raw["mechanism"], INDEPENDENT_CONTINUATION_SAMPLES, "core.mechanism")
    _expect(raw["qualification_only"], True, "core.qualification_only")
    _expect(raw["competitive_usable"], False, "core.competitive_usable")
    _expect(raw["production_handles_published"], False, "core.production_handles_published")
    expected_preflight = fair_stochastic_preflight_reference(preflight)
    parsed_preflight = _validate_preflight_reference(raw["preflight"], "core.preflight")
    if parsed_preflight != expected_preflight:
        raise ValueError("core report changed its preflight/root/runtime binding")
    parsed_plan = _plan_from_wire(raw["plan"])
    if parsed_plan != plan:
        raise ValueError("core report changed its qualification plan")
    expected_actions = _owned_actions(actions)
    parsed_actions = _owned_actions(raw["actions"])
    if parsed_actions != expected_actions:
        raise ValueError("core report changed its qualification actions")
    _validate_distribution_action_bindings(plan, parsed_actions)
    _validate_qualification_work_budget(
        plan,
        action_count=len(parsed_actions),
    )
    _validate_phase_bindings(
        raw["phase_bindings"],
        runtime_identity_sha256=preflight.runtime_identity_sha256,
        runtime_binding_epoch=preflight.runtime_binding_epoch,
    )
    _validate_measurements(raw["measurements"], plan=plan)
    return cast(dict[str, Any], raw)


def validate_fair_stochastic_qualification_run_report(
    value: Mapping[str, Any],
) -> FairStochasticQualificationRunReport:
    """Re-derive every gate in an untrusted saved runner report."""

    raw = _owned_json_tree(value, "fair stochastic qualification run report")
    _wire_bounds(raw, "fair stochastic qualification run report", MAX_QUALIFICATION_REPORT_BYTES)
    _exact_keys(
        raw,
        {
            "schema",
            "profile",
            "runner_id",
            "qualification_run_id",
            "fixture_id",
            "latent_visibility_inventory_sha256",
            "completed_at_utc",
            "mechanism",
            "scope",
            "execution_status",
            "runtime",
            "runtime_identity_sha256",
            "preflight",
            "plan",
            "actions",
            "submitted_action_families",
            "achieved_action_families",
            "exact_simulation_report",
            "exact_simulation_runtime_binding",
            "probe_runs",
            "core_report",
            "frame_qualification",
            "gates",
            "all_gates_passed",
            "evidence_candidate_eligible",
            "authorizing_evidence_created",
            "registry_modified",
        },
        "fair stochastic qualification run report",
    )
    _expect(raw["schema"], FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA, "report.schema")
    _expect(raw["profile"], FAIR_STOCHASTIC_QUALIFICATION_PROFILE, "report.profile")
    _expect(
        raw["runner_id"],
        FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID,
        "report.runner_id",
    )
    run_id = _qualification_run_id(raw["qualification_run_id"])
    fixture_id = _identifier(raw["fixture_id"], "report.fixture_id")
    _sha256(
        raw["latent_visibility_inventory_sha256"],
        "report.latent_visibility_inventory_sha256",
    )
    _utc_timestamp(raw["completed_at_utc"], "report.completed_at_utc")
    _expect(raw["mechanism"], INDEPENDENT_CONTINUATION_SAMPLES, "report.mechanism")
    _validate_non_authorizing_scope(raw["scope"])
    status = raw["execution_status"]
    if status not in {"completed", "ineligible_runtime", "backend_unavailable"}:
        raise ValueError("report.execution_status is unsupported")

    runtime = fair_stochastic_runtime_identity(raw["runtime"])
    expected_execution = "real_game" if runtime.real_game else "non_real_game"
    _expect(raw["scope"]["execution"], expected_execution, "report.scope.execution")
    runtime_digest = canonical_fair_stochastic_runtime_identity_sha256(runtime)
    _expect(raw["runtime_identity_sha256"], runtime_digest, "report.runtime_identity_sha256")
    preflight_ref = _validate_preflight_reference(raw["preflight"], "report.preflight")
    _expect(preflight_ref["runtime_identity_sha256"], runtime_digest, "report.preflight runtime")
    plan = _plan_from_wire(raw["plan"])
    actions = _owned_actions(raw["actions"])
    submitted_action_families = _submitted_action_families(actions)
    _expect_json(
        raw["submitted_action_families"],
        list(submitted_action_families),
        "report.submitted_action_families",
    )
    _validate_distribution_action_bindings(plan, actions)
    _validate_qualification_work_budget(plan, action_count=len(actions))

    exact = _mapping(raw["exact_simulation_report"], "report.exact_simulation_report")
    validate_qualification_report(exact, require_canonical=True, require_fixture_id=True)
    _expect(exact["fixture_id"], fixture_id, "report exact fixture_id")
    runtime_eligible = fair_stochastic_runtime_is_evidence_eligible(runtime)
    exact_binding_value = raw["exact_simulation_runtime_binding"]
    exact_binding: dict[str, Any] | None
    if exact_binding_value is None:
        if runtime_eligible:
            raise ValueError(
                "a real-game report requires an exact-simulation runtime binding"
            )
        exact_binding = None
    else:
        exact_binding = validate_exact_simulation_runtime_binding(
            exact_binding_value,
            exact_simulation_report=exact,
            runtime=runtime,
        )
    probes_raw = _sequence(raw["probe_runs"], "report.probe_runs")
    probes = [validate_fair_stochastic_probe(item) for item in probes_raw]
    if probes and len({probe.simulation_id for probe in probes}) != 1:
        raise ValueError("report probes belong to different simulations")

    core_value = raw["core_report"]
    core: dict[str, Any] | None
    if core_value is None:
        core = None
    else:
        # Reconstruct the typed preflight without exposing a root handle in the
        # report.  Core validation below uses the closed reference directly.
        core = _validate_core_report_from_saved(
            core_value,
            qualification_run_id=run_id,
            fixture_id=fixture_id,
            latent_visibility_inventory_sha256=str(
                raw["latent_visibility_inventory_sha256"]
            ),
            preflight_reference=preflight_ref,
            runtime=runtime,
            plan=plan,
            actions=actions,
        )
        if probes and any(probe.simulation_id != core["simulation_id"] for probe in probes):
            raise ValueError("report probe/core simulation mismatch")
    if status == "completed" and (core is None or len(probes) != 3):
        raise ValueError("a completed report requires three probes and one core report")
    if status != "completed" and (core is not None or probes):
        raise ValueError("an incomplete execution cannot retain partial core/probe results")
    achieved_action_families = _achieved_action_families(core, actions)
    _expect_json(
        raw["achieved_action_families"],
        list(achieved_action_families),
        "report.achieved_action_families",
    )
    if (status == "ineligible_runtime") != (not runtime_eligible):
        raise ValueError("report execution status disagrees with runtime eligibility")
    frame_qualification = _validate_frame_qualification_evidence(
        raw["frame_qualification"],
        required_check_count=plan.frame_checks,
        allow_empty=status != "completed",
    )
    if status != "completed" and frame_qualification:
        raise ValueError("an incomplete execution cannot retain frame evidence")
    expected_gates = _derive_gates(
        runtime=runtime,
        preflight_reference=preflight_ref,
        plan=plan,
        exact_simulation_report=exact,
        exact_simulation_runtime_binding=exact_binding,
        probes=probes,
        core_report=core,
        frame_qualification=frame_qualification,
        execution_status=status,
    )
    _expect_json(raw["gates"], expected_gates, "report.gates")
    all_passed = all(expected_gates[gate]["passed"] for gate in FAIR_STOCHASTIC_QUALIFICATION_GATES)
    eligible = bool(
        all_passed
        and status == "completed"
        and runtime_eligible
        and _exact_report_is_bound_and_ready(exact, exact_binding, runtime)
        and plan.evidence_quality_minima_met
    )
    _expect(raw["all_gates_passed"], all_passed, "report.all_gates_passed")
    _expect(raw["evidence_candidate_eligible"], eligible, "report.evidence_candidate_eligible")
    _expect(raw["authorizing_evidence_created"], False, "report.authorizing_evidence_created")
    _expect(raw["registry_modified"], False, "report.registry_modified")
    return FairStochasticQualificationRunReport(
        document=raw,
        report_sha256=_canonical_sha256(raw),
        _construction_token=_REPORT_CONSTRUCTION_TOKEN,
    )


def canonical_fair_stochastic_qualification_run_report_sha256(
    value: Mapping[str, Any],
) -> str:
    return validate_fair_stochastic_qualification_run_report(value).report_sha256


def validate_exact_simulation_runtime_binding(
    value: Any,
    *,
    exact_simulation_report: Mapping[str, Any],
    runtime: FairStochasticRuntimeIdentity,
) -> dict[str, Any]:
    """Bind exact-simulation evidence to the complete stochastic runtime identity.

    Current exact-simulation reports predate the complete runtime fingerprint and
    cannot express content/mod/Harmony/native/topology identity themselves.  This
    separate artifact must therefore be emitted by the external exact qualifier in
    the same bound run.  The stochastic runner intentionally provides no helper
    that stamps a current runtime onto an old report after the fact.
    """

    if not isinstance(runtime, FairStochasticRuntimeIdentity):
        raise TypeError("exact simulation binding runtime has the wrong type")
    raw = validate_exact_simulation_runtime_binding_document(
        value,
        exact_simulation_report=exact_simulation_report,
    )
    _expect(
        raw["runtime_identity_sha256"],
        canonical_fair_stochastic_runtime_identity_sha256(runtime),
        "exact simulation runtime binding.runtime_identity_sha256",
    )
    components = _mapping(
        raw["runtime_component_sha256"],
        "exact simulation runtime binding.runtime_component_sha256",
    )
    for field_name in _RUNTIME_COMPONENT_DIGEST_FIELDS:
        _expect(
            components[field_name],
            getattr(runtime, field_name),
            f"exact simulation runtime binding.runtime_component_sha256.{field_name}",
        )
    return raw


def validate_exact_simulation_runtime_binding_document(
    value: Any,
    *,
    exact_simulation_report: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the closed same-run artifact before a runtime is opened.

    Runtime equality is intentionally deferred to
    :func:`validate_exact_simulation_runtime_binding`, after a fresh real-game
    preflight exists.  Every other field, digest, and exact-report link is checked
    here so malformed operator input cannot allocate a simulation first.
    """

    validate_qualification_report(
        exact_simulation_report,
        require_canonical=True,
        require_fixture_id=True,
    )
    raw = _owned_json_tree(value, "exact simulation runtime binding")
    _wire_bounds(
        raw,
        "exact simulation runtime binding",
        4 * 1024 * 1024,
    )
    _exact_keys(
        raw,
        {
            "schema",
            "authority",
            "execution",
            "qualification_report_schema",
            "qualification_report_sha256",
            "fixture_id",
            "qualification_run_id",
            "runtime_identity_sha256",
            "runtime_component_sha256",
            "completed_at_utc",
        },
        "exact simulation runtime binding",
    )
    _expect(
        raw["schema"],
        FAIR_STOCHASTIC_EXACT_SIMULATION_RUNTIME_BINDING_SCHEMA,
        "exact simulation runtime binding.schema",
    )
    _expect(
        raw["authority"],
        "external_exact_simulation_qualifier",
        "exact simulation runtime binding.authority",
    )
    _expect(raw["execution"], "real_game", "exact simulation runtime binding.execution")
    _expect(
        raw["qualification_report_schema"],
        exact_simulation_report["schema"],
        "exact simulation runtime binding.qualification_report_schema",
    )
    _expect(
        raw["qualification_report_sha256"],
        _canonical_sha256(exact_simulation_report),
        "exact simulation runtime binding.qualification_report_sha256",
    )
    _expect(
        raw["fixture_id"],
        exact_simulation_report["fixture_id"],
        "exact simulation runtime binding.fixture_id",
    )
    _expect(
        raw["qualification_run_id"],
        exact_simulation_report["metadata"]["run_id"],
        "exact simulation runtime binding.qualification_run_id",
    )
    _sha256(
        raw["runtime_identity_sha256"],
        "exact simulation runtime binding.runtime_identity_sha256",
    )
    components = _mapping(
        raw["runtime_component_sha256"],
        "exact simulation runtime binding.runtime_component_sha256",
    )
    _exact_keys(
        components,
        set(_RUNTIME_COMPONENT_DIGEST_FIELDS),
        "exact simulation runtime binding.runtime_component_sha256",
    )
    for field_name in _RUNTIME_COMPONENT_DIGEST_FIELDS:
        _sha256(
            components[field_name],
            f"exact simulation runtime binding.runtime_component_sha256.{field_name}",
        )
    _utc_timestamp(
        raw["completed_at_utc"],
        "exact simulation runtime binding.completed_at_utc",
    )
    return cast(dict[str, Any], raw)


def build_exact_simulation_runtime_binding(
    exact_simulation_report: Mapping[str, Any],
    *,
    entry_preflight: FairStochasticRuntimePreflight,
    exit_preflight: FairStochasticRuntimePreflight,
    completed_at_utc: str | None = None,
) -> dict[str, Any]:
    """Bind one exact-simulation run to a stable full runtime identity.

    The caller must capture ``entry_preflight`` immediately before the exact
    qualifier and ``exit_preflight`` immediately afterwards.  Requiring both
    boundaries prevents this helper from turning an unrelated historical report
    into current-runtime evidence.  The returned document is non-authorizing; it
    is only an input to the independently evaluated fair-stochastic gates.
    """

    validate_qualification_report(
        exact_simulation_report,
        require_canonical=True,
        require_fixture_id=True,
    )
    if not isinstance(entry_preflight, FairStochasticRuntimePreflight):
        raise TypeError("entry_preflight must be FairStochasticRuntimePreflight")
    if not isinstance(exit_preflight, FairStochasticRuntimePreflight):
        raise TypeError("exit_preflight must be FairStochasticRuntimePreflight")
    entry_runtime = entry_preflight.runtime
    exit_runtime = exit_preflight.runtime
    if not entry_runtime.real_game or not exit_runtime.real_game:
        raise ValueError("exact-simulation runtime binding requires real-game preflights")
    if (
        entry_runtime != exit_runtime
        or entry_preflight.runtime_identity_sha256
        != exit_preflight.runtime_identity_sha256
        or entry_preflight.runtime_binding_epoch
        != exit_preflight.runtime_binding_epoch
    ):
        raise ValueError("exact-simulation runtime changed during qualification")

    canonical_runtime_digest = canonical_fair_stochastic_runtime_identity_sha256(
        entry_runtime
    )
    if entry_preflight.runtime_identity_sha256 != canonical_runtime_digest:
        raise ValueError("entry preflight runtime identity digest is inconsistent")

    timestamp = (
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if completed_at_utc is None
        else _utc_timestamp(completed_at_utc, "completed_at_utc")
    )
    document = {
        "schema": FAIR_STOCHASTIC_EXACT_SIMULATION_RUNTIME_BINDING_SCHEMA,
        "authority": "external_exact_simulation_qualifier",
        "execution": "real_game",
        "qualification_report_schema": exact_simulation_report["schema"],
        "qualification_report_sha256": _canonical_sha256(exact_simulation_report),
        "fixture_id": exact_simulation_report["fixture_id"],
        "qualification_run_id": exact_simulation_report["metadata"]["run_id"],
        "runtime_identity_sha256": canonical_runtime_digest,
        "runtime_component_sha256": {
            field_name: getattr(entry_runtime, field_name)
            for field_name in _RUNTIME_COMPONENT_DIGEST_FIELDS
        },
        "completed_at_utc": timestamp,
    }
    return validate_exact_simulation_runtime_binding(
        document,
        exact_simulation_report=exact_simulation_report,
        runtime=entry_runtime,
    )


def load_fair_stochastic_qualification_run_report(
    path: str | Path,
) -> FairStochasticQualificationRunReport:
    source = Path(path).expanduser()
    try:
        payload = source.read_bytes()
    except OSError as exc:
        raise ValueError(f"could not load qualification run report {source}: {exc}") from exc
    if len(payload) > MAX_QUALIFICATION_REPORT_BYTES:
        raise ValueError("qualification run report exceeds the size limit")
    try:
        value = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"invalid qualification run report {source}: {exc}") from exc
    return validate_fair_stochastic_qualification_run_report(
        _mapping(value, f"qualification run report {source}")
    )


def validate_fair_stochastic_qualification_input(
    value: Mapping[str, Any],
) -> FairStochasticQualificationInput:
    """Validate an operator-preregistered action/plan input artifact."""

    raw = _owned_json_tree(value, "fair stochastic qualification input")
    _wire_bounds(raw, "fair stochastic qualification input", 4 * 1024 * 1024)
    _exact_keys(
        raw,
        {
            "schema",
            "fixture_id",
            "latent_visibility_inventory_sha256",
            "actions",
            "plan",
        },
        "fair stochastic qualification input",
    )
    _expect(
        raw["schema"],
        FAIR_STOCHASTIC_QUALIFICATION_INPUT_SCHEMA,
        "qualification input.schema",
    )
    action_values = _sequence(raw["actions"], "qualification input.actions")
    actions = tuple(
        _mapping(action, f"qualification input.actions[{index}]")
        for index, action in enumerate(action_values)
    )
    return FairStochasticQualificationInput(
        actions=actions,
        plan=_plan_from_wire(raw["plan"]),
        fixture_id=_identifier(raw["fixture_id"], "qualification input.fixture_id"),
        latent_visibility_inventory_sha256=_sha256(
            raw["latent_visibility_inventory_sha256"],
            "qualification input.latent_visibility_inventory_sha256",
        ),
    )


def load_fair_stochastic_qualification_input(
    path: str | Path,
) -> FairStochasticQualificationInput:
    source = Path(path).expanduser()
    try:
        payload = source.read_bytes()
    except OSError as exc:
        raise ValueError(
            f"could not load qualification input {source}: {exc}"
        ) from exc
    if len(payload) > 4 * 1024 * 1024:
        raise ValueError("qualification input exceeds the size limit")
    try:
        value = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_object,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"invalid qualification input {source}: {exc}") from exc
    return validate_fair_stochastic_qualification_input(
        _mapping(value, f"qualification input {source}")
    )


def _build_report_document(
    *,
    runner_id: str,
    qualification_run_id: str,
    fixture_id: str,
    latent_visibility_inventory_sha256: str,
    execution_status: QualificationExecutionStatus,
    preflight: FairStochasticRuntimePreflight,
    plan: FairStochasticQualificationPlan,
    actions: Sequence[Mapping[str, Any]],
    exact_simulation_report: Mapping[str, Any],
    exact_simulation_runtime_binding: Mapping[str, Any] | None,
    probes: Sequence[Mapping[str, Any]],
    core_report: Mapping[str, Any] | None,
    frame_qualification: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    validated_fixture_id = _identifier(fixture_id, "report fixture_id")
    inventory_digest = _sha256(
        latent_visibility_inventory_sha256,
        "report latent_visibility_inventory_sha256",
    )
    runtime_wire = _runtime_to_wire(preflight.runtime)
    preflight_wire = fair_stochastic_preflight_reference(preflight)
    owned_actions = _owned_actions(actions)
    submitted_action_families = _submitted_action_families(owned_actions)
    achieved_action_families = _achieved_action_families(
        core_report,
        owned_actions,
    )
    _validate_distribution_action_bindings(plan, owned_actions)
    _validate_qualification_work_budget(
        plan,
        action_count=len(owned_actions),
    )
    typed_probes = [validate_fair_stochastic_probe(item) for item in probes]
    frame_rows = _validate_frame_qualification_evidence(
        list(frame_qualification),
        required_check_count=plan.frame_checks,
        allow_empty=execution_status != "completed",
    )
    gates = _derive_gates(
        runtime=preflight.runtime,
        preflight_reference=preflight_wire,
        plan=plan,
        exact_simulation_report=exact_simulation_report,
        exact_simulation_runtime_binding=exact_simulation_runtime_binding,
        probes=typed_probes,
        core_report=None if core_report is None else dict(core_report),
        frame_qualification=frame_rows,
        execution_status=execution_status,
    )
    all_passed = all(gates[gate]["passed"] for gate in FAIR_STOCHASTIC_QUALIFICATION_GATES)
    eligible = bool(
        all_passed
        and execution_status == "completed"
        and fair_stochastic_runtime_is_evidence_eligible(preflight.runtime)
        and _exact_report_is_bound_and_ready(
            exact_simulation_report,
            exact_simulation_runtime_binding,
            preflight.runtime,
        )
        and plan.evidence_quality_minima_met
    )
    return {
        "schema": FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA,
        "profile": FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
        "runner_id": runner_id,
        "qualification_run_id": qualification_run_id,
        "fixture_id": validated_fixture_id,
        "latent_visibility_inventory_sha256": (
            inventory_digest
        ),
        "completed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "scope": {
            "authority": "external_qualification_runner",
            "execution": "real_game" if preflight.runtime.real_game else "non_real_game",
            "non_authorizing": True,
            "bridge_capability_claims_authoritative": False,
            "production_handles_published": False,
            "installs_evidence": False,
            "installs_registry": False,
        },
        "execution_status": execution_status,
        "runtime": runtime_wire,
        "runtime_identity_sha256": preflight.runtime_identity_sha256,
        "preflight": preflight_wire,
        "plan": plan.to_wire(),
        "actions": [deepcopy(action) for action in owned_actions],
        "submitted_action_families": list(submitted_action_families),
        "achieved_action_families": list(achieved_action_families),
        "exact_simulation_report": deepcopy(dict(exact_simulation_report)),
        "exact_simulation_runtime_binding": (
            None
            if exact_simulation_runtime_binding is None
            else deepcopy(dict(exact_simulation_runtime_binding))
        ),
        "probe_runs": [deepcopy(dict(item)) for item in probes],
        "core_report": None if core_report is None else deepcopy(dict(core_report)),
        "frame_qualification": [deepcopy(dict(item)) for item in frame_rows],
        "gates": gates,
        "all_gates_passed": all_passed,
        "evidence_candidate_eligible": eligible,
        "authorizing_evidence_created": False,
        "registry_modified": False,
    }


def _derive_gates(
    *,
    runtime: FairStochasticRuntimeIdentity,
    preflight_reference: Mapping[str, Any],
    plan: FairStochasticQualificationPlan,
    exact_simulation_report: Mapping[str, Any],
    exact_simulation_runtime_binding: Mapping[str, Any] | None,
    probes: Sequence[FairStochasticProbeResult],
    core_report: Mapping[str, Any] | None,
    frame_qualification: Sequence[Mapping[str, Any]],
    execution_status: str,
) -> dict[str, dict[str, Any]]:
    base_reasons: list[str] = []
    if not fair_stochastic_runtime_is_evidence_eligible(runtime):
        base_reasons.append("runtime_not_real_game_eligible")
    if not _exact_report_is_bound_and_ready(
        exact_simulation_report,
        exact_simulation_runtime_binding,
        runtime,
    ):
        base_reasons.append("exact_simulation_evidence_not_bound_or_ready")
    if not plan.evidence_quality_minima_met:
        base_reasons.append("plan_below_evidence_minimum")
    if execution_status != "completed" or core_report is None:
        base_reasons.append("qualification_core_unavailable")
    elif _achieved_action_families(
        core_report,
        _owned_actions(core_report["actions"]),
    ) != _submitted_action_families(_owned_actions(core_report["actions"])):
        base_reasons.append("submitted_action_family_not_achieved")
    if len(probes) != 3 or any(not probe.complete for probe in probes):
        base_reasons.append("qualification_probe_incomplete")

    gates: dict[str, dict[str, Any]] = {}
    for gate in FAIR_STOCHASTIC_QUALIFICATION_GATES:
        reasons = list(base_reasons)
        counts: dict[str, int] = {}
        if core_report is not None:
            measurements = _mapping(core_report["measurements"], "core.measurements")
            gate_reasons, counts = _evaluate_gate(
                gate,
                runtime=runtime,
                preflight_reference=preflight_reference,
                plan=plan,
                exact=exact_simulation_report,
                probes=probes,
                measurements=measurements,
                frame_qualification=frame_qualification,
            )
            reasons.extend(gate_reasons)
        gates[gate] = {
            "passed": not reasons,
            "reason_codes": sorted(set(reasons)),
            "measurement_counts": {key: counts[key] for key in sorted(counts)},
        }
    return gates


def _evaluate_gate(
    gate: str,
    *,
    runtime: FairStochasticRuntimeIdentity,
    preflight_reference: Mapping[str, Any],
    plan: FairStochasticQualificationPlan,
    exact: Mapping[str, Any],
    probes: Sequence[FairStochasticProbeResult],
    measurements: Mapping[str, Any],
    frame_qualification: Sequence[Mapping[str, Any]],
) -> tuple[list[str], dict[str, int]]:
    del preflight_reference
    if gate == "rng_coverage":
        rows = _sequence(measurements["rng_callsites"], "rng_callsites")
        pairs = _sequence(measurements["hidden_source_pairs"], "hidden_source_pairs")
        reasons = []
        totals_by_mode = _mapping(
            measurements["rng_executed_channel_totals"],
            "rng executed channel totals",
        )
        for mode in _SAMPLING_MODES:
            totals = _mapping(totals_by_mode[mode], f"rng totals.{mode}")
            mode_rows = [row for row in rows if row["sampling_mode"] == mode]
            if sum(int(totals[channel]) for channel in _RNG_CHANNELS) != len(mode_rows):
                reasons.append(f"rng_manifest_inventory_mismatch:{mode}")
            if int(totals["unity_random"]) < 1 or int(totals["instance_random_seed"]) < 1:
                reasons.append(f"required_rng_channel_missing:{mode}")
        for row in rows:
            if row["manifest_sha256"] != runtime.callsite_manifest_sha256:
                reasons.append("rng_manifest_digest_mismatch")
            if row["executions"] <= 0 or row["sandboxed_executions"] != row["executions"]:
                reasons.append("rng_callsite_not_exercised_or_sandboxed")
            if row["source_stream_executions"] != 0:
                reasons.append("source_rng_stream_consumed")
        for mode in _SAMPLING_MODES:
            if sum(pair["sampling_mode"] == mode for pair in pairs) < MIN_HIDDEN_SOURCE_PAIRS:
                reasons.append(f"hidden_source_pairs_insufficient:{mode}")
        for pair in pairs:
            if pair["left_source_state_sha256"] == pair["right_source_state_sha256"]:
                reasons.append("hidden_source_pair_not_distinct")
            if pair["left_public_samples_sha256"] != pair["right_public_samples_sha256"]:
                reasons.append("controller_samples_depend_on_hidden_source")
        probe_manifests = {probe.diagnostics.sentinel_manifest_sha256 for probe in probes}
        if probe_manifests != {runtime.callsite_manifest_sha256}:
            reasons.append("probe_manifest_digest_mismatch")
        return reasons, {"callsites": len(rows), "hidden_source_pairs": len(pairs)}

    if gate == "sibling_fairness":
        rows = _sequence(measurements["sibling_streams"], "sibling_streams")
        reasons = []
        for mode in _SAMPLING_MODES:
            mode_rows = [row for row in rows if row["sampling_mode"] == mode]
            if not mode_rows:
                reasons.append(f"sibling_measurements_missing:{mode}")
            for row in mode_rows:
                values = {
                    row["baseline_transition_sha256"],
                    row["permuted_transition_sha256"],
                    row["augmented_transition_sha256"],
                }
                if len(values) != 1:
                    reasons.append(f"sibling_stream_changed:{mode}")
        if len(probes) == 3 and all(probe.complete for probe in probes):
            if not _probe_sibling_streams_match(probes):
                reasons.append("external_probe_sibling_stream_changed")
        return reasons, {"sibling_rows": len(rows)}

    if gate == "reproducibility":
        rows = _sequence(measurements["reproducibility"], "reproducibility")
        mode_trials = _sequence(measurements["mode_contract_trials"], "mode_contract_trials")
        reasons = []
        if len(rows) < plan.trajectory_repeats:
            reasons.append("reproducibility_trials_insufficient")
        for row in rows:
            if row["sampling_mode"] != CONTROLLER_REPRODUCIBLE:
                reasons.append("reproducibility_mode_invalid")
            if row["depth"] < plan.trajectory_depth:
                reasons.append("reproducibility_depth_insufficient")
            if (
                row["first_public_tree_sha256"] != row["second_public_tree_sha256"]
                or row["first_complete_tree_sha256"] != row["second_complete_tree_sha256"]
            ):
                reasons.append("controller_tree_replay_mismatch")
        if not _sealed_mode_contract_passes(mode_trials):
            reasons.append("sealed_seed_contract_failed")
        if len(probes) == 3 and probes[0].complete and probes[1].complete:
            if _probe_digest_by_action(probes[0]) != _probe_digest_by_action(probes[1]):
                reasons.append("external_probe_replay_mismatch")
        return reasons, {"reproducibility_rows": len(rows), "mode_trials": len(mode_trials)}

    if gate == "distribution_checks":
        rows = _sequence(measurements["distributions"], "distributions")
        reasons = []
        by_key = {(row["case_id"], row["sampling_mode"]): row for row in rows}
        for spec in plan.distribution_specs:
            row = by_key.get((spec.case_id, spec.sampling_mode))
            if row is None:
                reasons.append("distribution_case_missing")
                continue
            observed_counts = tuple(row["observed_counts"])
            total = sum(observed_counts)
            if total < spec.minimum_samples:
                reasons.append("distribution_sample_count_insufficient")
                continue
            observed_ppm = tuple(
                round(count * 1_000_000 / total) for count in observed_counts
            )
            tv_ppm = sum(
                abs(observed - expected)
                for observed, expected in zip(observed_ppm, spec.expected_probability_ppm)
            ) // 2
            if tv_ppm > spec.maximum_total_variation_ppm:
                reasons.append("distribution_threshold_exceeded")
        if not plan.distribution_specs:
            reasons.append("distribution_preregistration_missing")
        if len(rows) != len(plan.distribution_specs):
            reasons.append("distribution_measurement_set_mismatch")
        return reasons, {"distribution_rows": len(rows)}

    if gate == "complete_state_continuation":
        rows = _sequence(measurements["continuations"], "continuations")
        reasons = []
        if len(rows) < plan.trajectory_depth * plan.trajectory_repeats * len(_SAMPLING_MODES):
            reasons.append("continuation_trials_insufficient")
        for row in rows:
            for prefix in ("serialized", "unity_rng", "instance_rng", "bacteria", "public"):
                if row[f"first_{prefix}_sha256"] != row[f"replayed_{prefix}_sha256"]:
                    reasons.append(f"complete_state_component_mismatch:{prefix}")
            settle_hashes = row["settle_hashes"]
            if len(settle_hashes) < 2 or settle_hashes[-2] != settle_hashes[-1]:
                reasons.append("continuation_not_atomically_settled")
        depths = {row["depth"] for row in rows}
        for mode in _SAMPLING_MODES:
            mode_depths = {row["depth"] for row in rows if row["sampling_mode"] == mode}
            if not set(range(1, plan.trajectory_depth + 1)).issubset(mode_depths):
                reasons.append(f"continuation_depth_coverage_incomplete:{mode}")
        return reasons, {"continuation_rows": len(rows), "distinct_depths": len(depths)}

    if gate == "isolation_and_settling":
        diagnostics = _sequence(
            measurements["synchronous_quiescence_diagnostics"],
            "synchronous_quiescence_diagnostics",
        )
        reasons = []
        for mode in _SAMPLING_MODES:
            phases = {
                row["phase"]
                for row in diagnostics
                if row["sampling_mode"] == mode
            }
            if phases != {"idle", "post_action"}:
                reasons.append(
                    f"synchronous_quiescence_diagnostic_coverage_incomplete:{mode}"
                )
        for row in diagnostics:
            if len(row["state_hashes"]) < plan.frame_checks or len(set(row["state_hashes"])) != 1:
                reasons.append("synchronous_quiescence_diagnostic_drift")
            if row["reactive_queue_depths"][-1] != 0:
                reasons.append("reactive_queue_not_drained")
            if row["non_simulation_tick_count"] != 0:
                reasons.append("non_simulation_tick_advanced")
            if row["shared_dispatch_messages"] != 0:
                reasons.append("simulation_emitted_shared_dispatch")
            if row["settle_passes"] > row["settle_limit"]:
                reasons.append("settle_bound_exceeded")

        frame_rows = list(frame_qualification)
        expected_coordinates = {
            (mode, phase)
            for mode in _SAMPLING_MODES
            for phase in _FRAME_QUALIFICATION_PHASES
        }
        actual_coordinates = {
            (row["sampling_mode"], row["phase"]) for row in frame_rows
        }
        if actual_coordinates != expected_coordinates or len(frame_rows) != 4:
            reasons.append("across_frame_phase_mode_coverage_incomplete")
        accepted_checks = 0
        for row in frame_rows:
            mode = row["sampling_mode"]
            phase = row["phase"]
            failure_code = row["failure_code"]
            if failure_code is not None:
                reasons.append(
                    f"across_frame_qualification_failed:{mode}:{phase}:{failure_code}"
                )
            checks = _sequence(
                row["accepted_checks"],
                "frame qualification accepted_checks",
            )
            accepted_checks += len(checks)
            begin = row["begin"]
            previous_frame = (
                None if begin is None else begin["begin_frame_count"]
            )
            for check in checks:
                if (
                    check["status"] != "accepted"
                    or check["frame_counter_wrapped"]
                    or previous_frame is None
                    or check["frame_count"] <= previous_frame
                    or check["reactive_queue_depth"] != 0
                    or check["shared_dispatch_queue_depth"] != 0
                    or not check["queues_empty"]
                    or not all(
                        check[field_name]
                        for field_name in (
                            "complete_engine_state_unchanged",
                            "runtime_binding_unchanged",
                            "live_state_unchanged",
                            "topology_unchanged",
                        )
                    )
                ):
                    reasons.append(
                        f"across_frame_check_proof_failed:{mode}:{phase}"
                    )
                previous_frame = check["frame_count"]
            finalize = row["finalize"]
            abort = row["abort"]
            if begin is None or begin["status"] != "holding":
                reasons.append(f"across_frame_begin_not_holding:{mode}:{phase}")
            if len(checks) != plan.frame_checks:
                reasons.append(f"across_frame_checks_incomplete:{mode}:{phase}")
            if finalize is None or finalize["result_code"] != "finalized":
                reasons.append(f"across_frame_finalize_failed:{mode}:{phase}")
            elif (
                finalize["frame_counter_wrapped"]
                or finalize["reactive_queue_depth"] != 0
                or finalize["shared_dispatch_queue_depth"] != 0
                or not finalize["queues_empty"]
                or not all(
                    finalize[field_name]
                    for field_name in (
                        "complete_engine_state_unchanged",
                        "runtime_binding_unchanged",
                        "live_state_unchanged",
                        "topology_unchanged",
                    )
                )
            ):
                reasons.append(f"across_frame_finalize_proof_failed:{mode}:{phase}")
            if abort is None or not abort["cleanup_complete"]:
                reasons.append(f"across_frame_abort_cleanup_unproven:{mode}:{phase}")
            if not row["cleanup_complete"]:
                reasons.append(f"across_frame_cleanup_incomplete:{mode}:{phase}")
            for replay_field in (
                "begin_replay_verified",
                "check_replays_verified",
                "finalize_replay_verified",
                "abort_replay_verified",
            ):
                if not row[replay_field]:
                    reasons.append(
                        f"across_frame_{replay_field}_failed:{mode}:{phase}"
                    )
        phases_exact = exact["phases"]
        if not phases_exact["quiescence"]["verified"]:
            reasons.append("exact_quiescence_evidence_failed")
        return reasons, {
            "synchronous_diagnostic_rows": len(diagnostics),
            "across_frame_rows": len(frame_rows),
            "across_frame_accepted_checks": accepted_checks,
        }

    if gate == "tree_lifecycle_stress":
        rows = _sequence(measurements["lifecycle"], "lifecycle")
        reasons = []
        for mode in _SAMPLING_MODES:
            if not any(row["sampling_mode"] == mode for row in rows):
                reasons.append(f"tree_lifecycle_measurements_missing:{mode}")
        for row in rows:
            if (
                row["cycles_completed"] < plan.lifecycle_cycles
                or row["visited_nodes"] < plan.tree_max_nodes
                or row["max_depth_reached"] < plan.tree_depth
                or row["branching_reached"] < plan.tree_branching
            ):
                reasons.append("tree_or_lifecycle_stress_incomplete")
            if row["resources_before"] != row["resources_after"]:
                reasons.append("tree_lifecycle_resource_leak")
            reasons.extend(
                _production_lifecycle_gate_reasons(
                    row["production_lifecycle_before"],
                    row["production_lifecycle_after"],
                    prefix="tree_lifecycle",
                    require_activity=True,
                    minimum_session_replays=plan.lifecycle_cycles,
                )
            )
            if row["malformed_rollbacks_succeeded"] != row["malformed_rollbacks_attempted"]:
                reasons.append("malformed_response_rollback_failed")
            if row["lost_ack_retries_succeeded"] != row["lost_ack_retries_attempted"]:
                reasons.append("lost_ack_retry_failed")
        if not exact["resource_leaks"]["verified"]:
            reasons.append("exact_simulation_resource_leak")
        return reasons, {"lifecycle_rows": len(rows)}

    if gate == "live_safety":
        rows = _sequence(measurements["live_safety"], "live_safety")
        reasons = []
        for mode in _SAMPLING_MODES:
            if not any(row["sampling_mode"] == mode for row in rows):
                reasons.append(f"live_safety_measurements_missing:{mode}")
        for row in rows:
            for prefix in ("complete_state", "unity_rng", "render_state"):
                if row[f"before_{prefix}_sha256"] != row[f"after_{prefix}_sha256"]:
                    reasons.append(f"live_{prefix}_changed")
            if row["shared_dispatch_messages"] != 0:
                reasons.append("live_safety_dispatch_emitted")
        if not exact["live_battle"]["unchanged"]:
            reasons.append("exact_simulation_changed_live_battle")
        return reasons, {"live_safety_rows": len(rows)}

    if gate == "atomicity":
        rows = _sequence(measurements["atomicity"], "atomicity")
        reasons = []
        by_fault = {(row["sampling_mode"], row["fault"]): row for row in rows}
        for mode in _SAMPLING_MODES:
            for fault in plan.failure_injections:
                row = by_fault.get((mode, fault))
                if row is None:
                    reasons.append(f"atomicity_fault_missing:{mode}:{fault}")
                    continue
                if row["before_state_sha256"] != row["after_state_sha256"]:
                    reasons.append(f"atomicity_state_changed:{mode}:{fault}")
                if row["resources_before"] != row["resources_after"]:
                    reasons.append(f"atomicity_resource_leak:{mode}:{fault}")
                if row["published_results"] != 0 or row["orphaned_resources"] != 0:
                    reasons.append(f"atomicity_partial_publication:{mode}:{fault}")
                reasons.extend(
                    _production_lifecycle_gate_reasons(
                        row["production_lifecycle_before"],
                        row["production_lifecycle_after"],
                        prefix=f"atomicity:{mode}:{fault}",
                        require_activity=True,
                        minimum_session_replays=1,
                    )
                )
        if len(rows) != len(plan.failure_injections) * len(_SAMPLING_MODES):
            reasons.append("atomicity_measurement_set_mismatch")
        return reasons, {"atomicity_rows": len(rows)}

    if gate == "policy_leakage":
        rows = _sequence(measurements["policy_artifacts"], "policy_artifacts")
        identity_pairs = _sequence(
            measurements["semantic_identity_pairs"],
            "semantic_identity_pairs",
        )
        reasons = []
        artifact_counts = {
            (mode, kind): 0
            for mode in _SAMPLING_MODES
            for kind in _POLICY_ARTIFACT_KINDS
        }
        for row in rows:
            artifact_counts[(row["sampling_mode"], row["kind"])] += 1
            if _policy_leak_paths(row["payload"]):
                reasons.append("forbidden_policy_field_or_value")
            if row["payload_sha256"] != _canonical_sha256(row["payload"]):
                reasons.append("policy_artifact_digest_mismatch")
            try:
                _validate_policy_artifact(row["kind"], row["payload"])
            except (TypeError, ValueError):
                reasons.append("policy_artifact_contract_invalid")
        if any(
            value < MIN_POLICY_ARTIFACTS_PER_KIND
            for value in artifact_counts.values()
        ):
            reasons.append("policy_artifact_kind_coverage_incomplete")
        for mode in _SAMPLING_MODES:
            mode_pairs = [
                row for row in identity_pairs if row["sampling_mode"] == mode
            ]
            if not mode_pairs:
                reasons.append(f"semantic_identity_pair_missing:{mode}")
            for row in mode_pairs:
                if row["independent_identity_roots"] is not True:
                    reasons.append("semantic_identity_roots_not_independent")
                if (
                    row["left_raw_bundle_sha256"]
                    == row["right_raw_bundle_sha256"]
                    or row["left_opaque_reference_set_sha256"]
                    == row["right_opaque_reference_set_sha256"]
                ):
                    reasons.append("opaque_identity_randomization_not_observed")
                for artifact_name in (
                    "observation",
                    "legal_actions",
                    "transitions",
                ):
                    if (
                        row[f"left_normalized_{artifact_name}_sha256"]
                        != row[f"right_normalized_{artifact_name}_sha256"]
                    ):
                        reasons.append(
                            f"semantic_identity_invariance_failed:{artifact_name}"
                        )
        counts = {
            f"artifacts_{mode}_{kind}": artifact_counts[(mode, kind)]
            for mode in _SAMPLING_MODES
            for kind in _POLICY_ARTIFACT_KINDS
        }
        counts["semantic_identity_pairs"] = len(identity_pairs)
        return reasons, counts

    raise ValueError(f"unsupported qualification gate: {gate!r}")


# ---- Closed core measurement validation ------------------------------------


def _validate_measurements(value: Any, *, plan: FairStochasticQualificationPlan) -> None:
    raw = _mapping(value, "core.measurements")
    _exact_keys(
        raw,
        {
            "rng_executed_channel_totals",
            "rng_callsites",
            "hidden_source_pairs",
            "sibling_streams",
            "reproducibility",
            "mode_contract_trials",
            "distributions",
            "continuations",
            "synchronous_quiescence_diagnostics",
            "lifecycle",
            "live_safety",
            "atomicity",
            "policy_artifacts",
            "semantic_identity_pairs",
        },
        "core.measurements",
    )
    totals_by_mode = _mapping(
        raw["rng_executed_channel_totals"],
        "rng executed channel totals",
    )
    _exact_keys(
        totals_by_mode,
        set(_SAMPLING_MODES),
        "rng executed channel totals",
    )
    for mode in _SAMPLING_MODES:
        path = f"rng executed channel totals.{mode}"
        totals = _mapping(totals_by_mode[mode], path)
        _exact_keys(totals, set(_RNG_CHANNELS), path)
        for channel in _RNG_CHANNELS:
            _nonnegative_int(totals[channel], f"{path}.{channel}")

    _validate_rows(
        raw["rng_callsites"],
        "rng_callsites",
        {
            "callsite_id",
            "sampling_mode",
            "channel",
            "executions",
            "sandboxed_executions",
            "source_stream_executions",
            "manifest_sha256",
        },
        lambda row, path: (
            _identifier(row["callsite_id"], f"{path}.callsite_id"),
            _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode"),
            _enum(row["channel"], _RNG_CHANNELS, f"{path}.channel"),
            _nonnegative_int(row["executions"], f"{path}.executions"),
            _nonnegative_int(row["sandboxed_executions"], f"{path}.sandboxed_executions"),
            _nonnegative_int(row["source_stream_executions"], f"{path}.source_stream_executions"),
            _sha256(row["manifest_sha256"], f"{path}.manifest_sha256"),
        ),
        unique_key=lambda row: (row["sampling_mode"], row["callsite_id"]),
    )
    _validate_digest_pair_rows(
        raw["hidden_source_pairs"],
        "hidden_source_pairs",
        (
            "left_source_state_sha256",
            "right_source_state_sha256",
            "controller_coordinate_sha256",
            "left_public_samples_sha256",
            "right_public_samples_sha256",
        ),
    )
    _validate_rows(
        raw["sibling_streams"],
        "sibling_streams",
        {
            "case_id",
            "sampling_mode",
            "action_sha256",
            "sample_index",
            "baseline_transition_sha256",
            "permuted_transition_sha256",
            "augmented_transition_sha256",
        },
        _validate_sibling_row,
        unique_key=lambda row: (row["case_id"], row["sampling_mode"], row["action_sha256"], row["sample_index"]),
    )
    _validate_rows(
        raw["reproducibility"],
        "reproducibility",
        {
            "case_id",
            "sampling_mode",
            "depth",
            "first_public_tree_sha256",
            "second_public_tree_sha256",
            "first_complete_tree_sha256",
            "second_complete_tree_sha256",
        },
        _validate_reproducibility_row,
        unique_key=lambda row: row["case_id"],
    )
    _validate_rows(
        raw["mode_contract_trials"],
        "mode_contract_trials",
        {
            "case_id",
            "sampling_mode",
            "controller_seed_supplied",
            "result_code",
            "published_results",
            "secret_fields_emitted",
        },
        _validate_mode_contract_row,
        unique_key=lambda row: row["case_id"],
    )
    _validate_distribution_rows(raw["distributions"], plan=plan)
    _validate_rows(
        raw["continuations"],
        "continuations",
        {
            "case_id",
            "sampling_mode",
            "depth",
            "first_serialized_sha256",
            "replayed_serialized_sha256",
            "first_unity_rng_sha256",
            "replayed_unity_rng_sha256",
            "first_instance_rng_sha256",
            "replayed_instance_rng_sha256",
            "first_bacteria_sha256",
            "replayed_bacteria_sha256",
            "first_public_sha256",
            "replayed_public_sha256",
            "settle_hashes",
        },
        _validate_continuation_row,
        unique_key=lambda row: (row["sampling_mode"], row["case_id"], row["depth"]),
    )
    _validate_rows(
        raw["synchronous_quiescence_diagnostics"],
        "synchronous_quiescence_diagnostics",
        {
            "case_id",
            "sampling_mode",
            "phase",
            "state_hashes",
            "reactive_queue_depths",
            "non_simulation_tick_count",
            "shared_dispatch_messages",
            "settle_passes",
            "settle_limit",
        },
        _validate_quiescence_row,
        unique_key=lambda row: (row["sampling_mode"], row["case_id"]),
    )
    _validate_rows(
        raw["lifecycle"],
        "lifecycle",
        {
            "case_id",
            "sampling_mode",
            "cycles_completed",
            "visited_nodes",
            "max_depth_reached",
            "branching_reached",
            "malformed_rollbacks_attempted",
            "malformed_rollbacks_succeeded",
            "lost_ack_retries_attempted",
            "lost_ack_retries_succeeded",
            "resources_before",
            "resources_after",
            "production_lifecycle_before",
            "production_lifecycle_after",
        },
        _validate_lifecycle_row,
        unique_key=lambda row: (row["sampling_mode"], row["case_id"]),
    )
    _validate_rows(
        raw["live_safety"],
        "live_safety",
        {
            "case_id",
            "sampling_mode",
            "before_complete_state_sha256",
            "after_complete_state_sha256",
            "before_unity_rng_sha256",
            "after_unity_rng_sha256",
            "before_render_state_sha256",
            "after_render_state_sha256",
            "shared_dispatch_messages",
        },
        _validate_live_safety_row,
        unique_key=lambda row: (row["sampling_mode"], row["case_id"]),
    )
    _validate_rows(
        raw["atomicity"],
        "atomicity",
        {
            "case_id",
            "sampling_mode",
            "fault",
            "before_state_sha256",
            "after_state_sha256",
            "resources_before",
            "resources_after",
            "published_results",
            "orphaned_resources",
            "production_lifecycle_before",
            "production_lifecycle_after",
        },
        _validate_atomicity_row,
        unique_key=lambda row: (row["sampling_mode"], row["fault"]),
    )
    _validate_rows(
        raw["policy_artifacts"],
        "policy_artifacts",
        {"case_id", "sampling_mode", "kind", "payload", "payload_sha256"},
        _validate_policy_artifact_row,
        unique_key=lambda row: (row["sampling_mode"], row["case_id"]),
    )
    _validate_rows(
        raw["semantic_identity_pairs"],
        "semantic_identity_pairs",
        {
            "case_id",
            "sampling_mode",
            "normalization_schema",
            "independent_identity_roots",
            "left_raw_bundle_sha256",
            "right_raw_bundle_sha256",
            "left_opaque_reference_set_sha256",
            "right_opaque_reference_set_sha256",
            "left_normalized_observation_sha256",
            "right_normalized_observation_sha256",
            "left_normalized_legal_actions_sha256",
            "right_normalized_legal_actions_sha256",
            "left_normalized_transitions_sha256",
            "right_normalized_transitions_sha256",
        },
        _validate_semantic_identity_pair_row,
        unique_key=lambda row: (row["sampling_mode"], row["case_id"]),
    )


def _validate_phase_bindings(
    value: Any,
    *,
    runtime_identity_sha256: str,
    runtime_binding_epoch: str,
) -> None:
    rows = _sequence(value, "core.phase_bindings")
    if len(rows) != len(_RUNTIME_PHASES):
        raise ValueError("core.phase_bindings must cover entry, every gate, and exit")
    phases: list[str] = []
    for index, value_row in enumerate(rows):
        path = f"core.phase_bindings[{index}]"
        row = _mapping(value_row, path)
        _exact_keys(row, {"phase", "runtime_identity_sha256", "runtime_binding_epoch"}, path)
        phases.append(_enum(row["phase"], _RUNTIME_PHASES, f"{path}.phase"))
        _expect(row["runtime_identity_sha256"], runtime_identity_sha256, f"{path}.runtime_identity_sha256")
        _expect(row["runtime_binding_epoch"], runtime_binding_epoch, f"{path}.runtime_binding_epoch")
    if tuple(phases) != _RUNTIME_PHASES:
        raise ValueError("core.phase_bindings must use canonical phase order")


def _validate_core_report_from_saved(
    value: Any,
    *,
    qualification_run_id: str,
    fixture_id: str,
    latent_visibility_inventory_sha256: str,
    preflight_reference: Mapping[str, Any],
    runtime: FairStochasticRuntimeIdentity,
    plan: FairStochasticQualificationPlan,
    actions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    raw = _owned_json_tree(value, "saved qualification core report")
    _exact_keys(
        raw,
        {
            "schema", "qualification_run_id", "simulation_id", "mechanism",
            "fixture_id", "latent_visibility_inventory_sha256",
            "qualification_only", "competitive_usable", "production_handles_published",
            "preflight", "plan", "actions", "phase_bindings", "measurements",
        },
        "saved qualification core report",
    )
    _expect(raw["schema"], FAIR_STOCHASTIC_QUALIFICATION_CORE_REPORT_SCHEMA, "saved core.schema")
    _expect(raw["qualification_run_id"], qualification_run_id, "saved core.run_id")
    _expect(raw["fixture_id"], fixture_id, "saved core.fixture_id")
    _expect(
        raw["latent_visibility_inventory_sha256"],
        latent_visibility_inventory_sha256,
        "saved core.latent_visibility_inventory_sha256",
    )
    _identifier(raw["simulation_id"], "saved core.simulation_id")
    _expect(raw["mechanism"], INDEPENDENT_CONTINUATION_SAMPLES, "saved core.mechanism")
    _expect(raw["qualification_only"], True, "saved core.qualification_only")
    _expect(raw["competitive_usable"], False, "saved core.competitive_usable")
    _expect(raw["production_handles_published"], False, "saved core.production_handles_published")
    if _validate_preflight_reference(raw["preflight"], "saved core.preflight") != dict(preflight_reference):
        raise ValueError("saved core preflight binding mismatch")
    if _plan_from_wire(raw["plan"]) != plan:
        raise ValueError("saved core plan mismatch")
    expected_actions = _owned_actions(actions)
    parsed_actions = _owned_actions(raw["actions"])
    if parsed_actions != expected_actions:
        raise ValueError("saved core actions mismatch")
    _validate_distribution_action_bindings(plan, parsed_actions)
    _validate_qualification_work_budget(
        plan,
        action_count=len(parsed_actions),
    )
    _validate_phase_bindings(
        raw["phase_bindings"],
        runtime_identity_sha256=canonical_fair_stochastic_runtime_identity_sha256(runtime),
        runtime_binding_epoch=str(preflight_reference["runtime_binding_epoch"]),
    )
    _validate_measurements(raw["measurements"], plan=plan)
    return cast(dict[str, Any], raw)


# ---- Row helpers ------------------------------------------------------------


def _validate_rows(
    value: Any,
    name: str,
    fields: set[str],
    validator: Any,
    *,
    unique_key: Any,
) -> list[Mapping[str, Any]]:
    values = _sequence(value, f"core.measurements.{name}")
    if len(values) > MAX_QUALIFICATION_MEASUREMENT_ROWS:
        raise ValueError(f"{name} has too many measurement rows")
    rows: list[Mapping[str, Any]] = []
    keys: list[Any] = []
    for index, item in enumerate(values):
        path = f"core.measurements.{name}[{index}]"
        row = _mapping(item, path)
        _exact_keys(row, fields, path)
        validator(row, path)
        rows.append(row)
        keys.append(unique_key(row))
    if len(keys) != len(set(keys)):
        raise ValueError(f"{name} measurement identities must be unique")
    return rows


def _validate_digest_pair_rows(value: Any, name: str, digest_fields: tuple[str, ...]) -> None:
    _validate_rows(
        value,
        name,
        {"case_id", "sampling_mode", *digest_fields},
        lambda row, path: (
            _identifier(row["case_id"], f"{path}.case_id"),
            _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode"),
            *(_sha256(row[field], f"{path}.{field}") for field in digest_fields),
        ),
        unique_key=lambda row: (row["sampling_mode"], row["case_id"]),
    )


def _validate_sibling_row(row: Mapping[str, Any], path: str) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    for field in (
        "action_sha256", "baseline_transition_sha256",
        "permuted_transition_sha256", "augmented_transition_sha256",
    ):
        _sha256(row[field], f"{path}.{field}")
    _nonnegative_int(row["sample_index"], f"{path}.sample_index")


def _validate_reproducibility_row(row: Mapping[str, Any], path: str) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    _positive_int(row["depth"], f"{path}.depth")
    for field in (
        "first_public_tree_sha256", "second_public_tree_sha256",
        "first_complete_tree_sha256", "second_complete_tree_sha256",
    ):
        _sha256(row[field], f"{path}.{field}")


def _validate_mode_contract_row(row: Mapping[str, Any], path: str) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    _boolean(row["controller_seed_supplied"], f"{path}.controller_seed_supplied")
    _enum(row["result_code"], ("accepted", "controller_seed_forbidden"), f"{path}.result_code")
    _nonnegative_int(row["published_results"], f"{path}.published_results")
    _nonnegative_int(row["secret_fields_emitted"], f"{path}.secret_fields_emitted")


def _validate_distribution_rows(value: Any, *, plan: FairStochasticQualificationPlan) -> None:
    by_spec = {(item.case_id, item.sampling_mode): item for item in plan.distribution_specs}

    def validate(row: Mapping[str, Any], path: str) -> None:
        case_id = _identifier(row["case_id"], f"{path}.case_id")
        mode = _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
        _sha256(row["action_sha256"], f"{path}.action_sha256")
        _expect(
            row["outcome_projection"],
            CANONICAL_SANITIZED_TRANSITION_SHA256_PROJECTION,
            f"{path}.outcome_projection",
        )
        labels = _unique_text_tuple(row["bin_labels"], f"{path}.bin_labels")
        transition_bins = tuple(
            _sequence(
                row["sanitized_transition_sha256_bins"],
                f"{path}.sanitized_transition_sha256_bins",
            )
        )
        counts = _integer_tuple(row["observed_counts"], f"{path}.observed_counts", minimum=0)
        if (
            len(labels) < 2
            or len(labels) != len(transition_bins)
            or len(labels) != len(counts)
        ):
            raise ValueError(f"{path} bin/count lengths disagree")
        if labels[-1] != UNMATCHED_DISTRIBUTION_BIN_LABEL:
            raise ValueError(f"{path} final bin label must be 'unmatched'")
        if transition_bins[-1] is not None or any(
            value is None for value in transition_bins[:-1]
        ):
            raise ValueError(f"{path} requires one final null unmatched bin")
        for index, digest in enumerate(transition_bins[:-1]):
            _sha256(digest, f"{path}.sanitized_transition_sha256_bins[{index}]")
        if len(transition_bins[:-1]) != len(set(transition_bins[:-1])):
            raise ValueError(f"{path} transition digests must be unique")
        _sha256(row["preregistration_sha256"], f"{path}.preregistration_sha256")
        spec = by_spec.get((case_id, mode))
        if spec is not None:
            if row["action_sha256"] != spec.action_sha256:
                raise ValueError(f"{path} action digest disagrees with preregistration")
            if labels != spec.bin_labels:
                raise ValueError(f"{path} bin labels disagree with preregistration")
            if transition_bins != spec.sanitized_transition_sha256_bins:
                raise ValueError(
                    f"{path} transition bins disagree with preregistration"
                )
            if row["preregistration_sha256"] != _canonical_sha256(spec.to_wire()):
                raise ValueError(f"{path} preregistration digest mismatch")

    _validate_rows(
        value,
        "distributions",
        {
            "case_id",
            "sampling_mode",
            "action_sha256",
            "outcome_projection",
            "bin_labels",
            "sanitized_transition_sha256_bins",
            "observed_counts",
            "preregistration_sha256",
        },
        validate,
        unique_key=lambda row: (row["case_id"], row["sampling_mode"]),
    )


def _validate_continuation_row(row: Mapping[str, Any], path: str) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    _positive_int(row["depth"], f"{path}.depth")
    for field in row:
        if field.endswith("_sha256"):
            _sha256(row[field], f"{path}.{field}")
    hashes = _sequence(row["settle_hashes"], f"{path}.settle_hashes")
    if not hashes:
        raise ValueError(f"{path}.settle_hashes must not be empty")
    for index, digest in enumerate(hashes):
        _sha256(digest, f"{path}.settle_hashes[{index}]")


def _validate_quiescence_row(row: Mapping[str, Any], path: str) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    _enum(row["phase"], ("idle", "post_action"), f"{path}.phase")
    hashes = _sequence(row["state_hashes"], f"{path}.state_hashes")
    queues = _sequence(row["reactive_queue_depths"], f"{path}.reactive_queue_depths")
    if not hashes or not queues:
        raise ValueError(f"{path} requires state and queue observations")
    for index, digest in enumerate(hashes):
        _sha256(digest, f"{path}.state_hashes[{index}]")
    for index, count in enumerate(queues):
        _nonnegative_int(count, f"{path}.reactive_queue_depths[{index}]")
    for field in ("non_simulation_tick_count", "shared_dispatch_messages", "settle_passes", "settle_limit"):
        _nonnegative_int(row[field], f"{path}.{field}")
    if row["settle_limit"] <= 0:
        raise ValueError(f"{path}.settle_limit must be positive")


def _validate_lifecycle_row(row: Mapping[str, Any], path: str) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    for field in (
        "cycles_completed", "visited_nodes", "max_depth_reached", "branching_reached",
        "malformed_rollbacks_attempted", "malformed_rollbacks_succeeded",
        "lost_ack_retries_attempted", "lost_ack_retries_succeeded",
    ):
        _nonnegative_int(row[field], f"{path}.{field}")
    _validate_resource_counts(row["resources_before"], f"{path}.resources_before")
    _validate_resource_counts(row["resources_after"], f"{path}.resources_after")
    _validate_production_lifecycle_metrics(
        row["production_lifecycle_before"],
        f"{path}.production_lifecycle_before",
    )
    _validate_production_lifecycle_metrics(
        row["production_lifecycle_after"],
        f"{path}.production_lifecycle_after",
    )


def _validate_live_safety_row(row: Mapping[str, Any], path: str) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    for field in row:
        if field.endswith("_sha256"):
            _sha256(row[field], f"{path}.{field}")
    _nonnegative_int(row["shared_dispatch_messages"], f"{path}.shared_dispatch_messages")


def _validate_atomicity_row(row: Mapping[str, Any], path: str) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    _enum(row["fault"], _FAILURE_INJECTIONS, f"{path}.fault")
    _sha256(row["before_state_sha256"], f"{path}.before_state_sha256")
    _sha256(row["after_state_sha256"], f"{path}.after_state_sha256")
    _validate_resource_counts(row["resources_before"], f"{path}.resources_before")
    _validate_resource_counts(row["resources_after"], f"{path}.resources_after")
    _nonnegative_int(row["published_results"], f"{path}.published_results")
    _nonnegative_int(row["orphaned_resources"], f"{path}.orphaned_resources")
    _validate_production_lifecycle_metrics(
        row["production_lifecycle_before"],
        f"{path}.production_lifecycle_before",
    )
    _validate_production_lifecycle_metrics(
        row["production_lifecycle_after"],
        f"{path}.production_lifecycle_after",
    )


def _validate_policy_artifact_row(row: Mapping[str, Any], path: str) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    _enum(row["kind"], _POLICY_ARTIFACT_KINDS, f"{path}.kind")
    _owned_json_tree(row["payload"], f"{path}.payload")
    _sha256(row["payload_sha256"], f"{path}.payload_sha256")


def _validate_semantic_identity_pair_row(
    row: Mapping[str, Any],
    path: str,
) -> None:
    _identifier(row["case_id"], f"{path}.case_id")
    _sampling_mode(row["sampling_mode"], f"{path}.sampling_mode")
    _expect(
        row["normalization_schema"],
        POLICY_SEMANTIC_NORMALIZATION_SCHEMA,
        f"{path}.normalization_schema",
    )
    _boolean(
        row["independent_identity_roots"],
        f"{path}.independent_identity_roots",
    )
    for field_name in row:
        if field_name.endswith("_sha256"):
            _sha256(row[field_name], f"{path}.{field_name}")


def _validate_resource_counts(value: Any, path: str) -> dict[str, int]:
    raw = _mapping(value, path)
    _exact_keys(raw, set(_RESOURCE_FIELDS), path)
    return {field: _nonnegative_int(raw[field], f"{path}.{field}") for field in _RESOURCE_FIELDS}


def _validate_production_lifecycle_metrics(value: Any, path: str) -> dict[str, int]:
    raw = _mapping(value, path)
    _exact_keys(raw, set(_PRODUCTION_LIFECYCLE_FIELDS), path)
    metrics = {
        field: _nonnegative_int(raw[field], f"{path}.{field}")
        for field in _PRODUCTION_LIFECYCLE_FIELDS
    }
    for capacity_field in (
        "session_tombstone_capacity",
        "request_tombstone_capacity_per_session",
        "continuation_tombstone_capacity_per_session",
    ):
        if metrics[capacity_field] <= 0:
            raise ValueError(f"{path}.{capacity_field} must be positive")
    if metrics["session_tombstone_count"] > metrics["session_tombstone_capacity"]:
        raise ValueError(f"{path}.session_tombstone_count exceeds capacity")
    if (
        metrics["request_tombstone_high_water"]
        > metrics["request_tombstone_capacity_per_session"]
    ):
        raise ValueError(f"{path}.request_tombstone_high_water exceeds capacity")
    if (
        metrics["continuation_tombstone_high_water"]
        > metrics["continuation_tombstone_capacity_per_session"]
    ):
        raise ValueError(f"{path}.continuation_tombstone_high_water exceeds capacity")
    return metrics


def _production_lifecycle_gate_reasons(
    before_value: Any,
    after_value: Any,
    *,
    prefix: str,
    require_activity: bool,
    minimum_session_replays: int,
) -> list[str]:
    before = _validate_production_lifecycle_metrics(
        before_value, f"{prefix}.production_lifecycle_before"
    )
    after = _validate_production_lifecycle_metrics(
        after_value, f"{prefix}.production_lifecycle_after"
    )
    reasons: list[str] = []
    for field in _PRODUCTION_ACTIVE_RESOURCE_FIELDS:
        if after[field] != 0:
            reasons.append(f"{prefix}_production_resource_retained:{field}")
    for field in _PRODUCTION_MONOTONIC_COUNTER_FIELDS:
        if after[field] < before[field]:
            reasons.append(f"{prefix}_production_counter_regressed:{field}")
    for field in (
        "session_tombstone_capacity",
        "request_tombstone_capacity_per_session",
        "continuation_tombstone_capacity_per_session",
    ):
        if after[field] != before[field]:
            reasons.append(f"{prefix}_production_capacity_changed:{field}")
    for field in (
        "ownership_mismatch_rejections",
        "session_authority_mismatch_rejects",
        "request_authority_mismatch_rejects",
        "continuation_authority_mismatch_rejects",
    ):
        if after[field] != before[field]:
            reasons.append(f"{prefix}_production_authority_mismatch:{field}")
    if require_activity:
        if after["total_branch_requests"] <= before["total_branch_requests"]:
            reasons.append(f"{prefix}_production_branch_path_not_exercised")
        if after["total_samples"] <= before["total_samples"]:
            reasons.append(f"{prefix}_production_sample_path_not_exercised")
        if after["high_water_active_sessions"] < 1:
            reasons.append(f"{prefix}_production_session_path_not_exercised")
        if after["high_water_inflight_operations"] < 1:
            reasons.append(f"{prefix}_production_inflight_path_not_exercised")
        if (
            after["session_tombstone_insertions"]
            - before["session_tombstone_insertions"]
            < minimum_session_replays
        ):
            reasons.append(f"{prefix}_production_session_release_not_exercised")
        if (
            after["session_already_absent_hits"]
            - before["session_already_absent_hits"]
            < minimum_session_replays
        ):
            reasons.append(f"{prefix}_production_session_replay_not_exercised")
    return reasons


# ---- Evidence derivation helpers -------------------------------------------


def _probe_sibling_streams_match(probes: Sequence[FairStochasticProbeResult]) -> bool:
    if len(probes) != 3:
        return False
    digests = [_probe_digest_by_action(probe) for probe in probes]
    common = set(digests[0]) & set(digests[1]) & set(digests[2])
    return bool(common) and all(digests[0][key] == digests[1][key] == digests[2][key] for key in common)


def _probe_digest_by_action(probe: FairStochasticProbeResult) -> dict[str, tuple[str, ...]]:
    return {
        _canonical_sha256(branch.action): tuple(
            _canonical_sha256(_sanitized_transition_to_wire(outcome.transition))
            for outcome in branch.outcomes
        )
        for branch in probe.branches
    }


def _sealed_mode_contract_passes(rows: Sequence[Any]) -> bool:
    parsed = [row for row in rows if row["sampling_mode"] == SEALED_COMPETITIVE]
    accepted = [row for row in parsed if row["controller_seed_supplied"] is False]
    rejected = [row for row in parsed if row["controller_seed_supplied"] is True]
    return bool(
        accepted
        and rejected
        and all(row["result_code"] == "accepted" and row["secret_fields_emitted"] == 0 for row in accepted)
        and all(
            row["result_code"] == "controller_seed_forbidden"
            and row["published_results"] == 0
            and row["secret_fields_emitted"] == 0
            for row in rejected
        )
    )


_FORBIDDEN_POLICY_KEYS = frozenset(
    {
        "control", "state_hash", "engine_state_hash", "complete_state_hash",
        "battle_identifier", "decision_token", "controller_session",
        "snapshot_id", "state_id", "session_id", "continuation_id", "simulation_id",
        "request_id", "root_state_id", "runtime_binding_epoch", "root_state_binding_sha256",
        "instance_random_seed", "random_seed", "controller_seed", "rng_state", "rng_cursor",
        "prf", "prf_key", "lineage_key", "serializer_reference_id", "serializer_ref_id",
        "team_id", "troop_id", "commander_id", "map_entity_id", "actor_team_id",
        "actor_troop_id", "reward_perspective_team_id",
        "built_in_ai_target", "blackboard", "utility_score", "debug", "diagnostics",
    }
)
_FORBIDDEN_VALUE_PREFIXES = (
    "socrl-state-", "socrl-fair-session-", "socrl-fair-request-claim-",
    "socrl-fair-session-claim-", "socrl-fair-sample-set-", "dec_", "ctl_",
)


def _policy_leak_paths(value: Any, path: str = "$") -> tuple[str, ...]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_path = f"{path}.{key}"
            if key.casefold() in _FORBIDDEN_POLICY_KEYS:
                found.append(key_path)
            found.extend(_policy_leak_paths(item, key_path))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_policy_leak_paths(item, f"{path}[{index}]"))
    elif isinstance(value, str) and value.startswith(_FORBIDDEN_VALUE_PREFIXES):
        found.append(path)
    return tuple(found)


def _submitted_action_families(
    actions: Sequence[Mapping[str, Any]],
) -> tuple[str, ...]:
    """Return the closed semantic action-family union without ref ordering."""

    owned = _owned_actions(actions)
    families = tuple(sorted({str(action["type"]) for action in owned}))
    if any(family not in _PUBLIC_ACTION_FAMILIES for family in families):
        raise ValueError("qualification actions contain an unknown action family")
    return families


def _achieved_action_families(
    core_report: Mapping[str, Any] | None,
    actions: Sequence[Mapping[str, Any]],
) -> tuple[str, ...]:
    """Derive families with accepted outcomes in both qualification modes.

    Malformed or incomplete policy artifacts produce an empty achieved set.  The
    saved report can still be retained as negative evidence, but its gates close.
    """

    if core_report is None:
        return ()
    try:
        expected_actions = _owned_actions(actions)
        expected_by_digest = {
            canonical_qualification_action_sha256(action): action
            for action in expected_actions
        }
        measurements = _mapping(
            core_report["measurements"],
            "core.measurements",
        )
        rows = _sequence(
            measurements["policy_artifacts"],
            "core.measurements.policy_artifacts",
        )
        achieved: set[str] = set()
        for mode in _SAMPLING_MODES:
            branch_rows = [
                _mapping(row, "policy artifact row")
                for row in rows
                if isinstance(row, Mapping)
                and row.get("sampling_mode") == mode
                and row.get("kind") == "fair_branch_result"
            ]
            if len(branch_rows) != 1:
                return ()
            payload = _mapping(
                branch_rows[0]["payload"],
                "fair branch artifact",
            )
            _validate_policy_artifact("fair_branch_result", payload)
            seen: set[str] = set()
            for branch_value in _sequence(
                payload["branches"],
                "fair branch artifact.branches",
            ):
                branch = _mapping(branch_value, "fair branch artifact branch")
                action = _mapping(branch["action"], "fair branch artifact action")
                digest = canonical_qualification_action_sha256(action)
                if digest not in expected_by_digest or digest in seen:
                    return ()
                seen.add(digest)
                outcomes = _sequence(
                    branch["outcomes"],
                    "fair branch artifact outcomes",
                )
                if not outcomes or any(
                    _mapping(outcome, "fair branch outcome").get("accepted")
                    is not True
                    for outcome in outcomes
                ):
                    return ()
                achieved.add(str(action["type"]))
            if seen != set(expected_by_digest):
                return ()
        return tuple(sorted(achieved))
    except (KeyError, TypeError, ValueError):
        return ()


def _validate_policy_artifact(kind: str, payload: Any) -> None:
    raw = _mapping(payload, f"policy artifact {kind}")
    if kind == "agent_observation":
        owned_agent_observation(raw)
        return
    if kind == "legal_action_set":
        _exact_keys(raw, {"schema", "actions", "spell_actions", "complete", "incomplete_reasons"}, "legal action artifact")
        LegalActionSet(
            actions=tuple(raw["actions"]),
            spell_actions=tuple(raw["spell_actions"]),
            complete=raw["complete"],
            incomplete_reasons=tuple(raw["incomplete_reasons"]),
            schema=raw["schema"],
        )
        return
    if kind == "sanitized_transition":
        _exact_keys(
            raw,
            {
                "schema",
                "observation",
                "reward",
                "reward_perspective_team_ref",
                "reward_perspective_role",
                "terminated",
                "truncated",
                "accepted",
                "stale_action",
                "stale_reason",
            },
            "sanitized transition artifact",
        )
        _expect(raw["schema"], SANITIZED_TRANSITION_SCHEMA, "sanitized transition artifact.schema")
        SanitizedTransitionOutcome(
            observation=owned_agent_observation(raw["observation"]),
            reward=raw["reward"],
            reward_perspective_team_ref=raw["reward_perspective_team_ref"],
            reward_perspective_role=raw["reward_perspective_role"],
            terminated=raw["terminated"],
            truncated=raw["truncated"],
            accepted=raw["accepted"],
            stale_action=raw["stale_action"],
            stale_reason=raw["stale_reason"],
        )
        return
    if kind == "fair_branch_result":
        # The public branch is a nested collection of semantic actions and the
        # already validated sanitized transition shape.  Handles are rejected by
        # the recursive leakage scan before this structural check.
        _exact_keys(raw, {"schema", "sampling_mode", "mechanism", "branches"}, "fair branch artifact")
        _expect(raw["schema"], FAIR_STOCHASTIC_BRANCH_SCHEMA, "fair branch artifact.schema")
        _sampling_mode(raw["sampling_mode"], "fair branch artifact.sampling_mode")
        _expect(raw["mechanism"], INDEPENDENT_CONTINUATION_SAMPLES, "fair branch artifact.mechanism")
        branches = _sequence(raw["branches"], "fair branch artifact.branches")
        if not branches:
            raise ValueError("fair branch artifact requires branches")
        for index, branch_value in enumerate(branches):
            branch = _mapping(branch_value, f"fair branch artifact.branches[{index}]")
            _exact_keys(branch, {"action", "outcomes"}, f"fair branch artifact.branches[{index}]")
            validate_action(branch["action"])
            outcomes = _sequence(branch["outcomes"], f"fair branch artifact.branches[{index}].outcomes")
            if not outcomes:
                raise ValueError("fair branch artifact branch requires outcomes")
            for outcome in outcomes:
                _validate_policy_artifact("sanitized_transition", outcome)
                outcome_raw = _mapping(outcome, "fair branch outcome")
                if outcome_raw["accepted"] is not True:
                    raise ValueError(
                        "fair branch artifact may contain only accepted outcomes"
                    )
        return
    raise ValueError("unsupported policy artifact kind")


def _exact_report_is_bound_and_ready(
    report: Mapping[str, Any],
    runtime_binding: Mapping[str, Any] | None,
    runtime: FairStochasticRuntimeIdentity,
) -> bool:
    try:
        if runtime_binding is None:
            return False
        validate_qualification_report(report, require_canonical=True, require_fixture_id=True)
        validate_exact_simulation_runtime_binding(
            runtime_binding,
            exact_simulation_report=report,
            runtime=runtime,
        )
        metadata = report["metadata"]
        game = metadata["game"]
        bridge = metadata["bridge"]
        return bool(
            report["runtime_evidence"]["real_game"]
            and report["simulation_search_ready"]
            and game["version"] == runtime.game_version
            and game["unity_version"] == runtime.unity_version
            and game["runtime_platform"] == runtime.runtime_platform
            and bridge["name"] == runtime.bridge_name
            and bridge["version"] == runtime.bridge_version
        )
    except (KeyError, TypeError, ValueError):
        return False


# ---- Wire conversion and primitive validators -------------------------------


def _probe_to_wire(probe: FairStochasticProbeResult) -> dict[str, Any]:
    return {
        "schema": probe.schema,
        "simulation_id": probe.simulation_id,
        "probe_id": probe.probe_id,
        "sampling_mode": probe.sampling_mode,
        "mechanism": probe.mechanism,
        "qualification_only": probe.qualification_only,
        "competitive_usable": probe.competitive_usable,
        "real_game_qualified": probe.real_game_qualified,
        "complete": probe.complete,
        "failure_code": probe.failure_code,
        "samples_per_action": probe.samples_per_action,
        "branches": [
            {
                "action": deepcopy(branch.action),
                "outcomes": [
                    {"transition": _sanitized_transition_to_wire(outcome.transition)}
                    for outcome in branch.outcomes
                ],
            }
            for branch in probe.branches
        ],
        "diagnostics": {
            "source_unity_rng_unchanged": probe.diagnostics.source_unity_rng_unchanged,
            "source_instance_random_seed_ignored": probe.diagnostics.source_instance_random_seed_ignored,
            "pre_deserialize_seed_scrubbing": probe.diagnostics.pre_deserialize_seed_scrubbing,
            "atomic_publication": probe.diagnostics.atomic_publication,
            "sentinel_manifest_complete": probe.diagnostics.sentinel_manifest_complete,
            "sentinel_manifest_sha256": probe.diagnostics.sentinel_manifest_sha256,
            "observed_sentinel_rejections": probe.diagnostics.observed_sentinel_rejections,
        },
    }


def _sanitized_transition_to_wire(value: SanitizedTransitionOutcome) -> dict[str, Any]:
    return {
        "schema": value.schema,
        "observation": deepcopy(dict(value.observation)),
        "reward": value.reward,
        "reward_perspective_team_ref": value.reward_perspective_team_ref,
        "reward_perspective_role": value.reward_perspective_role,
        "terminated": value.terminated,
        "truncated": value.truncated,
        "accepted": value.accepted,
        "stale_action": value.stale_action,
        "stale_reason": value.stale_reason,
    }


def _runtime_to_wire(runtime: FairStochasticRuntimeIdentity) -> dict[str, Any]:
    return {
        name: getattr(runtime, name)
        for name in FairStochasticRuntimeIdentity.__dataclass_fields__
    }


def _validate_non_authorizing_scope(value: Any) -> None:
    raw = _mapping(value, "report.scope")
    _exact_keys(
        raw,
        {
            "authority", "execution", "non_authorizing",
            "bridge_capability_claims_authoritative", "production_handles_published",
            "installs_evidence", "installs_registry",
        },
        "report.scope",
    )
    _expect(raw["authority"], "external_qualification_runner", "report.scope.authority")
    _enum(raw["execution"], ("real_game", "non_real_game"), "report.scope.execution")
    _expect(raw["non_authorizing"], True, "report.scope.non_authorizing")
    _expect(raw["bridge_capability_claims_authoritative"], False, "report.scope.bridge capability authority")
    _expect(raw["production_handles_published"], False, "report.scope.production_handles_published")
    _expect(raw["installs_evidence"], False, "report.scope.installs_evidence")
    _expect(raw["installs_registry"], False, "report.scope.installs_registry")


def _validate_preflight_reference(value: Any, path: str) -> dict[str, Any]:
    raw = _mapping(value, path)
    _exact_keys(
        raw,
        {"schema", "preflight_id", "root_state_binding_sha256", "runtime_identity_sha256", "runtime_binding_epoch", "recheck_policy"},
        path,
    )
    _expect(raw["schema"], "soc-fair-stochastic-runtime-preflight-reference/1", f"{path}.schema")
    preflight_id = _identifier(raw["preflight_id"], f"{path}.preflight_id")
    if not preflight_id.startswith(FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX):
        raise ValueError(f"{path}.preflight_id is not caller-owned")
    _sha256(raw["root_state_binding_sha256"], f"{path}.root_state_binding_sha256")
    _sha256(raw["runtime_identity_sha256"], f"{path}.runtime_identity_sha256")
    _identifier(raw["runtime_binding_epoch"], f"{path}.runtime_binding_epoch")
    _expect(raw["recheck_policy"], "every_session_rpc", f"{path}.recheck_policy")
    return dict(raw)


def _plan_from_wire(value: Any) -> FairStochasticQualificationPlan:
    raw = _mapping(value, "qualification plan")
    _exact_keys(
        raw,
        {
            "schema", "sampling_modes", "samples_per_action", "trajectory_depth",
            "trajectory_repeats", "tree_depth", "tree_branching", "tree_max_nodes",
            "lifecycle_cycles", "frame_checks", "settle_pass_limit",
            "distribution_specs", "failure_injections",
        },
        "qualification plan",
    )
    _expect(raw["schema"], FAIR_STOCHASTIC_QUALIFICATION_PLAN_SCHEMA, "qualification plan.schema")
    specs: list[DistributionQualificationSpec] = []
    for index, item_value in enumerate(_sequence(raw["distribution_specs"], "qualification plan.distribution_specs")):
        path = f"qualification plan.distribution_specs[{index}]"
        item = _mapping(item_value, path)
        _exact_keys(
            item,
            {
                "case_id",
                "sampling_mode",
                "action_sha256",
                "outcome_projection",
                "bin_labels",
                "sanitized_transition_sha256_bins",
                "expected_probability_ppm",
                "minimum_samples",
                "maximum_total_variation_ppm",
            },
            path,
        )
        _expect(
            item["outcome_projection"],
            CANONICAL_SANITIZED_TRANSITION_SHA256_PROJECTION,
            f"{path}.outcome_projection",
        )
        specs.append(
            DistributionQualificationSpec(
                case_id=item["case_id"],
                sampling_mode=item["sampling_mode"],
                action_sha256=item["action_sha256"],
                bin_labels=tuple(item["bin_labels"]),
                sanitized_transition_sha256_bins=tuple(
                    item["sanitized_transition_sha256_bins"]
                ),
                expected_probability_ppm=tuple(item["expected_probability_ppm"]),
                minimum_samples=item["minimum_samples"],
                maximum_total_variation_ppm=item["maximum_total_variation_ppm"],
            )
        )
    return FairStochasticQualificationPlan(
        samples_per_action=raw["samples_per_action"],
        trajectory_depth=raw["trajectory_depth"],
        trajectory_repeats=raw["trajectory_repeats"],
        tree_depth=raw["tree_depth"],
        tree_branching=raw["tree_branching"],
        tree_max_nodes=raw["tree_max_nodes"],
        lifecycle_cycles=raw["lifecycle_cycles"],
        frame_checks=raw["frame_checks"],
        settle_pass_limit=raw["settle_pass_limit"],
        distribution_specs=tuple(specs),
        failure_injections=tuple(raw["failure_injections"]),
        sampling_modes=tuple(raw["sampling_modes"]),
    )


def _owned_actions(value: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise TypeError("qualification actions must be a sequence")
    if not 2 <= len(value) <= MAX_FAIR_BRANCH_ACTIONS:
        raise ValueError("qualification requires between 2 and 32 actions")
    actions: list[dict[str, Any]] = []
    identities: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise TypeError(f"qualification actions[{index}] must be an object")
        action = deepcopy(dict(item))
        validate_action(action)
        identity = _canonical_sha256(action)
        if identity in identities:
            raise ValueError("qualification actions must be semantically unique")
        identities.add(identity)
        actions.append(action)
    return tuple(actions)


def _validate_distribution_action_bindings(
    plan: FairStochasticQualificationPlan,
    actions: Sequence[Mapping[str, Any]],
) -> None:
    action_digests = {
        canonical_qualification_action_sha256(action) for action in actions
    }
    for spec in plan.distribution_specs:
        if spec.action_sha256 not in action_digests:
            raise ValueError(
                "distribution spec action_sha256 does not bind a qualification action"
            )


def _owned_controller_seed(value: bytes | bytearray | memoryview | None) -> bytearray:
    if value is None:
        return bytearray(secrets.token_bytes(CONTROLLER_REPRODUCIBILITY_SEED_BYTES))
    if type(value) in {bytes, bytearray}:
        result = bytearray(value)
    elif isinstance(value, memoryview) and value.ndim == 1 and value.itemsize == 1 and value.contiguous:
        result = bytearray(value.cast("B"))
    else:
        raise TypeError("controller_seed must be contiguous bytes-like data")
    if len(result) != CONTROLLER_REPRODUCIBILITY_SEED_BYTES:
        scrub_controller_seed_material(result)
        raise ValueError("controller_seed must contain exactly 32 bytes")
    return result


def _qualification_run_id(value: Any) -> str:
    text = _identifier(value, "qualification_run_id")
    if not text.startswith(FAIR_STOCHASTIC_QUALIFICATION_RUN_ID_PREFIX):
        raise ValueError("qualification_run_id must be caller-owned")
    suffix = text[len(FAIR_STOCHASTIC_QUALIFICATION_RUN_ID_PREFIX):]
    if len(suffix) != 32 or any(character not in "0123456789abcdef" for character in suffix):
        raise ValueError("qualification_run_id must contain a 128-bit lowercase hex suffix")
    return text


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise TypeError(f"{path} must be an object with string keys")
    return value


def _sequence(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{path} must be a JSON array")
    return value


def _exact_keys(value: Mapping[str, Any], expected: set[str], path: str) -> None:
    missing = sorted(expected - set(value))
    extra = sorted(set(value) - expected)
    if missing:
        raise ValueError(f"{path} is missing required fields: {missing}")
    if extra:
        raise ValueError(f"{path} contains unsupported fields: {extra}")


def _expect(value: Any, expected: Any, path: str) -> None:
    if type(value) is not type(expected) or value != expected:
        raise ValueError(f"{path} must be {expected!r}")


def _expect_json(value: Any, expected: Any, path: str) -> None:
    if _canonical_json(value) != _canonical_json(expected):
        raise ValueError(f"{path} does not match the independently derived value")


def _identifier(value: Any, path: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{path} must be a valid identifier")
    return value


def _sha256(value: Any, path: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{path} must be a lowercase SHA-256 digest")
    return value


def _sampling_mode(value: Any, path: str) -> StochasticSamplingMode:
    return cast(StochasticSamplingMode, _enum(value, _SAMPLING_MODES, path))


def _enum(value: Any, choices: Sequence[str], path: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{path} is unsupported")
    return value


def _boolean(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{path} must be a boolean")
    return value


def _positive_int(value: Any, path: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{path} must be a positive integer")
    return value


def _nonnegative_int(value: Any, path: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{path} must be a nonnegative integer")
    return value


def _unique_text_tuple(value: Any, path: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise TypeError(f"{path} must be a sequence")
    result = tuple(value)
    if any(not isinstance(item, str) or not item or len(item) > 128 for item in result):
        raise ValueError(f"{path} must contain bounded non-empty strings")
    if len(result) != len(set(result)):
        raise ValueError(f"{path} must contain unique values")
    return result


def _integer_tuple(value: Any, path: str, *, minimum: int) -> tuple[int, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise TypeError(f"{path} must be a sequence")
    result = tuple(value)
    if any(type(item) is not int or item < minimum for item in result):
        raise ValueError(f"{path} contains an invalid integer")
    return result


def _utc_timestamp(value: Any, path: str) -> str:
    if not isinstance(value, str) or _UTC_TIMESTAMP.fullmatch(value) is None:
        raise ValueError(f"{path} must be canonical UTC seconds")
    datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return value


def _owned_json_tree(value: Any, path: str, *, depth: int = 0, counter: list[int] | None = None) -> Any:
    if counter is None:
        counter = [0]
    counter[0] += 1
    if counter[0] > MAX_QUALIFICATION_WIRE_NODES:
        raise ValueError(f"{path} exceeds the node limit")
    if depth > MAX_QUALIFICATION_WIRE_DEPTH:
        raise ValueError(f"{path} exceeds the depth limit")
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{path} keys must be strings")
            result[key] = _owned_json_tree(item, f"{path}.{key}", depth=depth + 1, counter=counter)
        return result
    if isinstance(value, list):
        return [_owned_json_tree(item, f"{path}[{index}]", depth=depth + 1, counter=counter) for index, item in enumerate(value)]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} must be finite")
        return value
    raise TypeError(f"{path} is not JSON-compatible")


def _wire_bounds(value: Any, path: str, maximum_bytes: int) -> None:
    encoded = _canonical_json(value)
    if len(encoded) > maximum_bytes:
        raise ValueError(f"{path} exceeds the byte limit")


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _canonical_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _freeze_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return deepcopy(value)


__all__ = [
    "CANONICAL_SANITIZED_TRANSITION_SHA256_PROJECTION",
    "FAIR_STOCHASTIC_EXACT_SIMULATION_RUNTIME_BINDING_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_INPUT_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_CORE_REPORT_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_PLAN_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID",
    "FAIR_STOCHASTIC_QUALIFICATION_RUN_ID_PREFIX",
    "FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_RUN_REQUEST_SCHEMA",
    "UNMATCHED_DISTRIBUTION_BIN_LABEL",
    "DistributionQualificationSpec",
    "FairStochasticQualificationInput",
    "FairStochasticQualificationPlan",
    "FairStochasticQualificationRunReport",
    "FairStochasticQualificationRunner",
    "IsolatedFairStochasticQualificationBackend",
    "QualificationOnlyFairStochasticBackend",
    "build_exact_simulation_runtime_binding",
    "canonical_qualification_action_sha256",
    "canonical_fair_stochastic_qualification_run_report_sha256",
    "canonical_sanitized_transition_sha256",
    "load_fair_stochastic_qualification_run_report",
    "load_fair_stochastic_qualification_input",
    "new_fair_stochastic_qualification_run_id",
    "validate_fair_stochastic_qualification_core_report",
    "validate_fair_stochastic_qualification_input",
    "validate_fair_stochastic_qualification_run_report",
    "validate_fair_stochastic_qualification_run_request",
    "validate_exact_simulation_runtime_binding",
    "validate_exact_simulation_runtime_binding_document",
]
