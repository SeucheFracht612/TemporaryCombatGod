"""External, file-backed qualification authority for fair stochastic search.

The bridge is deliberately not an authority for its own qualification.  This
module loads operator-supplied evidence through a strict JSON boundary, binds it
to one exact :class:`~soc_rl.stochastic.FairStochasticRuntimeIdentity`, and exposes
an immutable registry implementing ``FairStochasticQualificationRegistry``.

No evidence is bundled with :mod:`soc_rl`.  An empty or absent registry therefore
authorizes nothing, which keeps production stochastic capabilities fail-closed.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, cast

from .stochastic import (
    CONTROLLER_REPRODUCIBLE,
    FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
    FAIR_STOCHASTIC_RUNTIME_SCHEMA,
    INDEPENDENT_CONTINUATION_SAMPLES,
    SEALED_COMPETITIVE,
    FairStochasticQualificationAuthorization,
    FairStochasticRuntimeIdentity,
    StochasticSamplingMode,
    fair_stochastic_runtime_identity,
)


FAIR_STOCHASTIC_QUALIFICATION_EVIDENCE_SCHEMA = (
    "soc-fair-stochastic-qualification-evidence/2"
)
FAIR_STOCHASTIC_QUALIFICATION_REGISTRY_SCHEMA = (
    "soc-fair-stochastic-qualification-registry/2"
)

FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID = (
    "soc-rl.fair-stochastic-qualification-runner:4"
)
FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA = (
    "soc-fair-stochastic-qualification-run-report/4"
)

FAIR_STOCHASTIC_QUALIFICATION_GATES = (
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
)

MAX_QUALIFICATION_ARTIFACT_BYTES = 4 * 1024 * 1024
MAX_QUALIFICATION_REGISTRY_ENTRIES = 256
MAX_EXTERNAL_CHECKS = 1024

_SAMPLING_MODES: tuple[StochasticSamplingMode, ...] = (
    cast(StochasticSamplingMode, CONTROLLER_REPRODUCIBLE),
    cast(StochasticSamplingMode, SEALED_COMPETITIVE),
)
_PUBLIC_ACTION_FAMILIES = (
    "attack",
    "cast_spell",
    "end_turn",
    "move",
    "use_troop_ability",
    "wait",
)
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_UTC_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_NON_PRODUCTION_RUNTIME_MARKERS = frozenset(
    {
        "attached",
        "fake",
        "fixture",
        "inmemory",
        "scripted",
        "stub",
        "testdouble",
        "unbound",
    }
)
_EVIDENCE_CONSTRUCTION_TOKEN = object()


@dataclass(frozen=True, slots=True)
class FairStochasticExternalCheck:
    """One passed, externally produced check referenced by exactly one gate."""

    check_id: str
    gate: str
    sampling_modes: tuple[StochasticSamplingMode, ...]
    runner_id: str
    report_schema: str
    report_sha256s: tuple[str, ...]
    runtime_identity_sha256: str
    completed_at_utc: str


@dataclass(frozen=True, slots=True)
class FairStochasticQualificationCorpus:
    """Closed multi-fixture corpus and external-authority attestations."""

    fixture_ids: tuple[str, ...]
    report_sha256s: tuple[str, ...]
    submitted_action_families: tuple[str, ...]
    achieved_action_families: tuple[str, ...]
    latent_visibility_inventory_sha256: str
    latent_visibility_sufficiency_verified: bool
    semantic_identity_invariance_verified: bool
    opaque_identity_lifecycle_verified: bool


@dataclass(frozen=True, slots=True)
class FairStochasticGateEvidence:
    """Closed evidence links for one of the ten qualification gates."""

    gate: str
    external_check_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FairStochasticQualificationEvidence:
    """Validated, immutable qualification artifact plus its canonical digest."""

    qualification_run_id: str
    runtime: FairStochasticRuntimeIdentity
    runtime_identity_sha256: str
    mode_authorizations: tuple[tuple[StochasticSamplingMode, bool], ...]
    qualification_corpus: FairStochasticQualificationCorpus
    external_checks: tuple[FairStochasticExternalCheck, ...]
    gates: tuple[FairStochasticGateEvidence, ...]
    artifact_sha256: str
    schema: str = field(
        default=FAIR_STOCHASTIC_QUALIFICATION_EVIDENCE_SCHEMA, init=False
    )
    profile: str = field(default=FAIR_STOCHASTIC_QUALIFICATION_PROFILE, init=False)
    _construction_token: object = field(repr=False, compare=False, default=None)

    def __post_init__(self) -> None:
        if self._construction_token is not _EVIDENCE_CONSTRUCTION_TOKEN:
            raise TypeError(
                "qualification evidence must be created by the closed validator"
            )

    def authorizes(self, sampling_mode: StochasticSamplingMode) -> bool:
        """Return the artifact's explicit decision for one sampling mode."""

        return dict(self.mode_authorizations).get(sampling_mode, False)


