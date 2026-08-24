"""Controller-only semantic content discovery contracts.

The objects in this module describe versioned game content to privileged engine
controllers.  They are deliberately not observations, policy features, action
identifiers, or an extension of :class:`soc_rl.agents.runner.AgentEnvironment`.

No endpoint implementation is implied by defining these contracts.  A runtime
must enumerate its own manifests and pass the closed validators before a result
can be constructed.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import threading
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeAlias, TypeVar, cast
from urllib.parse import quote, unquote_to_bytes


CONTENT_PROBE_REQUEST_SCHEMA = "soc-content-probe-request/1"
CONTENT_PROBE_SCHEMA = "soc-content-probe/2"
CONTENT_LIST_REQUEST_SCHEMA = "soc-content-list-request/1"
CONTENT_LIST_SCHEMA = "soc-content-list/2"
CONTENT_DESCRIBE_REQUEST_SCHEMA = "soc-content-describe-request/1"
CONTENT_DESCRIBE_SCHEMA = "soc-content-describe/2"
CONTENT_RUNTIME_SCHEMA = "soc-content-runtime/2"
CONTENT_SEMANTIC_KEY_PREFIX = "soc-content://v1/"

MAX_CONTENT_DEFINITIONS_PER_KIND = 32_768
MAX_CONTENT_PROPERTIES_PER_DEFINITION = 256
MAX_CONTENT_RELATIONSHIPS_PER_DEFINITION = 256
MAX_CONTENT_PROPERTY_LIST_ITEMS = 1_024
MAX_CONTENT_TEXT_LENGTH = 4_096
MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES = 2_048
MAX_CONTENT_WIRE_BYTES = 64 * 1_024 * 1_024
MAX_CONTENT_WIRE_NODES = 1_000_000
MAX_CONTENT_WIRE_DEPTH = 16
MAX_CONTENT_OBJECT_FIELDS = 32
MAX_CONTENT_SINGLE_WIRE_STRING_BYTES = 64 * 1_024

_MAX_JSON_NUMBER_TOKEN_LENGTH = 128
_T = TypeVar("_T")

ContentKind: TypeAlias = Literal[
    "battle_map",
    "battle_map_entity",
    "commander",
    "faction",
    "spell",
    "troop_ability",
    "unit_definition",
    "unit_variant",
]
CONTENT_KINDS: tuple[ContentKind, ...] = (
    "battle_map",
    "battle_map_entity",
    "commander",
    "faction",
    "spell",
    "troop_ability",
    "unit_definition",
    "unit_variant",
)

ContentSourceType: TypeAlias = Literal["enum", "registry"]
CONTENT_SOURCE_TYPES: tuple[ContentSourceType, ...] = ("enum", "registry")

ContentLocatorType: TypeAlias = Literal[
    "battle_map_ref",
    "commander_definition",
    "enum_ref",
    "faction_ref",
    "troop_definition_ref",
    "unit_family_ref",
]
CONTENT_LOCATOR_TYPES: tuple[ContentLocatorType, ...] = (
    "battle_map_ref",
    "commander_definition",
    "enum_ref",
    "faction_ref",
    "troop_definition_ref",
    "unit_family_ref",
)

ContentOrigin: TypeAlias = Literal["local_editor", "mod", "official"]
CONTENT_ORIGINS: tuple[ContentOrigin, ...] = (
    "local_editor",
    "mod",
    "official",
)
CONTENT_OFFICIAL_NAMESPACE = "lavapotion.songs-of-conquest"
CONTENT_LOCAL_EDITOR_NAMESPACE = "combatgod.local-editor"
CONTENT_MOD_NAMESPACE_PREFIX = "mod."

BattleMapSource: TypeAlias = Literal["internal", "local_editor"]
BATTLE_MAP_SOURCES: tuple[BattleMapSource, ...] = ("internal", "local_editor")
CONTENT_MAP_DIGEST_DOMAIN = "raw_source_payload_before_compatibility"

TroopUpgradeSlot: TypeAlias = Literal[
    "ArcanaUpgraded",
    "CreationUpgraded",
    "OrderUpgraded",
    "SuperUpgraded",
    "Upgraded",
    "Vanilla",
]
CONTENT_TROOP_UPGRADE_SLOTS: tuple[TroopUpgradeSlot, ...] = (
    "ArcanaUpgraded",
    "CreationUpgraded",
    "OrderUpgraded",
    "SuperUpgraded",
    "Upgraded",
    "Vanilla",
)
# Kept as a public compatibility symbol.  Every /1 kind now has a qualified
# semantic local-name derivation; a runtime may still report an individual kind
# incomplete when its exact bijection or BaseKey qualification fails.
CONTENT_STRUCTURALLY_UNSUPPORTED_KINDS: tuple[ContentKind, ...] = ()

ContentPropertyType: TypeAlias = Literal[
    "boolean",
    "integer",
    "number",
    "string",
    "semantic_key",
    "boolean_list",
    "integer_list",
    "number_list",
    "string_list",
    "semantic_key_list",
]
CONTENT_PROPERTY_TYPES: tuple[ContentPropertyType, ...] = (
    "boolean",
    "integer",
    "number",
    "string",
    "semantic_key",
    "boolean_list",
    "integer_list",
    "number_list",
    "string_list",
    "semantic_key_list",
)

ContentLocalizationCoverage: TypeAlias = Literal["forbidden", "required"]


@dataclass(frozen=True, slots=True)
class ContentKindSemanticCoverage:
    """Minimum fields needed before a kind may claim semantic completeness."""

    kind: ContentKind
    localization_keys: ContentLocalizationCoverage
    required_properties: tuple[tuple[str, ContentPropertyType], ...]
    required_relationships: tuple[tuple[str, ContentKind], ...]


CONTENT_MINIMUM_SEMANTIC_COVERAGE: tuple[ContentKindSemanticCoverage, ...] = (
    ContentKindSemanticCoverage(
        "battle_map",
        "forbidden",
        (
            ("map.ai_players", "integer"),
            ("map.height", "integer"),
            ("map.human_players", "integer"),
            ("map.randomly_generated", "boolean"),
            ("map.width", "integer"),
        ),
        (),
    ),
    ContentKindSemanticCoverage(
        "battle_map_entity",
        "required",
        (
            ("map_entity.is_visible_in_game", "boolean"),
            ("map_entity.show_description_in_minimenu", "boolean"),
        ),
        (),
    ),
    ContentKindSemanticCoverage(
        "commander",
        "required",
        (
            ("gameplay.purchasable_by_ai", "boolean"),
            ("gameplay.purchasable_by_players", "boolean"),
            ("gameplay.selectable_in_level_editor", "boolean"),
            ("gameplay.show_in_codex", "boolean"),
        ),
        (("belongs_to_faction", "faction"),),
    ),
    ContentKindSemanticCoverage(
        "faction",
        "required",
        (("gameplay.fully_playable", "boolean"),),
        (),
    ),
    ContentKindSemanticCoverage(
        "spell",
        "required",
        (
            ("spell.converted_cost", "integer"),
            ("spell.lowest_tier", "integer"),
            ("spell.tier_count", "integer"),
        ),
        (),
    ),
    ContentKindSemanticCoverage(
        "troop_ability",
        "required",
        (
            ("ability.can_be_aborted", "boolean"),
            ("ability.ends_turn", "boolean"),
            ("ability.movement_cost", "integer"),
            ("ability.triggers_reload", "boolean"),
        ),
        (),
    ),
    ContentKindSemanticCoverage(
        "unit_definition",
        "required",
        (),
        (
            ("belongs_to_faction", "faction"),
            ("has_variant", "unit_variant"),
        ),
    ),
    ContentKindSemanticCoverage(
        "unit_variant",
        "required",
        (("combat.has_stats_variant", "boolean"),),
        (
            ("belongs_to_faction", "faction"),
            ("belongs_to_unit_definition", "unit_definition"),
        ),
    ),
)

CONTENT_PROBE_FAILURE_REASONS = (
    "backend_unavailable",
    "binding_roundtrip_mismatch",
    "duplicate_source_locator",
    "duplicate_semantic_key",
    "extra_binding",
    "extra_definition",
    "kind_unavailable",
    "locator_kind_mismatch",
    "manifest_digest_mismatch",
    "manifest_unavailable",
    "missing_binding",
    "missing_definition",
    "provenance_unknown",
    "semantic_local_name_unproven",
    "semantic_coverage_incomplete",
)
CONTENT_LIST_FAILURE_REASONS = (
    "backend_unavailable",
    "kind_unavailable",
    "manifest_incomplete",
)
CONTENT_DESCRIBE_FAILURE_REASONS = (
    "backend_unavailable",
    "catalog_changed",
    "kind_unavailable",
    "manifest_incomplete",
    "not_found",
)

_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_PROPERTY_NAME_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)*\Z"
)
_CONTROLLER_ONLY_PROPERTY_ROOTS = frozenset(
    {
        "addon",
        "availability",
        "campaign",
        "engine",
        "enum",
        "instance",
        "provenance",
        "raw",
        "runtime",
        "serializer",
        "source",
    }
)
_PERCENT_ESCAPE_RE = re.compile(r"%[0-9A-F]{2}")
_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
_JSON_SAFE_INT_MAX = 2**53 - 1


@dataclass(frozen=True, slots=True)
class SemanticContentKey:
    """Canonical semantic type key, independent of a runtime's numeric indices."""

    raw: str
    namespace: str
    kind: ContentKind
    local_name: str

    def __post_init__(self) -> None:
        if type(self.raw) is not str:
            raise TypeError("semantic key raw value must be a string")
        namespace, kind, local_name = _semantic_key_parts(self.raw)
        if (namespace, kind, local_name) != (
            self.namespace,
            self.kind,
            self.local_name,
        ):
            raise ValueError("semantic key components do not match its canonical wire")

    def __str__(self) -> str:
        return self.raw


@dataclass(frozen=True, slots=True)
class ContentRuntimeIdentity:
    schema: str
    game_version: str
    content_profile: str
    bridge_version: str
    adapter: str
    runtime_fingerprint_sha256: str

    def __post_init__(self) -> None:
        _validate_runtime_identity_instance(self)
        _ensure_emitted_wire(self.to_wire(), "content runtime")

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "game_version": self.game_version,
            "content_profile": self.content_profile,
            "bridge_version": self.bridge_version,
            "adapter": self.adapter,
            "runtime_fingerprint_sha256": self.runtime_fingerprint_sha256,
        }


@dataclass(frozen=True, slots=True)
class ContentProbeRequest:
    kinds: tuple[ContentKind, ...] = CONTENT_KINDS

    def __post_init__(self) -> None:
        _require_tuple(self.kinds, "content probe request.kinds")
        if _kind_sequence(list(self.kinds), "content probe request.kinds") != self.kinds:
            raise ValueError("content probe request kinds are not canonical")
        _ensure_emitted_wire(self.to_wire(), "content probe request")

    def to_wire(self) -> dict[str, Any]:
        return {"schema": CONTENT_PROBE_REQUEST_SCHEMA, "kinds": list(self.kinds)}


@dataclass(frozen=True, slots=True)
class ContentListRequest:
    kind: ContentKind

    def __post_init__(self) -> None:
        _content_kind(self.kind, "content list request.kind")
        _ensure_emitted_wire(self.to_wire(), "content list request")

    def to_wire(self) -> dict[str, Any]:
        return {"schema": CONTENT_LIST_REQUEST_SCHEMA, "kind": self.kind}


@dataclass(frozen=True, slots=True)
class ContentDescribeRequest:
    semantic_key: SemanticContentKey
    expected_catalog_sha256: str

    def __post_init__(self) -> None:
        _require_instance(
            self.semantic_key, SemanticContentKey, "content describe request.semantic_key"
        )
        _sha256(
            self.expected_catalog_sha256,
            "content describe request.expected_catalog_sha256",
        )
        _ensure_emitted_wire(self.to_wire(), "content describe request")

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": CONTENT_DESCRIBE_REQUEST_SCHEMA,
            "semantic_key": self.semantic_key.raw,
            "expected_catalog_sha256": self.expected_catalog_sha256,
        }


@dataclass(frozen=True, slots=True)
class ContentKindProbe:
    kind: ContentKind
    supported: bool
    complete: bool
    source_type: ContentSourceType | None
    source_manifest_sha256: str | None
    source_entry_count: int
    binding_count: int
    definition_count: int
    failure_reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        _validate_kind_probe_instance(self)
        _ensure_emitted_wire(self.to_wire(), "content kind probe")

    @property
    def usable(self) -> bool:
        return self.supported and self.complete

    def to_wire(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "supported": self.supported,
            "complete": self.complete,
            "source_type": self.source_type,
            "source_manifest_sha256": self.source_manifest_sha256,
            "source_entry_count": self.source_entry_count,
            "binding_count": self.binding_count,
            "definition_count": self.definition_count,
            "failure_reasons": list(self.failure_reasons),
        }


@dataclass(frozen=True, slots=True)
class ContentProbeResult:
    runtime: ContentRuntimeIdentity
    kinds: tuple[ContentKindProbe, ...]

    def __post_init__(self) -> None:
        _require_instance(self.runtime, ContentRuntimeIdentity, "content probe.runtime")
        _require_tuple(self.kinds, "content probe.kinds")
        if not self.kinds:
            raise ValueError("content probe.kinds must not be empty")
        if len(self.kinds) > len(CONTENT_KINDS):
            raise ValueError("content probe.kinds exceeds the content-kind limit")
        for index, status in enumerate(self.kinds):
            _require_instance(status, ContentKindProbe, f"content probe.kinds[{index}]")
        actual_order = tuple(status.kind for status in self.kinds)
        if actual_order != tuple(sorted(actual_order, key=_canonical_text_sort_key)):
            raise ValueError("content probe kinds must be canonically ordered")
        if len(set(actual_order)) != len(actual_order):
            raise ValueError("content probe contains duplicate kinds")
        _ensure_emitted_wire(self.to_wire(), "content probe")

    @property
    def schema(self) -> str:
        return CONTENT_PROBE_SCHEMA

    def status(self, kind: ContentKind) -> ContentKindProbe:
        validated = _content_kind(kind, "kind")
        for status in self.kinds:
            if status.kind == validated:
                return status
        raise KeyError(f"content kind was not probed: {validated!r}")

    def require_usable(self, kind: ContentKind) -> ContentKindProbe:
        status = self.status(kind)
        if not status.usable:
            reasons = ", ".join(status.failure_reasons)
            raise RuntimeError(
                f"content kind {kind!r} is not complete and usable: {reasons}"
            )
        return status

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": CONTENT_PROBE_SCHEMA,
            "runtime": self.runtime.to_wire(),
            "kinds": [status.to_wire() for status in self.kinds],
        }


@dataclass(frozen=True, slots=True)
class EnumContentLocator:
    """One exact member of the kind's authoritative SoC enum."""

    engine_symbol: str
    engine_value: int

    def __post_init__(self) -> None:
        _engine_symbol(self.engine_symbol, "enum locator.engine_symbol")
        _int32(self.engine_value, "enum locator.engine_value")
        _ensure_emitted_wire(self.to_wire(), "enum locator")

    @property
    def locator_type(self) -> ContentLocatorType:
        return "enum_ref"

    def to_wire(self) -> dict[str, Any]:
        return {
            "type": self.locator_type,
            "engine_symbol": self.engine_symbol,
            "engine_value": self.engine_value,
        }


