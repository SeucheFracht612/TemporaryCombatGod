"""Controller-only wire contracts for across-frame stochastic qualification.

This module deliberately contains no transport, simulator, policy facade, or
qualification decision.  It defines the closed ``/1`` request/response boundary
for a short-lived engine-controller lease that keeps one unpublished stochastic
continuation loaded while real Unity frames elapse.

The lease identity is caller-owned.  Its cleanup capability is a private 256-bit
secret used by begin, check, finalize, and abort.  Validators for secret-bearing
requests return ``None`` so a validated request cannot accidentally become a
printable result.  Response objects never contain the cleanup capability,
controller seed, engine-state hashes, stochastic handles, or raw engine data.
"""

from __future__ import annotations

import json
import math
import re
import secrets
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal, cast

from .actions import validate_action
from .stochastic import (
    CONTROLLER_REPRODUCIBLE,
    CONTROLLER_REPRODUCIBILITY_SEED_BYTES,
    FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX,
    FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REFERENCE_SCHEMA,
    INDEPENDENT_CONTINUATION_SAMPLES,
    MAX_FAIR_ACTIVE_CHECKPOINT_BYTES_PER_SIMULATION,
    MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SIMULATION,
    MAX_FAIR_BRANCH_ACTIONS,
    MAX_FAIR_REQUEST_LEDGER_BYTES_PER_SESSION,
    MAX_FAIR_REQUEST_LEDGER_ENTRIES_PER_SESSION,
    MAX_FAIR_SESSION_TOMBSTONES_PER_SIMULATION,
    SEALED_COMPETITIVE,
    StochasticSamplingMode,
    scrub_controller_seed_material,
)


FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA = (
    "soc-fair-stochastic-frame-qualification-lease-begin-request/1"
)
FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA = (
    "soc-fair-stochastic-frame-qualification-lease-begin/1"
)
FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA = (
    "soc-fair-stochastic-frame-qualification-lease-check-request/1"
)
FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA = (
    "soc-fair-stochastic-frame-qualification-lease-check/1"
)
FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA = (
    "soc-fair-stochastic-frame-qualification-lease-finalize-request/1"
)
FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA = (
    "soc-fair-stochastic-frame-qualification-lease-finalize/1"
)
FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA = (
    "soc-fair-stochastic-frame-qualification-lease-abort-request/1"
)
FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA = (
    "soc-fair-stochastic-frame-qualification-lease-abort/1"
)

FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_PREFIX = (
    "socrl-fair-frame-lease-"
)
FAIR_STOCHASTIC_FRAME_QUALIFICATION_CLEANUP_CAPABILITY_PREFIX = (
    "socrl-fair-frame-cleanup-"
)
FAIR_STOCHASTIC_QUALIFICATION_RUN_ID_PREFIX = "socrl-fair-qualification-"

FAIR_STOCHASTIC_FRAME_QUALIFICATION_CLEANUP_CAPABILITY_BYTES = 32
FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_BYTES = 16
MIN_FAIR_STOCHASTIC_FRAME_QUALIFICATION_CHECKS = 5
MAX_FAIR_STOCHASTIC_FRAME_QUALIFICATION_CHECKS = 1_024
MAX_FAIR_STOCHASTIC_FRAME_QUALIFICATION_TERMINAL_TOMBSTONES = 4_096
FAIR_STOCHASTIC_FRAME_QUALIFICATION_PHASES = ("idle", "post_action")

_MAX_REQUEST_BYTES = 4 * 1024 * 1024
_MAX_RESPONSE_BYTES = 1 * 1024 * 1024
_MAX_WIRE_DEPTH = 32
_MAX_WIRE_NODES = 100_000
_MAX_JSON_SAFE_INTEGER = 2**53 - 1

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")

FrameQualificationBeginStatus = Literal[
    "holding", "no_nonterminal_continuation"
]
FrameQualificationPhase = Literal["idle", "post_action"]
FrameQualificationCheckStatus = Literal["accepted", "pending_frame_advance"]
FrameQualificationFinalizeResultCode = Literal[
    "finalized",
    "insufficient_frames",
    "proof_failed",
    "cleanup_failed",
    "already_absent",
]
FrameQualificationAbortResultCode = Literal[
    "aborted", "already_absent", "cleanup_failed"
]

_BEGIN_STATUSES = frozenset({"holding", "no_nonterminal_continuation"})
_PHASES = frozenset(FAIR_STOCHASTIC_FRAME_QUALIFICATION_PHASES)
_CHECK_STATUSES = frozenset({"accepted", "pending_frame_advance"})
_FINALIZE_RESULT_CODES = frozenset(
    {
        "finalized",
        "insufficient_frames",
        "proof_failed",
        "cleanup_failed",
        "already_absent",
    }
)
_ABORT_RESULT_CODES = frozenset(
    {"aborted", "already_absent", "cleanup_failed"}
)

_TERMINAL_CACHE_FIELDS = (
    "active_leases",
    "tombstone_count",
    "tombstone_capacity",
    "tombstone_insertions",
    "tombstone_evictions",
    "already_absent_hits",
    "authority_mismatch_rejections",
    "high_water_active_leases",
)

