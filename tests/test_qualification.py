from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from soc_rl.env import IsolatedSimulationEnv
from soc_rl.qualification import (
    SEARCH_READY_PROFILE,
    SimulationQualificationConfig,
    SimulationQualifier,
    _qualification_action_coverage,
    _growth,
    _metric_int,
    _query_sequence_probes_are_verified,
    _resource_leak_report,
    _restore_probe_is_verified,
    _search_ready_profile_report,
    _step_signature,
    _trajectory_item_signature,
)


def test_required_actions_use_root_plus_verified_trajectory_union():
    root = {
        "root_action_types_available": ["attack", "end_turn"],
        "root_action_types_qualified": ["attack", "end_turn"],
    }
    verified_trajectory = {
        "verified": True,
        "trajectory_action_types_exercised": ["cast_spell", "use_troop_ability"],
        "trajectory_action_types_qualified": ["cast_spell", "use_troop_ability"],
    }

    coverage = _qualification_action_coverage(
        root,
        verified_trajectory,
        ("cast_spell", "use_troop_ability"),
    )

    assert coverage["root_action_types_qualified"] == ["attack", "end_turn"]
    assert coverage["trajectory_action_types_qualified"] == [
        "cast_spell",
        "use_troop_ability",
    ]
    assert coverage["run_action_types_qualified"] == [
        "attack",
        "cast_spell",
        "end_turn",
        "use_troop_ability",
    ]
    assert coverage["required_action_coverage_complete"] is True
    assert coverage["required_action_types_missing"] == []


def test_failed_trajectory_actions_never_count_as_qualified_coverage():
    coverage = _qualification_action_coverage(
        {
            "root_action_types_available": ["attack"],
            "root_action_types_qualified": ["attack"],
        },
        {
            "verified": False,
            "trajectory_action_types_exercised": ["cast_spell"],
            # Deliberately simulate stale/malformed phase data. The aggregation gate
            # must still discard it because the phase itself was not verified.
            "trajectory_action_types_qualified": ["cast_spell"],
        },
        ("cast_spell",),
    )

    assert coverage["trajectory_action_types_exercised"] == ["cast_spell"]
    assert coverage["trajectory_action_types_qualified"] == []
    assert coverage["run_action_types_qualified"] == ["attack"]
    assert coverage["required_action_coverage_complete"] is False
    assert coverage["required_action_types_missing"] == ["cast_spell"]


def test_verified_tree_actions_contribute_to_run_wide_coverage():
    coverage = _qualification_action_coverage(
        {
            "root_action_types_available": ["attack"],
            "root_action_types_qualified": ["attack"],
        },
        {
            "verified": True,
            "trajectory_action_types_exercised": ["end_turn"],
            "trajectory_action_types_qualified": ["end_turn"],
        },
        ("use_troop_ability",),
        tree={
            "verified": True,
            "tree_action_types_exercised": ["use_troop_ability"],
            "tree_action_types_qualified": ["use_troop_ability"],
        },
    )

    assert coverage["tree_action_types_qualified"] == ["use_troop_ability"]
    assert coverage["run_action_types_qualified"] == [
        "attack",
        "end_turn",
        "use_troop_ability",
    ]
    assert coverage["required_action_coverage_complete"] is True


def test_search_ready_requires_the_canonical_stress_profile():
    canonical = _search_ready_profile_report(SimulationQualificationConfig())
    assert canonical["profile"] == SEARCH_READY_PROFILE
    assert canonical["met"] is True
    assert canonical["unmet_requirements"] == []

    smoke = _search_ready_profile_report(
        SimulationQualificationConfig(
            cycles=1,
            branch_repeats=2,
            trajectory_depth=1,
            trajectory_repeats=2,
            tree_depth=1,
            tree_branching=1,
            tree_max_nodes=2,
            parallel_sims=1,
            quiescence_checks=2,
        )
    )
    assert smoke["met"] is False
    assert set(smoke["unmet_requirements"]) == {
        "cycles",
        "branch_repeats",
        "trajectory_depth",
        "trajectory_repeats",
        "tree_depth",
        "tree_branching",
        "tree_max_nodes",
        "parallel_sims",
        "quiescence_checks",
    }

    weak_timing_and_memory = _search_ready_profile_report(
        SimulationQualificationConfig(
            quiescence_interval=0.001,
            memory_growth_limit_mb=512,
            spell_resolution_max_nodes=1,
            spell_resolution_timeout=0.1,
        )
    )
    assert set(weak_timing_and_memory["unmet_requirements"]) == {
        "spell_resolution_max_nodes",
        "spell_resolution_timeout",
        "quiescence_interval",
        "memory_growth_limit_mb",
    }


