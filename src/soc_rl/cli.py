from __future__ import annotations

import argparse
import json
import os
import socket
import stat
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .actions import ACTION_TYPES
from .agents.random_agent import RandomAgent
from .client import BridgeClient
from .content import (
    CONTENT_KINDS,
    ContentDiscoveryController,
    ContentKind,
    ContentListResult,
    ContentProbeResult,
    SemanticContentKey,
    parse_semantic_content_key,
)
from .env import AttachedSimulationEnv, BattleEnv, IsolatedSimulationEnv, LiveBattleEnv
from .protocol import DEFAULT_HOST, DEFAULT_PORT, ProtocolError, RemoteError
from .qualification import SimulationQualificationConfig, SimulationQualifier
from .qualification_evidence import (
    aggregate_qualification_suite,
    load_qualification_report,
    load_qualification_suite,
)
from .stochastic import scrub_controller_seed_material
from .stochastic_qualification_runner import (
    FairStochasticQualificationRunner,
    IsolatedFairStochasticQualificationBackend,
    load_fair_stochastic_qualification_input,
    load_fair_stochastic_qualification_run_report,
    validate_exact_simulation_runtime_binding_document,
)


def _unique_cli_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _load_cli_json_object(
    path: str,
    *,
    label: str,
    maximum_bytes: int = 64 * 1024 * 1024,
) -> dict[str, Any]:
    source = Path(path).expanduser()
    try:
        payload = source.read_bytes()
    except OSError as exc:
        raise ValueError(f"could not load {label} {source}: {exc}") from exc
    if len(payload) > maximum_bytes:
        raise ValueError(f"{label} exceeds the size limit")
    try:
        value = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_cli_json_object,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"invalid {label} {source}: {exc}") from exc
    if not isinstance(value, dict):
        raise TypeError(f"{label} must be a JSON object")
    return value


def _client(args: argparse.Namespace) -> BridgeClient:
    return BridgeClient(args.host, args.port, args.timeout)


@contextmanager
def _bridge_error_boundary(args: argparse.Namespace) -> Iterator[None]:
    """Turn expected bridge/transport failures into one stable CLI error object."""

    try:
        yield
    except ConnectionRefusedError:
        _exit_bridge_error(
            args,
            code="bridge_connection_refused",
            message="the CombatGod bridge refused the connection",
        )
    except TimeoutError:
        _exit_bridge_error(
            args,
            code="bridge_timeout",
            message="the CombatGod bridge connection timed out",
        )
    except (ConnectionError, EOFError):
        _exit_bridge_error(
            args,
            code="bridge_connection_closed",
            message="the CombatGod bridge connection closed unexpectedly",
        )
    except socket.gaierror:
        _exit_bridge_error(
            args,
            code="bridge_host_unresolved",
            message="the CombatGod bridge host could not be resolved",
        )
    except ProtocolError as exc:
        closed = str(exc) == "bridge closed the connection"
        _exit_bridge_error(
            args,
            code="bridge_connection_closed" if closed else "bridge_protocol_error",
            message=(
                "the CombatGod bridge connection closed unexpectedly"
                if closed
                else f"the CombatGod bridge returned an invalid response: {exc}"
            ),
        )
    except RemoteError as exc:
        _exit_bridge_error(
            args,
            code="bridge_remote_error",
            message=f"the CombatGod bridge rejected the command: {exc.message}",
            remote_code=exc.code,
            exit_code=4,
        )


def _exit_bridge_error(
    args: argparse.Namespace,
    *,
    code: str,
    message: str,
    remote_code: str | None = None,
    exit_code: int = 3,
) -> None:
    error: dict[str, object] = {"code": code, "message": message}
    if remote_code is not None:
        error["remote_code"] = remote_code
    print(
        json.dumps(
            {
                "ok": False,
                "error": error,
                "bridge": {"host": args.host, "port": args.port},
            },
            sort_keys=True,
        ),
        file=sys.stderr,
    )
    raise SystemExit(exit_code) from None


def _exit_local_input_error(*, code: str, message: str) -> None:
    """Reject invalid caller-supplied CLI input without a traceback."""

    print(
        json.dumps(
            {
                "ok": False,
                "error": {"code": code, "message": message},
            },
            sort_keys=True,
        ),
        file=sys.stderr,
    )
    raise SystemExit(2) from None


def _require_content_kind_usable(
    args: argparse.Namespace,
    probe: ContentProbeResult,
    kind: ContentKind,
) -> None:
    """Turn an expected fail-closed discovery probe into a stable CLI error."""

    status = probe.status(kind)
    if status.usable:
        return
    reasons = ", ".join(status.failure_reasons) or "no failure reason reported"
    _exit_bridge_error(
        args,
        code="content_discovery_unavailable",
        message=(
            f"content kind {kind!r} is not complete and usable in this runtime: "
            f"{reasons}"
        ),
        exit_code=4,
    )