# This is a dedicated copy of the qualification-controller snapshot schema.  It
# must not import private runner implementation details: the bridge and any
# controller can validate the same closed object independently.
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
_PRODUCTION_MONOTONIC_FIELDS = (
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
_PRODUCTION_AUTHORITY_MISMATCH_FIELDS = (
    "ownership_mismatch_rejections",
    "session_authority_mismatch_rejects",
    "request_authority_mismatch_rejects",
    "continuation_authority_mismatch_rejects",
)
_PRODUCTION_CAPACITY_FIELDS = (
    "session_tombstone_capacity",
    "request_tombstone_capacity_per_session",
    "continuation_tombstone_capacity_per_session",
)


@dataclass(frozen=True, slots=True, repr=False)
class FairStochasticFrameQualificationLeaseCredentials:
    """Caller-owned lease identity paired with a redacted cleanup capability."""

    lease_id: str
    cleanup_capability: str = field(repr=False)

    def __post_init__(self) -> None:
        validate_fair_stochastic_frame_qualification_lease_id(self.lease_id)
        validate_fair_stochastic_frame_qualification_cleanup_capability(
            self.cleanup_capability
        )

    def __repr__(self) -> str:
        return (
            "FairStochasticFrameQualificationLeaseCredentials("
            "lease_id=<redacted>, cleanup_capability=<redacted>)"
        )

    __str__ = __repr__


@dataclass(frozen=True, slots=True, repr=False)
class FairStochasticFrameQualificationBeginResult:
    """Sanitized acknowledgement of a qualification-only lease begin."""

    simulation_id: str
    lease_id: str
    phase: FrameQualificationPhase
    status: FrameQualificationBeginStatus
    required_check_count: int
    accepted_check_count: int
    begin_frame_count: int
    cleanup_complete: bool
    terminal_cache_metrics: Mapping[str, int]
    schema: str = field(
        default=FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA,
        init=False,
    )

    def __repr__(self) -> str:
        return (
            "FairStochasticFrameQualificationBeginResult("
            f"phase={self.phase!r}, status={self.status!r}, "
            f"required_check_count={self.required_check_count}, "
            f"cleanup_complete={self.cleanup_complete})"
        )

    __str__ = __repr__


@dataclass(frozen=True, slots=True, repr=False)
class FairStochasticFrameQualificationCheckResult:
    """One sanitized frame observation; pending observations do not count."""

    simulation_id: str
    lease_id: str
    phase: FrameQualificationPhase
    status: FrameQualificationCheckStatus
    check_index: int
    frame_count: int
    frame_counter_wrapped: bool
    accepted_check_count: int
    reactive_queue_depth: int | None
    shared_dispatch_queue_depth: int | None
    complete_engine_state_unchanged: bool
    queues_empty: bool
    runtime_binding_unchanged: bool
    live_state_unchanged: bool
    topology_unchanged: bool
    schema: str = field(
        default=FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA,
        init=False,
    )

    def __repr__(self) -> str:
        return (
            "FairStochasticFrameQualificationCheckResult("
            f"phase={self.phase!r}, status={self.status!r}, "
            f"check_index={self.check_index}, "
            f"accepted_check_count={self.accepted_check_count})"
        )

    __str__ = __repr__


@dataclass(frozen=True, slots=True, repr=False)
class FairStochasticFrameQualificationFinalizeResult:
    """Sanitized terminal proof; never an external authorization decision."""

    simulation_id: str
    lease_id: str
    phase: FrameQualificationPhase
    result_code: FrameQualificationFinalizeResultCode
    finalized: bool
    already_absent: bool
    required_check_count: int
    accepted_check_count: int
    distinct_frame_count: int
    begin_frame_count: int
    last_frame_count: int
    frame_counter_wrapped: bool
    reactive_queue_depth: int | None
    shared_dispatch_queue_depth: int | None
    complete_engine_state_unchanged: bool
    queues_empty: bool
    runtime_binding_unchanged: bool
    live_state_unchanged: bool
    topology_unchanged: bool
    continuation_observe_count: int
    continuation_legal_actions_count: int
    continuation_release_count: int
    branch_commit_count: int
    branch_rollback_count: int
    session_release_count: int
    idempotent_retry_count: int
    cleanup_complete: bool
    production_lifecycle_before: Mapping[str, int] | None
    production_lifecycle_after: Mapping[str, int] | None
    terminal_cache_metrics: Mapping[str, int]
    schema: str = field(
        default=FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA,
        init=False,
    )

    @property
    def proof_passed(self) -> bool:
        """Return the bridge measurement, not an authorization decision."""

        return self.result_code == "finalized"

    def __repr__(self) -> str:
        return (
            "FairStochasticFrameQualificationFinalizeResult("
            f"phase={self.phase!r}, result_code={self.result_code!r}, "
            f"accepted_check_count={self.accepted_check_count}, "
            f"cleanup_complete={self.cleanup_complete})"
        )

    __str__ = __repr__


@dataclass(frozen=True, slots=True, repr=False)
class FairStochasticFrameQualificationAbortResult:
    """Sanitized owner-bound cleanup acknowledgement."""

    simulation_id: str
    lease_id: str
    phase: FrameQualificationPhase
    result_code: FrameQualificationAbortResultCode
    aborted: bool
    already_absent: bool
    cleanup_complete: bool
    terminal_cache_metrics: Mapping[str, int]
    schema: str = field(
        default=FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA,
        init=False,
    )

    def __repr__(self) -> str:
        return (
            "FairStochasticFrameQualificationAbortResult("
            f"phase={self.phase!r}, result_code={self.result_code!r}, "
            f"cleanup_complete={self.cleanup_complete})"
        )

    __str__ = __repr__


def new_fair_stochastic_frame_qualification_lease_credentials(
) -> FairStochasticFrameQualificationLeaseCredentials:
    """Generate a caller-owned 128-bit ID and private 256-bit cleanup secret."""

    return FairStochasticFrameQualificationLeaseCredentials(
        lease_id=(
            FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_PREFIX
            + secrets.token_hex(
                FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_BYTES
            )
        ),
        cleanup_capability=(
            FAIR_STOCHASTIC_FRAME_QUALIFICATION_CLEANUP_CAPABILITY_PREFIX
            + secrets.token_hex(
                FAIR_STOCHASTIC_FRAME_QUALIFICATION_CLEANUP_CAPABILITY_BYTES
            )
        ),
    )


def validate_fair_stochastic_frame_qualification_lease_id(value: Any) -> str:
    """Validate one canonical caller-owned lease identity."""

    return _caller_owned_hex(
        value,
        prefix=FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_PREFIX,
        byte_count=FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_BYTES,
        path="frame qualification lease_id",
    )


def validate_fair_stochastic_frame_qualification_cleanup_capability(
    value: Any,
) -> str:
    """Validate one canonical private 256-bit cleanup capability."""

    return _caller_owned_hex(
        value,
        prefix=FAIR_STOCHASTIC_FRAME_QUALIFICATION_CLEANUP_CAPABILITY_PREFIX,
        byte_count=FAIR_STOCHASTIC_FRAME_QUALIFICATION_CLEANUP_CAPABILITY_BYTES,
        path="frame qualification cleanup_capability",
    )


def scrub_fair_stochastic_frame_qualification_request_secrets(
    value: MutableMapping[str, Any],
) -> None:
    """Scrub a mutable seed copy and discard a request's capability reference.

    Python strings cannot be overwritten in place.  The cleanup capability is
    therefore removed from this caller-owned request mapping; callers retain the
    separately owned credential for retries until a terminal cleanup succeeds.
    """

    if not isinstance(value, MutableMapping):
        raise TypeError("frame qualification secret owner must be mutable")
    seed = value.get("controller_seed")
    if type(seed) in {list, bytearray}:
        scrub_controller_seed_material(seed)
    elif seed is not None:
        raise TypeError("controller seed transport copy must be mutable")
    value.pop("cleanup_capability", None)


def validate_fair_stochastic_frame_qualification_begin_request(
    value: Any,
) -> None:
    """Validate the secret-bearing lease begin request without retaining it."""

    raw = _request(value, "frame qualification begin request")
    _exact_keys(
        raw,
        {
            "schema",
            "qualification_run_id",
            "simulation_id",
            "lease_id",
            "cleanup_capability",
            "root_state_id",
            "preflight",
            "phase",
            "sampling_mode",
            "mechanism",
            "controller_seed",
            "actions",
            "required_check_count",
        },
        "frame qualification begin request",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA,
        "frame qualification begin request",
    )
    _caller_owned_hex(
        raw["qualification_run_id"],
        prefix=FAIR_STOCHASTIC_QUALIFICATION_RUN_ID_PREFIX,
        byte_count=16,
        path="frame qualification begin qualification_run_id",
    )
    _identifier(raw["simulation_id"], "frame qualification begin simulation_id")
    validate_fair_stochastic_frame_qualification_lease_id(raw["lease_id"])
    validate_fair_stochastic_frame_qualification_cleanup_capability(
        raw["cleanup_capability"]
    )
    _identifier(raw["root_state_id"], "frame qualification begin root_state_id")
    _validate_preflight_reference(raw["preflight"])
    _phase(raw["phase"], "frame qualification begin phase")
    mode = _sampling_mode(
        raw["sampling_mode"], "frame qualification begin sampling_mode"
    )
    if raw["mechanism"] != INDEPENDENT_CONTINUATION_SAMPLES:
        raise ValueError("frame qualification begin mechanism is unsupported")
    _controller_seed(raw["controller_seed"], mode=mode)
    _validate_actions(raw["actions"])
    _required_check_count(raw["required_check_count"])


def validate_fair_stochastic_frame_qualification_check_request(
    value: Any,
    *,
    required_check_count: int,
) -> None:
    """Validate an owner-bound request for one expected accepted check index."""

    required = _required_check_count(required_check_count)
    raw = _control_request(
        value,
        schema=FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA,
        operation="check",
        extra_fields={"expected_check_index"},
    )
    index = _positive_int(
        raw["expected_check_index"],
        "frame qualification check expected_check_index",
    )
    if index > required:
        raise ValueError("frame qualification check index exceeds required checks")


def validate_fair_stochastic_frame_qualification_finalize_request(
    value: Any,
) -> None:
    """Validate a capability-bound terminal finalize request."""

    _control_request(
        value,
        schema=FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA,
        operation="finalize",
    )


def validate_fair_stochastic_frame_qualification_abort_request(
    value: Any,
) -> None:
    """Validate a capability-bound, idempotent abort request."""

    _control_request(
        value,
        schema=FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA,
        operation="abort",
    )


def validate_fair_stochastic_frame_qualification_begin_response(
    value: Any,
    *,
    simulation_id: str,
    lease_id: str,
    expected_phase: FrameQualificationPhase,
    required_check_count: int,
) -> FairStochasticFrameQualificationBeginResult:
    """Parse a closed begin response with no internal state or handle material."""

    expected_simulation = _identifier(
        simulation_id, "expected frame qualification simulation_id"
    )
    expected_lease = validate_fair_stochastic_frame_qualification_lease_id(lease_id)
    phase = _phase(expected_phase, "expected frame qualification phase")
    required = _required_check_count(required_check_count)
    raw = _response(value, "frame qualification begin response")
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "lease_id",
            "phase",
            "status",
            "required_check_count",
            "accepted_check_count",
            "begin_frame_count",
            "cleanup_complete",
            "terminal_cache_metrics",
        },
        "frame qualification begin response",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA,
        "frame qualification begin response",
    )
    _expect_identity(raw, expected_simulation, expected_lease, operation="begin")
    _expect_phase(raw, phase, operation="begin")
    status = cast(
        FrameQualificationBeginStatus,
        _enum(raw["status"], _BEGIN_STATUSES, "frame qualification begin status"),
    )
    if raw["required_check_count"] != required:
        raise ValueError("frame qualification begin required-check echo mismatch")
    if raw["accepted_check_count"] != 0:
        raise ValueError("frame qualification begin cannot accept a frame check")
    begin_frame_count = _frame_count(
        raw["begin_frame_count"], "frame qualification begin frame_count"
    )
    cleanup_complete = _boolean(
        raw["cleanup_complete"], "frame qualification begin cleanup_complete"
    )
    if cleanup_complete != (status == "no_nonterminal_continuation"):
        raise ValueError("frame qualification begin cleanup flag disagrees with status")
    if phase == "idle" and status != "holding":
        raise ValueError("idle frame qualification must hold the unchanged root")
    terminal = _validate_terminal_cache_metrics(raw["terminal_cache_metrics"])
    if status == "holding" and terminal["active_leases"] != 1:
        raise ValueError("a holding frame qualification lease must be active")
    if status == "no_nonterminal_continuation" and terminal["active_leases"] != 0:
        raise ValueError("a rejected frame qualification lease cannot remain active")
    return FairStochasticFrameQualificationBeginResult(
        simulation_id=expected_simulation,
        lease_id=expected_lease,
        phase=phase,
        status=status,
        required_check_count=required,
        accepted_check_count=0,
        begin_frame_count=begin_frame_count,
        cleanup_complete=cleanup_complete,
        terminal_cache_metrics=terminal,
    )