class FileFairStochasticQualificationRegistry:
    """Immutable exact-runtime qualification lookup populated from evidence files.

    Construction rejects two entries for the same runtime even if their contents
    are byte-for-byte identical.  This prevents registry ordering from becoming a
    hidden conflict-resolution policy.
    """

    __slots__ = ("_by_runtime", "_evidence")
    _by_runtime: Mapping[
        FairStochasticRuntimeIdentity, FairStochasticQualificationEvidence
    ]
    _evidence: tuple[FairStochasticQualificationEvidence, ...]

    def __init__(
        self, evidence: Iterable[FairStochasticQualificationEvidence] = ()
    ) -> None:
        materialized = tuple(evidence)
        by_runtime: dict[
            FairStochasticRuntimeIdentity, FairStochasticQualificationEvidence
        ] = {}
        digests: set[str] = set()
        for index, item in enumerate(materialized):
            if not isinstance(item, FairStochasticQualificationEvidence):
                raise TypeError(
                    f"qualification registry entry {index} has the wrong type"
                )
            if item.runtime in by_runtime:
                raise ValueError(
                    "qualification registry contains a duplicate or conflicting "
                    "entry for one exact runtime"
                )
            if item.artifact_sha256 in digests:
                raise ValueError(
                    "qualification registry contains a duplicate evidence artifact"
                )
            if not any(item.authorizes(mode) for mode in _SAMPLING_MODES):
                raise ValueError(
                    "qualification registry evidence authorizes no sampling mode"
                )
            by_runtime[item.runtime] = item
            digests.add(item.artifact_sha256)

        object.__setattr__(self, "_evidence", materialized)
        object.__setattr__(self, "_by_runtime", MappingProxyType(by_runtime))

    def __setattr__(self, name: str, value: object) -> None:
        if hasattr(self, name):
            raise AttributeError("qualification registry is immutable")
        object.__setattr__(self, name, value)

    @property
    def evidence(self) -> tuple[FairStochasticQualificationEvidence, ...]:
        return self._evidence

    def authorize_fair_stochastic(
        self,
        runtime: FairStochasticRuntimeIdentity,
        *,
        sampling_mode: StochasticSamplingMode,
    ) -> FairStochasticQualificationAuthorization | None:
        """Select the operator evidence for one exact runtime and mode.

        The caller supplies no digest.  That prevents a bridge descriptor from
        choosing which evidence the external trust root is asked to approve.
        """

        if not isinstance(runtime, FairStochasticRuntimeIdentity):
            raise TypeError("fair stochastic runtime has the wrong type")
        if sampling_mode not in _SAMPLING_MODES:
            raise ValueError("fair stochastic sampling mode is unsupported")
        if not _runtime_is_eligible(runtime):
            return None
        evidence = self._by_runtime.get(runtime)
        if evidence is None:
            return None
        if not evidence.authorizes(sampling_mode):
            return None
        return FairStochasticQualificationAuthorization(
            runtime=runtime,
            sampling_mode=sampling_mode,
            qualification_evidence_sha256=evidence.artifact_sha256,
        )


