from __future__ import annotations

import json
import math
import statistics
import time
import uuid
from dataclasses import dataclass
from typing import Any, Iterable

from . import __version__ as PACKAGE_VERSION
from .actions import ACTION_TYPES
from .env import IsolatedSimulationEnv, LiveBattleEnv, _json_state_differences, _semantic_observation_hash
from .evaluation import RunMetadata, runtime_schema_versions
from .observation import owned_agent_observation
from .protocol import BattleActionSet


QUALIFICATION_SCHEMA = "soc-sim-qualification/0.5.5"
EXACT_REPLAY_PROFILE = "soc-isolated-exact-replay-ready/1"
# Compatibility name for callers of the pre-claim-split helper API. The profile
# proves exact replay/isolation only; it is not a competitive-search profile.
SEARCH_READY_PROFILE = EXACT_REPLAY_PROFILE
COMPETITIVE_SEARCH_READINESS_STATUS = (
    "stochastic_rng_continuations_not_implemented_or_qualified"
)

# A caller may deliberately lower these values for a quick diagnostic.  Such a run
# can prove that its configured checks passed, but it is not the lifecycle/replay/tree
# stress qualification required by the repository's exact-replay/isolation contract.
_SEARCH_READY_MINIMUMS: tuple[tuple[str, int | float], ...] = (
    ("cycles", 100),
    ("branch_repeats", 3),
    ("trajectory_depth", 8),
    ("trajectory_repeats", 3),
    ("tree_depth", 3),
    ("tree_branching", 3),
    ("tree_max_nodes", 40),
    ("parallel_sims", 2),
    ("spell_resolution_max_nodes", 4096),
    ("spell_resolution_timeout", 2.0),
    ("quiescence_checks", 5),
    ("quiescence_interval", 0.05),
)
_SEARCH_READY_MEMORY_LIMIT_MB = 256.0
_EVIDENCE_IDENTIFIER_MAX_LENGTH = 128


