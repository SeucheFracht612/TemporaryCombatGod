from __future__ import annotations

import hashlib
import json
import os
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from typing import Any

import pytest

from soc_rl.agents import LEGAL_ACTION_SET_SCHEMA
from soc_rl.engine_state import ENGINE_STATE_HANDLE_SCHEMA, SANITIZED_TRANSITION_SCHEMA
from soc_rl.observation import AGENT_OBSERVATION_SCHEMA
from soc_rl.stochastic import (
    CONTROLLER_REPRODUCIBLE,
    FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA,
    FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
    FAIR_STOCHASTIC_RNG_CONTROL_PROFILE,
    FAIR_STOCHASTIC_SETTLING_PROFILE,
    INDEPENDENT_CONTINUATION_SAMPLES,
    SEALED_COMPETITIVE,
    FairStochasticRuntimeIdentity,
    fair_stochastic_runtime_identity,
)
from soc_rl.stochastic_qualification import (
    FAIR_STOCHASTIC_QUALIFICATION_EVIDENCE_SCHEMA,
    FAIR_STOCHASTIC_QUALIFICATION_GATES,
    FAIR_STOCHASTIC_QUALIFICATION_REGISTRY_SCHEMA,
    FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID,
    FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA,
    FileFairStochasticQualificationRegistry,
    canonical_fair_stochastic_qualification_evidence_sha256,
    load_fair_stochastic_qualification_evidence,
    load_fair_stochastic_qualification_registry,
    validate_fair_stochastic_qualification_evidence,
)


_PUBLIC_ACTION_FAMILIES = [
    "attack",
    "cast_spell",
    "end_turn",
    "move",
    "use_troop_ability",
    "wait",
]


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _runtime() -> dict[str, Any]:
    return {
        "schema": "soc-fair-stochastic-runtime/1",
        "game_version": "1.7.2+23766342",
        "unity_version": "2022.3.62f3",
        "runtime_platform": "LinuxPlayer-x86_64",
        "content_profile": "Releasable",
        "bridge_name": "CombatGodBridge",
        "bridge_version": "0.5.3.3",
        "adapter": "ReflectionSocGameAdapter",
        "simulation_backend": "claimed-server-battle-container",
        "game_bound": True,
        "qualification_fixture": False,
        "real_game": True,
        "callsite_manifest_sha256": "d" * 64,
        "bridge_binary_sha256": "1" * 64,
        "bridge_module_mvid": "11111111-1111-1111-1111-111111111111",
        "game_files_manifest_sha256": "2" * 64,
        "mod_harmony_topology_sha256": "3" * 64,
        "native_runtime_manifest_sha256": "4" * 64,
        "content_addon_manifest_sha256": "5" * 64,
        "prf_contract_schema": FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA,
        "prf_contract_sha256": "6" * 64,
        "rng_control_profile": FAIR_STOCHASTIC_RNG_CONTROL_PROFILE,
        "rng_control_profile_sha256": "7" * 64,
        "engine_state_schema": ENGINE_STATE_HANDLE_SCHEMA,
        "engine_state_contract_sha256": "8" * 64,
        "observation_schema": AGENT_OBSERVATION_SCHEMA,
        "observation_contract_sha256": "9" * 64,
        "legal_action_schema": LEGAL_ACTION_SET_SCHEMA,
        "legal_action_contract_sha256": "a" * 64,
        "sanitized_transition_schema": SANITIZED_TRANSITION_SCHEMA,
        "sanitized_transition_contract_sha256": "b" * 64,
        "settling_profile": FAIR_STOCHASTIC_SETTLING_PROFILE,
        "settling_contract_sha256": "c" * 64,
        "runtime_topology_sha256": "e" * 64,
    }