def validate_fair_stochastic_qualification_evidence(
    value: Mapping[str, Any],
) -> FairStochasticQualificationEvidence:
    """Validate one closed artifact and derive its canonical SHA-256 digest.

    This accepts an already-decoded object for callers that receive evidence from
    another strict transport.  File callers should use
    :func:`load_fair_stochastic_qualification_evidence`, which additionally rejects
    duplicate JSON keys, non-finite numbers, symlinks and non-regular files.
    """

    document = _owned_json_tree(value, "fair stochastic qualification evidence")
    raw = _mapping(document, "fair stochastic qualification evidence")
    _exact_keys(
        raw,
        {
            "schema",
            "profile",
            "qualification_run_id",
            "mechanism",
            "runtime",
            "runtime_identity_sha256",
            "scope",
            "mode_authorizations",
            "qualification_corpus",
            "external_checks",
            "gates",
        },
        "fair stochastic qualification evidence",
    )
    _expect(
        raw["schema"],
        FAIR_STOCHASTIC_QUALIFICATION_EVIDENCE_SCHEMA,
        "qualification evidence.schema",
    )
    _expect(
        raw["profile"],
        FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
        "qualification evidence.profile",
    )
    qualification_run_id = _identifier(
        raw["qualification_run_id"], "qualification evidence.qualification_run_id"
    )
    _expect(
        raw["mechanism"],
        INDEPENDENT_CONTINUATION_SAMPLES,
        "qualification evidence.mechanism",
    )

    runtime_raw = _mapping(raw["runtime"], "qualification evidence.runtime")
    runtime = fair_stochastic_runtime_identity(runtime_raw)
    if not _runtime_is_eligible(runtime):
        raise ValueError(
            "qualification evidence requires a bound, non-fixture real-game runtime"
        )
    runtime_digest = _canonical_sha256(runtime_raw)
    declared_runtime_digest = _sha256(
        raw["runtime_identity_sha256"],
        "qualification evidence.runtime_identity_sha256",
    )
    if declared_runtime_digest != runtime_digest:
        raise ValueError(
            "qualification evidence runtime_identity_sha256 does not match runtime"
        )

    scope = _mapping(raw["scope"], "qualification evidence.scope")
    _exact_keys(
        scope,
        {
            "authority",
            "execution",
            "bridge_capability_claims_authoritative",
            "qualification_fixture",
        },
        "qualification evidence.scope",
    )
    _expect(
        scope["authority"],
        "external_qualification_harness",
        "qualification evidence.scope.authority",
    )
    _expect(scope["execution"], "real_game", "qualification evidence.scope.execution")
    _expect(
        scope["bridge_capability_claims_authoritative"],
        False,
        "qualification evidence.scope.bridge_capability_claims_authoritative",
    )
    _expect(
        scope["qualification_fixture"],
        False,
        "qualification evidence.scope.qualification_fixture",
    )

    mode_authorizations_raw = _mapping(
        raw["mode_authorizations"], "qualification evidence.mode_authorizations"
    )
    _exact_keys(
        mode_authorizations_raw,
        set(_SAMPLING_MODES),
        "qualification evidence.mode_authorizations",
    )
    mode_authorizations: list[tuple[StochasticSamplingMode, bool]] = []
    for mode in _SAMPLING_MODES:
        path = f"qualification evidence.mode_authorizations.{mode}"
        item = _mapping(mode_authorizations_raw[mode], path)
        _exact_keys(item, {"authorized"}, path)
        authorized = _boolean(item["authorized"], f"{path}.authorized")
        mode_authorizations.append((mode, authorized))
    if not any(authorized for _, authorized in mode_authorizations):
        raise ValueError("qualification evidence must authorize at least one mode")

    corpus_path = "qualification evidence.qualification_corpus"
    corpus_raw = _mapping(raw["qualification_corpus"], corpus_path)
    _exact_keys(
        corpus_raw,
        {
            "fixture_ids",
            "report_sha256s",
            "submitted_action_families",
            "achieved_action_families",
            "latent_visibility_inventory_sha256",
            "latent_visibility_sufficiency_verified",
            "semantic_identity_invariance_verified",
            "opaque_identity_lifecycle_verified",
        },
        corpus_path,
    )
    fixture_ids = _identifier_sequence(
        corpus_raw["fixture_ids"], f"{corpus_path}.fixture_ids"
    )
    if len(fixture_ids) < 2:
        raise ValueError(f"{corpus_path}.fixture_ids must contain at least two fixtures")
    corpus_report_sha256s = _sha256_sequence(
        corpus_raw["report_sha256s"], f"{corpus_path}.report_sha256s"
    )
    if len(corpus_report_sha256s) < 2:
        raise ValueError(
            f"{corpus_path}.report_sha256s must contain at least two run reports"
        )
    submitted_action_families = _action_family_inventory(
        corpus_raw["submitted_action_families"],
        f"{corpus_path}.submitted_action_families",
    )
    achieved_action_families = _action_family_inventory(
        corpus_raw["achieved_action_families"],
        f"{corpus_path}.achieved_action_families",
    )
    latent_visibility_inventory_sha256 = _sha256(
        corpus_raw["latent_visibility_inventory_sha256"],
        f"{corpus_path}.latent_visibility_inventory_sha256",
    )
    _expect(
        corpus_raw["latent_visibility_sufficiency_verified"],
        True,
        f"{corpus_path}.latent_visibility_sufficiency_verified",
    )
    _expect(
        corpus_raw["semantic_identity_invariance_verified"],
        True,
        f"{corpus_path}.semantic_identity_invariance_verified",
    )
    _expect(
        corpus_raw["opaque_identity_lifecycle_verified"],
        True,
        f"{corpus_path}.opaque_identity_lifecycle_verified",
    )
    qualification_corpus = FairStochasticQualificationCorpus(
        fixture_ids=fixture_ids,
        report_sha256s=corpus_report_sha256s,
        submitted_action_families=submitted_action_families,
        achieved_action_families=achieved_action_families,
        latent_visibility_inventory_sha256=latent_visibility_inventory_sha256,
        latent_visibility_sufficiency_verified=True,
        semantic_identity_invariance_verified=True,
        opaque_identity_lifecycle_verified=True,
    )

    checks_raw = _sequence(
        raw["external_checks"], "qualification evidence.external_checks"
    )
    if not checks_raw:
        raise ValueError("qualification evidence.external_checks must not be empty")
    if len(checks_raw) > MAX_EXTERNAL_CHECKS:
        raise ValueError("qualification evidence has too many external checks")
    checks: list[FairStochasticExternalCheck] = []
    seen_check_ids: set[str] = set()
    referenced_report_sha256s: set[str] = set()
    for index, value_item in enumerate(checks_raw):
        path = f"qualification evidence.external_checks[{index}]"
        item = _mapping(value_item, path)
        _exact_keys(
            item,
            {
                "check_id",
                "gate",
                "sampling_modes",
                "runner_id",
                "report_schema",
                "report_sha256s",
                "runtime_identity_sha256",
                "passed",
                "completed_at_utc",
            },
            path,
        )
        check_id = _identifier(item["check_id"], f"{path}.check_id")
        if check_id in seen_check_ids:
            raise ValueError(f"duplicate external check_id: {check_id!r}")
        seen_check_ids.add(check_id)
        gate = _gate(item["gate"], f"{path}.gate")
        sampling_modes = _sampling_mode_sequence(
            item["sampling_modes"], f"{path}.sampling_modes"
        )
        _expect(
            item["runner_id"],
            FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID,
            f"{path}.runner_id",
        )
        _expect(
            item["report_schema"],
            FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA,
            f"{path}.report_schema",
        )
        report_sha256s = _sha256_sequence(
            item["report_sha256s"], f"{path}.report_sha256s"
        )
        if not report_sha256s:
            raise ValueError(f"{path}.report_sha256s must not be empty")
        if not set(report_sha256s).issubset(corpus_report_sha256s):
            raise ValueError(
                f"{path}.report_sha256s must be a subset of the qualification corpus"
            )
        referenced_report_sha256s.update(report_sha256s)
        check_runtime_digest = _sha256(
            item["runtime_identity_sha256"],
            f"{path}.runtime_identity_sha256",
        )
        if check_runtime_digest != runtime_digest:
            raise ValueError(f"{path} is bound to a different runtime identity")
        _expect(item["passed"], True, f"{path}.passed")
        completed_at = _utc_timestamp(
            item["completed_at_utc"], f"{path}.completed_at_utc"
        )
        checks.append(
            FairStochasticExternalCheck(
                check_id=check_id,
                gate=gate,
                sampling_modes=sampling_modes,
                runner_id=FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID,
                report_schema=FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA,
                report_sha256s=report_sha256s,
                runtime_identity_sha256=runtime_digest,
                completed_at_utc=completed_at,
            )
        )
    if [item.check_id for item in checks] != sorted(seen_check_ids):
        raise ValueError("qualification evidence.external_checks must be sorted by check_id")
    if referenced_report_sha256s != set(corpus_report_sha256s):
        raise ValueError(
            "qualification evidence external checks must reference the complete "
            "qualification corpus report set"
        )

    checks_by_id = {item.check_id: item for item in checks}
    gates_raw = _mapping(raw["gates"], "qualification evidence.gates")
    _exact_keys(
        gates_raw,
        set(FAIR_STOCHASTIC_QUALIFICATION_GATES),
        "qualification evidence.gates",
    )
    gates: list[FairStochasticGateEvidence] = []
    referenced_check_ids: set[str] = set()
    for gate in FAIR_STOCHASTIC_QUALIFICATION_GATES:
        path = f"qualification evidence.gates.{gate}"
        item = _mapping(gates_raw[gate], path)
        _exact_keys(item, {"passed", "external_check_ids"}, path)
        _expect(item["passed"], True, f"{path}.passed")
        check_ids = _identifier_sequence(
            item["external_check_ids"], f"{path}.external_check_ids"
        )
        if not check_ids:
            raise ValueError(f"{path}.external_check_ids must not be empty")
        for check_id in check_ids:
            check = checks_by_id.get(check_id)
            if check is None:
                raise ValueError(f"{path} references unknown check {check_id!r}")
            if check.gate != gate:
                raise ValueError(f"{path} references a check for gate {check.gate!r}")
            if check_id in referenced_check_ids:
                raise ValueError(
                    f"external check {check_id!r} is referenced by more than one gate"
                )
            referenced_check_ids.add(check_id)
        gates.append(FairStochasticGateEvidence(gate, check_ids))
    if referenced_check_ids != seen_check_ids:
        unused = sorted(seen_check_ids - referenced_check_ids)
        raise ValueError(f"qualification evidence has unreferenced checks: {unused}")

    gate_by_name = {item.gate: item for item in gates}
    for mode, authorized in mode_authorizations:
        if not authorized:
            continue
        for gate in FAIR_STOCHASTIC_QUALIFICATION_GATES:
            gate_checks = (
                checks_by_id[check_id]
                for check_id in gate_by_name[gate].external_check_ids
            )
            if not any(mode in check.sampling_modes for check in gate_checks):
                raise ValueError(
                    f"authorized mode {mode!r} lacks external evidence for gate {gate!r}"
                )

    return FairStochasticQualificationEvidence(
        qualification_run_id=qualification_run_id,
        runtime=runtime,
        runtime_identity_sha256=runtime_digest,
        mode_authorizations=tuple(mode_authorizations),
        qualification_corpus=qualification_corpus,
        external_checks=tuple(checks),
        gates=tuple(gates),
        artifact_sha256=_canonical_sha256(raw),
        _construction_token=_EVIDENCE_CONSTRUCTION_TOKEN,
    )


