from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from soc_rl.env import (
    IsolatedSimulationEnv,
    RollbackCleanupError,
    SimulationBattleEnv,
)
from soc_rl.fake_bridge import FakeBattle, FakeBridgeState


def _creation_token(payload: dict[str, Any]) -> str:
    token = payload.get("creation_token")
    assert isinstance(token, str)
    assert token.startswith("socrl-client-claim-")
    assert len(token.removeprefix("socrl-client-claim-")) == 64
    return token


def _assert_owned_destroy_call(
    call: tuple[str, dict[str, Any] | None],
    *,
    simulation_id: str,
    creation_token: str,
) -> None:
    assert call == (
        "battle.sim.destroy",
        {
            "simulation_id": simulation_id,
            "expected_creation_token": creation_token,
        },
    )


class SequenceClient:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, deepcopy(params)))
        if not self.responses:
            payload = params or {}
            if method == "battle.sim.destroy":
                return _destroyed(str(payload["simulation_id"]))
            if method == "battle.release_state":
                return {
                    "snapshot_id": payload["snapshot_id"],
                    "released": True,
                }
            if method == "battle.sim.release_state":
                return {
                    "simulation_id": payload["simulation_id"],
                    "snapshot_id": payload["snapshot_id"],
                    "released": True,
                }
            raise AssertionError(f"unexpected RPC call: {method}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        result = deepcopy(response)
        if (
            isinstance(result, dict)
            and result.get("snapshot_id") == "$requested_snapshot_id"
        ):
            result["snapshot_id"] = (params or {})["requested_snapshot_id"]
        return result


class LoseAckFakeClient:
    def __init__(self, state: FakeBridgeState, method: str) -> None:
        self.state = state
        self.method = method
        self.lost = False
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        payload = deepcopy(params or {})
        self.calls.append((method, payload))
        result = self.state.call(method, payload)
        if method == self.method and not self.lost:
            self.lost = True
            raise ConnectionError(f"lost {method} acknowledgement")
        return result


def _created(simulation_id: str = "sim-1") -> dict[str, Any]:
    return {
        "schema": "soc-isolated-sim-create/0.4.4",
        "created": True,
        "simulation_id": simulation_id,
        "simulation_battle_identifier": simulation_id,
        "source_battle_identifier": "live-1",
        "source_state_hash": "source-hash",
        "simulation_state_hash": "simulation-hash",
        "source_unchanged": True,
        "server_only": True,
        "renderer_attached": False,
        "context_frozen": True,
        "parent_subcontext_detached": True,
        "zenject_tick_detached": True,
        "zenject_late_tick_detached": True,
        "simulation_backend": "claimed-server-battle-container",
    }


def _destroyed(simulation_id: str = "sim-1") -> dict[str, Any]:
    return {
        "schema": "soc-isolated-sim-destroy/0.4.4",
        "simulation_id": simulation_id,
        "destroyed": True,
        "released_snapshots": 0,
        "source_unchanged": True,
        "source_json_unchanged": True,
        "source_bacteria_unchanged": True,
        "source_rng_unchanged": True,
    }


def _not_found(simulation_id: str = "sim-1") -> dict[str, Any]:
    return {
        "schema": "soc-isolated-sim-destroy/0.4.4",
        "simulation_id": simulation_id,
        "destroyed": False,
        "reason": "not_found",
    }


def _snapshot(*, isolated: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {
        "snapshot_id": "$requested_snapshot_id",
        "state_hash": "state-hash",
        "battle_identifier": "sim-1" if isolated else "battle-1",
    }
    if isolated:
        result["simulation_id"] = "sim-1"
    return result


def _step() -> dict[str, Any]:
    battle = FakeBattle()
    return battle.step(battle.action_set()["actions"][0])


def _branch(*, isolated: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {
        "step": _step(),
        "snapshot_id": "snapshot-1",
        "base_state_hash": "base-hash",
        "base_restored": True,
        "rng_state_restored": True,
        "presentation_suppressed": True,
    }
    if isolated:
        result.update(
            simulation_id="sim-1",
            entry_state_hash="entry-hash",
            branch_base_state_hash="base-hash",
            source_live_unchanged=True,
            source_live_json_unchanged=True,
            source_live_bacteria_unchanged=True,
            source_live_rng_unchanged=True,
            rng_semantics="fixed_hidden_rng_exact_replay",
        )
    return result


def test_create_validates_schema_boolean_and_matching_identifier():
    client = SequenceClient(_created())

    simulation = IsolatedSimulationEnv.create_from_live(  # type: ignore[arg-type]
        client, simulation_id="sim-1"
    )

    assert simulation.simulation_id == "sim-1"
    assert simulation.creation_info["created"] is True
    assert len(client.calls) == 1
    assert client.calls[0][0] == "battle.sim.create"
    assert client.calls[0][1]["simulation_id"] == "sim-1"
    _creation_token(client.calls[0][1])


def test_context_manager_requires_positive_clean_destroy_proof() -> None:
    client = SequenceClient(_created(), _not_found())

    with pytest.raises(RuntimeError, match="disappeared before clean destroy proof"):
        with IsolatedSimulationEnv.create_from_live(  # type: ignore[arg-type]
            client, simulation_id="sim-1"
        ):
            pass


@pytest.mark.parametrize(
    ("mutate", "error", "message"),
    [
        (
            lambda raw: raw.update(schema="soc-isolated-sim-create/old"),
            ValueError,
            "unsupported battle.sim.create schema",
        ),
        (
            lambda raw: raw.update(created=1),
            TypeError,
            "created must be a boolean",
        ),
        (
            lambda raw: raw.update(simulation_id=""),
            ValueError,
            "simulation_id must be non-empty",
        ),
        (
            lambda raw: raw.update(simulation_id="different"),
            ValueError,
            "does not match the requested simulation_id",
        ),
        (
            lambda raw: raw.update(reason="unexpected"),
            ValueError,
            "must not include reason",
        ),
    ],
)
def test_create_rejects_malformed_success_responses(
    mutate, error: type[Exception], message: str
) -> None:
    raw = _created()
    mutate(raw)
    client = SequenceClient(raw)

    with pytest.raises(error, match=message):
        IsolatedSimulationEnv.create_from_live(  # type: ignore[arg-type]
            client, simulation_id="sim-1"
        )


@pytest.mark.parametrize(
    ("field", "value", "error", "message"),
    [
        ("source_unchanged", False, ValueError, "source_unchanged must be true"),
        ("server_only", 1, TypeError, "server_only must be a boolean"),
        (
            "renderer_attached",
            True,
            ValueError,
            "renderer_attached must be false",
        ),
        ("context_frozen", False, ValueError, "context_frozen must be true"),
        (
            "parent_subcontext_detached",
            False,
            ValueError,
            "parent_subcontext_detached must be true",
        ),
        (
            "zenject_tick_detached",
            False,
            ValueError,
            "zenject_tick_detached must be true",
        ),
        (
            "zenject_late_tick_detached",
            False,
            ValueError,
            "zenject_late_tick_detached must be true",
        ),
        (
            "simulation_backend",
            "attached-state-restore",
            ValueError,
            "simulation_backend is unsupported",
        ),
        (
            "simulation_battle_identifier",
            "different",
            ValueError,
            "must match simulation_id",
        ),
        (
            "source_battle_identifier",
            "live battle",
            ValueError,
            "must not contain whitespace",
        ),
        (
            "source_battle_identifier",
            "sim-1",
            ValueError,
            "must differ from simulation_id",
        ),
        ("source_state_hash", 1, TypeError, "source_state_hash must be a string"),
        (
            "simulation_state_hash",
            "   ",
            ValueError,
            "simulation_state_hash must be non-empty",
        ),
    ],
)
def test_successful_create_requires_all_isolation_safety_proofs_and_cleans_up(
    field: str,
    value: Any,
    error: type[Exception],
    message: str,
) -> None:
    malformed = _created()
    malformed[field] = value
    client = SequenceClient(malformed, _destroyed())

    with pytest.raises(error, match=message):
        IsolatedSimulationEnv.create_from_live(  # type: ignore[arg-type]
            client, simulation_id="sim-1"
        )

    _assert_owned_destroy_call(
        client.calls[1],
        simulation_id="sim-1",
        creation_token=_creation_token(client.calls[0][1]),
    )


def test_create_cleanup_preserves_original_parser_error():
    malformed = _created()
    malformed["source_unchanged"] = False
    client = SequenceClient(malformed, RuntimeError("cleanup failed"))

    with pytest.raises(ValueError, match="source_unchanged must be true"):
        IsolatedSimulationEnv.create_from_live(  # type: ignore[arg-type]
            client, simulation_id="sim-1"
        )
    assert [method for method, _ in client.calls] == [
        "battle.sim.create",
        "battle.sim.destroy",
        "battle.sim.destroy",
    ]


def test_create_cleanup_failure_retains_exact_retry_authority() -> None:
    malformed = _created()
    malformed["source_unchanged"] = False
    client = SequenceClient(
        malformed,
        {**_destroyed(), "simulation_id": "wrong-target"},
        {**_destroyed(), "simulation_id": "wrong-target"},
    )

    with pytest.raises(RollbackCleanupError) as caught:
        IsolatedSimulationEnv.create_from_live(  # type: ignore[arg-type]
            client, simulation_id="sim-1"
        )

    cleanup = caught.value
    assert cleanup.resource_kind == "isolated_simulation"
    assert cleanup.resource_id == "sim-1"
    assert isinstance(cleanup.primary_error, ValueError)
    assert "source_unchanged must be true" in str(cleanup.primary_error)
    assert isinstance(cleanup.cleanup_error, ValueError)
    assert cleanup.resolved is False
    token = _creation_token(client.calls[0][1])
    for call in client.calls[1:]:
        _assert_owned_destroy_call(
            call, simulation_id="sim-1", creation_token=token
        )

    assert cleanup.retry_cleanup() is True
    assert cleanup.resolved is True
    assert cleanup.retry_cleanup() is False
    _assert_owned_destroy_call(
        client.calls[-1], simulation_id="sim-1", creation_token=token
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw.update(created=1),
        lambda raw: raw.update(simulation_id="different"),
        lambda raw: raw.update(simulation_id="sim 1"),
    ],
)
def test_create_cleanup_uses_the_caller_owned_id_not_the_response_handle(mutate) -> None:
    malformed = _created()
    mutate(malformed)
    client = SequenceClient(malformed)

    with pytest.raises((TypeError, ValueError)):
        IsolatedSimulationEnv.create_from_live(  # type: ignore[arg-type]
            client, simulation_id="sim-1"
        )
    assert [method for method, _ in client.calls] == [
        "battle.sim.create",
        "battle.sim.destroy",
    ]
    token = _creation_token(client.calls[0][1])
    _assert_owned_destroy_call(
        client.calls[1], simulation_id="sim-1", creation_token=token
    )


def test_create_lost_ack_destroys_exact_preselected_simulation_id() -> None:
    state = FakeBridgeState()
    client = LoseAckFakeClient(state, "battle.sim.create")

    with pytest.raises(ConnectionError, match="lost battle.sim.create"):
        IsolatedSimulationEnv.create_from_live(client)  # type: ignore[arg-type]

    simulation_id = client.calls[0][1]["simulation_id"]
    assert simulation_id.startswith("socrl-client-sim-")
    _assert_owned_destroy_call(
        client.calls[1],
        simulation_id=simulation_id,
        creation_token=_creation_token(client.calls[0][1]),
    )
    assert state.simulations == {}


def test_create_collision_cleanup_cannot_destroy_existing_simulation() -> None:
    state = FakeBridgeState()
    client = LoseAckFakeClient(state, "never")
    existing = IsolatedSimulationEnv.create_from_live(
        client, simulation_id="occupied"
    )
    try:
        existing_hash = state.simulations["occupied"].state_hash()
        with pytest.raises(ValueError, match="already active"):
            IsolatedSimulationEnv.create_from_live(
                client, simulation_id="occupied"
            )

        assert set(state.simulations) == {"occupied"}
        assert state.simulations["occupied"].state_hash() == existing_hash
        cleanup_method, cleanup_payload = client.calls[-1]
        assert cleanup_method == "battle.sim.destroy"
        assert cleanup_payload["simulation_id"] == "occupied"
        assert cleanup_payload["expected_creation_token"] != (
            existing._creation_token
        )
    finally:
        existing.destroy()


def test_failed_create_requires_reason_and_never_returns_a_handle():
    missing_reason = _created()
    missing_reason["created"] = False
    with pytest.raises(ValueError, match="requires a non-empty reason"):
        IsolatedSimulationEnv.create_from_live(  # type: ignore[arg-type]
            SequenceClient(missing_reason), simulation_id="sim-1"
        )

    no_capacity = _created()
    no_capacity.update(created=False, reason="no_spare_battlefield")
    with pytest.raises(RuntimeError, match="no_spare_battlefield"):
        IsolatedSimulationEnv.create_from_live(  # type: ignore[arg-type]
            SequenceClient(no_capacity), simulation_id="sim-1"
        )


@pytest.mark.parametrize(
    "simulation_id", [None, 1, True, "", "   ", " sim-1 ", "sim 1"]
)
def test_explicit_simulation_handle_requires_nonempty_string(simulation_id: Any):
    client = SequenceClient(_created())

    with pytest.raises((TypeError, ValueError)):
        IsolatedSimulationEnv(client, simulation_id)  # type: ignore[arg-type]

    assert client.calls == []


@pytest.mark.parametrize(
    ("malformed", "error", "message"),
    [
        (
            {
                **_destroyed(),
                "schema": "soc-isolated-sim-destroy/old",
            },
            ValueError,
            "unsupported battle.sim.destroy schema",
        ),
        (
            {**_destroyed(), "destroyed": "true"},
            TypeError,
            "destroyed must be a boolean",
        ),
        (
            {**_destroyed(), "simulation_id": "different"},
            ValueError,
            "does not match the owned simulation_id",
        ),
        (
            {**_destroyed(), "reason": "unexpected"},
            ValueError,
            "must not include reason",
        ),
        (
            {**_destroyed(), "destroyed": False},
            ValueError,
            "requires a non-empty reason",
        ),
        (
            {**_destroyed(), "released_snapshots": True},
            TypeError,
            "released_snapshots must be an integer",
        ),
        (
            {**_destroyed(), "released_snapshots": -1},
            ValueError,
            "released_snapshots must be >= 0",
        ),
        (
            {**_destroyed(), "source_unchanged": False},
            ValueError,
            "source_unchanged must be true",
        ),
        (
            {**_destroyed(), "source_json_unchanged": 1},
            TypeError,
            "source_json_unchanged must be a boolean",
        ),
        (
            {**_destroyed(), "source_bacteria_unchanged": False},
            ValueError,
            "source_bacteria_unchanged must be true",
        ),
        (
            {**_destroyed(), "source_rng_unchanged": False},
            ValueError,
            "source_rng_unchanged must be true",
        ),
    ],
)
def test_malformed_destroy_does_not_disable_cleanup_retry(
    malformed: dict[str, Any], error: type[Exception], message: str
) -> None:
    client = SequenceClient(malformed, _destroyed())
    simulation = IsolatedSimulationEnv(  # type: ignore[arg-type]
        client, "sim-1"
    )

    with pytest.raises(error, match=message):
        simulation.destroy()
    assert simulation._destroyed is False

    assert simulation.destroy() is True
    assert simulation._destroyed is True
    assert len(client.calls) == 2


def test_structured_destroy_failure_remains_retryable():
    failed = {
        "schema": "soc-isolated-sim-destroy/0.4.4",
        "simulation_id": "sim-1",
        "destroyed": False,
        "reason": "cleanup_pending",
    }
    client = SequenceClient(failed, _destroyed())
    simulation = IsolatedSimulationEnv(  # type: ignore[arg-type]
        client, "sim-1"
    )

    with pytest.raises(RuntimeError, match="cleanup_pending"):
        simulation.destroy()
    assert simulation._destroyed is False
    assert simulation.destroy() is True


def test_not_found_destroy_is_idempotent_and_closes_the_local_handle():
    not_found = {
        "schema": "soc-isolated-sim-destroy/0.4.4",
        "simulation_id": "sim-1",
        "destroyed": False,
        "reason": "not_found",
    }
    client = SequenceClient(not_found)
    simulation = IsolatedSimulationEnv(  # type: ignore[arg-type]
        client, "sim-1"
    )

    assert simulation.destroy() is False
    assert simulation._destroyed is True
    assert simulation.destroy() is False
    assert len(client.calls) == 1


def test_destroy_lost_ack_retries_as_owner_bound_already_absent_success() -> None:
    state = FakeBridgeState()
    setup_client = LoseAckFakeClient(state, "never")
    simulation = IsolatedSimulationEnv.create_from_live(setup_client)  # type: ignore[arg-type]
    client = LoseAckFakeClient(state, "battle.sim.destroy")
    simulation.client = client  # type: ignore[assignment]

    with pytest.raises(ConnectionError, match="lost battle.sim.destroy"):
        simulation.destroy()
    assert simulation._destroyed is False
    assert simulation.destroy() is True
    assert simulation._destroyed is True
    assert client.calls[0][1] == client.calls[1][1]
    assert state.simulations == {}


def test_fake_unknown_destroy_reports_authoritative_not_found_reason():
    result = FakeBridgeState().call(
        "battle.sim.destroy",
        {
            "simulation_id": "missing-sim",
            "expected_creation_token": "socrl-client-claim-" + "0" * 64,
        },
    )

    assert result["destroyed"] is False
    assert result["reason"] == "not_found"


def test_attached_release_state_is_strict_and_retryable_after_malformed_reply():
    malformed = {"snapshot_id": "snapshot-1", "released": "false"}
    valid = {
        "snapshot_id": "snapshot-1",
        "released": False,
        "reason": "not_found",
    }
    client = SequenceClient(malformed, valid)
    simulation = SimulationBattleEnv(client)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="released must be a boolean"):
        simulation.release_state("snapshot-1")
    assert simulation.release_state("snapshot-1") is False
    assert len(client.calls) == 2


def test_isolated_release_state_validates_snapshot_and_simulation_ownership():
    wrong_snapshot = {
        "snapshot_id": "other",
        "simulation_id": "sim-1",
        "released": True,
    }
    wrong_simulation = {
        "snapshot_id": "snapshot-1",
        "simulation_id": "other",
        "released": True,
    }
    valid = {
        "snapshot_id": "snapshot-1",
        "simulation_id": "sim-1",
        "released": True,
    }
    client = SequenceClient(wrong_snapshot, wrong_simulation, valid)
    simulation = IsolatedSimulationEnv(  # type: ignore[arg-type]
        client, "sim-1"
    )

    with pytest.raises(ValueError, match="requested snapshot_id"):
        simulation.release_state("snapshot-1")
    with pytest.raises(ValueError, match="owned simulation_id"):
        simulation.release_state("snapshot-1")
    assert simulation.release_state("snapshot-1") is True


def test_save_state_validates_required_fields_and_preserves_optional_payload():
    attached_raw = _snapshot()
    attached_raw["payload"] = {"opaque": [1, True, None]}
    attached = SimulationBattleEnv(  # type: ignore[arg-type]
        SequenceClient(attached_raw)
    )
    attached_snapshot = attached.save_state(include_payload=True)
    assert attached_snapshot.snapshot_id.startswith("socrl-client-snapshot-")
    assert attached_snapshot.payload == {"opaque": [1, True, None]}

    isolated_raw = _snapshot(isolated=True)
    isolated = IsolatedSimulationEnv(  # type: ignore[arg-type]
        SequenceClient(isolated_raw), "sim-1"
    )
    isolated_snapshot = isolated.save_state()
    assert isolated_snapshot.snapshot_id.startswith("socrl-client-snapshot-")
    assert isolated_snapshot.payload is None


@pytest.mark.parametrize("raw", [None, [], "snapshot"])
def test_save_state_requires_response_mapping(raw: Any) -> None:
    env = SimulationBattleEnv(SequenceClient(raw))  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="save_state result must be an object"):
        env.save_state()