def _evidence(
    *,
    controller: bool = True,
    sealed: bool = False,
    check_modes: list[str] | None = None,
) -> dict[str, Any]:
    runtime = _runtime()
    runtime_digest = _digest(runtime)
    modes = check_modes or [CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE]
    report_sha256s = sorted(
        [
            hashlib.sha256(b"fixture-alpha-run-report").hexdigest(),
            hashlib.sha256(b"fixture-beta-run-report").hexdigest(),
        ]
    )
    checks = []
    gates: dict[str, Any] = {}
    for index, gate in enumerate(FAIR_STOCHASTIC_QUALIFICATION_GATES, 1):
        check_id = f"gate-{index:02d}-{gate}"
        checks.append(
            {
                "check_id": check_id,
                "gate": gate,
                "sampling_modes": list(modes),
                "runner_id": FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID,
                "report_schema": FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA,
                "report_sha256s": list(report_sha256s),
                "runtime_identity_sha256": runtime_digest,
                "passed": True,
                "completed_at_utc": "2026-08-22T12:34:56Z",
            }
        )
        gates[gate] = {"passed": True, "external_check_ids": [check_id]}
    return {
        "schema": FAIR_STOCHASTIC_QUALIFICATION_EVIDENCE_SCHEMA,
        "profile": FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
        "qualification_run_id": "fair-real-game-2026-08-22",
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "runtime": runtime,
        "runtime_identity_sha256": runtime_digest,
        "scope": {
            "authority": "external_qualification_harness",
            "execution": "real_game",
            "bridge_capability_claims_authoritative": False,
            "qualification_fixture": False,
        },
        "mode_authorizations": {
            CONTROLLER_REPRODUCIBLE: {"authorized": controller},
            SEALED_COMPETITIVE: {"authorized": sealed},
        },
        "qualification_corpus": {
            "fixture_ids": ["fair-stochastic-alpha", "fair-stochastic-beta"],
            "report_sha256s": report_sha256s,
            "submitted_action_families": list(_PUBLIC_ACTION_FAMILIES),
            "achieved_action_families": list(_PUBLIC_ACTION_FAMILIES),
            "latent_visibility_inventory_sha256": "f" * 64,
            "latent_visibility_sufficiency_verified": True,
            "semantic_identity_invariance_verified": True,
            "opaque_identity_lifecycle_verified": True,
        },
        "external_checks": sorted(checks, key=lambda item: item["check_id"]),
        "gates": gates,
    }


def _rebind_runtime(document: dict[str, Any]) -> None:
    runtime_digest = _digest(document["runtime"])
    document["runtime_identity_sha256"] = runtime_digest
    for check in document["external_checks"]:
        check["runtime_identity_sha256"] = runtime_digest


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _write_registry(
    path: Path, evidence_path: str, evidence_sha256: str
) -> dict[str, Any]:
    value = {
        "schema": FAIR_STOCHASTIC_QUALIFICATION_REGISTRY_SCHEMA,
        "profile": FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
        "entries": [
            {
                "evidence_path": evidence_path,
                "evidence_sha256": evidence_sha256,
            }
        ],
    }
    _write_json(path, value)
    return value


def test_external_authority_schema_and_runner_report_pins_are_final_versions() -> None:
    assert (
        FAIR_STOCHASTIC_QUALIFICATION_EVIDENCE_SCHEMA
        == "soc-fair-stochastic-qualification-evidence/2"
    )
    assert (
        FAIR_STOCHASTIC_QUALIFICATION_REGISTRY_SCHEMA
        == "soc-fair-stochastic-qualification-registry/2"
    )
    assert (
        FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID
        == "soc-rl.fair-stochastic-qualification-runner:4"
    )
    assert (
        FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA
        == "soc-fair-stochastic-qualification-run-report/4"
    )


