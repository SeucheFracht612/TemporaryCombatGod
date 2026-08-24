from __future__ import annotations

import json
import math
from copy import deepcopy
from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from soc_rl.agents.runner import AgentEnvironment
from soc_rl.content import (
    BattleMapContentLocator,
    CommanderContentLocator,
    CONTENT_DESCRIBE_REQUEST_SCHEMA,
    CONTENT_DESCRIBE_SCHEMA,
    CONTENT_KINDS,
    CONTENT_LOCAL_EDITOR_NAMESPACE,
    CONTENT_LIST_REQUEST_SCHEMA,
    CONTENT_LIST_SCHEMA,
    CONTENT_LOCATOR_TYPES,
    CONTENT_MAP_DIGEST_DOMAIN,
    CONTENT_MINIMUM_SEMANTIC_COVERAGE,
    CONTENT_MOD_NAMESPACE_PREFIX,
    CONTENT_OFFICIAL_NAMESPACE,
    CONTENT_TROOP_UPGRADE_SLOTS,
    CONTENT_PROBE_REQUEST_SCHEMA,
    CONTENT_PROBE_SCHEMA,
    CONTENT_RUNTIME_SCHEMA,
    CONTENT_STRUCTURALLY_UNSUPPORTED_KINDS,
    MAX_CONTENT_PROPERTY_LIST_ITEMS,
    MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES,
    MAX_CONTENT_SINGLE_WIRE_STRING_BYTES,
    MAX_CONTENT_WIRE_DEPTH,
    ContentDefinitionSummary,
    ContentAvailability,
    ContentDescribeFailure,
    ContentDescribeRequest,
    ContentDescribeResult,
    ContentDiscoveryController,
    ContentKindProbe,
    ContentListFailure,
    ContentListRequest,
    ContentListResult,
    ContentProbeRequest,
    ContentProbeResult,
    ContentProperty,
    ContentProvenance,
    ContentRelationship,
    ContentRuntimeIdentity,
    ContentSourceEntry,
    ContentSourceManifest,
    ControllerContentBinding,
    EnumContentLocator,
    FactionContentLocator,
    SemanticContentDefinition,
    SemanticContentKey,
    TroopDefinitionContentLocator,
    UnitFamilyContentLocator,
    load_content_json_object,
    parse_semantic_content_key,
    semantic_content_key,
    semantic_definition_digest,
    source_manifest_digest,
    validate_content_describe_request,
    validate_content_describe_response,
    validate_content_list_request,
    validate_content_list_response,
    validate_content_probe_request,
    validate_content_probe_response,
)


_RUNTIME_DIGEST = "a" * 64


def _runtime_wire() -> dict[str, Any]:
    return {
        "schema": CONTENT_RUNTIME_SCHEMA,
        "game_version": "synthetic-game/1",
        "content_profile": "Synthetic.TestProfile",
        "bridge_version": "synthetic-bridge/1",
        "adapter": "synthetic-controller-test",
        "runtime_fingerprint_sha256": _RUNTIME_DIGEST,
    }


def _runtime() -> ContentRuntimeIdentity:
    raw = _runtime_wire()
    return ContentRuntimeIdentity(
        schema=raw["schema"],
        game_version=raw["game_version"],
        content_profile=raw["content_profile"],
        bridge_version=raw["bridge_version"],
        adapter=raw["adapter"],
        runtime_fingerprint_sha256=raw["runtime_fingerprint_sha256"],
    )


def _keys() -> tuple[SemanticContentKey, SemanticContentKey]:
    return (
        semantic_content_key(
            CONTENT_OFFICIAL_NAMESPACE, "faction", "FirstFaction"
        ),
        semantic_content_key(
            CONTENT_OFFICIAL_NAMESPACE, "faction", "SecondFaction"
        ),
    )


def _localization_keys(key: SemanticContentKey) -> tuple[str | None, str | None]:
    if key.kind == "battle_map":
        return None, None
    return (
        f"loc.{key.local_name}.name",
        f"loc.{key.local_name}.description",
    )


def _definition_parts(
    key: SemanticContentKey,
) -> tuple[
    tuple[ContentProperty, ...],
    tuple[ContentRelationship, ...],
    str,
]:
    if key.kind == "faction":
        properties = (
            ContentProperty("gameplay.fully_playable", "boolean", True),
            ContentProperty("rules.weight", "number", 1.25),
            ContentProperty("semantic.tags", "string_list", ("synthetic", "test")),
        )
    elif key.kind == "battle_map":
        properties = (
            ContentProperty("map.ai_players", "integer", 1),
            ContentProperty("map.height", "integer", 20),
            ContentProperty("map.human_players", "integer", 2),
            ContentProperty("map.randomly_generated", "boolean", False),
            ContentProperty("map.width", "integer", 30),
        )
    elif key.kind == "spell":
        properties = (
            ContentProperty("spell.converted_cost", "integer", 3),
            ContentProperty("spell.lowest_tier", "integer", 1),
            ContentProperty("spell.tier_count", "integer", 3),
        )
    else:
        raise AssertionError(f"test helper lacks semantic coverage for {key.kind}")
    relationships: tuple[ContentRelationship, ...] = ()
    display_name_key, description_key = _localization_keys(key)
    digest = semantic_definition_digest(
        key,
        display_name_key=display_name_key,
        description_key=description_key,
        properties=properties,
        relationships=relationships,
    )
    return properties, relationships, digest