@pytest.mark.parametrize(
    ("field", "value", "error", "message"),
    [
        ("snapshot_id", 1, TypeError, "snapshot_id must be a string"),
        ("snapshot_id", "snapshot 1", ValueError, "must not contain whitespace"),
        ("state_hash", 1, TypeError, "state_hash must be a string"),
        (
            "battle_identifier",
            False,
            TypeError,
            "battle_identifier must be a string",
        ),
        (
            "battle_identifier",
            "battle 1",
            ValueError,
            "battle_identifier must not contain whitespace",
        ),
    ],
)
def test_save_state_rejects_coercible_or_invalid_required_fields(
    field: str,
    value: Any,
    error: type[Exception],
    message: str,
) -> None:
    raw = _snapshot()
    raw[field] = value
    client = SequenceClient(raw)
    env = SimulationBattleEnv(client)  # type: ignore[arg-type]

    with pytest.raises(error, match=message):
        env.save_state()


def test_isolated_save_state_requires_matching_simulation_id():
    raw = _snapshot(isolated=True)
    raw["simulation_id"] = "sim-2"
    cleanup = {
        "snapshot_id": "snapshot-1",
        "simulation_id": "sim-1",
        "released": True,
    }
    client = SequenceClient(raw, cleanup)
    env = IsolatedSimulationEnv(client, "sim-1")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="owned simulation_id"):
        env.save_state()
    requested_snapshot_id = client.calls[0][1]["requested_snapshot_id"]
    assert client.calls[1] == (
        "battle.sim.release_state",
        {"simulation_id": "sim-1", "snapshot_id": requested_snapshot_id},
    )


