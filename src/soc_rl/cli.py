from __future__ import annotations

import argparse
import json
import time

from .actions import ACTION_TYPES
from .agents.random_agent import RandomAgent
from .client import BridgeClient
from .env import AttachedSimulationEnv, BattleEnv, IsolatedSimulationEnv, LiveBattleEnv
from .observation import policy_view, state_hash as observation_state_hash
from .protocol import DEFAULT_HOST, DEFAULT_PORT
from .qualification import SimulationQualificationConfig, SimulationQualifier


def _client(args: argparse.Namespace) -> BridgeClient:
    return BridgeClient(args.host, args.port, args.timeout)


def main() -> None:
    parser = argparse.ArgumentParser(prog="soc-rl")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--timeout", type=float, default=10.0)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("ping")
    sub.add_parser("capabilities")
    sub.add_parser("status")
    sub.add_parser("observe")
    sub.add_parser("observe-policy")
    sub.add_parser("observe-summary")
    sub.add_parser("observe-raw")
    sub.add_parser("legal-actions")
    sub.add_parser("actions-summary")
    sub.add_parser("sim-probe")
    sub.add_parser("sim-list")
    sub.add_parser("sim-metrics")
    sim_quiescence = sub.add_parser("sim-quiescence")
    sim_quiescence.add_argument("--checks", type=int, default=5)
    sim_quiescence.add_argument("--interval", type=float, default=0.05)
    sim_qualify = sub.add_parser("sim-qualify")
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
    sim_smoke = sub.add_parser("sim-smoke")
    sim_smoke.add_argument("--repeats", type=int, default=5)
    sim_smoke.add_argument(
        "--action-type",
        choices=sorted(ACTION_TYPES),
        default=None,
        help="action family to branch; default prefers attack then the first available concrete action",
    )
    try_action = sub.add_parser("try-action")
    try_action.add_argument("action_type", choices=sorted(ACTION_TYPES))

    snapshot = sub.add_parser("snapshot-smoke")
    snapshot.add_argument(
        "--allow-live-restore",
        action="store_true",
        help="required because attached restore can desync the rendered client",
    )

    branch = sub.add_parser("branch-test")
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

    live = sub.add_parser("random-live")
    live.add_argument("--seed", type=int, default=1)
    live.add_argument("--max-steps", type=int, default=500)
    live.add_argument("--team-id", type=int, default=None)
    live.add_argument("--poll-interval", type=float, default=0.05)
    live.add_argument("--turn-timeout", type=float, default=30.0)

    play = sub.add_parser("random-play")
    play.add_argument("--seed", type=int, default=1)
    play.add_argument("--max-steps", type=int, default=100)

    args = parser.parse_args()
    with _client(args) as client:
        live_env = LiveBattleEnv(client)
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
            print(json.dumps(policy_view(live_env.observe()), indent=2, sort_keys=True))
            return
        if args.command == "observe-summary":
            observation = live_env.observe()
            turn = observation["turn"]
            board = observation["board"]
            print(json.dumps({
                "schema": observation["schema"],
                "battle_identifier": observation["control"]["battle_identifier"],
                "state_hash": observation["control"]["state_hash"],
                "board": {
                    "width": board["width"],
                    "height": board["height"],
                    "cells": len(board["cells"]),
                },
                "active_actor": {
                    "troop_id": turn.get("active_troop_id"),
                    "team_id": turn.get("active_team_id"),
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
            report = SimulationQualifier(live_env, config).run()
            if args.output:
                from pathlib import Path

                output_path = Path(args.output).expanduser()
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(
                    json.dumps(report, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
            summary = {
                "schema": report["schema"],
                "verified": report["verified"],
                "search_ready": report["search_ready"],
                "live_unchanged": report["live_battle"]["unchanged"],
                "resource_leaks": report["resource_leaks"]["verified"],
                "memory_stable": report["memory"]["stable"],
                "global_regression_coverage_complete": report["global_regression_coverage_complete"],
                "global_action_types_not_present_in_position": report["global_action_types_not_present_in_position"],
                "phases": {
                    name: bool(phase.get("verified", False))
                    for name, phase in report["phases"].items()
                },
                "performance": report["performance"],
                "elapsed_ms": report["elapsed_ms"],
                "output": str(args.output) if args.output else None,
            }
            print(json.dumps(summary, indent=2, sort_keys=True))
            if not report["verified"]:
                raise SystemExit(2)
            return
        if args.command == "sim-smoke":
            if args.repeats < 2:
                raise SystemExit("--repeats must be >= 2")
            live_before = live_env.status()
            simulation = IsolatedSimulationEnv.create_from_live(client)
            report: dict | None = None
            destroyed = False
            try:
                action_set = simulation.action_set()
                if not action_set.complete:
                    raise SystemExit(
                        "isolated simulation action set is incomplete: "
                        + "; ".join(action_set.incomplete_reasons)
                    )
                requested_type = args.action_type
                action = None
                if requested_type == "cast_spell" and action_set.spell_actions:
                    resolution = simulation.resolve_spell_choice(
                        action_set.spell_actions[0],
                        expected_state_hash=action_set.state_hash,
                        max_nodes=4096,
                        timeout=2.0,
                    )
                    if resolution.resolved:
                        action = resolution.action
                    else:
                        raise SystemExit(
                            "could not resolve isolated spell for smoke test: "
                            f"stale={resolution.stale_action} "
                            f"incomplete={resolution.incomplete} "
                            f"exhausted={resolution.resolution_exhausted} "
                            f"nodes={resolution.resolution_nodes}"
                        )
                elif requested_type is not None:
                    action = next(
                        (
                            candidate
                            for candidate in action_set.actions
                            if candidate.get("type") == requested_type
                        ),
                        None,
                    )
                    if action is None:
                        raise SystemExit(
                            f"isolated simulation has no {requested_type!r} action in the current state"
                        )
                else:
                    action = next(
                        (candidate for candidate in action_set.actions if candidate.get("type") == "attack"),
                        None,
                    )
                    if action is None:
                        action = next(iter(action_set.actions), None)

                if action is None:
                    raise SystemExit("isolated simulation has no concrete action to test")

                branch = simulation.check_branch_determinism(
                    dict(action),
                    repeats=args.repeats,
                    expected_troop_id=action_set.troop_id,
                    expected_team_id=action_set.team_id,
                )
                live_after = live_env.status()
                report = {
                    "schema": "soc-isolated-sim-smoke/0.4.4",
                    "simulation_id": simulation.simulation_id,
                    "simulation_backend": simulation.simulation_backend,
                    "creation": simulation.creation_info,
                    "action": action,
                    "branch": branch.to_dict(),
                    "live_before_hash": live_before.state_hash,
                    "live_after_hash": live_after.state_hash,
                    "live_unchanged": live_before.state_hash == live_after.state_hash,
                }
            finally:
                destroyed = simulation.destroy()

            if report is None:
                raise RuntimeError("isolated simulation smoke test produced no report")
            remaining = IsolatedSimulationEnv.list_simulations(client)
            remaining_ids = {
                str(item.get("simulation_id"))
                for item in remaining.get("simulations", [])
                if item.get("simulation_id") is not None
            }
            report["destroyed"] = destroyed
            report["remaining_simulations"] = int(remaining.get("count", -1))
            report["simulation_released"] = simulation.simulation_id not in remaining_ids
            report["verified"] = (
                bool(report["branch"]["deterministic"])
                and bool(report["branch"]["base_restored"])
                and bool(report["live_unchanged"])
                and destroyed
                and report["simulation_released"]
            )
            print(json.dumps(report, indent=2, sort_keys=True))
            if not report["verified"]:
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
                "battle_identifier": action_set.raw.get("battle_identifier"),
                "state_hash": action_set.state_hash,
                "actor": {"troop_id": action_set.troop_id, "team_id": action_set.team_id},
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
            action = next(
                (candidate for candidate in action_set.actions if candidate.get("type") == args.action_type),
                None,
            )
            if action is None and args.action_type == "cast_spell" and action_set.spell_actions:
                resolution = live_env.resolve_spell_choice(
                    action_set.spell_actions[0],
                    expected_state_hash=action_set.state_hash,
                )
                if not resolution.resolved:
                    print(json.dumps({
                        "action": None,
                        "resolved": False,
                        "stale_action": resolution.stale_action,
                        "stale_reason": resolution.stale_reason,
                        "state_hash": resolution.state_hash,
                        "incomplete": resolution.incomplete,
                        "incomplete_reason": resolution.incomplete_reason,
                        "resolution_exhausted": resolution.resolution_exhausted,
                        "resolution_nodes": resolution.resolution_nodes,
                    }, indent=2, sort_keys=True))
                    return
                action = resolution.action
            if action is None:
                raise SystemExit(f"no legal {args.action_type!r} action in the current state")
            result = live_env.step(
                action,
                expected_state_hash=action_set.state_hash,
                expected_troop_id=action_set.troop_id,
                expected_team_id=action_set.team_id,
            )
            print(json.dumps({
                "action": action,
                "reward": result.reward,
                "terminated": result.terminated,
                "truncated": result.truncated,
                "state_hash": observation_state_hash(result.observation),
                "info": result.info,
            }, indent=2, sort_keys=True))
            return
        if args.command == "snapshot-smoke":
            if not args.allow_live_restore:
                raise SystemExit(
                    "Refusing to restore an attached rendered battle. Re-run with "
                    "--allow-live-restore only for a disposable diagnostic battle."
                )
            sim_env = AttachedSimulationEnv(client)
            before = sim_env.status()
            snapshot_value = sim_env.save_state(include_payload=False)
            released = False
            try:
                restored = sim_env.load_state(snapshot_value.snapshot_id)
                restored_hash = observation_state_hash(restored)
            finally:
                released = sim_env.release_state(snapshot_value.snapshot_id)
            result = {
                "snapshot_id": snapshot_value.snapshot_id,
                "saved_hash": snapshot_value.state_hash,
                "before_hash": before.state_hash,
                "restored_hash": restored_hash,
                "hashes_match": snapshot_value.state_hash == restored_hash,
                "snapshot_released": released,
                "warning": "attached restore is renderer-unsafe in v0.4.3",
            }
            print(json.dumps(result, indent=2, sort_keys=True))
            if not result["hashes_match"] or not released:
                raise SystemExit(2)
            return

        if args.command == "branch-test":
            capabilities = live_env.capabilities()
            if args.repeats < 2:
                raise SystemExit("--repeats must be >= 2")

            if capabilities.get("isolated_simulation", False):
                with IsolatedSimulationEnv.create_from_live(client) as sim_env:
                    report = _branch_test_report(sim_env, args)
                    report["live_source_unchanged"] = (
                        live_env.status().state_hash
                        == sim_env.creation_info.get("source_state_hash")
                    )
                    report["verified"] = bool(report["verified"] and report["live_source_unchanged"])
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
                report = _branch_test_report(AttachedSimulationEnv(client), args)
                report["warning"] = (
                    "attached branching is diagnostic only and is not search-safe"
                )

            print(json.dumps(report, indent=2, sort_keys=True))
            if not report["verified"]:
                raise SystemExit(2)
            return

        if args.command == "random-live":
            agent = RandomAgent(args.seed)
            initial = live_env.status()
            print(
                json.dumps(
                    {
                        "attached": True,
                        "battle_identifier": initial.battle_identifier,
                        "state_hash": initial.state_hash,
                        "is_active": initial.active,
                        "is_finalized": initial.finalized,
                        "controlled_team_id": args.team_id,
                    },
                    sort_keys=True,
                )
            )

            completed_steps = 0
            stale_retries = 0
            while completed_steps < args.max_steps:
                status = live_env.wait_until_actionable(
                    team_id=args.team_id,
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
                if args.team_id is not None and action_set.team_id != args.team_id:
                    time.sleep(args.poll_interval)
                    continue

                top_level_action = agent.choose_action(top_level_actions)
                if top_level_action.get("type") == "cast_spell_choice":
                    resolution = live_env.resolve_spell_choice(
                        top_level_action,
                        expected_state_hash=action_set.state_hash,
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
                result = live_env.step(
                    action,
                    expected_state_hash=action_set.state_hash,
                    expected_troop_id=action_set.troop_id,
                    expected_team_id=action_set.team_id,
                )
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
                            "terminated": result.terminated,
                            "truncated": result.truncated,
                            "state_hash": observation_state_hash(result.observation),
                            "stale_retries": stale_retries,
                            "info": result.info,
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
            result = env.step(
                action,
                expected_state_hash=action_set.state_hash,
                expected_troop_id=action_set.troop_id,
                expected_team_id=action_set.team_id,
            )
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


def _branch_test_report(sim_env, args: argparse.Namespace) -> dict:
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
    candidates: list[tuple[str, dict]] = []
    resolution_issues: list[dict] = []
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
                expected_state_hash=action_set.state_hash,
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
                expected_troop_id=action_set.troop_id,
                expected_team_id=action_set.team_id,
            )
            item = branch_result.to_dict()
            item["action_type"] = action_type
        except Exception as exc:
            item = {
                "action_type": action_type,
                "action": action,
                "deterministic": False,
                "base_restored": sim_env.status().state_hash == action_set.state_hash,
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
        tests.append(item)

    final_status = sim_env.status()
    tested_types = sorted({item["action_type"] for item in tests})
    tested_type_set = set(tested_types)
    unavailable_types = sorted(requested_types - tested_type_set)
    known_unavailable_types = sorted(ACTION_TYPES - available_types)
    base_restored = final_status.state_hash == action_set.state_hash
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
        "base_state_hash": action_set.state_hash,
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
