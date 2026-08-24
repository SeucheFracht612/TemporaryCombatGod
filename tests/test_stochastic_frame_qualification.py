from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

from soc_rl.stochastic import (
    CONTROLLER_REPRODUCIBLE,
    INDEPENDENT_CONTINUATION_SAMPLES,
    SEALED_COMPETITIVE,
)
from soc_rl.stochastic_frame_qualification import (
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_PHASES,
    FrameQualificationPhase,
    FairStochasticFrameQualificationAbortResult,
    FairStochasticFrameQualificationBeginResult,
    FairStochasticFrameQualificationCheckResult,
    FairStochasticFrameQualificationFinalizeResult,
    new_fair_stochastic_frame_qualification_lease_credentials,
    scrub_fair_stochastic_frame_qualification_request_secrets,
    validate_fair_stochastic_frame_qualification_abort_request,
    validate_fair_stochastic_frame_qualification_abort_response,
    validate_fair_stochastic_frame_qualification_begin_request,
    validate_fair_stochastic_frame_qualification_begin_response,
    validate_fair_stochastic_frame_qualification_check_request,
    validate_fair_stochastic_frame_qualification_check_response,
    validate_fair_stochastic_frame_qualification_cleanup_capability,
    validate_fair_stochastic_frame_qualification_finalize_request,
    validate_fair_stochastic_frame_qualification_finalize_response,
    validate_fair_stochastic_frame_qualification_lease_id,
)


SIMULATION_ID = "simulation-frame-qualification"
RUN_ID = "socrl-fair-qualification-" + "1" * 32
ROOT_STATE_ID = "state-root-1"
REQUIRED_CHECKS = 5
TROOP_REF = "tr_AAAAAAAAAAAAAAAAAAAAAA"
TEAM_REF = "tm_AAAAAAAAAAAAAAAAAAAAAA"
ROOT = Path(__file__).resolve().parents[1]
FRAME_LEASE_SOURCE = (
    ROOT
    / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.FairStochasticFrameQualification.cs"
)
ADAPTER_SOURCE = ROOT / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.cs"


@pytest.fixture()
def credentials():  # type: ignore[no-untyped-def]
    return new_fair_stochastic_frame_qualification_lease_credentials()


def _preflight() -> dict[str, Any]:
    return {
        "schema": "soc-fair-stochastic-runtime-preflight-reference/1",
        "preflight_id": "socrl-fair-preflight-" + "2" * 32,
        "root_state_binding_sha256": "3" * 64,
        "runtime_identity_sha256": "4" * 64,
        "runtime_binding_epoch": "runtime-epoch-1",
        "recheck_policy": "every_session_rpc",
    }


def _actions() -> list[dict[str, Any]]:
    return [
        {"type": "wait", "troop_ref": TROOP_REF, "team_ref": TEAM_REF},
        {"type": "end_turn", "troop_ref": TROOP_REF, "team_ref": TEAM_REF},
    ]


def _begin_request(
    credentials: Any,
    *,
    mode: str = CONTROLLER_REPRODUCIBLE,
    phase: FrameQualificationPhase = "post_action",
) -> dict[str, Any]:
    return {
        "schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA,
        "qualification_run_id": RUN_ID,
        "simulation_id": SIMULATION_ID,
        "lease_id": credentials.lease_id,
        "cleanup_capability": credentials.cleanup_capability,
        "root_state_id": ROOT_STATE_ID,
        "preflight": _preflight(),
        "phase": phase,
        "sampling_mode": mode,
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "controller_seed": list(range(32)) if mode == CONTROLLER_REPRODUCIBLE else None,
        "actions": _actions(),
        "required_check_count": REQUIRED_CHECKS,
    }


def _control_request(schema: str, credentials: Any) -> dict[str, Any]:
    return {
        "schema": schema,
        "simulation_id": SIMULATION_ID,
        "lease_id": credentials.lease_id,
        "cleanup_capability": credentials.cleanup_capability,
    }


