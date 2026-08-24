from __future__ import annotations

from copy import deepcopy
import json
import sys
import threading

import pytest

from soc_rl.client import BridgeClient
from soc_rl.cli import main as cli_main
from soc_rl.env import BattleEnv, IsolatedSimulationEnv
from soc_rl.fake_bridge import make_server
from soc_rl.qualification import (
    QUALIFICATION_SCHEMA,
    SimulationQualificationConfig,
    SimulationQualifier,
)
from soc_rl.qualification_evidence import (
    QUALIFICATION_SUITE_SCHEMA,
    aggregate_qualification_suite,
    load_qualification_report,
    load_qualification_suite,
    validate_qualification_report,
    validate_qualification_suite,
)


@pytest.fixture(scope="module")
def qualification_reports():
    server = make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with BridgeClient(port=port, timeout=30) as client:
            env = BattleEnv(client)
            env.reset(seed=1)
            canonical = SimulationQualifier(
                env,
                SimulationQualificationConfig(),
                fixture_id="fixture-canonical",
                run_id="run-canonical",
            ).run()
            diagnostic = SimulationQualifier(
                env,
                SimulationQualificationConfig(
                    cycles=1,
                    branch_repeats=2,
                    trajectory_depth=3,
                    trajectory_repeats=2,
                    tree_depth=1,
                    tree_branching=1,
                    tree_max_nodes=2,
                    parallel_sims=1,
                    quiescence_checks=2,
                    quiescence_interval=0.001,
                ),
                fixture_id="fixture-diagnostic",
                run_id="run-diagnostic",
            ).run()
        yield canonical, diagnostic
    finally:
        server.shutdown()
        server.server_close()


def _synthetic_real_report(report, *, fixture_id: str, run_id: str):
    result = deepcopy(report)
    result["fixture_id"] = fixture_id
    result["metadata"]["run_id"] = run_id
    result["metadata"]["bridge"]["name"] = "SocRlBridge"
    result["runtime_evidence"] = {
        "kind": "real_game",
        "game_bound": True,
        "qualification_fixture": False,
        "real_game": True,
    }
    expected_ready = bool(
        result["configured_checks_passed"]
        and result["canonical_search_ready_profile_met"]
    )
    result["exact_replay_ready"] = expected_ready
    result["simulation_search_ready"] = expected_ready
    result["position_simulation_search_ready"] = expected_ready
    result["search_ready"] = False
    result["position_search_ready"] = False
    result["competitive_search_ready"] = False
    return result


def test_current_generated_reports_round_trip_through_strict_validator(
    qualification_reports,
):
    canonical, diagnostic = qualification_reports
    assert canonical["schema"] == QUALIFICATION_SCHEMA
    assert canonical["metadata"]["schemas"]["qualification"] == QUALIFICATION_SCHEMA
    assert canonical["runtime_evidence"]["real_game"] is False
    assert canonical["exact_replay_ready"] is False
    assert canonical["simulation_search_ready"] is False
    assert canonical["stochastic_rng_sampling_qualified"] is False
    assert canonical["competitive_search_ready"] is False
    assert canonical["search_ready"] is False
    validate_qualification_report(
        canonical, require_canonical=True, require_fixture_id=True
    )
    validate_qualification_report(diagnostic, require_fixture_id=True)


def test_old_smoke_schema_is_never_interpreted_as_current_release_evidence():
    old_smoke = {
        "schema": "soc-sim-qualification/0.4.5",
        "verified": True,
        "search_ready": True,
        "configuration": {"cycles": 1, "branch_repeats": 2},
    }
    with pytest.raises(ValueError):
        validate_qualification_report(old_smoke)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda report: report.pop("phases"),
        lambda report: report.__setitem__("search_ready", True),
        lambda report: report.__setitem__(
            "stochastic_rng_sampling_qualified", True
        ),
        lambda report: report.__setitem__("competitive_search_ready", True),
        lambda report: report.__setitem__("verified", 1),
        lambda report: report["phases"]["lifecycle"].__setitem__(
            "completed_cycles", 99
        ),
        lambda report: report["memory"].__setitem__("stable", False),
        lambda report: report["metadata"]["schemas"].__setitem__(
            "qualification", "soc-sim-qualification/0.4.5"
        ),
        lambda report: report["run_action_types_qualified"].append("attack"),
    ],
)
def test_saved_report_claims_and_structure_fail_closed(
    qualification_reports, mutate
):
    report = deepcopy(qualification_reports[0])
    mutate(report)
    with pytest.raises((TypeError, ValueError)):
        validate_qualification_report(report)