def _manifest() -> ContentSourceManifest:
    entries = (
        ContentSourceEntry(FactionContentLocator(0, 10, "FirstFaction")),
        ContentSourceEntry(FactionContentLocator(1, 11, "SecondFaction")),
    )
    return ContentSourceManifest(
        "registry", entries, source_manifest_digest("registry", entries)
    )


def _official_provenance() -> ContentProvenance:
    return ContentProvenance(
        "official", CONTENT_OFFICIAL_NAMESPACE, None
    )


def _available(*, fixture: bool | None = True) -> ContentAvailability:
    return ContentAvailability(
        True,
        True,
        True,
        True,
        True,
        fixture,
        "Synthetic.TestProfile",
        (),
    )


def _list_result() -> ContentListResult:
    keys = _keys()
    manifest = _manifest()
    bindings = (
        ControllerContentBinding(
            keys[0], manifest.entries[0].locator, _official_provenance(), _available()
        ),
        ControllerContentBinding(
            keys[1], manifest.entries[1].locator, _official_provenance(), _available()
        ),
    )
    definitions = tuple(
        ContentDefinitionSummary(
            key,
            _localization_keys(key)[0],
            _localization_keys(key)[1],
            _definition_parts(key)[2],
        )
        for key in keys
    )
    return ContentListResult.create(
        _runtime(), "faction", manifest, bindings, definitions
    )


def _list_wire() -> dict[str, Any]:
    return _list_result().to_wire()


def _probe_wire(
    *,
    kinds: tuple[str, ...] = ("faction",),
    complete: bool = True,
) -> dict[str, Any]:
    manifest = _manifest()
    statuses = []
    for kind in kinds:
        statuses.append(
            {
                "kind": kind,
                "supported": True,
                "complete": complete,
                "source_type": "registry",
                "source_manifest_sha256": manifest.sha256 if complete else None,
                "source_entry_count": 2 if complete else 1,
                "binding_count": 2 if complete else 0,
                "definition_count": 2 if complete else 0,
                "failure_reasons": [] if complete else ["missing_binding"],
            }
        )
    return {
        "schema": CONTENT_PROBE_SCHEMA,
        "runtime": _runtime_wire(),
        "kinds": statuses,
    }


def _probe() -> Any:
    return validate_content_probe_response(
        _probe_wire(), request=ContentProbeRequest(("faction",))
    )


def _definition_wire(key: SemanticContentKey) -> dict[str, Any]:
    properties, relationships, digest = _definition_parts(key)
    display_name_key, description_key = _localization_keys(key)
    return {
        "semantic_key": key.raw,
        "display_name_key": display_name_key,
        "description_key": description_key,
        "properties": [item.to_wire() for item in properties],
        "relationships": [item.to_wire() for item in relationships],
        "definition_sha256": digest,
    }


def _describe_wire(key: SemanticContentKey) -> dict[str, Any]:
    catalog = _list_result()
    return {
        "schema": CONTENT_DESCRIBE_SCHEMA,
        "found": True,
        "runtime": _runtime_wire(),
        "catalog_sha256": catalog.catalog_sha256,
        "definition": _definition_wire(key),
    }


def test_semantic_key_is_canonical_percent_encoded_and_case_preserving() -> None:
    key = semantic_content_key(
        "Example.Namespace/Case", "spell", "Äther Bolt/Rank 1"
    )
    assert key.raw == (
        "soc-content://v1/Example.Namespace%2FCase/spell/"
        "%C3%84ther%20Bolt%2FRank%201"
    )
    assert parse_semantic_content_key(key.raw) == key
    assert key.namespace == "Example.Namespace/Case"
    assert semantic_content_key("example.Namespace/Case", "spell", key.local_name) != key


@pytest.mark.parametrize(
    "malformed",
    (
        "soc-content://v1/Example/spell/%c3%84ther",
        "soc-content://v1/%45xample/spell/Name",
        "soc-content://v1/Example/spell/Raw Name",
        "soc-content://v1/Example/spell/%FF",
        "soc-content://v1/Example/unknown/Name",
        "soc-content://v1/Example/spell/Name/extra",
        "soc-content://v1/../spell/Name",
    ),
)
def test_semantic_key_rejects_aliasing_and_noncanonical_wire(malformed: str) -> None:
    with pytest.raises(ValueError):
        parse_semantic_content_key(malformed)


def test_provenance_namespaces_are_closed_and_controller_verified() -> None:
    assert _official_provenance().namespace == CONTENT_OFFICIAL_NAMESPACE
    mod_id = "workshop.synthetic-mod"
    mod = ContentProvenance(
        "mod", CONTENT_MOD_NAMESPACE_PREFIX + mod_id, mod_id
    )
    assert mod.to_wire()["mod_service_identifier"] == mod_id
    assert ContentProvenance(
        "local_editor", CONTENT_LOCAL_EDITOR_NAMESPACE, None
    ).namespace == CONTENT_LOCAL_EDITOR_NAMESPACE

    with pytest.raises(ValueError, match="derived exactly"):
        ContentProvenance("mod", "mod.different", mod_id)
    with pytest.raises(ValueError, match="canonical official namespace"):
        ContentProvenance("official", "Example.Base", None)


