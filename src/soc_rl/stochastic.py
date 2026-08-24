"""Model-neutral ownership contracts for fair stochastic search.

This module is deliberately a transport boundary, not a simulator.  A real bridge
may instantiate these objects only after it has implemented and qualified both RNG
resampling channels described in ``docs/STOCHASTIC_SEARCH.md``.  The current bridge
does not do that.

The public result contains only semantic actions and sanitized transitions.  Opaque
continuations are controller-owned resources carried beside that result and never
inside it, which makes accidental policy/value leakage materially harder.
"""

from __future__ import annotations

import json
import hashlib
import math
import re
import secrets
import uuid
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from .actions import validate_action
from .agents.contracts import (
    LEGAL_ACTION_SET_SCHEMA,
    LegalActionSet,
)
from .engine_state import (
    ENGINE_STATE_HANDLE_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_SCHEMA,
    SANITIZED_TRANSITION_SCHEMA,
    FairStochasticActionOutcomes,
    FairStochasticBranchResult,
    FairStochasticOutcome,
    SanitizedTransitionOutcome,
)
from .observation import (
    AGENT_OBSERVATION_SCHEMA,
    AgentObservation,
    owned_agent_observation,
)


_PrivateResponseT = TypeVar("_PrivateResponseT")


FAIR_STOCHASTIC_BRANCH_REQUEST_SCHEMA = "soc-fair-stochastic-branch-request/1"
FAIR_STOCHASTIC_BRANCH_COMMIT_REQUEST_SCHEMA = (
    "soc-fair-stochastic-branch-commit-request/1"
)
FAIR_STOCHASTIC_BRANCH_COMMIT_SCHEMA = "soc-fair-stochastic-branch-commit/1"
FAIR_STOCHASTIC_BRANCH_ROLLBACK_REQUEST_SCHEMA = (
    "soc-fair-stochastic-branch-rollback-request/1"
)
FAIR_STOCHASTIC_BRANCH_ROLLBACK_SCHEMA = "soc-fair-stochastic-branch-rollback/1"
FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA = (
    "soc-fair-stochastic-session-open-request/1"
)
FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA = "soc-fair-stochastic-session-open/1"
FAIR_STOCHASTIC_SESSION_SCHEMA = "soc-fair-stochastic-session/1"
STOCHASTIC_CONTINUATION_SCHEMA = "soc-stochastic-continuation/1"
STOCHASTIC_CONTINUATION_OBSERVATION_SCHEMA = (
    "soc-stochastic-continuation-observation/1"
)
STOCHASTIC_CONTINUATION_LEGAL_ACTIONS_SCHEMA = (
    "soc-stochastic-continuation-legal-actions/1"
)
STOCHASTIC_CONTINUATION_RELEASE_REQUEST_SCHEMA = (
    "soc-stochastic-continuation-release-request/1"
)
STOCHASTIC_CONTINUATION_RELEASE_SCHEMA = "soc-stochastic-continuation-release/1"
FAIR_STOCHASTIC_SESSION_RELEASE_REQUEST_SCHEMA = (
    "soc-fair-stochastic-session-release-request/1"
)
FAIR_STOCHASTIC_SESSION_RELEASE_SCHEMA = "soc-fair-stochastic-session-release/1"
FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA = "soc-fair-stochastic-probe-request/1"
FAIR_STOCHASTIC_PROBE_SCHEMA = "soc-fair-stochastic-probe/1"
FAIR_STOCHASTIC_RUNTIME_SCHEMA = "soc-fair-stochastic-runtime/1"
FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REQUEST_SCHEMA = (
    "soc-fair-stochastic-runtime-preflight-request/1"
)
FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA = (
    "soc-fair-stochastic-runtime-preflight/1"
)
FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REFERENCE_SCHEMA = (
    "soc-fair-stochastic-runtime-preflight-reference/1"
)
FAIR_STOCHASTIC_QUALIFICATION_AUTHORIZATION_SCHEMA = (
    "soc-fair-stochastic-qualification-authorization/1"
)
FAIR_STOCHASTIC_QUALIFICATION_AUTHORIZATION_REFERENCE_SCHEMA = (
    "soc-fair-stochastic-qualification-authorization-reference/1"
)
FAIR_STOCHASTIC_QUALIFICATION_PROFILE = (
    "soc-fair-stochastic-real-game-qualification/2"
)
FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA = "soc-fair-stochastic-prf/2"
FAIR_STOCHASTIC_RNG_CONTROL_PROFILE = "combatgod-dual-rng-control-profile/2"
FAIR_STOCHASTIC_SETTLING_PROFILE = "combatgod-isolated-reactive-settling/2"
FAIR_STOCHASTIC_SESSION_ID_PREFIX = "socrl-fair-session-"
FAIR_STOCHASTIC_PROBE_ID_PREFIX = "socrl-fair-probe-"
FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX = "socrl-fair-preflight-"
FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX = "socrl-fair-session-claim-"
FAIR_STOCHASTIC_REQUEST_CREATION_TOKEN_PREFIX = "socrl-fair-request-claim-"
FAIR_STOCHASTIC_SAMPLE_SET_ID_PREFIX = "socrl-fair-sample-set-"
STOCHASTIC_CONTINUATION_REFERENCE_REQUEST_SCHEMA = (
    "soc-stochastic-continuation-reference-request/1"
)
FAIR_STOCHASTIC_LIFECYCLE_METRICS_SCHEMA = (
    "soc-fair-stochastic-lifecycle-metrics/1"
)

SEALED_COMPETITIVE: Literal["sealed_competitive"] = "sealed_competitive"
CONTROLLER_REPRODUCIBLE: Literal["controller_reproducible"] = (
    "controller_reproducible"
)
INDEPENDENT_CONTINUATION_SAMPLES: Literal[
    "independent_continuation_samples"
] = "independent_continuation_samples"
FAIR_STOCHASTIC_SESSION_OPEN_FAILURES = frozenset(
    {
        "backend_unqualified",
        "capacity_exhausted",
        "qualification_unavailable",
        "root_state_unavailable",
        "session_id_already_issued",
        "unsupported_runtime",
    }
)

# These are contract limits, not performance recommendations.  Both a future
# bridge descriptor and every Python request are checked against the same values.
MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION = 4
MAX_FAIR_BRANCH_ACTIONS = 32
MAX_FAIR_SAMPLES_PER_ACTION = 32
MAX_FAIR_OUTCOMES_PER_CALL = 32
MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SESSION = 1024
MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SIMULATION = 2048
MAX_FAIR_CONTINUATION_DEPTH = 128
MAX_FAIR_RELEASE_BATCH = 256
CONTROLLER_REPRODUCIBILITY_SEED_BYTES = 32
FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES = 32

# Resource bounds are part of the wire contract.  A backend may advertise lower
# values in a future schema, but `/1` never accepts higher or missing values.
MAX_FAIR_CHECKPOINT_BYTES = 4 * 1024 * 1024
MAX_FAIR_ACTIVE_CHECKPOINT_BYTES_PER_SESSION = 256 * 1024 * 1024
MAX_FAIR_ACTIVE_CHECKPOINT_BYTES_PER_SIMULATION = 512 * 1024 * 1024
MAX_FAIR_REQUEST_LEDGER_ENTRIES_PER_SESSION = 4_096
MAX_FAIR_REQUEST_LEDGER_BYTES_PER_SESSION = 256 * 1024 * 1024
MAX_FAIR_REQUEST_TOMBSTONES_PER_SESSION = 8_192
MAX_FAIR_SESSION_TOMBSTONES_PER_SIMULATION = 4_096
MAX_FAIR_CONTINUATION_TOMBSTONES_PER_SESSION = 8_192
MAX_FAIR_INFLIGHT_OPERATIONS_PER_SESSION = 1
MAX_FAIR_REQUEST_BYTES = 1 * 1024 * 1024
MAX_FAIR_RESPONSE_BYTES = 64 * 1024 * 1024
MAX_FAIR_WIRE_DEPTH = 48
MAX_FAIR_WIRE_NODES = 250_000
_MAX_JSON_NUMBER_TOKEN_LENGTH = 128
_MAX_JSON_SAFE_INTEGER = 2**53 - 1
FAIR_CHECKPOINT_BYTE_ACCOUNTING = "conservative_retained_bytes_v2"

_SESSION_LIMITS = {
    "max_sessions_per_simulation": MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION,
    "max_actions_per_branch": MAX_FAIR_BRANCH_ACTIONS,
    "max_samples_per_action": MAX_FAIR_SAMPLES_PER_ACTION,
    "max_outcomes_per_call": MAX_FAIR_OUTCOMES_PER_CALL,
    "max_active_continuations_per_session": (
        MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SESSION
    ),
    "max_active_continuations_per_simulation": (
        MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SIMULATION
    ),
    "max_continuation_depth": MAX_FAIR_CONTINUATION_DEPTH,
    "max_release_batch": MAX_FAIR_RELEASE_BATCH,
    "checkpoint_byte_accounting": FAIR_CHECKPOINT_BYTE_ACCOUNTING,
    "max_checkpoint_bytes": MAX_FAIR_CHECKPOINT_BYTES,
    "max_active_checkpoint_bytes_per_session": (
        MAX_FAIR_ACTIVE_CHECKPOINT_BYTES_PER_SESSION
    ),
    "max_active_checkpoint_bytes_per_simulation": (
        MAX_FAIR_ACTIVE_CHECKPOINT_BYTES_PER_SIMULATION
    ),
    "max_request_ledger_entries_per_session": (
        MAX_FAIR_REQUEST_LEDGER_ENTRIES_PER_SESSION
    ),
    "max_request_ledger_bytes_per_session": (
        MAX_FAIR_REQUEST_LEDGER_BYTES_PER_SESSION
    ),
    "max_request_tombstones_per_session": MAX_FAIR_REQUEST_TOMBSTONES_PER_SESSION,
    "max_session_tombstones_per_simulation": (
        MAX_FAIR_SESSION_TOMBSTONES_PER_SIMULATION
    ),
    "max_continuation_tombstones_per_session": (
        MAX_FAIR_CONTINUATION_TOMBSTONES_PER_SESSION
    ),
    "max_inflight_operations_per_session": (
        MAX_FAIR_INFLIGHT_OPERATIONS_PER_SESSION
    ),
    "max_request_bytes": MAX_FAIR_REQUEST_BYTES,
    "max_response_bytes": MAX_FAIR_RESPONSE_BYTES,
}

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_PROBE_FAILURE_CODES = frozenset(
    {
        "atomic_publication_failed",
        "distribution_check_failed",
        "lifecycle_cleanup_failed",
        "rng_source_unverified",
        "seed_scrub_unverified",
        "sentinel_manifest_incomplete",
        "settle_failed",
        "unsupported_runtime",
    }
)
_OWNED_CONSTRUCTION_TOKEN = object()

StochasticSamplingMode = Literal["sealed_competitive", "controller_reproducible"]


@dataclass(frozen=True, slots=True)
class FairStochasticSessionOpenFailure:
    """Safe structured rejection from the mutating session-open RPC.

    Ownership identifiers and private seed material are intentionally omitted.
    The caller must still issue the known-target session tombstone cleanup before
    treating this rejection as final.
    """

    reason: str
    qualification_required: bool

    def __post_init__(self) -> None:
        if self.reason not in FAIR_STOCHASTIC_SESSION_OPEN_FAILURES:
            raise ValueError("unsupported fair stochastic open failure reason")
        if type(self.qualification_required) is not bool:
            raise TypeError("qualification_required must be a boolean")


def new_fair_stochastic_session_id() -> str:
    """Return a caller-owned 128-bit session identity before any mutating RPC."""

    return FAIR_STOCHASTIC_SESSION_ID_PREFIX + secrets.token_hex(16)


def new_fair_stochastic_probe_id() -> str:
    """Return a caller-owned 128-bit identity for one qualification-only probe."""

    return FAIR_STOCHASTIC_PROBE_ID_PREFIX + secrets.token_hex(16)


def new_fair_stochastic_preflight_id() -> str:
    """Return a caller-owned identity for one read-only runtime preflight."""

    return FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX + secrets.token_hex(16)


def new_fair_stochastic_session_creation_token() -> str:
    """Return a private 256-bit capability for one caller-owned session ID."""

    return FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX + secrets.token_hex(
        FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES
    )


def new_fair_stochastic_request_creation_token() -> str:
    """Return a private 256-bit capability for branch publication/rollback."""

    return FAIR_STOCHASTIC_REQUEST_CREATION_TOKEN_PREFIX + secrets.token_hex(
        FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES
    )


def new_fair_stochastic_sample_set_id() -> str:
    """Return a private explicit PRF coordinate independent of transport IDs."""

    return FAIR_STOCHASTIC_SAMPLE_SET_ID_PREFIX + secrets.token_hex(
        FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES
    )


@dataclass(frozen=True, slots=True)
class FairStochasticRuntimeIdentity:
    """Exact runtime identity looked up by an external qualification registry."""

    game_version: str
    unity_version: str
    runtime_platform: str
    content_profile: str
    bridge_name: str
    bridge_version: str
    adapter: str
    simulation_backend: str
    game_bound: bool
    qualification_fixture: bool
    real_game: bool
    callsite_manifest_sha256: str
    bridge_binary_sha256: str
    bridge_module_mvid: str
    game_files_manifest_sha256: str
    mod_harmony_topology_sha256: str
    native_runtime_manifest_sha256: str
    content_addon_manifest_sha256: str
    prf_contract_schema: str
    prf_contract_sha256: str
    rng_control_profile: str
    rng_control_profile_sha256: str
    engine_state_schema: str
    engine_state_contract_sha256: str
    observation_schema: str
    observation_contract_sha256: str
    legal_action_schema: str
    legal_action_contract_sha256: str
    sanitized_transition_schema: str
    sanitized_transition_contract_sha256: str
    settling_profile: str
    settling_contract_sha256: str
    runtime_topology_sha256: str
    schema: str = field(default=FAIR_STOCHASTIC_RUNTIME_SCHEMA, init=False)

    def __post_init__(self) -> None:
        for name in (
            "game_version",
            "unity_version",
            "runtime_platform",
            "content_profile",
            "bridge_name",
            "bridge_version",
            "adapter",
            "simulation_backend",
            "bridge_module_mvid",
            "prf_contract_schema",
            "rng_control_profile",
            "engine_state_schema",
            "observation_schema",
            "legal_action_schema",
            "sanitized_transition_schema",
            "settling_profile",
        ):
            _nonempty_text(getattr(self, name), f"stochastic runtime {name}")
        for name, expected in (
            ("prf_contract_schema", FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA),
            ("rng_control_profile", FAIR_STOCHASTIC_RNG_CONTROL_PROFILE),
            ("engine_state_schema", ENGINE_STATE_HANDLE_SCHEMA),
            ("observation_schema", AGENT_OBSERVATION_SCHEMA),
            ("legal_action_schema", LEGAL_ACTION_SET_SCHEMA),
            ("sanitized_transition_schema", SANITIZED_TRANSITION_SCHEMA),
            ("settling_profile", FAIR_STOCHASTIC_SETTLING_PROFILE),
        ):
            actual = getattr(self, name)
            if actual != expected:
                raise ValueError(
                    f"stochastic runtime {name} must be {expected!r}, got {actual!r}"
                )
        for name in ("game_bound", "qualification_fixture", "real_game"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"stochastic runtime {name} must be a boolean")
        if self.real_game and (not self.game_bound or self.qualification_fixture):
            raise ValueError(
                "a real-game stochastic runtime must be game-bound and not a fixture"
            )
        for name in (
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
        ):
            _sha256(getattr(self, name), f"stochastic runtime {name}")