def _terminal_metrics(*, active: int) -> dict[str, int]:
    return {
        "active_leases": active,
        "tombstone_count": 1 - active,
        "tombstone_capacity": 64,
        "tombstone_insertions": 1 - active,
        "tombstone_evictions": 0,
        "already_absent_hits": 0,
        "authority_mismatch_rejections": 0,
        "high_water_active_leases": 1,
    }


def _production_metrics(*, active: bool) -> dict[str, int]:
    return {
        "active_sessions": int(active),
        "active_continuations": int(active),
        "request_ledger_entries": int(active),
        "request_ledger_bytes": 128 if active else 0,
        "active_checkpoint_bytes": 4096 if active else 0,
        "inflight_operations": 0,
        "session_tombstone_count": 0 if active else 1,
        "session_tombstone_capacity": 4096,
        "session_tombstone_insertions": 0 if active else 1,
        "session_tombstone_evictions": 0,
        "session_already_absent_hits": 0 if active else 1,
        "session_authority_mismatch_rejects": 0,
        "request_tombstone_count": 0,
        "request_tombstone_high_water": 1,
        "request_tombstone_capacity_per_session": 8192,
        "request_tombstone_insertions": 1 if active else 2,
        "request_tombstone_evictions": 0,
        "request_already_absent_hits": 0 if active else 1,
        "request_authority_mismatch_rejects": 0,
        "continuation_tombstone_count": 0,
        "continuation_tombstone_high_water": 1,
        "continuation_tombstone_capacity_per_session": 8192,
        "continuation_tombstone_insertions": 0 if active else 1,
        "continuation_tombstone_evictions": 0,
        "continuation_already_absent_hits": 0 if active else 1,
        "continuation_authority_mismatch_rejects": 0,
        "high_water_active_sessions": 1,
        "high_water_active_continuations": 1,
        "high_water_checkpoint_bytes": 4096,
        "high_water_inflight_operations": 1,
        "compacted_terminal_request_count": 0 if active else 2,
        "total_branch_requests": 1 if active else 3,
        "total_samples": 2 if active else 6,
        "ownership_mismatch_rejections": 0,
    }


def _begin_response(
    credentials: Any,
    *,
    holding: bool = True,
    phase: FrameQualificationPhase = "post_action",
) -> dict[str, Any]:
    return {
        "schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA,
        "simulation_id": SIMULATION_ID,
        "lease_id": credentials.lease_id,
        "phase": phase,
        "status": "holding" if holding else "no_nonterminal_continuation",
        "required_check_count": REQUIRED_CHECKS,
        "accepted_check_count": 0,
        "begin_frame_count": 100,
        "cleanup_complete": not holding,
        "terminal_cache_metrics": _terminal_metrics(active=int(holding)),
    }


def _check_response(
    credentials: Any,
    *,
    status: str = "accepted",
    check_index: int = 1,
    frame_count: int = 101,
    phase: FrameQualificationPhase = "post_action",
) -> dict[str, Any]:
    return {
        "schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA,
        "simulation_id": SIMULATION_ID,
        "lease_id": credentials.lease_id,
        "phase": phase,
        "status": status,
        "check_index": check_index,
        "frame_count": frame_count,
        "frame_counter_wrapped": False,
        "accepted_check_count": check_index if status == "accepted" else check_index - 1,
        "reactive_queue_depth": 0 if status == "accepted" else None,
        "shared_dispatch_queue_depth": 0 if status == "accepted" else None,
        "complete_engine_state_unchanged": status == "accepted",
        "queues_empty": status == "accepted",
        "runtime_binding_unchanged": status == "accepted",
        "live_state_unchanged": status == "accepted",
        "topology_unchanged": status == "accepted",
    }