def test_locator_union_models_family_slots_and_rejects_stats_variant_alias() -> None:
    faction = FactionContentLocator(2, 42, "SyntheticFaction")
    family = UnitFamilyContentLocator(faction, 5, "SyntheticFaction/U5")
    variants = tuple(
        TroopDefinitionContentLocator(
            family,
            slot,
            index,
            f"SyntheticFaction/U{index}",
        )
        for index, slot in enumerate(CONTENT_TROOP_UPGRADE_SLOTS)
    )
    commander = CommanderContentLocator(faction, "SyntheticCommander")
    battle_map = BattleMapContentLocator(
        "internal",
        "Battle",
        1,
        "Battle/TestMap",
        CONTENT_MAP_DIGEST_DOMAIN,
        "c" * 64,
    )

    assert family.to_wire()["type"] == "unit_family_ref"
    assert {item.upgrade_slot for item in variants} == set(
        CONTENT_TROOP_UPGRADE_SLOTS
    )
    assert commander.to_wire()["type"] == "commander_definition"
    assert "commander_ref" not in CONTENT_LOCATOR_TYPES
    assert battle_map.to_wire()["type"] == "battle_map_ref"
    with pytest.raises(ValueError, match="six UnitDefinitionEntry slots"):
        TroopDefinitionContentLocator(
            family,
            "StatsVariant",  # type: ignore[arg-type]
            6,
            "SyntheticFaction/StatsVariant",
        )
    with pytest.raises(ValueError, match="canonical faction/unit localization key"):
        UnitFamilyContentLocator(faction, 5, "invented-index-5")

    unit_key = semantic_content_key(
        CONTENT_OFFICIAL_NAMESPACE, "unit_definition", family.base_key
    )
    unit_entry = ContentSourceEntry(family)
    unit_manifest = ContentSourceManifest(
        "registry", (unit_entry,), source_manifest_digest("registry", (unit_entry,))
    )
    catalog = ContentListResult.create(
        _runtime(),
        "unit_definition",
        unit_manifest,
        (
            ControllerContentBinding(
                unit_key, family, _official_provenance(), _available()
            ),
        ),
        (
            ContentDefinitionSummary(
                unit_key, "loc.unit.name", "loc.unit.description", "d" * 64
            ),
        ),
    )
    assert catalog.bindings[0].semantic_key.local_name == family.base_key
    invented_key = semantic_content_key(
        CONTENT_OFFICIAL_NAMESPACE, "unit_definition", "invented-index-5"
    )
    with pytest.raises(ValueError, match="does not round-trip"):
        ContentListResult.create(
            _runtime(),
            "unit_definition",
            unit_manifest,
            (
                ControllerContentBinding(
                    invented_key, family, _official_provenance(), _available()
                ),
            ),
            (
                ContentDefinitionSummary(
                    invented_key, "loc.unit.name", "loc.unit.description", "d" * 64
                ),
            ),
        )

    complete_entries = tuple(ContentSourceEntry(item) for item in variants)
    complete_manifest = ContentSourceManifest(
        "registry",
        complete_entries,
        source_manifest_digest("registry", complete_entries),
    )
    complete_bindings = tuple(
        ControllerContentBinding(
            semantic_content_key(
                CONTENT_OFFICIAL_NAMESPACE, "unit_variant", item.base_key
            ),
            item,
            _official_provenance(),
            _available(),
        )
        for item in variants
    )
    complete_definitions = tuple(
        ContentDefinitionSummary(
            binding.semantic_key,
            f"{item.base_key}/Name",
            f"{item.base_key}/Description",
            "e" * 64,
        )
        for item, binding in zip(variants, complete_bindings, strict=True)
    )
    complete_catalog = ContentListResult.create(
        _runtime(),
        "unit_variant",
        complete_manifest,
        complete_bindings,
        complete_definitions,
    )
    assert len(complete_catalog.bindings) == len(CONTENT_TROOP_UPGRADE_SLOTS)

    incomplete_variants = (variants[-1],)
    incomplete_entries = tuple(ContentSourceEntry(item) for item in incomplete_variants)
    incomplete_manifest = ContentSourceManifest(
        "registry",
        incomplete_entries,
        source_manifest_digest("registry", incomplete_entries),
    )
    incomplete_bindings = tuple(
        ControllerContentBinding(
            semantic_content_key(
                CONTENT_OFFICIAL_NAMESPACE, "unit_variant", item.base_key
            ),
            item,
            _official_provenance(),
            _available(),
        )
        for item in incomplete_variants
    )
    incomplete_definitions = tuple(
        ContentDefinitionSummary(
            binding.semantic_key,
            f"{item.base_key}/Name",
            f"{item.base_key}/Description",
            "e" * 64,
        )
        for item, binding in zip(incomplete_variants, incomplete_bindings, strict=True)
    )
    with pytest.raises(ValueError, match="all six non-null upgrade slots"):
        ContentListResult.create(
            _runtime(),
            "unit_variant",
            incomplete_manifest,
            incomplete_bindings,
            incomplete_definitions,
        )


def test_semantic_completeness_has_a_closed_minimum_for_every_kind() -> None:
    assert tuple(item.kind for item in CONTENT_MINIMUM_SEMANTIC_COVERAGE) == CONTENT_KINDS
    assert CONTENT_STRUCTURALLY_UNSUPPORTED_KINDS == ()
    faction_key = _keys()[0]
    with pytest.raises(ValueError, match="required typed semantic properties"):
        semantic_definition_digest(
            faction_key,
            display_name_key=_localization_keys(faction_key)[0],
            description_key=_localization_keys(faction_key)[1],
            properties=(),
            relationships=(),
        )
    with pytest.raises(ValueError, match="controller-only property namespace"):
        ContentProperty("availability.available", "boolean", True)


