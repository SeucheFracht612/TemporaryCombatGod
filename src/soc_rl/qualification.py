from __future__ import annotations

import json
import math
import statistics
import time
from dataclasses import dataclass
from typing import Any, Iterable

from .actions import ACTION_TYPES
from .env import IsolatedSimulationEnv, LiveBattleEnv, _json_state_differences, _semantic_observation_hash
from .observation import policy_view, state_hash as observation_state_hash


@dataclass(frozen=True, slots=True)
class SimulationQualificationConfig:
    cycles: int = 100
    branch_repeats: int = 3
    trajectory_depth: int = 8
    trajectory_repeats: int = 3
    tree_depth: int = 3
    tree_branching: int = 3
    tree_max_nodes: int = 40
    parallel_sims: int = 2
    spell_resolution_max_nodes: int = 4096
    spell_resolution_timeout: float = 2.0
    memory_growth_limit_mb: float = 256.0
    required_action_types: tuple[str, ...] = ()
    quiescence_checks: int = 5
    quiescence_interval: float = 0.05

    def validate(self) -> None:
        if self.cycles < 1:
            raise ValueError("cycles must be >= 1")
        if self.branch_repeats < 2:
            raise ValueError("branch_repeats must be >= 2")
        if self.trajectory_depth < 1:
            raise ValueError("trajectory_depth must be >= 1")
        if self.trajectory_repeats < 2:
            raise ValueError("trajectory_repeats must be >= 2")
        if self.tree_depth < 1:
            raise ValueError("tree_depth must be >= 1")
        if self.tree_branching < 1:
            raise ValueError("tree_branching must be >= 1")
        if self.tree_max_nodes < 2:
            raise ValueError("tree_max_nodes must be >= 2")
        if self.parallel_sims < 1:
            raise ValueError("parallel_sims must be >= 1")
        if self.spell_resolution_max_nodes < 1:
            raise ValueError("spell_resolution_max_nodes must be >= 1")
        if self.spell_resolution_timeout <= 0:
            raise ValueError("spell_resolution_timeout must be > 0")
        if self.memory_growth_limit_mb < 0:
            raise ValueError("memory_growth_limit_mb must be >= 0")
        if self.quiescence_checks < 2:
            raise ValueError("quiescence_checks must be >= 2")
        if self.quiescence_interval <= 0:
            raise ValueError("quiescence_interval must be > 0")
        unknown = set(self.required_action_types) - ACTION_TYPES
        if unknown:
            raise ValueError(f"unknown required action types: {sorted(unknown)}")


