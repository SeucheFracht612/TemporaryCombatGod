from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from soc_rl import cli
from soc_rl.protocol import ProtocolError
from soc_rl.stochastic import CONTROLLER_REPRODUCIBLE
from soc_rl.stochastic_qualification_runner import (
    FAIR_STOCHASTIC_QUALIFICATION_INPUT_SCHEMA,
    DistributionQualificationSpec,
    FairStochasticQualificationInput,
    FairStochasticQualificationPlan,
)


class _FailingClientContext:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def __enter__(self):
        raise self.error

    def __exit__(self, *_: object) -> None:
        return None


class _MutatingClientContext:
    def __init__(self, path, replacement: bytes) -> None:
        self.path = path
        self.replacement = replacement
        self.closed = False

    def __enter__(self):
        self.path.write_bytes(self.replacement)
        return object()

    def __exit__(self, *_: object) -> None:
        self.closed = True


class _ReturningClientContext:
    def __init__(self, client: object) -> None:
        self.client = client

    def __enter__(self) -> object:
        return self.client

    def __exit__(self, *_: object) -> None:
        return None


@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        (ConnectionRefusedError("refused"), "bridge_connection_refused"),
        (TimeoutError("timed out"), "bridge_timeout"),
        (ProtocolError("bridge closed the connection"), "bridge_connection_closed"),
    ],
)
def test_expected_bridge_failures_are_short_structured_cli_errors(
    monkeypatch, capsys, error, expected_code
) -> None:
    monkeypatch.setattr(
        cli, "_client", lambda args: _FailingClientContext(error)
    )
    monkeypatch.setattr(sys, "argv", ["soc-rl", "ping"])

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    payload = json.loads(captured.err)
    assert caught.value.code == 3
    assert captured.out == ""
    assert "Traceback" not in captured.err
    assert payload == {
        "ok": False,
        "error": {
            "code": expected_code,
            "message": payload["error"]["message"],
        },
        "bridge": {"host": "127.0.0.1", "port": 47111},
    }
    assert payload["error"]["message"].startswith("the CombatGod bridge")


def test_offline_validator_never_constructs_a_bridge_client(
    monkeypatch, capsys, tmp_path
) -> None:
    report = tmp_path / "invalid-report.json"
    report.write_text("{}", encoding="utf-8")

    def forbidden_client(args):
        raise AssertionError("offline validator attempted to construct a bridge")

    monkeypatch.setattr(cli, "_client", forbidden_client)
    monkeypatch.setattr(
        sys,
        "argv",
        ["soc-rl", "sim-qualification-validate", str(report)],
    )

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    assert caught.value.code == 2
    assert captured.out == ""
    assert json.loads(captured.err)["valid"] is False
    assert "Traceback" not in captured.err


@pytest.mark.parametrize(
    "arguments",
    [
        ["--runtime-binding-output", "binding.json"],
        [
            "--output",
            "qualification.json",
            "--runtime-binding-output",
            "binding.json",
        ],
    ],
)
def test_runtime_binding_cli_requires_same_run_report_and_fixture(
    monkeypatch, capsys, arguments
) -> None:
    monkeypatch.setattr(
        cli,
        "_client",
        lambda args: (_ for _ in ()).throw(
            AssertionError("invalid binding arguments reached the bridge")
        ),
    )
    monkeypatch.setattr(sys, "argv", ["soc-rl", "sim-qualify", *arguments])

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    assert caught.value.code == 2
    assert "--runtime-binding-output requires" in captured.err
    assert "Traceback" not in captured.err


def test_fair_qualification_run_validates_preregistration_before_connecting(
    monkeypatch, capsys, tmp_path
) -> None:
    invalid_input = tmp_path / "invalid-fair-input.json"
    invalid_input.write_text("{}", encoding="utf-8")
    exact_report = tmp_path / "exact.json"
    exact_report.write_text("{}", encoding="utf-8")
    runtime_binding = tmp_path / "binding.json"
    runtime_binding.write_text("{}", encoding="utf-8")

    def forbidden_client(args):
        raise AssertionError("invalid fair qualification input reached the bridge")

    monkeypatch.setattr(cli, "_client", forbidden_client)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "soc-rl",
            "fair-stochastic-qualification-run",
            "--input",
            str(invalid_input),
            "--exact-report",
            str(exact_report),
            "--exact-runtime-binding",
            str(runtime_binding),
            "--output",
            str(tmp_path / "fair.json"),
        ],
    )

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    assert caught.value.code == 2
    assert captured.out == ""
    assert json.loads(captured.err)["valid"] is False
    assert "Traceback" not in captured.err