def _evidence_identifier(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{path} must be a string")
    if not value or value != value.strip():
        raise ValueError(f"{path} must be non-empty without surrounding whitespace")
    if len(value) > _EVIDENCE_IDENTIFIER_MAX_LENGTH:
        raise ValueError(
            f"{path} must be at most {_EVIDENCE_IDENTIFIER_MAX_LENGTH} characters"
        )
    if any(character.isspace() or ord(character) < 32 for character in value):
        raise ValueError(f"{path} must not contain whitespace or control characters")
    return value


def _optional_evidence_identifier(value: Any, path: str) -> str | None:
    if value is None:
        return None
    return _evidence_identifier(value, path)


def _runtime_evidence_report(
    capabilities: dict[str, Any], ping: dict[str, Any]
) -> dict[str, Any]:
    """Classify runtime evidence without turning a fake fixture into a support claim."""

    game_bound = capabilities.get("game_bound") is True
    qualification_fixture = capabilities.get("qualification_fixture") is True
    bridge_name = ping.get("bridge")
    real_game = bool(
        game_bound
        and not qualification_fixture
        and bridge_name == "SocRlBridge"
    )
    return {
        "kind": "real_game" if real_game else "test_fixture_or_unbound",
        "game_bound": game_bound,
        "qualification_fixture": qualification_fixture,
        "real_game": real_game,
    }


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
        for field in (
            "cycles",
            "branch_repeats",
            "trajectory_depth",
            "trajectory_repeats",
            "tree_depth",
            "tree_branching",
            "tree_max_nodes",
            "parallel_sims",
            "spell_resolution_max_nodes",
            "quiescence_checks",
        ):
            if type(getattr(self, field)) is not int:
                raise TypeError(f"{field} must be an integer")
        for field in (
            "spell_resolution_timeout",
            "memory_growth_limit_mb",
            "quiescence_interval",
        ):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"{field} must be a real number")
        if not isinstance(self.required_action_types, tuple) or not all(
            isinstance(action_type, str)
            for action_type in self.required_action_types
        ):
            raise TypeError("required_action_types must be a tuple of strings")
        if len(set(self.required_action_types)) != len(self.required_action_types):
            raise ValueError("required_action_types must not contain duplicates")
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
        if (
            not math.isfinite(self.spell_resolution_timeout)
            or self.spell_resolution_timeout <= 0
        ):
            raise ValueError("spell_resolution_timeout must be finite and > 0")
        if (
            not math.isfinite(self.memory_growth_limit_mb)
            or self.memory_growth_limit_mb < 0
        ):
            raise ValueError("memory_growth_limit_mb must be finite and >= 0")
        if self.quiescence_checks < 2:
            raise ValueError("quiescence_checks must be >= 2")
        if not math.isfinite(self.quiescence_interval) or self.quiescence_interval <= 0:
            raise ValueError("quiescence_interval must be finite and > 0")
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
        *,
        fixture_id: str | None = None,
        run_id: str | None = None,
    ) -> None:
        self.live = live
        self.client = live.client
        self.config = config or SimulationQualificationConfig()
        self.config.validate()
        self.fixture_id = _optional_evidence_identifier(fixture_id, "fixture_id")
        self.run_id = _evidence_identifier(
            run_id or f"qualification-{uuid.uuid4().hex}", "run_id"
        )
        self.timings: dict[str, list[float]] = {}

    def check_quiescence(self) -> dict[str, Any]:
        """Fast public preflight: prove an isolated simulation stays frozen across Unity frames."""
        return self._qualify_quiescence(self.live.status().state_hash)

    def run_with_runtime_binding(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Run exact qualification between two full-runtime identity captures.

        This is the release-evidence path used before fair-stochastic
        qualification.  The temporary preflight simulations are destroyed before
        the normal qualifier starts and after it finishes, so the existing
        no-preexisting-simulations invariant remains authoritative.
        """

        entry = self._capture_fair_runtime_preflight()
        report = self.run()
        exit_preflight = self._capture_fair_runtime_preflight()
        # Local imports avoid a module cycle: the stochastic runner validates
        # exact qualification reports through this module.
        from .stochastic_qualification_runner import (
            build_exact_simulation_runtime_binding,
        )

        binding = build_exact_simulation_runtime_binding(
            report,
            entry_preflight=entry,
            exit_preflight=exit_preflight,
        )
        return report, binding

    def _capture_fair_runtime_preflight(self) -> Any:
        from .stochastic_qualification_runner import (
            IsolatedFairStochasticQualificationBackend,
        )

        with IsolatedSimulationEnv.create_from_live(self.client) as simulation:
            with simulation.snapshot() as root:
                backend = IsolatedFairStochasticQualificationBackend(
                    simulation,
                    root,
                )
                return backend.qualification_runtime_preflight()

    def run(self) -> dict[str, Any]:
        ping = self.live.ping()
        capabilities = self.live.capabilities()
        if capabilities.get("isolated_simulation") is not True:
            raise RuntimeError("bridge does not expose isolated_simulation=true")
        if capabilities.get("battle_sim_metrics") is not True:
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
        resource_leaks = _resource_leak_report(
            metrics_before,
            metrics_after,
            baseline_snapshot_count=baseline_snapshot_count,
        )
        leak_free = bool(resource_leaks["verified"])
        live_unchanged = live_before.state_hash == live_after.state_hash
        memory = self._memory_report(metrics_before, metrics_after)

        phases_verified = all(
            bool(phase.get("verified", False))
            for phase in (quiescence, lifecycle, action_families, trajectory, tree, parallel)
        )
        configured_correctness_checks_passed = (
            phases_verified and leak_free and live_unchanged and memory["stable"]
        )

        action_coverage = _qualification_action_coverage(
            action_families,
            trajectory,
            self.config.required_action_types,
            tree=tree,
        )
        configured_checks_passed = (
            configured_correctness_checks_passed
            and action_coverage["required_action_coverage_complete"]
        )
        search_ready_profile = _search_ready_profile_report(
            self.config,
            phases={
                "quiescence": quiescence,
                "lifecycle": lifecycle,
                "action_families": action_families,
                "trajectory": trajectory,
                "tree": tree,
                "parallel": parallel,
            },
        )
        runtime_evidence = _runtime_evidence_report(capabilities, ping)
        exact_replay_ready = (
            configured_checks_passed
            and search_ready_profile["met"]
            and runtime_evidence["real_game"]
        )
        # Exact cloned-RNG replay proves restoration/isolation, not that a search
        # policy can sample legitimate stochastic continuations. Keep the generic
        # and competitive claims closed until that separate contract is implemented
        # and qualified against the real game.
        stochastic_rng_sampling_qualified = False
        competitive_search_ready = bool(
            exact_replay_ready and stochastic_rng_sampling_qualified
        )
        schemas = runtime_schema_versions()
        schemas["qualification"] = QUALIFICATION_SCHEMA
        metadata = RunMetadata.from_runtime(
            run_id=self.run_id,
            environment_name="soc-rl",
            environment_version=PACKAGE_VERSION,
            ping=ping,
            schemas=schemas,
        )

        return {
            "schema": QUALIFICATION_SCHEMA,
            "fixture_id": self.fixture_id,
            "metadata": metadata.to_dict(),
            "runtime_evidence": runtime_evidence,
            # `verified` remains the compatibility spelling for "all checks the
            # caller configured passed".  It deliberately no longer implies that
            # the canonical exact-replay/isolation stress profile was requested.
            "verified": configured_checks_passed,
            "configured_checks_passed": configured_checks_passed,
            "configured_correctness_checks_passed": configured_correctness_checks_passed,
            "exact_replay_ready": exact_replay_ready,
            "simulation_search_ready": exact_replay_ready,
            "position_simulation_search_ready": exact_replay_ready,
            "stochastic_rng_sampling_qualified": stochastic_rng_sampling_qualified,
            "competitive_search_ready": competitive_search_ready,
            "competitive_search_readiness_status": (
                COMPETITIVE_SEARCH_READINESS_STATUS
            ),
            "competitive_search_unmet_requirements": [
                "stochastic_rng_sampling_qualified"
            ],
            "search_ready": competitive_search_ready,
            "position_search_ready": competitive_search_ready,
            "search_ready_scope": "competitive_search_current_game_build_and_position",
            "canonical_search_ready_profile_met": search_ready_profile["met"],
            "canonical_search_ready_configuration_met": search_ready_profile[
                "configuration_met"
            ],
            "canonical_search_ready_evidence_met": search_ready_profile[
                "evidence_met"
            ],
            "canonical_exact_replay_profile_met": search_ready_profile["met"],
            "canonical_exact_replay_configuration_met": search_ready_profile[
                "configuration_met"
            ],
            "canonical_exact_replay_evidence_met": search_ready_profile[
                "evidence_met"
            ],
            "exact_replay_profile": search_ready_profile,
            "search_ready_profile": search_ready_profile,
            **action_coverage,
            # A single live position cannot establish aggregate coverage across the
            # Core/Spells/Abilities/RNG release fixtures.  A future suite aggregator
            # owns this global claim; null is intentional, not a failed run.
            "global_regression_coverage_complete": None,
            "global_regression_coverage_status": "not_assessed_by_single_position_run",
            # Deprecated root-only alias retained for readers of the 0.4.5 report.
            "global_action_types_not_present_in_position": sorted(
                ACTION_TYPES - set(action_coverage["root_action_types_available"])
            ),
            "deprecated_fields": {
                "global_action_types_not_present_in_position": (
                    "Root-only availability alias; use root_action_types_available."
                ),
                "search_ready_profile": (
                    "Compatibility alias; use exact_replay_profile."
                ),
                "canonical_search_ready_profile_met": (
                    "Compatibility alias; use canonical_exact_replay_profile_met."
                ),
                "canonical_search_ready_configuration_met": (
                    "Compatibility alias; use canonical_exact_replay_configuration_met."
                ),
                "canonical_search_ready_evidence_met": (
                    "Compatibility alias; use canonical_exact_replay_evidence_met."
                ),
            },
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
            "resource_leaks": resource_leaks,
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
                step = sim.step(action)
                action_accepted = bool(step.accepted)
                if not action_accepted:
                    action_issue = "post_action_quiescence_step_rejected"
                else:
                    # AgentObservation deliberately has no engine hash.  The
                    # qualification controller samples the bridge-private status
                    # immediately after the accepted step instead of recovering a
                    # race-control value from policy input.
                    step_observation_state_hash = sim.status().state_hash
                    post_action_hashes.append(step_observation_state_hash)
                    post_action_semantic_hashes.append(_semantic_observation_hash(step.observation))
                    step_reported_state_hash = step_observation_state_hash
                    step_reported_hash_consistent = (
                        step_reported_state_hash == step_observation_state_hash
                    )
                    observation_materialization = {}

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
        post_action_semantic_stable = (
            len(post_action_semantic_hashes) >= 2
            and len(set(post_action_semantic_hashes)) == 1
        )
        live_unchanged = self.live.status().state_hash == live_hash
        return {
            "verified": (
                context_frozen
                and idle_stable
                and action_accepted
                and post_action_stable
                and post_action_semantic_stable
                and step_reported_hash_consistent
                and step_immediate_hash_consistent
                and live_unchanged
                and action_issue is None
            ),
            "context_frozen": context_frozen,
            "stable_without_commands": idle_stable,
            "stable_after_action": post_action_stable,
            "semantic_stable_after_action": post_action_semantic_stable,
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
                source_hash = str(sim.creation_info.get("source_state_hash", ""))
                source_hashes.append(source_hash)
                if not sim.creation_info.get("source_unchanged", False):
                    failures.append({"cycle": cycle, "reason": "source_changed_on_create"})
                    break
                if source_hash != live_hash:
                    failures.append(
                        {
                            "cycle": cycle,
                            "reason": "source_hash_changed_between_cycles",
                            "expected": live_hash,
                            "observed": source_hash,
                        }
                    )
                    break
                if not sim.creation_info.get("context_frozen", False):
                    failures.append(
                        {"cycle": cycle, "reason": "simulation_context_not_frozen"}
                    )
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
                    step = sim.step(action)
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
        source_hash_consistent = len(set(source_hashes)) <= 1
        return {
            "verified": (
                not failures
                and completed == self.config.cycles
                and source_hash_consistent
            ),
            "requested_cycles": self.config.cycles,
            "completed_cycles": completed,
            "failures": failures,
            "source_hash_consistent": source_hash_consistent,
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
                    diagnostics=True,
                )
                self._sample("branch", t0)
                results[action_type] = branch.to_dict()

            tested = set(results)
            qualified = {
                action_type
                for action_type, branch in results.items()
                if _branch_report_is_qualified(branch)
            }
            coverage_complete = available <= qualified and not resolution_issues
            required = set(self.config.required_action_types)
            root_required_coverage_complete = required <= qualified
            deterministic = all(
                item.get("deterministic", False)
                and item.get("semantic_deterministic", False)
                and item.get("base_restored", False)
                for item in results.values()
            )
            live_unchanged = self.live.status().state_hash == live_hash
            return {
                # This phase owns root-position qualification only. Run-wide required
                # coverage is evaluated after the verified trajectory is available.
                "verified": (
                    bool(results)
                    and coverage_complete
                    and deterministic
                    and live_unchanged
                ),
                "root_action_types_available": sorted(available),
                "root_action_types_tested": sorted(tested),
                "root_action_types_qualified": sorted(qualified),
                "root_action_types_unqualified": sorted(available - qualified),
                "root_coverage_complete": coverage_complete,
                "available_action_types": sorted(available),
                "tested_action_types": sorted(tested),
                "known_action_types_not_available": sorted(ACTION_TYPES - available),
                "coverage_complete_for_position": coverage_complete,
                "required_action_types": sorted(required),
                "root_required_action_coverage_complete": root_required_coverage_complete,
                "root_required_action_types_missing": sorted(required - qualified),
                # Deprecated root-only aliases. They no longer gate this phase or the
                # run; use the top-level run-wide fields for release requirements.
                "required_coverage_complete": root_required_coverage_complete,
                "required_action_types_missing": sorted(required - qualified),
                "deprecated_fields": {
                    "available_action_types": "Use root_action_types_available.",
                    "tested_action_types": "Use root_action_types_tested.",
                    "coverage_complete_for_position": "Use root_coverage_complete.",
                    "required_coverage_complete": (
                        "Root-only alias; use top-level required_action_coverage_complete."
                    ),
                    "required_action_types_missing": (
                        "Root-only alias; use top-level required_action_types_missing."
                    ),
                },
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
            result.get("trajectory", []),
            root_semantic_hash=result.get("root_semantic_hash"),
        )
        result["query_sequence_probes_verified"] = _query_sequence_probes_are_verified(
            result["query_sequence_probes"]
        )
        result["live_unchanged"] = self.live.status().state_hash == live_hash
        result["verified"] = (
            bool(result.get("verified"))
            and result["query_sequence_probes_verified"]
            and result["live_unchanged"]
        )
        exercised_types = {
            str(item.get("action", {}).get("type"))
            for item in result.get("trajectory", [])
            if item.get("action", {}).get("type") in ACTION_TYPES
        }
        result["trajectory_action_types_exercised"] = sorted(exercised_types)
        result["trajectory_action_types_qualified"] = (
            sorted(exercised_types) if result["verified"] else []
        )
        result["trajectory_action_types_unqualified"] = (
            [] if result["verified"] else sorted(exercised_types)
        )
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
                    if not sim.release_state(root.snapshot_id):
                        raise RuntimeError(
                            "tree root snapshot disappeared before release proof"
                        )

            same_signature = first["signature"] == second["signature"]
            live_unchanged = self.live.status().state_hash == live_hash
            target_nodes = _tree_target_node_count(
                self.config.tree_depth,
                self.config.tree_branching,
                self.config.tree_max_nodes,
            )
            target_branching = min(
                self.config.tree_branching,
                max(1, self.config.tree_max_nodes - 1),
            )
            stress_complete = all(
                int(run.get("nodes", 0)) >= target_nodes
                and int(run.get("max_depth", 0)) >= self.config.tree_depth
                and int(run.get("min_branching_observed", 0))
                >= target_branching
                for run in (first, second)
            )
            verified = (
                same_signature
                and first["completed"]
                and second["completed"]
                and stress_complete
                and root_restored
                and live_unchanged
            )
            exercised_types = set(first.get("action_types", [])) | set(
                second.get("action_types", [])
            )
            return {
                "verified": verified,
                "deterministic": same_signature,
                "stress_complete": stress_complete,
                "target_nodes": target_nodes,
                "target_depth": self.config.tree_depth,
                "target_branching": target_branching,
                "root_restored": root_restored,
                "live_unchanged": live_unchanged,
                "tree_action_types_exercised": sorted(exercised_types),
                "tree_action_types_qualified": sorted(exercised_types) if verified else [],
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
            contexts_frozen = all(
                bool(getattr(sim, "creation_info", {}).get("context_frozen", False))
                for sim in simulations
            )
            peer_hashes_before = hashes[1:]
            peer_hashes_after = list(peer_hashes_before)
            mutation_observed: bool | None = None
            if len(simulations) >= 2:
                first = simulations[0]
                first_before = hashes[0]
                aset = first.action_set()
                action = self._pick_direct_action(aset.actions)
                if action is None:
                    isolation_verified = False
                else:
                    step = first.step(action)
                    first_after = first.status().state_hash
                    mutation_observed = step.accepted and first_after != first_before
                    peer_hashes_after = [
                        sim.status().state_hash for sim in simulations[1:]
                    ]
                    isolation_verified = bool(
                        contexts_frozen
                        and mutation_observed
                        and peer_hashes_after == peer_hashes_before
                    )
            else:
                isolation_verified = contexts_frozen
            live_unchanged = self.live.status().state_hash == live_hash
            return {
                "verified": (
                    isolation_verified
                    and live_unchanged
                    and len(simulations) >= self.config.parallel_sims
                ),
                "capacity": len(simulations),
                "requested": self.config.parallel_sims,
                "requested_capacity_met": len(simulations) >= self.config.parallel_sims,
                "isolation_verified": isolation_verified,
                "contexts_frozen": contexts_frozen,
                "mutation_observed": mutation_observed,
                "peer_hashes_before": peer_hashes_before,
                "peer_hashes_after": peer_hashes_after,
                "all_peers_unchanged": peer_hashes_after == peer_hashes_before,
                "live_unchanged": live_unchanged,
                "initial_state_hashes": hashes,
                "creation_errors": creation_errors,
            }
        finally:
            cleanup_errors: list[str] = []
            for sim in reversed(simulations):
                t0 = time.perf_counter()
                try:
                    if not sim.destroy():
                        cleanup_errors.append(
                            f"{sim.simulation_id}:destroy returned false"
                        )
                except Exception as exc:
                    cleanup_errors.append(
                        f"{sim.simulation_id}:{type(exc).__name__}:{exc}"
                    )
                finally:
                    self._sample("sim_destroy", t0)
            if cleanup_errors:
                raise RuntimeError(
                    "parallel simulation cleanup did not prove every destroy: "
                    + "; ".join(cleanup_errors)
                )

    # ------------------------------------------------------------ trajectory

    def _trajectory_determinism(self, sim: IsolatedSimulationEnv) -> dict[str, Any]:
        root_observation = sim.observe()
        root_semantic_hash = _semantic_hash(root_observation)
        root = sim.save_state(include_payload=False)
        root_hash_coherent = sim.status().state_hash == root.state_hash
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
                before_hash = status.state_hash
                before_actor = {
                    "troop_ref": action_set.troop_ref,
                    "team_ref": action_set.team_ref,
                }
                t0 = time.perf_counter()
                result = sim.step(action)
                self._sample("step", t0)
                if not result.accepted:
                    generation_issue = "action_rejected"
                    break
                after_hash = sim.status().state_hash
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
                        "accepted": result.accepted,
                    }
                )
                generation_observations.append(
                    dict(owned_agent_observation(result.observation))
                )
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
                step_signatures: list[dict[str, Any]] = []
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
                    replay_action = dict(item["action"])
                    replay_action_set = sim.action_set()
                    binding_issue = self._bind_recorded_action(
                        sim,
                        replay_action_set,
                        replay_action,
                    )
                    if binding_issue is not None:
                        failure = binding_issue
                        break
                    result = sim.step(replay_action)
                    observed_hash = sim.status().state_hash
                    observed_semantic_hash = _semantic_hash(result.observation)
                    hashes.append(observed_hash)
                    semantic_hashes.append(observed_semantic_hash)
                    observed_signature = _step_signature(
                        result,
                        state_hash=observed_hash,
                        semantic_hash=observed_semantic_hash,
                    )
                    step_signatures.append(observed_signature)
                    expected_hash = str(item["after_hash"])
                    expected_semantic_hash = str(item["semantic_hash"])
                    expected_signature = _trajectory_item_signature(item)
                    if observed_signature != expected_signature:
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
                        replay_semantic = dict(
                            owned_agent_observation(result.observation)
                        )
                        mismatch_diagnostics.append(
                            {
                                "kind": "post_step_mismatch",
                                "step_index": step_index,
                                "action": dict(item["action"]),
                                "expected_hash": expected_hash,
                                "observed_hash": observed_hash,
                                "expected_semantic_hash": expected_semantic_hash,
                                "observed_semantic_hash": observed_semantic_hash,
                                "expected_step_signature": expected_signature,
                                "observed_step_signature": observed_signature,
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
                        failure = (
                            "action_rejected"
                            if not result.accepted
                            else "step_signature_mismatch"
                        )
                        break
                    if not result.accepted:
                        failure = "action_rejected"
                        break
                replay_runs.append(
                    {
                        "run": run,
                        "hashes": hashes,
                        "semantic_hashes": semantic_hashes,
                        "step_signatures": step_signatures,
                        "failure": failure,
                        "mismatch_diagnostics": mismatch_diagnostics,
                    }
                )

            # Repeated restores are correctness gates as well as diagnostics: a
            # serialized hash that restores while policy semantics drift is not a
            # search-safe snapshot contract.
            restore_probe: list[dict[str, Any]] = []
            restore_reference: Any = None
            for restore_index in range(4):
                restored_observation = sim.load_state(root.snapshot_id)
                restored_semantic = dict(
                    owned_agent_observation(restored_observation)
                )
                restored_raw = sim.observe_raw().get("state")
                restored_state_hash = sim.status().state_hash
                restored_semantic_hash = _semantic_hash(restored_observation)
                post_query_state_hash = sim.status().state_hash
                if restore_reference is None:
                    restore_reference = restored_semantic
                restore_probe.append(
                    {
                        "restore_index": restore_index,
                        "state_hash": restored_state_hash,
                        "semantic_hash": restored_semantic_hash,
                        "state_hash_matches_root": restored_state_hash == root.state_hash,
                        "semantic_hash_matches_root": (
                            restored_semantic_hash == root_semantic_hash
                        ),
                        "post_query_state_hash": post_query_state_hash,
                        "post_query_state_hash_matches_root": (
                            post_query_state_hash == root.state_hash
                        ),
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
            expected_semantic_hashes = [
                item["semantic_hash"] for item in trajectory
            ]
            expected_step_signatures = [
                _trajectory_item_signature(item) for item in trajectory
            ]
            deterministic = bool(trajectory) and all(
                run["failure"] is None
                and run["hashes"] == expected_hashes
                and run["semantic_hashes"] == expected_semantic_hashes
                and run["step_signatures"] == expected_step_signatures
                for run in replay_runs
            )
            min_required = min(3, self.config.trajectory_depth)
            enough_depth = len(trajectory) >= min_required
            restore_probe_verified = _restore_probe_is_verified(restore_probe)
            sim.load_state(root.snapshot_id)
            base_restored = sim.status().state_hash == root.state_hash
            return {
                "verified": (
                    deterministic
                    and enough_depth
                    and base_restored
                    and root_hash_coherent
                    and restore_probe_verified
                    and generation_issue is None
                ),
                "deterministic": deterministic,
                "base_restored": base_restored,
                "root_hash_coherent": root_hash_coherent,
                "root_semantic_hash": root_semantic_hash,
                "generated_steps": len(trajectory),
                "requested_steps": self.config.trajectory_depth,
                "minimum_steps_required": min_required,
                "ended_terminal": bool(trajectory and trajectory[-1]["terminated"]),
                "generation_issue": generation_issue,
                "inter_step_drift": inter_step_drift,
                "trajectory": trajectory,
                "replay_runs": replay_runs,
                "restore_probe": restore_probe,
                "restore_probe_verified": restore_probe_verified,
            }
        finally:
            try:
                sim.load_state(root.snapshot_id)
            finally:
                if not sim.release_state(root.snapshot_id):
                    raise RuntimeError(
                        "trajectory root snapshot disappeared before release proof"
                    )

    def _trajectory_query_sequence_probes(
        self,
        trajectory: list[dict[str, Any]],
        *,
        root_semantic_hash: str | None,
    ) -> list[dict[str, Any]]:
        probes: list[dict[str, Any]] = []
        if not trajectory:
            return probes
        for mode in (
            "action_set",
            "observation_action_set",
            "generation_queries",
        ):
            probe_result: dict[str, Any] = {
                "mode": mode,
                "steps": [],
                "error": None,
                "verified": False,
            }
            try:
                with IsolatedSimulationEnv.create_from_live(self.client) as probe:
                    probe_result["context_frozen"] = bool(
                        probe.creation_info.get("context_frozen", False)
                    )
                    initial_state_hash_before_queries = probe.status().state_hash
                    initial_observation = probe.observe()
                    initial_raw = probe.observe_raw().get("state")
                    initial_state_hash_after_queries = probe.status().state_hash
                    probe_result["initial_queries_preserved_state"] = (
                        initial_state_hash_before_queries
                        == initial_state_hash_after_queries
                    )
                    probe_result["initial_semantic_hash"] = _semantic_hash(initial_observation)
                    probe_result["initial_semantic_matches_root"] = (
                        root_semantic_hash is not None
                        and probe_result["initial_semantic_hash"] == root_semantic_hash
                    )
                    probe_result["initial_highest_child_id"] = (
                        initial_raw.get("_highestChildId")
                        if isinstance(initial_raw, dict)
                        else None
                    )
                    for item in trajectory:
                        step_index = int(item["index"])
                        probe_status = probe.status()
                        expected_hash = probe_status.state_hash
                        if mode == "observation_action_set":
                            probe.observe()
                        probe_action_set = probe.action_set()
                        if mode == "generation_queries":
                            # Repeat the representative-action discovery used by
                            # trajectory generation. The chosen action is ignored;
                            # only query side effects are under test.
                            self._choose_trajectory_action(
                                probe, probe_action_set, step_index
                            )
                        binding_issue = self._bind_recorded_action(
                            probe,
                            probe_action_set,
                            dict(item["action"]),
                        )
                        if binding_issue is not None:
                            probe_result["error"] = binding_issue
                            break
                        pre_step_queries_preserved_state = (
                            probe.status().state_hash == expected_hash
                        )
                        probe_step = probe.step(dict(item["action"]))
                        probe_raw = probe.observe_raw().get("state")
                        observed_semantic_hash = _semantic_hash(probe_step.observation)
                        observed_signature = _step_signature(
                            probe_step,
                            # Simulation identifiers may differ between fresh probe
                            # containers, so only policy/result semantics are compared.
                            state_hash=None,
                            semantic_hash=observed_semantic_hash,
                        )
                        expected_signature = _trajectory_item_signature(
                            item,
                            include_state_hash=False,
                        )
                        probe_result["steps"].append(
                            {
                                "step_index": step_index,
                                "action_type": item["action"].get("type"),
                                "spell": item["action"].get("spell"),
                                "accepted": probe_step.accepted,
                                "semantic_hash": observed_semantic_hash,
                                "expected_step_signature": expected_signature,
                                "observed_step_signature": observed_signature,
                                "matches_expected": observed_signature == expected_signature,
                                "pre_step_queries_preserved_state": (
                                    pre_step_queries_preserved_state
                                ),
                                "highest_child_id": (
                                    probe_raw.get("_highestChildId")
                                    if isinstance(probe_raw, dict)
                                    else None
                                ),
                            }
                        )
                        if not probe_step.accepted:
                            break
                    probe_result["verified"] = bool(
                        probe_result.get("context_frozen", False)
                        and probe_result.get("initial_queries_preserved_state", False)
                        and probe_result.get("initial_semantic_matches_root", False)
                        and len(probe_result["steps"]) == len(trajectory)
                        and all(
                            step.get("accepted", False)
                            and step.get("matches_expected", False)
                            and step.get("pre_step_queries_preserved_state", False)
                            for step in probe_result["steps"]
                        )
                    )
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
        rejected_steps: list[dict[str, Any]] = []
        resolution_issues: list[dict[str, Any]] = []
        expanded_branch_counts: list[int] = []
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
            candidates, candidate_resolution_issues = self._candidate_actions(
                sim, action_set, self.config.tree_branching
            )
            if candidate_resolution_issues:
                failures.append("action_resolution_issue")
                resolution_issues.extend(
                    {
                        "path": list(path),
                        **dict(issue),
                    }
                    for issue in candidate_resolution_issues
                )
                return
            if not candidates:
                counters["leaves"] += 1
                signature.append({"path": list(path), "state_hash": status.state_hash})
                return

            expanded_children = 0
            for index, action in enumerate(candidates):
                if counters["nodes"] >= self.config.tree_max_nodes:
                    break
                sim.load_state(snapshot_id)
                aset = sim.action_set()
                if not aset.complete:
                    failures.append("incomplete_action_set_after_restore")
                    return
                if sim.status().state_hash != status.state_hash:
                    failures.append("node_restore_hash_changed")
                    return
                t0 = time.perf_counter()
                result = sim.step(action)
                self._sample("tree_step", t0)
                counters["edges"] += 1
                child_path = (*path, index)
                child_hash = sim.status().state_hash
                if not result.accepted:
                    failures.append("action_rejected")
                    rejected_steps.append(
                        {
                            "path": list(child_path),
                            "action": dict(action),
                            "state_hash": child_hash,
                            "stale_reason": result.stale_reason,
                        }
                    )
                    signature.append(
                        {
                            "path": list(child_path),
                            "action": _action_key(action),
                            "state_hash": child_hash,
                            "accepted": False,
                        }
                    )
                    return
                counters["nodes"] += 1
                counters["max_depth"] = max(counters["max_depth"], depth + 1)
                expanded_children += 1
                action_types.add(str(action.get("type")))
                semantic_hash = _semantic_hash(result.observation)
                signature.append(
                    {
                        "path": list(child_path),
                        "action": _action_key(action),
                        "state_hash": child_hash,
                        "semantic_hash": semantic_hash,
                        "reward": result.reward,
                        "terminated": result.terminated,
                        "truncated": result.truncated,
                        "accepted": True,
                    }
                )
                if result.terminated or result.truncated or depth + 1 >= self.config.tree_depth:
                    counters["leaves"] += 1
                    continue
                child = sim.save_state(include_payload=False)
                try:
                    visit(child.snapshot_id, depth + 1, child_path)
                finally:
                    if not sim.release_state(child.snapshot_id):
                        raise RuntimeError(
                            "tree child snapshot disappeared before release proof"
                        )
                if failures:
                    return

            expanded_branch_counts.append(expanded_children)

        visit(root_snapshot_id, 0, ())
        sim.load_state(root_snapshot_id)
        return {
            "completed": not failures,
            **counters,
            "action_types": sorted(action_types),
            "failures": failures,
            "rejected_steps": rejected_steps,
            "resolution_issues": resolution_issues,
            "expanded_branch_counts": expanded_branch_counts,
            "min_branching_observed": (
                min(expanded_branch_counts) if expanded_branch_counts else 0
            ),
            "max_branching_observed": (
                max(expanded_branch_counts) if expanded_branch_counts else 0
            ),
            "signature": signature,
            "elapsed_ms": (time.perf_counter() - started) * 1000.0,
        }

    # ------------------------------------------------------------- actions

    def _representative_actions(
        self,
        sim: IsolatedSimulationEnv,
        action_set: BattleActionSet,
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        representatives: dict[str, dict[str, Any]] = {}
        for action in sorted(action_set.actions, key=_action_key):
            representatives.setdefault(str(action.get("type")), dict(action))

        issues: list[dict[str, Any]] = []
        if action_set.spell_actions:
            for choice in sorted(action_set.spell_actions, key=_action_key):
                resolution = sim.resolve_spell_choice(
                    choice,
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

    def _bind_recorded_action(
        self,
        sim: IsolatedSimulationEnv,
        action_set: BattleActionSet,
        action: dict[str, Any],
    ) -> str | None:
        """Recreate authoritative lease membership for one recorded action.

        Snapshot restore invalidates controller-private decision authority. Exact
        replay must therefore reacquire a LegalActionSet before step just like a
        legitimate controller. Factorized casts additionally traverse SoC's
        authoritative resolver so the concrete target completion is bound to that
        fresh lease; a recorded action is never trusted merely because it validates
        structurally.
        """

        if not action_set.complete:
            return "incomplete_action_set"
        if action.get("type") != "cast_spell":
            if action not in action_set.actions:
                return "recorded_action_not_legal"
            return None

        for choice in action_set.spell_actions:
            if (
                choice.get("spell_id") != action.get("spell_id")
                or choice.get("team_ref") != action.get("team_ref")
                or choice.get("commander_ref") != action.get("commander_ref")
            ):
                continue
            resolution = sim.resolve_spell_choice(
                choice,
                max_nodes=self.config.spell_resolution_max_nodes,
                timeout=self.config.spell_resolution_timeout,
            )
            if resolution.resolved and resolution.action == action:
                return None
        return "recorded_spell_completion_not_legal"

    def _candidate_actions(
        self,
        sim: IsolatedSimulationEnv,
        action_set: BattleActionSet,
        limit: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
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

    def _choose_trajectory_action(
        self,
        sim: IsolatedSimulationEnv,
        action_set: BattleActionSet,
        step_index: int,
    ) -> tuple[dict[str, Any] | None, str | None]:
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
        metrics_complete = (
            working_growth is not None
            and private_growth is not None
            and managed_growth is not None
        )
        stable = metrics_complete and all(value <= limit for value in valid_growth)
        return {
            "stable": stable,
            "metrics_complete": metrics_complete,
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


def _branch_report_is_qualified(report: dict[str, Any]) -> bool:
    outcomes = report.get("outcomes", [])
    return bool(
        report.get("deterministic", False)
        and report.get("semantic_deterministic", False)
        and report.get("base_restored", False)
        and len(outcomes) == int(report.get("repeats", -1))
        and outcomes
        and all(outcome.get("accepted", False) for outcome in outcomes)
    )


def _qualification_action_coverage(
    action_families: dict[str, Any],
    trajectory: dict[str, Any],
    required_action_types: Iterable[str],
    *,
    tree: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root_available = set(action_families.get("root_action_types_available", []))
    root_qualified = set(action_families.get("root_action_types_qualified", []))
    trajectory_exercised = set(trajectory.get("trajectory_action_types_exercised", []))
    # This defensive gate is intentional even though the trajectory phase normally
    # emits an empty qualified list on failure. It prevents stale/custom phase data
    # from turning a non-reproducible action into release evidence.
    trajectory_qualified = (
        set(trajectory.get("trajectory_action_types_qualified", []))
        if trajectory.get("verified", False)
        else set()
    )
    tree = tree or {}
    tree_exercised = set(tree.get("tree_action_types_exercised", []))
    tree_qualified = (
        set(tree.get("tree_action_types_qualified", []))
        if tree.get("verified", False)
        else set()
    )
    run_qualified = root_qualified | trajectory_qualified | tree_qualified
    required = set(required_action_types)
    required_missing = required - run_qualified
    run_missing = ACTION_TYPES - run_qualified
    return {
        "root_action_types_available": sorted(root_available),
        "root_action_types_qualified": sorted(root_qualified),
        "trajectory_action_types_exercised": sorted(trajectory_exercised),
        "trajectory_action_types_qualified": sorted(trajectory_qualified),
        "tree_action_types_exercised": sorted(tree_exercised),
        "tree_action_types_qualified": sorted(tree_qualified),
        "run_action_types_qualified": sorted(run_qualified),
        "run_action_types_missing": sorted(run_missing),
        "run_action_coverage_complete": not run_missing,
        "required_action_types": sorted(required),
        "required_action_types_missing": sorted(required_missing),
        "required_action_coverage_complete": not required_missing,
    }


def _search_ready_profile_report(
    config: SimulationQualificationConfig,
    *,
    phases: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    configuration_checks: list[dict[str, Any]] = []
    for field, minimum in _SEARCH_READY_MINIMUMS:
        actual = getattr(config, field)
        configuration_checks.append(
            {
                "kind": "configuration",
                "field": field,
                "operator": ">=",
                "required": minimum,
                "actual": actual,
                "passed": actual >= minimum,
            }
        )
    configuration_checks.append(
        {
            "kind": "configuration",
            "field": "memory_growth_limit_mb",
            "operator": "<=",
            "required": _SEARCH_READY_MEMORY_LIMIT_MB,
            "actual": config.memory_growth_limit_mb,
            "passed": config.memory_growth_limit_mb <= _SEARCH_READY_MEMORY_LIMIT_MB,
        }
    )
    configuration_unmet = [
        check["field"] for check in configuration_checks if not check["passed"]
    ]
    evidence_checks: list[dict[str, Any]] = []
    if phases is not None:
        action_tests = phases.get("action_families", {}).get("tests", {})
        branch_outcome_counts = [
            len(report.get("outcomes", [])) for report in action_tests.values()
        ]
        minimum_branch_outcomes = min(branch_outcome_counts, default=0)

        trajectory = phases.get("trajectory", {})
        generated_steps = int(trajectory.get("generated_steps", 0))
        completed_replays = sum(
            1
            for replay in trajectory.get("replay_runs", [])
            if replay.get("failure") is None
            and len(replay.get("step_signatures", [])) == generated_steps
        )

        tree = phases.get("tree", {})
        tree_runs = [tree.get("first", {}), tree.get("second", {})]
        minimum_tree_nodes = min(
            (int(run.get("nodes", 0)) for run in tree_runs),
            default=0,
        )
        minimum_tree_depth = min(
            (int(run.get("max_depth", 0)) for run in tree_runs),
            default=0,
        )
        minimum_tree_branching = min(
            (int(run.get("min_branching_observed", 0)) for run in tree_runs),
            default=0,
        )

        quiescence = phases.get("quiescence", {})
        post_action_wall_clock_samples = max(
            0,
            len(quiescence.get("post_action_hashes", [])) - 1,
        )
        evidence_values = (
            (
                "lifecycle_completed_cycles",
                int(phases.get("lifecycle", {}).get("completed_cycles", 0)),
                100,
            ),
            ("minimum_root_branch_outcomes", minimum_branch_outcomes, 3),
            ("trajectory_generated_steps", generated_steps, 8),
            ("trajectory_completed_replays", completed_replays, 3),
            ("minimum_tree_nodes", minimum_tree_nodes, 40),
            ("minimum_tree_depth", minimum_tree_depth, 3),
            ("minimum_tree_branching", minimum_tree_branching, 3),
            (
                "parallel_capacity",
                int(phases.get("parallel", {}).get("capacity", 0)),
                2,
            ),
            ("quiescence_idle_samples", len(quiescence.get("hashes", [])), 5),
            (
                "quiescence_post_action_wall_clock_samples",
                post_action_wall_clock_samples,
                5,
            ),
        )
        evidence_checks = [
            {
                "kind": "evidence",
                "field": field,
                "operator": ">=",
                "required": required,
                "actual": actual,
                "passed": actual >= required,
            }
            for field, actual, required in evidence_values
        ]

    evidence_unmet = [
        check["field"] for check in evidence_checks if not check["passed"]
    ]
    configuration_met = not configuration_unmet
    evidence_assessed = phases is not None
    evidence_met = not evidence_unmet if evidence_assessed else None
    met = configuration_met and (evidence_met is not False)
    unmet = [*configuration_unmet, *evidence_unmet]
    return {
        "profile": SEARCH_READY_PROFILE,
        "met": met,
        "configuration_met": configuration_met,
        "evidence_assessed": evidence_assessed,
        "evidence_met": evidence_met,
        "unmet_requirements": unmet,
        "configuration_unmet_requirements": configuration_unmet,
        "evidence_unmet_requirements": evidence_unmet,
        "checks": [*configuration_checks, *evidence_checks],
        "configuration_checks": configuration_checks,
        "evidence_checks": evidence_checks,
        "note": (
            "Configuration thresholds and achieved exact-replay/isolation stress "
            "evidence must both pass. Cross-fixture action coverage and stochastic "
            "RNG sampling are separate claims."
        ),
    }


def _step_signature(
    result: Any,
    *,
    state_hash: str | None,
    semantic_hash: str,
) -> dict[str, Any]:
    signature: dict[str, Any] = {
        "semantic_hash": semantic_hash,
        "reward": float(result.reward),
        "terminated": bool(result.terminated),
        "truncated": bool(result.truncated),
        "accepted": bool(result.accepted),
    }
    if state_hash is not None:
        signature["state_hash"] = state_hash
    return signature


def _trajectory_item_signature(
    item: dict[str, Any],
    *,
    include_state_hash: bool = True,
) -> dict[str, Any]:
    signature: dict[str, Any] = {
        "semantic_hash": str(item["semantic_hash"]),
        "reward": float(item["reward"]),
        "terminated": bool(item["terminated"]),
        "truncated": bool(item["truncated"]),
        "accepted": bool(item.get("accepted", True)),
    }
    if include_state_hash:
        signature["state_hash"] = str(item["after_hash"])
    return signature


def _restore_probe_is_verified(probe: list[dict[str, Any]]) -> bool:
    return bool(
        len(probe) == 4
        and all(
            item.get("state_hash_matches_root", False)
            and item.get("semantic_hash_matches_root", False)
            and item.get("post_query_state_hash_matches_root", False)
            and not item.get("semantic_differences_from_first", [])
            for item in probe
        )
    )


def _query_sequence_probes_are_verified(probes: list[dict[str, Any]]) -> bool:
    expected_modes = {
        "action_set",
        "observation_action_set",
        "generation_queries",
    }
    return bool(
        len(probes) == len(expected_modes)
        and {str(probe.get("mode")) for probe in probes} == expected_modes
        and all(
            probe.get("error") is None and probe.get("verified", False)
            for probe in probes
        )
    )


def _tree_target_node_count(depth: int, branching: int, max_nodes: int) -> int:
    total = 1
    layer = 1
    for _ in range(depth):
        layer *= branching
        total += layer
        if total >= max_nodes:
            return max_nodes
    return min(total, max_nodes)


def _resource_leak_report(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    baseline_snapshot_count: int,
) -> dict[str, Any]:
    active_battles_before = _metric_int(before, "active_battle_count")
    active_battles_after = _metric_int(after, "active_battle_count")
    active_battle_count_unchanged = (
        active_battles_before is not None
        and active_battles_before > 0
        and active_battles_after is not None
        and active_battles_before == active_battles_after
    )
    residual_simulation_counts: dict[str, int] = {}
    required_residual_fields = {
        "active_simulation_count",
        "cleanup_pending_simulation_count",
        "faulted_simulation_count",
        "frozen_simulation_count",
    }
    for field in sorted(required_residual_fields):
        value = _metric_int(after, field)
        if value is not None:
            residual_simulation_counts[field] = value
    residual_simulation_metrics_complete = (
        set(residual_simulation_counts) == required_residual_fields
    )
    residual_simulation_counts_clear = all(
        value == 0 for value in residual_simulation_counts.values()
    )
    final_simulation_count = _metric_int(after, "simulation_count")
    final_snapshot_count = _metric_int(after, "snapshot_count")
    final_simulation_snapshot_count = _metric_int(
        after, "simulation_snapshot_count"
    )
    backend_fault_metrics_complete = (
        "simulation_backend_fault" in before
        and "simulation_backend_fault" in after
    )
    backend_fault_free = bool(
        backend_fault_metrics_complete
        and before.get("simulation_backend_fault") is None
        and after.get("simulation_backend_fault") is None
    )
    verified = bool(
        final_simulation_count == 0
        and final_snapshot_count == baseline_snapshot_count
        and final_simulation_snapshot_count == 0
        and active_battle_count_unchanged
        and residual_simulation_metrics_complete
        and residual_simulation_counts_clear
        and backend_fault_free
    )
    return {
        "verified": verified,
        "baseline_snapshot_count": baseline_snapshot_count,
        "final_snapshot_count": final_snapshot_count,
        "final_simulation_count": final_simulation_count,
        "final_simulation_snapshot_count": final_simulation_snapshot_count,
        "baseline_active_battle_count": active_battles_before,
        "final_active_battle_count": active_battles_after,
        "active_battle_count_unchanged": active_battle_count_unchanged,
        "residual_simulation_counts": residual_simulation_counts,
        "residual_simulation_metrics_complete": residual_simulation_metrics_complete,
        "residual_simulation_counts_clear": residual_simulation_counts_clear,
        "backend_fault_metrics_complete": backend_fault_metrics_complete,
        "backend_fault_free": backend_fault_free,
    }


def _metric_int(metrics: dict[str, Any], field: str) -> int | None:
    if field not in metrics:
        return None
    value = metrics[field]
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _action_key(action: dict[str, Any]) -> str:
    return json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _semantic_hash(observation: dict[str, Any]) -> str:
    import hashlib

    payload = owned_agent_observation(observation)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _growth(before: Any, after: Any) -> int | None:
    if (
        isinstance(before, bool)
        or isinstance(after, bool)
        or not isinstance(before, int)
        or not isinstance(after, int)
    ):
        return None
    if before < 0 or after < 0:
        return None
    return int(after) - int(before)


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
