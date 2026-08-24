from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

import pytest

from soc_rl.env import IsolatedSimulationEnv
from soc_rl.fake_bridge import FakeBridgeState
from soc_rl.fixtures import (
    FIXTURE_EXECUTION_SCHEMA,
    FIXTURE_SCHEMA,
    fixture_descriptor_digest,
    fixture_rpc_payload,
    validate_fixture_create_failure,
)


class _Client:
    def __init__(self, state: FakeBridgeState) -> None:
        self.state = state
        self.calls: list[tuple[str, dict]] = []

    def call(self, method, params=None):
        payload = deepcopy(dict(params or {}))
        self.calls.append((method, payload))
        return self.state.call(method, payload)

    def call_private(self, method, params, *, sensitive_fields):
        payload = deepcopy(dict(params))
        assert sensitive_fields
        self.calls.append((method, payload))
        return self.state.call(method, payload)


def _semantic_alias_normalized(
    observation: Mapping[str, Any],
) -> dict[str, Any]:
    """Alias refs by public definition order, never by their opaque bytes."""

    owned = deepcopy(dict(observation))
    aliases: dict[str, str] = {}
    role_by_team_ref = {
        team["team_ref"]: team["role"] for team in owned["teams"]
    }
    for team_ref, role in role_by_team_ref.items():
        aliases[team_ref] = f"team:{role}"
    for commander in owned["commanders"]:
        aliases[commander["commander_ref"]] = (
            f"commander:{role_by_team_ref[commander['team_ref']]}"
        )
    troop_count_by_role = {"attacker": 0, "defender": 0}
    for troop in owned["troops"]:
        role = role_by_team_ref[troop["team_ref"]]
        index = troop_count_by_role[role]
        troop_count_by_role[role] += 1
        aliases[troop["troop_ref"]] = f"troop:{role}:{index}"
    for index, entity in enumerate(owned["map_entities"]):
        aliases[entity["map_entity_ref"]] = f"entity:{index}"

    def replace(value: object) -> object:
        if type(value) is str:
            return aliases.get(value, value)
        if isinstance(value, list):
            return [replace(child) for child in value]
        if isinstance(value, dict):
            return {key: replace(child) for key, child in value.items()}
        return value

    normalized = replace(owned)
    assert isinstance(normalized, dict)
    return normalized

def _fixture(state: FakeBridgeState) -> dict:
    relative_path = "regressions/FakeCore.bytes"
    return {
        "schema": FIXTURE_SCHEMA,
        "fixture_id": "FakeCore",
        "runtime": {
            "game_version": "fake-game/1",
            "unity_version": "fake-unity/1",
            "content_profile": "Releasable",
        },
        "map": {
            "source": "local_editor",
            "level_type": "Battle",
            "relative_path": relative_path,
            "content_sha256": state.fixture_map_sha256(
                "local_editor", "Battle", relative_path
            ),
        },
        "execution": {
            "backend": "isolated_server_only",
            "rng_semantics": "fixed_hidden_rng_exact_replay",
            "battle_rng_seed": -17,
            "unity_rng_seed": 29,
            "battle_location": {"x": 4, "y": 8},
            "setup": {
                "ready_state": "first_decision",
                "initial_essence": "normal_battle_generation",
                "built_in_ai": "disabled",
                "debug_cheats": "forbidden",
            },
            "mode": {
                "game_mode": "Battle",
                "battle_mode": "Battle_vs_Hotseat",
                "quick_battle": False,
                "replay": False,
                "campaign": False,
            },
        },
        "teams": [
            {
                "side": "attacker",
                "name": "Alpha",
                "faction_index": 1,
                "commander": {"name": "Cecilia"},
                "troops": [
                    {
                        "faction_index": 1,
                        "unit_index": 0,
                        "size": 20,
                        "upgrade_type": "vanilla",
                        "spawnpoint_id": 0,
                    }
                ],
            },
            {
                "side": "defender",
                "name": "Beta",
                "faction_index": 2,
                "commander": {"name": "Roderick"},
                "troops": [
                    {
                        "faction_index": 2,
                        "unit_index": 0,
                        "size": 15,
                        "upgrade_type": "vanilla",
                        "spawnpoint_id": 0,
                    }
                ],
            },
        ],
    }