def canonical_fair_stochastic_qualification_evidence_sha256(
    value: Mapping[str, Any],
) -> str:
    """Return the canonical digest after full closed-schema validation."""

    return validate_fair_stochastic_qualification_evidence(value).artifact_sha256


def load_fair_stochastic_qualification_evidence(
    path: str | os.PathLike[str],
    *,
    expected_sha256: str | None = None,
) -> FairStochasticQualificationEvidence:
    """Safely load one regular, non-symlink JSON evidence artifact."""

    source = Path(path)
    raw = _load_json_path(source, "fair stochastic qualification evidence")
    evidence = validate_fair_stochastic_qualification_evidence(raw)
    if expected_sha256 is not None:
        expected = _sha256(expected_sha256, "expected qualification evidence digest")
        if evidence.artifact_sha256 != expected:
            raise ValueError(
                "fair stochastic qualification evidence canonical digest mismatch"
            )
    return evidence


def load_fair_stochastic_qualification_registry(
    path: str | os.PathLike[str],
) -> FileFairStochasticQualificationRegistry:
    """Load a closed registry manifest and all safely contained evidence files.

    Registry paths are POSIX-style, relative to the registry file, and may not use
    ``..``, absolute paths, backslashes, symlinks or non-JSON targets.
    """

    source = Path(path)
    raw = _load_json_path(source, "fair stochastic qualification registry")
    _exact_keys(raw, {"schema", "profile", "entries"}, "qualification registry")
    _expect(
        raw["schema"],
        FAIR_STOCHASTIC_QUALIFICATION_REGISTRY_SCHEMA,
        "qualification registry.schema",
    )
    _expect(
        raw["profile"],
        FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
        "qualification registry.profile",
    )
    entries = _sequence(raw["entries"], "qualification registry.entries")
    if len(entries) > MAX_QUALIFICATION_REGISTRY_ENTRIES:
        raise ValueError("qualification registry has too many entries")

    base = source.resolve(strict=True).parent
    evidence: list[FairStochasticQualificationEvidence] = []
    seen_paths: set[str] = set()
    previous_path: str | None = None
    for index, value_item in enumerate(entries):
        item_path = f"qualification registry.entries[{index}]"
        item = _mapping(value_item, item_path)
        _exact_keys(item, {"evidence_path", "evidence_sha256"}, item_path)
        relative_text = _safe_relative_json_path(
            item["evidence_path"], f"{item_path}.evidence_path"
        )
        if relative_text in seen_paths:
            raise ValueError(f"duplicate registry evidence_path: {relative_text!r}")
        if previous_path is not None and relative_text <= previous_path:
            raise ValueError("qualification registry entries must be path-sorted")
        previous_path = relative_text
        seen_paths.add(relative_text)
        target = _contained_non_symlink_path(base, relative_text)
        evidence.append(
            load_fair_stochastic_qualification_evidence(
                target,
                expected_sha256=_sha256(
                    item["evidence_sha256"], f"{item_path}.evidence_sha256"
                ),
            )
        )
    return FileFairStochasticQualificationRegistry(evidence)


