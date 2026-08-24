from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONTENT = ROOT / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.Content.cs"
ADAPTER = ROOT / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.cs"
UNBOUND = ROOT / "bridge/SocRlBridge/Game/UnboundGameAdapter.cs"
DOC = ROOT / "docs/CONTENT_DISCOVERY.md"
OBSERVATION_DOC = ROOT / "docs/OBSERVATION_SCHEMA.md"


def _method(source: str, start: str, end: str) -> str:
    begin = source.index(start)
    finish = source.index(end, begin)
    return source[begin:finish]


def test_content_endpoints_are_routed_and_controller_only() -> None:
    adapter = ADAPTER.read_text(encoding="utf-8")
    unbound = UNBOUND.read_text(encoding="utf-8")

    for method, handler in (
        ("battle.content.probe", "ContentProbe(parameters)"),
        ("battle.content.list", "ContentList(parameters)"),
        ("battle.content.describe", "ContentDescribe(parameters)"),
    ):
        assert f'case "{method}"' in adapter
        assert f"return {handler};" in adapter

    assert adapter.count("battle_content_probe = true") == 2
    assert adapter.count("battle_content_list = true") == 2
    assert adapter.count("battle_content_describe = true") == 2
    assert adapter.count("battle_content_controller_only = true") == 2
    assert adapter.count("battle_content_policy_exposed = false") == 2
    assert "battle_content_probe = false" in unbound
    assert "battle_content_list = false" in unbound
    assert "battle_content_describe = false" in unbound
    assert "battle_content_policy_exposed = false" in unbound


def test_content_runtime_uses_exact_authoritative_sources_and_closed_locators() -> None:
    source = CONTENT.read_text(encoding="utf-8")

    for exact_type in (
        "SongsOfConquest.FactionTypes",
        "SongsOfConquest.FactionTypesExtensions",
        "SongsOfConquest.Common.IFactionLookup",
        "SongsOfConquest.Common.Gamestate.Faction.FactionLookup",
        "SongsOfConquest.Common.Gamestate.Faction.FactionManifest",
        "SongsOfConquest.Common.IWielderManifest",
        "SongsOfConquest.Common.WielderManifest",
        "SongsOfConquest.SpellTypes",
        "SongsOfConquest.Common.Spells.ISpellManifest",
        "SongsOfConquest.Common.Spells.SpellManifest",
        "SongsOfConquest.TroopAbilityType",
        "SongsOfConquest.Common.ITroopAbilityManifest",
        "SongsOfConquest.Common.TroopAbilityManifest",
        "SongsOfConquest.BattleMapEntities",
        "SongsOfConquest.Common.Details.IMapEntityManifestRetriever",
        "SongsOfConquest.Common.Details.MapEntityManifestRetriever",
        "SongsOfConquest.Common.Entities.MapEntityManifest",
        "SongsOfConquest.Server.Adventure.Map.Provider.LevelType",
        "SongsOfConquest.Server.Adventure.Map.Provider.LevelTypeExtensions",
        "SongsOfConquest.Server.Adventure.Map.Provider.IInternalLevelSerializer",
        "SongsOfConquest.Server.Adventure.Map.Provider.ILocalLevelSerializer",
        "SongsOfConquest.Server.Adventure.Map.Provider.InternalLevelSerializer",
        "SongsOfConquest.Server.Adventure.Map.Provider.LocalLevelSerializer",
        "SongsOfConquest.TroopUpgradeType",
        "SongsOfConquest.Common.Gamestate.Unit.IUnitDefinition",
        "SongsOfConquest.Common.Gamestate.Unit.UnitDefinition",
    ):
        assert f'"{exact_type}"' in source

    for locator_type in (
        "enum_ref",
        "faction_ref",
        "unit_family_ref",
        "troop_definition_ref",
        "commander_definition",
        "battle_map_ref",
    ):
        assert f'"{locator_type}"' in source

    faction = _method(
        source,
        "private List<ContentCatalogItem> ContentBuildFactions",
        "private List<ContentCatalogItem> ContentBuildUnitDefinitions",
    )
    assert '"GetFactionIndex"' in faction
    assert '"GetFactionByIndex"' in faction
    assert '"GetFactionById"' in faction
    assert 'GetMember(byIndex, "FactionIndex")' in faction
    assert 'GetMember(byIndex, "Id")' in faction
    assert "ReferenceEquals(byIndex, byId)" in faction
    assert "LanguageKey" not in faction