def test_fake_fixture_probe_create_receipt_and_explicit_lifecycle():
    state = FakeBridgeState()
    client = _Client(state)
    fixture = _fixture(state)

    probe = IsolatedSimulationEnv.probe_fixture(client, fixture)
    assert probe["compatible"] is True
    assert probe["status"] == "verified_fake_only"
    assert probe["map"]["raw_content_sha256"] == fixture["map"]["content_sha256"]

    env = IsolatedSimulationEnv.create_fixture(
        client, fixture, simulation_id="owned-fixture"
    )
    assert env.creation_info["schema"] == FIXTURE_EXECUTION_SCHEMA
    assert env.creation_info["fixture_descriptor_sha256"] == fixture_descriptor_digest(
        fixture
    )
    assert env.creation_info["server_only"] is True
    assert env.creation_info["renderer_created"] is False
    assert env.creation_info["qualification_required"] is True
    assert [team["name"] for team in env.observe()["teams"]] == ["Alpha", "Beta"]
    assert env.destroy() is True
    assert state.simulations == {}


def test_fake_fixture_repeated_roots_are_policy_equal_but_separately_owned():
    state = FakeBridgeState()
    client = _Client(state)
    fixture = _fixture(state)
    first = IsolatedSimulationEnv.create_fixture(client, fixture)
    second = IsolatedSimulationEnv.create_fixture(client, fixture)
    try:
        assert first.simulation_id != second.simulation_id
        first_observation = first.observe()
        second_observation = second.observe()
        assert first_observation != second_observation
        assert _semantic_alias_normalized(first_observation) == (
            _semantic_alias_normalized(second_observation)
        )
    finally:
        first.destroy()
        second.destroy()


@pytest.mark.parametrize("missing_field", ["simulation_id", "creation_token"])
def test_fake_fixture_create_requires_caller_claim_fields(missing_field: str) -> None:
    state = FakeBridgeState()
    payload = fixture_rpc_payload(_fixture(state))
    payload.update(
        {
            "simulation_id": "fixture-required-claim",
            "creation_token": "socrl-client-claim-" + "1" * 64,
        }
    )
    payload.pop(missing_field)

    with pytest.raises(ValueError, match="unsupported or missing fields"):
        state.call("battle.fixture.create", payload)

    assert state.simulations == {}


def test_fixture_payload_and_receipt_are_deeply_detached_from_caller_mutation():
    state = FakeBridgeState()
    fixture = _fixture(state)
    payload = fixture_rpc_payload(fixture)
    original_digest = payload["fixture_descriptor_sha256"]
    fixture["teams"][0]["name"] = "caller-mutated"
    assert payload["fixture"]["teams"][0]["name"] == "Alpha"
    assert payload["fixture_descriptor_sha256"] == original_digest

    original = _fixture(state)
    env = IsolatedSimulationEnv.create_fixture(_Client(state), original)
    try:
        original["teams"][0]["name"] = "mutated-after-create"
        original["execution"]["battle_rng_seed"] = 999
        assert env.creation_info["teams"][0]["name"] == "Alpha"
        assert env.creation_info["rng"]["battle_rng_seed"] == -17
    finally:
        env.destroy()


def test_fixture_create_failure_after_publication_cleans_and_tombstones_id():
    state = FakeBridgeState()
    fixture = _fixture(state)
    state.fixture_create_failure_stage = "after_publication"
    with pytest.raises(RuntimeError, match="after publication"):
        IsolatedSimulationEnv.create_fixture(
            _Client(state), fixture, simulation_id="failed-fixture"
        )
    assert state.simulations == {}
    state.fixture_create_failure_stage = None
    with pytest.raises(ValueError, match="already been issued"):
        IsolatedSimulationEnv.create_fixture(
            _Client(state), fixture, simulation_id="failed-fixture"
        )


def test_custom_id_no_spare_attempt_is_reserved_before_delayed_cleanup() -> None:
    state = FakeBridgeState()
    fixture = _fixture(state)
    simulation_id = "custom-no-spare-fixture"
    state.fixture_create_failure_stage = "no_spare_after_reservation"
    client = _Client(state)

    with pytest.raises(RuntimeError, match="no_spare_battlefield"):
        IsolatedSimulationEnv.create_fixture(
            client, fixture, simulation_id=simulation_id
        )

    assert state.simulations == {}
    creation_token = client.calls[0][1]["creation_token"]
    delayed_cleanup = state.call(
        "battle.sim.destroy",
        {
            "simulation_id": simulation_id,
            "expected_creation_token": creation_token,
        },
    )
    assert delayed_cleanup == {
        "schema": "soc-isolated-sim-destroy/0.4.4",
        "simulation_id": simulation_id,
        "destroyed": False,
        "reason": "already_absent",
    }
    state.fixture_create_failure_stage = None
    with pytest.raises(ValueError, match="already been issued"):
        IsolatedSimulationEnv.create_fixture(
            _Client(state), fixture, simulation_id=simulation_id
        )