def test_request_contracts_are_closed_ordered_and_versioned() -> None:
    probe = validate_content_probe_request(
        {"schema": CONTENT_PROBE_REQUEST_SCHEMA, "kinds": list(CONTENT_KINDS)}
    )
    assert probe.kinds == CONTENT_KINDS
    assert validate_content_list_request(
        {"schema": CONTENT_LIST_REQUEST_SCHEMA, "kind": "faction"}
    ) == ContentListRequest("faction")
    key = _keys()[0]
    describe = validate_content_describe_request(
        {
            "schema": CONTENT_DESCRIBE_REQUEST_SCHEMA,
            "semantic_key": key.raw,
            "expected_catalog_sha256": "1" * 64,
        }
    )
    assert describe.semantic_key == key

    with pytest.raises(ValueError, match="unsupported fields"):
        validate_content_list_request(
            {
                "schema": CONTENT_LIST_REQUEST_SCHEMA,
                "kind": "faction",
                "engine_index": 3,
            }
        )
    with pytest.raises(ValueError, match="duplicate kinds"):
        validate_content_probe_request(
            {
                "schema": CONTENT_PROBE_REQUEST_SCHEMA,
                "kinds": ["faction", "faction"],
            }
        )
    with pytest.raises(ValueError, match="canonical kind ordering"):
        validate_content_probe_request(
            {
                "schema": CONTENT_PROBE_REQUEST_SCHEMA,
                "kinds": ["spell", "faction"],
            }
        )


def test_probe_is_typed_immutable_and_requires_each_requested_kind() -> None:
    request = ContentProbeRequest(("faction",))
    result = validate_content_probe_response(_probe_wire(), request=request)
    assert result.schema == CONTENT_PROBE_SCHEMA
    status = result.require_usable("faction")
    assert isinstance(status, ContentKindProbe)
    assert status.source_entry_count == status.binding_count == status.definition_count == 2
    with pytest.raises(FrozenInstanceError):
        status.complete = False  # type: ignore[misc]

    missing = _probe_wire(kinds=("faction",))
    with pytest.raises(ValueError, match="every requested kind"):
        validate_content_probe_response(
            missing,
            request=ContentProbeRequest(("faction", "spell")),
        )
    duplicate = _probe_wire(kinds=("faction", "faction"))
    with pytest.raises(ValueError, match="duplicate kinds"):
        validate_content_probe_response(duplicate)

    invalid_runtime = _probe_wire()
    invalid_runtime["runtime"]["game_version"] = "bad\nversion"
    with pytest.raises(ValueError, match="control/format"):
        validate_content_probe_response(invalid_runtime)


def test_incomplete_probe_is_inspectable_but_never_usable() -> None:
    result = validate_content_probe_response(
        _probe_wire(complete=False),
        request=ContentProbeRequest(("faction",)),
    )
    status = result.status("faction")
    assert status.supported is True
    assert status.complete is False
    assert status.failure_reasons == ("missing_binding",)
    with pytest.raises(RuntimeError, match="not complete and usable"):
        result.require_usable("faction")

    false_complete = _probe_wire()
    false_complete["kinds"][0]["binding_count"] = 1
    with pytest.raises(ValueError, match="counts must be equal"):
        validate_content_probe_response(false_complete)

    unit_probe = validate_content_probe_response(
        _probe_wire(kinds=("unit_definition",), complete=True)
    )
    assert unit_probe.require_usable("unit_definition").complete is True


def test_list_validates_full_manifest_binding_definition_bijection_and_digest() -> None:
    result = validate_content_list_response(
        _list_wire(),
        request=ContentListRequest("faction"),
        probe=_probe(),
    )
    assert isinstance(result, ContentListResult)
    assert result.source_manifest.entry_count == 2
    assert len(result.bindings) == len(result.definitions) == 2
    assert result.summary(_keys()[0]).definition_sha256 == _definition_parts(_keys()[0])[2]
    assert isinstance(result.bindings[0], ControllerContentBinding)
    assert result.bindings[0].locator == result.source_manifest.entries[0].locator
    assert isinstance(result.bindings[0].locator, FactionContentLocator)
    assert result.bindings[0].provenance.namespace == CONTENT_OFFICIAL_NAMESPACE
    assert "engine_index" not in result.definitions[0].to_wire()
    assert "engine_symbol" not in result.definitions[0].to_wire()
    with pytest.raises(FrozenInstanceError):
        result.kind = "spell"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("mutation", "message"),
    (
        (lambda wire: wire["bindings"].pop(), "roundtrip is incomplete"),
        (lambda wire: wire["definitions"].pop(), "roundtrip is incomplete"),
        (
            lambda wire: wire["bindings"].__setitem__(
                1, deepcopy(wire["bindings"][0])
            ),
            "duplicate source locator",
        ),
        (
            lambda wire: wire["definitions"].__setitem__(
                1, deepcopy(wire["definitions"][0])
            ),
            "duplicate semantic key",
        ),
        (
            lambda wire: wire.__setitem__("catalog_sha256", "f" * 64),
            "catalog digest",
        ),
    ),
)
def test_list_fails_closed_on_missing_duplicate_or_stale_roundtrip(
    mutation: Any, message: str
) -> None:
    wire = _list_wire()
    mutation(wire)
    with pytest.raises(ValueError, match=message):
        validate_content_list_response(wire)