def validate_fair_stochastic_frame_qualification_check_response(
    value: Any,
    *,
    simulation_id: str,
    lease_id: str,
    expected_phase: FrameQualificationPhase,
    expected_check_index: int,
    required_check_count: int,
    previous_frame_count: int,
) -> FairStochasticFrameQualificationCheckResult:
    """Parse one check and enforce strict cross-RPC frame progression."""

    expected_simulation = _identifier(
        simulation_id, "expected frame qualification simulation_id"
    )
    expected_lease = validate_fair_stochastic_frame_qualification_lease_id(lease_id)
    phase = _phase(expected_phase, "expected frame qualification phase")
    required = _required_check_count(required_check_count)
    expected_index = _positive_int(
        expected_check_index, "expected frame qualification check_index"
    )
    if expected_index > required:
        raise ValueError("expected frame qualification check_index exceeds required")
    previous_frame = _frame_count(
        previous_frame_count, "previous frame qualification frame_count"
    )
    raw = _response(value, "frame qualification check response")
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "lease_id",
            "phase",
            "status",
            "check_index",
            "frame_count",
            "frame_counter_wrapped",
            "accepted_check_count",
            "reactive_queue_depth",
            "shared_dispatch_queue_depth",
            "complete_engine_state_unchanged",
            "queues_empty",
            "runtime_binding_unchanged",
            "live_state_unchanged",
            "topology_unchanged",
        },
        "frame qualification check response",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA,
        "frame qualification check response",
    )
    _expect_identity(raw, expected_simulation, expected_lease, operation="check")
    _expect_phase(raw, phase, operation="check")
    status = cast(
        FrameQualificationCheckStatus,
        _enum(raw["status"], _CHECK_STATUSES, "frame qualification check status"),
    )
    if raw["check_index"] != expected_index:
        raise ValueError("frame qualification check index mismatch")
    frame = _frame_count(raw["frame_count"], "frame qualification check frame_count")
    _require_no_frame_wrap(raw["frame_counter_wrapped"])
    accepted = _nonnegative_int(
        raw["accepted_check_count"],
        "frame qualification check accepted_check_count",
    )
    if status == "pending_frame_advance":
        if frame != previous_frame:
            raise ValueError("pending frame qualification check must not advance")
        if accepted != expected_index - 1:
            raise ValueError("pending frame qualification check must not count")
    else:
        if frame <= previous_frame:
            raise ValueError("accepted frame qualification check must advance")
        if accepted != expected_index:
            raise ValueError("accepted frame qualification check count mismatch")

    if status == "pending_frame_advance":
        if raw["reactive_queue_depth"] is not None:
            raise ValueError("pending frame qualification reactive depth must be null")
        if raw["shared_dispatch_queue_depth"] is not None:
            raise ValueError("pending frame qualification dispatch depth must be null")
        reactive_depth: int | None = None
        dispatch_depth: int | None = None
    else:
        reactive_depth = _nonnegative_int(
            raw["reactive_queue_depth"],
            "frame qualification check reactive_queue_depth",
        )
        dispatch_depth = _nonnegative_int(
            raw["shared_dispatch_queue_depth"],
            "frame qualification check shared_dispatch_queue_depth",
        )
    queues_empty = _boolean(
        raw["queues_empty"], "frame qualification check queues_empty"
    )
    proof_flags = {
        "complete_engine_state_unchanged": _boolean(
            raw["complete_engine_state_unchanged"],
            "frame qualification check complete_engine_state_unchanged",
        ),
        "runtime_binding_unchanged": _boolean(
            raw["runtime_binding_unchanged"],
            "frame qualification check runtime_binding_unchanged",
        ),
        "live_state_unchanged": _boolean(
            raw["live_state_unchanged"],
            "frame qualification check live_state_unchanged",
        ),
        "topology_unchanged": _boolean(
            raw["topology_unchanged"],
            "frame qualification check topology_unchanged",
        ),
    }
    if status == "pending_frame_advance" and (
        queues_empty or any(proof_flags.values())
    ):
        raise ValueError("pending frame qualification cannot claim proof fields")
    if status == "accepted" and queues_empty != (
        reactive_depth == 0 and dispatch_depth == 0
    ):
        raise ValueError("frame qualification queue proof disagrees with depths")
    return FairStochasticFrameQualificationCheckResult(
        simulation_id=expected_simulation,
        lease_id=expected_lease,
        phase=phase,
        status=status,
        check_index=expected_index,
        frame_count=frame,
        frame_counter_wrapped=False,
        accepted_check_count=accepted,
        reactive_queue_depth=reactive_depth,
        shared_dispatch_queue_depth=dispatch_depth,
        complete_engine_state_unchanged=proof_flags[
            "complete_engine_state_unchanged"
        ],
        queues_empty=queues_empty,
        runtime_binding_unchanged=proof_flags["runtime_binding_unchanged"],
        live_state_unchanged=proof_flags["live_state_unchanged"],
        topology_unchanged=proof_flags["topology_unchanged"],
    )