def fair_stochastic_runtime_is_evidence_eligible(
    runtime: FairStochasticRuntimeIdentity,
) -> bool:
    """Return whether a runtime may be considered by external real-game evidence.

    This is an eligibility predicate, never a qualification decision.  Capability
    bits, bridge claims, probes and runner reports cannot make it return true for a
    fake, fixture, attached or otherwise diagnostic runtime.
    """

    if not isinstance(runtime, FairStochasticRuntimeIdentity):
        raise TypeError("fair stochastic runtime has the wrong type")
    return _runtime_is_eligible(runtime)


def _runtime_is_eligible(runtime: FairStochasticRuntimeIdentity) -> bool:
    if (
        runtime.schema != FAIR_STOCHASTIC_RUNTIME_SCHEMA
        or not runtime.game_bound
        or runtime.qualification_fixture
        or not runtime.real_game
    ):
        return False
    identity_fields = (
        runtime.game_version,
        runtime.runtime_platform,
        runtime.content_profile,
        runtime.bridge_name,
        runtime.adapter,
        runtime.simulation_backend,
    )
    for value in identity_fields:
        camel_separated = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", value)
        tokens = {
            token
            for token in re.split(r"[^a-z0-9]+", camel_separated.casefold())
            if token
        }
        collapsed = re.sub(r"[^a-z0-9]+", "", camel_separated.casefold())
        if tokens & _NON_PRODUCTION_RUNTIME_MARKERS or any(
            marker in collapsed for marker in _NON_PRODUCTION_RUNTIME_MARKERS
        ):
            return False
    if runtime.simulation_backend == "attached-state-restore":
        return False
    return True