def test_closed_evidence_validates_all_ten_gates_and_is_immutable() -> None:
    evidence = validate_fair_stochastic_qualification_evidence(_evidence())

    assert evidence.runtime == fair_stochastic_runtime_identity(_runtime())
    assert evidence.runtime_identity_sha256 == _digest(_runtime())
    assert evidence.artifact_sha256 == _digest(_evidence())
    assert tuple(item.gate for item in evidence.gates) == (
        FAIR_STOCHASTIC_QUALIFICATION_GATES
    )
    assert evidence.authorizes(CONTROLLER_REPRODUCIBLE) is True
    assert evidence.authorizes(SEALED_COMPETITIVE) is False
    assert evidence.qualification_corpus.fixture_ids == (
        "fair-stochastic-alpha",
        "fair-stochastic-beta",
    )
    assert evidence.qualification_corpus.submitted_action_families == tuple(
        _PUBLIC_ACTION_FAMILIES
    )
    assert evidence.qualification_corpus.achieved_action_families == tuple(
        _PUBLIC_ACTION_FAMILIES
    )
    assert all(
        check.runner_id == FAIR_STOCHASTIC_QUALIFICATION_RUNNER_ID
        and check.report_schema == FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA
        and check.report_sha256s == evidence.qualification_corpus.report_sha256s
        for check in evidence.external_checks
    )
    with pytest.raises(FrozenInstanceError):
        evidence.artifact_sha256 = "0" * 64  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        evidence.qualification_corpus.fixture_ids = ()  # type: ignore[misc]


def test_canonical_evidence_digest_ignores_json_key_and_whitespace_order(
    tmp_path: Path,
) -> None:
    document = _evidence()
    reordered = dict(reversed(list(document.items())))
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(reordered, indent=4), encoding="utf-8")

    loaded = load_fair_stochastic_qualification_evidence(path)

    assert loaded.artifact_sha256 == _digest(document)
    assert canonical_fair_stochastic_qualification_evidence_sha256(reordered) == (
        loaded.artifact_sha256
    )


def test_registry_selects_evidence_only_from_exact_runtime_and_mode() -> None:
    evidence = validate_fair_stochastic_qualification_evidence(_evidence())
    registry = FileFairStochasticQualificationRegistry([evidence])

    authorization = registry.authorize_fair_stochastic(
        evidence.runtime,
        sampling_mode=CONTROLLER_REPRODUCIBLE,
    )

    assert authorization is not None
    assert authorization.runtime == evidence.runtime
    assert authorization.sampling_mode == CONTROLLER_REPRODUCIBLE
    assert authorization.qualification_evidence_sha256 == evidence.artifact_sha256
    assert (
        registry.authorize_fair_stochastic(
            evidence.runtime,
            sampling_mode=SEALED_COMPETITIVE,
        )
        is None
    )


def test_sealed_and_controller_authorizations_are_independent() -> None:
    sealed_only = validate_fair_stochastic_qualification_evidence(
        _evidence(controller=False, sealed=True)
    )
    registry = FileFairStochasticQualificationRegistry([sealed_only])

    assert (
        registry.authorize_fair_stochastic(
            sealed_only.runtime,
            sampling_mode=SEALED_COMPETITIVE,
        )
        is not None
    )
    assert (
        registry.authorize_fair_stochastic(
            sealed_only.runtime,
            sampling_mode=CONTROLLER_REPRODUCIBLE,
        )
        is None
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("game_version", "1.7.2+different-build"),
        ("unity_version", "different-unity"),
        ("runtime_platform", "WindowsPlayer-x86_64"),
        ("content_profile", "ReleaseDifferent"),
        ("bridge_version", "different-bridge"),
        ("adapter", "DifferentReflectionAdapter"),
        ("simulation_backend", "different-isolated-server"),
        ("callsite_manifest_sha256", "e" * 64),
        ("bridge_binary_sha256", "e" * 64),
        ("game_files_manifest_sha256", "e" * 64),
        ("mod_harmony_topology_sha256", "e" * 64),
        ("native_runtime_manifest_sha256", "e" * 64),
        ("content_addon_manifest_sha256", "e" * 64),
        ("prf_contract_sha256", "e" * 64),
        ("rng_control_profile_sha256", "e" * 64),
        ("engine_state_contract_sha256", "e" * 64),
        ("observation_contract_sha256", "e" * 64),
        ("legal_action_contract_sha256", "e" * 64),
        ("sanitized_transition_contract_sha256", "e" * 64),
        ("settling_contract_sha256", "e" * 64),
        ("runtime_topology_sha256", "f" * 64),
    ],
)
def test_registry_rejects_every_exact_runtime_mismatch(field: str, value: str) -> None:
    evidence = validate_fair_stochastic_qualification_evidence(_evidence())
    registry = FileFairStochasticQualificationRegistry([evidence])
    changed = replace(evidence.runtime, **{field: value})

    assert (
        registry.authorize_fair_stochastic(
            changed,
            sampling_mode=CONTROLLER_REPRODUCIBLE,
        )
        is None
    )