@pytest.mark.parametrize("invalid", [float("nan"), float("inf")])
def test_qualification_rejects_non_finite_timing_and_memory_limits(invalid):
    with pytest.raises(ValueError, match="spell_resolution_timeout"):
        SimulationQualificationConfig(spell_resolution_timeout=invalid).validate()
    with pytest.raises(ValueError, match="memory_growth_limit_mb"):
        SimulationQualificationConfig(memory_growth_limit_mb=invalid).validate()
    with pytest.raises(ValueError, match="quiescence_interval"):
        SimulationQualificationConfig(quiescence_interval=invalid).validate()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cycles", True),
        ("branch_repeats", 3.0),
        ("parallel_sims", "2"),
        ("spell_resolution_timeout", False),
        ("memory_growth_limit_mb", "256"),
    ],
)
def test_qualification_config_rejects_coercible_scalar_types(field, value):
    values = {field: value}
    with pytest.raises(TypeError, match=field):
        SimulationQualificationConfig(**values).validate()


@pytest.mark.parametrize(
    "capabilities",
    (
        {"isolated_simulation": 1, "battle_sim_metrics": True},
        {"isolated_simulation": "true", "battle_sim_metrics": True},
        {"isolated_simulation": True, "battle_sim_metrics": 1},
        {"isolated_simulation": True, "battle_sim_metrics": "true"},
    ),
)
def test_qualification_requires_literal_true_capabilities(
    capabilities: dict[str, object],
) -> None:
    live = SimpleNamespace(
        client=None,
        ping=lambda: {},
        capabilities=lambda: capabilities,
    )
    qualifier = SimulationQualifier(live, SimulationQualificationConfig())

    with pytest.raises(RuntimeError, match="does not expose"):
        qualifier.run()


def test_qualification_config_rejects_malformed_action_type_collection():
    with pytest.raises(TypeError, match="tuple of strings"):
        SimulationQualificationConfig(required_action_types=["attack"]).validate()  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="duplicates"):
        SimulationQualificationConfig(
            required_action_types=("attack", "attack")
        ).validate()


@pytest.mark.parametrize("value", [False, True, 0.0, "0", None])
def test_structural_metric_parser_never_coerces_non_integer_evidence(value):
    assert _metric_int({"count": value}, "count") is None


@pytest.mark.parametrize(
    ("before", "after"),
    [(False, 0), (0, True), ("0", 0), (0, "1"), (0.0, 1), (0, 1.0)],
)
def test_memory_growth_never_coerces_non_integer_evidence(before, after):
    assert _growth(before, after) is None


def test_missing_memory_metrics_fail_closed_instead_of_claiming_stability():
    qualifier = object.__new__(SimulationQualifier)
    qualifier.config = SimulationQualificationConfig()

    report = qualifier._memory_report(
        {"managed_heap_bytes": 100},
        {"managed_heap_bytes": 110},
    )

    assert report["metrics_complete"] is False
    assert report["stable"] is False


def test_search_ready_requires_achieved_trajectory_and_tree_stress():
    phases = {
        "quiescence": {
            "hashes": ["idle"] * 5,
            "post_action_hashes": ["step", *(["step"] * 5)],
        },
        "lifecycle": {"completed_cycles": 100},
        "action_families": {
            "tests": {"attack": {"outcomes": [{"accepted": True}] * 3}}
        },
        "trajectory": {
            "generated_steps": 8,
            "replay_runs": [
                {"failure": None, "step_signatures": [{}] * 8}
                for _ in range(3)
            ],
        },
        "tree": {
            "first": {"nodes": 40, "max_depth": 3, "min_branching_observed": 3},
            "second": {"nodes": 40, "max_depth": 3, "min_branching_observed": 3},
        },
        "parallel": {"capacity": 2},
    }
    complete = _search_ready_profile_report(
        SimulationQualificationConfig(),
        phases=phases,
    )
    assert complete["configuration_met"] is True
    assert complete["evidence_met"] is True
    assert complete["met"] is True

    shallow = deepcopy(phases)
    shallow["trajectory"]["generated_steps"] = 1
    shallow["trajectory"]["replay_runs"] = [
        {"failure": None, "step_signatures": [{}]} for _ in range(3)
    ]
    for tree_run in ("first", "second"):
        shallow["tree"][tree_run] = {
            "nodes": 4,
            "max_depth": 1,
            "min_branching_observed": 1,
        }
    report = _search_ready_profile_report(
        SimulationQualificationConfig(),
        phases=shallow,
    )
    assert report["configuration_met"] is True
    assert report["evidence_met"] is False
    assert report["met"] is False
    assert set(report["evidence_unmet_requirements"]) == {
        "trajectory_generated_steps",
        "minimum_tree_nodes",
        "minimum_tree_depth",
        "minimum_tree_branching",
    }