@dataclass(frozen=True, slots=True)
class FairStochasticRuntimePreflight:
    """Read-only exact-runtime/root binding selected before authorization/open."""

    simulation_id: str
    preflight_id: str
    root_state_id: str
    root_state_binding_sha256: str
    runtime_binding_epoch: str
    runtime: FairStochasticRuntimeIdentity
    runtime_identity_sha256: str
    production_backend_available: bool
    qualification_claimed: bool = False
    recheck_policy: str = "every_session_rpc"
    schema: str = field(default=FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA, init=False)

    def __post_init__(self) -> None:
        _identifier(self.simulation_id, "stochastic preflight simulation_id")
        _caller_owned_identifier(
            self.preflight_id,
            prefix=FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX,
            path="stochastic preflight preflight_id",
        )
        _identifier(self.root_state_id, "stochastic preflight root_state_id")
        _sha256(
            self.root_state_binding_sha256,
            "stochastic preflight root_state_binding_sha256",
        )
        _identifier(
            self.runtime_binding_epoch, "stochastic preflight runtime_binding_epoch"
        )
        if not isinstance(self.runtime, FairStochasticRuntimeIdentity):
            raise TypeError("stochastic preflight runtime has the wrong type")
        expected = canonical_fair_stochastic_runtime_identity_sha256(self.runtime)
        if self.runtime_identity_sha256 != expected:
            raise ValueError("stochastic preflight runtime identity digest mismatch")
        if type(self.production_backend_available) is not bool:
            raise TypeError("production_backend_available must be a boolean")
        if self.qualification_claimed is not False:
            raise ValueError("a raw runtime preflight cannot claim qualification")
        if self.recheck_policy != "every_session_rpc":
            raise ValueError("stochastic runtime must be rechecked on every session RPC")


@dataclass(frozen=True, slots=True)
class FairStochasticLifecycleMetrics:
    """Bounded aggregate lifecycle counters; never contains resource identities."""

    active_sessions: int
    active_continuations: int
    checkpoint_byte_accounting: str
    active_checkpoint_bytes: int
    inflight_operations: int
    request_ledger_entries: int
    request_ledger_bytes: int
    request_tombstones: int
    session_tombstones: int
    continuation_tombstones: int
    high_water_active_sessions: int
    high_water_active_continuations: int
    high_water_checkpoint_bytes: int
    high_water_inflight_operations: int
    compacted_terminal_request_count: int
    total_branch_requests: int
    total_samples: int
    ownership_mismatch_rejections: int
    schema: str = field(default=FAIR_STOCHASTIC_LIFECYCLE_METRICS_SCHEMA, init=False)

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            if name in {"schema", "checkpoint_byte_accounting"}:
                continue
            _nonnegative_int(getattr(self, name), f"stochastic metrics {name}")
        if self.checkpoint_byte_accounting != FAIR_CHECKPOINT_BYTE_ACCOUNTING:
            raise ValueError("stochastic metrics checkpoint accounting is unsupported")
        if self.active_sessions > MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION:
            raise ValueError("stochastic metrics active_sessions exceeds its limit")
        if (
            self.active_continuations
            > MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SIMULATION
        ):
            raise ValueError("stochastic metrics active_continuations exceeds its limit")
        if (
            self.active_checkpoint_bytes
            > MAX_FAIR_ACTIVE_CHECKPOINT_BYTES_PER_SIMULATION
        ):
            raise ValueError("stochastic metrics checkpoint bytes exceed their limit")
        if self.inflight_operations > (
            MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION
            * MAX_FAIR_INFLIGHT_OPERATIONS_PER_SESSION
        ):
            raise ValueError("stochastic metrics inflight operations exceed their limit")
        if self.request_ledger_entries > (
            MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION
            * MAX_FAIR_REQUEST_LEDGER_ENTRIES_PER_SESSION
        ):
            raise ValueError("stochastic metrics request ledger exceeds its limit")
        if self.request_ledger_bytes > (
            MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION
            * MAX_FAIR_REQUEST_LEDGER_BYTES_PER_SESSION
        ):
            raise ValueError("stochastic metrics request ledger bytes exceed their limit")
        if self.request_tombstones > (
            MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION
            * MAX_FAIR_REQUEST_TOMBSTONES_PER_SESSION
        ):
            raise ValueError("stochastic metrics request tombstones exceed their limit")
        if self.session_tombstones > MAX_FAIR_SESSION_TOMBSTONES_PER_SIMULATION:
            raise ValueError("stochastic metrics session tombstones exceed their limit")
        if self.continuation_tombstones > (
            MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION
            * MAX_FAIR_CONTINUATION_TOMBSTONES_PER_SESSION
        ):
            raise ValueError(
                "stochastic metrics continuation tombstones exceed their limit"
            )
        for current, high_water in (
            (self.active_sessions, self.high_water_active_sessions),
            (self.active_continuations, self.high_water_active_continuations),
            (self.active_checkpoint_bytes, self.high_water_checkpoint_bytes),
            (self.inflight_operations, self.high_water_inflight_operations),
        ):
            if high_water < current:
                raise ValueError("stochastic metrics high-water mark is below current")


@dataclass(frozen=True, slots=True)
class FairStochasticQualificationAuthorization:
    """Typed decision returned only by an injected exact-runtime registry."""

    runtime: FairStochasticRuntimeIdentity
    sampling_mode: StochasticSamplingMode
    qualification_evidence_sha256: str
    stochastic_rng_sampling_qualified: bool = True
    profile: str = field(default=FAIR_STOCHASTIC_QUALIFICATION_PROFILE, init=False)
    schema: str = field(
        default=FAIR_STOCHASTIC_QUALIFICATION_AUTHORIZATION_SCHEMA, init=False
    )

    def __post_init__(self) -> None:
        if not isinstance(self.runtime, FairStochasticRuntimeIdentity):
            raise TypeError("stochastic authorization runtime has the wrong type")
        if not self.runtime.real_game:
            raise ValueError("production stochastic authorization requires real-game runtime")
        if self.sampling_mode not in {SEALED_COMPETITIVE, CONTROLLER_REPRODUCIBLE}:
            raise ValueError("stochastic authorization sampling mode is unsupported")
        _sha256(
            self.qualification_evidence_sha256,
            "stochastic authorization qualification evidence",
        )
        if self.stochastic_rng_sampling_qualified is not True:
            raise ValueError("stochastic authorization must explicitly be qualified")

    @property
    def runtime_identity_sha256(self) -> str:
        return canonical_fair_stochastic_runtime_identity_sha256(self.runtime)


@runtime_checkable
class FairStochasticQualificationRegistry(Protocol):
    """External exact-runtime evidence lookup; bridge claims are not authority."""

    def authorize_fair_stochastic(
        self,
        runtime: FairStochasticRuntimeIdentity,
        *,
        sampling_mode: StochasticSamplingMode,
    ) -> FairStochasticQualificationAuthorization | None: ...