@dataclass(frozen=True, slots=True)
class FactionContentLocator:
    """Exact ``FactionManifest`` entry identity for one loaded runtime."""

    faction_index: int
    faction_id: int
    faction_symbol: str

    def __post_init__(self) -> None:
        _nonnegative_int32(self.faction_index, "faction locator.faction_index")
        _ushort(self.faction_id, "faction locator.faction_id")
        symbol = _engine_symbol(self.faction_symbol, "faction locator.faction_symbol")
        if symbol in {"None", "Random"} or self.faction_id in {99, 100}:
            raise ValueError("faction locator must not identify a FactionTypes sentinel")
        _ensure_emitted_wire(self.to_wire(), "faction locator")

    @property
    def locator_type(self) -> ContentLocatorType:
        return "faction_ref"

    def to_wire(self) -> dict[str, Any]:
        return {
            "type": self.locator_type,
            "faction_index": self.faction_index,
            "faction_id": self.faction_id,
            "faction_symbol": self.faction_symbol,
        }


@dataclass(frozen=True, slots=True)
class UnitFamilyContentLocator:
    """One ``FactionDefinition.UnitDefinitionEntry``; not a troop asset."""

    faction: FactionContentLocator
    unit_index: int
    base_key: str

    def __post_init__(self) -> None:
        _require_instance(self.faction, FactionContentLocator, "unit family locator.faction")
        _nonnegative_int32(self.unit_index, "unit family locator.unit_index")
        _unit_base_key(self.base_key, "unit family locator.base_key")
        _ensure_emitted_wire(self.to_wire(), "unit family locator")

    @property
    def locator_type(self) -> ContentLocatorType:
        return "unit_family_ref"

    def to_wire(self) -> dict[str, Any]:
        return {
            "type": self.locator_type,
            "faction": self.faction.to_wire(),
            "unit_index": self.unit_index,
            "base_key": self.base_key,
        }


@dataclass(frozen=True, slots=True)
class TroopDefinitionContentLocator:
    """One non-null troop definition in an exact upgrade slot of a unit family."""

    family: UnitFamilyContentLocator
    upgrade_slot: TroopUpgradeSlot
    upgrade_value: int
    base_key: str

    def __post_init__(self) -> None:
        _require_instance(
            self.family, UnitFamilyContentLocator, "troop definition locator.family"
        )
        _upgrade_slot(self.upgrade_slot, "troop definition locator.upgrade_slot")
        _int32(self.upgrade_value, "troop definition locator.upgrade_value")
        _unit_base_key(self.base_key, "troop definition locator.base_key")
        _ensure_emitted_wire(self.to_wire(), "troop definition locator")

    @property
    def locator_type(self) -> ContentLocatorType:
        return "troop_definition_ref"

    def to_wire(self) -> dict[str, Any]:
        return {
            "type": self.locator_type,
            "family": self.family.to_wire(),
            "upgrade_slot": self.upgrade_slot,
            "upgrade_value": self.upgrade_value,
            "base_key": self.base_key,
        }


@dataclass(frozen=True, slots=True)
class CommanderContentLocator:
    """One loaded ``LocalCommanderDefinition`` under its owning faction."""

    faction: FactionContentLocator
    unique_name: str

    def __post_init__(self) -> None:
        _require_instance(self.faction, FactionContentLocator, "commander locator.faction")
        _engine_symbol(self.unique_name, "commander locator.unique_name")
        _ensure_emitted_wire(self.to_wire(), "commander locator")

    @property
    def locator_type(self) -> ContentLocatorType:
        return "commander_definition"

    def to_wire(self) -> dict[str, Any]:
        return {
            "type": self.locator_type,
            "faction": self.faction.to_wire(),
            "unique_name": self.unique_name,
        }


@dataclass(frozen=True, slots=True)
class BattleMapContentLocator:
    """Controller-only identity and raw-source digest for one battle map payload."""

    source: BattleMapSource
    level_type_symbol: str
    level_type_value: int
    relative_path: str
    digest_domain: str
    raw_content_sha256: str

    def __post_init__(self) -> None:
        _battle_map_source(self.source, "battle map locator.source")
        _engine_symbol(self.level_type_symbol, "battle map locator.level_type_symbol")
        _int32(self.level_type_value, "battle map locator.level_type_value")
        _canonical_relative_path(self.relative_path, "battle map locator.relative_path")
        if self.digest_domain != CONTENT_MAP_DIGEST_DOMAIN:
            raise ValueError(
                "battle map locator.digest_domain must identify raw source payload bytes"
            )
        _sha256(self.raw_content_sha256, "battle map locator.raw_content_sha256")
        _ensure_emitted_wire(self.to_wire(), "battle map locator")

    @property
    def locator_type(self) -> ContentLocatorType:
        return "battle_map_ref"

    def to_wire(self) -> dict[str, Any]:
        return {
            "type": self.locator_type,
            "source": self.source,
            "level_type_symbol": self.level_type_symbol,
            "level_type_value": self.level_type_value,
            "relative_path": self.relative_path,
            "digest_domain": self.digest_domain,
            "raw_content_sha256": self.raw_content_sha256,
        }


ContentLocator: TypeAlias = (
    BattleMapContentLocator
    | CommanderContentLocator
    | EnumContentLocator
    | FactionContentLocator
    | TroopDefinitionContentLocator
    | UnitFamilyContentLocator
)


@dataclass(frozen=True, slots=True)
class ContentProvenance:
    """Controller-verified namespace origin; availability is deliberately separate."""

    origin: ContentOrigin
    namespace: str
    mod_service_identifier: str | None

    def __post_init__(self) -> None:
        _validate_provenance_instance(self)
        _ensure_emitted_wire(self.to_wire(), "content provenance")

    def to_wire(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "namespace": self.namespace,
            "mod_service_identifier": self.mod_service_identifier,
        }


@dataclass(frozen=True, slots=True)
class ContentAvailability:
    """Privileged controller evidence; never a policy-observation field."""

    available: bool
    content_profile_available: bool
    addon_available: bool
    campaign_available: bool
    game_config_available: bool
    battle_fixture_usable: bool | None
    required_content_profile: str | None
    required_addons: tuple[str, ...]

    def __post_init__(self) -> None:
        _validate_availability_instance(self)
        _ensure_emitted_wire(self.to_wire(), "content availability")

    def to_wire(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "content_profile_available": self.content_profile_available,
            "addon_available": self.addon_available,
            "campaign_available": self.campaign_available,
            "game_config_available": self.game_config_available,
            "battle_fixture_usable": self.battle_fixture_usable,
            "required_content_profile": self.required_content_profile,
            "required_addons": list(self.required_addons),
        }


@dataclass(frozen=True, slots=True)
class ContentSourceEntry:
    locator: ContentLocator

    def __post_init__(self) -> None:
        _content_locator_instance(self.locator, "content source entry.locator")
        _ensure_emitted_wire(self.to_wire(), "content source entry")

    def to_wire(self) -> dict[str, Any]:
        return {"locator": self.locator.to_wire()}


@dataclass(frozen=True, slots=True)
class ContentSourceManifest:
    source_type: ContentSourceType
    entries: tuple[ContentSourceEntry, ...]
    sha256: str

    def __post_init__(self) -> None:
        _validate_source_manifest_instance(self)
        _ensure_emitted_wire(self.to_wire(), "content source manifest")

    @property
    def entry_count(self) -> int:
        return len(self.entries)

    def to_wire(self) -> dict[str, Any]:
        return {
            "source_type": self.source_type,
            "entry_count": self.entry_count,
            "entries": [entry.to_wire() for entry in self.entries],
            "sha256": self.sha256,
        }


@dataclass(frozen=True, slots=True)
class ControllerContentBinding:
    """Runtime-local engine binding; never part of a semantic definition."""

    semantic_key: SemanticContentKey
    locator: ContentLocator
    provenance: ContentProvenance
    availability: ContentAvailability

    def __post_init__(self) -> None:
        _require_instance(
            self.semantic_key,
            SemanticContentKey,
            "content binding.semantic_key",
        )
        _content_locator_instance(self.locator, "content binding.locator")
        _require_instance(
            self.provenance, ContentProvenance, "content binding.provenance"
        )
        _require_instance(
            self.availability, ContentAvailability, "content binding.availability"
        )
        if self.semantic_key.namespace != self.provenance.namespace:
            raise ValueError(
                "content binding semantic namespace does not match verified provenance"
            )
        _ensure_emitted_wire(self.to_wire(), "content binding")

    def to_wire(self) -> dict[str, Any]:
        return {
            "semantic_key": self.semantic_key.raw,
            "locator": self.locator.to_wire(),
            "provenance": self.provenance.to_wire(),
            "availability": self.availability.to_wire(),
        }


@dataclass(frozen=True, slots=True)
class ContentDefinitionSummary:
    semantic_key: SemanticContentKey
    display_name_key: str | None
    description_key: str | None
    definition_sha256: str

    def __post_init__(self) -> None:
        _require_instance(
            self.semantic_key,
            SemanticContentKey,
            "content definition summary.semantic_key",
        )
        _optional_text(
            self.display_name_key, "content definition summary.display_name_key"
        )
        _optional_text(
            self.description_key, "content definition summary.description_key"
        )
        _validate_localization_coverage(
            self.semantic_key,
            self.display_name_key,
            self.description_key,
            "content definition summary",
        )
        _sha256(
            self.definition_sha256,
            "content definition summary.definition_sha256",
        )
        _ensure_emitted_wire(self.to_wire(), "content definition summary")

    def to_wire(self) -> dict[str, Any]:
        return {
            "semantic_key": self.semantic_key.raw,
            "display_name_key": self.display_name_key,
            "description_key": self.description_key,
            "definition_sha256": self.definition_sha256,
        }


ContentPropertyValue: TypeAlias = (
    bool
    | int
    | float
    | str
    | SemanticContentKey
    | tuple[bool, ...]
    | tuple[int, ...]
    | tuple[float, ...]
    | tuple[str, ...]
    | tuple[SemanticContentKey, ...]
)


@dataclass(frozen=True, slots=True)
class ContentProperty:
    name: str
    value_type: ContentPropertyType
    value: ContentPropertyValue

    def __post_init__(self) -> None:
        name = _property_name(self.name, "content property.name")
        value_type = _property_type(self.value_type, "content property.value_type")
        normalized = _validate_property_value_instance(
            value_type, self.value, "content property.value"
        )
        if name != self.name or value_type != self.value_type:
            raise ValueError("content property fields are not canonical")
        if normalized is not self.value:
            object.__setattr__(self, "value", normalized)
        _ensure_emitted_wire(self.to_wire(), "content property")

    def to_wire(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value_type": self.value_type,
            "value": _property_value_to_wire(self.value_type, self.value),
        }


@dataclass(frozen=True, slots=True)
class ContentRelationship:
    relation: str
    target: SemanticContentKey

    def __post_init__(self) -> None:
        _property_name(self.relation, "content relationship.relation")
        _require_instance(
            self.target, SemanticContentKey, "content relationship.target"
        )
        _ensure_emitted_wire(self.to_wire(), "content relationship")

    def to_wire(self) -> dict[str, Any]:
        return {"relation": self.relation, "target": self.target.raw}


@dataclass(frozen=True, slots=True)
class SemanticContentDefinition:
    semantic_key: SemanticContentKey
    display_name_key: str | None
    description_key: str | None
    properties: tuple[ContentProperty, ...]
    relationships: tuple[ContentRelationship, ...]
    definition_sha256: str

    def __post_init__(self) -> None:
        _validate_semantic_definition_instance(self)
        _ensure_emitted_wire(self.to_wire(), "content definition")

    def to_wire(self) -> dict[str, Any]:
        return {
            "semantic_key": self.semantic_key.raw,
            "display_name_key": self.display_name_key,
            "description_key": self.description_key,
            "properties": [item.to_wire() for item in self.properties],
            "relationships": [item.to_wire() for item in self.relationships],
            "definition_sha256": self.definition_sha256,
        }


@dataclass(frozen=True, slots=True)
class ContentListResult:
    runtime: ContentRuntimeIdentity
    kind: ContentKind
    source_manifest: ContentSourceManifest
    bindings: tuple[ControllerContentBinding, ...]
    definitions: tuple[ContentDefinitionSummary, ...]
    catalog_sha256: str

    def __post_init__(self) -> None:
        _validate_content_list_result_instance(self)
        _ensure_emitted_wire(self.to_wire(), "content list result")

    @classmethod
    def create(
        cls,
        runtime: ContentRuntimeIdentity,
        kind: ContentKind,
        source_manifest: ContentSourceManifest,
        bindings: tuple[ControllerContentBinding, ...],
        definitions: tuple[ContentDefinitionSummary, ...],
    ) -> ContentListResult:
        """Construct a result with its canonical catalog digest."""

        digest = _content_catalog_digest_fields(
            runtime, kind, source_manifest, bindings, definitions
        )
        return cls(runtime, kind, source_manifest, bindings, definitions, digest)

    @property
    def schema(self) -> str:
        return CONTENT_LIST_SCHEMA

    def summary(self, semantic_key: str | SemanticContentKey) -> ContentDefinitionSummary:
        key = _coerce_semantic_key(semantic_key)
        for summary in self.definitions:
            if summary.semantic_key == key:
                return summary
        raise KeyError(f"semantic key is absent from the complete catalog: {key.raw!r}")

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": CONTENT_LIST_SCHEMA,
            "listed": True,
            "runtime": self.runtime.to_wire(),
            "kind": self.kind,
            "source_manifest": self.source_manifest.to_wire(),
            "bindings": [binding.to_wire() for binding in self.bindings],
            "definitions": [definition.to_wire() for definition in self.definitions],
            "catalog_sha256": self.catalog_sha256,
        }


@dataclass(frozen=True, slots=True)
class ContentListFailure:
    runtime: ContentRuntimeIdentity
    kind: ContentKind
    failure_reason: str

    def __post_init__(self) -> None:
        _require_instance(
            self.runtime, ContentRuntimeIdentity, "content list failure.runtime"
        )
        _content_kind(self.kind, "content list failure.kind")
        _known_string(
            self.failure_reason,
            CONTENT_LIST_FAILURE_REASONS,
            "content list failure.failure_reason",
        )
        _ensure_emitted_wire(self.to_wire(), "content list failure")

    @property
    def schema(self) -> str:
        return CONTENT_LIST_SCHEMA

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": CONTENT_LIST_SCHEMA,
            "listed": False,
            "runtime": self.runtime.to_wire(),
            "kind": self.kind,
            "failure_reason": self.failure_reason,
        }