def test_step_signatures_include_reward_and_terminal_control_flow():
    item = {
        "after_hash": "after",
        "semantic_hash": "semantic",
        "reward": 1.0,
        "terminated": True,
        "truncated": False,
        "accepted": True,
    }
    expected = _trajectory_item_signature(item)
    matching = _step_signature(
        SimpleNamespace(
            reward=1.0,
            terminated=True,
            truncated=False,
            accepted=True,
        ),
        state_hash="after",
        semantic_hash="semantic",
    )
    different_reward = _step_signature(
        SimpleNamespace(
            reward=0.0,
            terminated=True,
            truncated=False,
            accepted=True,
        ),
        state_hash="after",
        semantic_hash="semantic",
    )
    different_terminal = _step_signature(
        SimpleNamespace(
            reward=1.0,
            terminated=False,
            truncated=True,
            accepted=True,
        ),
        state_hash="after",
        semantic_hash="semantic",
    )

    assert matching == expected
    assert different_reward != expected
    assert different_terminal != expected


def test_query_and_restore_diagnostics_gate_trajectory_qualification():
    good_queries = [
        {"mode": mode, "error": None, "verified": True}
        for mode in (
            "action_set",
            "observation_action_set",
            "generation_queries",
        )
    ]
    assert _query_sequence_probes_are_verified(good_queries) is True
    bad_queries = deepcopy(good_queries)
    bad_queries[2]["error"] = "query mutated simulation state"
    bad_queries[2]["verified"] = False
    assert _query_sequence_probes_are_verified(bad_queries) is False

    good_restore = [
        {
            "state_hash_matches_root": True,
            "semantic_hash_matches_root": True,
            "post_query_state_hash_matches_root": True,
            "semantic_differences_from_first": [],
        }
        for _ in range(4)
    ]
    assert _restore_probe_is_verified(good_restore) is True
    bad_restore = deepcopy(good_restore)
    bad_restore[3]["semantic_differences_from_first"] = [
        {"path": "$.turn", "kind": "value_changed"}
    ]
    assert _restore_probe_is_verified(bad_restore) is False


def test_structural_resource_leak_checks_active_battle_and_fault_counters():
    baseline = {
        "active_battle_count": 1,
        "simulation_count": 0,
        "snapshot_count": 0,
        "simulation_snapshot_count": 0,
        "simulation_backend_fault": None,
    }
    clean = {
        "active_battle_count": 1,
        "simulation_count": 0,
        "snapshot_count": 0,
        "active_simulation_count": 0,
        "cleanup_pending_simulation_count": 0,
        "faulted_simulation_count": 0,
        "frozen_simulation_count": 0,
        "simulation_snapshot_count": 0,
        "simulation_backend_fault": None,
    }
    assert _resource_leak_report(
        baseline,
        clean,
        baseline_snapshot_count=0,
    )["verified"] is True

    active_battle_leak = dict(clean, active_battle_count=2)
    leaked = _resource_leak_report(
        baseline,
        active_battle_leak,
        baseline_snapshot_count=0,
    )
    assert leaked["verified"] is False
    assert leaked["active_battle_count_unchanged"] is False

    faulted_record = dict(clean, faulted_simulation_count=1)
    faulted = _resource_leak_report(
        baseline,
        faulted_record,
        baseline_snapshot_count=0,
    )
    assert faulted["verified"] is False
    assert faulted["residual_simulation_counts_clear"] is False

    incomplete_metrics = dict(clean)
    incomplete_metrics.pop("cleanup_pending_simulation_count")
    incomplete = _resource_leak_report(
        baseline,
        incomplete_metrics,
        baseline_snapshot_count=0,
    )
    assert incomplete["verified"] is False
    assert incomplete["residual_simulation_metrics_complete"] is False

    orphaned_snapshot = dict(clean, simulation_snapshot_count=1)
    assert _resource_leak_report(
        baseline,
        orphaned_snapshot,
        baseline_snapshot_count=0,
    )["verified"] is False

    backend_fault = dict(clean, simulation_backend_fault="cleanup uncertain")
    fault_report = _resource_leak_report(
        baseline,
        backend_fault,
        baseline_snapshot_count=0,
    )
    assert fault_report["verified"] is False
    assert fault_report["backend_fault_free"] is False