def validate_fair_stochastic_frame_qualification_finalize_response(
    value: Any,
    *,
    simulation_id: str,
    lease_id: str,
    expected_phase: FrameQualificationPhase,
    required_check_count: int,
) -> FairStochasticFrameQualificationFinalizeResult:
    """Parse a closed terminal proof and verify cleanup/result consistency."""

    expected_simulation = _identifier(
        simulation_id, "expected frame qualification simulation_id"
    )
    expected_lease = validate_fair_stochastic_frame_qualification_lease_id(lease_id)
    phase = _phase(expected_phase, "expected frame qualification phase")
    required = _required_check_count(required_check_count)
    raw = _response(value, "frame qualification finalize response")
    fields = {
        "schema",
        "simulation_id",
        "lease_id",
        "phase",
        "result_code",
        "finalized",
        "already_absent",
        "required_check_count",
        "accepted_check_count",
        "distinct_frame_count",
        "begin_frame_count",
        "last_frame_count",
        "frame_counter_wrapped",
        "reactive_queue_depth",
        "shared_dispatch_queue_depth",
        "complete_engine_state_unchanged",
        "queues_empty",
        "runtime_binding_unchanged",
        "live_state_unchanged",
        "topology_unchanged",
        "continuation_observe_count",
        "continuation_legal_actions_count",
        "continuation_release_count",
        "branch_commit_count",
        "branch_rollback_count",
        "session_release_count",
        "idempotent_retry_count",
        "cleanup_complete",
        "production_lifecycle_before",
        "production_lifecycle_after",
        "terminal_cache_metrics",
    }
    _exact_keys(raw, fields, "frame qualification finalize response")
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA,
        "frame qualification finalize response",
    )
    _expect_identity(raw, expected_simulation, expected_lease, operation="finalize")
    _expect_phase(raw, phase, operation="finalize")
    result_code = cast(
        FrameQualificationFinalizeResultCode,
        _enum(
            raw["result_code"],
            _FINALIZE_RESULT_CODES,
            "frame qualification finalize result_code",
        ),
    )
    finalized = _boolean(raw["finalized"], "frame qualification finalized")
    already_absent = _boolean(
        raw["already_absent"], "frame qualification finalize already_absent"
    )
    cleanup_complete = _boolean(
        raw["cleanup_complete"], "frame qualification finalize cleanup_complete"
    )
    if finalized != (result_code == "finalized"):
        raise ValueError("frame qualification finalized flag disagrees with result")
    if already_absent != (result_code == "already_absent"):
        raise ValueError("frame qualification absent flag disagrees with result")
    expected_cleanup = result_code in {
        "finalized",
        "proof_failed",
        "already_absent",
    }
    if cleanup_complete != expected_cleanup:
        raise ValueError("frame qualification cleanup flag disagrees with result")

    if raw["required_check_count"] != required:
        raise ValueError("frame qualification finalize required-check echo mismatch")
    accepted = _nonnegative_int(
        raw["accepted_check_count"],
        "frame qualification finalize accepted_check_count",
    )
    if accepted > required:
        raise ValueError("frame qualification accepted checks exceed required checks")
    distinct = _nonnegative_int(
        raw["distinct_frame_count"],
        "frame qualification finalize distinct_frame_count",
    )
    begin_frame = _frame_count(
        raw["begin_frame_count"], "frame qualification finalize begin_frame_count"
    )
    last_frame = _frame_count(
        raw["last_frame_count"], "frame qualification finalize last_frame_count"
    )
    _require_no_frame_wrap(raw["frame_counter_wrapped"])
    if result_code == "already_absent":
        if distinct not in {0, accepted + 1}:
            raise ValueError("absent frame qualification has inconsistent frame count")
    elif distinct != accepted + 1:
        raise ValueError("frame qualification distinct-frame count is inconsistent")
    if accepted and last_frame <= begin_frame:
        raise ValueError("frame qualification last frame did not advance")
    if not accepted and last_frame != begin_frame:
        raise ValueError("frame qualification zero-check frame counts disagree")
    if result_code in {"finalized", "proof_failed"} and accepted != required:
        raise ValueError("terminal frame proof requires every accepted check")
    if result_code == "insufficient_frames" and accepted >= required:
        raise ValueError("insufficient-frames result already has enough checks")

    if result_code == "finalized":
        reactive_depth: int | None = _nonnegative_int(
            raw["reactive_queue_depth"],
            "frame qualification finalize reactive_queue_depth",
        )
        dispatch_depth: int | None = _nonnegative_int(
            raw["shared_dispatch_queue_depth"],
            "frame qualification finalize shared_dispatch_queue_depth",
        )
    else:
        if raw["reactive_queue_depth"] is not None:
            raise ValueError("non-finalized qualification reactive depth must be null")
        if raw["shared_dispatch_queue_depth"] is not None:
            raise ValueError("non-finalized qualification dispatch depth must be null")
        reactive_depth = None
        dispatch_depth = None
    queues_empty = _boolean(
        raw["queues_empty"], "frame qualification finalize queues_empty"
    )
    if result_code == "finalized" and queues_empty != (
        reactive_depth == 0 and dispatch_depth == 0
    ):
        raise ValueError("frame qualification final queue proof disagrees with depths")
    if result_code != "finalized" and queues_empty:
        raise ValueError("non-finalized qualification cannot claim empty queues")
    proof_flags = {
        "complete_engine_state_unchanged": _boolean(
            raw["complete_engine_state_unchanged"],
            "frame qualification finalize complete_engine_state_unchanged",
        ),
        "runtime_binding_unchanged": _boolean(
            raw["runtime_binding_unchanged"],
            "frame qualification finalize runtime_binding_unchanged",
        ),
        "live_state_unchanged": _boolean(
            raw["live_state_unchanged"],
            "frame qualification finalize live_state_unchanged",
        ),
        "topology_unchanged": _boolean(
            raw["topology_unchanged"],
            "frame qualification finalize topology_unchanged",
        ),
    }
    counters = {
        name: _nonnegative_int(raw[name], f"frame qualification finalize {name}")
        for name in (
            "continuation_observe_count",
            "continuation_legal_actions_count",
            "continuation_release_count",
            "branch_commit_count",
            "branch_rollback_count",
            "session_release_count",
            "idempotent_retry_count",
        )
    }
    before = _optional_production_lifecycle_metrics(
        raw["production_lifecycle_before"],
        "frame qualification finalize production_lifecycle_before",
    )
    after = _optional_production_lifecycle_metrics(
        raw["production_lifecycle_after"],
        "frame qualification finalize production_lifecycle_after",
    )
    terminal = _validate_terminal_cache_metrics(raw["terminal_cache_metrics"])

    if result_code == "finalized":
        if before is None or after is None:
            raise ValueError("finalized frame qualification requires lifecycle metrics")
        if not queues_empty or not all(proof_flags.values()):
            raise ValueError("finalized frame qualification contains a failed proof")
        if any(count < 1 for count in counters.values()):
            raise ValueError("finalized frame qualification missed a production path")
    if cleanup_complete and before is not None and after is not None:
        _validate_clean_production_lifecycle(before, after)
    if cleanup_complete:
        if terminal["active_leases"] != 0:
            raise ValueError("cleaned frame qualification lease remains active")

    return FairStochasticFrameQualificationFinalizeResult(
        simulation_id=expected_simulation,
        lease_id=expected_lease,
        phase=phase,
        result_code=result_code,
        finalized=finalized,
        already_absent=already_absent,
        required_check_count=required,
        accepted_check_count=accepted,
        distinct_frame_count=distinct,
        begin_frame_count=begin_frame,
        last_frame_count=last_frame,
        frame_counter_wrapped=False,
        reactive_queue_depth=reactive_depth,
        shared_dispatch_queue_depth=dispatch_depth,
        complete_engine_state_unchanged=proof_flags[
            "complete_engine_state_unchanged"
        ],
        queues_empty=queues_empty,
        runtime_binding_unchanged=proof_flags["runtime_binding_unchanged"],
        live_state_unchanged=proof_flags["live_state_unchanged"],
        topology_unchanged=proof_flags["topology_unchanged"],
        continuation_observe_count=counters["continuation_observe_count"],
        continuation_legal_actions_count=counters[
            "continuation_legal_actions_count"
        ],
        continuation_release_count=counters["continuation_release_count"],
        branch_commit_count=counters["branch_commit_count"],
        branch_rollback_count=counters["branch_rollback_count"],
        session_release_count=counters["session_release_count"],
        idempotent_retry_count=counters["idempotent_retry_count"],
        cleanup_complete=cleanup_complete,
        production_lifecycle_before=before,
        production_lifecycle_after=after,
        terminal_cache_metrics=terminal,
    )