@pytest.mark.parametrize(
    "runtime_changes",
    [
        {"simulation_backend": "fake-isolated", "real_game": False},
        {"game_version": "unbound", "real_game": False, "game_bound": False},
        {
            "qualification_fixture": True,
            "real_game": False,
            "content_profile": "qualification-fixture",
        },
        {"adapter": "scripted-adapter"},
        {"bridge_name": "FakeBridge"},
        {"simulation_backend": "attached-state-restore"},
    ],
)
def test_fake_unbound_fixture_and_diagnostic_runtime_evidence_fails_closed(
    runtime_changes: dict[str, Any],
) -> None:
    document = _evidence()
    document["runtime"].update(runtime_changes)
    _rebind_runtime(document)

    with pytest.raises(ValueError, match="real-game runtime"):
        validate_fair_stochastic_qualification_evidence(document)


def test_registry_fails_closed_for_nonproduction_runtime_even_without_entry() -> None:
    runtime_wire = _runtime()
    runtime_wire.update(
        game_version="unbound",
        bridge_name="NoBridge",
        adapter="none",
        simulation_backend="none",
        game_bound=False,
        real_game=False,
    )
    runtime = fair_stochastic_runtime_identity(runtime_wire)
    registry = FileFairStochasticQualificationRegistry()

    assert (
        registry.authorize_fair_stochastic(
            runtime,
            sampling_mode=CONTROLLER_REPRODUCIBLE,
        )
        is None
    )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.update(schema="soc-fair-stochastic-qualification-evidence/1"),
        lambda value: value.update(schema="soc-fair-stochastic-qualification-evidence/3"),
        lambda value: value.update(unknown=True),
        lambda value: value.pop("gates"),
        lambda value: value["scope"].update(
            bridge_capability_claims_authoritative=True
        ),
        lambda value: value["scope"].update(authority="bridge_capability"),
        lambda value: value["external_checks"][0].update(passed=False),
        lambda value: value["gates"][FAIR_STOCHASTIC_QUALIFICATION_GATES[0]].update(
            passed=False
        ),
        lambda value: value["gates"].pop(FAIR_STOCHASTIC_QUALIFICATION_GATES[-1]),
        lambda value: value["external_checks"][0].update(
            runtime_identity_sha256="0" * 64
        ),
    ],
)
def test_schema_drift_self_assertion_and_failed_checks_are_rejected(mutation: Any) -> None:
    document = _evidence()
    mutation(document)

    with pytest.raises((TypeError, ValueError)):
        validate_fair_stochastic_qualification_evidence(document)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.pop("qualification_corpus"),
        lambda value: value["qualification_corpus"].update(unknown=True),
        lambda value: value["qualification_corpus"].update(
            fixture_ids=["fair-stochastic-alpha"]
        ),
        lambda value: value["qualification_corpus"].update(
            fixture_ids=["fair-stochastic-alpha", "fair-stochastic-alpha"]
        ),
        lambda value: value["qualification_corpus"].update(
            fixture_ids=["fair-stochastic-beta", "fair-stochastic-alpha"]
        ),
        lambda value: value["qualification_corpus"].update(
            report_sha256s=value["qualification_corpus"]["report_sha256s"][:1]
        ),
        lambda value: value["qualification_corpus"].update(
            report_sha256s=[
                value["qualification_corpus"]["report_sha256s"][0],
                value["qualification_corpus"]["report_sha256s"][0],
            ]
        ),
        lambda value: value["qualification_corpus"].update(
            report_sha256s=list(
                reversed(value["qualification_corpus"]["report_sha256s"])
            )
        ),
    ],
)
def test_corpus_requires_two_unique_sorted_fixtures_and_reports(mutation: Any) -> None:
    document = _evidence()
    mutation(document)

    with pytest.raises((TypeError, ValueError)):
        validate_fair_stochastic_qualification_evidence(document)