def _finalize_response(
    credentials: Any,
    *,
    result_code: str = "finalized",
    phase: FrameQualificationPhase = "post_action",
) -> dict[str, Any]:
    finalized = result_code == "finalized"
    absent = result_code == "already_absent"
    cleanup = result_code in {"finalized", "proof_failed", "already_absent"}
    accepted = REQUIRED_CHECKS if result_code not in {"insufficient_frames", "already_absent"} else 2
    if absent:
        accepted = 0
    distinct = 0 if absent else accepted + 1
    return {
        "schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA,
        "simulation_id": SIMULATION_ID,
        "lease_id": credentials.lease_id,
        "phase": phase,
        "result_code": result_code,
        "finalized": finalized,
        "already_absent": absent,
        "required_check_count": REQUIRED_CHECKS,
        "accepted_check_count": accepted,
        "distinct_frame_count": distinct,
        "begin_frame_count": 100 if not absent else 0,
        "last_frame_count": 100 + accepted if not absent else 0,
        "frame_counter_wrapped": False,
        "reactive_queue_depth": 0 if finalized else None,
        "shared_dispatch_queue_depth": 0 if finalized else None,
        "complete_engine_state_unchanged": result_code != "proof_failed",
        "queues_empty": finalized,
        "runtime_binding_unchanged": True,
        "live_state_unchanged": True,
        "topology_unchanged": True,
        "continuation_observe_count": 1 if finalized else 0,
        "continuation_legal_actions_count": 1 if finalized else 0,
        "continuation_release_count": 1 if finalized else 0,
        "branch_commit_count": 1 if finalized else 0,
        "branch_rollback_count": 1 if finalized else 0,
        "session_release_count": 1 if finalized else 0,
        "idempotent_retry_count": 4 if finalized else 0,
        "cleanup_complete": cleanup,
        "production_lifecycle_before": _production_metrics(active=True) if finalized else None,
        "production_lifecycle_after": _production_metrics(active=False) if finalized else None,
        "terminal_cache_metrics": _terminal_metrics(active=0),
    }


def _abort_response(
    credentials: Any,
    *,
    result_code: str,
    phase: FrameQualificationPhase = "post_action",
) -> dict[str, Any]:
    return {
        "schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA,
        "simulation_id": SIMULATION_ID,
        "lease_id": credentials.lease_id,
        "phase": phase,
        "result_code": result_code,
        "aborted": result_code == "aborted",
        "already_absent": result_code == "already_absent",
        "cleanup_complete": result_code != "cleanup_failed",
        "terminal_cache_metrics": _terminal_metrics(
            active=int(result_code == "cleanup_failed")
        ),
    }


def _csharp_closed_fields(name: str) -> set[str]:
    source = FRAME_LEASE_SOURCE.read_text(encoding="utf-8")
    match = re.search(
        rf"private static readonly string\[\] {re.escape(name)}\s*=\s*\{{(.*?)\}};",
        source,
        flags=re.DOTALL,
    )
    assert match is not None, f"missing C# field fixture {name}"
    return set(re.findall(r'"([a-z0-9_]+)"', match.group(1)))


def test_credentials_are_canonical_unique_and_redacted() -> None:
    first = new_fair_stochastic_frame_qualification_lease_credentials()
    second = new_fair_stochastic_frame_qualification_lease_credentials()

    assert first != second
    assert validate_fair_stochastic_frame_qualification_lease_id(first.lease_id) == first.lease_id
    assert (
        validate_fair_stochastic_frame_qualification_cleanup_capability(
            first.cleanup_capability
        )
        == first.cleanup_capability
    )
    assert first.cleanup_capability not in repr(first)
    assert first.lease_id not in repr(first)
    assert first.cleanup_capability not in str(first)
    assert first.lease_id not in str(first)
    assert "<redacted>" in repr(first)

    for malformed in (
        first.lease_id.upper(),
        first.lease_id[:-1],
        "wrong-" + first.lease_id,
    ):
        with pytest.raises(ValueError):
            validate_fair_stochastic_frame_qualification_lease_id(malformed)