@runtime_checkable
class FairStochasticOwner(Protocol):
    """Narrow engine-controller transport injected into an owned session.

    Implementations are privileged.  They must reject duplicate JSON keys before
    constructing mappings, execute ``parse_response`` before any raw successful
    response leaves their private/redacted exception boundary, retain ownership of
    resources created before a call raises, and never invoke policy/value code with
    any request or raw response.
    """

    @property
    def _stochastic_simulation_id(self) -> str: ...

    def _authorize_fair_stochastic_session(
        self, descriptor: Mapping[str, Any]
    ) -> FairStochasticQualificationAuthorization: ...

    def _commit_fair_stochastic_session_release(self, session_id: str) -> None: ...

    def _fair_stochastic_branch(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT: ...

    def _commit_fair_stochastic_branch(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT: ...

    def _rollback_fair_stochastic_branch(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT: ...

    def _observe_stochastic_continuation(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT: ...

    def _legal_actions_stochastic_continuation(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT: ...

    def _release_stochastic_continuations(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT: ...

    def _release_fair_stochastic_session(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT: ...


class StochasticCleanupError(RuntimeError):
    """A failed cleanup whose owned resource and retry path remain reachable."""

    def __init__(
        self,
        resource: object,
        cause: BaseException,
        retry: Callable[[], object],
    ) -> None:
        if not callable(retry):
            raise TypeError("retry must be callable")
        super().__init__("fair stochastic resource cleanup failed; retry is available")
        self.resource = resource
        self.cleanup_cause = cause
        self._retry = retry

    def retry_cleanup(self) -> object:
        """Retry exactly the still-owned cleanup operation."""

        return self._retry()

    def __repr__(self) -> str:
        return "StochasticCleanupError(resource=<owned>, retryable=True)"


@dataclass(frozen=True, slots=True)
class FairStochasticProbeDiagnostics:
    """Engine-only observations from an unqualified qualification probe."""

    source_unity_rng_unchanged: bool
    source_instance_random_seed_ignored: bool
    pre_deserialize_seed_scrubbing: bool
    atomic_publication: bool
    sentinel_manifest_complete: bool
    sentinel_manifest_sha256: str
    observed_sentinel_rejections: int

    def __post_init__(self) -> None:
        for name in (
            "source_unity_rng_unchanged",
            "source_instance_random_seed_ignored",
            "pre_deserialize_seed_scrubbing",
            "atomic_publication",
            "sentinel_manifest_complete",
        ):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"probe diagnostics {name} must be a boolean")
        _sha256(self.sentinel_manifest_sha256, "probe diagnostics manifest digest")
        _nonnegative_int(
            self.observed_sentinel_rejections,
            "probe diagnostics observed_sentinel_rejections",
        )


@dataclass(frozen=True, slots=True)
class FairStochasticProbeOutcome:
    """A sanitized sample that can never masquerade as a production outcome."""

    transition: SanitizedTransitionOutcome

    def __post_init__(self) -> None:
        if not isinstance(self.transition, SanitizedTransitionOutcome):
            raise TypeError("probe outcome transition must be sanitized")
        if not self.transition.accepted:
            raise ValueError("a complete probe may contain only accepted transitions")
        object.__setattr__(
            self, "transition", _copy_sanitized_transition(self.transition)
        )


@dataclass(frozen=True, slots=True)
class FairStochasticProbeActionOutcomes:
    """Unqualified samples for one semantic action."""

    action: dict[str, Any]
    outcomes: tuple[FairStochasticProbeOutcome, ...]

    def __post_init__(self) -> None:
        action = _owned_action(self.action, "probe branch action")
        outcomes = _typed_tuple(
            self.outcomes, FairStochasticProbeOutcome, "probe branch outcomes"
        )
        if not outcomes:
            raise ValueError("a probe action branch requires at least one outcome")
        perspective_team_ref = action["team_ref"]
        if any(
            outcome.transition.reward_perspective_team_ref != perspective_team_ref
            for outcome in outcomes
        ):
            raise ValueError(
                "probe reward perspective must match the submitted action team"
            )
        if len(
            {
                outcome.transition.reward_perspective_role
                for outcome in outcomes
            }
        ) != 1:
            raise ValueError(
                "probe samples must agree on the semantic reward role"
            )
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "outcomes", outcomes)


@dataclass(frozen=True, slots=True)
class FairStochasticProbeResult:
    """Inspectable evidence only; deliberately incompatible with production result."""

    simulation_id: str
    probe_id: str
    complete: bool
    failure_code: str | None
    samples_per_action: int
    branches: tuple[FairStochasticProbeActionOutcomes, ...]
    diagnostics: FairStochasticProbeDiagnostics
    sampling_mode: str = field(default=CONTROLLER_REPRODUCIBLE, init=False)
    mechanism: str = field(default=INDEPENDENT_CONTINUATION_SAMPLES, init=False)
    qualification_only: bool = field(default=True, init=False)
    competitive_usable: bool = field(default=False, init=False)
    real_game_qualified: bool = field(default=False, init=False)
    schema: str = field(default=FAIR_STOCHASTIC_PROBE_SCHEMA, init=False)

    def __post_init__(self) -> None:
        _identifier(self.simulation_id, "probe simulation_id")
        _identifier(self.probe_id, "probe probe_id")
        if type(self.complete) is not bool:
            raise TypeError("probe complete must be a boolean")
        _positive_int(self.samples_per_action, "probe samples_per_action")
        if self.samples_per_action > MAX_FAIR_SAMPLES_PER_ACTION:
            raise ValueError("probe samples_per_action exceeds the contract limit")
        branches = _typed_tuple(
            self.branches,
            FairStochasticProbeActionOutcomes,
            "probe branches",
        )
        if self.complete:
            if self.failure_code is not None or not branches:
                raise ValueError("a complete probe requires branches and no failure_code")
            if len(branches) > MAX_FAIR_BRANCH_ACTIONS:
                raise ValueError("probe action count exceeds the contract limit")
            if len(branches) * self.samples_per_action > MAX_FAIR_OUTCOMES_PER_CALL:
                raise ValueError("probe outcome count exceeds the contract limit")
            for branch in branches:
                if len(branch.outcomes) != self.samples_per_action:
                    raise ValueError("probe outcome count disagrees with samples_per_action")
        else:
            if self.failure_code not in _PROBE_FAILURE_CODES or branches:
                raise ValueError(
                    "an incomplete probe requires a closed failure_code and no results"
                )
        if not isinstance(self.diagnostics, FairStochasticProbeDiagnostics):
            raise TypeError("probe diagnostics must be FairStochasticProbeDiagnostics")
        _require_unique_actions(
            tuple(branch.action for branch in branches), "probe branches"
        )
        object.__setattr__(self, "branches", branches)


class StochasticContinuation:
    """Opaque, session-bound continuation with policy-safe operations only."""

    __slots__ = (
        "_session",
        "_owner_token",
        "_continuation_id",
        "_request_id",
        "_depth",
        "_released",
    )

    def __init__(
        self,
        *,
        _session: "FairStochasticSession",
        _owner_token: object,
        _continuation_id: str,
        _request_id: str,
        _depth: int,
    ) -> None:
        self._session = _session
        self._owner_token = _owner_token
        self._continuation_id = _continuation_id
        self._request_id = _request_id
        self._depth = _depth
        self._released = False

    @property
    def schema(self) -> str:
        return STOCHASTIC_CONTINUATION_SCHEMA

    @property
    def depth(self) -> int:
        return self._depth

    @property
    def released(self) -> bool:
        return self._released

    def observe(self) -> AgentObservation:
        return self._session.observe(self)

    def legal_actions(self) -> LegalActionSet:
        return self._session.legal_actions(self)

    def fair_branch(
        self,
        actions: Sequence[Mapping[str, Any]],
        *,
        samples_per_action: int = 1,
        sample_set_id: str | None = None,
    ) -> "OwnedFairStochasticBranch":
        return self._session._fair_branch_from_continuation(
            self,
            actions,
            samples_per_action=samples_per_action,
            sample_set_id=sample_set_id,
        )

    def release(self) -> bool:
        if self._released:
            return False
        try:
            self._session._release_handles((self,))
        except BaseException as cause:
            raise StochasticCleanupError(self, cause, self.release) from cause
        return True

    def __enter__(self) -> "StochasticContinuation":
        self._session._require_continuation(self)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        return _release_on_exit(self, exc)

    def __repr__(self) -> str:
        status = "released" if self._released else "active"
        return (
            "StochasticContinuation("
            f"schema={STOCHASTIC_CONTINUATION_SCHEMA!r}, depth={self._depth}, "
            f"status={status!r})"
        )

    def _mark_released(self) -> None:
        self._released = True


class OwnedFairStochasticBranch:
    """Controller-owned continuations paired with a handle-free public result."""

    __slots__ = ("_result", "_continuations", "_session", "_released")

    def __init__(
        self,
        *,
        _session: "FairStochasticSession",
        result: FairStochasticBranchResult,
        continuations: tuple[tuple[StochasticContinuation | None, ...], ...],
        _construction_token: object | None = None,
    ) -> None:
        if not isinstance(result, FairStochasticBranchResult):
            raise TypeError("result must be a FairStochasticBranchResult")
        if _construction_token is not _OWNED_CONSTRUCTION_TOKEN:
            raise TypeError("owned fair stochastic branches are session-created")
        if len(continuations) != len(result.branches):
            raise ValueError("continuation rows must match result branches")
        for branch, row in zip(result.branches, continuations, strict=True):
            if len(row) != len(branch.outcomes):
                raise ValueError("continuations must match result outcomes")
            for outcome, continuation in zip(branch.outcomes, row, strict=True):
                terminal = outcome.transition.terminated or outcome.transition.truncated
                if terminal != (continuation is None):
                    raise ValueError(
                        "terminal outcomes must not own continuations and active "
                        "outcomes must own one"
                    )
                if continuation is not None:
                    _session._validate_unpublished_continuation(continuation)
        self._result = result
        self._continuations = continuations
        self._session = _session
        self._released = False

    @property
    def result(self) -> FairStochasticBranchResult:
        return self._result

    @property
    def continuations(
        self,
    ) -> tuple[tuple[StochasticContinuation | None, ...], ...]:
        return self._continuations

    @property
    def released(self) -> bool:
        return self._released or all(
            continuation is None or continuation.released
            for row in self.continuations
            for continuation in row
        )

    def release(self) -> bool:
        """Release remaining children and terminally compact their request ledger.

        The bridge performs compaction when the final continuation release is
        acknowledged. Individual continuation releases use the same rule, so an
        already child-free branch is already terminal server-side.
        """

        if self.released:
            self._released = True
            return False
        handles = tuple(
            continuation
            for row in self.continuations
            for continuation in row
            if continuation is not None and not continuation.released
        )
        try:
            self._session._release_handles(handles)
        except BaseException as cause:
            raise StochasticCleanupError(self, cause, self.release) from cause
        self._released = True
        return True

    def __enter__(self) -> "OwnedFairStochasticBranch":
        if self.released:
            raise RuntimeError("owned fair stochastic branch has been released")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        return _release_on_exit(self, exc)

    def __repr__(self) -> str:
        status = "released" if self.released else "active"
        count = sum(
            continuation is not None
            for row in self.continuations
            for continuation in row
        )
        return f"OwnedFairStochasticBranch(outcomes={count}, status={status!r})"


class FairStochasticSession:
    """Owned root for one RNG-sampling lineage in one isolated simulation.

    Construct through :func:`owned_fair_stochastic_session`; a session descriptor
    is a bridge attestation and must already exist.  This class never opens an RPC
    and never derives randomness in Python. Terminal-only branch responses are
    capability-committed internally after full parsing; callers never acknowledge
    an unvalidated response.
    """

    __slots__ = (
        "_owner",
        "_owner_token",
        "_simulation_id",
        "_session_id",
        "_lineage_id",
        "_sampling_mode",
        "_qualification_evidence_sha256",
        "_session_creation_token",
        "_runtime_identity_sha256",
        "_runtime_binding_epoch",
        "_authorization_reference_sha256",
        "_active",
        "_released",
    )

    def __init__(
        self,
        *,
        _owner: FairStochasticOwner,
        _simulation_id: str,
        _session_id: str,
        _lineage_id: str,
        _sampling_mode: StochasticSamplingMode,
        _qualification_evidence_sha256: str,
        _session_creation_token: str,
        _runtime_identity_sha256: str,
        _runtime_binding_epoch: str,
        _authorization_reference_sha256: str,
        _construction_token: object | None = None,
    ) -> None:
        if _construction_token is not _OWNED_CONSTRUCTION_TOKEN:
            raise TypeError("fair stochastic sessions require an authorized descriptor")
        self._owner = _owner
        self._owner_token = object()
        self._simulation_id = _simulation_id
        self._session_id = _session_id
        self._lineage_id = _lineage_id
        self._sampling_mode = _sampling_mode
        self._qualification_evidence_sha256 = _qualification_evidence_sha256
        self._session_creation_token = _session_creation_token
        self._runtime_identity_sha256 = _runtime_identity_sha256
        self._runtime_binding_epoch = _runtime_binding_epoch
        self._authorization_reference_sha256 = _authorization_reference_sha256
        self._active: dict[str, StochasticContinuation] = {}
        self._released = False

    @property
    def schema(self) -> str:
        return FAIR_STOCHASTIC_SESSION_SCHEMA

    @property
    def sampling_mode(self) -> StochasticSamplingMode:
        return self._sampling_mode

    @property
    def competitive_eligible(self) -> bool:
        return self._sampling_mode == SEALED_COMPETITIVE

    @property
    def released(self) -> bool:
        return self._released

    def observe(self, continuation: StochasticContinuation) -> AgentObservation:
        owned = self._require_continuation(continuation)
        request = self._continuation_request(owned)
        return self._owner._observe_stochastic_continuation(
            request,
            lambda response: self._parse_continuation_observation_response(
                response, owned
            ),
        )

    def _parse_continuation_observation_response(
        self, value: Any, continuation: StochasticContinuation
    ) -> AgentObservation:
        raw = _mapping(value, "continuation observation response")
        _validate_wire_bounds(
            raw, "continuation observation response", MAX_FAIR_RESPONSE_BYTES
        )
        _exact_keys(
            raw,
            {
                "schema",
                "simulation_id",
                "session_id",
                "continuation_id",
                "runtime_identity_sha256",
                "runtime_binding_epoch",
                "observation",
            },
            "continuation observation response",
        )
        _expect_schema(
            raw["schema"],
            STOCHASTIC_CONTINUATION_OBSERVATION_SCHEMA,
            "continuation observation response",
        )
        self._verify_response_identity(raw, continuation)
        return owned_agent_observation(
            _mapping(raw["observation"], "continuation observation")
        )

    def legal_actions(self, continuation: StochasticContinuation) -> LegalActionSet:
        owned = self._require_continuation(continuation)
        request = self._continuation_request(owned)
        return self._owner._legal_actions_stochastic_continuation(
            request,
            lambda response: self._parse_continuation_legal_actions_response(
                response, owned
            ),
        )

    def _parse_continuation_legal_actions_response(
        self, value: Any, continuation: StochasticContinuation
    ) -> LegalActionSet:
        raw = _mapping(value, "continuation legal-actions response")
        _validate_wire_bounds(
            raw, "continuation legal-actions response", MAX_FAIR_RESPONSE_BYTES
        )
        _exact_keys(
            raw,
            {
                "schema",
                "simulation_id",
                "session_id",
                "continuation_id",
                "runtime_identity_sha256",
                "runtime_binding_epoch",
                "legal_actions",
            },
            "continuation legal-actions response",
        )
        _expect_schema(
            raw["schema"],
            STOCHASTIC_CONTINUATION_LEGAL_ACTIONS_SCHEMA,
            "continuation legal-actions response",
        )
        self._verify_response_identity(raw, continuation)
        return _parse_legal_action_set(raw["legal_actions"])

    def fair_branch(
        self,
        actions: Sequence[Mapping[str, Any]],
        *,
        samples_per_action: int = 1,
        sample_set_id: str | None = None,
    ) -> OwnedFairStochasticBranch:
        """Sample actions from the single root copied when this session opened."""

        return self._fair_branch(
            None,
            actions,
            samples_per_action=samples_per_action,
            sample_set_id=sample_set_id,
        )

    def _fair_branch_from_continuation(
        self,
        source: StochasticContinuation,
        actions: Sequence[Mapping[str, Any]],
        *,
        samples_per_action: int = 1,
        sample_set_id: str | None = None,
    ) -> OwnedFairStochasticBranch:
        return self._fair_branch(
            source,
            actions,
            samples_per_action=samples_per_action,
            sample_set_id=sample_set_id,
        )

    def _fair_branch(
        self,
        source: StochasticContinuation | None,
        actions: Sequence[Mapping[str, Any]],
        *,
        samples_per_action: int,
        sample_set_id: str | None,
    ) -> OwnedFairStochasticBranch:
        self._require_active()
        concrete_actions = _owned_actions(actions)
        _positive_int(samples_per_action, "samples_per_action")
        if samples_per_action > MAX_FAIR_SAMPLES_PER_ACTION:
            raise ValueError("samples_per_action exceeds the contract limit")
        if len(concrete_actions) * samples_per_action > MAX_FAIR_OUTCOMES_PER_CALL:
            raise ValueError("requested outcomes exceed the contract limit")

        if source is None:
            source_wire = {"kind": "session_root"}
            parent_id: str | None = None
            expected_depth = 1
        else:
            continuation = self._require_continuation(source)
            if continuation.depth >= MAX_FAIR_CONTINUATION_DEPTH:
                raise ValueError("source continuation is at the depth limit")
            source_wire = {
                "kind": "continuation",
                "continuation_id": continuation._continuation_id,
            }
            parent_id = continuation._continuation_id
            expected_depth = continuation.depth + 1

        request_id = uuid.uuid4().hex
        request_creation_token = new_fair_stochastic_request_creation_token()
        if sample_set_id is None:
            sample_set_id = new_fair_stochastic_sample_set_id()
        else:
            sample_set_id = _caller_owned_identifier(
                sample_set_id,
                prefix=FAIR_STOCHASTIC_SAMPLE_SET_ID_PREFIX,
                path="fair branch sample_set_id",
                token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
            )
        request = {
            "schema": FAIR_STOCHASTIC_BRANCH_REQUEST_SCHEMA,
            "simulation_id": self._simulation_id,
            "session_id": self._session_id,
            "session_creation_token": self._session_creation_token,
            "request_id": request_id,
            "request_creation_token": request_creation_token,
            "sample_set_id": sample_set_id,
            "runtime_identity_sha256": self._runtime_identity_sha256,
            "runtime_binding_epoch": self._runtime_binding_epoch,
            "source": source_wire,
            "sampling_mode": self._sampling_mode,
            "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
            "samples_per_action": samples_per_action,
            "actions": deepcopy(list(concrete_actions)),
        }
        validate_fair_stochastic_branch_request(request)

        try:
            parsed = self._owner._fair_stochastic_branch(
                request,
                lambda response: self._parse_branch_response(
                    _mapping(response, "fair stochastic branch response"),
                    request_id=request_id,
                    actions=concrete_actions,
                    samples_per_action=samples_per_action,
                    parent_id=parent_id,
                    expected_depth=expected_depth,
                ),
            )
            # A terminal-only response owns no continuation that could later
            # carry the terminal acknowledgement. Compact its replay ledger only
            # after the complete response has validated; a lost commit ack is
            # idempotently retried against the bounded request tombstone.
            if parsed.released:
                self._commit_terminal_branch_request(
                    request_id, request_creation_token
                )
        except BaseException as primary:
            try:
                self._rollback_branch_request(request_id, request_creation_token)
            except BaseException as cleanup_cause:
                cleanup = StochasticCleanupError(
                    self,
                    cleanup_cause,
                    lambda: self._rollback_branch_request(
                        request_id, request_creation_token
                    ),
                )
                raise BaseExceptionGroup(
                    "stochastic branch failed and request rollback failed",
                    [primary, cleanup],
                )
            raise
        return parsed

    def release(self) -> bool:
        """Release the session and all continuations; failure remains retryable."""

        if self._released:
            return False
        request_id = uuid.uuid4().hex
        request = {
            "schema": FAIR_STOCHASTIC_SESSION_RELEASE_REQUEST_SCHEMA,
            "simulation_id": self._simulation_id,
            "session_id": self._session_id,
            "session_creation_token": self._session_creation_token,
            "request_id": request_id,
            "runtime_identity_sha256": self._runtime_identity_sha256,
            "runtime_binding_epoch": self._runtime_binding_epoch,
        }
        validate_fair_stochastic_session_release_request(request)
        try:
            self._owner._release_fair_stochastic_session(
                request,
                lambda response: validate_fair_stochastic_session_release(
                    response,
                    simulation_id=self._simulation_id,
                    session_id=self._session_id,
                    request_id=request_id,
                    runtime_identity_sha256=self._runtime_identity_sha256,
                    runtime_binding_epoch=self._runtime_binding_epoch,
                    minimum_active_continuations=len(self._active),
                ),
            )
        except BaseException as cause:
            raise StochasticCleanupError(self, cause, self.release) from cause
        for continuation in self._active.values():
            continuation._mark_released()
        self._active.clear()
        self._owner._commit_fair_stochastic_session_release(self._session_id)
        self._released = True
        return True

    def __enter__(self) -> "FairStochasticSession":
        self._require_active()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        return _release_on_exit(self, exc)

    def __repr__(self) -> str:
        status = "released" if self._released else "active"
        return (
            "FairStochasticSession("
            f"schema={FAIR_STOCHASTIC_SESSION_SCHEMA!r}, "
            f"sampling_mode={self._sampling_mode!r}, status={status!r})"
        )

    def _require_active(self) -> None:
        if self._released:
            raise RuntimeError("fair stochastic session has been released")

    def _require_continuation(
        self, continuation: StochasticContinuation
    ) -> StochasticContinuation:
        self._require_active()
        if not isinstance(continuation, StochasticContinuation):
            raise TypeError("continuation must be a StochasticContinuation")
        if (
            continuation._session is not self
            or continuation._owner_token is not self._owner_token
        ):
            raise ValueError("continuation belongs to a different stochastic session")
        if continuation.released:
            raise RuntimeError("stochastic continuation has been released")
        if self._active.get(continuation._continuation_id) is not continuation:
            raise RuntimeError("stochastic continuation is not owned by its session")
        return continuation

    def _continuation_request(
        self, continuation: StochasticContinuation
    ) -> dict[str, Any]:
        request = {
            "schema": STOCHASTIC_CONTINUATION_REFERENCE_REQUEST_SCHEMA,
            "simulation_id": self._simulation_id,
            "session_id": self._session_id,
            "session_creation_token": self._session_creation_token,
            "runtime_identity_sha256": self._runtime_identity_sha256,
            "runtime_binding_epoch": self._runtime_binding_epoch,
            "continuation_id": continuation._continuation_id,
        }
        validate_stochastic_continuation_reference_request(request)
        return request

    def _verify_response_identity(
        self, raw: Mapping[str, Any], continuation: StochasticContinuation
    ) -> None:
        if raw["simulation_id"] != self._simulation_id:
            raise ValueError("continuation response simulation ownership mismatch")
        if raw["session_id"] != self._session_id:
            raise ValueError("continuation response session ownership mismatch")
        if raw["continuation_id"] != continuation._continuation_id:
            raise ValueError("continuation response lineage mismatch")
        if raw["runtime_identity_sha256"] != self._runtime_identity_sha256:
            raise ValueError("continuation response exact-runtime mismatch")
        if raw["runtime_binding_epoch"] != self._runtime_binding_epoch:
            raise ValueError("continuation response runtime epoch changed")

    def _verify_session_response(
        self, raw: Mapping[str, Any], request_id: str
    ) -> None:
        if raw["simulation_id"] != self._simulation_id:
            raise ValueError("stochastic response simulation ownership mismatch")
        if raw["session_id"] != self._session_id:
            raise ValueError("stochastic response session ownership mismatch")
        if raw["request_id"] != request_id:
            raise ValueError("stochastic response request mismatch")
        if raw["runtime_identity_sha256"] != self._runtime_identity_sha256:
            raise ValueError("stochastic response exact-runtime mismatch")
        if raw["runtime_binding_epoch"] != self._runtime_binding_epoch:
            raise ValueError("stochastic response runtime epoch changed")

    def _parse_branch_response(
        self,
        raw: Mapping[str, Any],
        *,
        request_id: str,
        actions: tuple[dict[str, Any], ...],
        samples_per_action: int,
        parent_id: str | None,
        expected_depth: int,
    ) -> OwnedFairStochasticBranch:
        _validate_wire_bounds(
            raw, "fair stochastic branch response", MAX_FAIR_RESPONSE_BYTES
        )
        _exact_keys(
            raw,
            {
                "schema",
                "simulation_id",
                "session_id",
                "request_id",
                "runtime_identity_sha256",
                "runtime_binding_epoch",
                "sampling_mode",
                "mechanism",
                "live_hidden_rng_independent",
                "external_authorization_bound",
                "authorization_reference_sha256",
                "samples_per_action",
                "active_continuations_in_session",
                "active_continuations_in_simulation",
                "branches",
            },
            "fair stochastic branch response",
        )
        _expect_schema(
            raw["schema"],
            FAIR_STOCHASTIC_BRANCH_SCHEMA,
            "fair stochastic branch response",
        )
        self._verify_session_response(raw, request_id)
        if raw["runtime_identity_sha256"] != self._runtime_identity_sha256:
            raise ValueError("stochastic response exact-runtime mismatch")
        if raw["runtime_binding_epoch"] != self._runtime_binding_epoch:
            raise ValueError("stochastic response runtime epoch changed")
        if raw["sampling_mode"] != self._sampling_mode:
            raise ValueError("stochastic response sampling mode mismatch")
        if raw["mechanism"] != INDEPENDENT_CONTINUATION_SAMPLES:
            raise ValueError("stochastic response mechanism is unsupported")
        if raw["live_hidden_rng_independent"] is not True:
            raise ValueError("stochastic response used the live hidden RNG future")
        if raw["external_authorization_bound"] is not True:
            raise ValueError("stochastic response is not operator-authorization-bound")
        if raw["authorization_reference_sha256"] != (
            self._authorization_reference_sha256
        ):
            raise ValueError("stochastic response authorization binding mismatch")
        expected_competitive = self._sampling_mode == SEALED_COMPETITIVE
        _positive_int(raw["samples_per_action"], "stochastic response samples_per_action")
        if raw["samples_per_action"] != samples_per_action:
            raise ValueError("stochastic response sample count mismatch")
        _nonnegative_int(
            raw["active_continuations_in_session"],
            "stochastic response active_continuations_in_session",
        )
        _nonnegative_int(
            raw["active_continuations_in_simulation"],
            "stochastic response active_continuations_in_simulation",
        )

        branch_values = _sequence(raw["branches"], "stochastic response branches")
        if len(branch_values) != len(actions):
            raise ValueError("stochastic response branch count mismatch")

        parsed_branches: list[FairStochasticActionOutcomes] = []
        parsed_descriptors: list[list[dict[str, Any] | None]] = []
        seen_ids: set[str] = set()
        new_active_count = 0
        for action_index, (expected_action, branch_value) in enumerate(
            zip(actions, branch_values, strict=True)
        ):
            branch = _mapping(
                branch_value, f"stochastic response branches[{action_index}]"
            )
            _exact_keys(
                branch,
                {"action", "outcomes"},
                f"stochastic response branches[{action_index}]",
            )
            action = _owned_action(
                branch["action"],
                f"stochastic response branches[{action_index}].action",
            )
            if action != expected_action:
                raise ValueError("stochastic response action ordering mismatch")
            outcome_values = _sequence(
                branch["outcomes"],
                f"stochastic response branches[{action_index}].outcomes",
            )
            if len(outcome_values) != samples_per_action:
                raise ValueError("stochastic response outcome count mismatch")

            public_outcomes: list[FairStochasticOutcome] = []
            descriptors: list[dict[str, Any] | None] = []
            for sample_index, outcome_value in enumerate(outcome_values):
                path = (
                    f"stochastic response branches[{action_index}]"
                    f".outcomes[{sample_index}]"
                )
                outcome = _mapping(outcome_value, path)
                # Probability is intentionally not an allowed key for independent
                # samples.  Unknown-key rejection makes this fail closed.
                _exact_keys(outcome, {"transition", "continuation"}, path)
                transition = _parse_sanitized_transition(
                    outcome["transition"], f"{path}.transition"
                )
                if not transition.accepted:
                    raise ValueError("production stochastic transitions must be accepted")
                terminal = transition.terminated or transition.truncated
                descriptor_value = outcome["continuation"]
                if terminal:
                    if descriptor_value is not None:
                        raise ValueError("terminal stochastic outcome owns a continuation")
                    descriptor = None
                else:
                    descriptor = self._parse_continuation_descriptor(
                        descriptor_value,
                        path=f"{path}.continuation",
                        parent_id=parent_id,
                        depth=expected_depth,
                        action_index=action_index,
                        sample_index=sample_index,
                    )
                    continuation_id = descriptor["continuation_id"]
                    if continuation_id in seen_ids or continuation_id in self._active:
                        raise ValueError("duplicate stochastic continuation identity")
                    seen_ids.add(continuation_id)
                    new_active_count += 1
                public_outcomes.append(FairStochasticOutcome(transition))
                descriptors.append(descriptor)
            parsed_branches.append(
                FairStochasticActionOutcomes(
                    action=action,
                    outcomes=tuple(public_outcomes),
                )
            )
            parsed_descriptors.append(descriptors)

        if (
            len(self._active) + new_active_count
            > MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SESSION
        ):
            raise ValueError("stochastic session active-continuation limit exceeded")
        expected_session_active = len(self._active) + new_active_count
        if raw["active_continuations_in_session"] != expected_session_active:
            raise ValueError("stochastic response session active-count mismatch")
        if (
            raw["active_continuations_in_simulation"]
            < raw["active_continuations_in_session"]
            or raw["active_continuations_in_simulation"]
            > MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SIMULATION
        ):
            raise ValueError("stochastic response simulation active limit exceeded")

        result = FairStochasticBranchResult(
            mechanism=INDEPENDENT_CONTINUATION_SAMPLES,
            branches=tuple(parsed_branches),
            live_hidden_rng_independent=True,
            real_game_qualified=True,
            sampling_mode=self._sampling_mode,
            competitive_eligible=expected_competitive,
        )

        continuation_rows: list[tuple[StochasticContinuation | None, ...]] = []
        unpublished: list[StochasticContinuation] = []
        for descriptors in parsed_descriptors:
            row: list[StochasticContinuation | None] = []
            for descriptor in descriptors:
                if descriptor is None:
                    row.append(None)
                    continue
                continuation = StochasticContinuation(
                    _session=self,
                    _owner_token=self._owner_token,
                    _continuation_id=descriptor["continuation_id"],
                    _request_id=request_id,
                    _depth=descriptor["depth"],
                )
                unpublished.append(continuation)
                row.append(continuation)
            continuation_rows.append(tuple(row))
        owned_branch = OwnedFairStochasticBranch(
            _session=self,
            result=result,
            continuations=tuple(continuation_rows),
            _construction_token=_OWNED_CONSTRUCTION_TOKEN,
        )
        # Python ownership is published only after every transition, descriptor,
        # continuation and aggregate branch object has been constructed.  If even
        # one dict insertion fails, the outer request rollback removes any partial
        # entries by their request_id before the exception escapes.
        for continuation in unpublished:
            self._active[continuation._continuation_id] = continuation
        return owned_branch

    def _validate_unpublished_continuation(
        self, continuation: StochasticContinuation
    ) -> None:
        if not isinstance(continuation, StochasticContinuation):
            raise TypeError("continuation must be a StochasticContinuation")
        if (
            continuation._session is not self
            or continuation._owner_token is not self._owner_token
        ):
            raise ValueError("continuation belongs to a different stochastic session")
        if continuation.released:
            raise RuntimeError("stochastic continuation has been released")
        if continuation._continuation_id in self._active:
            raise ValueError("stochastic continuation identity is already active")

    def _parse_continuation_descriptor(
        self,
        value: Any,
        *,
        path: str,
        parent_id: str | None,
        depth: int,
        action_index: int,
        sample_index: int,
    ) -> dict[str, Any]:
        descriptor = _mapping(value, path)
        _exact_keys(
            descriptor,
            {
                "schema",
                "simulation_id",
                "session_id",
                "lineage_id",
                "continuation_id",
                "parent_continuation_id",
                "depth",
                "action_index",
                "sample_index",
                "opaque",
                "policy_visible",
            },
            path,
        )
        _expect_schema(descriptor["schema"], STOCHASTIC_CONTINUATION_SCHEMA, path)
        if descriptor["simulation_id"] != self._simulation_id:
            raise ValueError("continuation simulation ownership mismatch")
        if descriptor["session_id"] != self._session_id:
            raise ValueError("continuation session ownership mismatch")
        if descriptor["lineage_id"] != self._lineage_id:
            raise ValueError("continuation lineage mismatch")
        _identifier(descriptor["continuation_id"], f"{path}.continuation_id")
        if descriptor["parent_continuation_id"] != parent_id:
            raise ValueError("continuation parent lineage mismatch")
        _nonnegative_int(descriptor["depth"], f"{path}.depth")
        if descriptor["depth"] != depth:
            raise ValueError("continuation depth mismatch")
        _nonnegative_int(descriptor["action_index"], f"{path}.action_index")
        if descriptor["action_index"] != action_index:
            raise ValueError("continuation action index mismatch")
        _nonnegative_int(descriptor["sample_index"], f"{path}.sample_index")
        if descriptor["sample_index"] != sample_index:
            raise ValueError("continuation sample index mismatch")
        if descriptor["opaque"] is not True or descriptor["policy_visible"] is not False:
            raise ValueError("continuation must be opaque and controller-only")
        return dict(descriptor)

    def _commit_terminal_branch_request(
        self, request_id: str, request_creation_token: str
    ) -> None:
        """Acknowledge a validated request after its last child is terminal.

        One immediate identical retry covers the normal lost-ack case: whether
        the first call arrived or not, the active ledger or its capability-bound
        tombstone produces the same terminal acknowledgement. Persistent failure
        escapes to the outer request-scoped rollback path.
        """

        try:
            self._commit_terminal_branch_request_once(
                request_id, request_creation_token
            )
        except Exception:
            self._commit_terminal_branch_request_once(
                request_id, request_creation_token
            )

    def _commit_terminal_branch_request_once(
        self, request_id: str, request_creation_token: str
    ) -> None:

        request = {
            "schema": FAIR_STOCHASTIC_BRANCH_COMMIT_REQUEST_SCHEMA,
            "simulation_id": self._simulation_id,
            "session_id": self._session_id,
            "session_creation_token": self._session_creation_token,
            "request_id": request_id,
            "request_creation_token": request_creation_token,
            "runtime_identity_sha256": self._runtime_identity_sha256,
            "runtime_binding_epoch": self._runtime_binding_epoch,
        }
        validate_fair_stochastic_branch_commit_request(request)
        self._owner._commit_fair_stochastic_branch(
            request,
            lambda response: self._parse_branch_commit_response(
                response, request_id
            ),
        )

    def _parse_branch_commit_response(self, value: Any, request_id: str) -> None:
        raw = _mapping(value, "fair stochastic branch commit response")
        _validate_wire_bounds(
            raw, "fair stochastic branch commit response", MAX_FAIR_RESPONSE_BYTES
        )
        _exact_keys(
            raw,
            {
                "schema",
                "simulation_id",
                "session_id",
                "request_id",
                "runtime_identity_sha256",
                "runtime_binding_epoch",
                "committed",
                "already_absent",
            },
            "fair stochastic branch commit response",
        )
        _expect_schema(
            raw["schema"],
            FAIR_STOCHASTIC_BRANCH_COMMIT_SCHEMA,
            "fair stochastic branch commit response",
        )
        self._verify_session_response(raw, request_id)
        if raw["committed"] is not True:
            raise ValueError("fair stochastic branch commit was not acknowledged")
        if type(raw["already_absent"]) is not bool:
            raise TypeError("fair stochastic branch commit already_absent must be boolean")

    def _rollback_branch_request(
        self, request_id: str, request_creation_token: str
    ) -> None:
        """Idempotently release every server resource published by one request."""

        request = {
            "schema": FAIR_STOCHASTIC_BRANCH_ROLLBACK_REQUEST_SCHEMA,
            "simulation_id": self._simulation_id,
            "session_id": self._session_id,
            "session_creation_token": self._session_creation_token,
            "request_id": request_id,
            "request_creation_token": request_creation_token,
            "runtime_identity_sha256": self._runtime_identity_sha256,
            "runtime_binding_epoch": self._runtime_binding_epoch,
        }
        validate_fair_stochastic_branch_rollback_request(request)
        self._owner._rollback_fair_stochastic_branch(
            request,
            lambda response: self._parse_branch_rollback_response(
                response, request_id
            ),
        )

        # The server acknowledgement is fully validated before local handles are
        # invalidated. A failed/malformed cleanup therefore remains retryable.
        for continuation_id, continuation in tuple(self._active.items()):
            if continuation._request_id == request_id:
                continuation._mark_released()
                self._active.pop(continuation_id, None)

    def _parse_branch_rollback_response(self, value: Any, request_id: str) -> None:
        raw = _mapping(value, "fair stochastic branch rollback response")
        _validate_wire_bounds(
            raw, "fair stochastic branch rollback response", MAX_FAIR_RESPONSE_BYTES
        )
        _exact_keys(
            raw,
            {
                "schema",
                "simulation_id",
                "session_id",
                "request_id",
                "runtime_identity_sha256",
                "runtime_binding_epoch",
                "rolled_back",
                "released_continuation_count",
                "already_absent",
            },
            "fair stochastic branch rollback response",
        )
        _expect_schema(
            raw["schema"],
            FAIR_STOCHASTIC_BRANCH_ROLLBACK_SCHEMA,
            "fair stochastic branch rollback response",
        )
        self._verify_session_response(raw, request_id)
        if raw["rolled_back"] is not True:
            raise ValueError("fair stochastic branch rollback was not acknowledged")
        _nonnegative_int(
            raw["released_continuation_count"],
            "branch rollback released_continuation_count",
        )
        if type(raw["already_absent"]) is not bool:
            raise TypeError("branch rollback already_absent must be a boolean")

    def _release_handles(
        self, continuations: Sequence[StochasticContinuation]
    ) -> None:
        self._require_active()
        owned = tuple(self._require_continuation(value) for value in continuations)
        for start in range(0, len(owned), MAX_FAIR_RELEASE_BATCH):
            batch = owned[start : start + MAX_FAIR_RELEASE_BATCH]
            self._release_ids(
                tuple(continuation._continuation_id for continuation in batch)
            )
            for continuation in batch:
                continuation._mark_released()
                self._active.pop(continuation._continuation_id, None)

    def _release_ids(self, continuation_ids: Sequence[str]) -> None:
        ids = tuple(continuation_ids)
        if not ids:
            return
        if len(ids) > MAX_FAIR_RELEASE_BATCH:
            for start in range(0, len(ids), MAX_FAIR_RELEASE_BATCH):
                self._release_ids(ids[start : start + MAX_FAIR_RELEASE_BATCH])
            return
        if len(set(ids)) != len(ids):
            raise ValueError("continuation cleanup contains duplicate identities")
        for continuation_id in ids:
            _identifier(continuation_id, "continuation cleanup id")
        request_id = uuid.uuid4().hex
        request = {
            "schema": STOCHASTIC_CONTINUATION_RELEASE_REQUEST_SCHEMA,
            "simulation_id": self._simulation_id,
            "session_id": self._session_id,
            "session_creation_token": self._session_creation_token,
            "request_id": request_id,
            "runtime_identity_sha256": self._runtime_identity_sha256,
            "runtime_binding_epoch": self._runtime_binding_epoch,
            "continuation_ids": list(ids),
        }
        self._owner._release_stochastic_continuations(
            request,
            lambda response: self._parse_continuation_release_response(
                response,
                request_id=request_id,
                expected_count=len(ids),
            ),
        )

    def _parse_continuation_release_response(
        self, value: Any, *, request_id: str, expected_count: int
    ) -> None:
        raw = _mapping(value, "stochastic continuation release response")
        _validate_wire_bounds(
            raw,
            "stochastic continuation release response",
            MAX_FAIR_RESPONSE_BYTES,
        )
        _exact_keys(
            raw,
            {
                "schema",
                "simulation_id",
                "session_id",
                "request_id",
                "runtime_identity_sha256",
                "runtime_binding_epoch",
                "released",
                "released_count",
                "already_absent_count",
            },
            "stochastic continuation release response",
        )
        _expect_schema(
            raw["schema"],
            STOCHASTIC_CONTINUATION_RELEASE_SCHEMA,
            "stochastic continuation release response",
        )
        self._verify_session_response(raw, request_id)
        if raw["released"] is not True:
            raise ValueError("stochastic continuation release was not acknowledged")
        _nonnegative_int(raw["released_count"], "released_count")
        _nonnegative_int(raw["already_absent_count"], "already_absent_count")
        if raw["released_count"] + raw["already_absent_count"] != expected_count:
            raise ValueError("stochastic continuation release count mismatch")


def owned_fair_stochastic_session(
    owner: FairStochasticOwner,
    descriptor: Mapping[str, Any],
    *,
    authorization: FairStochasticQualificationAuthorization,
    preflight: FairStochasticRuntimePreflight,
    session_creation_token: str,
    _controller_seed_was_consumed: bool = False,
) -> FairStochasticSession:
    """Validate an already-open transport descriptor and take Python ownership.

    The raw controller seed is never accepted here. The privileged open transport
    consumes and wipes it first, then supplies only the boolean
    ``_controller_seed_was_consumed`` attestation for the explicitly
    noncompetitive reproducible mode.
    """

    raw = _mapping(descriptor, "fair stochastic session descriptor")
    _validate_wire_bounds(
        raw, "fair stochastic session descriptor", MAX_FAIR_RESPONSE_BYTES
    )
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "session_id",
            "lineage_id",
            "session_index",
            "sampling_mode",
            "mechanism",
            "live_hidden_rng_independent",
            "external_authorization_bound",
            "authorization_reference_sha256",
            "runtime_identity_sha256",
            "runtime_binding_epoch",
            "preflight_id",
            "root_state_binding_sha256",
            "runtime",
            "root_state_copied",
            "root_key_semantics",
            "opaque",
            "policy_visible",
            "limits",
        },
        "fair stochastic session descriptor",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_SESSION_SCHEMA,
        "fair stochastic session descriptor",
    )
    simulation_id = _identifier(raw["simulation_id"], "session simulation_id")
    owner_simulation_id = owner._stochastic_simulation_id
    if owner_simulation_id != simulation_id:
        raise ValueError("stochastic session belongs to a different simulation owner")
    session_id = _caller_owned_identifier(
        raw["session_id"],
        prefix=FAIR_STOCHASTIC_SESSION_ID_PREFIX,
        path="session session_id",
    )
    session_creation_token = _caller_owned_identifier(
        session_creation_token,
        prefix=FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX,
        path="session creation token",
        token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
    )
    lineage_id = _identifier(raw["lineage_id"], "session lineage_id")
    _nonnegative_int(raw["session_index"], "session session_index")
    if raw["session_index"] >= MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION:
        raise ValueError("stochastic session index exceeds the per-simulation limit")
    sampling_mode = raw["sampling_mode"]
    if not isinstance(sampling_mode, str) or sampling_mode not in {
        SEALED_COMPETITIVE,
        CONTROLLER_REPRODUCIBLE,
    }:
        raise ValueError("unsupported stochastic session sampling mode")
    if raw["mechanism"] != INDEPENDENT_CONTINUATION_SAMPLES:
        raise ValueError("unsupported stochastic session mechanism")
    if raw["live_hidden_rng_independent"] is not True:
        raise ValueError("a production session must ignore the live hidden RNG future")
    if raw["external_authorization_bound"] is not True:
        raise ValueError("session did not bind an external operator authorization")
    authorization_reference_sha256 = _sha256(
        raw["authorization_reference_sha256"],
        "session authorization reference digest",
    )
    runtime_identity_sha256 = _sha256(
        raw["runtime_identity_sha256"], "session runtime identity digest"
    )
    runtime_binding_epoch = _identifier(
        raw["runtime_binding_epoch"], "session runtime binding epoch"
    )
    runtime = fair_stochastic_runtime_identity(raw["runtime"])
    if not isinstance(preflight, FairStochasticRuntimePreflight):
        raise TypeError("session preflight has the wrong type")
    if not isinstance(authorization, FairStochasticQualificationAuthorization):
        raise TypeError("session authorization has the wrong type")
    if raw["preflight_id"] != preflight.preflight_id:
        raise ValueError("session descriptor preflight identity mismatch")
    if raw["root_state_binding_sha256"] != preflight.root_state_binding_sha256:
        raise ValueError("session descriptor root-state binding mismatch")
    if runtime != preflight.runtime:
        raise ValueError("session descriptor runtime changed after preflight")
    if runtime_identity_sha256 != preflight.runtime_identity_sha256:
        raise ValueError("session descriptor runtime digest changed after preflight")
    if runtime_binding_epoch != preflight.runtime_binding_epoch:
        raise ValueError("session descriptor runtime epoch changed after preflight")
    if authorization.runtime != preflight.runtime:
        raise ValueError("session authorization targets a different exact runtime")
    if authorization.sampling_mode != sampling_mode:
        raise ValueError("session authorization sampling mode mismatch")
    expected_authorization_digest = (
        canonical_fair_stochastic_authorization_reference_sha256(authorization)
    )
    if authorization_reference_sha256 != expected_authorization_digest:
        raise ValueError("session descriptor authorization binding mismatch")
    qualification_digest = authorization.qualification_evidence_sha256
    if raw["root_state_copied"] is not True:
        raise ValueError("stochastic session must own a copied root state")
    if raw["root_key_semantics"] != "session_lineage":
        raise ValueError("stochastic session root key must use only its lineage")
    if raw["opaque"] is not True or raw["policy_visible"] is not False:
        raise ValueError("stochastic session must be opaque and controller-only")
    limits = _mapping(raw["limits"], "fair stochastic session limits")
    _exact_keys(limits, set(_SESSION_LIMITS), "fair stochastic session limits")
    for name, value in limits.items():
        if name == "checkpoint_byte_accounting":
            if value != FAIR_CHECKPOINT_BYTE_ACCOUNTING:
                raise ValueError(
                    "stochastic checkpoint accounting disagrees with the /1 contract"
                )
        else:
            _positive_int(value, f"fair stochastic session limits.{name}")
    if dict(limits) != _SESSION_LIMITS:
        raise ValueError("stochastic session limits disagree with the /1 contract")

    if sampling_mode == SEALED_COMPETITIVE:
        if _controller_seed_was_consumed is not False:
            raise ValueError("sealed_competitive forbids a controller seed")
    else:
        if _controller_seed_was_consumed is not True:
            raise ValueError(
                "controller_reproducible requires a consumed private-open seed"
            )

    return FairStochasticSession(
        _owner=owner,
        _simulation_id=simulation_id,
        _session_id=session_id,
        _lineage_id=lineage_id,
        _sampling_mode=sampling_mode,
        _qualification_evidence_sha256=qualification_digest,
        _session_creation_token=session_creation_token,
        _runtime_identity_sha256=runtime_identity_sha256,
        _runtime_binding_epoch=runtime_binding_epoch,
        _authorization_reference_sha256=authorization_reference_sha256,
        _construction_token=_OWNED_CONSTRUCTION_TOKEN,
    )


def validate_fair_stochastic_probe(
    value: Mapping[str, Any],
) -> FairStochasticProbeResult:
    """Parse the closed qualification-only probe schema.

    The returned type has no conversion to :class:`FairStochasticBranchResult`, no
    continuation handles, and fixed false production/competitive claims.
    """

    raw = _mapping(value, "fair stochastic probe")
    _validate_wire_bounds(raw, "fair stochastic probe", MAX_FAIR_RESPONSE_BYTES)
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "probe_id",
            "sampling_mode",
            "mechanism",
            "qualification_only",
            "competitive_usable",
            "real_game_qualified",
            "complete",
            "failure_code",
            "samples_per_action",
            "branches",
            "diagnostics",
        },
        "fair stochastic probe",
    )
    _expect_schema(raw["schema"], FAIR_STOCHASTIC_PROBE_SCHEMA, "fair stochastic probe")
    if raw["sampling_mode"] != CONTROLLER_REPRODUCIBLE:
        raise ValueError("qualification probes must be controller_reproducible")
    if raw["mechanism"] != INDEPENDENT_CONTINUATION_SAMPLES:
        raise ValueError("qualification probe mechanism is unsupported")
    if raw["qualification_only"] is not True:
        raise ValueError("probe must be explicitly qualification-only")
    if raw["competitive_usable"] is not False:
        raise ValueError("probe data cannot be competitive-usable")
    if raw["real_game_qualified"] is not False:
        raise ValueError("probe data cannot self-assert qualification")

    diagnostics_raw = _mapping(raw["diagnostics"], "probe diagnostics")
    _exact_keys(
        diagnostics_raw,
        {
            "source_unity_rng_unchanged",
            "source_instance_random_seed_ignored",
            "pre_deserialize_seed_scrubbing",
            "atomic_publication",
            "sentinel_manifest_complete",
            "sentinel_manifest_sha256",
            "observed_sentinel_rejections",
        },
        "probe diagnostics",
    )
    diagnostics = FairStochasticProbeDiagnostics(**dict(diagnostics_raw))

    branch_values = _sequence(raw["branches"], "probe branches")
    parsed_branches: list[FairStochasticProbeActionOutcomes] = []
    for action_index, branch_value in enumerate(branch_values):
        path = f"probe branches[{action_index}]"
        branch = _mapping(branch_value, path)
        _exact_keys(branch, {"action", "outcomes"}, path)
        outcome_values = _sequence(branch["outcomes"], f"{path}.outcomes")
        outcomes: list[FairStochasticProbeOutcome] = []
        for sample_index, outcome_value in enumerate(outcome_values):
            outcome_path = f"{path}.outcomes[{sample_index}]"
            outcome = _mapping(outcome_value, outcome_path)
            # Probes intentionally have no production continuation descriptor.
            _exact_keys(outcome, {"transition"}, outcome_path)
            outcomes.append(
                FairStochasticProbeOutcome(
                    _parse_sanitized_transition(
                        outcome["transition"], f"{outcome_path}.transition"
                    )
                )
            )
        parsed_branches.append(
            FairStochasticProbeActionOutcomes(
                action=_owned_action(branch["action"], f"{path}.action"),
                outcomes=tuple(outcomes),
            )
        )
    return FairStochasticProbeResult(
        simulation_id=raw["simulation_id"],
        probe_id=raw["probe_id"],
        complete=raw["complete"],
        failure_code=raw["failure_code"],
        samples_per_action=raw["samples_per_action"],
        branches=tuple(parsed_branches),
        diagnostics=diagnostics,
    )


def fair_stochastic_runtime_identity(value: Any) -> FairStochasticRuntimeIdentity:
    """Parse the closed exact-runtime identity embedded in a session descriptor."""

    raw = _mapping(value, "fair stochastic runtime identity")
    _exact_keys(
        raw,
        {
            "schema",
            "game_version",
            "unity_version",
            "runtime_platform",
            "content_profile",
            "bridge_name",
            "bridge_version",
            "adapter",
            "simulation_backend",
            "game_bound",
            "qualification_fixture",
            "real_game",
            "callsite_manifest_sha256",
            "bridge_binary_sha256",
            "bridge_module_mvid",
            "game_files_manifest_sha256",
            "mod_harmony_topology_sha256",
            "native_runtime_manifest_sha256",
            "content_addon_manifest_sha256",
            "prf_contract_schema",
            "prf_contract_sha256",
            "rng_control_profile",
            "rng_control_profile_sha256",
            "engine_state_schema",
            "engine_state_contract_sha256",
            "observation_schema",
            "observation_contract_sha256",
            "legal_action_schema",
            "legal_action_contract_sha256",
            "sanitized_transition_schema",
            "sanitized_transition_contract_sha256",
            "settling_profile",
            "settling_contract_sha256",
            "runtime_topology_sha256",
        },
        "fair stochastic runtime identity",
    )
    _expect_schema(
        raw["schema"], FAIR_STOCHASTIC_RUNTIME_SCHEMA, "fair stochastic runtime identity"
    )
    return FairStochasticRuntimeIdentity(
        game_version=raw["game_version"],
        unity_version=raw["unity_version"],
        runtime_platform=raw["runtime_platform"],
        content_profile=raw["content_profile"],
        bridge_name=raw["bridge_name"],
        bridge_version=raw["bridge_version"],
        adapter=raw["adapter"],
        simulation_backend=raw["simulation_backend"],
        game_bound=raw["game_bound"],
        qualification_fixture=raw["qualification_fixture"],
        real_game=raw["real_game"],
        callsite_manifest_sha256=raw["callsite_manifest_sha256"],
        bridge_binary_sha256=raw["bridge_binary_sha256"],
        bridge_module_mvid=raw["bridge_module_mvid"],
        game_files_manifest_sha256=raw["game_files_manifest_sha256"],
        mod_harmony_topology_sha256=raw["mod_harmony_topology_sha256"],
        native_runtime_manifest_sha256=raw["native_runtime_manifest_sha256"],
        content_addon_manifest_sha256=raw["content_addon_manifest_sha256"],
        prf_contract_schema=raw["prf_contract_schema"],
        prf_contract_sha256=raw["prf_contract_sha256"],
        rng_control_profile=raw["rng_control_profile"],
        rng_control_profile_sha256=raw["rng_control_profile_sha256"],
        engine_state_schema=raw["engine_state_schema"],
        engine_state_contract_sha256=raw["engine_state_contract_sha256"],
        observation_schema=raw["observation_schema"],
        observation_contract_sha256=raw["observation_contract_sha256"],
        legal_action_schema=raw["legal_action_schema"],
        legal_action_contract_sha256=raw["legal_action_contract_sha256"],
        sanitized_transition_schema=raw["sanitized_transition_schema"],
        sanitized_transition_contract_sha256=raw[
            "sanitized_transition_contract_sha256"
        ],
        settling_profile=raw["settling_profile"],
        settling_contract_sha256=raw["settling_contract_sha256"],
        runtime_topology_sha256=raw["runtime_topology_sha256"],
    )


def canonical_fair_stochastic_runtime_identity_sha256(
    runtime: FairStochasticRuntimeIdentity | Mapping[str, Any],
) -> str:
    """Digest the complete closed runtime identity with canonical JSON framing."""

    if isinstance(runtime, FairStochasticRuntimeIdentity):
        value = {
            name: getattr(runtime, name)
            for name in FairStochasticRuntimeIdentity.__dataclass_fields__
        }
    else:
        parsed = fair_stochastic_runtime_identity(runtime)
        value = {
            name: getattr(parsed, name)
            for name in FairStochasticRuntimeIdentity.__dataclass_fields__
        }
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def fair_stochastic_authorization_reference(
    authorization: FairStochasticQualificationAuthorization,
) -> dict[str, Any]:
    """Project a typed operator decision into the closed privileged open wire."""

    if not isinstance(authorization, FairStochasticQualificationAuthorization):
        raise TypeError("stochastic authorization has the wrong type")
    return {
        "schema": FAIR_STOCHASTIC_QUALIFICATION_AUTHORIZATION_REFERENCE_SCHEMA,
        "profile": authorization.profile,
        "authority": "external_operator_registry",
        "sampling_mode": authorization.sampling_mode,
        "runtime_identity_sha256": authorization.runtime_identity_sha256,
        "qualification_evidence_sha256": (
            authorization.qualification_evidence_sha256
        ),
        "operator_authorized": True,
        "bridge_operator_allowlist_required": True,
    }


def canonical_fair_stochastic_authorization_reference_sha256(
    value: FairStochasticQualificationAuthorization | Mapping[str, Any],
) -> str:
    """Return the canonical digest echoed by an operator-bound bridge session."""

    if isinstance(value, FairStochasticQualificationAuthorization):
        raw = fair_stochastic_authorization_reference(value)
    else:
        raw = dict(_validate_authorization_reference(value))
    encoded = json.dumps(
        raw,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_fair_stochastic_runtime_preflight_request(value: Any) -> None:
    """Validate the closed read-only preflight request."""

    raw = _mapping(value, "fair stochastic runtime preflight request")
    _validate_wire_bounds(
        raw, "fair stochastic runtime preflight request", MAX_FAIR_REQUEST_BYTES
    )
    _exact_keys(
        raw,
        {"schema", "simulation_id", "preflight_id", "root_state_id"},
        "fair stochastic runtime preflight request",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REQUEST_SCHEMA,
        "fair stochastic runtime preflight request",
    )
    _identifier(raw["simulation_id"], "preflight request simulation_id")
    _caller_owned_identifier(
        raw["preflight_id"],
        prefix=FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX,
        path="preflight request preflight_id",
    )
    _identifier(raw["root_state_id"], "preflight request root_state_id")


def validate_fair_stochastic_lifecycle_metrics(
    value: Any,
) -> FairStochasticLifecycleMetrics:
    """Parse the closed aggregate lifecycle/resource metric schema."""

    raw = _mapping(value, "fair stochastic lifecycle metrics")
    _validate_wire_bounds(
        raw, "fair stochastic lifecycle metrics", MAX_FAIR_RESPONSE_BYTES
    )
    names = {
        name for name in FairStochasticLifecycleMetrics.__dataclass_fields__
    }
    _exact_keys(raw, names, "fair stochastic lifecycle metrics")
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_LIFECYCLE_METRICS_SCHEMA,
        "fair stochastic lifecycle metrics",
    )
    values = dict(raw)
    values.pop("schema")
    return FairStochasticLifecycleMetrics(**values)


def validate_fair_stochastic_runtime_preflight(
    value: Any,
    *,
    simulation_id: str,
    preflight_id: str,
    root_state_id: str,
) -> FairStochasticRuntimePreflight:
    """Parse a raw bridge fingerprint without accepting a qualification claim."""

    raw = _mapping(value, "fair stochastic runtime preflight response")
    _validate_wire_bounds(
        raw, "fair stochastic runtime preflight response", MAX_FAIR_RESPONSE_BYTES
    )
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "preflight_id",
            "root_state_binding_sha256",
            "runtime_binding_epoch",
            "runtime",
            "runtime_identity_sha256",
            "production_backend_available",
            "qualification_claimed",
            "recheck_policy",
        },
        "fair stochastic runtime preflight response",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA,
        "fair stochastic runtime preflight response",
    )
    if raw["simulation_id"] != simulation_id:
        raise ValueError("stochastic preflight simulation ownership mismatch")
    if raw["preflight_id"] != preflight_id:
        raise ValueError("stochastic preflight caller identity mismatch")
    return FairStochasticRuntimePreflight(
        simulation_id=raw["simulation_id"],
        preflight_id=raw["preflight_id"],
        root_state_id=root_state_id,
        root_state_binding_sha256=raw["root_state_binding_sha256"],
        runtime_binding_epoch=raw["runtime_binding_epoch"],
        runtime=fair_stochastic_runtime_identity(raw["runtime"]),
        runtime_identity_sha256=raw["runtime_identity_sha256"],
        production_backend_available=raw["production_backend_available"],
        qualification_claimed=raw["qualification_claimed"],
        recheck_policy=raw["recheck_policy"],
    )


