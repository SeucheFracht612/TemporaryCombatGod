"""Versioned, engine-only battle fixture descriptors.

The descriptor identifies how the bridge should create an isolated Songs of
Conquest battle.  It is deliberately not an agent observation, reward contract,
or policy configuration.  In particular, its RNG directives are privileged
EngineState inputs and must never be copied into AgentObservation or episode
transitions.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any


FIXTURE_SCHEMA = "soc-battle-fixture/1"
FIXTURE_PROBE_SCHEMA = "soc-battle-fixture-probe/1"
FIXTURE_EXECUTION_SCHEMA = "soc-battle-fixture-execution/1"
FIXTURE_EXECUTION_BACKEND = "isolated_server_only"
FIXTURE_RNG_SEMANTICS = "fixed_hidden_rng_exact_replay"
FIXTURE_READY_STATE = "first_decision"
FIXTURE_INITIAL_ESSENCE = "normal_battle_generation"
FIXTURE_BUILT_IN_AI = "disabled"
FIXTURE_DEBUG_CHEATS = "forbidden"
FIXTURE_GAME_MODE = "Battle"
FIXTURE_QUICK_BATTLE = False
FIXTURE_REPLAY = False
FIXTURE_CAMPAIGN = False

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_MAX_MAP_RELATIVE_PATH_BYTES = 2_048
_MAP_SOURCES = frozenset({"local_editor", "internal"})
_CONTENT_PROFILES = frozenset(
    {"Demo", "Releasable", "Unfinished", "Experimental"}
)
_BATTLE_MODES = frozenset(
    {
        "Battle_vs_Online",
        "Battle_vs_AI",
        "Battle_vs_Friend",
        "Battle_vs_Hotseat",
        "Battle_Legacy",
    }
)
_BATTLE_LEVEL_TYPES = frozenset(
    {
        "Battle",
        "BattleTownSiege",
        "BattleTownSiege_Walls",
        "BattleSmallSettlementSiege",
        "BattleLargeSettlementSiege",
        "BattleCampaign",
        "Battle_Plains",
        "Battle_Woods",
        "Battle_Hills",
        "Battle_Water",
        "Battle_Walls",
    }
)
_TROOP_UPGRADE_TYPES = frozenset(
    {
        "vanilla",
        "upgraded",
        "super_upgraded",
        "arcana_upgraded",
        "creation_upgraded",
        "order_upgraded",
    }
)
_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
_FIXTURE_RUNTIME_STATUSES = frozenset(
    {
        "unavailable",
        "implementation_available_runtime_qualification_required",
        "verified_fake_only",
    }
)
_FIXTURE_CHECK_FIELDS = frozenset(
    {
        "runtime_identity",
        "content_profile",
        "server_battle_manager_anchor",
        "map_source",
        "map_digest",
        "definitions",
        "armies",
        "spawnpoints",
        "debug_cheats",
        "isolated_capacity",
    }
)
FIXTURE_RUNTIME_REASONS = frozenset(
    {
        "runtime_identity_mismatch",
        "content_profile_mismatch",
        "no_server_battle_manager_anchor",
        "runtime_binding_unavailable",
        "map_source_unavailable",
        "map_not_found",
        "map_not_uniquely_available",
        "map_changed_during_read",
        "map_digest_mismatch",
        "definition_unavailable",
        "definition_ambiguous",
        "faction_unavailable",
        "unit_fallback",
        "army_validation_failed",
        "spawnpoint_validation_failed",
        "setup_affecting_debug_cheat_enabled",
        "no_spare_battlefield",
        "fixture_setup_failed",
    }
)


def validate_fixture_descriptor(value: Any) -> None:
    """Validate the closed ``soc-battle-fixture/1`` public contract.

    This is structural validation only.  A real bridge must separately ask the
    installed SoC runtime to resolve the map, commander, troop references, map
    spawnpoints, and optional content ownership before creating a battle.
    """

    root = _mapping(value, "fixture")
    _exact_keys(
        root,
        {"schema", "fixture_id", "runtime", "map", "execution", "teams"},
        "fixture",
    )
    _expect(root["schema"], FIXTURE_SCHEMA, "fixture.schema")

    fixture_id = _string(root["fixture_id"], "fixture.fixture_id")
    if len(fixture_id) > 128:
        raise ValueError("fixture.fixture_id must be at most 128 characters")
    if any(character.isspace() or ord(character) < 32 for character in fixture_id):
        raise ValueError(
            "fixture.fixture_id must not contain whitespace or control characters"
        )

    runtime = _mapping(root["runtime"], "fixture.runtime")
    _exact_keys(
        runtime,
        {"game_version", "unity_version", "content_profile"},
        "fixture.runtime",
    )
    _string(runtime["game_version"], "fixture.runtime.game_version")
    _string(runtime["unity_version"], "fixture.runtime.unity_version")
    content_profile = _string(
        runtime["content_profile"], "fixture.runtime.content_profile"
    )
    if content_profile not in _CONTENT_PROFILES:
        raise ValueError(
            f"unsupported fixture.runtime.content_profile: {content_profile!r}"
        )

    map_value = _mapping(root["map"], "fixture.map")
    _exact_keys(
        map_value,
        {"source", "level_type", "relative_path", "content_sha256"},
        "fixture.map",
    )
    source = _string(map_value["source"], "fixture.map.source")
    if source not in _MAP_SOURCES:
        raise ValueError(
            "fixture.map.source must be 'local_editor' or 'internal'"
        )
    level_type = _string(map_value["level_type"], "fixture.map.level_type")
    if level_type not in _BATTLE_LEVEL_TYPES:
        raise ValueError(f"unsupported fixture.map.level_type: {level_type!r}")
    if source == "local_editor" and level_type != "Battle":
        raise ValueError(
            "fixture.map.level_type must be 'Battle' for local_editor maps; "
            "SoC's CommonLevelLoader only resolves local battle maps in that directory"
        )
    _map_relative_path(
        map_value["relative_path"],
        "fixture.map.relative_path",
        source=source,
    )
    digest = _string(map_value["content_sha256"], "fixture.map.content_sha256")
    if _SHA256.fullmatch(digest) is None:
        raise ValueError(
            "fixture.map.content_sha256 must be a lowercase 64-character SHA-256 digest"
        )

    execution = _mapping(root["execution"], "fixture.execution")
    _exact_keys(
        execution,
        {
            "backend",
            "rng_semantics",
            "battle_rng_seed",
            "unity_rng_seed",
            "battle_location",
            "setup",
            "mode",
        },
        "fixture.execution",
    )
    _expect(
        execution["backend"],
        FIXTURE_EXECUTION_BACKEND,
        "fixture.execution.backend",
    )
    _expect(
        execution["rng_semantics"],
        FIXTURE_RNG_SEMANTICS,
        "fixture.execution.rng_semantics",
    )
    _int32(execution["battle_rng_seed"], "fixture.execution.battle_rng_seed")
    _int32(execution["unity_rng_seed"], "fixture.execution.unity_rng_seed")
    location = _mapping(
        execution["battle_location"], "fixture.execution.battle_location"
    )
    _exact_keys(location, {"x", "y"}, "fixture.execution.battle_location")
    _int32(location["x"], "fixture.execution.battle_location.x")
    _int32(location["y"], "fixture.execution.battle_location.y")
    mode = _mapping(execution["mode"], "fixture.execution.mode")
    _exact_keys(
        mode,
        {"game_mode", "battle_mode", "quick_battle", "replay", "campaign"},
        "fixture.execution.mode",
    )
    _expect(mode["game_mode"], FIXTURE_GAME_MODE, "fixture.execution.mode.game_mode")
    battle_mode = _string(mode["battle_mode"], "fixture.execution.mode.battle_mode")
    if battle_mode not in _BATTLE_MODES:
        raise ValueError(
            f"unsupported fixture.execution.mode.battle_mode: {battle_mode!r}"
        )
    for field_name, expected in (
        ("quick_battle", FIXTURE_QUICK_BATTLE),
        ("replay", FIXTURE_REPLAY),
        ("campaign", FIXTURE_CAMPAIGN),
    ):
        actual = _boolean(mode[field_name], f"fixture.execution.mode.{field_name}")
        if actual is not expected:
            raise ValueError(
                f"fixture.execution.mode.{field_name} must be {expected!r}"
            )
    setup = _mapping(execution["setup"], "fixture.execution.setup")
    _exact_keys(
        setup,
        {"ready_state", "initial_essence", "built_in_ai", "debug_cheats"},
        "fixture.execution.setup",
    )
    _expect(
        setup["ready_state"],
        FIXTURE_READY_STATE,
        "fixture.execution.setup.ready_state",
    )
    _expect(
        setup["initial_essence"],
        FIXTURE_INITIAL_ESSENCE,
        "fixture.execution.setup.initial_essence",
    )
    _expect(
        setup["built_in_ai"],
        FIXTURE_BUILT_IN_AI,
        "fixture.execution.setup.built_in_ai",
    )
    _expect(
        setup["debug_cheats"],
        FIXTURE_DEBUG_CHEATS,
        "fixture.execution.setup.debug_cheats",
    )

    teams = _list(root["teams"], "fixture.teams")
    if len(teams) != 2:
        raise ValueError("fixture.teams must contain exactly attacker and defender")
    expected_sides = ("attacker", "defender")
    for index, expected_side in enumerate(expected_sides):
        _validate_team(teams[index], index=index, expected_side=expected_side)


def fixture_descriptor_digest(value: Any) -> str:
    """Return a stable SHA-256 identity for a validated descriptor."""

    validate_fixture_descriptor(value)
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_fixture_descriptor(path: str | Path) -> dict[str, Any]:
    """Load a descriptor while rejecting duplicate JSON object keys."""

    source = Path(path)
    try:
        value = json.loads(
            source.read_text(encoding="utf-8"), object_pairs_hook=_unique_object
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"could not load fixture descriptor {source}: {exc}") from exc
    result = dict(_mapping(value, f"fixture descriptor {source}"))
    validate_fixture_descriptor(result)
    return result


def fixture_rpc_payload(value: Any) -> dict[str, Any]:
    """Build the closed engine-controller payload used by both fixture RPCs."""

    descriptor = deepcopy(dict(_mapping(value, "fixture")))
    validate_fixture_descriptor(descriptor)
    return {
        "fixture": descriptor,
        "fixture_descriptor_sha256": fixture_descriptor_digest(descriptor),
    }


def validate_fixture_probe(value: Any, descriptor: Any) -> None:
    """Validate a closed ``battle.fixture.probe`` result against its request."""

    fixture = deepcopy(dict(_mapping(descriptor, "fixture")))
    validate_fixture_descriptor(fixture)
    expected_digest = fixture_descriptor_digest(fixture)
    probe = _mapping(value, "fixture probe")
    _exact_keys(
        probe,
        {
            "schema",
            "fixture_id",
            "fixture_descriptor_sha256",
            "compatible",
            "status",
            "reasons",
            "runtime",
            "backend",
            "checks",
            "map",
            "teams",
            "qualification_required",
        },
        "fixture probe",
    )
    _expect(probe["schema"], FIXTURE_PROBE_SCHEMA, "fixture probe.schema")
    _expect(probe["fixture_id"], fixture["fixture_id"], "fixture probe.fixture_id")
    _expect(
        probe["fixture_descriptor_sha256"],
        expected_digest,
        "fixture probe.fixture_descriptor_sha256",
    )
    compatible = _boolean(probe["compatible"], "fixture probe.compatible")
    status = _string(probe["status"], "fixture probe.status")
    if status not in _FIXTURE_RUNTIME_STATUSES:
        raise ValueError(f"unsupported fixture probe.status: {status!r}")
    reasons = _list(probe["reasons"], "fixture probe.reasons")
    for index, reason in enumerate(reasons):
        _reason(reason, f"fixture probe.reasons[{index}]")
    _validate_runtime_receipt(probe["runtime"], "fixture probe.runtime")
    _validate_backend_receipt(probe["backend"], "fixture probe.backend")
    checks = _mapping(probe["checks"], "fixture probe.checks")
    _exact_keys(checks, set(_FIXTURE_CHECK_FIELDS), "fixture probe.checks")
    for field in sorted(_FIXTURE_CHECK_FIELDS):
        _boolean(checks[field], f"fixture probe.checks.{field}")
    _validate_resolved_map(probe["map"], "fixture probe.map", allow_none=True)
    _validate_probe_teams(probe["teams"], fixture)
    _expect(
        probe["qualification_required"], True, "fixture probe.qualification_required"
    )
    all_checks = all(checks[field] is True for field in _FIXTURE_CHECK_FIELDS)
    if compatible != (all_checks and not reasons):
        raise ValueError(
            "fixture probe.compatible must exactly reflect checks and reasons"
        )
    if compatible and status == "unavailable":
        raise ValueError("a compatible fixture probe cannot be unavailable")
    if not compatible and status != "unavailable":
        raise ValueError("an incompatible fixture probe must be unavailable")
    if compatible:
        if probe["map"] is None or len(probe["teams"]) != 2:
            raise ValueError("a compatible fixture probe requires resolved map and teams")
        runtime = _mapping(probe["runtime"], "fixture probe.runtime")
        for field in ("game_version", "unity_version", "content_profile"):
            _expect(runtime[field], fixture["runtime"][field], f"fixture probe.runtime.{field}")


def validate_fixture_execution_receipt(value: Any, descriptor: Any) -> None:
    """Validate a successful, engine-only fixture creation receipt."""

    fixture = deepcopy(dict(_mapping(descriptor, "fixture")))
    validate_fixture_descriptor(fixture)
    receipt = _mapping(value, "fixture execution receipt")
    _exact_keys(
        receipt,
        {
            "schema",
            "created",
            "simulation_id",
            "battle_identifier",
            "fixture_id",
            "fixture_descriptor_sha256",
            "runtime",
            "backend",
            "execution_backend",
            "map",
            "rng",
            "setup_applied",
            "teams",
            "server_only",
            "renderer_created",
            "context_frozen",
            "parent_subcontext_detached",
            "zenject_tick_detached",
            "zenject_late_tick_detached",
            "dispatch_queues_unchanged",
            "source_live_unchanged",
            "qualification_required",
        },
        "fixture execution receipt",
    )
    _expect(
        receipt["schema"],
        FIXTURE_EXECUTION_SCHEMA,
        "fixture execution receipt.schema",
    )
    _expect(receipt["created"], True, "fixture execution receipt.created")
    simulation_id = _handle(
        receipt["simulation_id"], "fixture execution receipt.simulation_id"
    )
    _expect(
        receipt["battle_identifier"],
        simulation_id,
        "fixture execution receipt.battle_identifier",
    )
    _expect(
        receipt["fixture_id"], fixture["fixture_id"], "fixture execution receipt.fixture_id"
    )
    _expect(
        receipt["fixture_descriptor_sha256"],
        fixture_descriptor_digest(fixture),
        "fixture execution receipt.fixture_descriptor_sha256",
    )
    _validate_runtime_receipt(receipt["runtime"], "fixture execution receipt.runtime")
    runtime = _mapping(receipt["runtime"], "fixture execution receipt.runtime")
    for field in ("game_version", "unity_version", "content_profile"):
        _expect(
            runtime[field],
            fixture["runtime"][field],
            f"fixture execution receipt.runtime.{field}",
        )
    _validate_backend_receipt(receipt["backend"], "fixture execution receipt.backend")
    _expect(
        receipt["execution_backend"],
        FIXTURE_EXECUTION_BACKEND,
        "fixture execution receipt.execution_backend",
    )
    _validate_resolved_map(receipt["map"], "fixture execution receipt.map")
    resolved_map = _mapping(receipt["map"], "fixture execution receipt.map")
    for field in (
        "source",
        "level_type",
        "relative_path",
        "raw_content_sha256",
    ):
        expected_field = "content_sha256" if field == "raw_content_sha256" else field
        _expect(
            resolved_map[field],
            fixture["map"][expected_field],
            f"fixture execution receipt.map.{field}",
        )
    rng = _mapping(receipt["rng"], "fixture execution receipt.rng")
    _exact_keys(
        rng,
        {"semantics", "battle_rng_seed", "unity_rng_seed", "seed_application"},
        "fixture execution receipt.rng",
    )
    _expect(
        rng["semantics"],
        FIXTURE_RNG_SEMANTICS,
        "fixture execution receipt.rng.semantics",
    )
    _expect(
        rng["battle_rng_seed"],
        fixture["execution"]["battle_rng_seed"],
        "fixture execution receipt.rng.battle_rng_seed",
    )
    _expect(
        rng["unity_rng_seed"],
        fixture["execution"]["unity_rng_seed"],
        "fixture execution receipt.rng.unity_rng_seed",
    )
    _expect(
        rng["seed_application"],
        "battle_seed_before_replace;unity_seed_sandboxed_for_full_setup",
        "fixture execution receipt.rng.seed_application",
    )
    setup = _mapping(receipt["setup_applied"], "fixture execution receipt.setup_applied")
    _exact_keys(
        setup,
        {"ready_state", "initial_essence", "built_in_ai", "debug_cheats"},
        "fixture execution receipt.setup_applied",
    )
    for field, expected in fixture["execution"]["setup"].items():
        _expect(setup[field], expected, f"fixture execution receipt.setup_applied.{field}")
    _validate_receipt_teams(receipt["teams"], fixture)
    for field in (
        "server_only",
        "context_frozen",
        "parent_subcontext_detached",
        "zenject_tick_detached",
        "zenject_late_tick_detached",
        "dispatch_queues_unchanged",
        "source_live_unchanged",
        "qualification_required",
    ):
        _expect(receipt[field], True, f"fixture execution receipt.{field}")
    _expect(
        receipt["renderer_created"], False, "fixture execution receipt.renderer_created"
    )


def validate_fixture_create_failure(value: Any, descriptor: Any) -> None:
    """Validate the small closed failure variant of ``battle.fixture.create``."""

    fixture = deepcopy(dict(_mapping(descriptor, "fixture")))
    validate_fixture_descriptor(fixture)
    result = _mapping(value, "fixture create failure")
    _exact_keys(
        result,
        {
            "schema",
            "created",
            "reason",
            "fixture_id",
            "fixture_descriptor_sha256",
            "simulation_id",
            "qualification_required",
        },
        "fixture create failure",
    )
    _expect(result["schema"], FIXTURE_EXECUTION_SCHEMA, "fixture create failure.schema")
    _expect(result["created"], False, "fixture create failure.created")
    _reason(result["reason"], "fixture create failure.reason")
    _expect(result["fixture_id"], fixture["fixture_id"], "fixture create failure.fixture_id")
    _expect(
        result["fixture_descriptor_sha256"],
        fixture_descriptor_digest(fixture),
        "fixture create failure.fixture_descriptor_sha256",
    )
    if result["simulation_id"] is not None:
        _handle(result["simulation_id"], "fixture create failure.simulation_id")
    _expect(
        result["qualification_required"], True, "fixture create failure.qualification_required"
    )


def _validate_team(value: Any, *, index: int, expected_side: str) -> None:
    path = f"fixture.teams[{index}]"
    team = _mapping(value, path)
    _exact_keys(
        team,
        {"side", "name", "faction_index", "commander", "troops"},
        path,
    )
    _expect(team["side"], expected_side, f"{path}.side")
    _visible_name(team["name"], f"{path}.name")
    _nonnegative_int(team["faction_index"], f"{path}.faction_index")

    commander = _mapping(team["commander"], f"{path}.commander")
    _exact_keys(commander, {"name"}, f"{path}.commander")
    _reference_name(commander["name"], f"{path}.commander.name")

    troops = _list(team["troops"], f"{path}.troops")
    if not troops:
        raise ValueError(f"{path}.troops must not be empty")
    spawnpoints: set[int] = set()
    troop_factions: set[int] = set()
    for troop_index, raw_troop in enumerate(troops):
        troop_path = f"{path}.troops[{troop_index}]"
        troop = _mapping(raw_troop, troop_path)
        _exact_keys(
            troop,
            {
                "faction_index",
                "unit_index",
                "size",
                "upgrade_type",
                "spawnpoint_id",
            },
            troop_path,
        )
        troop_faction = _nonnegative_int(
            troop["faction_index"], f"{troop_path}.faction_index"
        )
        troop_factions.add(troop_faction)
        _nonnegative_int(troop["unit_index"], f"{troop_path}.unit_index")
        size = _nonnegative_int(troop["size"], f"{troop_path}.size")
        if size == 0:
            raise ValueError(f"{troop_path}.size must be greater than zero")
        upgrade_type = _string(
            troop["upgrade_type"], f"{troop_path}.upgrade_type"
        )
        if upgrade_type not in _TROOP_UPGRADE_TYPES:
            raise ValueError(
                f"unsupported {troop_path}.upgrade_type: {upgrade_type!r}"
            )
        spawnpoint = _nonnegative_int(
            troop["spawnpoint_id"], f"{troop_path}.spawnpoint_id"
        )
        if spawnpoint in spawnpoints:
            raise ValueError(f"{path} contains duplicate spawnpoint_id {spawnpoint}")
        spawnpoints.add(spawnpoint)
    if len(troop_factions) != 1:
        raise ValueError(
            f"{path}.troops must all use one faction_index; the homogeneous "
            "troop faction may differ from team.faction_index, and final army "
            "legality remains authoritative to Songs of Conquest's "
            "BattlegroundsArmyValidator"
        )


def _map_relative_path(value: Any, path: str, *, source: str) -> str:
    """Validate an exact, source-relative SoC map identity.

    Local editor maps are relative to ``Levels/Battle`` and retain the exact
    ``.bytes`` filename returned by ``ILocalLevelSerializer.List``. Internal
    maps retain the exact ``InternalLevelDefinition.Path``.  Neither form is an
    ambient filesystem path and neither may be normalized after publication.
    """

    relative_path = _reference_name(value, path)
    if unicodedata.normalize("NFC", relative_path) != relative_path:
        raise ValueError(f"{path} must use canonical Unicode NFC")
    if len(relative_path.encode("utf-8")) > _MAX_MAP_RELATIVE_PATH_BYTES:
        raise ValueError(
            f"{path} must be at most {_MAX_MAP_RELATIVE_PATH_BYTES} UTF-8 bytes"
        )
    if "\\" in relative_path:
        raise ValueError(f"{path} must use '/' separators")
    if relative_path.startswith("/") or relative_path.endswith("/"):
        raise ValueError(f"{path} must be relative and must not end with '/'")
    segments = relative_path.split("/")
    if any(
        not segment
        or segment in {".", ".."}
        or segment != segment.strip()
        for segment in segments
    ):
        raise ValueError(f"{path} contains an empty, dot, or untrimmed segment")
    if source == "local_editor" and not relative_path.endswith(".bytes"):
        raise ValueError(
            f"{path} must retain SoC's exact lowercase .bytes extension for "
            "local_editor maps"
        )
    return relative_path


def _reference_name(value: Any, path: str) -> str:
    name = _string(value, path)
    if any(ord(character) < 32 for character in name):
        raise ValueError(f"{path} must not contain control characters")
    return name


def _visible_name(value: Any, path: str) -> str:
    """Validate descriptor-owned player-visible text without inventing SoC limits."""

    name = _string(value, path)
    if any(ord(character) < 32 for character in name):
        raise ValueError(f"{path} must not contain control characters")
    return name


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    return value


def _list(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{path} must be a list")
    return value


def _string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{path} must be a non-empty trimmed string")
    return value


def _nonnegative_int(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    if value < 0:
        raise ValueError(f"{path} must be non-negative")
    if value > _INT32_MAX:
        raise ValueError(f"{path} must fit SoC's signed 32-bit integer contract")
    return value


def _boolean(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{path} must be a boolean")
    return value


def _int32(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    if not _INT32_MIN <= value <= _INT32_MAX:
        raise ValueError(f"{path} must fit SoC's signed 32-bit integer contract")
    return value


def _exact_keys(value: Mapping[str, Any], required: set[str], path: str) -> None:
    actual = set(value)
    missing = sorted(required - actual)
    unknown = sorted(actual - required)
    if missing or unknown:
        details: list[str] = []
        if missing:
            details.append("missing " + ", ".join(repr(key) for key in missing))
        if unknown:
            details.append("unknown " + ", ".join(repr(key) for key in unknown))
        raise ValueError(f"{path} fields are invalid: {'; '.join(details)}")


def _expect(actual: Any, expected: Any, path: str) -> None:
    if type(actual) is not type(expected) or actual != expected:
        raise ValueError(f"{path} must equal {expected!r}")


def _handle(value: Any, path: str) -> str:
    result = _string(value, path)
    if any(character.isspace() for character in result):
        raise ValueError(f"{path} must not contain whitespace")
    return result


def _reason(value: Any, path: str) -> str:
    result = _string(value, path)
    if result not in FIXTURE_RUNTIME_REASONS:
        raise ValueError(f"{path} is not a supported fixture runtime reason")
    return result


def _validate_runtime_receipt(value: Any, path: str) -> None:
    runtime = _mapping(value, path)
    _exact_keys(
        runtime,
        {"game_version", "unity_version", "runtime_platform", "content_profile"},
        path,
    )
    for field in ("game_version", "unity_version", "runtime_platform", "content_profile"):
        _string(runtime[field], f"{path}.{field}")


def _validate_backend_receipt(value: Any, path: str) -> None:
    backend = _mapping(value, path)
    _exact_keys(
        backend,
        {"bridge_name", "bridge_version", "adapter", "simulation_backend"},
        path,
    )
    for field in ("bridge_name", "bridge_version", "adapter", "simulation_backend"):
        _string(backend[field], f"{path}.{field}")
    if backend["simulation_backend"] not in {
        "claimed-server-battle-container",
        "fake-isolated",
    }:
        raise ValueError(f"{path}.simulation_backend is unsupported")


def _validate_resolved_map(value: Any, path: str, *, allow_none: bool = False) -> None:
    if value is None and allow_none:
        return
    resolved = _mapping(value, path)
    _exact_keys(
        resolved,
        {
            "source",
            "level_type",
            "relative_path",
            "raw_content_sha256",
            "digest_domain",
            "attacker_spawnpoints",
            "defender_spawnpoints",
        },
        path,
    )
    source = _string(resolved["source"], f"{path}.source")
    if source not in _MAP_SOURCES:
        raise ValueError(f"{path}.source is unsupported")
    _string(resolved["level_type"], f"{path}.level_type")
    _map_relative_path(
        resolved["relative_path"],
        f"{path}.relative_path",
        source=source,
    )
    digest = _string(resolved["raw_content_sha256"], f"{path}.raw_content_sha256")
    if _SHA256.fullmatch(digest) is None:
        raise ValueError(f"{path}.raw_content_sha256 must be lowercase SHA-256")
    _expect(
        resolved["digest_domain"],
        "raw_source_payload_before_compatibility",
        f"{path}.digest_domain",
    )
    _nonnegative_int(resolved["attacker_spawnpoints"], f"{path}.attacker_spawnpoints")
    _nonnegative_int(resolved["defender_spawnpoints"], f"{path}.defender_spawnpoints")


def _validate_probe_teams(value: Any, fixture: Mapping[str, Any]) -> None:
    teams = _list(value, "fixture probe.teams")
    if teams and len(teams) != 2:
        raise ValueError("fixture probe.teams must be empty or contain both teams")
    for index, team in enumerate(teams):
        path = f"fixture probe.teams[{index}]"
        actual = _mapping(team, path)
        _exact_keys(
            actual,
            {
                "side",
                "name",
                "faction_index",
                "commander_name",
                "troop_count",
                "troop_faction_indices",
                "spawnpoint_ids",
                "army_valid",
            },
            path,
        )
        expected = fixture["teams"][index]
        for field, expected_value in (
            ("side", expected["side"]),
            ("name", expected["name"]),
            ("faction_index", expected["faction_index"]),
            ("commander_name", expected["commander"]["name"]),
            ("troop_count", len(expected["troops"])),
            (
                "troop_faction_indices",
                [troop["faction_index"] for troop in expected["troops"]],
            ),
            ("spawnpoint_ids", [troop["spawnpoint_id"] for troop in expected["troops"]]),
        ):
            _expect(actual[field], expected_value, f"{path}.{field}")
        _boolean(actual["army_valid"], f"{path}.army_valid")


def _validate_receipt_teams(value: Any, fixture: Mapping[str, Any]) -> None:
    teams = _list(value, "fixture execution receipt.teams")
    if len(teams) != 2:
        raise ValueError("fixture execution receipt.teams must contain both teams")
    team_ids: set[int] = set()
    for index, team in enumerate(teams):
        path = f"fixture execution receipt.teams[{index}]"
        actual = _mapping(team, path)
        _exact_keys(
            actual,
            {
                "side",
                "team_id",
                "name",
                "faction_index",
                "commander_name",
                "troop_faction_indices",
                "formation_spawnpoint_ids",
            },
            path,
        )
        expected = fixture["teams"][index]
        team_id = _nonnegative_int(actual["team_id"], f"{path}.team_id")
        if team_id in team_ids:
            raise ValueError("fixture execution receipt team IDs must be unique")
        team_ids.add(team_id)
        for field, expected_value in (
            ("side", expected["side"]),
            ("name", expected["name"]),
            ("faction_index", expected["faction_index"]),
            ("commander_name", expected["commander"]["name"]),
            (
                "troop_faction_indices",
                [troop["faction_index"] for troop in expected["troops"]],
            ),
            (
                "formation_spawnpoint_ids",
                [troop["spawnpoint_id"] for troop in expected["troops"]],
            ),
        ):
            _expect(actual[field], expected_value, f"{path}.{field}")


__all__ = [
    "FIXTURE_EXECUTION_BACKEND",
    "FIXTURE_EXECUTION_SCHEMA",
    "FIXTURE_PROBE_SCHEMA",
    "FIXTURE_RUNTIME_REASONS",
    "FIXTURE_RNG_SEMANTICS",
    "FIXTURE_SCHEMA",
    "fixture_descriptor_digest",
    "fixture_rpc_payload",
    "load_fixture_descriptor",
    "validate_fixture_create_failure",
    "validate_fixture_descriptor",
    "validate_fixture_execution_receipt",
    "validate_fixture_probe",
]