@dataclass(frozen=True, slots=True)
class ContentDescribeResult:
    runtime: ContentRuntimeIdentity
    catalog_sha256: str
    definition: SemanticContentDefinition

    def __post_init__(self) -> None:
        _require_instance(
            self.runtime, ContentRuntimeIdentity, "content describe result.runtime"
        )
        _sha256(self.catalog_sha256, "content describe result.catalog_sha256")
        _require_instance(
            self.definition,
            SemanticContentDefinition,
            "content describe result.definition",
        )
        _ensure_emitted_wire(self.to_wire(), "content describe result")

    @property
    def schema(self) -> str:
        return CONTENT_DESCRIBE_SCHEMA

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": CONTENT_DESCRIBE_SCHEMA,
            "found": True,
            "runtime": self.runtime.to_wire(),
            "catalog_sha256": self.catalog_sha256,
            "definition": self.definition.to_wire(),
        }


@dataclass(frozen=True, slots=True)
class ContentDescribeFailure:
    runtime: ContentRuntimeIdentity
    semantic_key: SemanticContentKey
    failure_reason: str
    current_catalog_sha256: str | None

    def __post_init__(self) -> None:
        _require_instance(
            self.runtime, ContentRuntimeIdentity, "content describe failure.runtime"
        )
        _require_instance(
            self.semantic_key,
            SemanticContentKey,
            "content describe failure.semantic_key",
        )
        reason = _known_string(
            self.failure_reason,
            CONTENT_DESCRIBE_FAILURE_REASONS,
            "content describe failure.failure_reason",
        )
        if reason == "catalog_changed":
            if self.current_catalog_sha256 is None:
                raise ValueError(
                    "catalog_changed must report the current catalog digest"
                )
            _sha256(
                self.current_catalog_sha256,
                "content describe failure.current_catalog_sha256",
            )
        elif self.current_catalog_sha256 is not None:
            raise ValueError(
                "current_catalog_sha256 is only allowed for catalog_changed"
            )
        _ensure_emitted_wire(self.to_wire(), "content describe failure")

    @property
    def schema(self) -> str:
        return CONTENT_DESCRIBE_SCHEMA

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": CONTENT_DESCRIBE_SCHEMA,
            "found": False,
            "runtime": self.runtime.to_wire(),
            "semantic_key": self.semantic_key.raw,
            "failure_reason": self.failure_reason,
            "current_catalog_sha256": self.current_catalog_sha256,
        }


class ContentDiscoveryTransport(Protocol):
    """Narrow injected transport used only by the engine controller."""

    def call(self, method: str, params: dict[str, Any]) -> Any: ...


class ContentDiscoveryController:
    """Validated controller facade for ``battle.content.*`` RPC concepts.

    This class intentionally has no policy callback, tensor conversion, Gym wrapper,
    AgentEnvironment adapter, or implicit projection into observations.
    """

    __slots__ = ("_transport", "_probe", "_catalogs", "_lock", "_epoch")

    def __init__(self, transport: ContentDiscoveryTransport) -> None:
        caller = getattr(transport, "call", None)
        if not callable(caller):
            raise TypeError("content discovery transport must provide call(method, params)")
        self._transport = transport
        self._probe: ContentProbeResult | None = None
        self._catalogs: dict[ContentKind, ContentListResult] = {}
        self._lock = threading.RLock()
        self._epoch = 0

    def _begin_transaction(self) -> int:
        self._epoch += 1
        return self._epoch

    def _require_transaction_epoch(self, epoch: int) -> None:
        if self._epoch != epoch:
            raise RuntimeError(
                "content discovery transaction was invalidated by a reentrant call"
            )

    def probe(
        self, kinds: tuple[ContentKind, ...] = CONTENT_KINDS
    ) -> ContentProbeResult:
        request = ContentProbeRequest(kinds)
        with self._lock:
            epoch = self._begin_transaction()
            # A failed re-probe must not leave a catalog from a runtime identity
            # which may have changed.
            self._probe = None
            self._catalogs.clear()
        raw = self._transport.call(
            "battle.content.probe", _detached_wire_copy(request.to_wire())
        )
        result = validate_content_probe_response(raw, request=request)
        with self._lock:
            self._require_transaction_epoch(epoch)
            self._probe = result
            return result

    def list(self, kind: ContentKind) -> ContentListResult | ContentListFailure:
        with self._lock:
            if self._probe is None:
                raise RuntimeError("content probe is required before list")
            probe = self._probe
            status = probe.require_usable(kind)
            request = ContentListRequest(status.kind)
            epoch = self._begin_transaction()
            # Never retain an older complete catalog after a failed refresh.
            self._catalogs.pop(status.kind, None)
        raw = self._transport.call(
            "battle.content.list", _detached_wire_copy(request.to_wire())
        )
        result = validate_content_list_response(
            raw,
            request=request,
            probe=probe,
        )
        with self._lock:
            self._require_transaction_epoch(epoch)
            if isinstance(result, ContentListResult):
                self._catalogs[result.kind] = result
            return result

    def describe(
        self, semantic_key: str | SemanticContentKey
    ) -> ContentDescribeResult | ContentDescribeFailure:
        key = _coerce_semantic_key(semantic_key)
        with self._lock:
            catalog = self._catalogs.get(key.kind)
            if catalog is None:
                raise RuntimeError("a complete content list is required before describe")
            summary = catalog.summary(key)
            request = ContentDescribeRequest(key, catalog.catalog_sha256)
            epoch = self._begin_transaction()
            # Re-adopt this cached catalog only after the describe response validates.
            self._catalogs.pop(key.kind, None)
        raw = self._transport.call(
            "battle.content.describe", _detached_wire_copy(request.to_wire())
        )
        result = validate_content_describe_response(
            raw,
            request=request,
            catalog=catalog,
            expected_summary=summary,
        )
        with self._lock:
            self._require_transaction_epoch(epoch)
            if isinstance(result, ContentDescribeResult):
                self._catalogs[key.kind] = catalog
            return result


def semantic_content_key(
    namespace: str, kind: ContentKind, local_name: str
) -> SemanticContentKey:
    """Create a canonical case-preserving, percent-encoded semantic key."""

    namespace = _semantic_component(namespace, "namespace")
    kind = _content_kind(kind, "kind")
    local_name = _semantic_component(local_name, "local_name")
    raw = (
        CONTENT_SEMANTIC_KEY_PREFIX
        + _encode_semantic_component(namespace)
        + "/"
        + kind
        + "/"
        + _encode_semantic_component(local_name)
    )
    if len(raw.encode("ascii")) > MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES:
        raise ValueError(
            "semantic key exceeds the canonical escaped-wire byte limit"
        )
    return SemanticContentKey(raw, namespace, kind, local_name)


def parse_semantic_content_key(value: Any) -> SemanticContentKey:
    raw = _string(
        value,
        "semantic_key",
        max_length=MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES,
        max_utf8_bytes=MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES,
    )
    namespace, kind, local_name = _semantic_key_parts(raw)
    return SemanticContentKey(raw, namespace, kind, local_name)


def validate_content_probe_request(value: Any) -> ContentProbeRequest:
    raw = _wire_mapping_snapshot(value, "content probe request")
    _exact_keys(raw, {"schema", "kinds"}, "content probe request")
    _expect_schema(raw["schema"], CONTENT_PROBE_REQUEST_SCHEMA, "content probe request")
    kinds = _kind_sequence(raw["kinds"], "content probe request.kinds")
    return ContentProbeRequest(kinds)


def validate_content_list_request(value: Any) -> ContentListRequest:
    raw = _wire_mapping_snapshot(value, "content list request")
    _exact_keys(raw, {"schema", "kind"}, "content list request")
    _expect_schema(raw["schema"], CONTENT_LIST_REQUEST_SCHEMA, "content list request")
    return ContentListRequest(_content_kind(raw["kind"], "content list request.kind"))


def validate_content_describe_request(value: Any) -> ContentDescribeRequest:
    raw = _wire_mapping_snapshot(value, "content describe request")
    _exact_keys(
        raw,
        {"schema", "semantic_key", "expected_catalog_sha256"},
        "content describe request",
    )
    _expect_schema(
        raw["schema"], CONTENT_DESCRIBE_REQUEST_SCHEMA, "content describe request"
    )
    return ContentDescribeRequest(
        parse_semantic_content_key(raw["semantic_key"]),
        _sha256(raw["expected_catalog_sha256"], "expected_catalog_sha256"),
    )


def validate_content_probe_response(
    value: Any,
    *,
    request: Mapping[str, Any] | ContentProbeRequest | None = None,
) -> ContentProbeResult:
    raw = _wire_mapping_snapshot(value, "content probe response")
    _exact_keys(raw, {"schema", "runtime", "kinds"}, "content probe response")
    _expect_schema(raw["schema"], CONTENT_PROBE_SCHEMA, "content probe response")
    runtime = _runtime_identity(raw["runtime"])
    raw_kinds = _bounded_list(
        raw["kinds"],
        "content probe response.kinds",
        max_items=len(CONTENT_KINDS),
    )
    if not raw_kinds:
        raise ValueError("content probe response.kinds must not be empty")
    statuses = tuple(
        _kind_probe(item, f"content probe response.kinds[{index}]")
        for index, item in enumerate(raw_kinds)
    )
    actual_order = tuple(status.kind for status in statuses)
    if actual_order != tuple(sorted(actual_order, key=_canonical_text_sort_key)):
        raise ValueError("content probe response kinds must be canonically ordered")
    if len(set(actual_order)) != len(actual_order):
        raise ValueError("content probe response contains duplicate kinds")
    if request is not None:
        expected = (
            request
            if isinstance(request, ContentProbeRequest)
            else validate_content_probe_request(request)
        )
        if actual_order != expected.kinds:
            raise ValueError(
                "content probe response must contain every requested kind exactly once"
            )
    return ContentProbeResult(runtime, statuses)


def validate_content_list_response(
    value: Any,
    *,
    request: Mapping[str, Any] | ContentListRequest | None = None,
    probe: ContentProbeResult | None = None,
) -> ContentListResult | ContentListFailure:
    raw = _wire_mapping_snapshot(value, "content list response")
    listed = _required_bool(raw.get("listed"), "content list response.listed")
    request_value = None
    if request is not None:
        request_value = (
            request
            if isinstance(request, ContentListRequest)
            else validate_content_list_request(request)
        )
    if not listed:
        _exact_keys(
            raw,
            {"schema", "listed", "runtime", "kind", "failure_reason"},
            "content list failure",
        )
        _expect_schema(raw["schema"], CONTENT_LIST_SCHEMA, "content list failure")
        runtime = _runtime_identity(raw["runtime"])
        kind = _content_kind(raw["kind"], "content list failure.kind")
        _bind_list_context(kind, runtime, request_value, probe)
        reason = _known_string(
            raw["failure_reason"],
            CONTENT_LIST_FAILURE_REASONS,
            "content list failure.failure_reason",
        )
        return ContentListFailure(runtime, kind, reason)

    _exact_keys(
        raw,
        {
            "schema",
            "listed",
            "runtime",
            "kind",
            "source_manifest",
            "bindings",
            "definitions",
            "catalog_sha256",
        },
        "content list response",
    )
    _expect_schema(raw["schema"], CONTENT_LIST_SCHEMA, "content list response")
    runtime = _runtime_identity(raw["runtime"])
    kind = _content_kind(raw["kind"], "content list response.kind")
    status = _bind_list_context(kind, runtime, request_value, probe)
    manifest = _source_manifest(raw["source_manifest"])
    bindings = _controller_bindings(raw["bindings"], kind, manifest)
    definitions = _definition_summaries(raw["definitions"], kind)
    _require_manifest_roundtrip(manifest, bindings, definitions)
    if status is not None:
        if manifest.source_type != status.source_type:
            raise ValueError("content list source type differs from its probe")
        if manifest.sha256 != status.source_manifest_sha256:
            raise ValueError("content list source manifest digest differs from its probe")
        if manifest.entry_count != status.source_entry_count:
            raise ValueError("content list source count differs from its probe")
        if len(bindings) != status.binding_count:
            raise ValueError("content list binding count differs from its probe")
        if len(definitions) != status.definition_count:
            raise ValueError("content list definition count differs from its probe")
    result = ContentListResult(
        runtime,
        kind,
        manifest,
        bindings,
        definitions,
        _sha256(raw["catalog_sha256"], "content list catalog_sha256"),
    )
    expected_digest = content_catalog_digest(result)
    if result.catalog_sha256 != expected_digest:
        raise ValueError("content list catalog digest does not match its contents")
    return result


def validate_content_describe_response(
    value: Any,
    *,
    request: Mapping[str, Any] | ContentDescribeRequest | None = None,
    catalog: ContentListResult | None = None,
    expected_summary: ContentDefinitionSummary | None = None,
) -> ContentDescribeResult | ContentDescribeFailure:
    raw = _wire_mapping_snapshot(value, "content describe response")
    found = _required_bool(raw.get("found"), "content describe response.found")
    request_value = None
    if request is not None:
        request_value = (
            request
            if isinstance(request, ContentDescribeRequest)
            else validate_content_describe_request(request)
        )
    if catalog is not None and request_value is not None:
        if catalog.kind != request_value.semantic_key.kind:
            raise ValueError("content describe catalog kind does not match request key")
        if catalog.catalog_sha256 != request_value.expected_catalog_sha256:
            raise ValueError("content describe request is not bound to its catalog")
        _catalog_summary_and_binding(catalog, request_value.semantic_key)
    if not found:
        _exact_keys(
            raw,
            {
                "schema",
                "found",
                "runtime",
                "semantic_key",
                "failure_reason",
                "current_catalog_sha256",
            },
            "content describe failure",
        )
        _expect_schema(raw["schema"], CONTENT_DESCRIBE_SCHEMA, "content describe failure")
        runtime = _runtime_identity(raw["runtime"])
        key = parse_semantic_content_key(raw["semantic_key"])
        reason = _known_string(
            raw["failure_reason"],
            CONTENT_DESCRIBE_FAILURE_REASONS,
            "content describe failure.failure_reason",
        )
        current_raw = raw["current_catalog_sha256"]
        current = (
            None
            if current_raw is None
            else _sha256(current_raw, "current_catalog_sha256")
        )
        if reason == "catalog_changed":
            if current is None:
                raise ValueError("catalog_changed must report the current catalog digest")
            if (
                request_value is not None
                and current == request_value.expected_catalog_sha256
            ):
                raise ValueError("catalog_changed digest must differ from the request")
            if catalog is not None and current == catalog.catalog_sha256:
                raise ValueError("catalog_changed digest must differ from the catalog")
        elif current is not None:
            raise ValueError(
                "current_catalog_sha256 is only allowed for catalog_changed"
            )
        _bind_describe_context(runtime, key, request_value, catalog)
        if catalog is not None and reason in {
            "kind_unavailable",
            "manifest_incomplete",
            "not_found",
        }:
            raise ValueError(
                "content describe failure contradicts the bound complete catalog; "
                "the runtime must report catalog_changed or backend_unavailable"
            )
        return ContentDescribeFailure(runtime, key, reason, current)

    _exact_keys(
        raw,
        {"schema", "found", "runtime", "catalog_sha256", "definition"},
        "content describe response",
    )
    _expect_schema(raw["schema"], CONTENT_DESCRIBE_SCHEMA, "content describe response")
    runtime = _runtime_identity(raw["runtime"])
    catalog_digest = _sha256(
        raw["catalog_sha256"], "content describe catalog_sha256"
    )
    definition = _semantic_definition(raw["definition"])
    _bind_describe_context(runtime, definition.semantic_key, request_value, catalog)
    if request_value is not None:
        if catalog_digest != request_value.expected_catalog_sha256:
            raise ValueError("content describe result came from another catalog")
        if definition.semantic_key != request_value.semantic_key:
            raise ValueError("content describe result returned another semantic key")
    if catalog is not None and catalog_digest != catalog.catalog_sha256:
        raise ValueError("content describe result catalog does not match list")
    bound_summary = None
    if catalog is not None:
        bound_summary = _catalog_summary_and_binding(catalog, definition.semantic_key)
    if expected_summary is not None and bound_summary is not None:
        if expected_summary != bound_summary:
            raise ValueError("expected content summary differs from the bound catalog")
    summary_to_check = expected_summary if expected_summary is not None else bound_summary
    if summary_to_check is not None:
        if definition.semantic_key != summary_to_check.semantic_key:
            raise ValueError("content definition does not match expected summary key")
        if definition.display_name_key != summary_to_check.display_name_key:
            raise ValueError("content definition display key differs from list summary")
        if definition.description_key != summary_to_check.description_key:
            raise ValueError("content definition description key differs from list summary")
        if definition.definition_sha256 != summary_to_check.definition_sha256:
            raise ValueError("content definition digest differs from list summary")
    return ContentDescribeResult(runtime, catalog_digest, definition)