def fair_stochastic_preflight_reference(
    preflight: FairStochasticRuntimePreflight,
) -> dict[str, Any]:
    """Create the closed root/runtime/epoch binding sent to session open."""

    if not isinstance(preflight, FairStochasticRuntimePreflight):
        raise TypeError("stochastic preflight has the wrong type")
    return {
        "schema": FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REFERENCE_SCHEMA,
        "preflight_id": preflight.preflight_id,
        "root_state_binding_sha256": preflight.root_state_binding_sha256,
        "runtime_identity_sha256": preflight.runtime_identity_sha256,
        "runtime_binding_epoch": preflight.runtime_binding_epoch,
        "recheck_policy": preflight.recheck_policy,
    }


def validate_fair_stochastic_branch_request(value: Any) -> None:
    """Validate an ownership-safe branch request and its explicit PRF coordinate."""

    raw = _mapping(value, "fair stochastic branch request")
    _validate_wire_bounds(raw, "fair stochastic branch request", MAX_FAIR_REQUEST_BYTES)
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "session_id",
            "session_creation_token",
            "request_id",
            "request_creation_token",
            "sample_set_id",
            "runtime_identity_sha256",
            "runtime_binding_epoch",
            "source",
            "sampling_mode",
            "mechanism",
            "samples_per_action",
            "actions",
        },
        "fair stochastic branch request",
    )
    _expect_schema(
        raw["schema"], FAIR_STOCHASTIC_BRANCH_REQUEST_SCHEMA, "fair branch request"
    )
    _identifier(raw["simulation_id"], "fair branch simulation_id")
    _caller_owned_identifier(
        raw["session_id"],
        prefix=FAIR_STOCHASTIC_SESSION_ID_PREFIX,
        path="fair branch session_id",
    )
    _caller_owned_identifier(
        raw["session_creation_token"],
        prefix=FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX,
        path="fair branch session_creation_token",
        token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
    )
    _identifier(raw["request_id"], "fair branch request_id")
    _caller_owned_identifier(
        raw["request_creation_token"],
        prefix=FAIR_STOCHASTIC_REQUEST_CREATION_TOKEN_PREFIX,
        path="fair branch request_creation_token",
        token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
    )
    _caller_owned_identifier(
        raw["sample_set_id"],
        prefix=FAIR_STOCHASTIC_SAMPLE_SET_ID_PREFIX,
        path="fair branch sample_set_id",
        token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
    )
    _sha256(raw["runtime_identity_sha256"], "fair branch runtime identity")
    _identifier(raw["runtime_binding_epoch"], "fair branch runtime epoch")
    source = _mapping(raw["source"], "fair branch source")
    if source.get("kind") == "session_root":
        _exact_keys(source, {"kind"}, "fair branch session-root source")
    elif source.get("kind") == "continuation":
        _exact_keys(
            source,
            {"kind", "continuation_id"},
            "fair branch continuation source",
        )
        _identifier(
            source["continuation_id"], "fair branch source continuation_id"
        )
    else:
        raise ValueError("fair branch source kind is unsupported")
    _sampling_mode(raw["sampling_mode"], "fair branch sampling mode")
    if raw["mechanism"] != INDEPENDENT_CONTINUATION_SAMPLES:
        raise ValueError("fair branch mechanism is unsupported")
    samples = _positive_int(raw["samples_per_action"], "fair branch samples_per_action")
    if samples > MAX_FAIR_SAMPLES_PER_ACTION:
        raise ValueError("fair branch samples_per_action exceeds its limit")
    actions = _owned_actions(raw["actions"])
    if len(actions) * samples > MAX_FAIR_OUTCOMES_PER_CALL:
        raise ValueError("fair branch outcomes exceed their per-call limit")