def test_isolated_save_state_requires_matching_battle_identifier():
    raw = _snapshot(isolated=True)
    raw["battle_identifier"] = "sim-2"
    client = SequenceClient(raw, {})
    env = IsolatedSimulationEnv(client, "sim-1")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="battle_identifier.*owned simulation_id"):
        env.save_state()


def test_malformed_save_response_with_valid_handle_gets_best_effort_cleanup():
    malformed = _snapshot()
    malformed["state_hash"] = 7
    cleanup = {"snapshot_id": "snapshot-1", "released": True}
    client = SequenceClient(malformed, cleanup)
    env = SimulationBattleEnv(client)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="state_hash must be a string"):
        env.save_state()
    requested_snapshot_id = client.calls[0][1]["requested_snapshot_id"]
    assert client.calls[1] == (
        "battle.release_state",
        {"snapshot_id": requested_snapshot_id},
    )


def test_attached_save_lost_ack_releases_exact_caller_owned_snapshot() -> None:
    state = FakeBridgeState()
    client = LoseAckFakeClient(state, "battle.save_state")
    env = SimulationBattleEnv(client)  # type: ignore[arg-type]

    with pytest.raises(ConnectionError, match="lost battle.save_state"):
        env.save_state()
    requested_snapshot_id = client.calls[0][1]["requested_snapshot_id"]
    assert client.calls[1] == (
        "battle.release_state",
        {"snapshot_id": requested_snapshot_id},
    )
    assert state.battle.snapshots == {}
    with pytest.raises(ValueError, match="already been issued"):
        state.call(
            "battle.save_state",
            {
                "include_payload": False,
                "requested_snapshot_id": requested_snapshot_id,
            },
        )