class _RejectedTreeSimulation:
    def __init__(self) -> None:
        self.step_calls = 0
        self.action = {
            "type": "wait",
            "troop_ref": "tr_AAAAAAAAAAAAAAAAAAAAAA",
            "team_ref": "tm_AAAAAAAAAAAAAAAAAAAAAA",
        }

    def load_state(self, snapshot_id: str):
        return None

    def status(self):
        return SimpleNamespace(finalized=False, active=True, state_hash="root-hash")

    def action_set(self):
        return SimpleNamespace(
            complete=True,
            troop_ref="tr_AAAAAAAAAAAAAAAAAAAAAA",
            team_ref="tm_AAAAAAAAAAAAAAAAAAAAAA",
            actions=[self.action],
            spell_actions=[],
        )

    def step(self, action):
        self.step_calls += 1
        return SimpleNamespace(
            accepted=False,
            stale_reason="decision_point_stale",
            terminated=False,
            truncated=False,
        )


def _tree_qualifier() -> SimulationQualifier:
    return SimulationQualifier(
        SimpleNamespace(client=None),
        SimulationQualificationConfig(
            cycles=1,
            branch_repeats=2,
            trajectory_depth=1,
            trajectory_repeats=2,
            tree_depth=2,
            tree_branching=1,
            tree_max_nodes=4,
            parallel_sims=1,
            quiescence_checks=2,
        ),
    )


def test_tree_rejected_step_fails_closed_without_creating_a_child():
    simulation = _RejectedTreeSimulation()
    result = _tree_qualifier()._run_tree_once(simulation, "root")

    assert result["completed"] is False
    assert result["failures"] == ["action_rejected"]
    assert result["nodes"] == 1
    assert result["edges"] == 1
    assert result["action_types"] == []
    assert result["rejected_steps"][0]["stale_reason"] == "decision_point_stale"
    assert result["signature"][0]["accepted"] is False


def test_tree_resolution_issue_fails_before_any_candidate_step(monkeypatch):
    simulation = _RejectedTreeSimulation()
    qualifier = _tree_qualifier()
    monkeypatch.setattr(
        qualifier,
        "_candidate_actions",
        lambda sim, action_set, limit: (
            [simulation.action],
            [{"spell": "Unresolvable", "resolution_exhausted": True}],
        ),
    )

    result = qualifier._run_tree_once(simulation, "root")

    assert result["completed"] is False
    assert result["failures"] == ["action_resolution_issue"]
    assert result["resolution_issues"] == [
        {
            "path": [],
            "spell": "Unresolvable",
            "resolution_exhausted": True,
        }
    ]
    assert simulation.step_calls == 0


def test_parallel_phase_fails_when_configured_capacity_is_not_met(monkeypatch):
    class OneSimulation:
        creation_info = {"context_frozen": True}

        def status(self):
            return SimpleNamespace(state_hash="sim-hash")

        def destroy(self):
            return True

    calls = 0

    def create_from_live(client):
        nonlocal calls
        calls += 1
        if calls == 1:
            return OneSimulation()
        raise RuntimeError("no second container")

    monkeypatch.setattr(IsolatedSimulationEnv, "create_from_live", create_from_live)
    live = SimpleNamespace(
        client=None,
        status=lambda: SimpleNamespace(state_hash="live-hash"),
    )
    qualifier = SimulationQualifier(
        live,
        SimulationQualificationConfig(
            cycles=1,
            branch_repeats=2,
            trajectory_depth=1,
            trajectory_repeats=2,
            tree_depth=1,
            tree_branching=1,
            tree_max_nodes=2,
            parallel_sims=2,
            quiescence_checks=2,
        ),
    )

    result = qualifier._qualify_parallel("live-hash")

    assert result["capacity"] == 1
    assert result["requested_capacity_met"] is False
    assert result["isolation_verified"] is True
    assert result["verified"] is False