def validate_fair_stochastic_branch_commit_request(value: Any) -> None:
    """Validate the terminal acknowledgement for one completed branch request."""

    _validate_fair_stochastic_terminal_request(
        value,
        schema=FAIR_STOCHASTIC_BRANCH_COMMIT_REQUEST_SCHEMA,
        operation="commit",
    )


def validate_fair_stochastic_branch_rollback_request(value: Any) -> None:
    """Validate exact request-capability rollback; mismatches must release nothing."""

    _validate_fair_stochastic_terminal_request(
        value,
        schema=FAIR_STOCHASTIC_BRANCH_ROLLBACK_REQUEST_SCHEMA,
        operation="rollback",
    )


def _validate_fair_stochastic_terminal_request(
    value: Any, *, schema: str, operation: str
) -> None:
    path = f"fair stochastic branch {operation} request"

    raw = _mapping(value, path)
    _validate_wire_bounds(raw, path, MAX_FAIR_REQUEST_BYTES)
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "session_id",
            "session_creation_token",
            "request_id",
            "request_creation_token",
            "runtime_identity_sha256",
            "runtime_binding_epoch",
        },
        path,
    )
    _expect_schema(
        raw["schema"],
        schema,
        path,
    )
    _identifier(raw["simulation_id"], f"branch {operation} simulation_id")
    _caller_owned_identifier(
        raw["session_id"],
        prefix=FAIR_STOCHASTIC_SESSION_ID_PREFIX,
        path=f"branch {operation} session_id",
    )
    _caller_owned_identifier(
        raw["session_creation_token"],
        prefix=FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX,
        path=f"branch {operation} session_creation_token",
        token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
    )
    _identifier(raw["request_id"], f"branch {operation} request_id")
    _caller_owned_identifier(
        raw["request_creation_token"],
        prefix=FAIR_STOCHASTIC_REQUEST_CREATION_TOKEN_PREFIX,
        path=f"branch {operation} request_creation_token",
        token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
    )
    _sha256(
        raw["runtime_identity_sha256"], f"branch {operation} runtime identity"
    )
    _identifier(
        raw["runtime_binding_epoch"], f"branch {operation} runtime epoch"
    )