def test_begin_request_is_closed_bound_and_scrubbable(credentials: Any) -> None:
    request = _begin_request(credentials)

    assert validate_fair_stochastic_frame_qualification_begin_request(request) is None
    seed = request["controller_seed"]
    scrub_fair_stochastic_frame_qualification_request_secrets(request)

    assert seed == [0] * 32
    assert "cleanup_capability" not in request
    assert credentials.cleanup_capability not in repr(request)

    sealed = _begin_request(credentials, mode=SEALED_COMPETITIVE)
    validate_fair_stochastic_frame_qualification_begin_request(sealed)
    sealed["controller_seed"] = [0] * 32
    with pytest.raises(ValueError, match="forbids"):
        validate_fair_stochastic_frame_qualification_begin_request(sealed)


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (lambda value: value.update(required_check_count=4), "out of bounds"),
        (lambda value: value.update(required_check_count=1025), "out of bounds"),
        (lambda value: value.update(actions=value["actions"][:1]), "2..32"),
        (lambda value: value["actions"].append(deepcopy(value["actions"][0])), "unique"),
        (lambda value: value["preflight"].update(recheck_policy="once"), "per-RPC"),
        (lambda value: value.update(engine_state_hash="5" * 64), "unknown"),
    ],
)
def test_begin_request_rejects_malformed_or_hidden_fields(
    credentials: Any,
    mutation: Any,
    error: str,
) -> None:
    request = _begin_request(credentials)
    mutation(request)

    with pytest.raises((TypeError, ValueError), match=error):
        validate_fair_stochastic_frame_qualification_begin_request(request)


def test_control_requests_are_exact_and_capability_bound(credentials: Any) -> None:
    check = _control_request(
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA,
        credentials,
    )
    check["expected_check_index"] = 1
    validate_fair_stochastic_frame_qualification_check_request(
        check, required_check_count=REQUIRED_CHECKS
    )
    finalize = _control_request(
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA,
        credentials,
    )
    validate_fair_stochastic_frame_qualification_finalize_request(finalize)
    abort = _control_request(
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA,
        credentials,
    )
    validate_fair_stochastic_frame_qualification_abort_request(abort)

    check["expected_check_index"] = REQUIRED_CHECKS + 1
    with pytest.raises(ValueError, match="exceeds"):
        validate_fair_stochastic_frame_qualification_check_request(
            check, required_check_count=REQUIRED_CHECKS
        )
    malformed_capability = "SECRET-SHOULD-NOT-BE-ECHOED"
    abort["cleanup_capability"] = malformed_capability
    with pytest.raises(ValueError) as captured:
        validate_fair_stochastic_frame_qualification_abort_request(abort)
    assert malformed_capability not in str(captured.value)


def test_begin_response_has_no_handle_hash_or_secret_surface(credentials: Any) -> None:
    result = validate_fair_stochastic_frame_qualification_begin_response(
        _begin_response(credentials),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
        required_check_count=REQUIRED_CHECKS,
    )

    assert isinstance(result, FairStochasticFrameQualificationBeginResult)
    assert result.status == "holding"
    assert result.accepted_check_count == 0
    assert credentials.cleanup_capability not in repr(result)
    assert credentials.lease_id not in repr(result)
    assert credentials.lease_id not in str(result)
    assert {
        field.name for field in fields(FairStochasticFrameQualificationBeginResult)
    }.isdisjoint({"cleanup_capability", "state_hash", "continuation_id"})

    for forbidden in ("cleanup_capability", "state_hash", "continuation_id"):
        response = _begin_response(credentials)
        response[forbidden] = credentials.cleanup_capability
        with pytest.raises(ValueError, match="unknown"):
            validate_fair_stochastic_frame_qualification_begin_response(
                response,
                simulation_id=SIMULATION_ID,
                lease_id=credentials.lease_id,
                expected_phase="post_action",
                required_check_count=REQUIRED_CHECKS,
            )

    no_child = validate_fair_stochastic_frame_qualification_begin_response(
        _begin_response(credentials, holding=False),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
        required_check_count=REQUIRED_CHECKS,
    )
    assert no_child.status == "no_nonterminal_continuation"