def test_malformed_published_receipt_is_destroyed_by_python_owner():
    state = FakeBridgeState()
    fixture = _fixture(state)

    class _MalformedClient(_Client):
        def call(self, method, params=None):
            result = super().call(method, params)
            if method == "battle.fixture.create":
                result["unknown"] = True
            return result

    with pytest.raises(ValueError, match="unknown"):
        IsolatedSimulationEnv.create_fixture(_MalformedClient(state), fixture)
    assert state.simulations == {}


def test_fixture_create_lost_ack_destroys_exact_preselected_id() -> None:
    state = FakeBridgeState()
    fixture = _fixture(state)

    class _LostAckClient(_Client):
        def __init__(self, bridge_state: FakeBridgeState) -> None:
            super().__init__(bridge_state)
            self.calls: list[tuple[str, dict]] = []
            self.lost = False

        def call(self, method, params=None):
            payload = deepcopy(dict(params or {}))
            self.calls.append((method, payload))
            result = self.state.call(method, payload)
            if method == "battle.fixture.create" and not self.lost:
                self.lost = True
                raise ConnectionError("lost fixture create acknowledgement")
            return result

    client = _LostAckClient(state)
    with pytest.raises(ConnectionError, match="lost fixture create"):
        IsolatedSimulationEnv.create_fixture(client, fixture)
    simulation_id = client.calls[0][1]["simulation_id"]
    assert simulation_id.startswith("socrl-client-sim-")
    creation_token = client.calls[0][1]["creation_token"]
    assert creation_token.startswith("socrl-client-claim-")
    assert client.calls[1] == (
        "battle.sim.destroy",
        {
            "simulation_id": simulation_id,
            "expected_creation_token": creation_token,
        },
    )
    assert state.simulations == {}


def test_fixture_collision_cleanup_cannot_destroy_existing_simulation() -> None:
    state = FakeBridgeState()
    fixture = _fixture(state)
    client = _Client(state)
    existing = IsolatedSimulationEnv.create_fixture(
        client, fixture, simulation_id="occupied-fixture"
    )
    try:
        existing_hash = state.simulations[existing.simulation_id].state_hash()
        with pytest.raises(ValueError, match="already active"):
            IsolatedSimulationEnv.create_fixture(
                client, fixture, simulation_id=existing.simulation_id
            )

        assert set(state.simulations) == {existing.simulation_id}
        assert state.simulations[existing.simulation_id].state_hash() == existing_hash
        cleanup_method, cleanup_payload = client.calls[-1]
        assert cleanup_method == "battle.sim.destroy"
        assert cleanup_payload["simulation_id"] == existing.simulation_id
        assert cleanup_payload["expected_creation_token"] != (
            existing._creation_token
        )
    finally:
        existing.destroy()


def test_fixture_receipts_distinguish_team_and_homogeneous_troop_factions() -> None:
    state = FakeBridgeState()
    fixture = _fixture(state)
    fixture["teams"][0]["troops"][0]["faction_index"] = 3
    client = _Client(state)

    probe = IsolatedSimulationEnv.probe_fixture(client, fixture)
    assert probe["teams"][0]["faction_index"] == 1
    assert probe["teams"][0]["troop_faction_indices"] == [3]
    env = IsolatedSimulationEnv.create_fixture(client, fixture)
    try:
        assert env.creation_info["teams"][0]["faction_index"] == 1
        assert env.creation_info["teams"][0]["troop_faction_indices"] == [3]
    finally:
        env.destroy()


def test_fixture_requests_and_failure_reasons_are_closed():
    state = FakeBridgeState()
    fixture = _fixture(state)
    payload = fixture_rpc_payload(fixture)
    payload["unknown"] = True
    with pytest.raises(ValueError, match="unsupported or missing"):
        state.call("battle.fixture.probe", payload)

    failure = {
        "schema": FIXTURE_EXECUTION_SCHEMA,
        "created": False,
        "reason": "invented_reason",
        "fixture_id": fixture["fixture_id"],
        "fixture_descriptor_sha256": fixture_descriptor_digest(fixture),
        "simulation_id": None,
        "qualification_required": True,
    }
    with pytest.raises(ValueError, match="supported fixture runtime reason"):
        validate_fixture_create_failure(failure, deepcopy(fixture))

    failure["reason"] = "map_changed_during_read"
    validate_fixture_create_failure(failure, deepcopy(fixture))


def test_probe_reports_runtime_and_raw_map_mismatches_without_allocating():
    state = FakeBridgeState()
    client = _Client(state)
    fixture = _fixture(state)
    fixture["runtime"]["game_version"] = "different"
    fixture["map"]["content_sha256"] = "a" * 64
    probe = IsolatedSimulationEnv.probe_fixture(client, fixture)
    assert probe["compatible"] is False
    assert probe["status"] == "unavailable"
    assert probe["reasons"] == [
        "runtime_identity_mismatch",
        "map_digest_mismatch",
    ]
    assert state.simulations == {}
