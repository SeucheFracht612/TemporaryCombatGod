from __future__ import annotations

import hashlib
import json
import sys
import threading
from copy import deepcopy
from dataclasses import replace
from typing import Any, Mapping, Sequence

import pytest
import soc_rl.stochastic_qualification_runner as qualification_runner_module

from soc_rl.agents import LEGAL_ACTION_SET_SCHEMA
from soc_rl.client import BridgeClient
from soc_rl.cli import main as cli_main
from soc_rl.engine_state import (
    ENGINE_STATE_HANDLE_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_SCHEMA,
    SANITIZED_TRANSITION_SCHEMA,
)
from soc_rl.env import BattleEnv
from soc_rl.fake_bridge import FakeBattle, make_server
from soc_rl.observation import AGENT_OBSERVATION_SCHEMA, policy_view
from soc_rl.qualification import SimulationQualificationConfig, SimulationQualifier
from soc_rl.stochastic import (
    CONTROLLER_REPRODUCIBLE,
    FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA,
    FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX,
    FAIR_STOCHASTIC_PROBE_SCHEMA,
    FAIR_STOCHASTIC_RNG_CONTROL_PROFILE,
    FAIR_STOCHASTIC_SETTLING_PROFILE,
    INDEPENDENT_CONTINUATION_SAMPLES,
    SEALED_COMPETITIVE,
    FairStochasticProbeResult,
    FairStochasticRuntimePreflight,
    canonical_fair_stochastic_runtime_identity_sha256,
    fair_stochastic_preflight_reference,
    fair_stochastic_runtime_identity,
    new_fair_stochastic_probe_id,
    validate_fair_stochastic_probe,
)
from soc_rl.stochastic_frame_qualification import (
    FairStochasticFrameQualificationAbortResult,
    FairStochasticFrameQualificationBeginResult,
    FairStochasticFrameQualificationCheckResult,
    FairStochasticFrameQualificationFinalizeResult,
    FairStochasticFrameQualificationLeaseCredentials,
    FrameQualificationPhase,
)
from soc_rl.stochastic_qualification import (
    FAIR_STOCHASTIC_QUALIFICATION_GATES,
    FileFairStochasticQualificationRegistry,
    fair_stochastic_runtime_is_evidence_eligible,
)
from soc_rl.stochastic_qualification_runner import (
    FAIR_STOCHASTIC_EXACT_SIMULATION_RUNTIME_BINDING_SCHEMA,
    FAIR_STOCHASTIC_QUALIFICATION_CORE_REPORT_SCHEMA,
    FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA,
    DistributionQualificationSpec,
    FairStochasticQualificationInput,
    FairStochasticQualificationPlan,
    FairStochasticQualificationRunner,
    QualificationOnlyFairStochasticBackend,
    build_exact_simulation_runtime_binding,
    canonical_qualification_action_sha256,
    canonical_sanitized_transition_sha256,
    canonical_fair_stochastic_qualification_run_report_sha256,
    load_fair_stochastic_qualification_run_report,
    load_fair_stochastic_qualification_input,
    validate_fair_stochastic_qualification_core_report,
    validate_fair_stochastic_qualification_run_report,
    validate_fair_stochastic_qualification_input,
    validate_exact_simulation_runtime_binding_document,
)


_FIXTURE_ID = "fair-stochastic-core-fixture"
_LATENT_VISIBILITY_INVENTORY_SHA256 = "f" * 64
_FIXTURE_OBSERVATION = deepcopy(dict(policy_view(FakeBattle().observe())))
_ATTACKER_TEAM_REF = _FIXTURE_OBSERVATION["battle"]["attacking_team_ref"]
_ATTACKER_TROOP_REF = _FIXTURE_OBSERVATION["turn"]["active_troop_ref"]
_ATTACKER_COMMANDER_REF = next(
    troop["commander_ref"]
    for troop in _FIXTURE_OBSERVATION["troops"]
    if troop["troop_ref"] == _ATTACKER_TROOP_REF
)


def _qualification_scope() -> dict[str, str]:
    return {
        "fixture_id": _FIXTURE_ID,
        "latent_visibility_inventory_sha256": (
            _LATENT_VISIBILITY_INVENTORY_SHA256
        ),
    }


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


@pytest.fixture(scope="module")
def exact_real_report() -> dict[str, Any]:
    server = make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with BridgeClient(port=server.server_address[1], timeout=30) as client:
            env = BattleEnv(client)
            env.reset(seed=1)
            report = SimulationQualifier(
                env,
                SimulationQualificationConfig(),
                fixture_id="fair-stochastic-core-fixture",
                run_id="fair-stochastic-exact-run",
            ).run()
    finally:
        server.shutdown()
        server.server_close()
    report["metadata"]["game"].update(
        {
            "version": "1.7.2+23766342",
            "unity_version": "2022.3.62f3",
            "runtime_platform": "LinuxPlayer-x86_64",
        }
    )
    report["metadata"]["bridge"].update(
        {"name": "SocRlBridge", "version": "0.5.3.3"}
    )
    report["runtime_evidence"] = {
        "kind": "real_game",
        "game_bound": True,
        "qualification_fixture": False,
        "real_game": True,
    }
    report["exact_replay_ready"] = True
    report["simulation_search_ready"] = True
    report["position_simulation_search_ready"] = True
    # Exact replay still cannot promote the separate competitive claims.
    report["stochastic_rng_sampling_qualified"] = False
    report["competitive_search_ready"] = False
    report["search_ready"] = False
    report["position_search_ready"] = False
    return report