def test_isolated_save_lost_ack_releases_exact_caller_owned_snapshot() -> None:
    state = FakeBridgeState()
    setup_client = LoseAckFakeClient(state, "never")
    env = IsolatedSimulationEnv.create_from_live(setup_client)  # type: ignore[arg-type]
    client = LoseAckFakeClient(state, "battle.sim.save_state")
    env.client = client  # type: ignore[assignment]
    try:
        with pytest.raises(ConnectionError, match="lost battle.sim.save_state"):
            env.save_state()
        requested_snapshot_id = client.calls[0][1]["requested_snapshot_id"]
        assert client.calls[1] == (
            "battle.sim.release_state",
            {
                "simulation_id": env.simulation_id,
                "snapshot_id": requested_snapshot_id,
            },
        )
        assert state.simulations[env.simulation_id].snapshots == {}
    finally:
        env.destroy()


def test_attached_snapshot_release_lost_ack_is_idempotent_via_tombstone() -> None:
    state = FakeBridgeState()
    setup = LoseAckFakeClient(state, "never")
    env = SimulationBattleEnv(setup)  # type: ignore[arg-type]
    snapshot = env.save_state()
    client = LoseAckFakeClient(state, "battle.release_state")
    env.client = client  # type: ignore[assignment]

    with pytest.raises(ConnectionError, match="lost battle.release_state"):
        env.release_state(snapshot.snapshot_id)
    assert env.release_state(snapshot.snapshot_id) is True
    assert client.calls[0][1] == client.calls[1][1]