def test_enum_locator_is_symbol_value_bijection_not_a_scalar_index() -> None:
    keys = (
        semantic_content_key(CONTENT_OFFICIAL_NAMESPACE, "spell", "SyntheticFirst"),
        semantic_content_key(CONTENT_OFFICIAL_NAMESPACE, "spell", "SyntheticSecond"),
    )
    entries = (
        ContentSourceEntry(EnumContentLocator("SyntheticFirst", 3)),
        ContentSourceEntry(EnumContentLocator("SyntheticSecond", 7)),
    )
    manifest = ContentSourceManifest(
        "enum", entries, source_manifest_digest("enum", entries)
    )
    bindings = tuple(
        ControllerContentBinding(
            key, entry.locator, _official_provenance(), _available(fixture=None)
        )
        for key, entry in zip(keys, entries, strict=True)
    )
    definitions = tuple(
        ContentDefinitionSummary(
            key,
            _localization_keys(key)[0],
            _localization_keys(key)[1],
            _definition_parts(key)[2],
        )
        for key in keys
    )
    valid = ContentListResult.create(
        _runtime(), "spell", manifest, bindings, definitions
    ).to_wire()
    assert isinstance(validate_content_list_response(valid), ContentListResult)

    duplicate_entries = (
        entries[0],
        ContentSourceEntry(EnumContentLocator("SyntheticSecond", 3)),
    )
    duplicate_manifest = ContentSourceManifest(
        "enum",
        duplicate_entries,
        source_manifest_digest("enum", duplicate_entries),
    )
    duplicate_bindings = (
        bindings[0],
        ControllerContentBinding(
            keys[1],
            duplicate_entries[1].locator,
            _official_provenance(),
            _available(fixture=None),
        ),
    )
    with pytest.raises(ValueError, match="symbols and values must be one-to-one"):
        ContentListResult.create(
            _runtime(), "spell", duplicate_manifest, duplicate_bindings, definitions
        )


def test_battle_map_locator_binds_raw_source_digest_and_local_provenance() -> None:
    registry_key = semantic_content_key(
        CONTENT_LOCAL_EDITOR_NAMESPACE,
        "battle_map",
        "Battle/Synthetic/TestMap.bytes",
    )
    entry = ContentSourceEntry(
        BattleMapContentLocator(
            "local_editor",
            "Battle",
            1,
            "Synthetic/TestMap.bytes",
            CONTENT_MAP_DIGEST_DOMAIN,
            "b" * 64,
        )
    )
    manifest = ContentSourceManifest(
        "registry", (entry,), source_manifest_digest("registry", (entry,))
    )
    _, _, digest = _definition_parts(registry_key)
    definition = ContentDefinitionSummary(
        registry_key,
        None,
        None,
        digest,
    )
    local_provenance = ContentProvenance(
        "local_editor", CONTENT_LOCAL_EDITOR_NAMESPACE, None
    )
    valid = ContentListResult.create(
        _runtime(),
        "battle_map",
        manifest,
        (
            ControllerContentBinding(
                registry_key, entry.locator, local_provenance, _available()
            ),
        ),
        (definition,),
    ).to_wire()
    assert isinstance(validate_content_list_response(valid), ContentListResult)
    valid["bindings"][0]["locator"]["digest_domain"] = "post_compatibility"
    with pytest.raises(ValueError, match="raw source payload"):
        validate_content_list_response(valid)


def test_describe_returns_only_semantic_definition_and_binds_list_digest() -> None:
    catalog = validate_content_list_response(_list_wire())
    assert isinstance(catalog, ContentListResult)
    key = _keys()[0]
    summary = catalog.summary(key)
    request = {
        "schema": CONTENT_DESCRIBE_REQUEST_SCHEMA,
        "semantic_key": key.raw,
        "expected_catalog_sha256": catalog.catalog_sha256,
    }
    result = validate_content_describe_response(
        _describe_wire(key),
        request=request,
        catalog=catalog,
        expected_summary=summary,
    )
    assert isinstance(result, ContentDescribeResult)
    assert isinstance(result.definition, SemanticContentDefinition)
    assert isinstance(result.definition.properties[0], ContentProperty)
    semantic_wire = result.definition.to_wire()
    assert not {"engine_index", "engine_symbol", "instance_id"} & set(semantic_wire)
    assert result.definition.definition_sha256 == summary.definition_sha256

    leaked = _describe_wire(key)
    leaked["definition"]["engine_index"] = 3
    with pytest.raises(ValueError, match="unsupported fields"):
        validate_content_describe_response(leaked, request=request)

    renamed_leak = _describe_wire(key)
    renamed_leak["definition"]["properties"][0]["name"] = "engine.index"
    with pytest.raises(ValueError, match="controller-only property namespace"):
        validate_content_describe_response(renamed_leak, request=request)

    stale = _describe_wire(key)
    stale["definition"]["properties"][0]["value"] = False
    with pytest.raises(ValueError, match="definition digest"):
        validate_content_describe_response(stale, request=request)