def _runtime_wire(*, real_game: bool = True) -> dict[str, Any]:
    return {
        "schema": "soc-fair-stochastic-runtime/1",
        "game_version": "1.7.2+23766342" if real_game else "fake-game/1",
        "unity_version": "2022.3.62f3" if real_game else "fake-unity/1",
        "runtime_platform": "LinuxPlayer-x86_64" if real_game else "fake-python",
        "content_profile": "Releasable",
        "bridge_name": "SocRlBridge" if real_game else "FakeBridge",
        "bridge_version": "0.5.3.3",
        "adapter": "ReflectionSocGameAdapter" if real_game else "fake-adapter",
        "simulation_backend": (
            "claimed-server-battle-container" if real_game else "fake-inmemory"
        ),
        "game_bound": real_game,
        "qualification_fixture": not real_game,
        "real_game": real_game,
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


def _preflight(*, real_game: bool = True) -> FairStochasticRuntimePreflight:
    runtime = fair_stochastic_runtime_identity(_runtime_wire(real_game=real_game))
    return FairStochasticRuntimePreflight(
        simulation_id="socrl-sim-" + "1" * 32,
        preflight_id=FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX + "1" * 32,
        root_state_id="socrl-state-" + "2" * 32,
        root_state_binding_sha256="c" * 64,
        runtime_binding_epoch="runtime-epoch-1",
        runtime=runtime,
        runtime_identity_sha256=canonical_fair_stochastic_runtime_identity_sha256(
            runtime
        ),
        production_backend_available=False,
    )


def _exact_runtime_binding(
    report: Mapping[str, Any],
    preflight: FairStochasticRuntimePreflight,
) -> dict[str, Any]:
    runtime = preflight.runtime
    component_fields = (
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
    return {
        "schema": FAIR_STOCHASTIC_EXACT_SIMULATION_RUNTIME_BINDING_SCHEMA,
        "authority": "external_exact_simulation_qualifier",
        "execution": "real_game",
        "qualification_report_schema": report["schema"],
        "qualification_report_sha256": _digest(report),
        "fixture_id": report["fixture_id"],
        "qualification_run_id": report["metadata"]["run_id"],
        "runtime_identity_sha256": preflight.runtime_identity_sha256,
        "runtime_component_sha256": {
            field: getattr(runtime, field) for field in component_fields
        },
        "completed_at_utc": "2026-08-23T00:00:00Z",
    }


def _plan() -> FairStochasticQualificationPlan:
    action_sha256 = canonical_qualification_action_sha256(_actions()[0])
    transition_sha256 = _digest(_transition())
    return FairStochasticQualificationPlan(
        distribution_specs=(
            DistributionQualificationSpec(
                case_id="damage-bin-controller",
                sampling_mode=CONTROLLER_REPRODUCIBLE,
                action_sha256=action_sha256,
                bin_labels=("expected", "unmatched"),
                sanitized_transition_sha256_bins=(transition_sha256, None),
                expected_probability_ppm=(500_000, 500_000),
                minimum_samples=100,
                maximum_total_variation_ppm=20_000,
            ),
            DistributionQualificationSpec(
                case_id="damage-bin-sealed",
                sampling_mode=SEALED_COMPETITIVE,
                action_sha256=action_sha256,
                bin_labels=("expected", "unmatched"),
                sanitized_transition_sha256_bins=(transition_sha256, None),
                expected_probability_ppm=(500_000, 500_000),
                minimum_samples=100,
                maximum_total_variation_ppm=20_000,
            ),
        )
    )


def test_exact_runtime_binding_requires_matching_run_boundaries(
    exact_real_report: dict[str, Any],
) -> None:
    entry = _preflight()
    binding = build_exact_simulation_runtime_binding(
        exact_real_report,
        entry_preflight=entry,
        exit_preflight=_preflight(),
        completed_at_utc="2026-08-23T00:00:00Z",
    )
    assert binding == _exact_runtime_binding(exact_real_report, entry)

    changed_exit = replace(
        _preflight(),
        runtime_binding_epoch="runtime-epoch-changed",
    )
    with pytest.raises(ValueError, match="changed during qualification"):
        build_exact_simulation_runtime_binding(
            exact_real_report,
            entry_preflight=entry,
            exit_preflight=changed_exit,
        )


def test_exact_runtime_binding_rejects_non_real_game_boundary(
    exact_real_report: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="real-game preflights"):
        build_exact_simulation_runtime_binding(
            exact_real_report,
            entry_preflight=_preflight(real_game=False),
            exit_preflight=_preflight(real_game=False),
        )


def test_exact_binding_document_is_fully_checked_before_runtime_allocation(
    exact_real_report: dict[str, Any],
) -> None:
    binding = _exact_runtime_binding(exact_real_report, _preflight())
    assert validate_exact_simulation_runtime_binding_document(
        binding,
        exact_simulation_report=exact_real_report,
    ) == binding

    malformed = deepcopy(binding)
    malformed["runtime_component_sha256"]["settling_contract_sha256"] = "BAD"
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        validate_exact_simulation_runtime_binding_document(
            malformed,
            exact_simulation_report=exact_real_report,
        )


def _actions() -> tuple[dict[str, Any], ...]:
    return (
        {
            "type": "wait",
            "troop_ref": _ATTACKER_TROOP_REF,
            "team_ref": _ATTACKER_TEAM_REF,
        },
        {
            "type": "end_turn",
            "troop_ref": _ATTACKER_TROOP_REF,
            "team_ref": _ATTACKER_TEAM_REF,
        },
        {
            "type": "move",
            "troop_ref": _ATTACKER_TROOP_REF,
            "team_ref": _ATTACKER_TEAM_REF,
            "to": {"x": 1, "y": 0},
        },
        {
            "type": "attack",
            "troop_ref": _ATTACKER_TROOP_REF,
            "team_ref": _ATTACKER_TEAM_REF,
            "target": {"x": 2, "y": 0},
        },
        {
            "type": "use_troop_ability",
            "troop_ref": _ATTACKER_TROOP_REF,
            "team_ref": _ATTACKER_TEAM_REF,
            "ability_id": 12,
            "ability": "FakeFocusedStrike",
            "target": {"x": 2, "y": 0},
        },
        {
            "type": "cast_spell",
            "team_ref": _ATTACKER_TEAM_REF,
            "commander_ref": _ATTACKER_COMMANDER_REF,
            "spell_id": 7,
            "spell": "test-spell",
            "targets": [{"x": 1, "y": 0}],
        },
    )


def _observation() -> dict[str, Any]:
    return deepcopy(_FIXTURE_OBSERVATION)


def _transition() -> dict[str, Any]:
    return {
        "schema": SANITIZED_TRANSITION_SCHEMA,
        "observation": _observation(),
        "reward": 0.0,
        "reward_perspective_team_ref": _ATTACKER_TEAM_REF,
        "reward_perspective_role": "attacker",
        "terminated": False,
        "truncated": False,
        "accepted": True,
        "stale_action": False,
        "stale_reason": None,
    }


def _probe(actions: Sequence[Mapping[str, Any]]) -> FairStochasticProbeResult:
    transition = _transition()
    wire = {
        "schema": FAIR_STOCHASTIC_PROBE_SCHEMA,
        "simulation_id": _preflight().simulation_id,
        "probe_id": new_fair_stochastic_probe_id(),
        "sampling_mode": CONTROLLER_REPRODUCIBLE,
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "qualification_only": True,
        "competitive_usable": False,
        "real_game_qualified": False,
        "complete": True,
        "failure_code": None,
        "samples_per_action": _plan().samples_per_action,
        "branches": [
            {
                "action": deepcopy(dict(action)),
                "outcomes": [
                    {"transition": deepcopy(transition)}
                    for _ in range(_plan().samples_per_action)
                ],
            }
            for action in actions
        ],
        "diagnostics": {
            "source_unity_rng_unchanged": True,
            "source_instance_random_seed_ignored": True,
            "pre_deserialize_seed_scrubbing": True,
            "atomic_publication": True,
            "sentinel_manifest_complete": True,
            "sentinel_manifest_sha256": "d" * 64,
            "observed_sentinel_rejections": 0,
        },
    }
    return validate_fair_stochastic_probe(wire)


def test_distribution_projection_is_public_total_and_action_bound() -> None:
    transition = _probe(_actions()).branches[0].outcomes[0].transition
    assert canonical_sanitized_transition_sha256(transition) == _digest(_transition())

    spec = _plan().distribution_specs[0]
    with pytest.raises(ValueError, match="final null unmatched"):
        replace(
            spec,
            sanitized_transition_sha256_bins=(
                spec.sanitized_transition_sha256_bins[0],
                "f" * 64,
            ),
        )

    unbound = replace(spec, action_sha256="f" * 64)
    plan = replace(_plan(), distribution_specs=(unbound, *_plan().distribution_specs[1:]))
    with pytest.raises(ValueError, match="does not bind a qualification action"):
        FairStochasticQualificationRunner(_Backend(), plan=plan).run(
            _actions(),
            **_qualification_scope(),
            exact_simulation_report={},
        )


def test_qualification_input_artifact_owns_and_revalidates_preregistration(
    tmp_path: Any,
) -> None:
    artifact = FairStochasticQualificationInput(
        actions=_actions(),
        plan=_plan(),
        fixture_id=_FIXTURE_ID,
        latent_visibility_inventory_sha256=_LATENT_VISIBILITY_INVENTORY_SHA256,
    )
    parsed = validate_fair_stochastic_qualification_input(artifact.to_wire())
    assert parsed.plan == _plan()
    assert tuple(dict(action) for action in parsed.actions) == _actions()
    borrowed = parsed.actions
    borrowed[0]["team_ref"] = _FIXTURE_OBSERVATION["battle"][
        "defending_team_ref"
    ]
    assert parsed.actions[0]["team_ref"] == _ATTACKER_TEAM_REF

    spell = {
        "type": "cast_spell",
        "team_ref": _ATTACKER_TEAM_REF,
        "commander_ref": _ATTACKER_COMMANDER_REF,
        "spell_id": 7,
        "spell": "test-spell",
        "targets": [{"x": 1, "y": 2}],
    }
    complex_actions = (spell, _actions()[1])
    action_sha256 = canonical_qualification_action_sha256(spell)
    complex_plan = replace(
        _plan(),
        distribution_specs=tuple(
            replace(spec, action_sha256=action_sha256)
            for spec in _plan().distribution_specs
        ),
    )
    complex_artifact = FairStochasticQualificationInput(
        actions=complex_actions,
        plan=complex_plan,
        fixture_id=_FIXTURE_ID,
        latent_visibility_inventory_sha256=_LATENT_VISIBILITY_INVENTORY_SHA256,
    )
    assert isinstance(complex_artifact.actions[0]["targets"], list)
    assert complex_artifact.actions[0] == spell

    path = tmp_path / "fair-input.json"
    path.write_text(json.dumps(artifact.to_wire()), encoding="utf-8")
    assert load_fair_stochastic_qualification_input(path).to_wire() == artifact.to_wire()

    path.write_text('{"schema":"x","schema":"y"}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON object key"):
        load_fair_stochastic_qualification_input(path)


def test_qualification_cross_field_work_budget_fails_before_backend_work() -> None:
    sample_heavy = replace(_plan(), lifecycle_cycles=1_000)
    with pytest.raises(
        ValueError,
        match=(
            r"soc-fair-stochastic-qualification-work-budget/1 "
            r"sample_executions estimate .* exceeds 50000"
        ),
    ):
        FairStochasticQualificationInput(
            actions=_actions(),
            plan=sample_heavy,
            fixture_id=_FIXTURE_ID,
            latent_visibility_inventory_sha256=(
                _LATENT_VISIBILITY_INVENTORY_SHA256
            ),
        )

    settle_heavy = replace(_plan(), settle_pass_limit=600)
    with pytest.raises(
        ValueError,
        match=(
            r"soc-fair-stochastic-qualification-work-budget/1 "
            r"settle_pass_executions estimate .* exceeds 5000000"
        ),
    ):
        FairStochasticQualificationInput(
            actions=_actions(),
            plan=settle_heavy,
            fixture_id=_FIXTURE_ID,
            latent_visibility_inventory_sha256=(
                _LATENT_VISIBILITY_INVENTORY_SHA256
            ),
        )

    capture_heavy = replace(_plan(), frame_checks=13_000)
    with pytest.raises(
        ValueError,
        match=(
            r"soc-fair-stochastic-qualification-work-budget/1 "
            r"stability_captures estimate .* exceeds 50000"
        ),
    ):
        FairStochasticQualificationInput(
            actions=_actions(),
            plan=capture_heavy,
            fixture_id=_FIXTURE_ID,
            latent_visibility_inventory_sha256=(
                _LATENT_VISIBILITY_INVENTORY_SHA256
            ),
        )


def test_qualification_work_estimate_accounts_for_semantic_identity_execution() -> None:
    assert qualification_runner_module._qualification_work_estimate(
        _plan(),
        action_count=len(_actions()),
    ) == {
        "sample_executions": 8_924,
        "settle_pass_executions": 2_284_544,
        "stability_captures": 116,
        "measurement_rows": 8_324,
    }


def _resources() -> dict[str, int]:
    return {
        "server_battles": 1,
        "snapshots": 1,
        "continuations": 0,
        "subscribers": 0,
        "tickables": 0,
        "late_tickables": 0,
        "dispatch_queue_entries": 0,
        "registry_entries": 0,
        "opaque_identity_active_bindings": 0,
        "opaque_identity_retired_bindings": 0,
        "opaque_identity_issued_bindings": 0,
        "opaque_identity_estimated_owned_bytes": 4096,
        "checkpoint_bytes": 0,
        "inflight_operations": 0,
    }


def _production_lifecycle_metrics(*, activity: int) -> dict[str, int]:
    return {
        "active_sessions": 0,
        "active_continuations": 0,
        "request_ledger_entries": 0,
        "request_ledger_bytes": 0,
        "active_checkpoint_bytes": 0,
        "inflight_operations": 0,
        "session_tombstone_count": activity,
        "session_tombstone_capacity": 4096,
        "session_tombstone_insertions": activity,
        "session_tombstone_evictions": 0,
        "session_already_absent_hits": activity,
        "session_authority_mismatch_rejects": 0,
        "request_tombstone_count": 0,
        "request_tombstone_high_water": min(activity, 16),
        "request_tombstone_capacity_per_session": 4096,
        "request_tombstone_insertions": activity * 2,
        "request_tombstone_evictions": 0,
        "request_already_absent_hits": activity * 2,
        "request_authority_mismatch_rejects": 0,
        "continuation_tombstone_count": 0,
        "continuation_tombstone_high_water": min(activity, 16),
        "continuation_tombstone_capacity_per_session": 4096,
        "continuation_tombstone_insertions": activity,
        "continuation_tombstone_evictions": 0,
        "continuation_already_absent_hits": activity,
        "continuation_authority_mismatch_rejects": 0,
        "high_water_active_sessions": 1 if activity else 0,
        "high_water_active_continuations": 1 if activity else 0,
        "high_water_checkpoint_bytes": 1024 if activity else 0,
        "high_water_inflight_operations": 1 if activity else 0,
        "compacted_terminal_request_count": 0,
        "total_branch_requests": activity * 2,
        "total_samples": activity * 2,
        "ownership_mismatch_rejections": 0,
    }


def _policy_artifacts(mode: str) -> list[dict[str, Any]]:
    observation = _observation()
    transition = _transition()
    legal = {
        "schema": LEGAL_ACTION_SET_SCHEMA,
        "actions": list(_actions()),
        "spell_actions": [],
        "complete": True,
        "incomplete_reasons": [],
    }
    branch = {
        "schema": FAIR_STOCHASTIC_BRANCH_SCHEMA,
        "sampling_mode": mode,
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "branches": [
            {"action": action, "outcomes": [deepcopy(transition)]}
            for action in _actions()
        ],
    }
    payloads = (
        ("agent_observation", observation),
        ("legal_action_set", legal),
        ("sanitized_transition", transition),
        ("fair_branch_result", branch),
    )
    return [
        {
            "case_id": f"policy-{mode}-{index}",
            "sampling_mode": mode,
            "kind": kind,
            "payload": payload,
            "payload_sha256": _digest(payload),
        }
        for index, (kind, payload) in enumerate(payloads)
    ]


def _core_report(
    *,
    run_id: str,
    preflight: FairStochasticRuntimePreflight,
    plan: FairStochasticQualificationPlan,
) -> dict[str, Any]:
    stable = "1" * 64
    resources = _resources()
    measurements: dict[str, Any] = {
        "rng_executed_channel_totals": {
            mode: {
                "unity_random": 1,
                "instance_random_seed": 1,
                "system_random": 0,
                "ambient_helper": 0,
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
        },
        "rng_callsites": [
            {
                "callsite_id": f"{channel}-{mode}",
                "sampling_mode": mode,
                "channel": channel,
                "executions": 4,
                "sandboxed_executions": 4,
                "source_stream_executions": 0,
                "manifest_sha256": "d" * 64,
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
            for channel in ("unity_random", "instance_random_seed")
        ],
        "hidden_source_pairs": [
            {
                "case_id": f"hidden-{mode}-{index}",
                "sampling_mode": mode,
                "left_source_state_sha256": f"{index + 2:x}" * 64,
                "right_source_state_sha256": f"{index + 4:x}" * 64,
                "controller_coordinate_sha256": "8" * 64,
                "left_public_samples_sha256": stable,
                "right_public_samples_sha256": stable,
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
            for index in range(2)
        ],
        "sibling_streams": [
            {
                "case_id": f"sibling-{mode}",
                "sampling_mode": mode,
                "action_sha256": _digest(_actions()[0]),
                "sample_index": 0,
                "baseline_transition_sha256": stable,
                "permuted_transition_sha256": stable,
                "augmented_transition_sha256": stable,
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
        ],
        "reproducibility": [
            {
                "case_id": f"replay-{index}",
                "sampling_mode": CONTROLLER_REPRODUCIBLE,
                "depth": plan.trajectory_depth,
                "first_public_tree_sha256": stable,
                "second_public_tree_sha256": stable,
                "first_complete_tree_sha256": "2" * 64,
                "second_complete_tree_sha256": "2" * 64,
            }
            for index in range(plan.trajectory_repeats)
        ],
        "mode_contract_trials": [
            {
                "case_id": "sealed-no-controller-seed",
                "sampling_mode": SEALED_COMPETITIVE,
                "controller_seed_supplied": False,
                "result_code": "accepted",
                "published_results": 1,
                "secret_fields_emitted": 0,
            },
            {
                "case_id": "sealed-controller-seed-rejected",
                "sampling_mode": SEALED_COMPETITIVE,
                "controller_seed_supplied": True,
                "result_code": "controller_seed_forbidden",
                "published_results": 0,
                "secret_fields_emitted": 0,
            },
        ],
        "distributions": [
            {
                "case_id": spec.case_id,
                "sampling_mode": spec.sampling_mode,
                "action_sha256": spec.action_sha256,
                "outcome_projection": spec.outcome_projection,
                "bin_labels": list(spec.bin_labels),
                "sanitized_transition_sha256_bins": list(
                    spec.sanitized_transition_sha256_bins
                ),
                "observed_counts": [50, 50],
                "preregistration_sha256": _digest(spec.to_wire()),
            }
            for spec in plan.distribution_specs
        ],
        "continuations": [
            {
                "case_id": f"continuation-{repeat}",
                "sampling_mode": mode,
                "depth": depth,
                "first_serialized_sha256": stable,
                "replayed_serialized_sha256": stable,
                "first_unity_rng_sha256": "2" * 64,
                "replayed_unity_rng_sha256": "2" * 64,
                "first_instance_rng_sha256": "3" * 64,
                "replayed_instance_rng_sha256": "3" * 64,
                "first_bacteria_sha256": "4" * 64,
                "replayed_bacteria_sha256": "4" * 64,
                "first_public_sha256": "5" * 64,
                "replayed_public_sha256": "5" * 64,
                "settle_hashes": ["6" * 64, "6" * 64],
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
            for repeat in range(plan.trajectory_repeats)
            for depth in range(1, plan.trajectory_depth + 1)
        ],
        "synchronous_quiescence_diagnostics": [
            {
                "case_id": f"quiescence-{mode}-{phase}",
                "sampling_mode": mode,
                "phase": phase,
                "state_hashes": [stable] * plan.frame_checks,
                "reactive_queue_depths": [1, 0],
                "non_simulation_tick_count": 0,
                "shared_dispatch_messages": 0,
                "settle_passes": 2,
                "settle_limit": plan.settle_pass_limit,
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
            for phase in ("idle", "post_action")
        ],
        "lifecycle": [
            {
                "case_id": f"lifecycle-{mode}",
                "sampling_mode": mode,
                "cycles_completed": plan.lifecycle_cycles,
                "visited_nodes": plan.tree_max_nodes,
                "max_depth_reached": plan.tree_depth,
                "branching_reached": plan.tree_branching,
                "malformed_rollbacks_attempted": 3,
                "malformed_rollbacks_succeeded": 3,
                "lost_ack_retries_attempted": 3,
                "lost_ack_retries_succeeded": 3,
                "resources_before": deepcopy(resources),
                "resources_after": deepcopy(resources),
                "production_lifecycle_before": _production_lifecycle_metrics(
                    activity=0
                ),
                "production_lifecycle_after": _production_lifecycle_metrics(
                    activity=plan.lifecycle_cycles
                ),
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
        ],
        "live_safety": [
            {
                "case_id": f"live-{mode}",
                "sampling_mode": mode,
                "before_complete_state_sha256": stable,
                "after_complete_state_sha256": stable,
                "before_unity_rng_sha256": "2" * 64,
                "after_unity_rng_sha256": "2" * 64,
                "before_render_state_sha256": "3" * 64,
                "after_render_state_sha256": "3" * 64,
                "shared_dispatch_messages": 0,
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
        ],
        "atomicity": [
            {
                "case_id": f"atomic-{mode}-{fault}",
                "sampling_mode": mode,
                "fault": fault,
                "before_state_sha256": stable,
                "after_state_sha256": stable,
                "resources_before": deepcopy(resources),
                "resources_after": deepcopy(resources),
                "published_results": 0,
                "orphaned_resources": 0,
                "production_lifecycle_before": _production_lifecycle_metrics(
                    activity=0
                ),
                "production_lifecycle_after": _production_lifecycle_metrics(
                    activity=1
                ),
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
            for fault in plan.failure_injections
        ],
        "policy_artifacts": [
            artifact
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
            for artifact in _policy_artifacts(mode)
        ],
        "semantic_identity_pairs": [
            {
                "case_id": f"opaque-rekey-{mode}",
                "sampling_mode": mode,
                "normalization_schema": "soc-policy-semantic-normalization/1",
                "independent_identity_roots": True,
                "left_raw_bundle_sha256": "1" * 64,
                "right_raw_bundle_sha256": "2" * 64,
                "left_opaque_reference_set_sha256": "3" * 64,
                "right_opaque_reference_set_sha256": "4" * 64,
                "left_normalized_observation_sha256": "5" * 64,
                "right_normalized_observation_sha256": "5" * 64,
                "left_normalized_legal_actions_sha256": "6" * 64,
                "right_normalized_legal_actions_sha256": "6" * 64,
                "left_normalized_transitions_sha256": "7" * 64,
                "right_normalized_transitions_sha256": "7" * 64,
            }
            for mode in (CONTROLLER_REPRODUCIBLE, SEALED_COMPETITIVE)
        ],
    }
    return {
        "schema": FAIR_STOCHASTIC_QUALIFICATION_CORE_REPORT_SCHEMA,
        "qualification_run_id": run_id,
        "fixture_id": _FIXTURE_ID,
        "latent_visibility_inventory_sha256": (
            _LATENT_VISIBILITY_INVENTORY_SHA256
        ),
        "simulation_id": preflight.simulation_id,
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "qualification_only": True,
        "competitive_usable": False,
        "production_handles_published": False,
        "preflight": fair_stochastic_preflight_reference(preflight),
        "plan": plan.to_wire(),
        "actions": list(_actions()),
        "phase_bindings": [
            {
                "phase": phase,
                "runtime_identity_sha256": preflight.runtime_identity_sha256,
                "runtime_binding_epoch": preflight.runtime_binding_epoch,
            }
            for phase in (
                "entry",
                *FAIR_STOCHASTIC_QUALIFICATION_GATES,
                "exit",
            )
        ],
        "measurements": measurements,
    }


def _frame_terminal_metrics(
    *,
    active: int,
    tombstones: int = 0,
    already_absent_hits: int = 0,
) -> dict[str, int]:
    return {
        "active_leases": active,
        "tombstone_count": tombstones,
        "tombstone_capacity": 4096,
        "tombstone_insertions": tombstones,
        "tombstone_evictions": 0,
        "already_absent_hits": already_absent_hits,
        "authority_mismatch_rejections": 0,
        "high_water_active_leases": 1,
    }


class _Backend:
    def __init__(
        self,
        *,
        real_game: bool = True,
        mutate: Any = None,
        pending_checks: bool = True,
    ) -> None:
        self.preflight = _preflight(real_game=real_game)
        self.mutate = mutate
        self.pending_checks = pending_checks
        self.probe_calls = 0
        self.core_calls = 0
        self.frame_calls: dict[str, int] = {
            "begin": 0,
            "check": 0,
            "finalize": 0,
            "abort": 0,
        }
        self._frame_states: dict[str, dict[str, Any]] = {}

    def qualification_runtime_preflight(self) -> FairStochasticRuntimePreflight:
        return self.preflight

    def qualification_probe(
        self,
        actions: Sequence[Mapping[str, Any]],
        *,
        controller_seed: bytearray,
        samples_per_action: int,
    ) -> FairStochasticProbeResult:
        assert any(controller_seed)
        assert samples_per_action == _plan().samples_per_action
        self.probe_calls += 1
        return _probe(actions)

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
        assert any(controller_seed)
        assert tuple(actions) == _actions()
        assert fixture_id == _FIXTURE_ID
        assert (
            latent_visibility_inventory_sha256
            == _LATENT_VISIBILITY_INVENTORY_SHA256
        )
        self.core_calls += 1
        report = _core_report(
            run_id=qualification_run_id,
            preflight=preflight,
            plan=plan,
        )
        if self.mutate is not None:
            self.mutate(report)
        return report

    def qualification_frame_begin(
        self,
        *,
        qualification_run_id: str,
        preflight: FairStochasticRuntimePreflight,
        actions: Sequence[Mapping[str, Any]],
        sampling_mode: str,
        phase: FrameQualificationPhase,
        controller_seed: bytearray | None,
        required_check_count: int,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
    ) -> FairStochasticFrameQualificationBeginResult:
        del qualification_run_id
        assert preflight == self.preflight
        assert tuple(actions) == _actions()
        assert required_check_count == _plan().frame_checks
        if sampling_mode == CONTROLLER_REPRODUCIBLE:
            assert controller_seed is not None and any(controller_seed)
        else:
            assert controller_seed is None
        self.frame_calls["begin"] += 1
        state = self._frame_states.get(credentials.lease_id)
        if state is None:
            state = {
                "phase": phase,
                "begin_frame": 1_000 + 100 * len(self._frame_states),
                "required": required_check_count,
                "accepted": 0,
                "pending": set(),
                "checks": {},
                "finalized": False,
                "aborted": False,
            }
            self._frame_states[credentials.lease_id] = state
        assert state["phase"] == phase
        assert state["required"] == required_check_count
        return FairStochasticFrameQualificationBeginResult(
            simulation_id=self.preflight.simulation_id,
            lease_id=credentials.lease_id,
            phase=phase,
            status="holding",
            required_check_count=required_check_count,
            accepted_check_count=0,
            begin_frame_count=state["begin_frame"],
            cleanup_complete=False,
            terminal_cache_metrics=_frame_terminal_metrics(active=1),
        )

    def qualification_frame_check(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        expected_check_index: int,
        required_check_count: int,
        previous_frame_count: int,
    ) -> FairStochasticFrameQualificationCheckResult:
        self.frame_calls["check"] += 1
        state = self._frame_states[credentials.lease_id]
        assert state["phase"] == phase
        assert state["required"] == required_check_count
        cached = state["checks"].get(expected_check_index)
        if cached is not None:
            return cached
        if self.pending_checks and expected_check_index not in state["pending"]:
            state["pending"].add(expected_check_index)
            return FairStochasticFrameQualificationCheckResult(
                simulation_id=self.preflight.simulation_id,
                lease_id=credentials.lease_id,
                phase=phase,
                status="pending_frame_advance",
                check_index=expected_check_index,
                frame_count=previous_frame_count,
                frame_counter_wrapped=False,
                accepted_check_count=expected_check_index - 1,
                reactive_queue_depth=None,
                shared_dispatch_queue_depth=None,
                complete_engine_state_unchanged=False,
                queues_empty=False,
                runtime_binding_unchanged=False,
                live_state_unchanged=False,
                topology_unchanged=False,
            )
        result = FairStochasticFrameQualificationCheckResult(
            simulation_id=self.preflight.simulation_id,
            lease_id=credentials.lease_id,
            phase=phase,
            status="accepted",
            check_index=expected_check_index,
            frame_count=state["begin_frame"] + expected_check_index,
            frame_counter_wrapped=False,
            accepted_check_count=expected_check_index,
            reactive_queue_depth=0,
            shared_dispatch_queue_depth=0,
            complete_engine_state_unchanged=True,
            queues_empty=True,
            runtime_binding_unchanged=True,
            live_state_unchanged=True,
            topology_unchanged=True,
        )
        state["accepted"] = expected_check_index
        state["checks"][expected_check_index] = result
        return result

    def qualification_frame_finalize(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        required_check_count: int,
    ) -> FairStochasticFrameQualificationFinalizeResult:
        self.frame_calls["finalize"] += 1
        state = self._frame_states[credentials.lease_id]
        assert state["phase"] == phase
        assert state["accepted"] == required_check_count
        state["finalized"] = True
        before = _production_lifecycle_metrics(activity=0)
        after = _production_lifecycle_metrics(activity=1)
        return FairStochasticFrameQualificationFinalizeResult(
            simulation_id=self.preflight.simulation_id,
            lease_id=credentials.lease_id,
            phase=phase,
            result_code="finalized",
            finalized=True,
            already_absent=False,
            required_check_count=required_check_count,
            accepted_check_count=required_check_count,
            distinct_frame_count=required_check_count + 1,
            begin_frame_count=state["begin_frame"],
            last_frame_count=state["begin_frame"] + required_check_count,
            frame_counter_wrapped=False,
            reactive_queue_depth=0,
            shared_dispatch_queue_depth=0,
            complete_engine_state_unchanged=True,
            queues_empty=True,
            runtime_binding_unchanged=True,
            live_state_unchanged=True,
            topology_unchanged=True,
            continuation_observe_count=1,
            continuation_legal_actions_count=1,
            continuation_release_count=1,
            branch_commit_count=1,
            branch_rollback_count=1,
            session_release_count=1,
            idempotent_retry_count=1,
            cleanup_complete=True,
            production_lifecycle_before=before,
            production_lifecycle_after=after,
            terminal_cache_metrics=_frame_terminal_metrics(
                active=0,
                tombstones=1,
            ),
        )

    def qualification_frame_abort(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
    ) -> FairStochasticFrameQualificationAbortResult:
        self.frame_calls["abort"] += 1
        state = self._frame_states.get(credentials.lease_id)
        already_absent = bool(
            state is None or state["finalized"] or state["aborted"]
        )
        if state is not None:
            assert state["phase"] == phase
            state["aborted"] = True
        return FairStochasticFrameQualificationAbortResult(
            simulation_id=self.preflight.simulation_id,
            lease_id=credentials.lease_id,
            phase=phase,
            result_code="already_absent" if already_absent else "aborted",
            aborted=not already_absent,
            already_absent=already_absent,
            cleanup_complete=True,
            terminal_cache_metrics=_frame_terminal_metrics(
                active=0,
                tombstones=1,
                already_absent_hits=1 if already_absent else 0,
            ),
        )


class _LostAckBackend(_Backend):
    def __init__(self) -> None:
        super().__init__()
        self.lost_ack_operations: set[str] = set()

    def _lose_first_ack(self, operation: str, result: Any) -> Any:
        if operation not in self.lost_ack_operations:
            self.lost_ack_operations.add(operation)
            raise ConnectionError("synthetic lost acknowledgement")
        return result

    def qualification_frame_begin(self, **kwargs: Any) -> Any:
        return self._lose_first_ack(
            "begin", super().qualification_frame_begin(**kwargs)
        )

    def qualification_frame_check(self, **kwargs: Any) -> Any:
        return self._lose_first_ack(
            "check", super().qualification_frame_check(**kwargs)
        )

    def qualification_frame_finalize(self, **kwargs: Any) -> Any:
        return self._lose_first_ack(
            "finalize", super().qualification_frame_finalize(**kwargs)
        )

    def qualification_frame_abort(self, **kwargs: Any) -> Any:
        return self._lose_first_ack(
            "abort", super().qualification_frame_abort(**kwargs)
        )


class _PendingForeverBackend(_Backend):
    def qualification_frame_check(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        expected_check_index: int,
        required_check_count: int,
        previous_frame_count: int,
    ) -> FairStochasticFrameQualificationCheckResult:
        del required_check_count
        self.frame_calls["check"] += 1
        return FairStochasticFrameQualificationCheckResult(
            simulation_id=self.preflight.simulation_id,
            lease_id=credentials.lease_id,
            phase=phase,
            status="pending_frame_advance",
            check_index=expected_check_index,
            frame_count=previous_frame_count,
            frame_counter_wrapped=False,
            accepted_check_count=expected_check_index - 1,
            reactive_queue_depth=None,
            shared_dispatch_queue_depth=None,
            complete_engine_state_unchanged=False,
            queues_empty=False,
            runtime_binding_unchanged=False,
            live_state_unchanged=False,
            topology_unchanged=False,
        )


class _FailedCheckProofBackend(_Backend):
    def qualification_frame_check(self, **kwargs: Any) -> Any:
        result = super().qualification_frame_check(**kwargs)
        if result.status != "accepted":
            return result
        return replace(
            result,
            reactive_queue_depth=1,
            complete_engine_state_unchanged=False,
            queues_empty=False,
            runtime_binding_unchanged=False,
            live_state_unchanged=False,
            topology_unchanged=False,
        )


class _ProofFailureBackend(_Backend):
    def qualification_frame_finalize(self, **kwargs: Any) -> Any:
        finalized = super().qualification_frame_finalize(**kwargs)
        return replace(
            finalized,
            result_code="proof_failed",
            finalized=False,
            reactive_queue_depth=None,
            shared_dispatch_queue_depth=None,
            complete_engine_state_unchanged=False,
            queues_empty=False,
            runtime_binding_unchanged=False,
            live_state_unchanged=False,
            topology_unchanged=False,
        )


class _CleanupRetryBackend(_Backend):
    def __init__(self) -> None:
        super().__init__(pending_checks=False)
        self._cleanup_attempts: dict[str, int] = {}

    def qualification_frame_finalize(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
        required_check_count: int,
    ) -> FairStochasticFrameQualificationFinalizeResult:
        self.frame_calls["finalize"] += 1
        state = self._frame_states[credentials.lease_id]
        return FairStochasticFrameQualificationFinalizeResult(
            simulation_id=self.preflight.simulation_id,
            lease_id=credentials.lease_id,
            phase=phase,
            result_code="cleanup_failed",
            finalized=False,
            already_absent=False,
            required_check_count=required_check_count,
            accepted_check_count=required_check_count,
            distinct_frame_count=required_check_count + 1,
            begin_frame_count=state["begin_frame"],
            last_frame_count=state["begin_frame"] + required_check_count,
            frame_counter_wrapped=False,
            reactive_queue_depth=None,
            shared_dispatch_queue_depth=None,
            complete_engine_state_unchanged=False,
            queues_empty=False,
            runtime_binding_unchanged=False,
            live_state_unchanged=False,
            topology_unchanged=False,
            continuation_observe_count=0,
            continuation_legal_actions_count=0,
            continuation_release_count=0,
            branch_commit_count=0,
            branch_rollback_count=0,
            session_release_count=0,
            idempotent_retry_count=0,
            cleanup_complete=False,
            production_lifecycle_before=None,
            production_lifecycle_after=None,
            terminal_cache_metrics=_frame_terminal_metrics(active=1),
        )

    def qualification_frame_abort(
        self,
        *,
        credentials: FairStochasticFrameQualificationLeaseCredentials,
        phase: FrameQualificationPhase,
    ) -> FairStochasticFrameQualificationAbortResult:
        self.frame_calls["abort"] += 1
        attempts = self._cleanup_attempts.get(credentials.lease_id, 0) + 1
        self._cleanup_attempts[credentials.lease_id] = attempts
        if attempts == 1:
            return FairStochasticFrameQualificationAbortResult(
                simulation_id=self.preflight.simulation_id,
                lease_id=credentials.lease_id,
                phase=phase,
                result_code="cleanup_failed",
                aborted=False,
                already_absent=False,
                cleanup_complete=False,
                terminal_cache_metrics=_frame_terminal_metrics(active=1),
            )
        self._frame_states[credentials.lease_id]["aborted"] = True
        return FairStochasticFrameQualificationAbortResult(
            simulation_id=self.preflight.simulation_id,
            lease_id=credentials.lease_id,
            phase=phase,
            result_code="aborted" if attempts == 2 else "already_absent",
            aborted=attempts == 2,
            already_absent=attempts > 2,
            cleanup_complete=True,
            terminal_cache_metrics=_frame_terminal_metrics(
                active=0,
                tombstones=1,
                already_absent_hits=max(0, attempts - 2),
            ),
        )


def test_runner_keeps_frame_evidence_closed_without_production_handles(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _Backend()
    assert isinstance(backend, QualificationOnlyFairStochasticBackend)
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
        controller_seed=bytes(range(32)),
        qualification_run_id="socrl-fair-qualification-" + "1" * 32,
    )

    assert backend.probe_calls == 3
    assert backend.core_calls == 1
    assert report.document["schema"] == FAIR_STOCHASTIC_QUALIFICATION_RUN_REPORT_SCHEMA
    assert report.all_gates_passed is True
    assert report.evidence_candidate_eligible is True
    frame_gate = report.document["gates"]["isolation_and_settling"]
    assert frame_gate["passed"] is True
    assert tuple(frame_gate["reason_codes"]) == ()
    assert dict(frame_gate["measurement_counts"]) == {
        "across_frame_accepted_checks": 4 * _plan().frame_checks,
        "across_frame_rows": 4,
        "synchronous_diagnostic_rows": 4,
    }
    assert report.document["authorizing_evidence_created"] is False
    assert report.document["registry_modified"] is False
    assert report.document["core_report"]["production_handles_published"] is False
    assert tuple(report.document["gates"]) == FAIR_STOCHASTIC_QUALIFICATION_GATES
    assert report.report_sha256 == canonical_fair_stochastic_qualification_run_report_sha256(
        report.to_dict()
    )
    encoded = json.dumps(report.to_dict(), sort_keys=True)
    assert "lease_id" not in encoded
    assert "cleanup_capability" not in encoded
    assert "root_state_id" not in encoded
    assert "socrl-fair-frame-lease-" not in encoded
    assert "socrl-fair-frame-cleanup-" not in encoded
    assert FileFairStochasticQualificationRegistry().evidence == ()


def test_frame_runner_accepts_same_frame_pending_without_counting_it(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _Backend(pending_checks=True)
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )

    assert report.document["gates"]["isolation_and_settling"]["passed"] is True
    assert backend.frame_calls["check"] == 4 * _plan().frame_checks * 3
    assert all(
        len(row["accepted_checks"]) == _plan().frame_checks
        for row in report.document["frame_qualification"]
    )


def test_frame_runner_recovers_lost_ack_for_every_owner_bound_rpc(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _LostAckBackend()
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )

    assert backend.lost_ack_operations == {"begin", "check", "finalize", "abort"}
    assert report.document["gates"]["isolation_and_settling"]["passed"] is True
    assert all(
        row["begin_replay_verified"]
        and row["check_replays_verified"]
        and row["finalize_replay_verified"]
        and row["abort_replay_verified"]
        for row in report.document["frame_qualification"]
    )


def test_frame_runner_timeout_is_fast_deterministic_and_fails_closed(
    exact_real_report: dict[str, Any], monkeypatch: Any
) -> None:
    backend = _PendingForeverBackend()
    monkeypatch.setattr(
        qualification_runner_module,
        "MAX_FRAME_QUALIFICATION_POLL_ATTEMPTS",
        1,
    )
    monkeypatch.setattr(
        qualification_runner_module.time,
        "monotonic",
        lambda: 1.0,
    )
    monkeypatch.setattr(
        qualification_runner_module.time,
        "sleep",
        lambda _seconds: None,
    )
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )

    frame_rows = report.document["frame_qualification"]
    assert backend.frame_calls["check"] == 4
    assert all(row["failure_code"] == "insufficient_frames" for row in frame_rows)
    assert all(row["accepted_checks"] == () for row in frame_rows)
    assert all(row["cleanup_complete"] for row in frame_rows)
    assert report.document["gates"]["isolation_and_settling"]["passed"] is False


def test_frame_measurement_failure_is_valid_data_but_closes_isolation_gate(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _FailedCheckProofBackend()
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )

    gate = report.document["gates"]["isolation_and_settling"]
    assert gate["passed"] is False
    assert any(
        reason.startswith("across_frame_check_proof_failed:")
        for reason in gate["reason_codes"]
    )
    assert all(
        row["failure_code"] is None and row["cleanup_complete"]
        for row in report.document["frame_qualification"]
    )
    assert report.document["evidence_candidate_eligible"] is False


def test_frame_proof_failure_is_cleaned_but_never_promoted(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _ProofFailureBackend()
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )

    assert all(
        row["failure_code"] == "proof_failed" and row["cleanup_complete"]
        for row in report.document["frame_qualification"]
    )
    assert report.document["gates"]["isolation_and_settling"]["passed"] is False
    assert report.document["authorizing_evidence_created"] is False


def test_frame_cleanup_failure_retains_authority_for_abort_retry(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _CleanupRetryBackend()
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )

    assert all(attempts == 2 for attempts in backend._cleanup_attempts.values())
    assert all(
        row["failure_code"] == "cleanup_failed" and row["cleanup_complete"]
        for row in report.document["frame_qualification"]
    )
    assert report.document["gates"]["isolation_and_settling"]["passed"] is False


@pytest.mark.parametrize("legacy_version", ("1", "2"))
def test_core_report_v3_explicitly_rejects_legacy_schemas(
    legacy_version: str,
) -> None:
    preflight = _preflight()
    run_id = "socrl-fair-qualification-" + "1" * 32
    core = _core_report(run_id=run_id, preflight=preflight, plan=_plan())
    core["schema"] = (
        f"soc-fair-stochastic-qualification-core-report/{legacy_version}"
    )
    with pytest.raises(ValueError, match="core.schema"):
        validate_fair_stochastic_qualification_core_report(
            core,
            qualification_run_id=run_id,
            fixture_id=_FIXTURE_ID,
            latent_visibility_inventory_sha256=(
                _LATENT_VISIBILITY_INVENTORY_SHA256
            ),
            simulation_id=preflight.simulation_id,
            preflight=preflight,
            plan=_plan(),
            actions=_actions(),
        )


def test_run_report_v3_explicitly_rejects_legacy_schemas(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _Backend(pending_checks=False)
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )
    for legacy_version in ("1", "2"):
        legacy = report.to_dict()
        legacy["schema"] = (
            f"soc-fair-stochastic-qualification-run-report/{legacy_version}"
        )
        with pytest.raises(ValueError, match="report.schema"):
            validate_fair_stochastic_qualification_run_report(legacy)


def test_fake_runtime_is_explicitly_ineligible_and_never_executes_trials(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _Backend(real_game=False)
    assert fair_stochastic_runtime_is_evidence_eligible(backend.preflight.runtime) is False
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(), **_qualification_scope(), exact_simulation_report=exact_real_report
    )

    assert report.document["execution_status"] == "ineligible_runtime"
    assert report.document["scope"]["execution"] == "non_real_game"
    assert report.document["probe_runs"] == ()
    assert report.document["core_report"] is None
    assert backend.probe_calls == 0
    assert backend.core_calls == 0
    assert report.all_gates_passed is False
    assert report.evidence_candidate_eligible is False
    assert all(
        "runtime_not_real_game_eligible" in result["reason_codes"]
        for result in report.document["gates"].values()
    )


def test_atomic_settle_accepts_changing_prefix_and_requires_stable_tail(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _Backend(
        mutate=lambda core: core["measurements"]["continuations"][0].__setitem__(
            "settle_hashes", ["9" * 64, "6" * 64, "6" * 64]
        )
    )
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )

    assert report.document["gates"]["complete_state_continuation"]["passed"] is True


@pytest.mark.parametrize(
    ("measurement", "field"),
    (
        ("lifecycle", "active_sessions"),
        ("atomicity", "request_ledger_bytes"),
    ),
)
def test_production_lifecycle_resources_must_return_to_zero(
    exact_real_report: dict[str, Any], measurement: str, field: str
) -> None:
    backend = _Backend(
        mutate=lambda core: core["measurements"][measurement][0][
            "production_lifecycle_after"
        ].__setitem__(field, 1)
    )
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )

    gate = "tree_lifecycle_stress" if measurement == "lifecycle" else "atomicity"
    assert report.document["gates"][gate]["passed"] is False
    assert any(
        "production_resource_retained" in reason
        for reason in report.document["gates"][gate]["reason_codes"]
    )


def test_production_tombstone_capacity_is_validated_before_gate_derivation(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _Backend(
        mutate=lambda core: core["measurements"]["lifecycle"][0][
            "production_lifecycle_after"
        ].__setitem__("session_tombstone_count", 4097)
    )
    with pytest.raises(ValueError, match="session_tombstone_count exceeds capacity"):
        FairStochasticQualificationRunner(backend, plan=_plan()).run(
            _actions(),
            **_qualification_scope(),
            exact_simulation_report=exact_real_report,
            exact_simulation_runtime_binding=_exact_runtime_binding(
                exact_real_report, backend.preflight
            ),
        )


def test_real_runtime_rejects_legacy_exact_report_without_complete_binding(
    exact_real_report: dict[str, Any],
) -> None:
    backend = _Backend()
    with pytest.raises(ValueError, match="requires a complete exact-simulation"):
        FairStochasticQualificationRunner(backend, plan=_plan()).run(
            _actions(), **_qualification_scope(), exact_simulation_report=exact_real_report
        )
    assert backend.probe_calls == 0
    assert backend.core_calls == 0


@pytest.mark.parametrize(
    "field",
    (
        "content_addon_manifest_sha256",
        "mod_harmony_topology_sha256",
        "native_runtime_manifest_sha256",
        "runtime_topology_sha256",
    ),
)
def test_exact_evidence_cannot_cross_content_mod_or_topology_identity(
    exact_real_report: dict[str, Any], field: str
) -> None:
    backend = _Backend()
    binding = _exact_runtime_binding(exact_real_report, backend.preflight)
    changed_wire = _runtime_wire()
    changed_wire[field] = "f" * 64
    changed_runtime = fair_stochastic_runtime_identity(changed_wire)
    backend.preflight = FairStochasticRuntimePreflight(
        simulation_id=backend.preflight.simulation_id,
        preflight_id=backend.preflight.preflight_id,
        root_state_id=backend.preflight.root_state_id,
        root_state_binding_sha256=backend.preflight.root_state_binding_sha256,
        runtime_binding_epoch=backend.preflight.runtime_binding_epoch,
        runtime=changed_runtime,
        runtime_identity_sha256=canonical_fair_stochastic_runtime_identity_sha256(
            changed_runtime
        ),
        production_backend_available=False,
    )

    with pytest.raises(ValueError, match="runtime_identity_sha256"):
        FairStochasticQualificationRunner(backend, plan=_plan()).run(
            _actions(),
            **_qualification_scope(),
            exact_simulation_report=exact_real_report,
            exact_simulation_runtime_binding=binding,
        )
    assert backend.probe_calls == 0
    assert backend.core_calls == 0


@pytest.mark.parametrize(
    ("gate", "mutate"),
    [
        (
            "rng_coverage",
            lambda core: core["measurements"]["rng_callsites"][0].__setitem__(
                "source_stream_executions", 1
            ),
        ),
        (
            "sibling_fairness",
            lambda core: core["measurements"]["sibling_streams"][0].__setitem__(
                "permuted_transition_sha256", "9" * 64
            ),
        ),
        (
            "reproducibility",
            lambda core: core["measurements"]["reproducibility"][0].__setitem__(
                "second_public_tree_sha256", "9" * 64
            ),
        ),
        (
            "distribution_checks",
            lambda core: core["measurements"]["distributions"][0].__setitem__(
                "observed_counts", [100, 0]
            ),
        ),
        (
            "complete_state_continuation",
            lambda core: core["measurements"]["continuations"][0].__setitem__(
                "replayed_bacteria_sha256", "9" * 64
            ),
        ),
        (
            "isolation_and_settling",
            lambda core: core["measurements"][
                "synchronous_quiescence_diagnostics"
            ][0].__setitem__(
                "non_simulation_tick_count", 1
            ),
        ),
        (
            "tree_lifecycle_stress",
            lambda core: core["measurements"]["lifecycle"][0][
                "resources_after"
            ].__setitem__("subscribers", 1),
        ),
        (
            "live_safety",
            lambda core: core["measurements"]["live_safety"][0].__setitem__(
                "after_render_state_sha256", "9" * 64
            ),
        ),
        (
            "atomicity",
            lambda core: core["measurements"]["atomicity"][0].__setitem__(
                "published_results", 1
            ),
        ),
        (
            "policy_leakage",
            lambda core: core["measurements"]["policy_artifacts"][0][
                "payload"
            ].__setitem__("state_hash", "9" * 64),
        ),
    ],
)
def test_each_raw_measurement_gate_fails_closed_without_evidence_promotion(
    exact_real_report: dict[str, Any], gate: str, mutate: Any
) -> None:
    backend = _Backend(mutate=mutate)
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )

    assert report.document["gates"][gate]["passed"] is False
    assert report.all_gates_passed is False
    assert report.evidence_candidate_eligible is False
    assert report.document["authorizing_evidence_created"] is False
    assert report.document["registry_modified"] is False


def test_saved_report_rederives_gates_and_rejects_claim_tampering(
    exact_real_report: dict[str, Any], tmp_path: Any
) -> None:
    backend = _Backend()
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )
    document = report.to_dict()
    document["gates"]["rng_coverage"]["passed"] = False
    with pytest.raises(ValueError, match="independently derived"):
        validate_fair_stochastic_qualification_run_report(document)

    path = tmp_path / "fair-qualification.json"
    path.write_text(json.dumps(report.to_dict()), encoding="utf-8")
    loaded = load_fair_stochastic_qualification_run_report(path)
    assert loaded.report_sha256 == report.report_sha256


def test_runtime_binding_drift_and_handle_fields_are_contract_errors(
    exact_real_report: dict[str, Any]
) -> None:
    binding_backend = _Backend()
    binding = _exact_runtime_binding(exact_real_report, binding_backend.preflight)
    with pytest.raises(ValueError, match="runtime_identity_sha256"):
        FairStochasticQualificationRunner(
            _Backend(
                mutate=lambda core: core["phase_bindings"][4].__setitem__(
                    "runtime_identity_sha256", "0" * 64
                )
            ),
            plan=_plan(),
        ).run(
            _actions(),
            **_qualification_scope(),
            exact_simulation_report=exact_real_report,
            exact_simulation_runtime_binding=binding,
        )

    handle_backend = _Backend(
                mutate=lambda core: core.__setitem__(
                    "continuation_id", "socrl-continuation-secret"
                )
            )
    with pytest.raises(ValueError, match="unsupported fields"):
        FairStochasticQualificationRunner(handle_backend, plan=_plan()).run(
            _actions(),
            **_qualification_scope(),
            exact_simulation_report=exact_real_report,
            exact_simulation_runtime_binding=_exact_runtime_binding(
                exact_real_report, handle_backend.preflight
            ),
        )


def test_cli_validates_non_authorizing_report(
    exact_real_report: dict[str, Any], tmp_path: Any, monkeypatch: Any, capsys: Any
) -> None:
    backend = _Backend()
    report = FairStochasticQualificationRunner(backend, plan=_plan()).run(
        _actions(),
        **_qualification_scope(),
        exact_simulation_report=exact_real_report,
        exact_simulation_runtime_binding=_exact_runtime_binding(
            exact_real_report, backend.preflight
        ),
    )
    path = tmp_path / "qualification.json"
    path.write_text(json.dumps(report.to_dict()), encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "soc-rl",
            "fair-stochastic-qualification-validate",
            str(path),
        ],
    )
    cli_main()
    output = json.loads(capsys.readouterr().out)
    assert output["valid"] is True
    assert output["evidence_candidate_eligible"] is True
    assert output["authorizing_evidence_created"] is False
    assert output["non_authorizing"] is True
    assert output["registry_modified"] is False