def test_isolated_snapshot_release_lost_ack_is_idempotent_via_tombstone() -> None:
    state = FakeBridgeState()
    setup = LoseAckFakeClient(state, "never")
    env = IsolatedSimulationEnv.create_from_live(setup)  # type: ignore[arg-type]
    snapshot = env.save_state()
    client = LoseAckFakeClient(state, "battle.sim.release_state")
    env.client = client  # type: ignore[assignment]
    try:
        with pytest.raises(ConnectionError, match="lost battle.sim.release_state"):
            env.release_state(snapshot.snapshot_id)
        assert env.release_state(snapshot.snapshot_id) is True
        assert client.calls[0][1] == client.calls[1][1]
    finally:
        env.destroy()


@pytest.mark.parametrize("include_payload", [0, 1, "false", None])
def test_save_state_requires_exact_include_payload_boolean(
    include_payload: Any,
) -> None:
    client = SequenceClient(_snapshot())
    env = SimulationBattleEnv(client)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="include_payload must be a boolean"):
        env.save_state(include_payload=include_payload)
    assert client.calls == []


@pytest.mark.parametrize("response", [None, [], "observation"])
def test_load_state_requires_observation_mapping(response: Any) -> None:
    for env in (
        SimulationBattleEnv(SequenceClient(response)),  # type: ignore[arg-type]
        IsolatedSimulationEnv(  # type: ignore[arg-type]
            SequenceClient(response), "sim-1"
        ),
    ):
        with pytest.raises(TypeError, match="load_state result must be an object"):
            env.load_state("snapshot-1")


