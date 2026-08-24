from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

import soc_rl
from soc_rl.benchmark_runtime import (
    FIXTURE_BENCHMARK_MATCH_FACTORY_NAME,
    FIXTURE_BENCHMARK_MATCH_FACTORY_VERSION,
    FixtureBenchmarkMatchFactory,
)
from soc_rl.benchmarks import BenchmarkMatchRequest
from soc_rl.fake_bridge import FakeBridgeState
from soc_rl.fixtures import (
    FIXTURE_BUILT_IN_AI,
    FIXTURE_DEBUG_CHEATS,
    FIXTURE_EXECUTION_BACKEND,
    FIXTURE_INITIAL_ESSENCE,
    FIXTURE_READY_STATE,
    FIXTURE_RNG_SEMANTICS,
    FIXTURE_SCHEMA,
    fixture_descriptor_digest,
)


class _DirectClient:
    def __init__(self, state: FakeBridgeState) -> None:
        self.state = state

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return self.state.call(method, dict(params or {}))

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        assert sensitive_fields.issubset(params)
        return self.state.call(method, dict(params))


def _fixture(state: FakeBridgeState) -> dict[str, Any]:
    map_name = "CombatGod_Core"
    relative_path = "benchmarks/CombatGod_Core.bytes"
    map_digest = state.fixture_map_sha256("local_editor", "Battle", relative_path)
    return {
        "schema": FIXTURE_SCHEMA,
        "fixture_id": map_name,
        "runtime": {
            "game_version": "fake-game/1",
            "unity_version": "fake-unity/1",
            "content_profile": "Releasable",
        },
        "map": {
            "source": "local_editor",
            "level_type": "Battle",
            "relative_path": relative_path,
            "content_sha256": map_digest,
        },
        "execution": {
            "backend": FIXTURE_EXECUTION_BACKEND,
            "rng_semantics": FIXTURE_RNG_SEMANTICS,
            "battle_rng_seed": 17,
            "unity_rng_seed": 29,
            "battle_location": {"x": 4, "y": 8},
            "mode": {
                "game_mode": "Battle",
                "battle_mode": "Battle_vs_Hotseat",
                "quick_battle": False,
                "replay": False,
                "campaign": False,
            },
            "setup": {
                "ready_state": FIXTURE_READY_STATE,
                "initial_essence": FIXTURE_INITIAL_ESSENCE,
                "built_in_ai": FIXTURE_BUILT_IN_AI,
                "debug_cheats": FIXTURE_DEBUG_CHEATS,
            },
        },
        "teams": [
            {
                "side": "attacker",
                "name": "Attacker",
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
                "name": "Defender",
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


def _request(state: FakeBridgeState) -> BenchmarkMatchRequest:
    fixture = _fixture(state)
    return BenchmarkMatchRequest(
        suite_id="core-v1",
        match_id="match-01",
        fixture_descriptor=fixture,
        fixture_descriptor_sha256=fixture_descriptor_digest(fixture),
        battle_rng_seed=17,
        unity_rng_seed=29,
    )


def test_fixture_match_factory_owns_real_fixture_path_and_exact_cleanup() -> None:
    state = FakeBridgeState()
    factory = FixtureBenchmarkMatchFactory(_DirectClient(state))  # type: ignore[arg-type]

    session = factory.open_match(_request(state))

    assert factory.component.to_dict() == {
        "name": FIXTURE_BENCHMARK_MATCH_FACTORY_NAME,
        "version": FIXTURE_BENCHMARK_MATCH_FACTORY_VERSION,
    }
    assert session.environment.simulation_id in state.simulations
    observation = session.environment.observe()
    assert (
        session.role_bindings.attacker_team_ref
        == observation["battle"]["attacking_team_ref"]
    )
    assert (
        session.role_bindings.defender_team_ref
        == observation["battle"]["defending_team_ref"]
    )
    assert session.receipt.role_bindings == session.role_bindings
    assert not hasattr(session, "attacker_team_id")
    assert not hasattr(session.receipt, "attacker_team_id")
    assert session.receipt.fixture_id == "CombatGod_Core"
    assert session.receipt.battle_rng_seed == 17
    assert session.receipt.unity_rng_seed == 29
    assert session.receipt.backend_component.name == "fake"
    assert session.receipt.server_only is True
    assert session.receipt.renderer_created is False

    simulation_id = session.environment.simulation_id
    session.close()
    assert simulation_id not in state.simulations
    assert session.closed is True
    session.close()
    assert simulation_id not in state.simulations


def test_fixture_match_factory_rejects_non_request_before_bridge_mutation() -> None:
    state = FakeBridgeState()
    factory = FixtureBenchmarkMatchFactory(_DirectClient(state))  # type: ignore[arg-type]
    before = set(state.simulations)

    with pytest.raises(TypeError, match="BenchmarkMatchRequest"):
        factory.open_match({})  # type: ignore[arg-type]

    assert set(state.simulations) == before


def test_fixture_match_factory_create_failure_leaves_no_simulation() -> None:
    state = FakeBridgeState()
    state.fixture_create_failure_stage = "after_publication"
    factory = FixtureBenchmarkMatchFactory(_DirectClient(state))  # type: ignore[arg-type]
    before = set(state.simulations)

    with pytest.raises(RuntimeError, match="injected fixture failure"):
        factory.open_match(_request(state))

    assert set(state.simulations) == before


def test_fixture_match_factory_validates_client_surface() -> None:
    with pytest.raises(TypeError, match=r"client\.call"):
        FixtureBenchmarkMatchFactory(object())  # type: ignore[arg-type]


def test_fixture_match_factory_is_part_of_the_typed_public_api() -> None:
    assert soc_rl.FixtureBenchmarkMatchFactory is FixtureBenchmarkMatchFactory
    assert "FixtureBenchmarkMatchFactory" in soc_rl.__all__
    assert "FixtureMatchOpenCleanupError" in soc_rl.__all__