def test_describe_failure_is_separate_and_catalog_change_is_explicit() -> None:
    catalog = _list_result()
    key = _keys()[0]
    request = {
        "schema": CONTENT_DESCRIBE_REQUEST_SCHEMA,
        "semantic_key": key.raw,
        "expected_catalog_sha256": catalog.catalog_sha256,
    }
    failure = {
        "schema": CONTENT_DESCRIBE_SCHEMA,
        "found": False,
        "runtime": _runtime_wire(),
        "semantic_key": key.raw,
        "failure_reason": "catalog_changed",
        "current_catalog_sha256": "9" * 64,
    }
    parsed = validate_content_describe_response(failure, request=request)
    assert isinstance(parsed, ContentDescribeFailure)
    assert not isinstance(parsed, ContentDescribeResult)

    failure["current_catalog_sha256"] = catalog.catalog_sha256
    with pytest.raises(ValueError, match="must differ"):
        validate_content_describe_response(failure, request=request)

    failure["failure_reason"] = "not_found"
    with pytest.raises(ValueError, match="only allowed"):
        validate_content_describe_response(failure, request=request)

    failure["current_catalog_sha256"] = None
    with pytest.raises(ValueError, match="contradicts the bound complete catalog"):
        validate_content_describe_response(
            failure,
            request=request,
            catalog=catalog,
            expected_summary=catalog.summary(key),
        )


def test_list_failure_has_no_partial_catalog_fields() -> None:
    wire = {
        "schema": CONTENT_LIST_SCHEMA,
        "listed": False,
        "runtime": _runtime_wire(),
        "kind": "faction",
        "failure_reason": "manifest_incomplete",
    }
    parsed = validate_content_list_response(
        wire, request=ContentListRequest("faction")
    )
    assert isinstance(parsed, ContentListFailure)
    assert not isinstance(parsed, ContentListResult)
    wire["definitions"] = []
    with pytest.raises(ValueError, match="unsupported fields"):
        validate_content_list_response(wire)


class ScriptedContentTransport:
    def __init__(self, *, complete: bool = True) -> None:
        self.complete = complete
        self.fail_probe = False
        self.fail_list = False
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, params: dict[str, Any]) -> Any:
        self.calls.append((method, deepcopy(params)))
        if method == "battle.content.probe":
            if self.fail_probe:
                raise RuntimeError("injected probe failure")
            return _probe_wire(complete=self.complete)
        if method == "battle.content.list":
            if self.fail_list:
                raise RuntimeError("injected list failure")
            return _list_wire()
        if method == "battle.content.describe":
            return _describe_wire(parse_semantic_content_key(params["semantic_key"]))
        raise AssertionError(f"unexpected method: {method}")


def test_controller_requires_probe_and_never_widens_policy_facade() -> None:
    transport = ScriptedContentTransport()
    controller = ContentDiscoveryController(transport)
    with pytest.raises(RuntimeError, match="probe is required"):
        controller.list("faction")

    probe = controller.probe(("faction",))
    catalog = controller.list("faction")
    assert probe.require_usable("faction").usable
    assert isinstance(catalog, ContentListResult)
    described = controller.describe(_keys()[0])
    assert isinstance(described, ContentDescribeResult)
    assert [method for method, _ in transport.calls] == [
        "battle.content.probe",
        "battle.content.list",
        "battle.content.describe",
    ]
    for forbidden in (
        "content_probe",
        "content_list",
        "content_describe",
        "content",
    ):
        assert not hasattr(AgentEnvironment, forbidden)


def test_controller_does_not_call_list_for_incomplete_kind() -> None:
    transport = ScriptedContentTransport(complete=False)
    controller = ContentDiscoveryController(transport)
    controller.probe(("faction",))
    with pytest.raises(RuntimeError, match="not complete and usable"):
        controller.list("faction")
    assert [method for method, _ in transport.calls] == ["battle.content.probe"]


def test_failed_refresh_invalidates_cached_probe_and_catalog() -> None:
    transport = ScriptedContentTransport()
    controller = ContentDiscoveryController(transport)
    controller.probe(("faction",))
    assert isinstance(controller.list("faction"), ContentListResult)

    transport.fail_list = True
    with pytest.raises(RuntimeError, match="injected list failure"):
        controller.list("faction")
    with pytest.raises(RuntimeError, match="complete content list"):
        controller.describe(_keys()[0])

    transport.fail_list = False
    assert isinstance(controller.list("faction"), ContentListResult)
    transport.fail_probe = True
    with pytest.raises(RuntimeError, match="injected probe failure"):
        controller.probe(("faction",))
    with pytest.raises(RuntimeError, match="probe is required"):
        controller.list("faction")


def test_json_loader_rejects_duplicate_keys_nonfinite_and_nonobject() -> None:
    assert load_content_json_object('{"schema":"x"}') == {"schema": "x"}
    with pytest.raises(ValueError, match="duplicate JSON object key"):
        load_content_json_object('{"schema":"a","schema":"b"}')
    with pytest.raises(ValueError, match="non-finite"):
        load_content_json_object('{"value":NaN}')
    with pytest.raises(TypeError, match="one object"):
        load_content_json_object(json.dumps(["not", "an", "object"]))


