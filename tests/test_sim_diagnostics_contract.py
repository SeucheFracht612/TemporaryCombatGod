from __future__ import annotations

from copy import deepcopy
from typing import Any, Callable

import pytest

from soc_rl.env import (
    _simulation_drift_from_raw,
    _simulation_list_from_raw,
    _simulation_metrics_from_raw,
)
from soc_rl.fake_bridge import FakeBridgeState


def _fake_with_simulation() -> tuple[FakeBridgeState, str]:
    state = FakeBridgeState()
    created = state.call(
        "battle.sim.create",
        {
            "simulation_id": "socrl-client-sim-" + "1" * 32,
            "creation_token": "socrl-client-claim-" + "1" * 64,
        },
    )
    return state, created["simulation_id"]


def _rich_decision_lease_metrics() -> dict[str, int]:
    return {
        "active_lease_count": 1,
        "active_lease_capacity": 4,
        "terminal_entry_count": 2,
        "terminal_entry_capacity": 8,
        "bound_member_count": 2,
        "bound_member_capacity": 12,
        "maximum_members_per_lease": 3,
        "high_water_active_lease_count": 2,
        "high_water_terminal_entry_count": 4,
        "high_water_bound_member_count": 6,
        "issued_lease_count": 5,
        "bound_action_set_count": 3,
        "consumed_lease_count": 2,
        "completed_execution_count": 1,
        "replayed_result_count": 7,
        "invalidated_lease_count": 2,
        "terminal_eviction_count": 2,
        "generic_rejection_count": 4,
        "resource_limit_rejection_count": 1,
        "identifier_collision_retry_count": 0,
        "execution_failure_count": 1,
        "payload_clone_failure_count": 1,
        "payload_cleanup_failure_count": 0,
    }


def test_fake_simulation_diagnostics_satisfy_strict_public_contracts() -> None:
    state, simulation_id = _fake_with_simulation()

    listing = _simulation_list_from_raw(state.call("battle.sim.list", {}))
    metrics = _simulation_metrics_from_raw(state.call("battle.sim.metrics", {}))
    drift = _simulation_drift_from_raw(
        state.call(
            "battle.sim.drift_diagnostics",
            {"simulation_id": simulation_id},
        ),
        expected_simulation_id=simulation_id,
    )

    assert listing["count"] == 1
    assert metrics["simulation_count"] == 1
    assert drift["comparable"] is True


@pytest.mark.parametrize(
    ("mutate", "error", "message"),
    [
        (lambda raw: raw.update(count=False), TypeError, "count must be an integer"),
        (lambda raw: raw.update(count="1"), TypeError, "count must be an integer"),
        (
            lambda raw: raw["simulations"][0].update(ready="true"),
            TypeError,
            "ready must be a boolean",
        ),
        (
            lambda raw: raw["simulations"].append(deepcopy(raw["simulations"][0])),
            ValueError,
            "count must equal",
        ),
        (
            lambda raw: raw["simulations"][0].update(
                ready=True, battlefield_claimed=False
            ),
            ValueError,
            "must be claimed",
        ),
    ],
)
def test_simulation_list_rejects_coercible_or_inconsistent_evidence(
    mutate: Callable[[dict[str, Any]], None],
    error: type[Exception],
    message: str,
) -> None:
    state, _ = _fake_with_simulation()
    raw = state.call("battle.sim.list", {})
    mutate(raw)

    with pytest.raises(error, match=message):
        _simulation_list_from_raw(raw)


@pytest.mark.parametrize(
    ("mutate", "error", "message"),
    [
        (
            lambda raw: raw.update(simulation_count=False),
            TypeError,
            "simulation_count must be an integer",
        ),
        (
            lambda raw: raw.update(snapshot_count="0"),
            TypeError,
            "snapshot_count must be an integer",
        ),
        (
            lambda raw: raw.update(
                active_simulation_count=0,
                cleanup_pending_simulation_count=0,
            ),
            ValueError,
            "must equal simulation_count",
        ),
        (
            lambda raw: raw.update(working_set_bytes=True),
            TypeError,
            "working_set_bytes must be an integer",
        ),
        (
            lambda raw: raw["handle_tombstones"]["sdk_engine_state"].update(
                count=9_000
            ),
            ValueError,
            "count cannot exceed capacity",
        ),
        (
            lambda raw: raw["handle_tombstones"]["sdk_simulation"].update(
                handle="secret"
            ),
            ValueError,
            "unsupported fields",
        ),
        (
            lambda raw: raw["handle_tombstones"]["sdk_legacy_snapshot"].update(
                capacity=0
            ),
            ValueError,
            "capacity must be positive",
        ),
    ],
)
def test_simulation_metrics_rejects_false_leak_evidence(
    mutate: Callable[[dict[str, Any]], None],
    error: type[Exception],
    message: str,
) -> None:
    state, _ = _fake_with_simulation()
    raw = state.call("battle.sim.metrics", {})
    mutate(raw)

    with pytest.raises(error, match=message):
        _simulation_metrics_from_raw(raw)