def validate_fair_stochastic_frame_qualification_abort_response(
    value: Any,
    *,
    simulation_id: str,
    lease_id: str,
    expected_phase: FrameQualificationPhase,
) -> FairStochasticFrameQualificationAbortResult:
    """Parse the closed idempotent abort acknowledgement."""

    expected_simulation = _identifier(
        simulation_id, "expected frame qualification simulation_id"
    )
    expected_lease = validate_fair_stochastic_frame_qualification_lease_id(lease_id)
    phase = _phase(expected_phase, "expected frame qualification phase")
    raw = _response(value, "frame qualification abort response")
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "lease_id",
            "phase",
            "result_code",
            "aborted",
            "already_absent",
            "cleanup_complete",
            "terminal_cache_metrics",
        },
        "frame qualification abort response",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA,
        "frame qualification abort response",
    )
    _expect_identity(raw, expected_simulation, expected_lease, operation="abort")
    _expect_phase(raw, phase, operation="abort")
    result_code = cast(
        FrameQualificationAbortResultCode,
        _enum(
            raw["result_code"],
            _ABORT_RESULT_CODES,
            "frame qualification abort result_code",
        ),
    )
    aborted = _boolean(raw["aborted"], "frame qualification aborted")
    already_absent = _boolean(
        raw["already_absent"], "frame qualification abort already_absent"
    )
    cleanup_complete = _boolean(
        raw["cleanup_complete"], "frame qualification abort cleanup_complete"
    )
    if aborted != (result_code == "aborted"):
        raise ValueError("frame qualification aborted flag disagrees with result")
    if already_absent != (result_code == "already_absent"):
        raise ValueError("frame qualification abort absent flag disagrees with result")
    if cleanup_complete != (result_code != "cleanup_failed"):
        raise ValueError("frame qualification abort cleanup flag disagrees with result")
    terminal = _validate_terminal_cache_metrics(raw["terminal_cache_metrics"])
    if cleanup_complete and terminal["active_leases"] != 0:
        raise ValueError("aborted frame qualification lease remains active")
    return FairStochasticFrameQualificationAbortResult(
        simulation_id=expected_simulation,
        lease_id=expected_lease,
        phase=phase,
        result_code=result_code,
        aborted=aborted,
        already_absent=already_absent,
        cleanup_complete=cleanup_complete,
        terminal_cache_metrics=terminal,
    )