def validate_stochastic_continuation_reference_request(value: Any) -> None:
    """Validate the request-only continuation reference (not a descriptor)."""

    raw = _mapping(value, "stochastic continuation reference request")
    _validate_wire_bounds(
        raw, "stochastic continuation reference request", MAX_FAIR_REQUEST_BYTES
    )
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "session_id",
            "session_creation_token",
            "runtime_identity_sha256",
            "runtime_binding_epoch",
            "continuation_id",
        },
        "stochastic continuation reference request",
    )
    _expect_schema(
        raw["schema"],
        STOCHASTIC_CONTINUATION_REFERENCE_REQUEST_SCHEMA,
        "stochastic continuation reference request",
    )
    _identifier(raw["simulation_id"], "continuation reference simulation_id")
    _caller_owned_identifier(
        raw["session_id"],
        prefix=FAIR_STOCHASTIC_SESSION_ID_PREFIX,
        path="continuation reference session_id",
    )
    _caller_owned_identifier(
        raw["session_creation_token"],
        prefix=FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX,
        path="continuation reference session_creation_token",
        token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
    )
    _sha256(raw["runtime_identity_sha256"], "continuation reference runtime")
    _identifier(raw["runtime_binding_epoch"], "continuation reference epoch")
    _identifier(raw["continuation_id"], "continuation reference continuation_id")