def test_fair_run_does_not_read_private_seed_before_bridge_connects(
    monkeypatch, capsys, tmp_path
) -> None:
    seed_path = tmp_path / "seed.bin"
    seed_path.write_bytes(bytes(range(32)))
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path: Path) -> bytes:
        if path == seed_path:
            raise AssertionError("private seed was read before bridge connection")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    monkeypatch.setattr(
        cli,
        "load_fair_stochastic_qualification_input",
        lambda path: object(),
    )
    monkeypatch.setattr(cli, "load_qualification_report", lambda *args, **kwargs: {})
    monkeypatch.setattr(cli, "_load_cli_json_object", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        cli,
        "validate_exact_simulation_runtime_binding_document",
        lambda *args, **kwargs: {},
    )
    monkeypatch.setattr(
        cli,
        "_client",
        lambda args: _FailingClientContext(ConnectionRefusedError("refused")),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "soc-rl",
            "fair-stochastic-qualification-run",
            "--input",
            "input.json",
            "--exact-report",
            "exact.json",
            "--exact-runtime-binding",
            "binding.json",
            "--controller-seed-file",
            str(seed_path),
            "--output",
            str(tmp_path / "fair.json"),
        ],
    )

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    assert caught.value.code == 3
    assert json.loads(captured.err)["error"]["code"] == "bridge_connection_refused"


def test_fair_run_rechecks_changed_seed_after_connect_with_structured_error(
    monkeypatch, capsys, tmp_path
) -> None:
    seed_path = tmp_path / "seed.bin"
    seed_path.write_bytes(bytes(range(32)))
    context = _MutatingClientContext(seed_path, b"x" * 33)
    monkeypatch.setattr(
        cli,
        "load_fair_stochastic_qualification_input",
        lambda path: object(),
    )
    monkeypatch.setattr(cli, "load_qualification_report", lambda *args, **kwargs: {})
    monkeypatch.setattr(cli, "_load_cli_json_object", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        cli,
        "validate_exact_simulation_runtime_binding_document",
        lambda *args, **kwargs: {},
    )
    monkeypatch.setattr(cli, "_client", lambda args: context)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "soc-rl",
            "fair-stochastic-qualification-run",
            "--input",
            "input.json",
            "--exact-report",
            "exact.json",
            "--exact-runtime-binding",
            "binding.json",
            "--controller-seed-file",
            str(seed_path),
            "--output",
            str(tmp_path / "fair.json"),
        ],
    )

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    assert caught.value.code == 2
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == (
        "invalid_controller_seed_file"
    )
    assert "Traceback" not in captured.err
    assert context.closed is True


def test_content_describe_rejects_invalid_key_before_connecting(
    monkeypatch, capsys
) -> None:
    def forbidden_client(args):
        raise AssertionError("invalid semantic content key reached the bridge")

    monkeypatch.setattr(cli, "_client", forbidden_client)
    monkeypatch.setattr(
        sys,
        "argv",
        ["soc-rl", "content-describe", "not-a-semantic-content-key"],
    )

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    assert caught.value.code == 2
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "ok": False,
        "error": {
            "code": "invalid_semantic_content_key",
            "message": json.loads(captured.err)["error"]["message"],
        },
    }
    assert "Traceback" not in captured.err


@pytest.mark.parametrize(
    "arguments",
    [
        ["content-list", "faction"],
        [
            "content-describe",
            "soc-content://v1/lavapotion.songs-of-conquest/faction/Arleon",
        ],
    ],
)
def test_content_commands_report_incomplete_probe_without_traceback(
    monkeypatch, capsys, arguments
) -> None:
    class ProbeStatus:
        usable = False
        failure_reasons = ("backend_unavailable",)

    class Probe:
        def status(self, kind):
            assert kind == "faction"
            return ProbeStatus()

    class Controller:
        def __init__(self, client) -> None:
            pass

        def probe(self, kinds):
            assert kinds == ("faction",)
            return Probe()

        def list(self, kind):
            raise AssertionError("an incomplete content kind reached list")

    monkeypatch.setattr(cli, "ContentDiscoveryController", Controller)
    monkeypatch.setattr(
        cli,
        "_client",
        lambda args: _ReturningClientContext(object()),
    )
    monkeypatch.setattr(sys, "argv", ["soc-rl", *arguments])

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    assert caught.value.code == 4
    assert captured.out == ""
    assert json.loads(captured.err)["error"] == {
        "code": "content_discovery_unavailable",
        "message": (
            "content kind 'faction' is not complete and usable in this runtime: "
            "backend_unavailable"
        ),
    }
    assert "Traceback" not in captured.err