@pytest.mark.parametrize("snapshot_id", [1, True, "", "snapshot 1", "snap\t1"])
def test_snapshot_operations_reject_non_string_or_whitespace_handles(
    snapshot_id: Any,
) -> None:
    for env in (
        SimulationBattleEnv(SequenceClient()),  # type: ignore[arg-type]
        IsolatedSimulationEnv(SequenceClient(), "sim-1"),  # type: ignore[arg-type]
    ):
        with pytest.raises((TypeError, ValueError)):
            env.load_state(snapshot_id)
        with pytest.raises((TypeError, ValueError)):
            env.release_state(snapshot_id)
        with pytest.raises((TypeError, ValueError)):
            env.simulate_step(snapshot_id, {})
        assert env.client.calls == []


def test_attached_branch_requires_matching_snapshot_id():
    raw = _branch()
    raw["snapshot_id"] = "snapshot-2"
    env = SimulationBattleEnv(SequenceClient(raw))  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="requested snapshot_id"):
        env.simulate_step("snapshot-1", FakeBattle().legal_actions()[0])


def test_isolated_branch_requires_matching_simulation_id_and_source_flag():
    wrong_owner = _branch(isolated=True)
    wrong_owner["simulation_id"] = "sim-2"
    missing_source_flag = _branch(isolated=True)
    missing_source_flag.pop("source_live_unchanged")
    client = SequenceClient(wrong_owner, missing_source_flag)
    env = IsolatedSimulationEnv(client, "sim-1")  # type: ignore[arg-type]
    action = FakeBattle().legal_actions()[0]

    with pytest.raises(ValueError, match="owned simulation_id"):
        env.simulate_step("snapshot-1", action)
    with pytest.raises(ValueError, match="source_live_unchanged"):
        env.simulate_step("snapshot-1", action)