@pytest.mark.parametrize("phase", FAIR_STOCHASTIC_FRAME_QUALIFICATION_PHASES)
def test_both_frame_qualification_phases_have_exact_echoed_shapes(
    credentials: Any,
    phase: FrameQualificationPhase,
) -> None:
    assert FAIR_STOCHASTIC_FRAME_QUALIFICATION_PHASES == ("idle", "post_action")
    begin_request = _begin_request(credentials, phase=phase)
    validate_fair_stochastic_frame_qualification_begin_request(begin_request)

    begin = validate_fair_stochastic_frame_qualification_begin_response(
        _begin_response(credentials, phase=phase),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase=phase,
        required_check_count=REQUIRED_CHECKS,
    )
    check = validate_fair_stochastic_frame_qualification_check_response(
        _check_response(credentials, phase=phase),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase=phase,
        expected_check_index=1,
        required_check_count=REQUIRED_CHECKS,
        previous_frame_count=100,
    )
    finalized = validate_fair_stochastic_frame_qualification_finalize_response(
        _finalize_response(credentials, phase=phase),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase=phase,
        required_check_count=REQUIRED_CHECKS,
    )
    aborted = validate_fair_stochastic_frame_qualification_abort_response(
        _abort_response(credentials, result_code="already_absent", phase=phase),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase=phase,
    )

    assert (begin.phase, check.phase, finalized.phase, aborted.phase) == (
        phase,
        phase,
        phase,
        phase,
    )


def test_phase_is_closed_and_idle_cannot_report_missing_post_action_child(
    credentials: Any,
) -> None:
    malformed_request = _begin_request(credentials)
    malformed_request["phase"] = "during_action"
    with pytest.raises(ValueError, match="phase"):
        validate_fair_stochastic_frame_qualification_begin_request(
            malformed_request
        )

    with pytest.raises(ValueError, match="unchanged root"):
        validate_fair_stochastic_frame_qualification_begin_response(
            _begin_response(credentials, holding=False, phase="idle"),
            simulation_id=SIMULATION_ID,
            lease_id=credentials.lease_id,
            expected_phase="idle",
            required_check_count=REQUIRED_CHECKS,
        )

    with pytest.raises(ValueError, match="phase mismatch"):
        validate_fair_stochastic_frame_qualification_check_response(
            _check_response(credentials, phase="post_action"),
            simulation_id=SIMULATION_ID,
            lease_id=credentials.lease_id,
            expected_phase="idle",
            expected_check_index=1,
            required_check_count=REQUIRED_CHECKS,
            previous_frame_count=100,
        )


def test_check_pending_does_not_count_and_accept_requires_a_later_frame(
    credentials: Any,
) -> None:
    pending = validate_fair_stochastic_frame_qualification_check_response(
        _check_response(
            credentials, status="pending_frame_advance", frame_count=100
        ),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
        expected_check_index=1,
        required_check_count=REQUIRED_CHECKS,
        previous_frame_count=100,
    )
    accepted = validate_fair_stochastic_frame_qualification_check_response(
        _check_response(credentials, frame_count=101),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
        expected_check_index=1,
        required_check_count=REQUIRED_CHECKS,
        previous_frame_count=100,
    )

    assert isinstance(pending, FairStochasticFrameQualificationCheckResult)
    assert pending.accepted_check_count == 0
    assert accepted.accepted_check_count == 1
    assert accepted.frame_count > pending.frame_count
    assert credentials.lease_id not in repr(pending)
    assert credentials.lease_id not in repr(accepted)
    assert credentials.lease_id not in str(accepted)