def test_parallel_phase_checks_every_non_mutated_peer(monkeypatch):
    simulations = []

    class Simulation:
        creation_info = {"context_frozen": True}

        def __init__(self) -> None:
            self.state_hash = "root-hash"
            simulations.append(self)

        def status(self):
            return SimpleNamespace(state_hash=self.state_hash)

        def action_set(self):
            return SimpleNamespace(
                complete=True,
                state_hash=self.state_hash,
                troop_id=1,
                team_id=1,
                actions=[{"type": "wait", "troop_id": 1, "team_id": 1}],
            )

        def step(self, action, **kwargs):
            self.state_hash = "mutated-first"
            # Simulate an alias/cross-container leak that affects only the third
            # simulation. Checking just the second peer would miss this.
            simulations[2].state_hash = "corrupted-third"
            return SimpleNamespace(
                accepted=True,
                observation={"control": {"state_hash": self.state_hash}},
            )

        def destroy(self):
            return True

    monkeypatch.setattr(
        IsolatedSimulationEnv,
        "create_from_live",
        lambda client: Simulation(),
    )
    live = SimpleNamespace(
        client=None,
        status=lambda: SimpleNamespace(state_hash="live-hash"),
    )
    qualifier = SimulationQualifier(
        live,
        SimulationQualificationConfig(
            cycles=1,
            branch_repeats=2,
            trajectory_depth=1,
            trajectory_repeats=2,
            tree_depth=1,
            tree_branching=1,
            tree_max_nodes=2,
            parallel_sims=3,
            quiescence_checks=2,
        ),
    )

    result = qualifier._qualify_parallel("live-hash")

    assert result["requested_capacity_met"] is True
    assert result["mutation_observed"] is True
    assert result["peer_hashes_before"] == ["root-hash", "root-hash"]
    assert result["peer_hashes_after"] == ["root-hash", "corrupted-third"]
    assert result["all_peers_unchanged"] is False
    assert result["isolation_verified"] is False
    assert result["verified"] is False


def test_parallel_phase_attempts_every_destroy_and_fails_on_missing_proof(monkeypatch):
    destroyed: list[str] = []
    simulations: list[object] = []

    class Simulation:
        creation_info = {"context_frozen": True}

        def __init__(self, index: int) -> None:
            self.simulation_id = f"sim-{index}"
            self.state_hash = "root-hash"

        def status(self):
            return SimpleNamespace(state_hash=self.state_hash)

        def action_set(self):
            return SimpleNamespace(
                state_hash=self.state_hash,
                troop_id=1,
                team_id=1,
                actions=[{"type": "wait", "troop_id": 1, "team_id": 1}],
            )

        def step(self, action, **kwargs):
            self.state_hash = "mutated"
            return SimpleNamespace(
                accepted=True,
                observation={"control": {"state_hash": self.state_hash}},
            )

        def destroy(self):
            destroyed.append(self.simulation_id)
            return self.simulation_id != "sim-0"

    def create_from_live(client):
        simulation = Simulation(len(simulations))
        simulations.append(simulation)
        return simulation

    monkeypatch.setattr(IsolatedSimulationEnv, "create_from_live", create_from_live)
    live = SimpleNamespace(
        client=None,
        status=lambda: SimpleNamespace(state_hash="live-hash"),
    )
    qualifier = SimulationQualifier(
        live,
        SimulationQualificationConfig(
            cycles=1,
            branch_repeats=2,
            trajectory_depth=1,
            trajectory_repeats=2,
            tree_depth=1,
            tree_branching=1,
            tree_max_nodes=2,
            parallel_sims=2,
            quiescence_checks=2,
        ),
    )

    with pytest.raises(RuntimeError, match="did not prove every destroy"):
        qualifier._qualify_parallel("live-hash")

    assert destroyed == ["sim-1", "sim-0"]