@pytest.mark.parametrize(
    ("isolated", "field"),
    [
        (False, "base_restored"),
        (False, "rng_state_restored"),
        (False, "presentation_suppressed"),
        (True, "base_restored"),
        (True, "rng_state_restored"),
        (True, "presentation_suppressed"),
        (True, "source_live_unchanged"),
    ],
)
def test_branch_safety_proofs_must_be_literal_true(
    isolated: bool, field: str
) -> None:
    raw = _branch(isolated=isolated)
    raw[field] = False
    client = SequenceClient(raw)
    env = (
        IsolatedSimulationEnv(client, "sim-1")
        if isolated
        else SimulationBattleEnv(client)
    )

    with pytest.raises(ValueError, match=rf"{field} must be true"):
        env.simulate_step(
            "snapshot-1", FakeBattle().legal_actions()[0]
        )


@pytest.mark.parametrize("include_debug_state", [0, 1, "false", None])
def test_branch_requires_exact_include_debug_state_boolean(
    include_debug_state: Any,
) -> None:
    client = SequenceClient(_branch())
    env = SimulationBattleEnv(client)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="include_debug_state must be a boolean"):
        env.simulate_step(
            "snapshot-1",
            FakeBattle().legal_actions()[0],
            include_debug_state=include_debug_state,
        )
    assert client.calls == []


def test_fake_snapshot_contracts_work_on_attached_and_isolated_paths():
    bridge = FakeBridgeState()
    attached = SimulationBattleEnv(bridge)  # type: ignore[arg-type]
    attached_snapshot = attached.save_state()
    attached_result = attached.simulate_step(
        attached_snapshot.snapshot_id,
        bridge.battle.legal_actions()[0],
    )
    assert attached_result.accepted is True
    assert attached.release_state(attached_snapshot.snapshot_id) is True

    isolated = IsolatedSimulationEnv.create_from_live(bridge)  # type: ignore[arg-type]
    isolated_snapshot = isolated.save_state()
    isolated_result = isolated.simulate_step(
        isolated_snapshot.snapshot_id,
        isolated.legal_actions()[0],
    )
    assert isolated_result.accepted is True
    assert isolated.release_state(isolated_snapshot.snapshot_id) is True
    assert isolated.destroy() is True