def test_unit_base_keys_roundtrip_and_mod_provenance_fail_closed() -> None:
    source = CONTENT.read_text(encoding="utf-8")

    units = _method(
        source,
        "private List<ContentCatalogItem> ContentBuildUnitDefinitions",
        "private List<ContentCatalogItem> ContentBuildCommanders",
    )
    assert '["base_key"] = family.BaseKey' in units
    assert '["base_key"] = variant.BaseKey' in units
    assert '"SongsOfConquest.Common.Gamestate.Unit.UnitDefinition"' in units
    assert '"SongsOfConquest.TroopUpgradeType"' in units
    assert 'Invoke(lookup, "GetUnitCount", factionIndex)' in units
    assert 'Invoke(factionDefinition, "GetUnit", unitIndex)' in units
    assert "ReferenceEquals(directDefinition, lookupDefinition)" in units
    assert 'GetMember(lookupDefinition, "FactionIndex")' in units
    assert 'GetMember(lookupDefinition, "UnitIndex")' in units
    assert 'GetMember(definition, "BaseKey")' in units
    assert 'GetMember(definition, "NameKeyNoPath")' in units
    assert 'baseKey + "/Name"' in units
    assert 'baseKey + "/Description"' in units
    assert "variantBaseKeys.Add(names.BaseKey)" in units
    assert "familyBaseKeys.Add(vanilla.BaseKey)" in units
    assert 'GetMember(definition, "HasStatsVariant")' in units
    assert 'GetMember(entry, "StatsVariant")' not in units
    assert "Every UnitDefinitionEntry upgrade slot must be non-null." in units
    assert "variants.Count != ContentTroopUpgradeSlots.Length" in units
    for slot in (
        "ArcanaUpgraded",
        "CreationUpgraded",
        "OrderUpgraded",
        "SuperUpgraded",
        "Upgraded",
        "Vanilla",
    ):
        assert f'"{slot}"' in source

    commander = _method(
        source,
        "private List<ContentCatalogItem> ContentBuildCommanders",
        "private sealed class ContentFactionBinding",
    )
    assert 'GetMember(definition, "IsMod")' in commander
    assert '"provenance_unknown"' in commander
    assert "modServiceIdentifier" in commander
    assert '"mod."' not in commander
    assert "uniqueName.ToLower(CultureInfo.CurrentCulture)" in commander
    assert "registryKey, expectedRegistryKey" in commander
    assert "evaluateCampaignAvailability: true" in commander

    availability = _method(
        source,
        "private JObject ContentAvailabilityFromParts",
        "private static JObject ContentAlwaysAvailable",
    )
    assert 'GetMember(addonProfile, "PreventUseInOlderCampaigns")' in availability
    assert 'Invoke(addonManager, "AllowedInCurrentCampaign", includedAddon)' in availability
    assert "campaignAvailable && gameConfigAvailable" in availability


def test_map_digest_is_raw_source_bytes_before_compatibility() -> None:
    source = CONTENT.read_text(encoding="utf-8")
    internal = _method(
        source,
        "private void ContentAppendInternalMaps",
        "private void ContentAppendLocalMaps",
    )
    local = _method(
        source,
        "private void ContentAppendLocalMaps",
        "private static void ContentAppendMapItem",
    )

    for body in (internal, local):
        digest = body.index("var rawContentSha256 = Sha256(rawBytes);")
        compatibility = body.index("LoadFixtureMapFromCapturedBytes(")
        assert digest < compatibility
    assert '"raw_source_payload_before_compatibility"' in source
    assert '"raw_content_sha256"' in source
    assert '"relative_path"' in source
    assert '"level_type_symbol"' in source
    assert '"level_type_value"' in source
    assert '"source"] = "internal"' not in source  # source is carried from provider branch


def test_local_map_bytes_are_bounded_non_reparse_and_race_checked() -> None:
    source = CONTENT.read_text(encoding="utf-8")
    local = _method(
        source,
        "private void ContentAppendLocalMaps",
        "private static void ContentAppendMapItem",
    )

    assert "ContentReadStableLocalMapBytes(resolvedPath)" in local
    assert "File.ReadAllBytes" not in local
    assert "ContentRequireNoReparsePath(canonicalPath)" in local
    assert "FileAttributes.ReparsePoint" in local
    assert "Path.GetDirectoryName(current)" in local
    assert "var before = ContentCaptureLocalMapFileIdentity(resolvedPath)" in local
    assert "var after = ContentCaptureLocalMapFileIdentity(before.FullPath)" in local
    assert "ContentSameLocalMapFileIdentity(before, after)" in local
    assert "rawBytes.LongLength != before.Length" in local
    assert "LastWriteTimeUtcTicks" in local
    assert "stream.Length != before.Length" in local