def test_semantic_key_creation_accounts_for_percent_escape_expansion() -> None:
    key = semantic_content_key("a" * 512, "spell", "b" * 512)
    assert len(key.raw.encode("ascii")) <= MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES
    assert parse_semantic_content_key(key.raw) == key

    # Each four-byte code point expands to twelve ASCII percent-escape bytes.
    with pytest.raises(ValueError, match="escaped-wire byte limit"):
        semantic_content_key("😀" * 512, "spell", "😀" * 512)

    oversized = "soc-content://v1/Example/spell/" + (
        "A" * MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES
    )
    with pytest.raises(ValueError, match="trimmed string|UTF-8 byte limit"):
        SemanticContentKey(oversized, "Example", "spell", "A")


def test_frozen_contract_constructors_enforce_their_wire_invariants() -> None:
    runtime = _runtime()
    key = _keys()[0]
    status = _probe().kinds[0]
    manifest = _manifest()
    catalog = _list_result()
    properties, relationships, definition_digest = _definition_parts(key)
    definition = SemanticContentDefinition(
        key,
        f"loc.{key.local_name}.name",
        f"loc.{key.local_name}.description",
        properties,
        relationships,
        definition_digest,
    )

    # Valid directly-constructed records emit closed wire accepted by the public
    # validators; constructors are not a bypass around wire validation.
    assert validate_content_probe_response(
        ContentProbeResult(runtime, (status,)).to_wire(),
        request=ContentProbeRequest(("faction",)),
    ).kinds == (status,)
    assert isinstance(
        validate_content_list_response(catalog.to_wire()), ContentListResult
    )
    assert isinstance(
        validate_content_describe_response(
            ContentDescribeResult(runtime, catalog.catalog_sha256, definition).to_wire(),
            request=ContentDescribeRequest(key, catalog.catalog_sha256),
            catalog=catalog,
        ),
        ContentDescribeResult,
    )

    invalid_factories = (
        lambda: SemanticContentKey(key.raw, "Wrong", key.kind, key.local_name),
        lambda: ContentRuntimeIdentity(
            "wrong-schema", "game", "profile", "bridge", "adapter", "a" * 64
        ),
        lambda: ContentProbeRequest(("spell", "faction")),
        lambda: ContentListRequest("unknown"),  # type: ignore[arg-type]
        lambda: ContentDescribeRequest(key, "A" * 64),
        lambda: ContentKindProbe(
            "faction", True, True, "enum", manifest.sha256, 2, 1, 2, ()
        ),
        lambda: ContentProbeResult(runtime, (status, status)),
        lambda: ContentSourceEntry("bad\nsymbol"),
        lambda: ContentSourceManifest("enum", manifest.entries, "0" * 64),
        lambda: ControllerContentBinding(key, manifest.entries[0].locator, True),
        lambda: ContentDefinitionSummary(key, None, None, "A" * 64),
        lambda: ContentProperty("rules.weight", "number", math.inf),
        lambda: ContentRelationship("engine.index", key),
        lambda: SemanticContentDefinition(
            key, None, None, (), (), "0" * 64
        ),
        lambda: ContentListResult(
            catalog.runtime,
            catalog.kind,
            catalog.source_manifest,
            catalog.bindings,
            catalog.definitions,
            "0" * 64,
        ),
        lambda: ContentListFailure(runtime, "faction", "not-a-reason"),
        lambda: ContentDescribeResult(runtime, "A" * 64, definition),
        lambda: ContentDescribeFailure(
            runtime, key, "not_found", catalog.catalog_sha256
        ),
    )
    for factory in invalid_factories:
        with pytest.raises((TypeError, ValueError)):
            factory()


def test_describe_catalog_binding_is_mandatory_without_expected_summary() -> None:
    catalog = _list_result()
    unknown = semantic_content_key("Example.Base", "faction", "Third Faction")
    request = ContentDescribeRequest(unknown, catalog.catalog_sha256)
    with pytest.raises(ValueError, match="absent from the bound complete catalog"):
        validate_content_describe_response(
            _describe_wire(unknown), request=request, catalog=catalog
        )

    key = _keys()[0]
    response = _describe_wire(key)
    response["definition"]["display_name_key"] = "loc.changed.name"
    properties, relationships, _ = _definition_parts(key)
    response["definition"]["definition_sha256"] = semantic_definition_digest(
        key,
        display_name_key="loc.changed.name",
        description_key=f"loc.{key.local_name}.description",
        properties=properties,
        relationships=relationships,
    )
    with pytest.raises(ValueError, match="display key differs"):
        validate_content_describe_response(
            response,
            request=ContentDescribeRequest(key, catalog.catalog_sha256),
            catalog=catalog,
        )