def _control_request(
    value: Any,
    *,
    schema: str,
    operation: str,
    extra_fields: set[str] | None = None,
) -> Mapping[str, Any]:
    raw = _request(value, f"frame qualification {operation} request")
    fields = {"schema", "simulation_id", "lease_id", "cleanup_capability"}
    fields.update(extra_fields or ())
    _exact_keys(raw, fields, f"frame qualification {operation} request")
    _expect_schema(raw["schema"], schema, f"frame qualification {operation} request")
    _identifier(
        raw["simulation_id"], f"frame qualification {operation} simulation_id"
    )
    validate_fair_stochastic_frame_qualification_lease_id(raw["lease_id"])
    validate_fair_stochastic_frame_qualification_cleanup_capability(
        raw["cleanup_capability"]
    )
    return raw


def _validate_preflight_reference(value: Any) -> None:
    raw = _mapping(value, "frame qualification preflight")
    _exact_keys(
        raw,
        {
            "schema",
            "preflight_id",
            "root_state_binding_sha256",
            "runtime_identity_sha256",
            "runtime_binding_epoch",
            "recheck_policy",
        },
        "frame qualification preflight",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REFERENCE_SCHEMA,
        "frame qualification preflight",
    )
    _caller_owned_hex(
        raw["preflight_id"],
        prefix=FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX,
        byte_count=16,
        path="frame qualification preflight_id",
    )
    _sha256(
        raw["root_state_binding_sha256"],
        "frame qualification preflight root binding",
    )
    _sha256(
        raw["runtime_identity_sha256"],
        "frame qualification preflight runtime identity",
    )
    _identifier(
        raw["runtime_binding_epoch"], "frame qualification preflight runtime epoch"
    )
    if raw["recheck_policy"] != "every_session_rpc":
        raise ValueError("frame qualification requires per-RPC runtime rechecks")


def _controller_seed(value: Any, *, mode: StochasticSamplingMode) -> None:
    if mode == SEALED_COMPETITIVE:
        if value is not None:
            raise ValueError("sealed frame qualification forbids controller seed")
        return
    if type(value) is not list:
        raise TypeError("controller frame qualification seed must be mutable")
    if len(value) != CONTROLLER_REPRODUCIBILITY_SEED_BYTES:
        raise ValueError("controller frame qualification seed must contain 32 bytes")
    if any(type(item) is not int or not 0 <= item <= 255 for item in value):
        raise ValueError("controller frame qualification seed contains a non-byte")


