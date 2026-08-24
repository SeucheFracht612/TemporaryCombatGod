from __future__ import annotations

import json
from copy import deepcopy

import pytest

from soc_rl.fixtures import (
    FIXTURE_BUILT_IN_AI,
    FIXTURE_DEBUG_CHEATS,
    FIXTURE_CAMPAIGN,
    FIXTURE_EXECUTION_BACKEND,
    FIXTURE_INITIAL_ESSENCE,
    FIXTURE_GAME_MODE,
    FIXTURE_QUICK_BATTLE,
    FIXTURE_READY_STATE,
    FIXTURE_REPLAY,
    FIXTURE_RNG_SEMANTICS,
    FIXTURE_SCHEMA,
    fixture_descriptor_digest,
    load_fixture_descriptor,
    validate_fixture_descriptor,
)


def _fixture() -> dict:
    return {
        "schema": FIXTURE_SCHEMA,
        "fixture_id": "CombatGod_Core",
        "runtime": {
            "game_version": "1.10.4",
            "unity_version": "2022.3.67f2",
            "content_profile": "Releasable",
        },
        "map": {
            "source": "local_editor",
            "level_type": "Battle",
            "relative_path": "CombatGod_Core.bytes",
            "content_sha256": "a" * 64,
        },
        "execution": {
            "backend": FIXTURE_EXECUTION_BACKEND,
            "rng_semantics": FIXTURE_RNG_SEMANTICS,
            "battle_rng_seed": 17,
            "unity_rng_seed": 29,
            "battle_location": {"x": 4, "y": 8},
            "mode": {
                "game_mode": FIXTURE_GAME_MODE,
                "battle_mode": "Battle_vs_Hotseat",
                "quick_battle": FIXTURE_QUICK_BATTLE,
                "replay": FIXTURE_REPLAY,
                "campaign": FIXTURE_CAMPAIGN,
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
                "name": "CombatGod Attacker",
                "faction_index": 1,
                "commander": {"name": "Cecilia"},
                "troops": [
                    {
                        "faction_index": 1,
                        "unit_index": 0,
                        "size": 20,
                        "upgrade_type": "vanilla",
                        "spawnpoint_id": 0,
                    },
                    {
                        "faction_index": 1,
                        "unit_index": 1,
                        "size": 10,
                        "upgrade_type": "upgraded",
                        "spawnpoint_id": 1,
                    },
                ],
            },
            {
                "side": "defender",
                "name": "CombatGod Defender",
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


def test_fixture_descriptor_is_closed_and_deterministically_identified():
    fixture = _fixture()

    validate_fixture_descriptor(fixture)
    digest = fixture_descriptor_digest(fixture)

    reordered = json.loads(json.dumps(fixture, sort_keys=True))
    assert fixture_descriptor_digest(reordered) == digest
    assert len(digest) == 64

    renamed = deepcopy(fixture)
    renamed["teams"][0]["name"] = "Different visible attacker"
    assert fixture_descriptor_digest(renamed) != digest


@pytest.mark.parametrize(
    ("path", "value", "error"),
    [
        (("schema",), "soc-battle-fixture/2", "schema"),
        (("fixture_id",), "Core Fixture", "whitespace or control"),
        (("map", "source"), "absolute_path", "local_editor.*internal"),
        (("runtime", "content_profile"), "Future", "unsupported.*content_profile"),
        (("map", "relative_path"), "../Core.bytes", "dot.*segment"),
        (("map", "content_sha256"), "A" * 64, "lowercase.*SHA-256"),
        (("execution", "backend"), "rendered_live", "isolated_server_only"),
        (("execution", "rng_semantics"), "competitive", "fixed_hidden_rng"),
        (("execution", "battle_rng_seed"), 2**31, "signed 32-bit"),
        (("execution", "mode", "game_mode"), "Adventure", "Battle"),
        (("execution", "mode", "battle_mode"), "Unknown", "unsupported.*battle_mode"),
        (("execution", "mode", "quick_battle"), True, "must be False"),
        (("execution", "mode", "replay"), True, "must be False"),
        (("execution", "mode", "campaign"), True, "must be False"),
        (("execution", "setup", "ready_state"), "pre_setup", "first_decision"),
        (
            ("execution", "setup", "initial_essence"),
            "debug_wallet_fill",
            "normal_battle_generation",
        ),
        (("execution", "setup", "built_in_ai"), "enabled", "disabled"),
        (("execution", "setup", "debug_cheats"), "honor", "forbidden"),
        (("teams", 0, "side"), "defender", "attacker"),
        (("teams", 0, "name"), "  ", "non-empty trimmed string"),
        (("teams", 0, "troops", 0, "size"), 0, "greater than zero"),
        (("teams", 0, "troops", 0, "size"), 2**31, "signed 32-bit"),
        (("teams", 0, "troops", 0, "upgrade_type"), "future", "unsupported"),
    ],
)
def test_fixture_descriptor_rejects_ambiguous_or_unsafe_values(path, value, error):
    fixture = _fixture()
    target = fixture
    for segment in path[:-1]:
        target = target[segment]
    target[path[-1]] = value

    with pytest.raises((TypeError, ValueError), match=error):
        validate_fixture_descriptor(fixture)


def test_fixture_descriptor_rejects_unknown_fields_and_duplicate_spawnpoints():
    fixture = _fixture()
    fixture["policy"] = {"network": "assumed"}
    with pytest.raises(ValueError, match="unknown 'policy'"):
        validate_fixture_descriptor(fixture)

    fixture = _fixture()
    fixture["teams"][0]["troops"][1]["spawnpoint_id"] = 0
    with pytest.raises(ValueError, match="duplicate spawnpoint_id"):
        validate_fixture_descriptor(fixture)


def test_troop_faction_follows_soc_army_validator_not_commander_faction():
    fixture = _fixture()
    fixture["teams"][0]["troops"][0]["faction_index"] = 3
    fixture["teams"][0]["troops"][1]["faction_index"] = 3

    # SoC permits a homogeneous troop faction which differs from the team's
    # commander faction. CombatGod must not invent a stricter army rule.
    validate_fixture_descriptor(fixture)

    fixture["teams"][0]["troops"][1]["faction_index"] = 4
    with pytest.raises(ValueError, match="must all use one faction_index"):
        validate_fixture_descriptor(fixture)


def test_local_editor_contract_follows_soc_common_level_loader_boundary():
    fixture = _fixture()
    fixture["map"]["level_type"] = "Battle_Plains"

    with pytest.raises(ValueError, match="CommonLevelLoader"):
        validate_fixture_descriptor(fixture)

    fixture["map"]["source"] = "internal"
    validate_fixture_descriptor(fixture)


def test_local_editor_map_identity_supports_nested_authoritative_paths():
    fixture = _fixture()
    fixture["map"]["relative_path"] = "regressions/spells/CombatGod_Core.bytes"
    validate_fixture_descriptor(fixture)


@pytest.mark.parametrize(
    "relative_path",
    (
        "/CombatGod_Core.bytes",
        "CombatGod_Core.bytes/",
        "regressions//CombatGod_Core.bytes",
        "regressions/./CombatGod_Core.bytes",
        "regressions/../CombatGod_Core.bytes",
        "regressions\\CombatGod_Core.bytes",
        "regressions/CombatGod_Core",
    ),
)
def test_local_editor_map_identity_rejects_noncanonical_paths(relative_path: str):
    fixture = _fixture()
    fixture["map"]["relative_path"] = relative_path
    with pytest.raises(ValueError, match="relative_path"):
        validate_fixture_descriptor(fixture)


def test_loader_rejects_duplicate_json_keys(tmp_path):
    path = tmp_path / "fixture.json"
    path.write_text('{"schema":"soc-battle-fixture/1","schema":"x"}', encoding="utf-8")

    with pytest.raises(ValueError, match="duplicate JSON object key"):
        load_fixture_descriptor(path)


def test_descriptor_seed_is_engine_metadata_not_agent_configuration():
    fixture = _fixture()
    agent_forbidden = {"policy", "model", "reward", "controller", "agent"}

    assert agent_forbidden.isdisjoint(fixture)
    assert fixture["execution"]["rng_semantics"] == "fixed_hidden_rng_exact_replay"
    assert "battle_rng_seed" not in fixture["teams"][0]
    assert "unity_rng_seed" not in fixture["teams"][1]


@pytest.mark.parametrize("bad_seed", [True, 1.5, "17", None])
def test_fixture_seed_does_not_coerce_types(bad_seed):
    fixture = deepcopy(_fixture())
    fixture["execution"]["battle_rng_seed"] = bad_seed
    with pytest.raises(TypeError, match="must be an integer"):
        validate_fixture_descriptor(fixture)


@pytest.mark.parametrize("bad_flag", [0, 1, "false", None])
def test_fixture_mode_flags_do_not_coerce_types(bad_flag):
    fixture = deepcopy(_fixture())
    fixture["execution"]["mode"]["quick_battle"] = bad_flag
    with pytest.raises(TypeError, match="must be a boolean"):
        validate_fixture_descriptor(fixture)