@pytest.mark.parametrize(
    "field",
    ["submitted_action_families", "achieved_action_families"],
)
@pytest.mark.parametrize("mutation", ["missing", "duplicate", "unknown", "unsorted"])
def test_corpus_requires_the_exact_full_public_action_family_union(
    field: str,
    mutation: str,
) -> None:
    document = _evidence()
    families = document["qualification_corpus"][field]
    if mutation == "missing":
        families.pop()
    elif mutation == "duplicate":
        families[-1] = families[0]
    elif mutation == "unknown":
        families[-1] = "future_action"
    else:
        families.reverse()

    with pytest.raises(ValueError, match="action-family inventory"):
        validate_fair_stochastic_qualification_evidence(document)


@pytest.mark.parametrize(
    "field",
    [
        "latent_visibility_sufficiency_verified",
        "semantic_identity_invariance_verified",
        "opaque_identity_lifecycle_verified",
    ],
)
@pytest.mark.parametrize("rejected", [False, 1, "true"])
def test_corpus_authority_attestations_must_be_literal_true(
    field: str,
    rejected: Any,
) -> None:
    document = _evidence()
    document["qualification_corpus"][field] = rejected

    with pytest.raises(ValueError, match=field):
        validate_fair_stochastic_qualification_evidence(document)


def test_corpus_requires_a_closed_latent_visibility_inventory_digest() -> None:
    malformed = _evidence()
    malformed["qualification_corpus"]["latent_visibility_inventory_sha256"] = (
        "not-a-digest"
    )
    with pytest.raises(ValueError, match="latent_visibility_inventory_sha256"):
        validate_fair_stochastic_qualification_evidence(malformed)

    missing = _evidence()
    missing["qualification_corpus"].pop("latent_visibility_inventory_sha256")
    with pytest.raises(ValueError, match="missing required fields"):
        validate_fair_stochastic_qualification_evidence(missing)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda check: check.update(runner_id="combatgod-external-qualifier"),
        lambda check: check.update(
            runner_id="soc-rl.fair-stochastic-qualification-runner:3"
        ),
        lambda check: check.update(
            report_schema="soc-fair-stochastic-qualification-run-report/3"
        ),
        lambda check: check.update(
            report_schema="soc-fair-stochastic-qualification-run-report/5"
        ),
    ],
)
def test_external_checks_reject_arbitrary_runners_and_non_v4_reports(
    mutation: Any,
) -> None:
    document = _evidence()
    mutation(document["external_checks"][0])

    with pytest.raises(ValueError):
        validate_fair_stochastic_qualification_evidence(document)


def test_external_checks_use_nonempty_sorted_unique_corpus_report_subsets() -> None:
    document = _evidence()
    corpus_reports = document["qualification_corpus"]["report_sha256s"]
    document["external_checks"][0]["report_sha256s"] = corpus_reports[:1]
    validated = validate_fair_stochastic_qualification_evidence(document)
    assert validated.external_checks[0].report_sha256s == tuple(corpus_reports[:1])

    for report_sha256s in (
        [],
        [corpus_reports[0], corpus_reports[0]],
        list(reversed(corpus_reports)),
        ["0" * 64],
    ):
        rejected = _evidence()
        rejected["external_checks"][0]["report_sha256s"] = report_sha256s
        with pytest.raises(ValueError):
            validate_fair_stochastic_qualification_evidence(rejected)


def test_external_check_report_union_must_cover_the_complete_corpus() -> None:
    document = _evidence()
    first_report = document["qualification_corpus"]["report_sha256s"][:1]
    for check in document["external_checks"]:
        check["report_sha256s"] = first_report

    with pytest.raises(ValueError, match="complete qualification corpus report set"):
        validate_fair_stochastic_qualification_evidence(document)


def test_external_checks_reject_legacy_singular_report_digest_field() -> None:
    document = _evidence()
    check = document["external_checks"][0]
    check["report_sha256"] = check.pop("report_sha256s")[0]

    with pytest.raises(ValueError, match="required fields"):
        validate_fair_stochastic_qualification_evidence(document)