def _read_controller_seed_file(path: Path) -> bytearray:
    """Read one exact seed from an already-connected CLI run.

    The descriptor is rechecked after ``open`` so a path replacement between the
    offline metadata check and the private read cannot turn this into an unbounded
    or special-file read. Secret bytes live only in mutable buffers owned by the
    caller and are scrubbed on every failed read.
    """

    seed = bytearray(32)
    trailing = bytearray(1)
    succeeded = False
    try:
        try:
            with path.open("rb") as source:
                opened_stat = os.fstat(source.fileno())
                if not stat.S_ISREG(opened_stat.st_mode):
                    raise ValueError("controller seed path must be a regular file")
                if opened_stat.st_size != 32:
                    raise ValueError(
                        "controller seed file must contain exactly 32 raw bytes"
                    )
                count = source.readinto(seed)
                trailing_count = source.readinto(trailing)
        except OSError as exc:
            raise ValueError(f"could not load controller seed file {path}: {exc}") from exc
        if count != 32 or trailing_count != 0:
            raise ValueError(
                "controller seed file changed and no longer contains exactly "
                "32 raw bytes"
            )
        succeeded = True
        return seed
    finally:
        scrub_controller_seed_material(trailing)
        if not succeeded:
            scrub_controller_seed_material(seed)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="soc-rl",
        description="CombatGod battle, simulation, and artifact tooling",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="bridge host")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="bridge port")
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="bridge timeout in seconds",
    )
    sub = parser.add_subparsers(
        dest="command",
        required=True,
        title="commands",
        metavar="COMMAND",
    )

    sub.add_parser("ping", help="show bridge and runtime identity")
    sub.add_parser("capabilities", help="show advertised bridge capabilities")
    sub.add_parser("status", help="show compact live-battle status")
    sub.add_parser(
        "observe",
        help="print the policy-visible AgentObservation",
    )
    sub.add_parser("observe-policy", help="print only policy-visible observation data")
    sub.add_parser("observe-summary", help="summarize the live observation")
    sub.add_parser("observe-raw", help="print controller-only raw engine diagnostics")
    observe_profile = sub.add_parser(
        "observe-profile", help="profile live observation capture"
    )
    observe_profile.add_argument("--samples", type=int, default=8)
    sim_observe_profile = sub.add_parser(
        "sim-observe-profile", help="profile isolated observation capture"
    )
    sim_observe_profile.add_argument("--samples", type=int, default=8)
    sim_step_profile = sub.add_parser(
        "sim-step-profile", help="profile one isolated simulation step"
    )
    sim_step_profile.add_argument("--samples", type=int, default=8)
    sim_step_profile.add_argument(
        "--action-type",
        choices=sorted(ACTION_TYPES),
        default=None,
        help="profile this currently legal action family; default prefers attack, move, wait, end_turn",
    )
    sub.add_parser("spell-catalog", help="print the live spell catalog")
    sub.add_parser(
        "troop-ability-catalog", help="print the live troop-ability catalog"
    )
    content_probe = sub.add_parser(
        "content-probe", help="probe semantic content-discovery coverage"
    )
    content_probe.add_argument(
        "kinds",
        nargs="*",
        choices=CONTENT_KINDS,
        help="optional content kinds; omitted probes the complete /1 kind set",
    )
    content_list = sub.add_parser(
        "content-list", help="list one semantic content kind"
    )
    content_list.add_argument("kind", choices=CONTENT_KINDS)
    content_describe = sub.add_parser(
        "content-describe", help="describe one exact semantic content key"
    )
    content_describe.add_argument("semantic_key")
    sub.add_parser("legal-actions", help="print the authoritative legal action set")
    sub.add_parser("actions-summary", help="summarize currently legal action families")
    sub.add_parser("sim-probe", help="probe isolated-simulation runtime availability")
    sub.add_parser("sim-list", help="list owned isolated simulations")
    sub.add_parser("sim-metrics", help="show simulation lifecycle metrics")
    sim_quiescence = sub.add_parser(
        "sim-quiescence", help="check isolated state stability between RPCs"
    )
    sim_quiescence.add_argument("--checks", type=int, default=5)
    sim_quiescence.add_argument("--interval", type=float, default=0.05)
    sim_qualify = sub.add_parser(
        "sim-qualify", help="run exact-replay and isolation qualification"
    )
    sim_qualify.add_argument("--cycles", type=int, default=100)
    sim_qualify.add_argument("--branch-repeats", type=int, default=3)
    sim_qualify.add_argument("--trajectory-depth", type=int, default=8)
    sim_qualify.add_argument("--trajectory-repeats", type=int, default=3)
    sim_qualify.add_argument("--tree-depth", type=int, default=3)
    sim_qualify.add_argument("--tree-branching", type=int, default=3)
    sim_qualify.add_argument("--tree-max-nodes", type=int, default=40)
    sim_qualify.add_argument("--parallel-sims", type=int, default=2)
    sim_qualify.add_argument("--spell-resolution-max-nodes", type=int, default=4096)
    sim_qualify.add_argument("--spell-resolution-timeout", type=float, default=2.0)
    sim_qualify.add_argument("--memory-growth-limit-mb", type=float, default=256.0)
    sim_qualify.add_argument("--quiescence-checks", type=int, default=5)
    sim_qualify.add_argument("--quiescence-interval", type=float, default=0.05)
    sim_qualify.add_argument(
        "--require-action-type",
        action="append",
        choices=sorted(ACTION_TYPES),
        default=None,
        help="require this action family to be present and qualified; repeatable",
    )
    sim_qualify.add_argument(
        "--require-all-action-types",
        action="store_true",
        help="require all known action families; intended for dedicated regression fixtures",
    )
    sim_qualify.add_argument(
        "--output",
        default=None,
        help="optional path for the full JSON report; stdout always receives a compact summary",
    )
    sim_qualify.add_argument(
        "--runtime-binding-output",
        default=None,
        help=(
            "optional path for a full-runtime binding captured immediately before "
            "and after this exact qualification; requires --output and --fixture-id"
        ),
    )
    sim_qualify.add_argument(
        "--fixture-id",
        default=None,
        help=(
            "stable caller-owned fixture identifier; required when this report will "
            "be used in a release evidence suite"
        ),
    )
    sim_qualify.add_argument(
        "--run-id",
        default=None,
        help="optional caller-owned unique run identifier; generated when omitted",
    )
    sim_qualify.add_argument(
        "--require-search-ready",
        action="store_true",
        help=(
            "require competitive search readiness; currently fails closed until "
            "stochastic RNG sampling has its own real-game qualification"
        ),
    )
    sim_qualify.add_argument(
        "--require-simulation-search-ready",
        action="store_true",
        help=(
            "exit non-zero unless canonical exact-replay/isolation configuration "
            "and achieved real-game runtime evidence pass"
        ),
    )
    qualification_validate = sub.add_parser(
        "sim-qualification-validate",
        help="validate a saved exact-simulation report offline",
    )
    qualification_validate.add_argument("report")
    qualification_validate.add_argument("--require-canonical", action="store_true")
    qualification_validate.add_argument("--require-fixture-id", action="store_true")

    qualification_suite = sub.add_parser(
        "sim-qualification-suite",
        help="aggregate canonical exact-simulation reports offline",
    )
    qualification_suite.add_argument("reports", nargs="+")
    qualification_suite.add_argument(
        "--output",
        default=None,
        help="optional path for the self-contained deterministic suite artifact",
    )
    qualification_suite_validate = sub.add_parser(
        "sim-qualification-suite-validate",
        help="validate a saved exact-simulation suite offline",
    )
    qualification_suite_validate.add_argument("suite")
    stochastic_qualification_validate = sub.add_parser(
        "fair-stochastic-qualification-validate",
        help="validate a fair-stochastic run report offline",
    )
    stochastic_qualification_validate.add_argument("report")
    stochastic_qualification_validate.add_argument(
        "--require-evidence-candidate",
        action="store_true",
        help=(
            "exit non-zero unless all ten real-game gates passed; this still does "
            "not create or install authorizing evidence"
        ),
    )
    stochastic_qualification_input_validate = sub.add_parser(
        "fair-stochastic-qualification-input-validate",
        help="validate a preregistered fair-stochastic input without connecting",
    )
    stochastic_qualification_input_validate.add_argument("input")
    stochastic_qualification_run = sub.add_parser(
        "fair-stochastic-qualification-run",
        help="run non-authorizing real-game stochastic qualification",
    )
    stochastic_qualification_run.add_argument(
        "--input",
        required=True,
        help="preregistered soc-fair-stochastic-qualification-input/2 JSON",
    )
    stochastic_qualification_run.add_argument(
        "--exact-report",
        required=True,
        help="canonical exact-simulation qualification report",
    )
    stochastic_qualification_run.add_argument(
        "--exact-runtime-binding",
        required=True,
        help="same-run complete-runtime binding for the exact report",
    )
    stochastic_qualification_run.add_argument("--output", required=True)
    stochastic_qualification_run.add_argument(
        "--controller-seed-file",
        default=None,
        help=(
            "optional file containing exactly 32 raw seed bytes; omitted uses "
            "fresh OS entropy and no seed is written to the report"
        ),
    )
    stochastic_qualification_run.add_argument(
        "--qualification-run-id",
        default=None,
        help="optional caller-owned socrl-fair-qualification-<32 lowercase hex> ID",
    )
    sim_smoke = sub.add_parser(
        "sim-smoke", help="run a short isolated exact-replay smoke test"
    )
    sim_smoke.add_argument("--repeats", type=int, default=5)
    sim_smoke.add_argument(
        "--action-type",
        choices=sorted(ACTION_TYPES),
        default=None,
        help="action family to branch; default prefers attack then the first available concrete action",
    )
    try_action = sub.add_parser("try-action", help="execute one legal action family")
    try_action.add_argument("action_type", choices=sorted(ACTION_TYPES))

    snapshot = sub.add_parser(
        "snapshot-smoke", help="diagnose attached snapshot/restore behavior"
    )
    snapshot.add_argument(
        "--allow-live-restore",
        action="store_true",
        help="required because attached restore can desync the rendered client",
    )

    branch = sub.add_parser(
        "branch-test", help="diagnose deterministic branch behavior"
    )
    branch.add_argument(
        "--allow-attached-branching", "--allow-live-restore",
        dest="allow_attached_branching",
        action="store_true",
        help=(
            "opt in to the experimental attached atomic branch backend; "
            "the legacy --allow-live-restore spelling is kept as an alias"
        ),
    )
    branch.add_argument("--repeats", type=int, default=3)
    branch.add_argument(
        "--action-type",
        action="append",
        choices=sorted(ACTION_TYPES),
        default=None,
        help="limit the test to one or more action types; default tests every available type",
    )
    branch.add_argument(
        "--all-actions",
        action="store_true",
        help="test every currently legal concrete/top-level action instead of one representative per type",
    )
    branch.add_argument("--spell-resolution-max-nodes", type=int, default=4096)
    branch.add_argument("--spell-resolution-timeout", type=float, default=1.5)

    live = sub.add_parser(
        "random-live", help="play synchronized random actions in a live battle"
    )
    live.add_argument("--seed", type=int, default=1)
    live.add_argument("--max-steps", type=int, default=500)
    live.add_argument(
        "--role",
        choices=("attacker", "defender"),
        default=None,
        help="control one semantic battle role; omitted controls either side",
    )
    live.add_argument("--poll-interval", type=float, default=0.05)
    live.add_argument("--turn-timeout", type=float, default=30.0)

    play = sub.add_parser(
        "random-play", help="run a random episode on a reset-capable backend"
    )
    play.add_argument("--seed", type=int, default=1)
    play.add_argument("--max-steps", type=int, default=100)

    args = parser.parse_args()
    content_describe_key: SemanticContentKey | None = None
    if args.command == "content-describe":
        try:
            content_describe_key = parse_semantic_content_key(args.semantic_key)
        except (TypeError, ValueError) as exc:
            _exit_local_input_error(
                code="invalid_semantic_content_key",
                message=f"invalid semantic content key: {exc}",
            )
    if args.command == "sim-qualify":
        if args.runtime_binding_output and not args.output:
            parser.error("--runtime-binding-output requires --output")
        if args.runtime_binding_output and not args.fixture_id:
            parser.error("--runtime-binding-output requires --fixture-id")
    stochastic_run_input = None
    stochastic_exact_report = None
    stochastic_exact_binding = None
    stochastic_controller_seed: bytearray | None = None
    stochastic_controller_seed_path: Path | None = None
    if args.command == "fair-stochastic-qualification-run":
        try:
            stochastic_run_input = load_fair_stochastic_qualification_input(
                args.input
            )
            stochastic_exact_report = load_qualification_report(
                args.exact_report,
                require_canonical=True,
                require_fixture_id=True,
            )
            stochastic_exact_binding = _load_cli_json_object(
                args.exact_runtime_binding,
                label="exact-simulation runtime binding",
            )
            stochastic_exact_binding = (
                validate_exact_simulation_runtime_binding_document(
                    stochastic_exact_binding,
                    exact_simulation_report=stochastic_exact_report,
                )
            )
            if args.controller_seed_file is not None:
                stochastic_controller_seed_path = Path(
                    args.controller_seed_file
                ).expanduser()
                try:
                    seed_stat = stochastic_controller_seed_path.stat()
                except OSError as exc:
                    raise ValueError(
                        "could not inspect controller seed file "
                        f"{stochastic_controller_seed_path}: {exc}"
                    ) from exc
                if not stochastic_controller_seed_path.is_file():
                    raise ValueError("controller seed path must be a regular file")
                if seed_stat.st_size != 32:
                    raise ValueError(
                        "controller seed file must contain exactly 32 raw bytes"
                    )
        except (TypeError, ValueError) as exc:
            if stochastic_controller_seed is not None:
                scrub_controller_seed_material(stochastic_controller_seed)
            print(
                json.dumps({"valid": False, "error": str(exc)}, sort_keys=True),
                file=sys.stderr,
            )
            raise SystemExit(2) from None
    if args.command == "fair-stochastic-qualification-input-validate":
        try:
            qualification_input = load_fair_stochastic_qualification_input(
                args.input
            )
        except (TypeError, ValueError) as exc:
            print(
                json.dumps({"valid": False, "error": str(exc)}, sort_keys=True),
                file=sys.stderr,
            )
            raise SystemExit(2) from None
        specs_by_mode = {
            mode: sum(
                spec.sampling_mode == mode
                for spec in qualification_input.plan.distribution_specs
            )
            for mode in qualification_input.plan.sampling_modes
        }
        print(
            json.dumps(
                {
                    "schema": qualification_input.schema,
                    "valid": True,
                    "fixture_id": qualification_input.fixture_id,
                    "latent_visibility_inventory_sha256": (
                        qualification_input.latent_visibility_inventory_sha256
                    ),
                    "action_count": len(qualification_input.actions),
                    "distribution_spec_count": len(
                        qualification_input.plan.distribution_specs
                    ),
                    "distribution_specs_by_sampling_mode": specs_by_mode,
                    "evidence_quality_minima_met": (
                        qualification_input.plan.evidence_quality_minima_met
                    ),
                },
                indent=2,
                sort_keys=True,
            )
        )
        return
    if args.command == "fair-stochastic-qualification-validate":
        try:
            fair_validation_report = load_fair_stochastic_qualification_run_report(
                args.report
            )
        except (TypeError, ValueError) as exc:
            print(
                json.dumps({"valid": False, "error": str(exc)}, sort_keys=True),
                file=sys.stderr,
            )
            raise SystemExit(2) from None
        document = fair_validation_report.document
        print(
            json.dumps(
                {
                    "schema": document["schema"],
                    "valid": True,
                    "qualification_run_id": document["qualification_run_id"],
                    "execution_status": document["execution_status"],
                    "runtime_identity_sha256": document[
                        "runtime_identity_sha256"
                    ],
                    "all_gates_passed": fair_validation_report.all_gates_passed,
                    "evidence_candidate_eligible": (
                        fair_validation_report.evidence_candidate_eligible
                    ),
                    "non_authorizing": True,
                    "authorizing_evidence_created": False,
                    "registry_modified": False,
                    "report_sha256": fair_validation_report.report_sha256,
                    "failed_gates": [
                        gate
                        for gate, result in document["gates"].items()
                        if not result["passed"]
                    ],
                },
                indent=2,
                sort_keys=True,
            )
        )
        if (
            args.require_evidence_candidate
            and not fair_validation_report.evidence_candidate_eligible
        ):
            raise SystemExit(2)
        return
    if args.command == "sim-qualification-validate":
        try:
            validation_report = load_qualification_report(
                args.report,
                require_canonical=args.require_canonical,
                require_fixture_id=args.require_fixture_id,
            )
        except (TypeError, ValueError) as exc:
            print(
                json.dumps({"valid": False, "error": str(exc)}, sort_keys=True),
                file=sys.stderr,
            )
            raise SystemExit(2) from None
        print(
            json.dumps(
                {
                    "schema": validation_report["schema"],
                    "valid": True,
                    "fixture_id": validation_report["fixture_id"],
                    "run_id": validation_report["metadata"]["run_id"],
                    "canonical_search_ready_configuration_met": validation_report[
                        "canonical_search_ready_configuration_met"
                    ],
                    "position_search_ready": validation_report[
                        "position_search_ready"
                    ],
                    "position_simulation_search_ready": validation_report[
                        "position_simulation_search_ready"
                    ],
                    "competitive_search_ready": validation_report[
                        "competitive_search_ready"
                    ],
                    "stochastic_rng_sampling_qualified": validation_report[
                        "stochastic_rng_sampling_qualified"
                    ],
                    "competitive_search_readiness_status": validation_report[
                        "competitive_search_readiness_status"
                    ],
                    "real_game_evidence": validation_report["runtime_evidence"][
                        "real_game"
                    ],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return
    if args.command == "sim-qualification-suite":
        try:
            reports = [
                load_qualification_report(
                    path, require_canonical=True, require_fixture_id=True
                )
                for path in args.reports
            ]
            suite = aggregate_qualification_suite(reports)
        except (TypeError, ValueError) as exc:
            print(
                json.dumps(
                    {
                        "search_ready": False,
                        "simulation_search_ready": False,
                        "competitive_search_ready": False,
                        "error": str(exc),
                    },
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            raise SystemExit(2) from None
        if args.output:
            output_path = Path(args.output).expanduser()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                json.dumps(suite, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        print(
            json.dumps(
                {
                    "schema": suite["schema"],
                    "profile": suite["profile"],
                    "search_ready": suite["search_ready"],
                    "simulation_search_ready": suite[
                        "simulation_search_ready"
                    ],
                    "exact_replay_ready": suite["exact_replay_ready"],
                    "competitive_search_ready": suite[
                        "competitive_search_ready"
                    ],
                    "stochastic_rng_sampling_qualified": suite[
                        "stochastic_rng_sampling_qualified"
                    ],
                    "competitive_search_readiness_status": suite[
                        "competitive_search_readiness_status"
                    ],
                    "fixture_ids": suite["fixture_ids"],
                    "action_types_qualified": suite["action_types_qualified"],
                    "action_types_missing": suite["action_types_missing"],
                    "unmet_requirements": suite["unmet_requirements"],
                    "output": str(args.output) if args.output else None,
                },
                indent=2,
                sort_keys=True,
            )
        )
        if not suite["simulation_search_ready"]:
            raise SystemExit(2)
        return
    if args.command == "sim-qualification-suite-validate":
        try:
            suite = load_qualification_suite(args.suite)
        except (TypeError, ValueError) as exc:
            print(
                json.dumps({"valid": False, "error": str(exc)}, sort_keys=True),
                file=sys.stderr,
            )
            raise SystemExit(2) from None
        print(
            json.dumps(
                {
                    "schema": suite["schema"],
                    "valid": True,
                    "search_ready": suite["search_ready"],
                    "simulation_search_ready": suite[
                        "simulation_search_ready"
                    ],
                    "exact_replay_ready": suite["exact_replay_ready"],
                    "competitive_search_ready": suite[
                        "competitive_search_ready"
                    ],
                    "stochastic_rng_sampling_qualified": suite[
                        "stochastic_rng_sampling_qualified"
                    ],
                    "competitive_search_readiness_status": suite[
                        "competitive_search_readiness_status"
                    ],
                    "fixture_ids": suite["fixture_ids"],
                    "unmet_requirements": suite["unmet_requirements"],
                },
                indent=2,
                sort_keys=True,
            )
        )
        if not suite["simulation_search_ready"]:
            raise SystemExit(2)
        return
    with _bridge_error_boundary(args), _client(args) as client:
        live_env = LiveBattleEnv(client)
        if args.command == "fair-stochastic-qualification-run":
            if (
                stochastic_run_input is None
                or stochastic_exact_report is None
                or stochastic_exact_binding is None
            ):
                raise RuntimeError("qualification inputs were not initialized")
            qualification = None
            output_path = Path(args.output).expanduser()
            try:
                if stochastic_controller_seed_path is not None:
                    try:
                        stochastic_controller_seed = _read_controller_seed_file(
                            stochastic_controller_seed_path
                        )
                    except ValueError as exc:
                        _exit_local_input_error(
                            code="invalid_controller_seed_file",
                            message=str(exc),
                        )
                with (
                    IsolatedSimulationEnv.create_from_live(client) as simulation,
                    simulation.snapshot() as root_state,
                ):
                    backend = IsolatedFairStochasticQualificationBackend(
                        simulation,
                        root_state,
                    )
                    qualification = FairStochasticQualificationRunner(
                        backend,
                        plan=stochastic_run_input.plan,
                    ).run(
                        stochastic_run_input.actions,
                        fixture_id=stochastic_run_input.fixture_id,
                        latent_visibility_inventory_sha256=(
                            stochastic_run_input.latent_visibility_inventory_sha256
                        ),
                        exact_simulation_report=stochastic_exact_report,
                        exact_simulation_runtime_binding=stochastic_exact_binding,
                        controller_seed=stochastic_controller_seed,
                        qualification_run_id=args.qualification_run_id,
                    )
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(
                    json.dumps(qualification.to_dict(), indent=2, sort_keys=True)
                    + "\n",
                    encoding="utf-8",
                )
            except (OSError, TypeError, ValueError) as exc:
                print(
                    json.dumps(
                        {"valid": False, "error": str(exc)},
                        sort_keys=True,
                    ),
                    file=sys.stderr,
                )
                raise SystemExit(2) from None
            finally:
                if stochastic_controller_seed is not None:
                    scrub_controller_seed_material(stochastic_controller_seed)
            if qualification is None:
                raise RuntimeError("qualification report was not produced")
            print(
                json.dumps(
                    {
                        "schema": qualification.document["schema"],
                        "qualification_run_id": qualification.document[
                            "qualification_run_id"
                        ],
                        "execution_status": qualification.document[
                            "execution_status"
                        ],
                        "all_gates_passed": qualification.all_gates_passed,
                        "evidence_candidate_eligible": (
                            qualification.evidence_candidate_eligible
                        ),
                        "non_authorizing": True,
                        "report_sha256": qualification.report_sha256,
                        "output": str(output_path),
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
            if not qualification.evidence_candidate_eligible:
                raise SystemExit(2)
            return
        if args.command == "ping":
            print(json.dumps(live_env.ping(), indent=2, sort_keys=True))
            return
        if args.command == "capabilities":
            print(json.dumps(live_env.capabilities(), indent=2, sort_keys=True))
            return
        if args.command == "status":
            print(json.dumps(live_env.status().raw, indent=2, sort_keys=True))
            return
        if args.command == "observe":
            print(json.dumps(live_env.observe(), indent=2, sort_keys=True))
            return
        if args.command == "observe-policy":
            print(json.dumps(live_env.observe(), indent=2, sort_keys=True))
            return
        if args.command == "observe-summary":
            observation = live_env.observe()
            status = live_env.status()
            turn = observation["turn"]
            board = observation["board"]
            print(json.dumps({
                "schema": observation["schema"],
                "battle_identifier": status.battle_identifier,
                "state_hash": status.state_hash,
                "board": {
                    "width": board["width"],
                    "height": board["height"],
                    "cells": len(board["cells"]),
                },
                "active_actor": {
                    "troop_ref": turn.get("active_troop_ref"),
                    "team_ref": turn.get("active_team_ref"),
                },
                "teams": len(observation["teams"]),
                "troops": len(observation["troops"]),
                "commanders": len(observation["commanders"]),
                "initiative_entries": len(observation["initiative"]),
                "missing": observation.get("completeness", {}).get("missing", []),
            }, indent=2, sort_keys=True))
            return
        if args.command == "observe-raw":
            print(json.dumps(live_env.observe_raw(), indent=2, sort_keys=True))
            return
        if args.command == "observe-profile":
            print(json.dumps(live_env.observation_profile(samples=args.samples), indent=2, sort_keys=True))
            return
        if args.command == "sim-observe-profile":
            with IsolatedSimulationEnv.create_from_live(client) as simulation:
                print(json.dumps(simulation.observation_profile(samples=args.samples), indent=2, sort_keys=True))
            return
        if args.command == "sim-step-profile":
            with IsolatedSimulationEnv.create_from_live(client) as simulation:
                action_set = simulation.action_set()
                actions = [dict(action) for action in action_set.actions]
                if args.action_type is not None:
                    actions = [action for action in actions if action.get("type") == args.action_type]
                    if not actions:
                        raise RuntimeError(
                            f"no currently legal concrete {args.action_type!r} action is available"
                        )
                else:
                    priority = ["attack", "move", "wait", "end_turn", "use_troop_ability", "cast_spell"]
                    selected = []
                    for action_type in priority:
                        matches = [action for action in actions if action.get("type") == action_type]
                        if matches:
                            selected = matches
                            break
                    actions = selected or actions
                if not actions:
                    raise RuntimeError("no currently legal concrete action is available to profile")
                action = min(
                    actions,
                    key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")),
                )
                profile = simulation.step_profile(
                    action,
                    samples=args.samples,
                )
                print(json.dumps(profile, indent=2, sort_keys=True))
            return
        if args.command == "spell-catalog":
            observation = live_env.observe()
            print(json.dumps(live_env.spell_catalog(observation), indent=2, sort_keys=True))
            return
        if args.command == "troop-ability-catalog":
            observation = live_env.observe()
            print(json.dumps(live_env.troop_ability_catalog(observation), indent=2, sort_keys=True))
            return
        if args.command == "content-probe":
            controller = ContentDiscoveryController(client)
            kinds = tuple(args.kinds) if args.kinds else CONTENT_KINDS
            print(
                json.dumps(
                    controller.probe(kinds).to_wire(),
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        if args.command == "content-list":
            controller = ContentDiscoveryController(client)
            probe = controller.probe((args.kind,))
            _require_content_kind_usable(args, probe, args.kind)
            print(
                json.dumps(
                    controller.list(args.kind).to_wire(),
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        if args.command == "content-describe":
            if content_describe_key is None:
                raise RuntimeError("semantic content key was not initialized")
            controller = ContentDiscoveryController(client)
            probe = controller.probe((content_describe_key.kind,))
            _require_content_kind_usable(
                args,
                probe,
                content_describe_key.kind,
            )
            listed = controller.list(content_describe_key.kind)
            if not isinstance(listed, ContentListResult):
                print(json.dumps(listed.to_wire(), indent=2, sort_keys=True))
                return
            try:
                described = controller.describe(content_describe_key)
            except KeyError:
                _exit_local_input_error(
                    code="semantic_content_key_not_in_catalog",
                    message=(
                        "semantic content key is absent from the complete runtime "
                        f"catalog: {content_describe_key.raw}"
                    ),
                )
            print(json.dumps(described.to_wire(), indent=2, sort_keys=True))
            return
        if args.command == "legal-actions":
            action_set = live_env.action_set()
            print(json.dumps(action_set.raw, indent=2, sort_keys=True))
            return
        if args.command == "sim-probe":
            print(json.dumps(client.call("battle.sim_probe", {}), indent=2, sort_keys=True))
            return
        if args.command == "sim-list":
            print(
                json.dumps(
                    IsolatedSimulationEnv.list_simulations(client),
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        if args.command == "sim-metrics":
            print(
                json.dumps(
                    IsolatedSimulationEnv.metrics(client),
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        if args.command == "sim-quiescence":
            config = SimulationQualificationConfig(
                cycles=1,
                branch_repeats=2,
                trajectory_depth=1,
                trajectory_repeats=2,
                tree_depth=1,
                tree_branching=1,
                tree_max_nodes=2,
                parallel_sims=1,
                quiescence_checks=args.checks,
                quiescence_interval=args.interval,
            )
            print(
                json.dumps(
                    SimulationQualifier(live_env, config).check_quiescence(),
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        if args.command == "sim-qualify":
            required_action_types = set(args.require_action_type or [])
            if args.require_all_action_types:
                required_action_types.update(ACTION_TYPES)
            config = SimulationQualificationConfig(
                cycles=args.cycles,
                branch_repeats=args.branch_repeats,
                trajectory_depth=args.trajectory_depth,
                trajectory_repeats=args.trajectory_repeats,
                tree_depth=args.tree_depth,
                tree_branching=args.tree_branching,
                tree_max_nodes=args.tree_max_nodes,
                parallel_sims=args.parallel_sims,
                spell_resolution_max_nodes=args.spell_resolution_max_nodes,
                spell_resolution_timeout=args.spell_resolution_timeout,
                memory_growth_limit_mb=args.memory_growth_limit_mb,
                required_action_types=tuple(sorted(required_action_types)),
                quiescence_checks=args.quiescence_checks,
                quiescence_interval=args.quiescence_interval,
            )
            qualifier = SimulationQualifier(
                live_env,
                config,
                fixture_id=args.fixture_id,
                run_id=args.run_id,
            )
            runtime_binding = None
            if args.runtime_binding_output:
                qualification_report, runtime_binding = (
                    qualifier.run_with_runtime_binding()
                )
            else:
                qualification_report = qualifier.run()
            if args.output:
                output_path = Path(args.output).expanduser()
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(
                    json.dumps(qualification_report, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
            if args.runtime_binding_output:
                binding_path = Path(args.runtime_binding_output).expanduser()
                binding_path.parent.mkdir(parents=True, exist_ok=True)
                binding_path.write_text(
                    json.dumps(runtime_binding, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
            summary = {
                "schema": qualification_report["schema"],
                "fixture_id": qualification_report["fixture_id"],
                "run_id": qualification_report["metadata"]["run_id"],
                "real_game_evidence": qualification_report["runtime_evidence"][
                    "real_game"
                ],
                "verified": qualification_report["verified"],
                "configured_checks_passed": qualification_report[
                    "configured_checks_passed"
                ],
                "search_ready": qualification_report["search_ready"],
                "position_search_ready": qualification_report[
                    "position_search_ready"
                ],
                "exact_replay_ready": qualification_report["exact_replay_ready"],
                "simulation_search_ready": qualification_report[
                    "simulation_search_ready"
                ],
                "position_simulation_search_ready": qualification_report[
                    "position_simulation_search_ready"
                ],
                "stochastic_rng_sampling_qualified": qualification_report[
                    "stochastic_rng_sampling_qualified"
                ],
                "competitive_search_ready": qualification_report[
                    "competitive_search_ready"
                ],
                "competitive_search_readiness_status": qualification_report[
                    "competitive_search_readiness_status"
                ],
                "canonical_search_ready_profile_met": qualification_report[
                    "canonical_search_ready_profile_met"
                ],
                "canonical_search_ready_configuration_met": qualification_report[
                    "canonical_search_ready_configuration_met"
                ],
                "canonical_search_ready_evidence_met": qualification_report[
                    "canonical_search_ready_evidence_met"
                ],
                "exact_replay_profile_unmet_requirements": qualification_report[
                    "exact_replay_profile"
                ]["unmet_requirements"],
                "search_ready_profile_unmet_requirements": qualification_report[
                    "exact_replay_profile"
                ]["unmet_requirements"],
                "live_unchanged": qualification_report["live_battle"]["unchanged"],
                "resource_leaks": qualification_report["resource_leaks"]["verified"],
                "memory_stable": qualification_report["memory"]["stable"],
                "root_action_types_available": qualification_report[
                    "root_action_types_available"
                ],
                "root_action_types_qualified": qualification_report[
                    "root_action_types_qualified"
                ],
                "trajectory_action_types_qualified": qualification_report[
                    "trajectory_action_types_qualified"
                ],
                "tree_action_types_qualified": qualification_report[
                    "tree_action_types_qualified"
                ],
                "run_action_types_qualified": qualification_report[
                    "run_action_types_qualified"
                ],
                "run_action_types_missing": qualification_report[
                    "run_action_types_missing"
                ],
                "required_action_types_missing": qualification_report[
                    "required_action_types_missing"
                ],
                "global_regression_coverage_status": qualification_report[
                    "global_regression_coverage_status"
                ],
                # Compatibility fields retained in the compact stdout contract.
                "global_regression_coverage_complete": qualification_report[
                    "global_regression_coverage_complete"
                ],
                "global_action_types_not_present_in_position": qualification_report[
                    "global_action_types_not_present_in_position"
                ],
                "phases": {
                    name: bool(phase.get("verified", False))
                    for name, phase in qualification_report["phases"].items()
                },
                "performance": qualification_report["performance"],
                "elapsed_ms": qualification_report["elapsed_ms"],
                "output": str(args.output) if args.output else None,
                "runtime_binding_output": (
                    str(args.runtime_binding_output)
                    if args.runtime_binding_output
                    else None
                ),
            }
            print(json.dumps(summary, indent=2, sort_keys=True))
            if not qualification_report["verified"] or (
                args.require_search_ready and not qualification_report["search_ready"]
            ) or (
                args.require_simulation_search_ready
                and not qualification_report["simulation_search_ready"]
            ):
                raise SystemExit(2)
            return
        if args.command == "sim-smoke":
            if args.repeats < 2:
                raise SystemExit("--repeats must be >= 2")
            live_before = live_env.status()
            simulation = IsolatedSimulationEnv.create_from_live(client)
            smoke_report: dict[str, Any] | None = None
            destroyed = False
            try:
                action_set = simulation.action_set()
                if not action_set.complete:
                    raise SystemExit(
                        "isolated simulation action set is incomplete: "
                        + "; ".join(action_set.incomplete_reasons)
                    )
                requested_type = args.action_type
                smoke_action: dict[str, Any] | None = None
                if requested_type == "cast_spell" and action_set.spell_actions:
                    resolution = simulation.resolve_spell_choice(
                        action_set.spell_actions[0],
                        max_nodes=4096,
                        timeout=2.0,
                    )
                    if resolution.resolved:
                        smoke_action = resolution.action
                    else:
                        raise SystemExit(
                            "could not resolve isolated spell for smoke test: "
                            f"stale={resolution.stale_action} "
                            f"incomplete={resolution.incomplete} "
                            f"exhausted={resolution.resolution_exhausted} "
                            f"nodes={resolution.resolution_nodes}"
                        )
                elif requested_type is not None:
                    smoke_action = next(
                        (
                            candidate
                            for candidate in action_set.actions
                            if candidate.get("type") == requested_type
                        ),
                        None,
                    )
                    if smoke_action is None:
                        raise SystemExit(
                            f"isolated simulation has no {requested_type!r} action in the current state"
                        )
                else:
                    smoke_action = next(
                        (candidate for candidate in action_set.actions if candidate.get("type") == "attack"),
                        None,
                    )
                    if smoke_action is None:
                        smoke_action = next(iter(action_set.actions), None)

                if smoke_action is None:
                    raise SystemExit("isolated simulation has no concrete action to test")

                smoke_branch = simulation.check_branch_determinism(
                    dict(smoke_action),
                    repeats=args.repeats,
                )
                live_after = live_env.status()
                smoke_report = {
                    "schema": "soc-isolated-sim-smoke/0.4.4",
                    "simulation_id": simulation.simulation_id,
                    "simulation_backend": simulation.simulation_backend,
                    "creation": simulation.creation_info,
                    "action": smoke_action,
                    "branch": smoke_branch.to_dict(),
                    "live_before_hash": live_before.state_hash,
                    "live_after_hash": live_after.state_hash,
                    "live_unchanged": live_before.state_hash == live_after.state_hash,
                }
            finally:
                destroyed = simulation.destroy()

            if smoke_report is None:
                raise RuntimeError("isolated simulation smoke test produced no report")
            remaining = IsolatedSimulationEnv.list_simulations(client)
            remaining_ids = {
                str(item.get("simulation_id"))
                for item in remaining.get("simulations", [])
                if item.get("simulation_id") is not None
            }
            smoke_report["destroyed"] = destroyed
            smoke_report["remaining_simulations"] = int(remaining.get("count", -1))
            smoke_report["simulation_released"] = (
                simulation.simulation_id not in remaining_ids
            )
            smoke_report["verified"] = (
                bool(smoke_report["branch"]["deterministic"])
                and bool(smoke_report["branch"]["base_restored"])
                and bool(smoke_report["live_unchanged"])
                and destroyed
                and smoke_report["simulation_released"]
            )
            print(json.dumps(smoke_report, indent=2, sort_keys=True))
            if not smoke_report["verified"]:
                raise SystemExit(2)
            return
        if args.command == "actions-summary":
            action_set = live_env.action_set()
            by_type: dict[str, int] = {}
            for action in action_set.actions:
                key = str(action.get("type", "unknown"))
                by_type[key] = by_type.get(key, 0) + 1
            if action_set.spell_actions:
                by_type["cast_spell"] = by_type.get("cast_spell", 0) + len(action_set.spell_actions)
            spells = sorted({
                str(action.get("spell"))
                for action in [*action_set.actions, *action_set.spell_actions]
                if action.get("spell") is not None
                and action.get("type") in {"cast_spell", "cast_spell_choice"}
            })
            abilities = sorted({
                str(action.get("ability"))
                for action in action_set.actions
                if action.get("type") == "use_troop_ability" and action.get("ability") is not None
            })
            print(json.dumps({
                "schema": action_set.raw.get("schema"),
                "actor": {
                    "troop_ref": action_set.troop_ref,
                    "team_ref": action_set.team_ref,
                    "commander_ref": action_set.commander_ref,
                },
                "complete": action_set.complete,
                "incomplete_reasons": list(action_set.incomplete_reasons),
                "count": len(action_set.actions) + len(action_set.spell_actions),
                "concrete_count": len(action_set.actions),
                "spell_action_count": len(action_set.spell_actions),
                "by_type": by_type,
                "spells": spells,
                "troop_abilities": abilities,
                "diagnostics": action_set.raw.get("diagnostics", {}),
            }, indent=2, sort_keys=True))
            return
        if args.command == "try-action":
            action_set = live_env.action_set()
            if not action_set.complete:
                raise SystemExit(
                    "refusing to act from an incomplete action set: "
                    + "; ".join(action_set.incomplete_reasons)
                )
            try_action_value = next(
                (candidate for candidate in action_set.actions if candidate.get("type") == args.action_type),
                None,
            )
            if (
                try_action_value is None
                and args.action_type == "cast_spell"
                and action_set.spell_actions
            ):
                resolution = live_env.resolve_spell_choice(
                    action_set.spell_actions[0],
                )
                if not resolution.resolved:
                    print(json.dumps({
                        "action": None,
                        "resolved": False,
                        "stale_action": resolution.stale_action,
                        "stale_reason": resolution.stale_reason,
                        "incomplete": resolution.incomplete,
                        "incomplete_reason": resolution.incomplete_reason,
                        "resolution_exhausted": resolution.resolution_exhausted,
                        "resolution_nodes": resolution.resolution_nodes,
                    }, indent=2, sort_keys=True))
                    return
                try_action_value = resolution.action
            if try_action_value is None:
                raise SystemExit(f"no legal {args.action_type!r} action in the current state")
            try_action_result = live_env.step(try_action_value)
            print(json.dumps({
                "action": try_action_value,
                "reward": try_action_result.reward,
                "reward_perspective_team_ref": (
                    try_action_result.reward_perspective_team_ref
                ),
                "reward_perspective_role": try_action_result.reward_perspective_role,
                "terminated": try_action_result.terminated,
                "truncated": try_action_result.truncated,
                "accepted": try_action_result.accepted,
                "stale_action": try_action_result.stale_action,
                "stale_reason": try_action_result.stale_reason,
                "state_hash": live_env.status().state_hash,
            }, indent=2, sort_keys=True))
            return
        if args.command == "snapshot-smoke":
            if not args.allow_live_restore:
                raise SystemExit(
                    "Refusing to restore an attached rendered battle. Re-run with "
                    "--allow-live-restore only for a disposable diagnostic battle."
                )
            attached_snapshot_env = AttachedSimulationEnv(client)
            before = attached_snapshot_env.status()
            snapshot_value = attached_snapshot_env.save_state(include_payload=False)
            released = False
            try:
                attached_snapshot_env.load_state(snapshot_value.snapshot_id)
                restored_hash = attached_snapshot_env.status().state_hash
            finally:
                released = attached_snapshot_env.release_state(
                    snapshot_value.snapshot_id
                )
            snapshot_report = {
                "snapshot_id": snapshot_value.snapshot_id,
                "saved_hash": snapshot_value.state_hash,
                "before_hash": before.state_hash,
                "restored_hash": restored_hash,
                "hashes_match": snapshot_value.state_hash == restored_hash,
                "snapshot_released": released,
                "warning": "attached restore is renderer-unsafe in v0.4.3",
            }
            print(json.dumps(snapshot_report, indent=2, sort_keys=True))
            if not snapshot_report["hashes_match"] or not released:
                raise SystemExit(2)
            return

        if args.command == "branch-test":
            capabilities = live_env.capabilities()
            if args.repeats < 2:
                raise SystemExit("--repeats must be >= 2")

            if capabilities.get("isolated_simulation") is True:
                with IsolatedSimulationEnv.create_from_live(
                    client
                ) as isolated_branch_env:
                    branch_test_report = _branch_test_report(
                        isolated_branch_env, args
                    )
                    branch_test_report["live_source_unchanged"] = (
                        live_env.status().state_hash
                        == isolated_branch_env.creation_info.get("source_state_hash")
                    )
                    branch_test_report["verified"] = bool(
                        branch_test_report["verified"]
                        and branch_test_report["live_source_unchanged"]
                    )
            else:
                if not args.allow_attached_branching:
                    raise SystemExit(
                        "The current backend has no isolated simulation. Re-run with "
                        "--allow-attached-branching only for one explicit action family on "
                        "a disposable diagnostic battle."
                    )
                requested = args.action_type or []
                if args.all_actions or len(requested) != 1:
                    raise SystemExit(
                        "Refusing multi-action attached branching: queued/reactive SoC work can escape "
                        "after the atomic RPC and corrupt the rendered battle. Use exactly one "
                        "--action-type only on a disposable diagnostic battle."
                    )
                branch_test_report = _branch_test_report(
                    AttachedSimulationEnv(client), args
                )
                branch_test_report["warning"] = (
                    "attached branching is diagnostic only and is not search-safe"
                )

            print(json.dumps(branch_test_report, indent=2, sort_keys=True))
            if not branch_test_report["verified"]:
                raise SystemExit(2)
            return

        if args.command == "random-live":
            agent = RandomAgent(args.seed)
            initial_observation = live_env.observe()
            initial = live_env.status()
            controlled_team_ref = None
            if args.role is not None:
                controlled_team_ref = next(
                    team["team_ref"]
                    for team in initial_observation["teams"]
                    if team["role"] == args.role
                )
            print(
                json.dumps(
                    {
                        "attached": True,
                        "battle_identifier": initial.battle_identifier,
                        "state_hash": initial.state_hash,
                        "is_active": initial.active,
                        "is_finalized": initial.finalized,
                        "controlled_role": args.role,
                    },
                    sort_keys=True,
                )
            )

            completed_steps = 0
            stale_retries = 0
            while completed_steps < args.max_steps:
                status = live_env.wait_until_actionable(
                    team_ref=controlled_team_ref,
                    timeout=args.turn_timeout,
                    poll_interval=args.poll_interval,
                )
                if status.finalized or not status.active:
                    print(
                        json.dumps(
                            {"step": completed_steps, "terminal": True, "reason": "battle_inactive"},
                            sort_keys=True,
                        )
                    )
                    return

                observation = live_env.observe()
                if (
                    controlled_team_ref is not None
                    and observation["turn"]["active_team_ref"]
                    != controlled_team_ref
                ):
                    time.sleep(args.poll_interval)
                    continue
                action_set = live_env.action_set()
                if not action_set.complete:
                    raise SystemExit(
                        "refusing to act from an incomplete action set: "
                        + "; ".join(action_set.incomplete_reasons)
                    )
                top_level_actions = [*action_set.actions, *action_set.spell_actions]
                if not top_level_actions:
                    # The battle can transiently have a current actor while command
                    # processing/animations advance. Poll instead of treating that as
                    # a terminal game state.
                    time.sleep(args.poll_interval)
                    continue
                top_level_action = agent.choose_action(top_level_actions)
                if top_level_action.get("type") == "cast_spell_choice":
                    resolution = live_env.resolve_spell_choice(
                        top_level_action,
                        max_nodes=4096,
                        timeout=1.5,
                    )
                    if resolution.stale_action:
                        stale_retries += 1
                        time.sleep(args.poll_interval)
                        continue
                    if not resolution.resolved or resolution.action is None:
                        # A debug/random runner must never hang on a combinatorial spell.
                        # Fall back to an immediately executable action when the bounded
                        # factorized resolver cannot find a completion quickly.
                        if resolution.resolution_exhausted and action_set.actions:
                            action = agent.choose_action(action_set.actions)
                        else:
                            raise SystemExit(
                                "failed to resolve a supposedly complete spell action: "
                                + str(
                                    resolution.incomplete_reason
                                    or (
                                        "resolution budget exhausted"
                                        if resolution.resolution_exhausted
                                        else "no legal target completion"
                                    )
                                )
                            )
                    else:
                        action = resolution.action
                else:
                    action = top_level_action
                result = live_env.step(action)
                if result.stale_action:
                    stale_retries += 1
                    time.sleep(args.poll_interval)
                    continue

                print(
                    json.dumps(
                        {
                            "step": completed_steps,
                            "action": action,
                            "legal_action_count": len(top_level_actions),
                            "reward": result.reward,
                            "reward_perspective_role": (
                                result.reward_perspective_role
                            ),
                            "terminated": result.terminated,
                            "truncated": result.truncated,
                            "state_hash": live_env.status().state_hash,
                            "stale_retries": stale_retries,
                        },
                        sort_keys=True,
                    )
                )
                completed_steps += 1
                if result.terminated or result.truncated:
                    return
            raise SystemExit("max steps reached before terminal state")

        env = BattleEnv(client)
        reset = env.reset(seed=args.seed)
        agent = RandomAgent(args.seed)
        print(json.dumps(reset.observation, sort_keys=True))
        for step_no in range(args.max_steps):
            action_set = env.action_set()
            if not action_set.complete:
                raise SystemExit(
                    "refusing to act from an incomplete action set: "
                    + "; ".join(action_set.incomplete_reasons)
                )
            if not action_set.actions:
                print(f"terminal/no-actions after {step_no} steps")
                return
            action = agent.choose_action(action_set.actions)
            result = env.step(action)
            print(
                json.dumps(
                    {
                        "step": step_no,
                        "action": action,
                        "reward": result.reward,
                        "terminated": result.terminated,
                        "truncated": result.truncated,
                        "observation": result.observation,
                    },
                    sort_keys=True,
                )
            )
            if result.terminated or result.truncated:
                return
        raise SystemExit("max steps reached before terminal state")


def _branch_test_report(
    sim_env: AttachedSimulationEnv | IsolatedSimulationEnv,
    args: argparse.Namespace,
) -> dict[str, Any]:
    base_status = sim_env.status()
    action_set = sim_env.action_set()
    if not action_set.complete:
        raise SystemExit(
            "refusing to branch from an incomplete action set: "
            + "; ".join(action_set.incomplete_reasons)
        )

    available_types = {str(action.get("type")) for action in action_set.actions}
    if action_set.spell_actions:
        available_types.add("cast_spell")
    requested_types = set(args.action_type) if args.action_type else set(available_types)
    candidates: list[tuple[str, dict[str, Any]]] = []
    resolution_issues: list[dict[str, Any]] = []
    seen_types: set[str] = set()

    top_level = [*action_set.spell_actions, *action_set.actions]
    for top_action in top_level:
        action_type = (
            "cast_spell"
            if top_action.get("type") == "cast_spell_choice"
            else str(top_action.get("type"))
        )
        if action_type not in requested_types:
            continue
        if not args.all_actions and action_type in seen_types:
            continue

        concrete = top_action
        if top_action.get("type") == "cast_spell_choice":
            resolution = sim_env.resolve_spell_choice(
                top_action,
                max_nodes=args.spell_resolution_max_nodes,
                timeout=args.spell_resolution_timeout,
            )
            if not resolution.resolved or resolution.action is None:
                resolution_issues.append({
                    "action_type": action_type,
                    "spell": top_action.get("spell"),
                    "stale_action": resolution.stale_action,
                    "stale_reason": resolution.stale_reason,
                    "incomplete": resolution.incomplete,
                    "incomplete_reason": resolution.incomplete_reason,
                    "resolution_exhausted": resolution.resolution_exhausted,
                    "resolution_nodes": resolution.resolution_nodes,
                })
                continue
            concrete = resolution.action

        candidates.append((action_type, dict(concrete)))
        seen_types.add(action_type)

    if not candidates:
        return {
            "schema": "soc-branch-test/0.4.5",
            "simulation_backend": sim_env.simulation_backend,
            "deterministic": False,
            "coverage_complete": False,
            "verified": False,
            "reason": "no_requested_action_available",
            "requested_action_types": sorted(requested_types),
            "resolution_issues": resolution_issues,
        }

    started = time.perf_counter()
    tests = []
    for action_type, action in candidates:
        try:
            branch_result = sim_env.check_branch_determinism(
                action,
                repeats=args.repeats,
            )
            item = branch_result.to_dict()
            item["action_type"] = action_type
        except (ProtocolError, RemoteError, RuntimeError, TypeError, ValueError) as exc:
            item = {
                "action_type": action_type,
                "action": action,
                "deterministic": False,
                "base_restored": (
                    sim_env.status().state_hash == base_status.state_hash
                ),
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
        tests.append(item)

    final_status = sim_env.status()
    tested_types = sorted({item["action_type"] for item in tests})
    tested_type_set = set(tested_types)
    unavailable_types = sorted(requested_types - tested_type_set)
    known_unavailable_types = sorted(ACTION_TYPES - available_types)
    base_restored = final_status.state_hash == base_status.state_hash
    deterministic = (
        bool(tests)
        and base_restored
        and all(item["deterministic"] and item["base_restored"] for item in tests)
    )
    semantic_deterministic = (
        bool(tests)
        and base_restored
        and all(item.get("semantic_deterministic", item["deterministic"]) for item in tests)
    )
    coverage_complete = not resolution_issues and requested_types <= tested_type_set
    verified = deterministic and semantic_deterministic and coverage_complete
    return {
        "schema": "soc-branch-test/0.4.5",
        "simulation_backend": sim_env.simulation_backend,
        "restore_renderer_safe": sim_env.restore_renderer_safe,
        "battle_identifier": final_status.battle_identifier,
        "base_state_hash": base_status.state_hash,
        "final_state_hash": final_status.state_hash,
        "base_restored": base_restored,
        "repeats": args.repeats,
        "all_actions": args.all_actions,
        "available_action_types": sorted(available_types),
        "tested_action_types": tested_types,
        "unavailable_action_types": unavailable_types,
        "known_action_types_not_available": known_unavailable_types,
        "resolution_issues": resolution_issues,
        "tests": tests,
        "deterministic": deterministic,
        "semantic_deterministic": semantic_deterministic,
        "coverage_complete": coverage_complete,
        "verified": verified,
        "elapsed_ms": (time.perf_counter() - started) * 1000.0,
    }


if __name__ == "__main__":
    main()