def _load_json_path(path: Path, label: str) -> dict[str, Any]:
    if path.suffix.casefold() != ".json":
        raise ValueError(f"{label} path must end in .json")
    try:
        pre_open_metadata = os.lstat(path)
        if stat.S_ISLNK(pre_open_metadata.st_mode):
            raise ValueError(f"{label} path must not be a symlink")
        if not stat.S_ISREG(pre_open_metadata.st_mode):
            raise ValueError(f"{label} path must be a regular file")
        if pre_open_metadata.st_size > MAX_QUALIFICATION_ARTIFACT_BYTES:
            raise ValueError(f"{label} exceeds the size limit")
        flags = os.O_RDONLY
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_NONBLOCK"):
            flags |= os.O_NONBLOCK
        descriptor = os.open(path, flags)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError(f"{label} path must be a regular file")
            if metadata.st_size > MAX_QUALIFICATION_ARTIFACT_BYTES:
                raise ValueError(f"{label} exceeds the size limit")
            chunks: list[bytes] = []
            remaining = MAX_QUALIFICATION_ARTIFACT_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            document = b"".join(chunks)
            if len(document) > MAX_QUALIFICATION_ARTIFACT_BYTES:
                raise ValueError(f"{label} exceeds the size limit")
        finally:
            os.close(descriptor)
    except (OSError, ValueError) as exc:
        raise ValueError(f"could not load {label} {path}: {exc}") from exc

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON object key: {key!r}")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise ValueError(f"non-finite JSON number: {value}")

    def finite_float(value: str) -> float:
        converted = float(value)
        if not math.isfinite(converted):
            raise ValueError(f"non-finite JSON number: {value}")
        # The evidence schema currently contains no floating-point fields, but
        # normalizing signed zero keeps this strict loader/canonicalizer stable if
        # a future schema adds one.
        return 0.0 if converted == 0.0 else converted

    try:
        decoded = json.loads(
            document,
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
            parse_float=finite_float,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"could not load {label} {path}: {exc}") from exc
    return dict(_mapping(decoded, label))