def test_authorized_mode_requires_evidence_at_every_gate() -> None:
    document = _evidence(check_modes=[CONTROLLER_REPRODUCIBLE])
    document["mode_authorizations"][SEALED_COMPETITIVE]["authorized"] = True

    with pytest.raises(ValueError, match="lacks external evidence"):
        validate_fair_stochastic_qualification_evidence(document)


def test_external_checks_must_be_unique_sorted_referenced_and_gate_bound() -> None:
    duplicate = _evidence()
    duplicate["external_checks"].append(deepcopy(duplicate["external_checks"][0]))
    with pytest.raises(ValueError, match="duplicate external check_id"):
        validate_fair_stochastic_qualification_evidence(duplicate)

    unsorted = _evidence()
    unsorted["external_checks"].reverse()
    with pytest.raises(ValueError, match="sorted by check_id"):
        validate_fair_stochastic_qualification_evidence(unsorted)

    unused = _evidence()
    unused["external_checks"].append(
        {
            **unused["external_checks"][0],
            "check_id": "zz-unused",
            "report_sha256s": [unused["qualification_corpus"]["report_sha256s"][0]],
        }
    )
    with pytest.raises(ValueError, match="unreferenced checks"):
        validate_fair_stochastic_qualification_evidence(unused)

    wrong_gate = _evidence()
    wrong_gate["external_checks"][0]["gate"] = FAIR_STOCHASTIC_QUALIFICATION_GATES[1]
    with pytest.raises(ValueError, match="check for gate"):
        validate_fair_stochastic_qualification_evidence(wrong_gate)


def test_canonical_digest_detects_artifact_tampering(tmp_path: Path) -> None:
    path = tmp_path / "evidence.json"
    document = _evidence()
    expected = _digest(document)
    document["external_checks"][0]["report_sha256s"] = [
        document["qualification_corpus"]["report_sha256s"][0]
    ]
    _write_json(path, document)

    with pytest.raises(ValueError, match="canonical digest mismatch"):
        load_fair_stochastic_qualification_evidence(path, expected_sha256=expected)