def source_manifest_digest(
    source_type: ContentSourceType,
    entries: tuple[ContentSourceEntry, ...] | list[ContentSourceEntry],
) -> str:
    source_type = _source_type(source_type, "source_type")
    validated_entries = _validated_source_entries(entries, "source entries")
    enum_flags = tuple(
        type(entry.locator) is EnumContentLocator for entry in validated_entries
    )
    if source_type == "enum" and not all(enum_flags):
        raise ValueError("enum source digests require enum_ref locators")
    if source_type == "registry" and any(enum_flags):
        raise ValueError("registry source digests reject enum_ref locators")
    document = {
        "source_type": source_type,
        "entries": [entry.to_wire() for entry in validated_entries],
    }
    return _canonical_sha256(document)


def semantic_definition_digest(
    semantic_key: str | SemanticContentKey,
    *,
    display_name_key: str | None,
    description_key: str | None,
    properties: tuple[ContentProperty, ...] | list[ContentProperty],
    relationships: tuple[ContentRelationship, ...] | list[ContentRelationship],
) -> str:
    key = _coerce_semantic_key(semantic_key)
    display = _optional_text(display_name_key, "display_name_key")
    description = _optional_text(description_key, "description_key")
    validated_properties = _validated_properties(
        properties, "semantic definition properties"
    )
    validated_relationships = _validated_relationships(
        relationships, "semantic definition relationships"
    )
    _validate_semantic_coverage(
        key,
        display,
        description,
        validated_properties,
        validated_relationships,
        "semantic definition",
    )
    document = {
        "semantic_key": key.raw,
        "display_name_key": display,
        "description_key": description,
        "properties": [item.to_wire() for item in validated_properties],
        "relationships": [item.to_wire() for item in validated_relationships],
    }
    return _canonical_sha256(document)


def content_catalog_digest(result: ContentListResult) -> str:
    _require_instance(result, ContentListResult, "content list result")
    return _content_catalog_digest_fields(
        result.runtime,
        result.kind,
        result.source_manifest,
        result.bindings,
        result.definitions,
    )


def _content_catalog_digest_fields(
    runtime: ContentRuntimeIdentity,
    kind: ContentKind,
    source_manifest: ContentSourceManifest,
    bindings: tuple[ControllerContentBinding, ...],
    definitions: tuple[ContentDefinitionSummary, ...],
) -> str:
    _validate_content_catalog_components(
        runtime, kind, source_manifest, bindings, definitions
    )
    document = {
        "runtime": runtime.to_wire(),
        "kind": kind,
        "source_manifest": source_manifest.to_wire(),
        "bindings": [binding.to_wire() for binding in bindings],
        "definitions": [definition.to_wire() for definition in definitions],
    }
    return _canonical_sha256(document)