def test_accepted_check_preserves_failed_measurement_for_gate_evaluation(
    credentials: Any,
) -> None:
    response = _check_response(credentials, frame_count=101)
    response.update(
        reactive_queue_depth=1,
        complete_engine_state_unchanged=False,
        queues_empty=False,
        runtime_binding_unchanged=False,
        live_state_unchanged=False,
        topology_unchanged=False,
    )
    measured = validate_fair_stochastic_frame_qualification_check_response(
        response,
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
        expected_check_index=1,
        required_check_count=REQUIRED_CHECKS,
        previous_frame_count=100,
    )

    assert measured.status == "accepted"
    assert measured.reactive_queue_depth == 1
    assert measured.queues_empty is False
    assert measured.complete_engine_state_unchanged is False
    assert measured.runtime_binding_unchanged is False
    assert measured.live_state_unchanged is False
    assert measured.topology_unchanged is False


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.update(frame_count=-1),
        lambda value: value.update(frame_counter_wrapped=True),
        lambda value: value.update(frame_count=100),
        lambda value: value.update(accepted_check_count=0),
        lambda value: value.update(queues_empty=False),
        lambda value: value.update(hidden_rng_sha256="5" * 64),
    ],
)
def test_check_rejects_negative_wrap_nonprogress_and_unknown_fields(
    credentials: Any, mutation: Any
) -> None:
    response = _check_response(credentials)
    mutation(response)

    with pytest.raises((TypeError, ValueError)):
        validate_fair_stochastic_frame_qualification_check_response(
            response,
            simulation_id=SIMULATION_ID,
            lease_id=credentials.lease_id,
            expected_phase="post_action",
            expected_check_index=1,
            required_check_count=REQUIRED_CHECKS,
            previous_frame_count=100,
        )


def test_finalize_validates_closed_proof_real_lifecycle_and_cleanup(
    credentials: Any,
) -> None:
    result = validate_fair_stochastic_frame_qualification_finalize_response(
        _finalize_response(credentials),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
        required_check_count=REQUIRED_CHECKS,
    )

    assert isinstance(result, FairStochasticFrameQualificationFinalizeResult)
    assert result.proof_passed is True
    assert result.distinct_frame_count == REQUIRED_CHECKS + 1
    assert result.cleanup_complete is True
    assert all(
        result.production_lifecycle_after[name] == 0
        for name in (
            "active_sessions",
            "active_continuations",
            "request_ledger_entries",
            "request_ledger_bytes",
            "active_checkpoint_bytes",
            "inflight_operations",
            "request_tombstone_count",
            "continuation_tombstone_count",
        )
    )
    assert credentials.cleanup_capability not in repr(result)
    assert credentials.lease_id not in repr(result)
    assert credentials.lease_id not in str(result)


def test_finalize_result_codes_and_cleanup_flags_are_closed(credentials: Any) -> None:
    proof_failed = validate_fair_stochastic_frame_qualification_finalize_response(
        _finalize_response(credentials, result_code="proof_failed"),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
        required_check_count=REQUIRED_CHECKS,
    )
    insufficient = validate_fair_stochastic_frame_qualification_finalize_response(
        _finalize_response(credentials, result_code="insufficient_frames"),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
        required_check_count=REQUIRED_CHECKS,
    )
    absent = validate_fair_stochastic_frame_qualification_finalize_response(
        _finalize_response(credentials, result_code="already_absent"),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
        required_check_count=REQUIRED_CHECKS,
    )

    assert proof_failed.proof_passed is False and proof_failed.cleanup_complete
    assert insufficient.cleanup_complete is False
    assert absent.already_absent and absent.cleanup_complete

    malformed = _finalize_response(credentials, result_code="cleanup_failed")
    malformed["cleanup_complete"] = True
    with pytest.raises(ValueError, match="cleanup flag"):
        validate_fair_stochastic_frame_qualification_finalize_response(
            malformed,
            simulation_id=SIMULATION_ID,
            lease_id=credentials.lease_id,
            expected_phase="post_action",
            required_check_count=REQUIRED_CHECKS,
        )