def validate_fair_stochastic_session_open_request(value: Any) -> None:
    """Validate the closed privileged open request without retaining its seed.

    The caller or server must scrub the mutable ``controller_seed`` array in a
    ``finally`` block regardless of whether this validator succeeds.  Returning
    ``None`` prevents a validated secret-bearing request wrapper from becoming a
    long-lived or accidentally printable object.
    """

    raw = _mapping(value, "fair stochastic session open request")
    _validate_wire_bounds(raw, "fair stochastic session open request", MAX_FAIR_REQUEST_BYTES)
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "session_id",
            "session_creation_token",
            "root_state_id",
            "preflight",
            "authorization",
            "sampling_mode",
            "mechanism",
            "controller_seed",
        },
        "fair stochastic session open request",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
        "fair stochastic session open request",
    )
    _identifier(raw["simulation_id"], "session open simulation_id")
    _caller_owned_identifier(
        raw["session_id"],
        prefix=FAIR_STOCHASTIC_SESSION_ID_PREFIX,
        path="session open session_id",
    )
    _caller_owned_identifier(
        raw["session_creation_token"],
        prefix=FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX,
        path="session open session_creation_token",
        token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
    )
    _identifier(raw["root_state_id"], "session open root_state_id")
    mode = _sampling_mode(raw["sampling_mode"], "session open sampling_mode")
    if raw["mechanism"] != INDEPENDENT_CONTINUATION_SAMPLES:
        raise ValueError("session open mechanism is unsupported")
    _controller_seed_wire(raw["controller_seed"], mode=mode)
    preflight = _validate_preflight_reference(raw["preflight"])
    authorization = _validate_authorization_reference(raw["authorization"])
    if authorization["sampling_mode"] != mode:
        raise ValueError("session open authorization sampling mode mismatch")
    if authorization["runtime_identity_sha256"] != preflight[
        "runtime_identity_sha256"
    ]:
        raise ValueError("session open authorization targets another runtime")


def validate_fair_stochastic_session_open(
    value: Any,
    *,
    simulation_id: str,
    session_id: str,
) -> dict[str, Any] | FairStochasticSessionOpenFailure:
    """Parse a closed open acknowledgement without trusting bridge qualification.

    A success returns only a detached descriptor.  It still requires exact-runtime
    authorization and :func:`owned_fair_stochastic_session` validation before it
    can become a production session.  A rejection contains no ownership identity;
    the caller retains the known ``session_id`` for tombstone cleanup.
    """

    expected_simulation_id = _identifier(
        simulation_id, "expected open simulation_id"
    )
    expected_session_id = _caller_owned_identifier(
        session_id,
        prefix=FAIR_STOCHASTIC_SESSION_ID_PREFIX,
        path="expected open session_id",
    )
    raw = _mapping(value, "fair stochastic session open response")
    _validate_wire_bounds(raw, "fair stochastic session open response", MAX_FAIR_RESPONSE_BYTES)
    base = {"schema", "opened", "simulation_id", "session_id"}
    if raw.get("opened") is True:
        _exact_keys(
            raw,
            base | {"session"},
            "fair stochastic session open response",
        )
    elif raw.get("opened") is False:
        _exact_keys(
            raw,
            base | {"reason", "qualification_required"},
            "fair stochastic session open response",
        )
    else:
        # Fail before selecting either branch; bool-like integers are rejected.
        raise TypeError("fair stochastic session open response.opened must be a boolean")
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
        "fair stochastic session open response",
    )
    if raw["simulation_id"] != expected_simulation_id:
        raise ValueError("stochastic session open simulation ownership mismatch")
    if raw["session_id"] != expected_session_id:
        raise ValueError("stochastic session open caller-owned identity mismatch")
    if raw["opened"] is False:
        return FairStochasticSessionOpenFailure(
            reason=raw["reason"],
            qualification_required=raw["qualification_required"],
        )

    descriptor = _mapping(raw["session"], "fair stochastic open session descriptor")
    # The full closed descriptor is validated only after external registry lookup,
    # but its ownership echoes must already match before that lookup is attempted.
    if descriptor.get("simulation_id") != expected_simulation_id:
        raise ValueError("opened descriptor simulation ownership mismatch")
    if descriptor.get("session_id") != expected_session_id:
        raise ValueError("opened descriptor caller-owned identity mismatch")
    return deepcopy(dict(descriptor))


def validate_fair_stochastic_probe_request(value: Any) -> None:
    """Validate the closed, qualification-only probe request.

    As with session open, the mutable seed array must be scrubbed by the transport
    owner in ``finally`` and is never returned from this function.
    """

    raw = _mapping(value, "fair stochastic probe request")
    _validate_wire_bounds(
        raw, "fair stochastic probe request", MAX_FAIR_REQUEST_BYTES
    )
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "probe_id",
            "root_state_id",
            "sampling_mode",
            "mechanism",
            "controller_seed",
            "samples_per_action",
            "actions",
        },
        "fair stochastic probe request",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA,
        "fair stochastic probe request",
    )
    _identifier(raw["simulation_id"], "probe request simulation_id")
    _caller_owned_identifier(
        raw["probe_id"],
        prefix=FAIR_STOCHASTIC_PROBE_ID_PREFIX,
        path="probe request probe_id",
    )
    _identifier(raw["root_state_id"], "probe request root_state_id")
    if raw["sampling_mode"] != CONTROLLER_REPRODUCIBLE:
        raise ValueError("qualification probe must be controller_reproducible")
    if raw["mechanism"] != INDEPENDENT_CONTINUATION_SAMPLES:
        raise ValueError("qualification probe mechanism is unsupported")
    _controller_seed_wire(
        raw["controller_seed"], mode=CONTROLLER_REPRODUCIBLE
    )
    samples_per_action = _positive_int(
        raw["samples_per_action"], "probe request samples_per_action"
    )
    if samples_per_action > MAX_FAIR_SAMPLES_PER_ACTION:
        raise ValueError("probe request samples_per_action exceeds the contract limit")
    actions = _owned_actions(raw["actions"])
    if len(actions) * samples_per_action > MAX_FAIR_OUTCOMES_PER_CALL:
        raise ValueError("probe request outcomes exceed the contract limit")


def validate_fair_stochastic_session_release_request(value: Any) -> None:
    """Validate a known-target, owner-bound, idempotent tombstone request."""

    raw = _mapping(value, "stochastic session release request")
    _validate_wire_bounds(
        raw, "stochastic session release request", MAX_FAIR_REQUEST_BYTES
    )
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "session_id",
            "session_creation_token",
            "request_id",
            "runtime_identity_sha256",
            "runtime_binding_epoch",
        },
        "stochastic session release request",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_SESSION_RELEASE_REQUEST_SCHEMA,
        "stochastic session release request",
    )
    _identifier(raw["simulation_id"], "session release simulation_id")
    _caller_owned_identifier(
        raw["session_id"],
        prefix=FAIR_STOCHASTIC_SESSION_ID_PREFIX,
        path="session release session_id",
    )
    _caller_owned_identifier(
        raw["session_creation_token"],
        prefix=FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX,
        path="session release session_creation_token",
        token_bytes=FAIR_STOCHASTIC_OWNERSHIP_TOKEN_BYTES,
    )
    _identifier(raw["request_id"], "session release request_id")
    _sha256(raw["runtime_identity_sha256"], "session release runtime identity")
    _identifier(
        raw["runtime_binding_epoch"], "session release runtime binding epoch"
    )


def validate_fair_stochastic_session_release(
    value: Any,
    *,
    simulation_id: str,
    session_id: str,
    request_id: str,
    runtime_identity_sha256: str,
    runtime_binding_epoch: str,
    minimum_active_continuations: int = 0,
) -> tuple[int, bool]:
    """Validate an idempotent owner-bound session-tombstone acknowledgement."""

    raw = _mapping(value, "stochastic session release response")
    _validate_wire_bounds(
        raw, "stochastic session release response", MAX_FAIR_RESPONSE_BYTES
    )
    _exact_keys(
        raw,
        {
            "schema",
            "simulation_id",
            "session_id",
            "request_id",
            "runtime_identity_sha256",
            "runtime_binding_epoch",
            "released",
            "released_continuation_count",
            "already_absent",
        },
        "stochastic session release response",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_SESSION_RELEASE_SCHEMA,
        "stochastic session release response",
    )
    if raw["simulation_id"] != simulation_id:
        raise ValueError("stochastic session release simulation ownership mismatch")
    if raw["session_id"] != session_id:
        raise ValueError("stochastic session release session ownership mismatch")
    if raw["request_id"] != request_id:
        raise ValueError("stochastic session release request mismatch")
    if raw["runtime_identity_sha256"] != runtime_identity_sha256:
        raise ValueError("stochastic session release exact-runtime mismatch")
    if raw["runtime_binding_epoch"] != runtime_binding_epoch:
        raise ValueError("stochastic session release runtime epoch changed")
    if raw["released"] is not True:
        raise ValueError("stochastic session release was not acknowledged")
    released_count = _nonnegative_int(
        raw["released_continuation_count"],
        "stochastic session released_continuation_count",
    )
    if type(raw["already_absent"]) is not bool:
        raise TypeError("stochastic session already_absent must be a boolean")
    _nonnegative_int(minimum_active_continuations, "minimum_active_continuations")
    if not raw["already_absent"] and released_count < minimum_active_continuations:
        raise ValueError("stochastic session release did not cover active continuations")
    if released_count > MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SESSION:
        raise ValueError("stochastic session release count exceeds its limit")
    return released_count, raw["already_absent"]


def load_stochastic_json_object(document: str | bytes | bytearray) -> dict[str, Any]:
    """Decode one stochastic wire object while rejecting duplicate/nonfinite JSON."""

    if not isinstance(document, (str, bytes, bytearray)):
        raise TypeError("stochastic JSON document must be text or bytes")
    try:
        encoded_length = (
            len(document.encode("utf-8", "strict"))
            if isinstance(document, str)
            else len(document)
        )
    except UnicodeEncodeError as exc:
        raise ValueError("stochastic JSON document must be valid UTF-8") from exc
    if encoded_length > MAX_FAIR_RESPONSE_BYTES:
        raise ValueError("stochastic JSON document exceeds the wire-byte limit")

    def pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("stochastic JSON contains a duplicate object key")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise ValueError("stochastic JSON contains a non-finite number")

    def finite_float(value: str) -> float:
        if len(value) > _MAX_JSON_NUMBER_TOKEN_LENGTH:
            raise ValueError("stochastic JSON number token exceeds the limit")
        converted = float(value)
        if not math.isfinite(converted):
            raise ValueError("stochastic JSON contains a non-finite number")
        return 0.0 if converted == 0.0 else converted

    def safe_integer(value: str) -> int:
        if len(value) > _MAX_JSON_NUMBER_TOKEN_LENGTH:
            raise ValueError("stochastic JSON integer token exceeds the limit")
        converted = int(value, 10)
        if not -_MAX_JSON_SAFE_INTEGER <= converted <= _MAX_JSON_SAFE_INTEGER:
            raise ValueError("stochastic JSON integer is outside the lossless range")
        return converted

    try:
        decoded = json.loads(
            document,
            object_pairs_hook=pairs_hook,
            parse_constant=reject_constant,
            parse_float=finite_float,
            parse_int=safe_integer,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid stochastic JSON document") from exc
    result = dict(_mapping(decoded, "stochastic JSON document"))
    _validate_wire_bounds(result, "stochastic JSON document", MAX_FAIR_RESPONSE_BYTES)
    return result


def _parse_sanitized_transition(value: Any, path: str) -> SanitizedTransitionOutcome:
    raw = _mapping(value, path)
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
        path,
    )
    _expect_schema(raw["schema"], SANITIZED_TRANSITION_SCHEMA, path)
    return SanitizedTransitionOutcome(
        observation=owned_agent_observation(
            _mapping(raw["observation"], f"{path}.observation")
        ),
        reward=raw["reward"],
        reward_perspective_team_ref=raw["reward_perspective_team_ref"],
        reward_perspective_role=raw["reward_perspective_role"],
        terminated=raw["terminated"],
        truncated=raw["truncated"],
        accepted=raw["accepted"],
        stale_action=raw["stale_action"],
        stale_reason=raw["stale_reason"],
    )