def load_content_json_object(document: str | bytes | bytearray) -> dict[str, Any]:
    """Load one bounded wire object with strict JSON-number handling."""

    if not isinstance(document, (str, bytes, bytearray)):
        raise TypeError("content-discovery JSON must be str, bytes, or bytearray")
    if len(document) > MAX_CONTENT_WIRE_BYTES:
        raise ValueError("content-discovery JSON exceeds the wire-byte limit")
    try:
        if isinstance(document, str):
            _bounded_utf8_size(
                document,
                MAX_CONTENT_WIRE_BYTES,
                "content-discovery JSON exceeds the wire-byte limit",
            )
            wire_bytes = document.encode("utf-8", "strict")
        else:
            wire_bytes = bytes(document)
    except UnicodeEncodeError as exc:
        raise ValueError("content-discovery JSON must be valid UTF-8") from exc
    if len(wire_bytes) > MAX_CONTENT_WIRE_BYTES:
        raise ValueError("content-discovery JSON exceeds the wire-byte limit")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON object key: {key!r}")
            result[key] = value
        return result

    def strict_integer(token: str) -> int:
        if len(token) > _MAX_JSON_NUMBER_TOKEN_LENGTH:
            raise ValueError("JSON integer token exceeds the number-token limit")
        value = int(token, 10)
        return _json_safe_int(value, "JSON integer")

    def strict_number(token: str) -> float:
        if len(token) > _MAX_JSON_NUMBER_TOKEN_LENGTH:
            raise ValueError("JSON number token exceeds the number-token limit")
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("non-finite or overflowing JSON number")
        return 0.0 if value == 0.0 else value

    try:
        value = json.loads(
            wire_bytes,
            object_pairs_hook=unique_object,
            parse_int=strict_integer,
            parse_float=strict_number,
            parse_constant=lambda token: (_ for _ in ()).throw(
                ValueError(f"non-finite JSON number: {token}")
            ),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid content-discovery JSON") from exc
    if not isinstance(value, dict):
        raise TypeError("content-discovery JSON must contain one object")
    return _wire_mapping_snapshot(value, "content-discovery JSON")


def _semantic_key_parts(raw: str) -> tuple[str, ContentKind, str]:
    if type(raw) is not str:
        raise TypeError("semantic key must be a string")
    raw = _string(
        raw,
        "semantic_key",
        max_length=MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES,
        max_utf8_bytes=MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES,
    )
    if not raw.startswith(CONTENT_SEMANTIC_KEY_PREFIX):
        raise ValueError(
            f"semantic key must start with {CONTENT_SEMANTIC_KEY_PREFIX!r}"
        )
    suffix = raw[len(CONTENT_SEMANTIC_KEY_PREFIX) :]
    parts = suffix.split("/")
    if len(parts) != 3:
        raise ValueError(
            "semantic key must contain exactly namespace/kind/local-name components"
        )
    encoded_namespace, raw_kind, encoded_local_name = parts
    namespace = _decode_semantic_component(encoded_namespace, "namespace")
    kind = _content_kind(raw_kind, "semantic key kind")
    local_name = _decode_semantic_component(encoded_local_name, "local_name")
    canonical = (
        CONTENT_SEMANTIC_KEY_PREFIX
        + _encode_semantic_component(namespace)
        + "/"
        + kind
        + "/"
        + _encode_semantic_component(local_name)
    )
    if raw != canonical:
        raise ValueError("semantic key is not canonically percent-encoded")
    return namespace, kind, local_name


def _encode_semantic_component(value: str) -> str:
    return quote(value, safe="-._~", encoding="utf-8", errors="strict")


def _decode_semantic_component(value: str, path: str) -> str:
    if not value:
        raise ValueError(f"semantic key {path} component must not be empty")
    cursor = 0
    while cursor < len(value):
        if value[cursor] != "%":
            cursor += 1
            continue
        escape = value[cursor : cursor + 3]
        if _PERCENT_ESCAPE_RE.fullmatch(escape) is None:
            raise ValueError(
                f"semantic key {path} contains a malformed or lowercase escape"
            )
        cursor += 3
    try:
        decoded = unquote_to_bytes(value).decode("utf-8", "strict")
    except UnicodeDecodeError as exc:
        raise ValueError(f"semantic key {path} is not valid UTF-8") from exc
    decoded = _semantic_component(decoded, path)
    if _encode_semantic_component(decoded) != value:
        raise ValueError(f"semantic key {path} is not minimally percent-encoded")
    return decoded


def _semantic_component(value: Any, path: str) -> str:
    text = _string(value, path, max_length=512)
    if unicodedata.normalize("NFC", text) != text:
        raise ValueError(f"{path} must use Unicode NFC normalization")
    if text in {".", ".."}:
        raise ValueError(f"{path} must not be a dot path component")
    if any(unicodedata.category(character).startswith("C") for character in text):
        raise ValueError(f"{path} must not contain control/format characters")
    return text


def _coerce_semantic_key(value: str | SemanticContentKey) -> SemanticContentKey:
    if type(value) is SemanticContentKey:
        return value
    return parse_semantic_content_key(value)


def _runtime_identity(value: Any) -> ContentRuntimeIdentity:
    raw = _mapping(value, "content runtime")
    _exact_keys(
        raw,
        {
            "schema",
            "game_version",
            "content_profile",
            "bridge_version",
            "adapter",
            "runtime_fingerprint_sha256",
        },
        "content runtime",
    )
    _expect_schema(raw["schema"], CONTENT_RUNTIME_SCHEMA, "content runtime")
    return ContentRuntimeIdentity(
        CONTENT_RUNTIME_SCHEMA,
        _identity_text(
            raw["game_version"], "content runtime.game_version", max_length=256
        ),
        _identity_text(
            raw["content_profile"], "content runtime.content_profile", max_length=256
        ),
        _identity_text(
            raw["bridge_version"], "content runtime.bridge_version", max_length=256
        ),
        _identity_text(raw["adapter"], "content runtime.adapter", max_length=256),
        _sha256(
            raw["runtime_fingerprint_sha256"],
            "content runtime.runtime_fingerprint_sha256",
        ),
    )


def _kind_probe(value: Any, path: str) -> ContentKindProbe:
    raw = _mapping(value, path)
    _exact_keys(
        raw,
        {
            "kind",
            "supported",
            "complete",
            "source_type",
            "source_manifest_sha256",
            "source_entry_count",
            "binding_count",
            "definition_count",
            "failure_reasons",
        },
        path,
    )
    kind = _content_kind(raw["kind"], f"{path}.kind")
    supported = _required_bool(raw["supported"], f"{path}.supported")
    complete = _required_bool(raw["complete"], f"{path}.complete")
    source_type = (
        None
        if raw["source_type"] is None
        else _source_type(raw["source_type"], f"{path}.source_type")
    )
    digest = (
        None
        if raw["source_manifest_sha256"] is None
        else _sha256(raw["source_manifest_sha256"], f"{path}.source_manifest_sha256")
    )
    source_count = _bounded_count(raw["source_entry_count"], f"{path}.source_entry_count")
    binding_count = _bounded_count(raw["binding_count"], f"{path}.binding_count")
    definition_count = _bounded_count(
        raw["definition_count"], f"{path}.definition_count"
    )
    reasons = _known_string_sequence(
        raw["failure_reasons"], CONTENT_PROBE_FAILURE_REASONS, f"{path}.failure_reasons"
    )
    if complete:
        if kind in CONTENT_STRUCTURALLY_UNSUPPORTED_KINDS:
            raise ValueError(
                f"{path}.complete is forbidden until a stable semantic local_name "
                f"roundtrip is qualified for {kind}"
            )
        if not supported:
            raise ValueError(f"{path}.complete requires supported=true")
        if source_type is None or digest is None:
            raise ValueError(f"{path}.complete requires a source type and digest")
        if not (source_count == binding_count == definition_count):
            raise ValueError(f"{path} complete roundtrip counts must be equal")
        if reasons:
            raise ValueError(f"{path}.complete must not report failure reasons")
    else:
        if not reasons:
            raise ValueError(f"{path} incomplete status requires failure reasons")
        if not supported and (
            source_type is not None
            or digest is not None
            or source_count != 0
            or binding_count != 0
            or definition_count != 0
        ):
            raise ValueError(f"{path} unsupported status must not claim manifest data")
        if supported and source_type is None:
            raise ValueError(f"{path} supported status requires source_type")
    return ContentKindProbe(
        kind,
        supported,
        complete,
        source_type,
        digest,
        source_count,
        binding_count,
        definition_count,
        reasons,
    )


def _source_manifest(value: Any) -> ContentSourceManifest:
    raw = _mapping(value, "content source manifest")
    _exact_keys(
        raw,
        {"source_type", "entry_count", "entries", "sha256"},
        "content source manifest",
    )
    source_type = _source_type(raw["source_type"], "content source manifest.source_type")
    count = _bounded_count(raw["entry_count"], "content source manifest.entry_count")
    raw_entries = _bounded_list(
        raw["entries"],
        "content source manifest.entries",
        max_items=MAX_CONTENT_DEFINITIONS_PER_KIND,
    )
    if len(raw_entries) != count:
        raise ValueError("content source manifest entry_count does not match entries")
    entries: list[ContentSourceEntry] = []
    locators: set[ContentLocator] = set()
    for index, item in enumerate(raw_entries):
        path = f"content source manifest.entries[{index}]"
        entry = _mapping(item, path)
        _exact_keys(entry, {"locator"}, path)
        locator = _content_locator(entry["locator"], f"{path}.locator")
        if locator in locators:
            raise ValueError("content source manifest contains a duplicate source locator")
        locators.add(locator)
        entries.append(ContentSourceEntry(locator))
    expected_order = sorted(entries, key=lambda item: _locator_sort_key(item.locator))
    if entries != expected_order:
        raise ValueError("content source manifest entries must be canonically ordered")
    digest = _sha256(raw["sha256"], "content source manifest.sha256")
    expected_digest = source_manifest_digest(source_type, entries)
    if digest != expected_digest:
        raise ValueError("content source manifest digest does not match its entries")
    return ContentSourceManifest(source_type, tuple(entries), digest)


def _content_locator(value: Any, path: str) -> ContentLocator:
    raw = _mapping(value, path)
    locator_type = _locator_type(raw.get("type"), f"{path}.type")
    if locator_type == "enum_ref":
        _exact_keys(raw, {"type", "engine_symbol", "engine_value"}, path)
        return EnumContentLocator(
            _engine_symbol(raw["engine_symbol"], f"{path}.engine_symbol"),
            _int32(raw["engine_value"], f"{path}.engine_value"),
        )
    if locator_type == "faction_ref":
        _exact_keys(
            raw,
            {"type", "faction_index", "faction_id", "faction_symbol"},
            path,
        )
        return FactionContentLocator(
            _nonnegative_int32(raw["faction_index"], f"{path}.faction_index"),
            _ushort(raw["faction_id"], f"{path}.faction_id"),
            _engine_symbol(raw["faction_symbol"], f"{path}.faction_symbol"),
        )
    if locator_type == "unit_family_ref":
        _exact_keys(raw, {"type", "faction", "unit_index", "base_key"}, path)
        faction = _content_locator(raw["faction"], f"{path}.faction")
        if type(faction) is not FactionContentLocator:
            raise ValueError(f"{path}.faction must be a faction_ref")
        return UnitFamilyContentLocator(
            faction,
            _nonnegative_int32(raw["unit_index"], f"{path}.unit_index"),
            _unit_base_key(raw["base_key"], f"{path}.base_key"),
        )
    if locator_type == "troop_definition_ref":
        _exact_keys(
            raw,
            {"type", "family", "upgrade_slot", "upgrade_value", "base_key"},
            path,
        )
        family = _content_locator(raw["family"], f"{path}.family")
        if type(family) is not UnitFamilyContentLocator:
            raise ValueError(f"{path}.family must be a unit_family_ref")
        return TroopDefinitionContentLocator(
            family,
            _upgrade_slot(raw["upgrade_slot"], f"{path}.upgrade_slot"),
            _int32(raw["upgrade_value"], f"{path}.upgrade_value"),
            _unit_base_key(raw["base_key"], f"{path}.base_key"),
        )
    if locator_type == "commander_definition":
        _exact_keys(raw, {"type", "faction", "unique_name"}, path)
        faction = _content_locator(raw["faction"], f"{path}.faction")
        if type(faction) is not FactionContentLocator:
            raise ValueError(f"{path}.faction must be a faction_ref")
        return CommanderContentLocator(
            faction,
            _engine_symbol(raw["unique_name"], f"{path}.unique_name"),
        )
    _exact_keys(
        raw,
        {
            "type",
            "source",
            "level_type_symbol",
            "level_type_value",
            "relative_path",
            "digest_domain",
            "raw_content_sha256",
        },
        path,
    )
    return BattleMapContentLocator(
        _battle_map_source(raw["source"], f"{path}.source"),
        _engine_symbol(raw["level_type_symbol"], f"{path}.level_type_symbol"),
        _int32(raw["level_type_value"], f"{path}.level_type_value"),
        _canonical_relative_path(raw["relative_path"], f"{path}.relative_path"),
        _string(raw["digest_domain"], f"{path}.digest_domain", max_length=64),
        _sha256(raw["raw_content_sha256"], f"{path}.raw_content_sha256"),
    )


def _content_provenance(value: Any, path: str) -> ContentProvenance:
    raw = _mapping(value, path)
    _exact_keys(raw, {"origin", "namespace", "mod_service_identifier"}, path)
    return ContentProvenance(
        _content_origin(raw["origin"], f"{path}.origin"),
        _semantic_component(raw["namespace"], f"{path}.namespace"),
        (
            None
            if raw["mod_service_identifier"] is None
            else _mod_service_identifier(
                raw["mod_service_identifier"], f"{path}.mod_service_identifier"
            )
        ),
    )


def _content_availability(value: Any, path: str) -> ContentAvailability:
    raw = _mapping(value, path)
    _exact_keys(
        raw,
        {
            "available",
            "content_profile_available",
            "addon_available",
            "campaign_available",
            "game_config_available",
            "battle_fixture_usable",
            "required_content_profile",
            "required_addons",
        },
        path,
    )
    fixture_raw = raw["battle_fixture_usable"]
    fixture_usable = (
        None
        if fixture_raw is None
        else _required_bool(fixture_raw, f"{path}.battle_fixture_usable")
    )
    profile_raw = raw["required_content_profile"]
    required_profile = (
        None
        if profile_raw is None
        else _identity_text(profile_raw, f"{path}.required_content_profile", max_length=256)
    )
    raw_addons = _bounded_list(raw["required_addons"], f"{path}.required_addons", max_items=64)
    required_addons = tuple(
        _identity_text(item, f"{path}.required_addons[{index}]", max_length=256)
        for index, item in enumerate(raw_addons)
    )
    return ContentAvailability(
        _required_bool(raw["available"], f"{path}.available"),
        _required_bool(
            raw["content_profile_available"], f"{path}.content_profile_available"
        ),
        _required_bool(raw["addon_available"], f"{path}.addon_available"),
        _required_bool(raw["campaign_available"], f"{path}.campaign_available"),
        _required_bool(
            raw["game_config_available"], f"{path}.game_config_available"
        ),
        fixture_usable,
        required_profile,
        required_addons,
    )


def _controller_bindings(
    value: Any, kind: ContentKind, manifest: ContentSourceManifest
) -> tuple[ControllerContentBinding, ...]:
    raw_items = _bounded_list(
        value,
        "content bindings",
        max_items=MAX_CONTENT_DEFINITIONS_PER_KIND,
    )
    bindings: list[ControllerContentBinding] = []
    semantic_keys: set[str] = set()
    source_locators: set[ContentLocator] = set()
    for index, item in enumerate(raw_items):
        path = f"content bindings[{index}]"
        raw = _mapping(item, path)
        _exact_keys(
            raw,
            {"semantic_key", "locator", "provenance", "availability"},
            path,
        )
        key = parse_semantic_content_key(raw["semantic_key"])
        if key.kind != kind:
            raise ValueError(f"{path}.semantic_key has the wrong content kind")
        locator = _content_locator(raw["locator"], f"{path}.locator")
        provenance = _content_provenance(raw["provenance"], f"{path}.provenance")
        availability = _content_availability(raw["availability"], f"{path}.availability")
        if locator in source_locators:
            raise ValueError("content bindings contain a duplicate source locator")
        if key.raw in semantic_keys:
            raise ValueError("content bindings contain a duplicate semantic key")
        source_locators.add(locator)
        semantic_keys.add(key.raw)
        bindings.append(
            ControllerContentBinding(key, locator, provenance, availability)
        )
    if [item.semantic_key.raw for item in bindings] != sorted(
        semantic_keys, key=_canonical_text_sort_key
    ):
        raise ValueError("content bindings must be ordered by semantic_key")
    return tuple(bindings)


def _definition_summaries(
    value: Any, kind: ContentKind
) -> tuple[ContentDefinitionSummary, ...]:
    raw_items = _bounded_list(
        value,
        "content definitions",
        max_items=MAX_CONTENT_DEFINITIONS_PER_KIND,
    )
    definitions: list[ContentDefinitionSummary] = []
    keys: set[str] = set()
    for index, item in enumerate(raw_items):
        path = f"content definitions[{index}]"
        raw = _mapping(item, path)
        _exact_keys(
            raw,
            {
                "semantic_key",
                "display_name_key",
                "description_key",
                "definition_sha256",
            },
            path,
        )
        key = parse_semantic_content_key(raw["semantic_key"])
        if key.kind != kind:
            raise ValueError(f"{path}.semantic_key has the wrong content kind")
        if key.raw in keys:
            raise ValueError("content definitions contain a duplicate semantic key")
        keys.add(key.raw)
        definitions.append(
            ContentDefinitionSummary(
                key,
                _optional_text(raw["display_name_key"], f"{path}.display_name_key"),
                _optional_text(raw["description_key"], f"{path}.description_key"),
                _sha256(raw["definition_sha256"], f"{path}.definition_sha256"),
            )
        )
    if [item.semantic_key.raw for item in definitions] != sorted(
        keys, key=_canonical_text_sort_key
    ):
        raise ValueError("content definitions must be ordered by semantic_key")
    return tuple(definitions)


def _require_manifest_roundtrip(
    manifest: ContentSourceManifest,
    bindings: tuple[ControllerContentBinding, ...],
    definitions: tuple[ContentDefinitionSummary, ...],
) -> None:
    manifest_locators = {entry.locator for entry in manifest.entries}
    binding_locators = {binding.locator for binding in bindings}
    if manifest_locators != binding_locators:
        missing_locators = manifest_locators - binding_locators
        extra_locators = binding_locators - manifest_locators
        raise ValueError(
            "content binding/source-manifest roundtrip is incomplete "
            f"(missing={len(missing_locators)}, extra={len(extra_locators)})"
        )
    binding_keys = {binding.semantic_key.raw for binding in bindings}
    definition_keys = {definition.semantic_key.raw for definition in definitions}
    if binding_keys != definition_keys:
        missing_keys = binding_keys - definition_keys
        extra_keys = definition_keys - binding_keys
        raise ValueError(
            "content binding/definition roundtrip is incomplete "
            f"(missing={len(missing_keys)}, extra={len(extra_keys)})"
        )
    if len(manifest.entries) != len(bindings) or len(bindings) != len(definitions):
        raise ValueError("content manifest roundtrip must be one-to-one")


def _semantic_definition(value: Any) -> SemanticContentDefinition:
    raw = _mapping(value, "content definition")
    _exact_keys(
        raw,
        {
            "semantic_key",
            "display_name_key",
            "description_key",
            "properties",
            "relationships",
            "definition_sha256",
        },
        "content definition",
    )
    key = parse_semantic_content_key(raw["semantic_key"])
    display = _optional_text(raw["display_name_key"], "content definition.display_name_key")
    description = _optional_text(raw["description_key"], "content definition.description_key")
    properties = _content_properties(raw["properties"])
    relationships = _content_relationships(raw["relationships"])
    digest = _sha256(raw["definition_sha256"], "content definition.definition_sha256")
    expected = semantic_definition_digest(
        key,
        display_name_key=display,
        description_key=description,
        properties=properties,
        relationships=relationships,
    )
    if digest != expected:
        raise ValueError("content definition digest does not match its semantic fields")
    return SemanticContentDefinition(
        key, display, description, properties, relationships, digest
    )


def _content_properties(value: Any) -> tuple[ContentProperty, ...]:
    raw_items = _bounded_list(
        value,
        "content definition.properties",
        max_items=MAX_CONTENT_PROPERTIES_PER_DEFINITION,
    )
    properties: list[ContentProperty] = []
    names: set[str] = set()
    for index, item in enumerate(raw_items):
        path = f"content definition.properties[{index}]"
        raw = _mapping(item, path)
        _exact_keys(raw, {"name", "value_type", "value"}, path)
        name = _property_name(raw["name"], f"{path}.name")
        if name in names:
            raise ValueError("content definition contains duplicate property names")
        names.add(name)
        value_type = _property_type(raw["value_type"], f"{path}.value_type")
        parsed_value = _property_value(value_type, raw["value"], f"{path}.value")
        properties.append(ContentProperty(name, value_type, parsed_value))
    if [item.name for item in properties] != sorted(
        names, key=_canonical_text_sort_key
    ):
        raise ValueError("content properties must be ordered by name")
    return tuple(properties)


def _content_relationships(value: Any) -> tuple[ContentRelationship, ...]:
    raw_items = _bounded_list(
        value,
        "content definition.relationships",
        max_items=MAX_CONTENT_RELATIONSHIPS_PER_DEFINITION,
    )
    relationships: list[ContentRelationship] = []
    identities: set[tuple[str, str]] = set()
    for index, item in enumerate(raw_items):
        path = f"content definition.relationships[{index}]"
        raw = _mapping(item, path)
        _exact_keys(raw, {"relation", "target"}, path)
        relation = _property_name(raw["relation"], f"{path}.relation")
        target = parse_semantic_content_key(raw["target"])
        identity = (relation, target.raw)
        if identity in identities:
            raise ValueError("content definition contains duplicate relationships")
        identities.add(identity)
        relationships.append(ContentRelationship(relation, target))
    if [(item.relation, item.target.raw) for item in relationships] != sorted(
        identities,
        key=lambda item: (
            _canonical_text_sort_key(item[0]),
            _canonical_text_sort_key(item[1]),
        ),
    ):
        raise ValueError("content relationships must be canonically ordered")
    return tuple(relationships)


def _property_value(
    value_type: ContentPropertyType, value: Any, path: str
) -> ContentPropertyValue:
    if value_type == "boolean":
        return _required_bool(value, path)
    if value_type == "integer":
        return _json_safe_int(value, path)
    if value_type == "number":
        return _finite_number(value, path)
    if value_type == "string":
        return _plain_text(value, path)
    if value_type == "semantic_key":
        return parse_semantic_content_key(value)

    raw_items = _bounded_list(
        value, path, max_items=MAX_CONTENT_PROPERTY_LIST_ITEMS
    )
    if value_type == "boolean_list":
        parsed: tuple[Any, ...] = tuple(
            _required_bool(item, f"{path}[{index}]")
            for index, item in enumerate(raw_items)
        )
    elif value_type == "integer_list":
        parsed = tuple(
            _json_safe_int(item, f"{path}[{index}]")
            for index, item in enumerate(raw_items)
        )
    elif value_type == "number_list":
        parsed = tuple(
            _finite_number(item, f"{path}[{index}]")
            for index, item in enumerate(raw_items)
        )
    elif value_type == "string_list":
        parsed = tuple(
            _plain_text(item, f"{path}[{index}]")
            for index, item in enumerate(raw_items)
        )
    else:
        if value_type != "semantic_key_list":
            raise ValueError(f"{path} has an unsupported property-list type")
        parsed = tuple(parse_semantic_content_key(item) for item in raw_items)
    return cast(ContentPropertyValue, parsed)


def _property_value_to_wire(
    value_type: ContentPropertyType, value: ContentPropertyValue
) -> Any:
    if value_type == "semantic_key":
        key = _require_instance(value, SemanticContentKey, "content property.value")
        return key.raw
    if value_type == "semantic_key_list":
        items = _require_tuple(value, "content property.value")
        return [
            _require_instance(
                item, SemanticContentKey, f"content property.value[{index}]"
            ).raw
            for index, item in enumerate(items)
        ]
    if value_type.endswith("_list"):
        items = _require_tuple(value, "content property.value")
        return list(items)
    return value


def _validate_runtime_identity_instance(value: ContentRuntimeIdentity) -> None:
    _expect_schema(value.schema, CONTENT_RUNTIME_SCHEMA, "content runtime")
    _identity_text(value.game_version, "content runtime.game_version", max_length=256)
    _identity_text(
        value.content_profile, "content runtime.content_profile", max_length=256
    )
    _identity_text(
        value.bridge_version, "content runtime.bridge_version", max_length=256
    )
    _identity_text(value.adapter, "content runtime.adapter", max_length=256)
    _sha256(
        value.runtime_fingerprint_sha256,
        "content runtime.runtime_fingerprint_sha256",
    )


def _validate_kind_probe_instance(value: ContentKindProbe) -> None:
    path = "content kind probe"
    _content_kind(value.kind, f"{path}.kind")
    supported = _required_bool(value.supported, f"{path}.supported")
    complete = _required_bool(value.complete, f"{path}.complete")
    source_type = (
        None
        if value.source_type is None
        else _source_type(value.source_type, f"{path}.source_type")
    )
    digest = (
        None
        if value.source_manifest_sha256 is None
        else _sha256(
            value.source_manifest_sha256, f"{path}.source_manifest_sha256"
        )
    )
    source_count = _bounded_count(value.source_entry_count, f"{path}.source_entry_count")
    binding_count = _bounded_count(value.binding_count, f"{path}.binding_count")
    definition_count = _bounded_count(value.definition_count, f"{path}.definition_count")
    _require_tuple(value.failure_reasons, f"{path}.failure_reasons")
    reasons = _known_string_sequence(
        list(value.failure_reasons),
        CONTENT_PROBE_FAILURE_REASONS,
        f"{path}.failure_reasons",
    )
    if reasons != value.failure_reasons:
        raise ValueError(f"{path}.failure_reasons are not canonical")
    if (
        value.kind in CONTENT_STRUCTURALLY_UNSUPPORTED_KINDS
        and "semantic_local_name_unproven" not in reasons
    ):
        raise ValueError(
            f"{path} must report semantic_local_name_unproven for {value.kind}"
        )
    if complete:
        if value.kind in CONTENT_STRUCTURALLY_UNSUPPORTED_KINDS:
            raise ValueError(
                f"{path}.complete is forbidden until a stable semantic local_name "
                f"roundtrip is qualified for {value.kind}"
            )
        if not supported:
            raise ValueError(f"{path}.complete requires supported=true")
        if source_type is None or digest is None:
            raise ValueError(f"{path}.complete requires a source type and digest")
        if not (source_count == binding_count == definition_count):
            raise ValueError(f"{path} complete roundtrip counts must be equal")
        if reasons:
            raise ValueError(f"{path}.complete must not report failure reasons")
    else:
        if not reasons:
            raise ValueError(f"{path} incomplete status requires failure reasons")
        if not supported and (
            source_type is not None
            or digest is not None
            or source_count != 0
            or binding_count != 0
            or definition_count != 0
        ):
            raise ValueError(f"{path} unsupported status must not claim manifest data")
        if supported and source_type is None:
            raise ValueError(f"{path} supported status requires source_type")
    if source_type is not None and source_type != _expected_source_type(value.kind):
        raise ValueError(f"{path}.source_type is incompatible with {value.kind}")


def _validated_source_entries(
    value: tuple[ContentSourceEntry, ...] | list[ContentSourceEntry], path: str
) -> tuple[ContentSourceEntry, ...]:
    if not isinstance(value, (tuple, list)):
        raise TypeError(f"{path} must be a tuple or list")
    if len(value) > MAX_CONTENT_DEFINITIONS_PER_KIND:
        raise ValueError(f"{path} exceeds the per-kind limit")
    entries = tuple(value)
    for index, entry in enumerate(entries):
        _require_instance(entry, ContentSourceEntry, f"{path}[{index}]")
    locators = [entry.locator for entry in entries]
    if len(set(locators)) != len(locators):
        raise ValueError(f"{path} contains duplicate source locators")
    if locators != sorted(locators, key=_locator_sort_key):
        raise ValueError(f"{path} must be canonically ordered")
    return entries


def _validate_source_manifest_instance(value: ContentSourceManifest) -> None:
    source_type = _source_type(value.source_type, "content source manifest.source_type")
    _require_tuple(value.entries, "content source manifest.entries")
    entries = _validated_source_entries(value.entries, "content source manifest.entries")
    enum_flags = tuple(type(entry.locator) is EnumContentLocator for entry in entries)
    if source_type == "enum" and not all(enum_flags):
        raise ValueError("enum source manifests may contain only enum_ref locators")
    if source_type == "registry" and any(enum_flags):
        raise ValueError("registry source manifests must not contain enum_ref locators")
    digest = _sha256(value.sha256, "content source manifest.sha256")
    if digest != source_manifest_digest(source_type, entries):
        raise ValueError("content source manifest digest does not match its entries")


def _validated_properties(
    value: tuple[ContentProperty, ...] | list[ContentProperty], path: str
) -> tuple[ContentProperty, ...]:
    if not isinstance(value, (tuple, list)):
        raise TypeError(f"{path} must be a tuple or list")
    if len(value) > MAX_CONTENT_PROPERTIES_PER_DEFINITION:
        raise ValueError(f"{path} exceeds the property limit")
    properties = tuple(value)
    for index, item in enumerate(properties):
        _require_instance(item, ContentProperty, f"{path}[{index}]")
    names = [item.name for item in properties]
    if len(set(names)) != len(names):
        raise ValueError(f"{path} contains duplicate property names")
    if names != sorted(names, key=_canonical_text_sort_key):
        raise ValueError(f"{path} must be canonically ordered")
    return properties


def _validated_relationships(
    value: tuple[ContentRelationship, ...] | list[ContentRelationship], path: str
) -> tuple[ContentRelationship, ...]:
    if not isinstance(value, (tuple, list)):
        raise TypeError(f"{path} must be a tuple or list")
    if len(value) > MAX_CONTENT_RELATIONSHIPS_PER_DEFINITION:
        raise ValueError(f"{path} exceeds the relationship limit")
    relationships = tuple(value)
    for index, item in enumerate(relationships):
        _require_instance(item, ContentRelationship, f"{path}[{index}]")
    identities = [(item.relation, item.target.raw) for item in relationships]
    if len(set(identities)) != len(identities):
        raise ValueError(f"{path} contains duplicate relationships")
    if identities != sorted(
        identities,
        key=lambda item: (
            _canonical_text_sort_key(item[0]),
            _canonical_text_sort_key(item[1]),
        ),
    ):
        raise ValueError(f"{path} must be canonically ordered")
    return relationships


def _coverage_for_kind(kind: ContentKind) -> ContentKindSemanticCoverage:
    matches = tuple(
        coverage
        for coverage in CONTENT_MINIMUM_SEMANTIC_COVERAGE
        if coverage.kind == kind
    )
    if len(matches) != 1:
        raise RuntimeError(f"content kind {kind!r} lacks exactly one coverage contract")
    return matches[0]


def _validate_localization_coverage(
    key: SemanticContentKey,
    display_name_key: str | None,
    description_key: str | None,
    path: str,
) -> None:
    coverage = _coverage_for_kind(key.kind)
    if coverage.localization_keys == "required":
        if display_name_key is None or description_key is None:
            raise ValueError(
                f"{path} requires display_name_key and description_key for {key.kind}"
            )
    elif display_name_key is not None or description_key is not None:
        raise ValueError(
            f"{path} forbids localization keys for {key.kind}; map authored text is not a key"
        )


def _validate_semantic_coverage(
    key: SemanticContentKey,
    display_name_key: str | None,
    description_key: str | None,
    properties: tuple[ContentProperty, ...],
    relationships: tuple[ContentRelationship, ...],
    path: str,
) -> None:
    coverage = _coverage_for_kind(key.kind)
    _validate_localization_coverage(
        key, display_name_key, description_key, path
    )
    property_types = {item.name: item.value_type for item in properties}
    missing_properties = tuple(
        name
        for name, value_type in coverage.required_properties
        if property_types.get(name) != value_type
    )
    if missing_properties:
        raise ValueError(
            f"{path} lacks required typed semantic properties for {key.kind}: "
            f"{missing_properties}"
        )
    relationship_pairs = {(item.relation, item.target.kind) for item in relationships}
    missing_relationships = tuple(
        relation
        for relation, target_kind in coverage.required_relationships
        if (relation, target_kind) not in relationship_pairs
    )
    if missing_relationships:
        raise ValueError(
            f"{path} lacks required semantic relationships for {key.kind}: "
            f"{missing_relationships}"
        )


def _validate_property_value_instance(
    value_type: ContentPropertyType, value: Any, path: str
) -> ContentPropertyValue:
    if value_type == "boolean":
        return _required_bool(value, path)
    if value_type == "integer":
        return _json_safe_int(value, path)
    if value_type == "number":
        return _finite_number(value, path)
    if value_type == "string":
        return _plain_text(value, path)
    if value_type == "semantic_key":
        return _require_instance(value, SemanticContentKey, path)

    _require_tuple(value, path)
    if len(value) > MAX_CONTENT_PROPERTY_LIST_ITEMS:
        raise ValueError(f"{path} exceeds the property-list limit")
    if value_type == "boolean_list":
        parsed: tuple[Any, ...] = tuple(
            _required_bool(item, f"{path}[{index}]")
            for index, item in enumerate(value)
        )
    elif value_type == "integer_list":
        parsed = tuple(
            _json_safe_int(item, f"{path}[{index}]")
            for index, item in enumerate(value)
        )
    elif value_type == "number_list":
        parsed = tuple(
            _finite_number(item, f"{path}[{index}]")
            for index, item in enumerate(value)
        )
    elif value_type == "string_list":
        parsed = tuple(
            _plain_text(item, f"{path}[{index}]")
            for index, item in enumerate(value)
        )
    else:
        if value_type != "semantic_key_list":
            raise ValueError(f"{path} has an unsupported property type")
        parsed = tuple(
            _require_instance(item, SemanticContentKey, f"{path}[{index}]")
            for index, item in enumerate(value)
        )
    return cast(ContentPropertyValue, parsed)


def _validate_semantic_definition_instance(
    value: SemanticContentDefinition,
) -> None:
    _require_instance(
        value.semantic_key, SemanticContentKey, "content definition.semantic_key"
    )
    display = _optional_text(
        value.display_name_key, "content definition.display_name_key"
    )
    description = _optional_text(
        value.description_key, "content definition.description_key"
    )
    _require_tuple(value.properties, "content definition.properties")
    properties = _validated_properties(
        value.properties, "content definition.properties"
    )
    _require_tuple(value.relationships, "content definition.relationships")
    relationships = _validated_relationships(
        value.relationships, "content definition.relationships"
    )
    digest = _sha256(value.definition_sha256, "content definition.definition_sha256")
    expected = semantic_definition_digest(
        value.semantic_key,
        display_name_key=display,
        description_key=description,
        properties=properties,
        relationships=relationships,
    )
    if digest != expected:
        raise ValueError("content definition digest does not match its semantic fields")


def _expected_source_type(kind: ContentKind) -> ContentSourceType:
    if kind in {"battle_map_entity", "spell", "troop_ability"}:
        return "enum"
    return "registry"


def _expected_locator_class(kind: ContentKind) -> type[Any]:
    return {
        "battle_map": BattleMapContentLocator,
        "battle_map_entity": EnumContentLocator,
        "commander": CommanderContentLocator,
        "faction": FactionContentLocator,
        "spell": EnumContentLocator,
        "troop_ability": EnumContentLocator,
        "unit_definition": UnitFamilyContentLocator,
        "unit_variant": TroopDefinitionContentLocator,
    }[kind]


def _locator_faction(locator: ContentLocator) -> FactionContentLocator | None:
    if type(locator) is FactionContentLocator:
        return locator
    if type(locator) is UnitFamilyContentLocator:
        return locator.faction
    if type(locator) is TroopDefinitionContentLocator:
        return locator.family.faction
    if type(locator) is CommanderContentLocator:
        return locator.faction
    return None


def _binding_local_name(locator: ContentLocator) -> str:
    if type(locator) is EnumContentLocator:
        return locator.engine_symbol
    if type(locator) is FactionContentLocator:
        return locator.faction_symbol
    if type(locator) is CommanderContentLocator:
        return f"{locator.faction.faction_symbol}/{locator.unique_name}"
    if type(locator) is BattleMapContentLocator:
        return f"{locator.level_type_symbol}/{locator.relative_path}"
    if type(locator) is UnitFamilyContentLocator:
        return locator.base_key
    if type(locator) is TroopDefinitionContentLocator:
        return locator.base_key
    raise TypeError("unknown closed content locator variant")


def _validate_locator_collection(
    kind: ContentKind,
    locators: tuple[ContentLocator, ...],
    path: str,
) -> None:
    expected_class = _expected_locator_class(kind)
    for index, locator in enumerate(locators):
        _content_locator_instance(locator, f"{path}[{index}]")
        if type(locator) is not expected_class:
            raise ValueError(
                f"{path}[{index}] locator type is incompatible with {kind}"
            )

    faction_by_index: dict[int, FactionContentLocator] = {}
    faction_by_id: dict[int, FactionContentLocator] = {}
    faction_by_symbol: dict[str, FactionContentLocator] = {}
    for locator in locators:
        faction = _locator_faction(locator)
        if faction is None:
            continue
        existing_index = faction_by_index.setdefault(faction.faction_index, faction)
        existing_id = faction_by_id.setdefault(faction.faction_id, faction)
        existing_symbol = faction_by_symbol.setdefault(faction.faction_symbol, faction)
        if (
            existing_index != faction
            or existing_id != faction
            or existing_symbol != faction
        ):
            raise ValueError(f"{path} contains contradictory faction identities")

    if kind == "faction":
        symbols = [
            cast(FactionContentLocator, locator).faction_symbol for locator in locators
        ]
        if len(set(symbols)) != len(symbols):
            raise ValueError(f"{path} contains duplicate FactionTypes symbols")
    elif kind == "unit_definition":
        families = [cast(UnitFamilyContentLocator, locator) for locator in locators]
        coordinates = [(locator.faction, locator.unit_index) for locator in families]
        base_keys = [locator.base_key for locator in families]
        if len(set(coordinates)) != len(coordinates):
            raise ValueError(f"{path} contains contradictory unit-family coordinates")
        if len(set(base_keys)) != len(base_keys):
            raise ValueError(f"{path} contains duplicate unit-family BaseKeys")
    elif kind in {"battle_map_entity", "spell", "troop_ability"}:
        enums = [cast(EnumContentLocator, locator) for locator in locators]
        symbols = [locator.engine_symbol for locator in enums]
        values = [locator.engine_value for locator in enums]
        if len(set(symbols)) != len(symbols) or len(set(values)) != len(values):
            raise ValueError(f"{path} enum_ref symbols and values must be one-to-one")
    elif kind == "unit_variant":
        troops = [cast(TroopDefinitionContentLocator, locator) for locator in locators]
        families_by_coordinate: dict[
            tuple[FactionContentLocator, int], UnitFamilyContentLocator
        ] = {}
        for locator in troops:
            coordinate = (locator.family.faction, locator.family.unit_index)
            prior = families_by_coordinate.setdefault(coordinate, locator.family)
            if prior != locator.family:
                raise ValueError(f"{path} contains contradictory unit-family BaseKeys")
            if (
                locator.upgrade_slot == "Vanilla"
                and locator.base_key != locator.family.base_key
            ):
                raise ValueError(
                    f"{path} Vanilla variant BaseKey must equal its family BaseKey"
                )
        family_slots = [
            ((locator.family.faction, locator.family.unit_index), locator.upgrade_slot)
            for locator in troops
        ]
        if len(set(family_slots)) != len(family_slots):
            raise ValueError(f"{path} contains duplicate upgrade slots in one unit family")
        slots_by_family: dict[
            tuple[FactionContentLocator, int], set[TroopUpgradeSlot]
        ] = {}
        for locator in troops:
            coordinate = (locator.family.faction, locator.family.unit_index)
            slots_by_family.setdefault(coordinate, set()).add(locator.upgrade_slot)
        expected_slots = set(CONTENT_TROOP_UPGRADE_SLOTS)
        if any(slots != expected_slots for slots in slots_by_family.values()):
            raise ValueError(
                f"{path} must contain all six non-null upgrade slots per unit family"
            )
        base_keys = [locator.base_key for locator in troops]
        if len(set(base_keys)) != len(base_keys):
            raise ValueError(f"{path} contains duplicate unit-variant BaseKeys")
        slot_values: dict[TroopUpgradeSlot, int] = {}
        value_slots: dict[int, TroopUpgradeSlot] = {}
        for locator in troops:
            prior_value = slot_values.setdefault(locator.upgrade_slot, locator.upgrade_value)
            prior_slot = value_slots.setdefault(locator.upgrade_value, locator.upgrade_slot)
            if prior_value != locator.upgrade_value or prior_slot != locator.upgrade_slot:
                raise ValueError(
                    f"{path} TroopUpgradeType symbols and values must be one-to-one"
                )
    elif kind == "battle_map":
        maps = [cast(BattleMapContentLocator, locator) for locator in locators]
        paths = [
            (locator.source, locator.level_type_value, locator.relative_path)
            for locator in maps
        ]
        if len(set(paths)) != len(paths):
            raise ValueError(f"{path} contains duplicate canonical battle-map paths")
        symbol_values: dict[str, int] = {}
        value_symbols: dict[int, str] = {}
        for locator in maps:
            prior_value = symbol_values.setdefault(
                locator.level_type_symbol, locator.level_type_value
            )
            prior_symbol = value_symbols.setdefault(
                locator.level_type_value, locator.level_type_symbol
            )
            if prior_value != locator.level_type_value or prior_symbol != locator.level_type_symbol:
                raise ValueError(
                    f"{path} LevelType symbols and values must be one-to-one"
                )


def _validate_content_catalog_components(
    runtime: ContentRuntimeIdentity,
    kind: ContentKind,
    source_manifest: ContentSourceManifest,
    bindings: tuple[ControllerContentBinding, ...],
    definitions: tuple[ContentDefinitionSummary, ...],
) -> None:
    _require_instance(runtime, ContentRuntimeIdentity, "content list.runtime")
    kind = _content_kind(kind, "content list.kind")
    _require_instance(
        source_manifest, ContentSourceManifest, "content list.source_manifest"
    )
    if source_manifest.source_type != _expected_source_type(kind):
        raise ValueError("content source type is incompatible with the content kind")
    manifest_locators = tuple(entry.locator for entry in source_manifest.entries)
    _validate_locator_collection(kind, manifest_locators, "content source manifest")
    _require_tuple(bindings, "content list.bindings")
    _require_tuple(definitions, "content list.definitions")
    if len(bindings) > MAX_CONTENT_DEFINITIONS_PER_KIND:
        raise ValueError("content list.bindings exceeds the per-kind limit")
    if len(definitions) > MAX_CONTENT_DEFINITIONS_PER_KIND:
        raise ValueError("content list.definitions exceeds the per-kind limit")

    binding_keys: list[str] = []
    binding_locators: set[ContentLocator] = set()
    for index, binding in enumerate(bindings):
        path = f"content list.bindings[{index}]"
        _require_instance(binding, ControllerContentBinding, path)
        if binding.semantic_key.kind != kind:
            raise ValueError(f"{path}.semantic_key has the wrong content kind")
        expected_local_name = _binding_local_name(binding.locator)
        if binding.semantic_key.local_name != expected_local_name:
            raise ValueError(
                f"{path}.semantic_key local_name does not round-trip from its typed locator"
            )
        if binding.locator in binding_locators:
            raise ValueError("content bindings contain a duplicate source locator")
        binding_locators.add(binding.locator)
        if binding.semantic_key.namespace != binding.provenance.namespace:
            raise ValueError(f"{path} namespace differs from verified provenance")
        if binding.provenance.origin == "local_editor":
            if kind != "battle_map" or not isinstance(
                binding.locator, BattleMapContentLocator
            ) or binding.locator.source != "local_editor":
                raise ValueError(
                    "local-editor provenance is valid only for local battle maps"
                )
        if isinstance(binding.locator, BattleMapContentLocator):
            if (
                binding.locator.source == "local_editor"
                and binding.provenance.origin != "local_editor"
            ):
                raise ValueError(
                    "local battle maps require verified local-editor provenance"
                )
            if (
                binding.locator.source == "internal"
                and binding.provenance.origin == "local_editor"
            ):
                raise ValueError(
                    "internal battle maps cannot claim local-editor provenance"
                )
        binding_keys.append(binding.semantic_key.raw)
    if len(set(binding_keys)) != len(binding_keys):
        raise ValueError("content bindings contain a duplicate semantic key")
    if binding_keys != sorted(binding_keys, key=_canonical_text_sort_key):
        raise ValueError("content bindings must be ordered by semantic_key")
    _validate_locator_collection(
        kind, tuple(binding.locator for binding in bindings), "content bindings"
    )

    definition_keys: list[str] = []
    for index, definition in enumerate(definitions):
        path = f"content list.definitions[{index}]"
        _require_instance(definition, ContentDefinitionSummary, path)
        if definition.semantic_key.kind != kind:
            raise ValueError(f"{path}.semantic_key has the wrong content kind")
        definition_keys.append(definition.semantic_key.raw)
    if len(set(definition_keys)) != len(definition_keys):
        raise ValueError("content definitions contain a duplicate semantic key")
    if definition_keys != sorted(definition_keys, key=_canonical_text_sort_key):
        raise ValueError("content definitions must be ordered by semantic_key")
    _require_manifest_roundtrip(source_manifest, bindings, definitions)


def _validate_content_list_result_instance(value: ContentListResult) -> None:
    _validate_content_catalog_components(
        value.runtime,
        value.kind,
        value.source_manifest,
        value.bindings,
        value.definitions,
    )
    digest = _sha256(value.catalog_sha256, "content list.catalog_sha256")
    expected = _content_catalog_digest_fields(
        value.runtime,
        value.kind,
        value.source_manifest,
        value.bindings,
        value.definitions,
    )
    if digest != expected:
        raise ValueError("content list catalog digest does not match its contents")


def _bind_list_context(
    kind: ContentKind,
    runtime: ContentRuntimeIdentity,
    request: ContentListRequest | None,
    probe: ContentProbeResult | None,
) -> ContentKindProbe | None:
    if request is not None and kind != request.kind:
        raise ValueError("content list response kind differs from request")
    if probe is None:
        return None
    if runtime != probe.runtime:
        raise ValueError("content list runtime differs from probe runtime")
    return probe.require_usable(kind)


def _bind_describe_context(
    runtime: ContentRuntimeIdentity,
    key: SemanticContentKey,
    request: ContentDescribeRequest | None,
    catalog: ContentListResult | None,
) -> None:
    if request is not None and key != request.semantic_key:
        raise ValueError("content describe response key differs from request")
    if catalog is not None:
        if runtime != catalog.runtime:
            raise ValueError("content describe runtime differs from list runtime")
        if key.kind != catalog.kind:
            raise ValueError("content describe key kind differs from list kind")
        _catalog_summary_and_binding(catalog, key)


def _catalog_summary_and_binding(
    catalog: ContentListResult, key: SemanticContentKey
) -> ContentDefinitionSummary:
    _require_instance(catalog, ContentListResult, "content describe catalog")
    _require_instance(key, SemanticContentKey, "content describe semantic key")
    try:
        summary = catalog.summary(key)
    except KeyError as exc:
        raise ValueError(
            "content describe key is absent from the bound complete catalog"
        ) from exc
    matches = [binding for binding in catalog.bindings if binding.semantic_key == key]
    if len(matches) != 1:
        raise ValueError(
            "content describe key lacks exactly one controller binding in its catalog"
        )
    return summary


def _kind_sequence(value: Any, path: str) -> tuple[ContentKind, ...]:
    raw = _bounded_list(value, path, max_items=len(CONTENT_KINDS))
    if not raw:
        raise ValueError(f"{path} must not be empty")
    kinds = tuple(_content_kind(item, f"{path}[{index}]") for index, item in enumerate(raw))
    if len(set(kinds)) != len(kinds):
        raise ValueError(f"{path} must not contain duplicate kinds")
    if kinds != tuple(sorted(kinds, key=_canonical_text_sort_key)):
        raise ValueError(f"{path} must use canonical kind ordering")
    return kinds


def _content_kind(value: Any, path: str) -> ContentKind:
    if not isinstance(value, str) or value not in CONTENT_KINDS:
        raise ValueError(f"{path} must be a supported content kind")
    return value


def _source_type(value: Any, path: str) -> ContentSourceType:
    if not isinstance(value, str) or value not in CONTENT_SOURCE_TYPES:
        raise ValueError(f"{path} must be 'enum' or 'registry'")
    return value


def _locator_type(value: Any, path: str) -> ContentLocatorType:
    if not isinstance(value, str) or value not in CONTENT_LOCATOR_TYPES:
        raise ValueError(f"{path} must be a supported content locator type")
    return value


def _content_origin(value: Any, path: str) -> ContentOrigin:
    if not isinstance(value, str) or value not in CONTENT_ORIGINS:
        raise ValueError(f"{path} must be a supported content origin")
    return value


def _battle_map_source(value: Any, path: str) -> BattleMapSource:
    if not isinstance(value, str) or value not in BATTLE_MAP_SOURCES:
        raise ValueError(f"{path} must be 'internal' or 'local_editor'")
    return value


def _upgrade_slot(value: Any, path: str) -> TroopUpgradeSlot:
    if not isinstance(value, str) or value not in CONTENT_TROOP_UPGRADE_SLOTS:
        raise ValueError(f"{path} must be one of the six UnitDefinitionEntry slots")
    return value


def _content_locator_instance(value: Any, path: str) -> ContentLocator:
    if type(value) not in {
        BattleMapContentLocator,
        CommanderContentLocator,
        EnumContentLocator,
        FactionContentLocator,
        TroopDefinitionContentLocator,
        UnitFamilyContentLocator,
    }:
        raise TypeError(f"{path} must be one closed content locator variant")
    return cast(ContentLocator, value)


def _locator_sort_key(value: ContentLocator) -> bytes:
    _content_locator_instance(value, "content locator")
    return b"".join(_canonical_value_chunks(value.to_wire()))


def _nonnegative_int32(value: Any, path: str) -> int:
    parsed = _int32(value, path)
    if parsed < 0:
        raise ValueError(f"{path} must be a non-negative engine index")
    return parsed


def _ushort(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    if not 0 <= value <= 65_535:
        raise ValueError(f"{path} must fit an unsigned 16-bit engine ID")
    return value


def _canonical_relative_path(value: Any, path: str) -> str:
    relative = _string(value, path, max_length=2_048, max_utf8_bytes=4_096)
    if unicodedata.normalize("NFC", relative) != relative:
        raise ValueError(f"{path} must use Unicode NFC normalization")
    if any(unicodedata.category(character).startswith("C") for character in relative):
        raise ValueError(f"{path} must not contain control/format characters")
    if "\\" in relative or relative.startswith("/") or relative.endswith("/"):
        raise ValueError(f"{path} must be a canonical relative slash-separated path")
    parts = relative.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{path} must not contain empty, dot, or parent segments")
    return relative


def _mod_service_identifier(value: Any, path: str) -> str:
    identifier = _semantic_component(value, path)
    if len(identifier) > 256:
        raise ValueError(f"{path} exceeds the mod identifier length limit")
    return identifier


def _validate_provenance_instance(value: ContentProvenance) -> None:
    origin = _content_origin(value.origin, "content provenance.origin")
    namespace = _semantic_component(value.namespace, "content provenance.namespace")
    mod_identifier = value.mod_service_identifier
    if origin == "official":
        if namespace != CONTENT_OFFICIAL_NAMESPACE or mod_identifier is not None:
            raise ValueError(
                "official provenance requires the canonical official namespace and no mod ID"
            )
        return
    if origin == "local_editor":
        if namespace != CONTENT_LOCAL_EDITOR_NAMESPACE or mod_identifier is not None:
            raise ValueError(
                "local-editor provenance requires the canonical local namespace and no mod ID"
            )
        return
    if mod_identifier is None:
        raise ValueError("mod provenance requires a non-empty modServiceIdentifier")
    mod_identifier = _mod_service_identifier(
        mod_identifier, "content provenance.mod_service_identifier"
    )
    if namespace != CONTENT_MOD_NAMESPACE_PREFIX + mod_identifier:
        raise ValueError(
            "mod namespace must be derived exactly as 'mod.' + modServiceIdentifier"
        )


def _validate_availability_instance(value: ContentAvailability) -> None:
    dimensions = (
        _required_bool(value.content_profile_available, "availability.content_profile_available"),
        _required_bool(value.addon_available, "availability.addon_available"),
        _required_bool(value.campaign_available, "availability.campaign_available"),
        _required_bool(value.game_config_available, "availability.game_config_available"),
    )
    available = _required_bool(value.available, "availability.available")
    if available != all(dimensions):
        raise ValueError("availability.available must equal all availability dimensions")
    if value.battle_fixture_usable is not None:
        _required_bool(value.battle_fixture_usable, "availability.battle_fixture_usable")
        if value.battle_fixture_usable and not available:
            raise ValueError("battle_fixture_usable=true requires available=true")
    if value.required_content_profile is not None:
        _identity_text(
            value.required_content_profile,
            "availability.required_content_profile",
            max_length=256,
        )
    elif not value.content_profile_available:
        raise ValueError(
            "unavailable content-profile evidence requires required_content_profile"
        )
    _require_tuple(value.required_addons, "availability.required_addons")
    addons = tuple(
        _identity_text(item, f"availability.required_addons[{index}]", max_length=256)
        for index, item in enumerate(value.required_addons)
    )
    if len(addons) > 64:
        raise ValueError("availability.required_addons exceeds the addon limit")
    if len(set(addons)) != len(addons):
        raise ValueError("availability.required_addons contains duplicates")
    if addons != tuple(sorted(addons, key=_canonical_text_sort_key)):
        raise ValueError("availability.required_addons must be canonically ordered")
    if not addons and (not value.addon_available or not value.campaign_available):
        raise ValueError("addon/campaign unavailability requires required_addons evidence")


def _property_type(value: Any, path: str) -> ContentPropertyType:
    if not isinstance(value, str) or value not in CONTENT_PROPERTY_TYPES:
        raise ValueError(f"{path} is not a supported content property type")
    return value


def _property_name(value: Any, path: str) -> str:
    name = _string(value, path, max_length=128)
    if _PROPERTY_NAME_RE.fullmatch(name) is None:
        raise ValueError(f"{path} must be a dotted semantic property token")
    root = re.split(r"[._-]", name, maxsplit=1)[0].lower()
    if root in _CONTROLLER_ONLY_PROPERTY_ROOTS:
        raise ValueError(f"{path} uses a controller-only property namespace")
    return name


def _engine_symbol(value: Any, path: str) -> str:
    symbol = _string(value, path, max_length=512)
    if unicodedata.normalize("NFC", symbol) != symbol:
        raise ValueError(f"{path} must use Unicode NFC normalization")
    if any(unicodedata.category(character).startswith("C") for character in symbol):
        raise ValueError(f"{path} must not contain control/format characters")
    return symbol


def _unit_base_key(value: Any, path: str) -> str:
    """Validate the exact case-preserved ``IUnitDefinition.BaseKey`` wire."""

    key = _engine_symbol(value, path)
    if "/" not in key or key.startswith("/") or key.endswith("/") or "\\" in key:
        raise ValueError(f"{path} must be a canonical faction/unit localization key")
    if any(part in {"", ".", ".."} for part in key.split("/")):
        raise ValueError(f"{path} contains an invalid localization-key segment")
    return key


def _plain_text(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{path} must be a string")
    if len(value) > MAX_CONTENT_TEXT_LENGTH:
        raise ValueError(f"{path} exceeds the text length limit")
    if unicodedata.normalize("NFC", value) != value:
        raise ValueError(f"{path} must use Unicode NFC normalization")
    if any(unicodedata.category(character).startswith("C") for character in value):
        raise ValueError(f"{path} must not contain control/format characters")
    return value


def _optional_text(value: Any, path: str) -> str | None:
    if value is None:
        return None
    text = _plain_text(value, path)
    if not text or text != text.strip() or len(text) > 512:
        raise ValueError(f"{path} must be a non-empty trimmed localization key")
    return text


def _identity_text(value: Any, path: str, *, max_length: int) -> str:
    text = _plain_text(value, path)
    if not text or text != text.strip() or len(text) > max_length:
        raise ValueError(f"{path} must be a non-empty trimmed identity string")
    return text


def _known_string(value: Any, choices: tuple[str, ...], path: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{path} has an unsupported value")
    return value


def _known_string_sequence(
    value: Any, choices: tuple[str, ...], path: str
) -> tuple[str, ...]:
    raw = _bounded_list(value, path, max_items=len(choices))
    items = tuple(
        _known_string(item, choices, f"{path}[{index}]")
        for index, item in enumerate(raw)
    )
    if len(set(items)) != len(items):
        raise ValueError(f"{path} must not contain duplicates")
    if items != tuple(sorted(items, key=_canonical_text_sort_key)):
        raise ValueError(f"{path} must be canonically ordered")
    return items


def _bounded_count(value: Any, path: str) -> int:
    count = _json_safe_int(value, path)
    if count < 0 or count > MAX_CONTENT_DEFINITIONS_PER_KIND:
        raise ValueError(f"{path} exceeds the per-kind definition limit")
    return count


def _json_safe_int(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    if not -_JSON_SAFE_INT_MAX <= value <= _JSON_SAFE_INT_MAX:
        raise ValueError(f"{path} exceeds the lossless JSON integer range")
    return value


def _int32(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    if not _INT32_MIN <= value <= _INT32_MAX:
        raise ValueError(f"{path} must fit a signed 32-bit engine value")
    return value


def _finite_number(value: Any, path: str) -> float:
    if type(value) not in (int, float):
        raise TypeError(f"{path} must be a number")
    if type(value) is int:
        _json_safe_int(value, path)
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError(f"{path} must be finite")
    # The canonical digest stream has one zero.  JSON's -0, -0.0 and 0.0
    # therefore all normalize to positive IEEE-754 binary64 zero.
    return 0.0 if converted == 0.0 else converted


def _required_bool(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{path} must be a boolean")
    return value


def _sha256(value: Any, path: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{path} must be a lowercase SHA-256 digest")
    return value


def _string(
    value: Any,
    path: str,
    *,
    max_length: int,
    max_utf8_bytes: int | None = None,
) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > max_length
    ):
        raise ValueError(f"{path} must be a non-empty trimmed string")
    if max_utf8_bytes is not None:
        try:
            encoded = value.encode("utf-8", "strict")
        except UnicodeEncodeError as exc:
            raise ValueError(f"{path} must be valid Unicode") from exc
        if len(encoded) > max_utf8_bytes:
            raise ValueError(f"{path} exceeds the UTF-8 byte limit")
    return value


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    return value


def _list(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{path} must be a list")
    return value


def _bounded_list(value: Any, path: str, *, max_items: int) -> list[Any]:
    raw = _list(value, path)
    if len(raw) > max_items:
        raise ValueError(f"{path} exceeds its item limit of {max_items}")
    return raw


def _require_tuple(value: Any, path: str) -> tuple[Any, ...]:
    if type(value) is not tuple:
        raise TypeError(f"{path} must be an immutable tuple")
    return value


def _require_instance(value: Any, expected: type[_T], path: str) -> _T:
    if type(value) is not expected:
        raise TypeError(f"{path} must be {expected.__name__}")
    return value


def _exact_keys(value: Mapping[str, Any], expected: set[str], path: str) -> None:
    actual = set(value)
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing:
        raise ValueError(f"{path} is missing required fields: {missing}")
    if extra:
        raise ValueError(f"{path} contains unsupported fields: {extra}")


def _expect_schema(value: Any, expected: str, path: str) -> None:
    if value != expected:
        raise ValueError(f"unsupported {path} schema: {value!r}; expected {expected!r}")


def _canonical_text_sort_key(value: str) -> bytes:
    try:
        return value.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise ValueError("canonical text must be valid Unicode") from exc


def _canonical_frame(tag: bytes, payload: bytes) -> bytes:
    return tag + str(len(payload)).encode("ascii") + b":" + payload


def _canonical_value_chunks(value: Any) -> Iterator[bytes]:
    """Encode a prefix-free, language-neutral value stream for SHA-256.

    The format is intentionally smaller than a general JSON canonicalization
    standard: content-discovery digests only need null, booleans, lossless JSON
    integers, finite IEEE-754 binary64 values, Unicode strings, arrays and
    string-keyed objects.  Object keys are sorted by their UTF-8 byte sequence.
    """

    if value is None:
        yield b"N"
        return
    if type(value) is bool:
        yield b"B1" if value else b"B0"
        return
    if type(value) is int:
        integer = _json_safe_int(value, "canonical integer")
        yield _canonical_frame(b"I", str(integer).encode("ascii"))
        return
    if type(value) is float:
        number = _finite_number(value, "canonical number")
        yield b"F" + struct.pack(">d", number)
        return
    if type(value) is str:
        yield _canonical_frame(b"S", _canonical_text_sort_key(value))
        return
    if type(value) is list or type(value) is tuple:
        yield b"A" + str(len(value)).encode("ascii") + b":"
        for item in value:
            yield from _canonical_value_chunks(item)
        return
    if isinstance(value, Mapping):
        keys = list(value.keys())
        if any(type(key) is not str for key in keys):
            raise TypeError("canonical objects must use string keys")
        ordered = sorted(cast(list[str], keys), key=_canonical_text_sort_key)
        yield b"O" + str(len(ordered)).encode("ascii") + b":"
        for key in ordered:
            yield _canonical_frame(b"K", _canonical_text_sort_key(key))
            yield from _canonical_value_chunks(value[key])
        return
    raise TypeError(f"unsupported canonical digest value: {type(value).__name__}")


def _canonical_sha256(value: Any) -> str:
    snapshot = _wire_mapping_snapshot(value, "canonical digest document")
    digest = hashlib.sha256()
    for chunk in _canonical_value_chunks(snapshot):
        digest.update(chunk)
    return digest.hexdigest()


def _json_string_wire_size(value: str) -> int:
    size = 2
    for character in value:
        codepoint = ord(character)
        if character in {'"', "\\"}:
            size += 2
        elif codepoint <= 0x1F:
            size += 6
        else:
            try:
                size += len(character.encode("utf-8", "strict"))
            except UnicodeEncodeError as exc:
                raise ValueError("wire strings must be valid Unicode") from exc
    return size


def _bounded_utf8_size(value: str, limit: int, error_message: str) -> int:
    size = 0
    for character in value:
        codepoint = ord(character)
        if codepoint <= 0x7F:
            size += 1
        elif codepoint <= 0x7FF:
            size += 2
        elif 0xD800 <= codepoint <= 0xDFFF:
            raise ValueError("wire strings must not contain Unicode surrogates")
        elif codepoint <= 0xFFFF:
            size += 3
        else:
            size += 4
        if size > limit:
            raise ValueError(error_message)
    return size


def _wire_mapping_snapshot(value: Any, path: str) -> dict[str, Any]:
    budget = {"bytes": 0, "nodes": 0}
    active: set[int] = set()
    snapshot = _snapshot_wire_value(value, path, 0, budget, active)
    if type(snapshot) is not dict:
        raise TypeError(f"{path} must be an object")
    return snapshot


def _ensure_emitted_wire(value: Mapping[str, Any], path: str) -> None:
    _wire_mapping_snapshot(value, f"{path} emitted wire")


def _detached_wire_copy(value: Mapping[str, Any]) -> dict[str, Any]:
    return _wire_mapping_snapshot(value, "content discovery request wire")


def _snapshot_wire_value(
    value: Any,
    path: str,
    depth: int,
    budget: dict[str, int],
    active: set[int],
) -> Any:
    if depth > MAX_CONTENT_WIRE_DEPTH:
        raise ValueError(f"{path} exceeds the wire nesting-depth limit")
    budget["nodes"] += 1
    budget["bytes"] += 1
    if budget["nodes"] > MAX_CONTENT_WIRE_NODES:
        raise ValueError(f"{path} exceeds the aggregate wire-node limit")

    snapshot: Any
    if value is None or type(value) is bool:
        snapshot = value
    elif type(value) is int:
        integer = _json_safe_int(value, path)
        budget["bytes"] += len(str(integer))
        snapshot = integer
    elif type(value) is float:
        snapshot = _finite_number(value, path)
        budget["bytes"] += 24
    elif type(value) is str:
        _bounded_utf8_size(
            value,
            MAX_CONTENT_SINGLE_WIRE_STRING_BYTES,
            f"{path} exceeds the single wire-string byte limit",
        )
        budget["bytes"] += _json_string_wire_size(value)
        snapshot = value
    elif isinstance(value, Mapping):
        identity = id(value)
        if identity in active:
            raise ValueError(f"{path} contains a cyclic object")
        if len(value) > MAX_CONTENT_OBJECT_FIELDS:
            raise ValueError(f"{path} exceeds the object-field limit")
        active.add(identity)
        snapshot = {}
        try:
            for key, item in value.items():
                if type(key) is not str:
                    raise TypeError(f"{path} object keys must be strings")
                _bounded_utf8_size(
                    key,
                    MAX_CONTENT_SINGLE_WIRE_STRING_BYTES,
                    f"{path} contains an object key exceeding the single "
                    "wire-string byte limit",
                )
                budget["bytes"] += _json_string_wire_size(key) + 1
                snapshot[key] = _snapshot_wire_value(
                    item,
                    f"{path}.{key}",
                    depth + 1,
                    budget,
                    active,
                )
        finally:
            active.remove(identity)
    elif type(value) is list:
        identity = id(value)
        if identity in active:
            raise ValueError(f"{path} contains a cyclic list")
        if len(value) > MAX_CONTENT_DEFINITIONS_PER_KIND:
            raise ValueError(f"{path} exceeds the aggregate wire-list limit")
        active.add(identity)
        try:
            snapshot = [
                _snapshot_wire_value(
                    item,
                    f"{path}[{index}]",
                    depth + 1,
                    budget,
                    active,
                )
                for index, item in enumerate(value)
            ]
        finally:
            active.remove(identity)
    else:
        raise TypeError(f"{path} contains unsupported wire value {type(value).__name__}")

    if budget["bytes"] > MAX_CONTENT_WIRE_BYTES:
        raise ValueError(f"{path} exceeds the aggregate wire-byte limit")
    return snapshot


__all__ = [
    "BATTLE_MAP_SOURCES",
    "CONTENT_DESCRIBE_FAILURE_REASONS",
    "CONTENT_DESCRIBE_REQUEST_SCHEMA",
    "CONTENT_DESCRIBE_SCHEMA",
    "CONTENT_KINDS",
    "CONTENT_LOCAL_EDITOR_NAMESPACE",
    "CONTENT_LOCATOR_TYPES",
    "CONTENT_LIST_FAILURE_REASONS",
    "CONTENT_LIST_REQUEST_SCHEMA",
    "CONTENT_LIST_SCHEMA",
    "CONTENT_MAP_DIGEST_DOMAIN",
    "CONTENT_MINIMUM_SEMANTIC_COVERAGE",
    "CONTENT_MOD_NAMESPACE_PREFIX",
    "CONTENT_OFFICIAL_NAMESPACE",
    "CONTENT_ORIGINS",
    "CONTENT_PROPERTY_TYPES",
    "CONTENT_PROBE_FAILURE_REASONS",
    "CONTENT_PROBE_REQUEST_SCHEMA",
    "CONTENT_PROBE_SCHEMA",
    "CONTENT_RUNTIME_SCHEMA",
    "CONTENT_SEMANTIC_KEY_PREFIX",
    "CONTENT_SOURCE_TYPES",
    "CONTENT_STRUCTURALLY_UNSUPPORTED_KINDS",
    "CONTENT_TROOP_UPGRADE_SLOTS",
    "BattleMapContentLocator",
    "BattleMapSource",
    "CommanderContentLocator",
    "ContentAvailability",
    "ContentDefinitionSummary",
    "ContentDescribeFailure",
    "ContentDescribeRequest",
    "ContentDescribeResult",
    "ContentDiscoveryController",
    "ContentDiscoveryTransport",
    "ContentKind",
    "ContentKindSemanticCoverage",
    "ContentKindProbe",
    "ContentListFailure",
    "ContentListRequest",
    "ContentListResult",
    "ContentLocator",
    "ContentLocatorType",
    "ContentLocalizationCoverage",
    "ContentOrigin",
    "ContentProbeRequest",
    "ContentProbeResult",
    "ContentProperty",
    "ContentPropertyType",
    "ContentProvenance",
    "ContentRelationship",
    "ContentRuntimeIdentity",
    "ContentSourceEntry",
    "ContentSourceManifest",
    "ContentSourceType",
    "ControllerContentBinding",
    "EnumContentLocator",
    "FactionContentLocator",
    "MAX_CONTENT_DEFINITIONS_PER_KIND",
    "MAX_CONTENT_OBJECT_FIELDS",
    "MAX_CONTENT_PROPERTIES_PER_DEFINITION",
    "MAX_CONTENT_PROPERTY_LIST_ITEMS",
    "MAX_CONTENT_RELATIONSHIPS_PER_DEFINITION",
    "MAX_CONTENT_SEMANTIC_KEY_WIRE_BYTES",
    "MAX_CONTENT_SINGLE_WIRE_STRING_BYTES",
    "MAX_CONTENT_TEXT_LENGTH",
    "MAX_CONTENT_WIRE_BYTES",
    "MAX_CONTENT_WIRE_DEPTH",
    "MAX_CONTENT_WIRE_NODES",
    "SemanticContentDefinition",
    "SemanticContentKey",
    "TroopDefinitionContentLocator",
    "TroopUpgradeSlot",
    "UnitFamilyContentLocator",
    "content_catalog_digest",
    "load_content_json_object",
    "parse_semantic_content_key",
    "semantic_content_key",
    "semantic_definition_digest",
    "source_manifest_digest",
    "validate_content_describe_request",
    "validate_content_describe_response",
    "validate_content_list_request",
    "validate_content_list_response",
    "validate_content_probe_request",
    "validate_content_probe_response",
]