def test_suite_requires_explicit_fixture_identity_and_canonical_configuration(
    qualification_reports,
):
    canonical, diagnostic = qualification_reports
    missing_fixture = deepcopy(canonical)
    missing_fixture["fixture_id"] = None
    with pytest.raises(ValueError, match="fixture_id"):
        aggregate_qualification_suite([missing_fixture])
    with pytest.raises(ValueError, match="canonical"):
        aggregate_qualification_suite([diagnostic])


def test_suite_is_deterministic_and_credits_only_complete_real_reports(
    qualification_reports,
):
    canonical = qualification_reports[0]
    first = _synthetic_real_report(
        canonical, fixture_id="fixture-a", run_id="run-a"
    )
    second = _synthetic_real_report(
        canonical, fixture_id="fixture-b", run_id="run-b"
    )
    validate_qualification_report(first, require_canonical=True)
    assert first["exact_replay_ready"] is True
    assert first["simulation_search_ready"] is True
    assert first["competitive_search_ready"] is False
    assert first["search_ready"] is False
    required = tuple(first["run_action_types_qualified"])
    assert required

    forward = aggregate_qualification_suite(
        [first, second], required_action_types=required
    )
    reverse = aggregate_qualification_suite(
        [second, first], required_action_types=required
    )
    assert forward == reverse
    assert forward["schema"] == QUALIFICATION_SUITE_SCHEMA
    assert forward["fixture_ids"] == ["fixture-a", "fixture-b"]
    assert forward["exact_replay_ready"] is True
    assert forward["simulation_search_ready"] is True
    assert forward["search_ready"] is False
    assert forward["competitive_search_ready"] is False
    assert forward["stochastic_rng_sampling_qualified"] is False
    assert forward["global_regression_coverage_complete"] is True
    validate_qualification_suite(forward)

    with pytest.raises(ValueError, match="not real-game evidence"):
        aggregate_qualification_suite(
            [canonical, second], required_action_types=required
        )


def test_suite_rejects_duplicate_fixture_and_run_identity(qualification_reports):
    canonical = qualification_reports[0]
    first = _synthetic_real_report(
        canonical, fixture_id="fixture-a", run_id="run-a"
    )
    duplicate_fixture = _synthetic_real_report(
        canonical, fixture_id="fixture-a", run_id="run-b"
    )
    with pytest.raises(ValueError, match="fixture_id"):
        aggregate_qualification_suite([first, duplicate_fixture])

    duplicate_run = _synthetic_real_report(
        canonical, fixture_id="fixture-b", run_id="run-a"
    )
    with pytest.raises(ValueError, match="run_id"):
        aggregate_qualification_suite([first, duplicate_run])


def test_suite_validator_detects_embedded_report_and_aggregate_tampering(
    qualification_reports,
):
    report = _synthetic_real_report(
        qualification_reports[0], fixture_id="fixture-a", run_id="run-a"
    )
    suite = aggregate_qualification_suite(
        [report], required_action_types=report["run_action_types_qualified"]
    )
    tampered_report = deepcopy(suite)
    tampered_report["fixtures"][0]["report"]["exact_replay_ready"] = False
    with pytest.raises(ValueError):
        validate_qualification_suite(tampered_report)

    tampered_coverage = deepcopy(suite)
    tampered_coverage["action_types_missing"] = ["move"]
    with pytest.raises(ValueError):
        validate_qualification_suite(tampered_coverage)


def test_strict_loader_rejects_duplicate_json_fields(tmp_path):
    report = tmp_path / "duplicate.json"
    report.write_text('{"schema":"a","schema":"b"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON object field"):
        load_qualification_report(report)


def test_strict_loader_accepts_current_report(qualification_reports, tmp_path):
    path = tmp_path / "qualification.json"
    path.write_text(
        json.dumps(qualification_reports[0], sort_keys=True) + "\n",
        encoding="utf-8",
    )
    loaded = load_qualification_report(
        path, require_canonical=True, require_fixture_id=True
    )
    assert loaded["metadata"]["run_id"] == "run-canonical"


def test_offline_validation_cli_does_not_open_a_bridge(
    qualification_reports, tmp_path, monkeypatch, capsys
):
    path = tmp_path / "qualification.json"
    path.write_text(json.dumps(qualification_reports[0]) + "\n", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "soc-rl",
            "sim-qualification-validate",
            str(path),
            "--require-canonical",
            "--require-fixture-id",
        ],
    )
    cli_main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["valid"] is True
    assert summary["fixture_id"] == "fixture-canonical"