def _parse_legal_action_set(value: Any) -> LegalActionSet:
    raw = _mapping(value, "continuation legal action set")
    _exact_keys(
        raw,
        {"schema", "actions", "spell_actions", "complete", "incomplete_reasons"},
        "continuation legal action set",
    )
    _expect_schema(
        raw["schema"], LEGAL_ACTION_SET_SCHEMA, "continuation legal action set"
    )
    return LegalActionSet(
        actions=tuple(_sequence(raw["actions"], "legal actions")),
        spell_actions=tuple(_sequence(raw["spell_actions"], "spell actions")),
        complete=raw["complete"],
        incomplete_reasons=tuple(
            _sequence(raw["incomplete_reasons"], "legal incomplete reasons")
        ),
    )


def _owned_actions(
    actions: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], ...]:
    values = _sequence(actions, "actions")
    if not values:
        raise ValueError("actions must be non-empty")
    if len(values) > MAX_FAIR_BRANCH_ACTIONS:
        raise ValueError("actions exceed the fair-branch contract limit")
    concrete = tuple(
        _owned_action(value, f"actions[{index}]")
        for index, value in enumerate(values)
    )
    _require_unique_actions(concrete, "actions")
    return concrete


def _owned_action(value: Any, path: str) -> dict[str, Any]:
    raw = _mapping(value, path)
    concrete = deepcopy(dict(raw))
    validate_action(concrete)
    return concrete


def _require_unique_actions(
    actions: Sequence[dict[str, Any]], path: str
) -> None:
    identities: set[str] = set()
    for action in actions:
        semantic = deepcopy(action)
        # Human-readable names are public presentation metadata, not execution
        # identity and therefore must not create extra sibling samples.
        semantic.pop("spell", None)
        semantic.pop("ability", None)
        identity = json.dumps(
            semantic,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        if identity in identities:
            raise ValueError(f"{path} contains duplicate semantic actions")
        identities.add(identity)


def _copy_sanitized_transition(
    transition: SanitizedTransitionOutcome,
) -> SanitizedTransitionOutcome:
    return SanitizedTransitionOutcome(
        observation=transition.observation,
        reward=transition.reward,
        reward_perspective_team_ref=transition.reward_perspective_team_ref,
        reward_perspective_role=transition.reward_perspective_role,
        terminated=transition.terminated,
        truncated=transition.truncated,
        accepted=transition.accepted,
        stale_action=transition.stale_action,
        stale_reason=transition.stale_reason,
    )


def _release_on_exit(resource: Any, primary: BaseException | None) -> bool:
    try:
        resource.release()
    except BaseException as cleanup:
        if primary is not None:
            raise BaseExceptionGroup(
                "stochastic work and owned-resource cleanup both failed",
                [primary, cleanup],
            )
        raise
    return False


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    if any(not isinstance(key, str) for key in value):
        raise TypeError(f"{path} keys must be strings")
    return value


def _sequence(value: Any, path: str) -> tuple[Any, ...]:
    if not isinstance(value, Sequence) or isinstance(
        value, (str, bytes, bytearray)
    ):
        raise TypeError(f"{path} must be an array")
    return tuple(value)


def _typed_tuple(value: Any, cls: type, path: str) -> tuple[Any, ...]:
    values = _sequence(value, path)
    if any(not isinstance(item, cls) for item in values):
        raise TypeError(f"{path} contains an unsupported value")
    return values


def _exact_keys(value: Mapping[str, Any], expected: set[str], path: str) -> None:
    actual = set(value)
    if actual != expected:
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


def _identifier(value: Any, path: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{path} must be a closed opaque identifier")
    return value


def _caller_owned_identifier(
    value: Any,
    *,
    prefix: str,
    path: str,
    token_bytes: int = 16,
) -> str:
    if not isinstance(value, str) or not value.startswith(prefix):
        raise ValueError(f"{path} must be a caller-owned cryptographic identifier")
    token = value[len(prefix) :]
    expected_hex = token_bytes * 2
    if not re.fullmatch(rf"[0-9a-f]{{{expected_hex}}}", token):
        raise ValueError(
            f"{path} must contain exactly {token_bytes * 8} bits of lowercase hex"
        )
    return value


def _validate_preflight_reference(value: Any) -> Mapping[str, Any]:
    raw = _mapping(value, "stochastic preflight reference")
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
        "stochastic preflight reference",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REFERENCE_SCHEMA,
        "stochastic preflight reference",
    )
    _caller_owned_identifier(
        raw["preflight_id"],
        prefix=FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX,
        path="stochastic preflight reference preflight_id",
    )
    _sha256(
        raw["root_state_binding_sha256"],
        "stochastic preflight reference root binding",
    )
    _sha256(
        raw["runtime_identity_sha256"],
        "stochastic preflight reference runtime identity",
    )
    _identifier(
        raw["runtime_binding_epoch"],
        "stochastic preflight reference runtime epoch",
    )
    if raw["recheck_policy"] != "every_session_rpc":
        raise ValueError("stochastic preflight reference must require per-RPC recheck")
    return raw


def _validate_authorization_reference(value: Any) -> Mapping[str, Any]:
    raw = _mapping(value, "stochastic authorization reference")
    _exact_keys(
        raw,
        {
            "schema",
            "profile",
            "authority",
            "sampling_mode",
            "runtime_identity_sha256",
            "qualification_evidence_sha256",
            "operator_authorized",
            "bridge_operator_allowlist_required",
        },
        "stochastic authorization reference",
    )
    _expect_schema(
        raw["schema"],
        FAIR_STOCHASTIC_QUALIFICATION_AUTHORIZATION_REFERENCE_SCHEMA,
        "stochastic authorization reference",
    )
    if raw["profile"] != FAIR_STOCHASTIC_QUALIFICATION_PROFILE:
        raise ValueError("stochastic authorization reference profile mismatch")
    if raw["authority"] != "external_operator_registry":
        raise ValueError("stochastic authorization reference authority mismatch")
    _sampling_mode(raw["sampling_mode"], "stochastic authorization sampling mode")
    _sha256(
        raw["runtime_identity_sha256"],
        "stochastic authorization runtime identity",
    )
    _sha256(
        raw["qualification_evidence_sha256"],
        "stochastic authorization evidence digest",
    )
    if raw["operator_authorized"] is not True:
        raise ValueError("stochastic authorization was not selected by the operator")
    if raw["bridge_operator_allowlist_required"] is not True:
        raise ValueError("bridge-side operator authorization must remain required")
    return raw


def _validate_wire_bounds(value: Any, path: str, max_bytes: int) -> int:
    """Reject cyclic, too-deep, too-large or non-JSON wire values."""

    _positive_int(max_bytes, "wire byte limit")
    nodes = 0
    active: set[int] = set()

    def visit(node: Any, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_FAIR_WIRE_NODES:
            raise ValueError(f"{path} exceeds the wire-node limit")
        if depth > MAX_FAIR_WIRE_DEPTH:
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
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path} is not canonical JSON") from exc
    if len(encoded) > max_bytes:
        raise ValueError(f"{path} exceeds the wire-byte limit")
    return len(encoded)


def _sampling_mode(value: Any, path: str) -> StochasticSamplingMode:
    if value == SEALED_COMPETITIVE:
        return SEALED_COMPETITIVE
    if value == CONTROLLER_REPRODUCIBLE:
        return CONTROLLER_REPRODUCIBLE
    raise ValueError(f"{path} is unsupported")


def _controller_seed_wire(value: Any, *, mode: StochasticSamplingMode) -> None:
    if mode == SEALED_COMPETITIVE:
        if value is not None:
            raise ValueError("sealed_competitive forbids a controller seed")
        return
    if type(value) is not list:
        raise TypeError("controller_reproducible seed must be a mutable byte array")
    if len(value) != CONTROLLER_REPRODUCIBILITY_SEED_BYTES:
        raise ValueError("controller seed must contain exactly 32 bytes")
    if any(type(byte) is not int or byte < 0 or byte > 255 for byte in value):
        raise ValueError("controller seed must contain only byte integers")


def scrub_controller_seed_material(value: Any) -> None:
    """Overwrite one controller-owned mutable transport copy in place.

    This does not claim to erase the caller's original immutable input or
    transient copies made by the JSON/socket implementation.
    """

    if type(value) is bytearray:
        value[:] = b"\0" * len(value)
        return
    if type(value) is list:
        for index in range(len(value)):
            value[index] = 0
        return
    raise TypeError("controller seed transport copy must be bytearray or list")


def _nonempty_text(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{path} must be a string")
    if not value or value != value.strip():
        raise ValueError(f"{path} must be non-empty without surrounding whitespace")
    if len(value) > 256 or any(ord(character) < 32 for character in value):
        raise ValueError(f"{path} contains unsupported text")
    return value


def _sha256(value: Any, path: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{path} must be a lowercase SHA-256 digest")
    return value


def _positive_int(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    if value <= 0:
        raise ValueError(f"{path} must be positive")
    return value


def _nonnegative_int(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    if value < 0:
        raise ValueError(f"{path} must be nonnegative")
    return value


__all__ = [
    "CONTROLLER_REPRODUCIBILITY_SEED_BYTES",
    "CONTROLLER_REPRODUCIBLE",
    "FAIR_CHECKPOINT_BYTE_ACCOUNTING",
    "FAIR_STOCHASTIC_BRANCH_COMMIT_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_BRANCH_COMMIT_SCHEMA",
    "FAIR_STOCHASTIC_BRANCH_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_BRANCH_ROLLBACK_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_BRANCH_ROLLBACK_SCHEMA",
    "FAIR_STOCHASTIC_PROBE_ID_PREFIX",
    "FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_PROBE_SCHEMA",
    "FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX",
    "FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA",
    "FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REFERENCE_SCHEMA",
    "FAIR_STOCHASTIC_LIFECYCLE_METRICS_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_AUTHORIZATION_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_AUTHORIZATION_REFERENCE_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_PROFILE",
    "FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA",
    "FAIR_STOCHASTIC_RNG_CONTROL_PROFILE",
    "FAIR_STOCHASTIC_RUNTIME_SCHEMA",
    "FAIR_STOCHASTIC_SETTLING_PROFILE",
    "FAIR_STOCHASTIC_SESSION_ID_PREFIX",
    "FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX",
    "FAIR_STOCHASTIC_REQUEST_CREATION_TOKEN_PREFIX",
    "FAIR_STOCHASTIC_SAMPLE_SET_ID_PREFIX",
    "FAIR_STOCHASTIC_SESSION_OPEN_FAILURES",
    "FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA",
    "FAIR_STOCHASTIC_SESSION_RELEASE_REQUEST_SCHEMA",
    "FAIR_STOCHASTIC_SESSION_RELEASE_SCHEMA",
    "FAIR_STOCHASTIC_SESSION_SCHEMA",
    "INDEPENDENT_CONTINUATION_SAMPLES",
    "MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SESSION",
    "MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SIMULATION",
    "MAX_FAIR_BRANCH_ACTIONS",
    "MAX_FAIR_CONTINUATION_DEPTH",
    "MAX_FAIR_OUTCOMES_PER_CALL",
    "MAX_FAIR_RELEASE_BATCH",
    "MAX_FAIR_SAMPLES_PER_ACTION",
    "MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION",
    "MAX_FAIR_CHECKPOINT_BYTES",
    "MAX_FAIR_ACTIVE_CHECKPOINT_BYTES_PER_SESSION",
    "MAX_FAIR_ACTIVE_CHECKPOINT_BYTES_PER_SIMULATION",
    "MAX_FAIR_REQUEST_LEDGER_ENTRIES_PER_SESSION",
    "MAX_FAIR_REQUEST_LEDGER_BYTES_PER_SESSION",
    "MAX_FAIR_REQUEST_TOMBSTONES_PER_SESSION",
    "MAX_FAIR_SESSION_TOMBSTONES_PER_SIMULATION",
    "MAX_FAIR_CONTINUATION_TOMBSTONES_PER_SESSION",
    "MAX_FAIR_INFLIGHT_OPERATIONS_PER_SESSION",
    "MAX_FAIR_REQUEST_BYTES",
    "MAX_FAIR_RESPONSE_BYTES",
    "SEALED_COMPETITIVE",
    "STOCHASTIC_CONTINUATION_LEGAL_ACTIONS_SCHEMA",
    "STOCHASTIC_CONTINUATION_OBSERVATION_SCHEMA",
    "STOCHASTIC_CONTINUATION_RELEASE_REQUEST_SCHEMA",
    "STOCHASTIC_CONTINUATION_RELEASE_SCHEMA",
    "STOCHASTIC_CONTINUATION_SCHEMA",
    "STOCHASTIC_CONTINUATION_REFERENCE_REQUEST_SCHEMA",
    "FairStochasticOwner",
    "FairStochasticProbeActionOutcomes",
    "FairStochasticProbeDiagnostics",
    "FairStochasticProbeOutcome",
    "FairStochasticProbeResult",
    "FairStochasticQualificationAuthorization",
    "FairStochasticQualificationRegistry",
    "FairStochasticRuntimeIdentity",
    "FairStochasticRuntimePreflight",
    "FairStochasticLifecycleMetrics",
    "FairStochasticSession",
    "FairStochasticSessionOpenFailure",
    "OwnedFairStochasticBranch",
    "StochasticCleanupError",
    "StochasticContinuation",
    "StochasticSamplingMode",
    "fair_stochastic_runtime_identity",
    "fair_stochastic_authorization_reference",
    "fair_stochastic_preflight_reference",
    "canonical_fair_stochastic_runtime_identity_sha256",
    "canonical_fair_stochastic_authorization_reference_sha256",
    "load_stochastic_json_object",
    "new_fair_stochastic_probe_id",
    "new_fair_stochastic_preflight_id",
    "new_fair_stochastic_session_creation_token",
    "new_fair_stochastic_request_creation_token",
    "new_fair_stochastic_sample_set_id",
    "new_fair_stochastic_session_id",
    "owned_fair_stochastic_session",
    "scrub_controller_seed_material",
    "validate_fair_stochastic_probe",
    "validate_fair_stochastic_probe_request",
    "validate_fair_stochastic_runtime_preflight",
    "validate_fair_stochastic_runtime_preflight_request",
    "validate_fair_stochastic_lifecycle_metrics",
    "validate_fair_stochastic_branch_request",
    "validate_fair_stochastic_branch_commit_request",
    "validate_fair_stochastic_branch_rollback_request",
    "validate_stochastic_continuation_reference_request",
    "validate_fair_stochastic_session_open",
    "validate_fair_stochastic_session_open_request",
    "validate_fair_stochastic_session_release",
    "validate_fair_stochastic_session_release_request",
]