def test_digest_golden_vectors_order_unicode_and_normalize_signed_zero() -> None:
    unicode_entries = (
        ContentSourceEntry(EnumContentLocator("Zeta", 3)),
        ContentSourceEntry(EnumContentLocator("Äther", 7)),
    )
    assert source_manifest_digest("enum", unicode_entries) == (
        "d232fdb24a77443a5fa3c5171840a19d22db75e0544c1d4955550faf5a39d0c6"
    )
    unit_family = UnitFamilyContentLocator(
        FactionContentLocator(2, 42, "SyntheticFaction"),
        5,
        "SyntheticFaction/BaseUnit",
    )
    unit_family_entry = ContentSourceEntry(unit_family)
    assert source_manifest_digest("registry", (unit_family_entry,)) == (
        "b662d5e6aab01b84906bce56fa154daa45dd216324d08f53f38328143ceadaa9"
    )
    unit_variant_entry = ContentSourceEntry(
        TroopDefinitionContentLocator(
            unit_family,
            "Vanilla",
            5,
            "SyntheticFaction/BaseUnit",
        )
    )
    assert source_manifest_digest("registry", (unit_variant_entry,)) == (
        "08c7df57fc4046b6aeb2708d1fc3fe2eb368a0ebec348423bcd212733ce8a393"
    )
    with pytest.raises(ValueError, match="canonically ordered"):
        ContentSourceManifest(
            "enum",
            tuple(reversed(unicode_entries)),
            "0" * 64,
        )

    key = _keys()[0]
    assert _manifest().sha256 == (
        "b2b548cad9bc62bc44c5e1c611e0d02b382b8fb75fea92a53bf02cbc6924ea03"
    )
    assert _definition_parts(key)[2] == (
        "095a56d0bb352641da63fa356cc2bfdb023499e0852a6dd4a06154bc434b78ad"
    )
    assert _list_result().catalog_sha256 == (
        "85becc2827c7d5694132e7424e981980dcb574bdcec9f034ec855b3a4e179fc9"
    )

    required = ContentProperty("gameplay.fully_playable", "boolean", True)
    negative = ContentProperty("rules.offset", "number", -0.0)
    positive = ContentProperty("rules.offset", "number", 0.0)
    assert math.copysign(1.0, negative.value) == 1.0
    assert semantic_definition_digest(
        key,
        display_name_key=_localization_keys(key)[0],
        description_key=_localization_keys(key)[1],
        properties=(required, negative),
        relationships=(),
    ) == semantic_definition_digest(
        key,
        display_name_key=_localization_keys(key)[0],
        description_key=_localization_keys(key)[1],
        properties=(required, positive),
        relationships=(),
    )


def test_wire_bounds_are_applied_before_item_processing() -> None:
    with pytest.raises(ValueError, match="item limit"):
        validate_content_probe_request(
            {
                "schema": CONTENT_PROBE_REQUEST_SCHEMA,
                "kinds": ["faction"] * (len(CONTENT_KINDS) + 1),
            }
        )

    response = _describe_wire(_keys()[0])
    response["definition"]["properties"][2]["value"] = [
        "x"
    ] * (MAX_CONTENT_PROPERTY_LIST_ITEMS + 1)
    with pytest.raises(ValueError, match="item limit"):
        validate_content_describe_response(response)

    oversized_string = "x" * (MAX_CONTENT_SINGLE_WIRE_STRING_BYTES + 1)
    with pytest.raises(ValueError, match="single wire-string"):
        load_content_json_object(json.dumps({"value": oversized_string}))

    deep: Any = "leaf"
    for _ in range(MAX_CONTENT_WIRE_DEPTH + 1):
        deep = {"child": deep}
    with pytest.raises(ValueError, match="nesting-depth"):
        load_content_json_object(json.dumps(deep))

    cyclic: dict[str, Any] = {}
    cyclic["cycle"] = cyclic
    with pytest.raises(ValueError, match="cyclic object"):
        validate_content_list_request(cyclic)


def test_json_loader_rejects_numeric_overflow_and_normalizes_negative_zero() -> None:
    with pytest.raises(ValueError, match="overflowing JSON number"):
        load_content_json_object('{"value":1e1000000}')
    loaded = load_content_json_object('{"value":-0.0}')
    assert loaded["value"] == 0.0
    assert math.copysign(1.0, loaded["value"]) == 1.0


class MutatingRequestTransport(ScriptedContentTransport):
    def call(self, method: str, params: dict[str, Any]) -> Any:
        if method == "battle.content.probe":
            params["kinds"].clear()
            return _probe_wire()
        if method == "battle.content.list":
            params["kind"] = "spell"
            return _list_wire()
        if method == "battle.content.describe":
            params["semantic_key"] = _keys()[1].raw
            return _describe_wire(_keys()[0])
        return super().call(method, params)


def test_controller_validates_against_immutable_request_snapshots() -> None:
    controller = ContentDiscoveryController(MutatingRequestTransport())
    controller.probe(("faction",))
    assert isinstance(controller.list("faction"), ContentListResult)
    assert isinstance(controller.describe(_keys()[0]), ContentDescribeResult)


class ReentrantContentTransport(ScriptedContentTransport):
    def __init__(self) -> None:
        super().__init__()
        self.controller: ContentDiscoveryController | None = None
        self.reentered = False

    def call(self, method: str, params: dict[str, Any]) -> Any:
        if method == "battle.content.list" and not self.reentered:
            self.reentered = True
            assert self.controller is not None
            self.controller.probe(("faction",))
            return _list_wire()
        return super().call(method, params)


def test_controller_epoch_rejects_reentrant_cache_toctou() -> None:
    transport = ReentrantContentTransport()
    controller = ContentDiscoveryController(transport)
    transport.controller = controller
    controller.probe(("faction",))
    with pytest.raises(RuntimeError, match="invalidated by a reentrant call"):
        controller.list("faction")
    with pytest.raises(RuntimeError, match="complete content list"):
        controller.describe(_keys()[0])


def test_all_required_definition_kinds_are_explicit() -> None:
    assert set(CONTENT_KINDS) == {
        "faction",
        "unit_definition",
        "unit_variant",
        "commander",
        "spell",
        "troop_ability",
        "battle_map_entity",
        "battle_map",
    }