def test_finalize_rejects_counter_regression_leaks_wrap_and_unknown_fields(
    credentials: Any,
) -> None:
    mutations = (
        lambda value: value.update(frame_counter_wrapped=True),
        lambda value: value["production_lifecycle_after"].update(active_sessions=1),
        lambda value: value["production_lifecycle_after"].update(total_samples=0),
        lambda value: value["terminal_cache_metrics"].update(active_leases=1),
        lambda value: value.update(engine_state_sha256="6" * 64),
    )
    for mutation in mutations:
        response = _finalize_response(credentials)
        mutation(response)
        with pytest.raises((TypeError, ValueError)):
            validate_fair_stochastic_frame_qualification_finalize_response(
                response,
                simulation_id=SIMULATION_ID,
                lease_id=credentials.lease_id,
                expected_phase="post_action",
                required_check_count=REQUIRED_CHECKS,
            )


def test_abort_is_idempotent_sanitized_and_fail_closed(credentials: Any) -> None:
    aborted = validate_fair_stochastic_frame_qualification_abort_response(
        _abort_response(credentials, result_code="aborted"),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
    )
    absent = validate_fair_stochastic_frame_qualification_abort_response(
        _abort_response(credentials, result_code="already_absent"),
        simulation_id=SIMULATION_ID,
        lease_id=credentials.lease_id,
        expected_phase="post_action",
    )

    assert isinstance(aborted, FairStochasticFrameQualificationAbortResult)
    assert aborted.aborted and aborted.cleanup_complete
    assert absent.already_absent and absent.cleanup_complete
    assert credentials.cleanup_capability not in repr(aborted)
    assert credentials.cleanup_capability not in repr(absent)
    assert credentials.lease_id not in repr(aborted)
    assert credentials.lease_id not in repr(absent)
    assert credentials.lease_id not in str(aborted)

    malformed = _abort_response(credentials, result_code="cleanup_failed")
    malformed["cleanup_complete"] = True
    with pytest.raises(ValueError, match="cleanup flag"):
        validate_fair_stochastic_frame_qualification_abort_response(
            malformed,
            simulation_id=SIMULATION_ID,
            lease_id=credentials.lease_id,
            expected_phase="post_action",
        )
    malformed = _abort_response(credentials, result_code="already_absent")
    malformed["cleanup_capability"] = credentials.cleanup_capability
    with pytest.raises(ValueError, match="unknown"):
        validate_fair_stochastic_frame_qualification_abort_response(
            malformed,
            simulation_id=SIMULATION_ID,
            lease_id=credentials.lease_id,
            expected_phase="post_action",
        )


def test_all_response_types_exclude_cleanup_capability() -> None:
    response_types = (
        FairStochasticFrameQualificationBeginResult,
        FairStochasticFrameQualificationCheckResult,
        FairStochasticFrameQualificationFinalizeResult,
        FairStochasticFrameQualificationAbortResult,
    )
    for response_type in response_types:
        assert "cleanup_capability" not in {
            item.name for item in fields(response_type)
        }


def test_csharp_and_python_response_shapes_are_exactly_identical(credentials: Any) -> None:
    assert _csharp_closed_fields("FairFrameBeginResponseFields") == set(
        _begin_response(credentials)
    )
    assert _csharp_closed_fields("FairFrameCheckResponseFields") == set(
        _check_response(credentials)
    )
    assert _csharp_closed_fields("FairFrameFinalizeResponseFields") == set(
        _finalize_response(credentials)
    )
    assert _csharp_closed_fields("FairFrameAbortResponseFields") == set(
        _abort_response(credentials, result_code="aborted")
    )
    assert _csharp_closed_fields("FairFrameTerminalMetricsFields") == set(
        _terminal_metrics(active=0)
    )