def test_content_canonical_encoder_matches_the_python_contract_shape() -> None:
    source = CONTENT.read_text(encoding="utf-8")
    canonical = _method(
        source,
        "private static void ContentWriteCanonical",
        "private static void ContentWriteFrame",
    )

    assert 'ContentWriteAscii(destination, "N")' in canonical
    assert '"B1" : "B0"' in canonical
    assert "(byte)'I'" in canonical
    assert "destination.WriteByte((byte)'F')" in canonical
    assert "if (BitConverter.IsLittleEndian) Array.Reverse(bytes)" in canonical
    assert "(byte)'S'" in canonical
    assert '"A" + array.Count' in canonical
    assert '"O" + properties.Length' in canonical
    assert "(byte)'K'" in canonical
    assert "ContentUtf8Comparer.Instance" in canonical
    assert "ContentMaxCanonicalDepth" in canonical
    assert "ContentMaxCanonicalNodes" in canonical
    required_int = _method(
        source,
        "private static int ContentRequiredInt",
        "private static int ContentRequiredNonnegativeInt",
    )
    assert "value.GetType().IsEnum" in required_int
    assert "case TypeCode.Int32" in required_int
    assert "case TypeCode.Double" not in required_int
    assert "case TypeCode.Boolean" not in required_int


def test_catalog_cache_is_never_trusted_from_runtime_identity_alone() -> None:
    source = CONTENT.read_text(encoding="utf-8")
    getter = _method(
        source,
        "private ContentCatalogSnapshot ContentBuildCurrentCatalog",
        "private void ContentRememberCatalogAnchor",
    )

    # Assembly/profile identity cannot detect manifest, ownership, game-config,
    # workshop, or local-map byte changes. Controller discovery is intentionally
    # rebuilt so the request-bound digest observes drift and fails closed.
    assert "var catalog = ContentBuildCatalog(runtime, kind)" in getter
    assert "ContentRememberCatalogAnchor(runtime, kind, catalog.CatalogSha256)" in getter
    assert "return catalog" in getter
    assert "_contentCatalogs" not in source
    assert "TryGetValue(kind" not in getter
    assert "cached.RuntimeFingerprint" not in getter
    assert "ContentMaxCatalogAnchors" in source
    assert "ContentFailureRuntimeIdentity(" in source
    assert "typeof(ReflectionSocGameAdapter).Module" in source


def test_content_docs_describe_runtime_support_without_qualification_claim() -> None:
    doc = DOC.read_text(encoding="utf-8")

    assert "reflection adapter implements" in doc
    assert "semantic_local_name_unproven" in doc
    assert "unit_family_ref.base_key" in doc
    assert "IUnitDefinition.BaseKey" in doc
    assert "all six direct fields to be" in doc
    assert "does not provide the nonempty unique" in doc
    assert "not real-game qualification" in doc


def test_policy_reference_strings_use_only_exact_runtime_types() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    troop = _method(
        source,
        "public List<object> TroopSnapshot()",
        "private Dictionary<int, int> InitialFormationIndexes()",
    )
    exact_troop = _method(
        source,
        "private static string ExactTroopReferenceDisplay",
        "private static string ExactCommanderReferenceName",
    )
    exact_commander = _method(
        source,
        "private static string ExactCommanderReferenceName",
        "private static string StableIdentifier",
    )

    assert "ExactTroopReferenceDisplay(troopReference)" in troop
    assert "StableIdentifier(troopReference)" not in troop
    assert 'FindLoadedType("SongsOfConquest.Common.TroopReference")' in exact_troop
    assert "value.GetType() != expectedType" in exact_troop
    assert "BindingFlags.DeclaredOnly" in exact_troop
    assert "toString.Invoke(value, null)" in exact_troop
    assert "Convert.ToString" not in exact_troop
    assert 'FindLoadedType("SongsOfConquest.Common.CommanderReference")' in exact_commander
    assert 'TryMember(value, "Name") as string' in exact_commander
    assert "Convert.ToString" not in exact_commander

    observation_doc = OBSERVATION_DOC.read_text(encoding="utf-8")
    assert "do **not** qualify a semantic content-discovery `local-name`" in observation_doc