def _contained_non_symlink_path(base: Path, relative_text: str) -> Path:
    relative = PurePosixPath(relative_text)
    candidate = base.joinpath(*relative.parts)
    current = base
    try:
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("registry evidence path traverses a symlink")
        resolved = candidate.resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"unsafe or missing registry evidence path {relative_text!r}: {exc}"
        ) from exc
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise ValueError("registry evidence path escapes its registry directory") from exc
    return resolved


def _safe_relative_json_path(value: Any, path: str) -> str:
    text = _text(value, path, maximum=512)
    if "\\" in text:
        raise ValueError(f"{path} must use POSIX separators")
    lexical_parts = text.split("/")
    if any(part in {"", ".", ".."} for part in lexical_parts):
        raise ValueError(f"{path} contains an unsafe path component")
    candidate = PurePosixPath(text)
    if candidate.is_absolute() or not candidate.parts:
        raise ValueError(f"{path} must be a relative path")
    if candidate.suffix.casefold() != ".json":
        raise ValueError(f"{path} must identify a JSON file")
    return candidate.as_posix()


def _sampling_mode_sequence(value: Any, path: str) -> tuple[StochasticSamplingMode, ...]:
    values = _sequence(value, path)
    if not values:
        raise ValueError(f"{path} must not be empty")
    result: list[StochasticSamplingMode] = []
    for index, mode in enumerate(values):
        if mode not in _SAMPLING_MODES:
            raise ValueError(f"{path}[{index}] is an unsupported sampling mode")
        result.append(mode)
    if tuple(result) != tuple(mode for mode in _SAMPLING_MODES if mode in result):
        raise ValueError(f"{path} must be unique and canonically ordered")
    return tuple(result)