def test_offline_validation_cli_reports_old_schema_without_traceback(
    tmp_path, monkeypatch, capsys
):
    path = tmp_path / "old.json"
    path.write_text(
        json.dumps({"schema": "soc-sim-qualification/0.4.5", "search_ready": True}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["soc-rl", "sim-qualification-validate", str(path)],
    )
    with pytest.raises(SystemExit) as exc_info:
        cli_main()
    assert exc_info.value.code == 2
    error = json.loads(capsys.readouterr().err)
    assert error["valid"] is False
    assert "unsupported qualification schema" in error["error"]


def test_suite_cli_writes_fail_closed_artifact_before_nonzero_exit(
    qualification_reports, tmp_path, monkeypatch, capsys
):
    report_path = tmp_path / "qualification.json"
    suite_path = tmp_path / "suite.json"
    report = _synthetic_real_report(
        qualification_reports[0], fixture_id="fixture-cli", run_id="run-cli"
    )
    report_path.write_text(
        json.dumps(report) + "\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "soc-rl",
            "sim-qualification-suite",
            str(report_path),
            "--output",
            str(suite_path),
        ],
    )
    with pytest.raises(SystemExit) as exc_info:
        cli_main()
    assert exc_info.value.code == 2
    summary = json.loads(capsys.readouterr().out)
    assert summary["search_ready"] is False
    assert summary["simulation_search_ready"] is False
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    validate_qualification_suite(suite)
    assert load_qualification_suite(suite_path) == suite

    monkeypatch.setattr(
        sys,
        "argv",
        ["soc-rl", "sim-qualification-suite-validate", str(suite_path)],
    )
    with pytest.raises(SystemExit) as validate_exit:
        cli_main()
    assert validate_exit.value.code == 2
    validation_summary = json.loads(capsys.readouterr().out)
    assert validation_summary["valid"] is True
    assert validation_summary["search_ready"] is False
    assert validation_summary["simulation_search_ready"] is False


def test_quiescence_dispatch_diagnostic_failure_is_a_correctness_failure(monkeypatch):
    server = make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with BridgeClient(port=server.server_address[1], timeout=30) as client:
            env = BattleEnv(client)
            env.reset(seed=71)
            original_call = client.call

            def fail_listing(method, params=None):
                if method == "battle.sim.list":
                    raise RuntimeError("diagnostic unavailable")
                return original_call(method, params)

            monkeypatch.setattr(client, "call", fail_listing)
            config = SimulationQualificationConfig(
                cycles=1,
                branch_repeats=2,
                trajectory_depth=1,
                trajectory_repeats=2,
                tree_depth=1,
                tree_branching=1,
                tree_max_nodes=2,
                parallel_sims=1,
                quiescence_checks=2,
                quiescence_interval=0.001,
            )
            report = SimulationQualifier(env, config).check_quiescence()
            assert report["verified"] is False
            assert report["post_action_issue"].startswith(
                "dispatch_diagnostics_failed:"
            )
    finally:
        server.shutdown()
        server.server_close()


def test_qualification_requires_positive_snapshot_release_proof(monkeypatch):
    server = make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with BridgeClient(port=server.server_address[1], timeout=30) as client:
            env = BattleEnv(client)
            env.reset(seed=72)
            original_release = IsolatedSimulationEnv.release_state

            def release_but_deny_proof(self, snapshot_id):
                original_release(self, snapshot_id)
                return False

            monkeypatch.setattr(
                IsolatedSimulationEnv, "release_state", release_but_deny_proof
            )
            config = SimulationQualificationConfig(
                cycles=1,
                branch_repeats=2,
                trajectory_depth=3,
                trajectory_repeats=2,
                tree_depth=1,
                tree_branching=1,
                tree_max_nodes=2,
                parallel_sims=1,
                quiescence_checks=2,
                quiescence_interval=0.001,
            )
            with pytest.raises(RuntimeError, match="snapshot.*release|snapshot disappeared"):
                SimulationQualifier(env, config).run()
    finally:
        server.shutdown()
        server.server_close()