def test_simulation_metrics_accepts_closed_identity_and_rich_lease_registries() -> None:
    state, _ = _fake_with_simulation()
    raw = state.call("battle.sim.metrics", {})
    raw["decision_lease_registry"] = _rich_decision_lease_metrics()

    parsed = _simulation_metrics_from_raw(raw)

    identity = parsed["opaque_identity_registry"]
    leases = parsed["decision_lease_registry"]
    assert identity["accounting"] == "conservative_owned_bytes_v1"
    assert identity["issued_binding_count"] == (
        identity["active_binding_count"] + identity["retired_binding_count"]
    )
    assert leases == _rich_decision_lease_metrics()


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda raw: raw["opaque_identity_registry"].update(accounting="guess"),
            "accounting must be",
        ),
        (
            lambda raw: raw["opaque_identity_registry"]["live_authorities"].update(
                issued_binding_count=999
            ),
            "issued_binding_count must equal",
        ),
        (
            lambda raw: raw["opaque_identity_registry"]["live_authorities"].update(
                estimated_owned_bytes=0
            ),
            "conservative accounting",
        ),
        (
            lambda raw: raw["opaque_identity_registry"]["snapshots"].update(
                private_ref="tm_private"
            ),
            "unsupported fields",
        ),
        (
            lambda raw: raw["opaque_identity_registry"].update(snapshot_count=1),
            "snapshot_count must equal snapshots.count",
        ),
    ],
)
def test_simulation_metrics_rejects_malformed_identity_accounting(
    mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    state, _ = _fake_with_simulation()
    raw = state.call("battle.sim.metrics", {})
    raw["decision_lease_registry"] = _rich_decision_lease_metrics()
    mutate(raw)

    with pytest.raises((TypeError, ValueError), match=message):
        _simulation_metrics_from_raw(raw)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda leases: leases.update(active_lease_capacity=0),
            "active_lease_capacity must be positive",
        ),
        (
            lambda leases: leases.update(active_lease_count=5),
            "active_lease_count cannot exceed active_lease_capacity",
        ),
        (
            lambda leases: leases.update(maximum_members_per_lease=13),
            "maximum_members_per_lease cannot exceed bound_member_capacity",
        ),
        (
            lambda leases: leases.update(high_water_terminal_entry_count=9),
            "high_water_terminal_entry_count cannot exceed terminal_entry_capacity",
        ),
        (
            lambda leases: leases.update(high_water_bound_member_count=1),
            "bound_member_count cannot exceed high_water_bound_member_count",
        ),
        (
            lambda leases: leases.update(bound_member_count=4),
            "active leases times the per-lease limit",
        ),
        (
            lambda leases: leases.update(issued_lease_count=6),
            "issued_lease_count must equal",
        ),
        (
            lambda leases: leases.update(terminal_eviction_count=1),
            r"terminal entries \+ evictions",
        ),
        (
            lambda leases: leases.update(execution_failure_count=2),
            r"completed \+ failed executions",
        ),
        (
            lambda leases: leases.update(resource_limit_rejection_count=5),
            "resource_limit_rejection_count cannot exceed",
        ),
        (
            lambda leases: leases.update(bound_mask_owned_bytes=1),
            "unsupported fields",
        ),
        (
            lambda leases: leases.update(active_lease_count=True),
            "active_lease_count must be an integer",
        ),
    ],
)
def test_simulation_metrics_rejects_malformed_decision_lease_accounting(
    mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    state, _ = _fake_with_simulation()
    raw = state.call("battle.sim.metrics", {})
    leases = _rich_decision_lease_metrics()
    mutate(leases)
    raw["decision_lease_registry"] = leases

    with pytest.raises((TypeError, ValueError), match=message):
        _simulation_metrics_from_raw(raw)


@pytest.mark.parametrize(
    ("field", "value", "error", "message"),
    [
        ("simulation_id", "other", ValueError, "does not match"),
        ("comparable", 1, TypeError, "comparable must be a boolean"),
        ("drifted", "false", TypeError, "drifted must be a boolean or null"),
        ("current_state_hash", None, ValueError, "require both hashes"),
    ],
)
def test_drift_diagnostics_rejects_malformed_comparability_evidence(
    field: str,
    value: Any,
    error: type[Exception],
    message: str,
) -> None:
    state, simulation_id = _fake_with_simulation()
    raw = state.call(
        "battle.sim.drift_diagnostics", {"simulation_id": simulation_id}
    )
    raw[field] = value

    with pytest.raises(error, match=message):
        _simulation_drift_from_raw(raw, expected_simulation_id=simulation_id)