def test_file_loader_rejects_duplicate_keys_and_nonfinite_numbers(tmp_path: Path) -> None:
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text('{"schema":"one","schema":"two"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON object key"):
        load_fair_stochastic_qualification_evidence(duplicate)

    nonfinite = tmp_path / "nonfinite.json"
    nonfinite.write_text('{"value":NaN}', encoding="utf-8")
    with pytest.raises(ValueError, match="non-finite JSON number"):
        load_fair_stochastic_qualification_evidence(nonfinite)

    overflow = tmp_path / "overflow.json"
    overflow.write_text('{"value":1e10000}', encoding="utf-8")
    with pytest.raises(ValueError, match="non-finite JSON number"):
        load_fair_stochastic_qualification_evidence(overflow)


def test_registry_manifest_loads_only_digest_bound_contained_evidence(
    tmp_path: Path,
) -> None:
    evidence_path = tmp_path / "evidence.json"
    document = _evidence()
    _write_json(evidence_path, document)
    registry_path = tmp_path / "registry.json"
    _write_registry(registry_path, "evidence.json", _digest(document))

    registry = load_fair_stochastic_qualification_registry(registry_path)
    evidence = registry.evidence[0]

    assert evidence.artifact_sha256 == _digest(document)
    assert (
        registry.authorize_fair_stochastic(
            evidence.runtime,
            sampling_mode=CONTROLLER_REPRODUCIBLE,
        )
        is not None
    )


@pytest.mark.parametrize(
    "unsafe_path",
    [
        "../outside.json",
        "/tmp/outside.json",
        "subdir\\evidence.json",
        "./evidence.json",
        "evidence.txt",
    ],
)
def test_registry_rejects_unsafe_evidence_paths(
    tmp_path: Path, unsafe_path: str
) -> None:
    registry_path = tmp_path / "registry.json"
    _write_registry(registry_path, unsafe_path, "0" * 64)

    with pytest.raises(ValueError):
        load_fair_stochastic_qualification_registry(registry_path)


def test_loaders_reject_symlinks_and_nonregular_files(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    _write_json(target, _evidence())
    evidence_link = tmp_path / "evidence-link.json"
    evidence_link.symlink_to(target)
    with pytest.raises(ValueError, match="symlink"):
        load_fair_stochastic_qualification_evidence(evidence_link)

    evidence_directory = tmp_path / "directory.json"
    evidence_directory.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        load_fair_stochastic_qualification_evidence(evidence_directory)

    fifo = tmp_path / "fifo.json"
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="regular file"):
        load_fair_stochastic_qualification_evidence(fifo)

    registry_target = tmp_path / "registry-target.json"
    _write_json(
        registry_target,
        {
            "schema": FAIR_STOCHASTIC_QUALIFICATION_REGISTRY_SCHEMA,
            "profile": FAIR_STOCHASTIC_QUALIFICATION_PROFILE,
            "entries": [],
        },
    )
    registry_link = tmp_path / "registry-link.json"
    registry_link.symlink_to(registry_target)
    with pytest.raises(ValueError, match="symlink"):
        load_fair_stochastic_qualification_registry(registry_link)


def test_registry_rejects_symlinked_descendants(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    document = _evidence()
    _write_json(outside / "evidence.json", document)
    linked = tmp_path / "linked"
    linked.symlink_to(outside, target_is_directory=True)
    registry_path = tmp_path / "registry.json"
    _write_registry(registry_path, "linked/evidence.json", _digest(document))

    with pytest.raises(ValueError, match="symlink"):
        load_fair_stochastic_qualification_registry(registry_path)


def test_registry_rejects_duplicate_and_conflicting_exact_runtime_entries() -> None:
    first = validate_fair_stochastic_qualification_evidence(_evidence())
    second_document = _evidence(controller=False, sealed=True)
    second_document["qualification_run_id"] = "different-run"
    second = validate_fair_stochastic_qualification_evidence(second_document)

    with pytest.raises(ValueError, match="duplicate or conflicting"):
        FileFairStochasticQualificationRegistry([first, first])
    with pytest.raises(ValueError, match="duplicate or conflicting"):
        FileFairStochasticQualificationRegistry([first, second])


def test_registry_object_is_immutable() -> None:
    evidence = validate_fair_stochastic_qualification_evidence(_evidence())
    registry = FileFairStochasticQualificationRegistry([evidence])

    with pytest.raises(AttributeError, match="immutable"):
        registry._evidence = ()  # type: ignore[misc]
    with pytest.raises(TypeError):
        registry._by_runtime[evidence.runtime] = evidence  # type: ignore[index]


@pytest.mark.parametrize(
    "registry_schema",
    [
        "soc-fair-stochastic-qualification-registry/1",
        "soc-fair-stochastic-qualification-registry/3",
    ],
)
def test_registry_schema_drift_and_digest_mismatch_fail_closed(
    tmp_path: Path,
    registry_schema: str,
) -> None:
    evidence_path = tmp_path / "evidence.json"
    document = _evidence()
    _write_json(evidence_path, document)
    registry_path = tmp_path / "registry.json"
    registry = _write_registry(registry_path, "evidence.json", "0" * 64)

    with pytest.raises(ValueError, match="canonical digest mismatch"):
        load_fair_stochastic_qualification_registry(registry_path)

    registry["schema"] = registry_schema
    _write_json(registry_path, registry)
    with pytest.raises(ValueError, match="qualification registry.schema"):
        load_fair_stochastic_qualification_registry(registry_path)


def test_invalid_requested_mode_is_rejected_and_digest_is_registry_selected() -> None:
    evidence = validate_fair_stochastic_qualification_evidence(_evidence())
    registry = FileFairStochasticQualificationRegistry([evidence])

    with pytest.raises(ValueError, match="sampling mode"):
        registry.authorize_fair_stochastic(
            evidence.runtime,
            sampling_mode="future_mode",  # type: ignore[arg-type]
        )
    authorization = registry.authorize_fair_stochastic(
        evidence.runtime,
        sampling_mode=CONTROLLER_REPRODUCIBLE,
    )
    assert authorization is not None
    assert authorization.qualification_evidence_sha256 == evidence.artifact_sha256