def test_content_describe_reports_canonical_key_absent_from_catalog(
    monkeypatch, capsys
) -> None:
    semantic_key = (
        "soc-content://v1/lavapotion.songs-of-conquest/faction/Arleon"
    )

    class ProbeStatus:
        usable = True
        failure_reasons = ()

    class Probe:
        def status(self, kind):
            assert kind == "faction"
            return ProbeStatus()

    class Controller:
        def __init__(self, client) -> None:
            pass

        def probe(self, kinds):
            return Probe()

        def list(self, kind):
            return object.__new__(cli.ContentListResult)

        def describe(self, key):
            raise KeyError(key.raw)

    monkeypatch.setattr(cli, "ContentDiscoveryController", Controller)
    monkeypatch.setattr(
        cli,
        "_client",
        lambda args: _ReturningClientContext(object()),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["soc-rl", "content-describe", semantic_key],
    )

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    assert caught.value.code == 2
    assert captured.out == ""
    assert json.loads(captured.err)["error"] == {
        "code": "semantic_content_key_not_in_catalog",
        "message": (
            "semantic content key is absent from the complete runtime catalog: "
            f"{semantic_key}"
        ),
    }
    assert "Traceback" not in captured.err


def _qualification_actions():
    team_ref = "tm_AAAAAAAAAAAAAAAAAAAAAA"
    troop_ref = "tr_AAAAAAAAAAAAAAAAAAAAAA"
    return (
        {
            "type": "attack",
            "troop_ref": troop_ref,
            "team_ref": team_ref,
            "target": {"x": 1, "y": 0},
        },
        {"type": "end_turn", "troop_ref": troop_ref, "team_ref": team_ref},
    )


def test_fair_input_validator_reports_counts_without_connecting(
    monkeypatch, capsys, tmp_path
) -> None:
    artifact = FairStochasticQualificationInput(
        actions=_qualification_actions(),
        plan=FairStochasticQualificationPlan(),
        fixture_id="fair-qualification-cli-fixture",
        latent_visibility_inventory_sha256="a" * 64,
    )
    path = tmp_path / "fair-input.json"
    path.write_text(json.dumps(artifact.to_wire()), encoding="utf-8")
    monkeypatch.setattr(
        cli,
        "_client",
        lambda args: (_ for _ in ()).throw(
            AssertionError("offline fair-input validator opened the bridge")
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["soc-rl", "fair-stochastic-qualification-input-validate", str(path)],
    )

    cli.main()

    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "schema": FAIR_STOCHASTIC_QUALIFICATION_INPUT_SCHEMA,
        "valid": True,
        "fixture_id": "fair-qualification-cli-fixture",
        "latent_visibility_inventory_sha256": "a" * 64,
        "action_count": 2,
        "distribution_spec_count": 0,
        "distribution_specs_by_sampling_mode": {
            "controller_reproducible": 0,
            "sealed_competitive": 0,
        },
        "evidence_quality_minima_met": False,
    }


@pytest.mark.parametrize(
    "invalid_document",
    [
        '{"schema":"first","schema":"second"}',
        None,
    ],
)
def test_fair_input_validator_reports_duplicate_and_unbound_input_offline(
    monkeypatch, capsys, tmp_path, invalid_document
) -> None:
    if invalid_document is None:
        unbound = DistributionQualificationSpec(
            case_id="unbound",
            sampling_mode=CONTROLLER_REPRODUCIBLE,
            action_sha256="f" * 64,
            bin_labels=("known", "unmatched"),
            sanitized_transition_sha256_bins=("a" * 64, None),
            expected_probability_ppm=(1_000_000, 0),
            minimum_samples=100,
            maximum_total_variation_ppm=1_000_000,
        )
        invalid_document = json.dumps(
            {
                "schema": FAIR_STOCHASTIC_QUALIFICATION_INPUT_SCHEMA,
                "fixture_id": "fair-qualification-cli-fixture",
                "latent_visibility_inventory_sha256": "a" * 64,
                "actions": list(_qualification_actions()),
                "plan": FairStochasticQualificationPlan(
                    distribution_specs=(unbound,)
                ).to_wire(),
            }
        )
    path = tmp_path / "invalid-fair-input.json"
    path.write_text(invalid_document, encoding="utf-8")
    monkeypatch.setattr(
        cli,
        "_client",
        lambda args: (_ for _ in ()).throw(
            AssertionError("invalid fair input reached the bridge")
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["soc-rl", "fair-stochastic-qualification-input-validate", str(path)],
    )

    with pytest.raises(SystemExit) as caught:
        cli.main()

    captured = capsys.readouterr()
    assert caught.value.code == 2
    assert captured.out == ""
    assert json.loads(captured.err)["valid"] is False
    assert "Traceback" not in captured.err