def test_csharp_lease_is_exclusive_retryable_and_does_not_fake_metrics() -> None:
    source = FRAME_LEASE_SOURCE.read_text(encoding="utf-8")
    adapter = ADAPTER_SOURCE.read_text(encoding="utf-8")
    handle = adapter[
        adapter.index("public object HandleBattleRequest(") :
        adapter.index("private object SimulationProbe(")
    ]
    destroy = adapter[
        adapter.index("private object DestroyIsolatedSimulation(") :
        adapter.index("private void ReleaseIsolatedSimulationRecord(")
    ]
    begin = source[
        source.index("private object FairStochasticFrameQualificationBegin(") :
        source.index("private object FairStochasticFrameQualificationCheck(")
    ]
    check = source[
        source.index("private object FairStochasticFrameQualificationCheck(") :
        source.index("private sealed class FairFrameQualificationProductionCounters")
    ]
    proof = source[
        source.index("private FairFrameQualificationProof FairCaptureFrameQualificationProof(") :
        source.index("private void FairFrameVerifyRestoredRoot(")
    ]
    finalize = source[
        source.index("private object FairStochasticFrameQualificationFinalize(") :
        source.index("private object FairStochasticFrameQualificationAbort(")
    ]
    abort = source[
        source.index("private object FairStochasticFrameQualificationAbort(") :
        source.index("private void FairFrameExerciseProductionFinalize(")
    ]
    cleanup = source[
        source.index("private bool FairCleanupFrameQualificationLease(") :
        source.index("private static void FairReleaseFrameQualificationLeaseReferences(")
    ]
    restored_root_proof = source[
        source.index("private void FairFrameVerifyRestoredRoot(") :
        source.index("private static void FairRequireFrameQualificationRealGameRuntime(")
    ]

    assert handle.index(
        "FairRequireFrameQualificationRpcAccess(method, parameters)"
    ) < handle.index("switch (method)")
    for method in ("frame_begin", "frame_check", "frame_finalize", "frame_abort"):
        assert f'battle.sim.fair_stochastic_qualification_{method}' in handle
    assert 'case "battle.sim.destroy"' in source
    assert "default:" in source
    assert "simulation RPC is blocked by an active frame qualification lease" in source

    # Caller-owned rollback authority exists before the first Production mutation.
    assert begin.index("lifecycle.FrameQualificationLease = lease") < begin.index(
        "FairQualificationCreateProductionSession("
    )
    assert "FairFrameQualificationPostActionPhase" in begin
    assert "FairFrameQualificationIdlePhase" in proof

    # A Check is capture-only: no simulation-local pump, tick, action, or restore.
    for forbidden in ("Step(", "Tick(", "Pump", "RestoreSimulationSnapshotCore"):
        assert forbidden not in check
        assert forbidden not in proof

    # Cleanup failure keeps authority/root references and resets the retry guard.
    assert "if (complete)" in cleanup
    assert "lifecycle.FrameQualificationLease = null" in cleanup
    assert "lease.CleanupStarted = false" in cleanup
    assert cleanup.index("if (complete)") < cleanup.index(
        "lifecycle.FrameQualificationLease = null"
    )
    # Historical live drift is qualification failure, not permanent cleanup
    # poison. Cleanup compares a fresh live before/after checkpoint and never
    # rewinds the rendered battle.
    assert "expectedLiveCheckpoint ?? lease.LiveCheckpoint" in restored_root_proof
    assert cleanup.index("FairCaptureQualificationLiveCheckpoint()") < cleanup.index(
        "FairQualificationForceReleaseProductionSession("
    )
    assert "record, lease, cleanupLiveCheckpoint" in cleanup
    assert "FairFrameRestoreCallerRoot(record, lease.CallerRoot)" in cleanup
    assert "FairQualificationRequireNoActiveProductionResources(" in cleanup
    assert "RestoreLive" not in cleanup
    assert finalize.index("FairFrameCaptureResponseCoordinates(lease)") < finalize.index(
        "FairCleanupFrameQualificationLease("
    )
    assert abort.index("var responsePhase = lease.Phase") < abort.index(
        "FairCleanupFrameQualificationLease("
    )
    assert "FairFrameUnavailableProductionMetrics" not in source
    assert destroy.index(
        "FairAbortActiveFrameQualificationLeaseForSimulationDestroy(record)"
    ) < destroy.index("ReleaseIsolatedSimulationRecord(record")