class SimulationQualifier:
    """Correctness/stress qualification for the isolated Songs of Conquest backend.

    The qualification intentionally uses only the public simulation contract.  That
    makes it useful both as a development acceptance test and as a public diagnostic
    for people running a different Songs of Conquest build.
    """

    def __init__(
        self,
        live: LiveBattleEnv,
        config: SimulationQualificationConfig | None = None,
    ) -> None:
        self.live = live
        self.client = live.client
        self.config = config or SimulationQualificationConfig()
        self.config.validate()
        self.timings: dict[str, list[float]] = {}

    def check_quiescence(self) -> dict[str, Any]:
        """Fast public preflight: prove an isolated simulation stays frozen across Unity frames."""
        return self._qualify_quiescence(self.live.status().state_hash)

    def run(self) -> dict[str, Any]:
        capabilities = self.live.capabilities()
        if not capabilities.get("isolated_simulation", False):
            raise RuntimeError("bridge does not expose isolated_simulation=true")
        if not capabilities.get("battle_sim_metrics", False):
            raise RuntimeError("bridge does not expose battle_sim_metrics=true")

        live_before = self.live.status()
        metrics_before = IsolatedSimulationEnv.metrics(self.client)
        if int(metrics_before.get("simulation_count", 0)) != 0:
            raise RuntimeError(
                "qualification requires no pre-existing CombatGod simulations; "
                f"found {metrics_before.get('simulation_count')}"
            )
        baseline_snapshot_count = int(metrics_before.get("snapshot_count", 0))

        started = time.perf_counter()
        quiescence = self._qualify_quiescence(live_before.state_hash)
        lifecycle = self._qualify_lifecycle(live_before.state_hash)
        action_families = self._qualify_action_families(live_before.state_hash)
        trajectory = self._qualify_trajectory(live_before.state_hash)
        tree = self._qualify_tree(live_before.state_hash)
        parallel = self._qualify_parallel(live_before.state_hash)

        live_after = self.live.status()
        metrics_after = IsolatedSimulationEnv.metrics(self.client)
        leak_free = (
            int(metrics_after.get("simulation_count", -1)) == 0
            and int(metrics_after.get("snapshot_count", -1)) == baseline_snapshot_count
        )
        live_unchanged = live_before.state_hash == live_after.state_hash
        memory = self._memory_report(metrics_before, metrics_after)

        phases_verified = all(
            bool(phase.get("verified", False))
            for phase in (quiescence, lifecycle, action_families, trajectory, tree, parallel)
        )
        verified = phases_verified and leak_free and live_unchanged and memory["stable"]
        available_types = set(action_families.get("available_action_types", []))
        globally_missing = sorted(ACTION_TYPES - available_types)

        return {
            "schema": "soc-sim-qualification/0.4.5",
            "verified": verified,
            "search_ready": verified,
            "search_ready_scope": "current_game_build_and_position",
            "global_regression_coverage_complete": not globally_missing,
            "global_action_types_not_present_in_position": globally_missing,
            "configuration": {
                "cycles": self.config.cycles,
                "branch_repeats": self.config.branch_repeats,
                "trajectory_depth": self.config.trajectory_depth,
                "trajectory_repeats": self.config.trajectory_repeats,
                "tree_depth": self.config.tree_depth,
                "tree_branching": self.config.tree_branching,
                "tree_max_nodes": self.config.tree_max_nodes,
                "parallel_sims_requested": self.config.parallel_sims,
                "spell_resolution_max_nodes": self.config.spell_resolution_max_nodes,
                "spell_resolution_timeout": self.config.spell_resolution_timeout,
                "memory_growth_limit_mb": self.config.memory_growth_limit_mb,
                "required_action_types": list(self.config.required_action_types),
                "quiescence_checks": self.config.quiescence_checks,
                "quiescence_interval": self.config.quiescence_interval,
            },
            "live_battle": {
                "battle_identifier": live_before.battle_identifier,
                "before_hash": live_before.state_hash,
                "after_hash": live_after.state_hash,
                "unchanged": live_unchanged,
            },
            "resource_leaks": {
                "verified": leak_free,
                "baseline_snapshot_count": baseline_snapshot_count,
                "final_snapshot_count": int(metrics_after.get("snapshot_count", -1)),
                "final_simulation_count": int(metrics_after.get("simulation_count", -1)),
            },
            "memory": memory,
            "performance": self._performance_report(),
            "metrics_before": metrics_before,
            "metrics_after": metrics_after,
            "phases": {
                "quiescence": quiescence,
                "lifecycle": lifecycle,
                "action_families": action_families,
                "trajectory": trajectory,
                "tree": tree,
                "parallel": parallel,
            },
            "elapsed_ms": (time.perf_counter() - started) * 1000.0,
        }

    # ------------------------------------------------------------------ phases

    def _qualify_quiescence(self, live_hash: str) -> dict[str, Any]:
        idle_hashes: list[str] = []
        post_action_hashes: list[str] = []
        context_frozen = False
        action: dict[str, Any] | None = None
        action_accepted = False
        action_issue: str | None = None
        suppressed_client_dispatch_messages = 0
        last_suppressed_client_dispatch_messages = 0
        drift_diagnostics: dict[str, Any] | None = None
        post_action_semantic_hashes: list[str] = []
        step_observation_state_hash: str | None = None
        step_reported_state_hash: str | None = None
        step_immediate_state_hash: str | None = None
        step_reported_hash_consistent = False
        step_immediate_hash_consistent = False
        observation_materialization: dict[str, Any] = {}
        with IsolatedSimulationEnv.create_from_live(self.client) as sim:
            context_frozen = bool(sim.creation_info.get("context_frozen", False))
            for index in range(self.config.quiescence_checks):
                idle_hashes.append(sim.status().state_hash)
                if index + 1 < self.config.quiescence_checks:
                    time.sleep(self.config.quiescence_interval)

            # A context can look quiescent while idle but still retain Tick/LateTick
            # registrations that only mutate state after an action arms reactive work.
            # Exercise one direct action and then prove its successor remains frozen
            # across real Unity frames without any further CombatGod command.
            action_set = sim.action_set()
            action = self._pick_direct_action(action_set.actions)
            if action is None:
                action_issue = "no_direct_action_available"
            else:
                step = sim.step(
                    action,
                    expected_state_hash=action_set.state_hash,
                    expected_troop_id=action_set.troop_id,
                    expected_team_id=action_set.team_id,
                )
                action_accepted = bool(step.accepted)
                if not action_accepted:
                    action_issue = "post_action_quiescence_step_rejected"
                else:
                    step_observation_state_hash = observation_state_hash(step.observation)
                    post_action_hashes.append(step_observation_state_hash)
                    post_action_semantic_hashes.append(_semantic_observation_hash(step.observation))
                    reported_hash_value = step.info.get("state_hash_after")
                    if reported_hash_value:
                        step_reported_state_hash = str(reported_hash_value)
                    step_reported_hash_consistent = (
                        step_reported_state_hash == step_observation_state_hash
                    )
                    observation_materialization = {
                        "passes": step.info.get("observation_materialization_passes"),
                        "state_changed": step.info.get(
                            "observation_state_changed_during_materialization"
                        ),
                        "state_hashes": step.info.get(
                            "observation_materialization_state_hashes"
                        ),
                    }

                    # The bridge stores the exact raw state at the point sim.step
                    # returned. Ask for it on the next RPC and diff that A-side state
                    # against the current B-side state before any sleeps. This makes an
                    # A->B drift self-diagnosing instead of forcing another blind patch.
                    try:
                        raw_diag = sim.drift_diagnostics()
                        immediate_raw = raw_diag.get("immediate_state")
                        current_raw = raw_diag.get("current_state")
                        current_observation = sim.observe()
                        post_action_semantic_hashes.append(
                            _semantic_observation_hash(current_observation)
                        )
                        differences = (
                            _json_state_differences(immediate_raw, current_raw)
                            if immediate_raw is not None and current_raw is not None
                            else []
                        )
                        immediate_hash_value = raw_diag.get("immediate_state_hash")
                        if immediate_hash_value:
                            step_immediate_state_hash = str(immediate_hash_value)
                        step_immediate_hash_consistent = (
                            step_immediate_state_hash == step_observation_state_hash
                        )
                        drift_diagnostics = {
                            "schema": raw_diag.get("schema"),
                            "immediate_state_hash": raw_diag.get("immediate_state_hash"),
                            "current_state_hash": raw_diag.get("current_state_hash"),
                            "drifted": bool(raw_diag.get("drifted", False)),
                            "semantic_drifted": len(set(post_action_semantic_hashes)) > 1,
                            "state_difference_count_returned": len(differences),
                            "state_differences": differences,
                            "runtime": raw_diag.get("runtime") or {},
                            "last_step_utc": raw_diag.get("last_step_utc"),
                            "step_observation_state_hash": step_observation_state_hash,
                            "step_reported_state_hash": step_reported_state_hash,
                            "step_reported_hash_consistent": step_reported_hash_consistent,
                            "step_immediate_hash_consistent": step_immediate_hash_consistent,
                            "observation_materialization": observation_materialization,
                        }
                    except Exception as exc:
                        drift_diagnostics = {
                            "diagnostic_error": f"{type(exc).__name__}:{exc}",
                            "step_observation_state_hash": step_observation_state_hash,
                            "step_reported_state_hash": step_reported_state_hash,
                            "step_reported_hash_consistent": step_reported_hash_consistent,
                            "step_immediate_hash_consistent": False,
                            "observation_materialization": observation_materialization,
                        }

                    if not step_reported_hash_consistent or not step_immediate_hash_consistent:
                        action_issue = "step_observation_state_hash_mismatch"

                    for index in range(self.config.quiescence_checks):
                        if index > 0:
                            time.sleep(self.config.quiescence_interval)
                        post_action_hashes.append(sim.status().state_hash)

            # Keep the network-isolation evidence in the same fast regression report.
            # A server-only simulation may execute responses on the authoritative
            # server, but those responses must never survive in the shared dispatch
            # queues long enough to reach the rendered client.
            try:
                listing = dict(self.client.call("battle.sim.list"))
                for entry in listing.get("simulations", []):
                    if entry.get("simulation_id") == sim.simulation_id:
                        suppressed_client_dispatch_messages = int(
                            entry.get("suppressed_client_dispatch_messages", 0)
                        )
                        last_suppressed_client_dispatch_messages = int(
                            entry.get("last_suppressed_client_dispatch_messages", 0)
                        )
                        break
            except Exception as exc:
                if action_issue is None:
                    action_issue = f"dispatch_diagnostics_failed:{type(exc).__name__}:{exc}"

        idle_stable = len(set(idle_hashes)) == 1
        post_action_stable = bool(post_action_hashes) and len(set(post_action_hashes)) == 1
        live_unchanged = self.live.status().state_hash == live_hash
        return {
            "verified": (
                context_frozen
                and idle_stable
                and action_accepted
                and post_action_stable
                and step_reported_hash_consistent
                and step_immediate_hash_consistent
                and live_unchanged
            ),
            "context_frozen": context_frozen,
            "stable_without_commands": idle_stable,
            "stable_after_action": post_action_stable,
            "post_action_checked": action is not None,
            "post_action_accepted": action_accepted,
            "post_action_issue": action_issue,
            "post_action": action,
            "checks": self.config.quiescence_checks,
            "interval_seconds": self.config.quiescence_interval,
            "hashes": idle_hashes,
            "post_action_hashes": post_action_hashes,
            "post_action_semantic_hashes": post_action_semantic_hashes,
            "step_observation_state_hash": step_observation_state_hash,
            "step_reported_state_hash": step_reported_state_hash,
            "step_immediate_state_hash": step_immediate_state_hash,
            "step_reported_hash_consistent": step_reported_hash_consistent,
            "step_immediate_hash_consistent": step_immediate_hash_consistent,
            "observation_materialization": observation_materialization,
            "drift_diagnostics": drift_diagnostics,
            "suppressed_client_dispatch_messages": suppressed_client_dispatch_messages,
            "last_suppressed_client_dispatch_messages": last_suppressed_client_dispatch_messages,
            "live_unchanged": live_unchanged,
        }

    def _qualify_lifecycle(self, live_hash: str) -> dict[str, Any]:
        failures: list[dict[str, Any]] = []
        source_hashes: list[str] = []
        for cycle in range(self.config.cycles):
            sim: IsolatedSimulationEnv | None = None
            try:
                t0 = time.perf_counter()
                sim = IsolatedSimulationEnv.create_from_live(self.client)
                self._sample("sim_create", t0)
                source_hashes.append(str(sim.creation_info.get("source_state_hash", "")))
                if not sim.creation_info.get("source_unchanged", False):
                    failures.append({"cycle": cycle, "reason": "source_changed_on_create"})
                    break
                t0 = time.perf_counter()
                action_set = sim.action_set()
                self._sample("action_set", t0)
                if not action_set.complete:
                    failures.append(
                        {
                            "cycle": cycle,
                            "reason": "incomplete_action_set",
                            "details": list(action_set.incomplete_reasons),
                        }
                    )
                    break
                action = self._pick_direct_action(action_set.actions)
                if action is not None:
                    t0 = time.perf_counter()
                    step = sim.step(
                        action,
                        expected_state_hash=action_set.state_hash,
                        expected_troop_id=action_set.troop_id,
                        expected_team_id=action_set.team_id,
                    )
                    self._sample("step", t0)
                    if not step.accepted:
                        failures.append({"cycle": cycle, "reason": "step_rejected"})
                        break
            except Exception as exc:
                failures.append(
                    {"cycle": cycle, "reason": type(exc).__name__, "error": str(exc)}
                )
                break
            finally:
                if sim is not None:
                    t0 = time.perf_counter()
                    try:
                        destroyed = sim.destroy()
                        if not destroyed:
                            failures.append({"cycle": cycle, "reason": "destroy_failed"})
                    except Exception as exc:
                        failures.append(
                            {
                                "cycle": cycle,
                                "reason": "destroy_exception",
                                "error_type": type(exc).__name__,
                                "error": str(exc),
                            }
                        )
                    finally:
                        self._sample("sim_destroy", t0)

            if self.live.status().state_hash != live_hash:
                failures.append({"cycle": cycle, "reason": "live_state_changed"})
                break
            listing = IsolatedSimulationEnv.list_simulations(self.client)
            if int(listing.get("count", -1)) != 0:
                failures.append(
                    {
                        "cycle": cycle,
                        "reason": "simulation_leak",
                        "remaining": listing,
                    }
                )
                break

        completed = self.config.cycles if not failures else int(failures[0].get("cycle", 0)) + 1
        return {
            "verified": not failures and completed == self.config.cycles,
            "requested_cycles": self.config.cycles,
            "completed_cycles": completed,
            "failures": failures,
            "source_hash_consistent": len(set(source_hashes)) <= 1,
        }

    def _qualify_action_families(self, live_hash: str) -> dict[str, Any]:
        with IsolatedSimulationEnv.create_from_live(self.client) as sim:
            action_set = sim.action_set()
            if not action_set.complete:
                return {
                    "verified": False,
                    "reason": "incomplete_action_set",
                    "incomplete_reasons": list(action_set.incomplete_reasons),
                }

            representatives, resolution_issues = self._representative_actions(sim, action_set)
            available = {str(a.get("type")) for a in action_set.actions}
            if action_set.spell_actions:
                available.add("cast_spell")
            results: dict[str, Any] = {}
            for action_type, action in representatives.items():
                t0 = time.perf_counter()
                branch = sim.check_branch_determinism(
                    action,
                    repeats=self.config.branch_repeats,
                    expected_troop_id=action_set.troop_id,
                    expected_team_id=action_set.team_id,
                    diagnostics=True,
                )
                self._sample("branch", t0)
                results[action_type] = branch.to_dict()

            covered = set(results)
            coverage_complete = available <= covered and not resolution_issues
            required = set(self.config.required_action_types)
            required_coverage_complete = required <= covered
            deterministic = all(
                item.get("deterministic", False)
                and item.get("semantic_deterministic", False)
                and item.get("base_restored", False)
                for item in results.values()
            )
            live_unchanged = self.live.status().state_hash == live_hash
            return {
                # Search-safety qualification must not depend on this arbitrary position
                # containing every known action family. Dedicated regression fixtures can
                # promote specific families to hard requirements via required_action_types.
                "verified": bool(results) and required_coverage_complete and deterministic and live_unchanged,
                "available_action_types": sorted(available),
                "tested_action_types": sorted(covered),
                "known_action_types_not_available": sorted(ACTION_TYPES - available),
                "coverage_complete_for_position": coverage_complete,
                "required_action_types": sorted(required),
                "required_coverage_complete": required_coverage_complete,
                "required_action_types_missing": sorted(required - covered),
                "deterministic": deterministic,
                "live_unchanged": live_unchanged,
                "resolution_issues": resolution_issues,
                "tests": results,
            }

    def _qualify_trajectory(self, live_hash: str) -> dict[str, Any]:
        with IsolatedSimulationEnv.create_from_live(self.client) as sim:
            result = self._trajectory_determinism(sim)
        # Run query-sequence probes only after the primary simulation has been
        # destroyed, so diagnostics never require more simulation capacity than
        # the actual trajectory qualification. Each mode gets a fresh runtime.
        result["query_sequence_probes"] = self._trajectory_query_sequence_probes(
            result.get("trajectory", [])
        )
        result["live_unchanged"] = self.live.status().state_hash == live_hash
        result["verified"] = bool(result.get("verified")) and result["live_unchanged"]
        return result

    def _qualify_tree(self, live_hash: str) -> dict[str, Any]:
        with IsolatedSimulationEnv.create_from_live(self.client) as sim:
            root = sim.save_state(include_payload=False)
            try:
                first = self._run_tree_once(sim, root.snapshot_id)
                sim.load_state(root.snapshot_id)
                second = self._run_tree_once(sim, root.snapshot_id)
                root_restored = sim.status().state_hash == root.state_hash
            finally:
                try:
                    sim.load_state(root.snapshot_id)
                finally:
                    sim.release_state(root.snapshot_id)

            same_signature = first["signature"] == second["signature"]
            live_unchanged = self.live.status().state_hash == live_hash
            verified = (
                same_signature
                and first["completed"]
                and second["completed"]
                and root_restored
                and live_unchanged
            )
            return {
                "verified": verified,
                "deterministic": same_signature,
                "root_restored": root_restored,
                "live_unchanged": live_unchanged,
                "first": first,
                "second": second,
            }

    def _qualify_parallel(self, live_hash: str) -> dict[str, Any]:
        simulations: list[IsolatedSimulationEnv] = []
        creation_errors: list[str] = []
        isolation_verified = True
        try:
            for _ in range(self.config.parallel_sims):
                try:
                    t0 = time.perf_counter()
                    simulations.append(IsolatedSimulationEnv.create_from_live(self.client))
                    self._sample("sim_create", t0)
                except Exception as exc:
                    creation_errors.append(str(exc))
                    break

            if not simulations:
                return {
                    "verified": False,
                    "capacity": 0,
                    "requested": self.config.parallel_sims,
                    "creation_errors": creation_errors,
                }

            hashes = [sim.status().state_hash for sim in simulations]
            if len(simulations) >= 2:
                first = simulations[0]
                second = simulations[1]
                second_before = second.status().state_hash
                aset = first.action_set()
                action = self._pick_direct_action(aset.actions)
                if action is None:
                    isolation_verified = False
                else:
                    step = first.step(
                        action,
                        expected_state_hash=aset.state_hash,
                        expected_troop_id=aset.troop_id,
                        expected_team_id=aset.team_id,
                    )
                    isolation_verified = step.accepted and second.status().state_hash == second_before
            live_unchanged = self.live.status().state_hash == live_hash
            return {
                "verified": isolation_verified and live_unchanged and len(simulations) >= 1,
                "capacity": len(simulations),
                "requested": self.config.parallel_sims,
                "requested_capacity_met": len(simulations) >= self.config.parallel_sims,
                "isolation_verified": isolation_verified,
                "live_unchanged": live_unchanged,
                "initial_state_hashes": hashes,
                "creation_errors": creation_errors,
            }
        finally:
            for sim in reversed(simulations):
                t0 = time.perf_counter()
                try:
                    sim.destroy()
                finally:
                    self._sample("sim_destroy", t0)

    # ------------------------------------------------------------ trajectory

    def _trajectory_determinism(self, sim: IsolatedSimulationEnv) -> dict[str, Any]:
        root = sim.save_state(include_payload=False)
        trajectory: list[dict[str, Any]] = []
        generation_observations: list[dict[str, Any]] = []
        generation_raw_states: list[Any] = []
        generation_issue: str | None = None
        inter_step_drift: dict[str, Any] | None = None
        previous_after_hash: str | None = None
        try:
            for step_index in range(self.config.trajectory_depth):
                status = sim.status()
                if previous_after_hash is not None and status.state_hash != previous_after_hash:
                    inter_step_drift = {
                        "step_index": step_index,
                        "expected_hash": previous_after_hash,
                        "observed_hash": status.state_hash,
                    }
                    generation_issue = "simulation_changed_between_rpc_calls"
                    break
                if status.finalized or not status.active:
                    break
                t0 = time.perf_counter()
                action_set = sim.action_set()
                self._sample("action_set", t0)
                if not action_set.complete:
                    generation_issue = "incomplete_action_set"
                    break
                action, issue = self._choose_trajectory_action(sim, action_set, step_index)
                if action is None:
                    generation_issue = issue or "no_action"
                    break
                before_hash = action_set.state_hash
                before_actor = {
                    "troop_id": action_set.troop_id,
                    "team_id": action_set.team_id,
                }
                t0 = time.perf_counter()
                result = sim.step(
                    action,
                    expected_state_hash=before_hash,
                    expected_troop_id=action_set.troop_id,
                    expected_team_id=action_set.team_id,
                )
                self._sample("step", t0)
                after_hash = observation_state_hash(result.observation)
                semantic_hash = _semantic_hash(result.observation)
                trajectory.append(
                    {
                        "index": step_index,
                        "before_hash": before_hash,
                        "actor": before_actor,
                        "action": action,
                        "after_hash": after_hash,
                        "semantic_hash": semantic_hash,
                        "reward": result.reward,
                        "terminated": result.terminated,
                        "truncated": result.truncated,
                    }
                )
                generation_observations.append(policy_view(result.observation))
                generation_raw_states.append(sim.observe_raw().get("state"))
                previous_after_hash = after_hash
                if result.terminated or result.truncated:
                    break

            sim.load_state(root.snapshot_id)
            replay_runs: list[dict[str, Any]] = []
            for run in range(self.config.trajectory_repeats):
                sim.load_state(root.snapshot_id)
                hashes: list[str] = []
                semantic_hashes: list[str] = []
                failure: str | None = None
                mismatch_diagnostics: list[dict[str, Any]] = []
                for item in trajectory:
                    step_index = int(item["index"])
                    status = sim.status()
                    if status.state_hash != item["before_hash"]:
                        current_raw = sim.observe_raw().get("state")
                        expected_raw = (
                            generation_raw_states[step_index - 1]
                            if step_index > 0 and step_index - 1 < len(generation_raw_states)
                            else None
                        )
                        mismatch_diagnostics.append(
                            {
                                "kind": "pre_step_hash_mismatch",
                                "step_index": step_index,
                                "action": dict(item["action"]),
                                "expected_hash": item["before_hash"],
                                "observed_hash": status.state_hash,
                                "raw_state_differences": (
                                    _json_state_differences(expected_raw, current_raw)
                                    if expected_raw is not None and current_raw is not None
                                    else []
                                ),
                            }
                        )
                        failure = (
                            f"pre_step_hash_mismatch:{status.state_hash}!={item['before_hash']}"
                        )
                        break
                    actor = item["actor"]
                    result = sim.step(
                        dict(item["action"]),
                        expected_state_hash=item["before_hash"],
                        expected_troop_id=actor["troop_id"],
                        expected_team_id=actor["team_id"],
                    )
                    observed_hash = observation_state_hash(result.observation)
                    observed_semantic_hash = _semantic_hash(result.observation)
                    hashes.append(observed_hash)
                    semantic_hashes.append(observed_semantic_hash)
                    expected_hash = str(item["after_hash"])
                    expected_semantic_hash = str(item["semantic_hash"])
                    if observed_hash != expected_hash or observed_semantic_hash != expected_semantic_hash:
                        replay_raw = sim.observe_raw().get("state")
                        expected_raw = (
                            generation_raw_states[step_index]
                            if step_index < len(generation_raw_states)
                            else None
                        )
                        expected_semantic = (
                            generation_observations[step_index]
                            if step_index < len(generation_observations)
                            else None
                        )
                        replay_semantic = policy_view(result.observation)
                        mismatch_diagnostics.append(
                            {
                                "kind": "post_step_mismatch",
                                "step_index": step_index,
                                "action": dict(item["action"]),
                                "expected_hash": expected_hash,
                                "observed_hash": observed_hash,
                                "expected_semantic_hash": expected_semantic_hash,
                                "observed_semantic_hash": observed_semantic_hash,
                                "raw_state_differences": (
                                    _json_state_differences(expected_raw, replay_raw)
                                    if expected_raw is not None and replay_raw is not None
                                    else []
                                ),
                                "semantic_differences": (
                                    _json_state_differences(expected_semantic, replay_semantic)
                                    if expected_semantic is not None
                                    else []
                                ),
                            }
                        )
                    if not result.accepted:
                        failure = "action_rejected"
                        break
                replay_runs.append(
                    {
                        "run": run,
                        "hashes": hashes,
                        "semantic_hashes": semantic_hashes,
                        "failure": failure,
                        "mismatch_diagnostics": mismatch_diagnostics,
                    }
                )

            # Diagnostic-only probes. These do not relax or contribute to the
            # trajectory acceptance result; they isolate non-serialized restore
            # runtime from read/query side effects.
            restore_probe: list[dict[str, Any]] = []
            restore_reference: Any = None
            for restore_index in range(4):
                restored_observation = sim.load_state(root.snapshot_id)
                restored_semantic = policy_view(restored_observation)
                restored_raw = sim.observe_raw().get("state")
                if restore_reference is None:
                    restore_reference = restored_semantic
                restore_probe.append(
                    {
                        "restore_index": restore_index,
                        "state_hash": observation_state_hash(restored_observation),
                        "semantic_hash": _semantic_hash(restored_observation),
                        "highest_child_id": (
                            restored_raw.get("_highestChildId")
                            if isinstance(restored_raw, dict)
                            else None
                        ),
                        "semantic_differences_from_first": (
                            _json_state_differences(restore_reference, restored_semantic)
                            if restore_reference is not None
                            else []
                        ),
                    }
                )

            expected_hashes = [item["after_hash"] for item in trajectory]
            expected_semantic = [item["semantic_hash"] for item in trajectory]
            deterministic = bool(trajectory) and all(
                run["failure"] is None
                and run["hashes"] == expected_hashes
                and run["semantic_hashes"] == expected_semantic
                for run in replay_runs
            )
            min_required = min(3, self.config.trajectory_depth)
            enough_depth = len(trajectory) >= min_required or (
                trajectory and trajectory[-1]["terminated"]
            )
            sim.load_state(root.snapshot_id)
            base_restored = sim.status().state_hash == root.state_hash
            return {
                "verified": deterministic and enough_depth and base_restored and generation_issue is None,
                "deterministic": deterministic,
                "base_restored": base_restored,
                "generated_steps": len(trajectory),
                "minimum_steps_required": min_required,
                "ended_terminal": bool(trajectory and trajectory[-1]["terminated"]),
                "generation_issue": generation_issue,
                "inter_step_drift": inter_step_drift,
                "trajectory": trajectory,
                "replay_runs": replay_runs,
                "restore_probe": restore_probe,
            }
        finally:
            try:
                sim.load_state(root.snapshot_id)
            finally:
                sim.release_state(root.snapshot_id)

    def _trajectory_query_sequence_probes(
        self, trajectory: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        probes: list[dict[str, Any]] = []
        if not trajectory:
            return probes
        for mode in ("direct", "action_set", "generation_queries"):
            probe_result: dict[str, Any] = {"mode": mode, "steps": [], "error": None}
            try:
                with IsolatedSimulationEnv.create_from_live(self.client) as probe:
                    initial_observation = probe.observe()
                    initial_raw = probe.observe_raw().get("state")
                    probe_result["initial_semantic_hash"] = _semantic_hash(initial_observation)
                    probe_result["initial_highest_child_id"] = (
                        initial_raw.get("_highestChildId")
                        if isinstance(initial_raw, dict)
                        else None
                    )
                    for item in trajectory:
                        step_index = int(item["index"])
                        probe_status = probe.status()
                        expected_hash = probe_status.state_hash
                        probe_actor = item["actor"]
                        if mode != "direct":
                            probe_action_set = probe.action_set()
                            expected_hash = probe_action_set.state_hash
                            if mode == "generation_queries":
                                # Repeat the representative-action discovery used
                                # by trajectory generation. The chosen action is
                                # intentionally ignored; only query side effects
                                # are under test.
                                self._choose_trajectory_action(
                                    probe, probe_action_set, step_index
                                )
                        probe_step = probe.step(
                            dict(item["action"]),
                            expected_state_hash=expected_hash,
                            expected_troop_id=probe_actor["troop_id"],
                            expected_team_id=probe_actor["team_id"],
                        )
                        probe_raw = probe.observe_raw().get("state")
                        probe_result["steps"].append(
                            {
                                "step_index": step_index,
                                "action_type": item["action"].get("type"),
                                "spell": item["action"].get("spell"),
                                "accepted": probe_step.accepted,
                                "semantic_hash": _semantic_hash(probe_step.observation),
                                "highest_child_id": (
                                    probe_raw.get("_highestChildId")
                                    if isinstance(probe_raw, dict)
                                    else None
                                ),
                            }
                        )
                        if not probe_step.accepted:
                            break
            except Exception as exc:
                probe_result["error"] = f"{type(exc).__name__}: {exc}"
            probes.append(probe_result)
        return probes

    # --------------------------------------------------------------- tree

    def _run_tree_once(self, sim: IsolatedSimulationEnv, root_snapshot_id: str) -> dict[str, Any]:
        signature: list[dict[str, Any]] = []
        action_types: set[str] = set()
        counters = {"nodes": 1, "edges": 0, "leaves": 0, "max_depth": 0}
        failures: list[str] = []
        started = time.perf_counter()

        def visit(snapshot_id: str, depth: int, path: tuple[int, ...]) -> None:
            if counters["nodes"] >= self.config.tree_max_nodes:
                counters["leaves"] += 1
                return
            counters["max_depth"] = max(counters["max_depth"], depth)
            sim.load_state(snapshot_id)
            status = sim.status()
            if status.finalized or not status.active or depth >= self.config.tree_depth:
                counters["leaves"] += 1
                signature.append({"path": list(path), "state_hash": status.state_hash})
                return
            action_set = sim.action_set()
            if not action_set.complete:
                failures.append("incomplete_action_set")
                return
            candidates, _ = self._candidate_actions(sim, action_set, self.config.tree_branching)
            if not candidates:
                counters["leaves"] += 1
                signature.append({"path": list(path), "state_hash": status.state_hash})
                return

            for index, action in enumerate(candidates):
                if counters["nodes"] >= self.config.tree_max_nodes:
                    break
                sim.load_state(snapshot_id)
                aset = sim.action_set()
                if aset.state_hash != status.state_hash:
                    failures.append("node_restore_hash_changed")
                    return
                t0 = time.perf_counter()
                result = sim.step(
                    action,
                    expected_state_hash=aset.state_hash,
                    expected_troop_id=aset.troop_id,
                    expected_team_id=aset.team_id,
                )
                self._sample("tree_step", t0)
                counters["edges"] += 1
                counters["nodes"] += 1
                action_types.add(str(action.get("type")))
                child_path = (*path, index)
                child_hash = observation_state_hash(result.observation)
                signature.append(
                    {
                        "path": list(child_path),
                        "action": _action_key(action),
                        "state_hash": child_hash,
                    }
                )
                if result.terminated or result.truncated or depth + 1 >= self.config.tree_depth:
                    counters["leaves"] += 1
                    continue
                child = sim.save_state(include_payload=False)
                try:
                    visit(child.snapshot_id, depth + 1, child_path)
                finally:
                    sim.release_state(child.snapshot_id)

        visit(root_snapshot_id, 0, ())
        sim.load_state(root_snapshot_id)
        return {
            "completed": not failures,
            **counters,
            "action_types": sorted(action_types),
            "failures": failures,
            "signature": signature,
            "elapsed_ms": (time.perf_counter() - started) * 1000.0,
        }

    # ------------------------------------------------------------- actions

    def _representative_actions(
        self,
        sim: IsolatedSimulationEnv,
        action_set,
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        representatives: dict[str, dict[str, Any]] = {}
        for action in sorted(action_set.actions, key=_action_key):
            representatives.setdefault(str(action.get("type")), dict(action))

        issues: list[dict[str, Any]] = []
        if action_set.spell_actions:
            for choice in sorted(action_set.spell_actions, key=_action_key):
                resolution = sim.resolve_spell_choice(
                    choice,
                    expected_state_hash=action_set.state_hash,
                    max_nodes=self.config.spell_resolution_max_nodes,
                    timeout=self.config.spell_resolution_timeout,
                )
                if resolution.resolved and resolution.action is not None:
                    representatives["cast_spell"] = dict(resolution.action)
                    break
                issues.append(
                    {
                        "spell": choice.get("spell"),
                        "stale_action": resolution.stale_action,
                        "incomplete": resolution.incomplete,
                        "incomplete_reason": resolution.incomplete_reason,
                        "resolution_exhausted": resolution.resolution_exhausted,
                        "resolution_nodes": resolution.resolution_nodes,
                    }
                )
        return representatives, issues

    def _candidate_actions(self, sim, action_set, limit: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        representatives, issues = self._representative_actions(sim, action_set)
        priority = ["attack", "cast_spell", "use_troop_ability", "move", "wait", "end_turn"]
        result = [representatives[k] for k in priority if k in representatives]
        # Fill unused slots with additional concrete actions so the tree is not merely
        # one representative per family.
        seen = {_action_key(action) for action in result}
        for action in sorted(action_set.actions, key=_action_key):
            key = _action_key(action)
            if key not in seen:
                result.append(dict(action))
                seen.add(key)
            if len(result) >= limit:
                break
        return result[:limit], issues

    def _choose_trajectory_action(self, sim, action_set, step_index: int) -> tuple[dict[str, Any] | None, str | None]:
        representatives, issues = self._representative_actions(sim, action_set)
        order = ["attack", "move", "use_troop_ability", "cast_spell", "wait", "end_turn"]
        rotation = step_index % len(order)
        order = order[rotation:] + order[:rotation]
        for action_type in order:
            if action_type in representatives:
                return dict(representatives[action_type]), None
        return None, ("spell_resolution_failed" if issues else "no_legal_action")

    @staticmethod
    def _pick_direct_action(actions: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
        actions = [dict(action) for action in actions]
        priority = ["attack", "use_troop_ability", "move", "wait", "end_turn", "cast_spell"]
        for action_type in priority:
            matches = [a for a in actions if a.get("type") == action_type]
            if matches:
                return min(matches, key=_action_key)
        return min(actions, key=_action_key) if actions else None

    # --------------------------------------------------------------- metrics

    def _memory_report(self, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        limit = int(self.config.memory_growth_limit_mb * 1024 * 1024)
        working_growth = _growth(before.get("working_set_bytes"), after.get("working_set_bytes"))
        private_growth = _growth(before.get("private_memory_bytes"), after.get("private_memory_bytes"))
        managed_growth = _growth(before.get("managed_heap_bytes"), after.get("managed_heap_bytes"))
        valid_growth = [value for value in (working_growth, private_growth) if value is not None]
        stable = all(value <= limit for value in valid_growth) if valid_growth else True
        return {
            "stable": stable,
            "growth_limit_bytes": limit,
            "working_set_growth_bytes": working_growth,
            "private_memory_growth_bytes": private_growth,
            "managed_heap_growth_bytes": managed_growth,
            "note": "working/private memory are process-level diagnostics; structural leak counts remain authoritative",
        }

    def _sample(self, name: str, started: float) -> None:
        self.timings.setdefault(name, []).append((time.perf_counter() - started) * 1000.0)

    def _performance_report(self) -> dict[str, Any]:
        return {name: _sample_summary(values) for name, values in sorted(self.timings.items())}


def _action_key(action: dict[str, Any]) -> str:
    return json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _semantic_hash(observation: dict[str, Any]) -> str:
    import hashlib

    payload = policy_view(observation)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _growth(before: Any, after: Any) -> int | None:
    try:
        before_i = int(before)
        after_i = int(after)
    except (TypeError, ValueError):
        return None
    if before_i < 0 or after_i < 0:
        return None
    return after_i - before_i


def _sample_summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "min_ms": ordered[0],
        "mean_ms": statistics.fmean(ordered),
        "p50_ms": _percentile(ordered, 0.50),
        "p95_ms": _percentile(ordered, 0.95),
        "max_ms": ordered[-1],
    }


def _percentile(values: list[float], q: float) -> float:
    if len(values) == 1:
        return values[0]
    position = (len(values) - 1) * q
    lo = math.floor(position)
    hi = math.ceil(position)
    if lo == hi:
        return values[lo]
    weight = position - lo
    return values[lo] * (1.0 - weight) + values[hi] * weight