def _identifier_sequence(value: Any, path: str) -> tuple[str, ...]:
    values = _sequence(value, path)
    result = tuple(_identifier(item, f"{path}[{index}]") for index, item in enumerate(values))
    if tuple(sorted(set(result))) != result:
        raise ValueError(f"{path} must be unique and sorted")
    return result


def _sha256_sequence(value: Any, path: str) -> tuple[str, ...]:
    values = _sequence(value, path)
    result = tuple(_sha256(item, f"{path}[{index}]") for index, item in enumerate(values))
    if tuple(sorted(set(result))) != result:
        raise ValueError(f"{path} must be unique and sorted")
    return result


def _action_family_inventory(value: Any, path: str) -> tuple[str, ...]:
    values = _sequence(value, path)
    result = tuple(values)
    if result != _PUBLIC_ACTION_FAMILIES:
        raise ValueError(
            f"{path} must be the complete, unique, sorted public action-family inventory"
        )
    return cast(tuple[str, ...], result)


def _utc_timestamp(value: Any, path: str) -> str:
    text = _text(value, path, maximum=20)
    if _UTC_TIMESTAMP.fullmatch(text) is None:
        raise ValueError(f"{path} must be a canonical UTC timestamp")
    try:
        datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ValueError(f"{path} is not a valid UTC timestamp") from exc
    return text


def _gate(value: Any, path: str) -> str:
    if not isinstance(value, str) or value not in FAIR_STOCHASTIC_QUALIFICATION_GATES:
        raise ValueError(f"{path} is not a qualification gate")
    return value


def _identifier(value: Any, path: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{path} must be a valid identifier")
    return value


def _sha256(value: Any, path: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{path} must be a lowercase SHA-256 digest")
    return value


def _text(value: Any, path: str, *, maximum: int = 4096) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError(f"{path} must be non-empty text of at most {maximum} characters")
    return value


def _boolean(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{path} must be a boolean")
    return value


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    if any(not isinstance(key, str) for key in value):
        raise TypeError(f"{path} keys must be strings")
    return value


def _sequence(value: Any, path: str) -> Sequence[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{path} must be a JSON array")
    return value


def _exact_keys(value: Mapping[str, Any], expected: set[str], path: str) -> None:
    actual = set(value)
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing:
        raise ValueError(f"{path} is missing required fields: {missing}")
    if extra:
        raise ValueError(f"{path} contains unsupported fields: {extra}")


def _expect(value: Any, expected: Any, path: str) -> None:
    if value != expected or type(value) is not type(expected):
        raise ValueError(f"{path} must be {expected!r}")


def _owned_json_tree(value: Any, path: str, *, depth: int = 0) -> Any:
    if depth > 64:
        raise ValueError(f"{path} exceeds the maximum nesting depth")
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{path} keys must be strings")
            result[key] = _owned_json_tree(item, f"{path}.{key}", depth=depth + 1)
        return result
    if isinstance(value, list):
        return [
            _owned_json_tree(item, f"{path}[{index}]", depth=depth + 1)
            for index, item in enumerate(value)
        ]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} must be finite")
        return value
    raise TypeError(f"{path} is not JSON-compatible")


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


__all__ = [
    "FAIR_STOCHASTIC_QUALIFICATION_EVIDENCE_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_GATES",
    "FAIR_STOCHASTIC_QUALIFICATION_REGISTRY_SCHEMA",
    "FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID",
    "FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA",
    "FileFairStochasticQualificationRegistry",
    "FairStochasticExternalCheck",
    "FairStochasticGateEvidence",
    "FairStochasticQualificationCorpus",
    "FairStochasticQualificationEvidence",
    "canonical_fair_stochastic_qualification_evidence_sha256",
    "load_fair_stochastic_qualification_evidence",
    "load_fair_stochastic_qualification_registry",
    "validate_fair_stochastic_qualification_evidence",
]