def _validate_actions(value: Any) -> None:
    actions = _sequence(value, "frame qualification actions")
    if not 2 <= len(actions) <= MAX_FAIR_BRANCH_ACTIONS:
        raise ValueError("frame qualification requires 2..32 concrete actions")
    canonical: set[str] = set()
    for index, item in enumerate(actions):
        if not isinstance(item, Mapping):
            raise TypeError(f"frame qualification action {index} must be an object")
        validate_action(item)
        encoded = json.dumps(
            item,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        if encoded in canonical:
            raise ValueError("frame qualification actions must be structurally unique")
        canonical.add(encoded)


def _validate_terminal_cache_metrics(value: Any) -> Mapping[str, int]:
    raw = _mapping(value, "frame qualification terminal_cache_metrics")
    _exact_keys(
        raw,
        set(_TERMINAL_CACHE_FIELDS),
        "frame qualification terminal_cache_metrics",
    )
    result = {
        name: _nonnegative_int(
            raw[name], f"frame qualification terminal_cache_metrics.{name}"
        )
        for name in _TERMINAL_CACHE_FIELDS
    }
    if not 0 < result["tombstone_capacity"] <= (
        MAX_FAIR_STOCHASTIC_FRAME_QUALIFICATION_TERMINAL_TOMBSTONES
    ):
        raise ValueError("frame qualification tombstone capacity is out of bounds")
    if result["active_leases"] > 1 or result["high_water_active_leases"] > 1:
        raise ValueError("frame qualification permits at most one active lease")
    if result["high_water_active_leases"] < result["active_leases"]:
        raise ValueError("frame qualification active high-water mark regressed")
    if result["tombstone_count"] > result["tombstone_capacity"]:
        raise ValueError("frame qualification tombstone count exceeds capacity")
    return MappingProxyType(result)


def _validate_production_lifecycle_metrics(
    value: Any, path: str
) -> Mapping[str, int]:
    raw = _mapping(value, path)
    _exact_keys(raw, set(_PRODUCTION_LIFECYCLE_FIELDS), path)
    result = {
        name: _nonnegative_int(raw[name], f"{path}.{name}")
        for name in _PRODUCTION_LIFECYCLE_FIELDS
    }
    for field_name in _PRODUCTION_CAPACITY_FIELDS:
        if result[field_name] <= 0:
            raise ValueError(f"{path}.{field_name} must be positive")
    if result["active_sessions"] > 1:
        raise ValueError(f"{path}.active_sessions exceeds qualification exclusivity")
    if result["active_continuations"] > MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SIMULATION:
        raise ValueError(f"{path}.active_continuations exceeds its limit")
    if result["active_checkpoint_bytes"] > (
        MAX_FAIR_ACTIVE_CHECKPOINT_BYTES_PER_SIMULATION
    ):
        raise ValueError(f"{path}.active_checkpoint_bytes exceeds its limit")
    if result["inflight_operations"] > 1:
        raise ValueError(f"{path}.inflight_operations exceeds qualification exclusivity")
    if result["request_ledger_entries"] > MAX_FAIR_REQUEST_LEDGER_ENTRIES_PER_SESSION:
        raise ValueError(f"{path}.request_ledger_entries exceeds its limit")
    if result["request_ledger_bytes"] > MAX_FAIR_REQUEST_LEDGER_BYTES_PER_SESSION:
        raise ValueError(f"{path}.request_ledger_bytes exceeds its limit")
    if result["session_tombstone_capacity"] > MAX_FAIR_SESSION_TOMBSTONES_PER_SIMULATION:
        raise ValueError(f"{path}.session_tombstone_capacity exceeds its limit")
    if result["session_tombstone_count"] > result["session_tombstone_capacity"]:
        raise ValueError(f"{path}.session_tombstone_count exceeds capacity")
    if result["request_tombstone_high_water"] > result[
        "request_tombstone_capacity_per_session"
    ]:
        raise ValueError(f"{path}.request_tombstone_high_water exceeds capacity")
    if result["continuation_tombstone_high_water"] > result[
        "continuation_tombstone_capacity_per_session"
    ]:
        raise ValueError(f"{path}.continuation_tombstone_high_water exceeds capacity")
    for current, high_water in (
        ("active_sessions", "high_water_active_sessions"),
        ("active_continuations", "high_water_active_continuations"),
        ("active_checkpoint_bytes", "high_water_checkpoint_bytes"),
        ("inflight_operations", "high_water_inflight_operations"),
    ):
        if result[high_water] < result[current]:
            raise ValueError(f"{path}.{high_water} is below the current value")
    return MappingProxyType(result)


def _optional_production_lifecycle_metrics(
    value: Any, path: str
) -> Mapping[str, int] | None:
    if value is None:
        return None
    return _validate_production_lifecycle_metrics(value, path)


def _validate_clean_production_lifecycle(
    before: Mapping[str, int], after: Mapping[str, int]
) -> None:
    for field_name in _PRODUCTION_ACTIVE_RESOURCE_FIELDS:
        if after[field_name] != 0:
            raise ValueError(
                f"frame qualification cleanup retained production {field_name}"
            )
    for field_name in _PRODUCTION_MONOTONIC_FIELDS:
        if after[field_name] < before[field_name]:
            raise ValueError(
                f"frame qualification production counter regressed: {field_name}"
            )
    for field_name in _PRODUCTION_CAPACITY_FIELDS:
        if after[field_name] != before[field_name]:
            raise ValueError(
                f"frame qualification production capacity changed: {field_name}"
            )
    for field_name in _PRODUCTION_AUTHORITY_MISMATCH_FIELDS:
        if after[field_name] != before[field_name]:
            raise ValueError(
                f"frame qualification production authority mismatch: {field_name}"
            )


def _request(value: Any, path: str) -> Mapping[str, Any]:
    raw = _mapping(value, path)
    _validate_wire_bounds(raw, path, _MAX_REQUEST_BYTES)
    return raw


def _response(value: Any, path: str) -> Mapping[str, Any]:
    raw = _mapping(value, path)
    _validate_wire_bounds(raw, path, _MAX_RESPONSE_BYTES)
    return raw


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    if any(not isinstance(key, str) for key in value):
        raise TypeError(f"{path} keys must be strings")
    return value


def _sequence(value: Any, path: str) -> tuple[Any, ...]:
    if type(value) is not list:
        raise TypeError(f"{path} must be a JSON array")
    return tuple(value)


def _exact_keys(value: Mapping[str, Any], expected: set[str], path: str) -> None:
    actual = set(value)
    if actual == expected:
        return
    missing = sorted(expected - actual)
    unknown = sorted(actual - expected)
    details: list[str] = []
    if missing:
        details.append(f"missing={missing}")
    if unknown:
        details.append(f"unknown={unknown}")
    raise ValueError(f"{path} has invalid fields ({', '.join(details)})")


def _expect_schema(value: Any, expected: str, path: str) -> None:
    if value != expected:
        raise ValueError(f"{path} has an unsupported schema")


def _expect_identity(
    raw: Mapping[str, Any],
    simulation_id: str,
    lease_id: str,
    *,
    operation: str,
) -> None:
    if raw["simulation_id"] != simulation_id:
        raise ValueError(f"frame qualification {operation} simulation mismatch")
    if raw["lease_id"] != lease_id:
        raise ValueError(f"frame qualification {operation} lease mismatch")


def _expect_phase(
    raw: Mapping[str, Any],
    phase: FrameQualificationPhase,
    *,
    operation: str,
) -> None:
    if raw["phase"] != phase:
        raise ValueError(f"frame qualification {operation} phase mismatch")


def _identifier(value: Any, path: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{path} must be a closed opaque identifier")
    return value


def _caller_owned_hex(
    value: Any,
    *,
    prefix: str,
    byte_count: int,
    path: str,
) -> str:
    if not isinstance(value, str) or not value.startswith(prefix):
        raise ValueError(f"{path} must be caller-owned")
    suffix = value[len(prefix) :]
    if re.fullmatch(rf"[0-9a-f]{{{byte_count * 2}}}", suffix) is None:
        raise ValueError(f"{path} must contain exactly {byte_count * 8} bits")
    return value


def _sha256(value: Any, path: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{path} must be a lowercase SHA-256 digest")
    return value


def _sampling_mode(value: Any, path: str) -> StochasticSamplingMode:
    if value == CONTROLLER_REPRODUCIBLE:
        return CONTROLLER_REPRODUCIBLE
    if value == SEALED_COMPETITIVE:
        return SEALED_COMPETITIVE
    raise ValueError(f"{path} is unsupported")


def _phase(value: Any, path: str) -> FrameQualificationPhase:
    return cast(FrameQualificationPhase, _enum(value, _PHASES, path))


def _enum(value: Any, choices: frozenset[str], path: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{path} is unsupported")
    return value


def _boolean(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{path} must be a boolean")
    return value


def _nonnegative_int(value: Any, path: str) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_JSON_SAFE_INTEGER:
        raise ValueError(f"{path} must be a nonnegative JSON-safe integer")
    return value


def _positive_int(value: Any, path: str) -> int:
    result = _nonnegative_int(value, path)
    if result == 0:
        raise ValueError(f"{path} must be positive")
    return result


def _frame_count(value: Any, path: str) -> int:
    return _nonnegative_int(value, path)


def _required_check_count(value: Any) -> int:
    result = _positive_int(value, "frame qualification required_check_count")
    if not (
        MIN_FAIR_STOCHASTIC_FRAME_QUALIFICATION_CHECKS
        <= result
        <= MAX_FAIR_STOCHASTIC_FRAME_QUALIFICATION_CHECKS
    ):
        raise ValueError("frame qualification required_check_count is out of bounds")
    return result


def _require_no_frame_wrap(value: Any) -> None:
    wrapped = _boolean(value, "frame qualification frame_counter_wrapped")
    if wrapped:
        raise ValueError("frame qualification frame counter wrapped")


def _validate_wire_bounds(value: Any, path: str, max_bytes: int) -> None:
    nodes = 0
    active: set[int] = set()

    def visit(node: Any, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > _MAX_WIRE_NODES:
            raise ValueError(f"{path} exceeds the wire-node limit")
        if depth > _MAX_WIRE_DEPTH:
            raise ValueError(f"{path} exceeds the wire-depth limit")
        if isinstance(node, Mapping):
            identity = id(node)
            if identity in active:
                raise ValueError(f"{path} contains a cyclic object")
            active.add(identity)
            try:
                for key, child in node.items():
                    if not isinstance(key, str):
                        raise TypeError(f"{path} object keys must be strings")
                    visit(child, depth + 1)
            finally:
                active.remove(identity)
            return
        if isinstance(node, Sequence) and not isinstance(
            node, (str, bytes, bytearray)
        ):
            identity = id(node)
            if identity in active:
                raise ValueError(f"{path} contains a cyclic array")
            active.add(identity)
            try:
                for child in node:
                    visit(child, depth + 1)
            finally:
                active.remove(identity)
            return
        if node is None or type(node) in {str, bool, int}:
            if type(node) is int and not -_MAX_JSON_SAFE_INTEGER <= node <= _MAX_JSON_SAFE_INTEGER:
                raise ValueError(f"{path} contains a non-JSON-safe integer")
            return
        if type(node) is float:
            if not math.isfinite(node):
                raise ValueError(f"{path} contains a non-finite number")
            return
        raise TypeError(f"{path} contains a non-JSON value")

    visit(value, 0)
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path} is not canonical JSON") from exc
    if len(encoded) > max_bytes:
        raise ValueError(f"{path} exceeds the wire-byte limit")


__all__ = [
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_PREFIX",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_CLEANUP_CAPABILITY_PREFIX",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_CLEANUP_CAPABILITY_BYTES",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ID_BYTES",
    "MIN_FAIR_STOCHASTIC_FRAME_QUALIFICATION_CHECKS",
    "MAX_FAIR_STOCHASTIC_FRAME_QUALIFICATION_CHECKS",
    "FAIR_STOCHASTIC_FRAME_QUALIFICATION_PHASES",
    "FrameQualificationPhase",
    "FrameQualificationBeginStatus",
    "FrameQualificationCheckStatus",
    "FrameQualificationFinalizeResultCode",
    "FrameQualificationAbortResultCode",
    "FairStochasticFrameQualificationLeaseCredentials",
    "FairStochasticFrameQualificationBeginResult",
    "FairStochasticFrameQualificationCheckResult",
    "FairStochasticFrameQualificationFinalizeResult",
    "FairStochasticFrameQualificationAbortResult",
    "new_fair_stochastic_frame_qualification_lease_credentials",
    "validate_fair_stochastic_frame_qualification_lease_id",
    "validate_fair_stochastic_frame_qualification_cleanup_capability",
    "scrub_fair_stochastic_frame_qualification_request_secrets",
    "validate_fair_stochastic_frame_qualification_begin_request",
    "validate_fair_stochastic_frame_qualification_check_request",
    "validate_fair_stochastic_frame_qualification_finalize_request",
    "validate_fair_stochastic_frame_qualification_abort_request",
    "validate_fair_stochastic_frame_qualification_begin_response",
    "validate_fair_stochastic_frame_qualification_check_response",
    "validate_fair_stochastic_frame_qualification_finalize_response",
    "validate_fair_stochastic_frame_qualification_abort_response",
]
