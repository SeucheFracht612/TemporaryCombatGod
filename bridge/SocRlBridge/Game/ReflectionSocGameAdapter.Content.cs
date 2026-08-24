using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string ContentProbeRequestSchema = "soc-content-probe-request/1";
        private const string ContentProbeSchema = "soc-content-probe/2";
        private const string ContentListRequestSchema = "soc-content-list-request/1";
        private const string ContentListSchema = "soc-content-list/2";
        private const string ContentDescribeRequestSchema = "soc-content-describe-request/1";
        private const string ContentDescribeSchema = "soc-content-describe/2";
        private const string ContentRuntimeSchema = "soc-content-runtime/2";
        private const string ContentSemanticKeyPrefix = "soc-content://v1/";
        private const string ContentOfficialNamespace = "lavapotion.songs-of-conquest";
        private const string ContentLocalEditorNamespace = "combatgod.local-editor";
        private const string ContentMapDigestDomain =
            "raw_source_payload_before_compatibility";

        private const int ContentMaxDefinitionsPerKind = 32768;
        private const int ContentMaxPropertiesPerDefinition = 256;
        private const int ContentMaxRelationshipsPerDefinition = 256;
        private const int ContentMaxSemanticKeyWireBytes = 2048;
        private const int ContentMaxCanonicalDepth = 16;
        private const int ContentMaxCanonicalNodes = 1000000;
        private const int ContentMaxCatalogAnchors = 64;
        private const int ContentMaxWireBytes = 64 * 1024 * 1024;
        private const long ContentMaxJsonInteger = 9007199254740991L;
        private const long ContentMaxMapRawBytes = 256L * 1024L * 1024L;

        private static readonly string[] ContentKinds =
        {
            "battle_map",
            "battle_map_entity",
            "commander",
            "faction",
            "spell",
            "troop_ability",
            "unit_definition",
            "unit_variant"
        };

        private static readonly HashSet<string> ContentKindSet =
            new HashSet<string>(ContentKinds, StringComparer.Ordinal);

        private static readonly string[] ContentTroopUpgradeSlots =
        {
            "ArcanaUpgraded",
            "CreationUpgraded",
            "OrderUpgraded",
            "SuperUpgraded",
            "Upgraded",
            "Vanilla"
        };

        private static readonly HashSet<string> ContentProbeFailureReasons =
            new HashSet<string>(StringComparer.Ordinal)
            {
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
                "semantic_coverage_incomplete"
            };

        private static readonly UTF8Encoding ContentStrictUtf8 =
            new UTF8Encoding(false, true);

        // Small controller-only anchors make backend-unavailable races bindable to
        // the catalog named by a prior request. They never authorize a positive
        // list/describe response; current content is always rebuilt first.
        private readonly object _contentCatalogAnchorLock = new object();
        private readonly Dictionary<string, ContentCatalogAnchor> _contentCatalogAnchors =
            new Dictionary<string, ContentCatalogAnchor>(StringComparer.Ordinal);
        private readonly Dictionary<string, string> _contentLatestAnchorByKind =
            new Dictionary<string, string>(StringComparer.Ordinal);
        private readonly Queue<string> _contentCatalogAnchorOrder = new Queue<string>();

        private sealed class ContentRuntimeContext
        {
            public object ServerContext;
            public object ClientSettings;
            public object SelectedContentProfile;
            public object[] IncludedContentProfiles;
            public JObject Identity;
        }

        private sealed class ContentCatalogItem
        {
            public string SemanticKey;
            public JObject Locator;
            public JObject Provenance;
            public JObject Availability;
            public JObject Definition;
        }

        private sealed class ContentCatalogSnapshot
        {
            public string SourceType;
            public string SourceManifestSha256;
            public string CatalogSha256;
            public int Count;
            public JObject ListResponse;
            public Dictionary<string, JObject> Definitions;
        }

        private sealed class ContentCatalogAnchor
        {
            public string Kind;
            public string CatalogSha256;
            public JObject RuntimeIdentity;
        }

        private sealed class ContentKindException : Exception
        {
            public ContentKindException(string reason, string message, bool supported = true)
                : base(message)
            {
                if (!ContentProbeFailureReasons.Contains(reason))
                    throw new ArgumentOutOfRangeException(nameof(reason));
                Reason = reason;
                Supported = supported;
            }

            public string Reason { get; }
            public bool Supported { get; }
        }

        private sealed class ContentSemanticKeyParts
        {
            public string Raw;
            public string Namespace;
            public string Kind;
            public string LocalName;
            public string ExpectedCatalogSha256;
        }

        private object ContentProbe(JObject parameters)
        {
            var requestedKinds = ContentValidateProbeRequest(parameters);
            ContentRuntimeContext runtime;
            try
            {
                runtime = ContentResolveRuntime();
            }
            catch
            {
                var unavailable = ContentUnavailableRuntimeIdentity();
                return new JObject
                {
                    ["schema"] = ContentProbeSchema,
                    ["runtime"] = unavailable,
                    ["kinds"] = new JArray(requestedKinds.Select(kind =>
                        ContentIncompleteProbe(kind, false, "backend_unavailable")))
                };
            }

            var statuses = new JArray();
            foreach (var kind in requestedKinds)
            {
                try
                {
                    var catalog = ContentBuildCurrentCatalog(runtime, kind);
                    statuses.Add(new JObject
                    {
                        ["kind"] = kind,
                        ["supported"] = true,
                        ["complete"] = true,
                        ["source_type"] = catalog.SourceType,
                        ["source_manifest_sha256"] = catalog.SourceManifestSha256,
                        ["source_entry_count"] = catalog.Count,
                        ["binding_count"] = catalog.Count,
                        ["definition_count"] = catalog.Count,
                        ["failure_reasons"] = new JArray()
                    });
                }
                catch (ContentKindException ex)
                {
                    statuses.Add(ContentIncompleteProbe(kind, ex.Supported, ex.Reason));
                }
                catch
                {
                    statuses.Add(ContentIncompleteProbe(kind, false, "backend_unavailable"));
                }
            }

            return new JObject
            {
                ["schema"] = ContentProbeSchema,
                ["runtime"] = runtime.Identity.DeepClone(),
                ["kinds"] = statuses
            };
        }

        private object ContentList(JObject parameters)
        {
            var kind = ContentValidateListRequest(parameters);
            ContentRuntimeContext runtime;
            try
            {
                runtime = ContentResolveRuntime();
            }
            catch
            {
                return ContentListFailure(
                    ContentFailureRuntimeIdentity(kind, null),
                    kind,
                    "backend_unavailable");
            }

            try
            {
                var catalog = ContentBuildCurrentCatalog(runtime, kind);
                return catalog.ListResponse.DeepClone();
            }
            catch (ContentKindException ex)
            {
                return ContentListFailure(
                    runtime.Identity,
                    kind,
                    ex.Reason == "backend_unavailable"
                        ? "backend_unavailable"
                        : ex.Reason == "kind_unavailable"
                            ? "kind_unavailable"
                            : "manifest_incomplete");
            }
            catch
            {
                return ContentListFailure(runtime.Identity, kind, "backend_unavailable");
            }
        }

        private object ContentDescribe(JObject parameters)
        {
            var request = ContentValidateDescribeRequest(parameters);
            ContentRuntimeContext runtime;
            try
            {
                runtime = ContentResolveRuntime();
            }
            catch
            {
                return ContentDescribeFailure(
                    ContentFailureRuntimeIdentity(
                        request.Kind, request.ExpectedCatalogSha256),
                    request,
                    "backend_unavailable",
                    null);
            }

            ContentCatalogSnapshot catalog;
            try
            {
                catalog = ContentBuildCurrentCatalog(runtime, request.Kind);
            }
            catch (ContentKindException)
            {
                // A describe request is anchored to a previously complete catalog.
                // If that catalog can no longer be reconstructed authoritatively, the
                // only contract-valid answer is controller unavailability. Reporting
                // manifest_incomplete/kind_unavailable here would incorrectly turn a
                // runtime race into a property of the already-bound catalog.
                return ContentDescribeFailure(
                    runtime.Identity, request, "backend_unavailable", null);
            }
            catch
            {
                return ContentDescribeFailure(
                    runtime.Identity, request, "backend_unavailable", null);
            }

            if (!string.Equals(
                    request.ExpectedCatalogSha256,
                    catalog.CatalogSha256,
                    StringComparison.Ordinal))
            {
                return ContentDescribeFailure(
                    runtime.Identity,
                    request,
                    "catalog_changed",
                    catalog.CatalogSha256);
            }

            if (!catalog.Definitions.TryGetValue(request.Raw, out var definition))
                return ContentDescribeFailure(runtime.Identity, request, "not_found", null);

            return new JObject
            {
                ["schema"] = ContentDescribeSchema,
                ["found"] = true,
                ["runtime"] = runtime.Identity.DeepClone(),
                ["catalog_sha256"] = catalog.CatalogSha256,
                ["definition"] = definition.DeepClone()
            };
        }

        private ContentCatalogSnapshot ContentBuildCurrentCatalog(
            ContentRuntimeContext runtime,
            string kind)
        {
            // Rebuild from authoritative runtime services on every controller call.
            // Availability and installed content can change without changing the
            // game assembly/profile identity. Reusing a cached positive catalog could
            // therefore publish stale ownership or addon claims. The request-bound
            // catalog digest turns any rebuild drift into catalog_changed/fail-closed.
            var catalog = ContentBuildCatalog(runtime, kind);
            ContentRememberCatalogAnchor(runtime, kind, catalog.CatalogSha256);
            return catalog;
        }

        private void ContentRememberCatalogAnchor(
            ContentRuntimeContext runtime,
            string kind,
            string catalogSha256)
        {
            var key = kind + "|" + catalogSha256;
            lock (_contentCatalogAnchorLock)
            {
                if (_contentCatalogAnchors.TryGetValue(key, out var existing))
                {
                    existing.RuntimeIdentity = (JObject)runtime.Identity.DeepClone();
                    _contentLatestAnchorByKind[kind] = key;
                    return;
                }
                _contentCatalogAnchors.Add(key, new ContentCatalogAnchor
                {
                    Kind = kind,
                    CatalogSha256 = catalogSha256,
                    RuntimeIdentity = (JObject)runtime.Identity.DeepClone()
                });
                _contentLatestAnchorByKind[kind] = key;
                _contentCatalogAnchorOrder.Enqueue(key);
                while (_contentCatalogAnchorOrder.Count > ContentMaxCatalogAnchors)
                {
                    var evictedKey = _contentCatalogAnchorOrder.Dequeue();
                    if (!_contentCatalogAnchors.TryGetValue(evictedKey, out var evicted))
                        continue;
                    _contentCatalogAnchors.Remove(evictedKey);
                    if (_contentLatestAnchorByKind.TryGetValue(
                            evicted.Kind, out var latestKey) &&
                        string.Equals(latestKey, evictedKey, StringComparison.Ordinal))
                    {
                        _contentLatestAnchorByKind.Remove(evicted.Kind);
                    }
                }
            }
        }

        private JObject ContentFailureRuntimeIdentity(
            string kind,
            string expectedCatalogSha256)
        {
            lock (_contentCatalogAnchorLock)
            {
                string key;
                if (expectedCatalogSha256 != null)
                {
                    key = kind + "|" + expectedCatalogSha256;
                }
                else if (!_contentLatestAnchorByKind.TryGetValue(kind, out key))
                {
                    key = null;
                }
                if (key != null && _contentCatalogAnchors.TryGetValue(key, out var anchor) &&
                    string.Equals(anchor.Kind, kind, StringComparison.Ordinal) &&
                    (expectedCatalogSha256 == null || string.Equals(
                        anchor.CatalogSha256,
                        expectedCatalogSha256,
                        StringComparison.Ordinal)))
                {
                    return (JObject)anchor.RuntimeIdentity.DeepClone();
                }
            }
            return ContentUnavailableRuntimeIdentity();
        }

        private static JObject ContentIncompleteProbe(
            string kind,
            bool supported,
            string reason)
        {
            if (!ContentProbeFailureReasons.Contains(reason))
                throw new ArgumentOutOfRangeException(nameof(reason));
            return new JObject
            {
                ["kind"] = kind,
                ["supported"] = supported,
                ["complete"] = false,
                ["source_type"] = supported ? ContentSourceType(kind) : null,
                ["source_manifest_sha256"] = null,
                ["source_entry_count"] = 0,
                ["binding_count"] = 0,
                ["definition_count"] = 0,
                ["failure_reasons"] = new JArray(reason)
            };
        }

        private static JObject ContentListFailure(
            JObject runtime,
            string kind,
            string reason)
        {
            return new JObject
            {
                ["schema"] = ContentListSchema,
                ["listed"] = false,
                ["runtime"] = runtime.DeepClone(),
                ["kind"] = kind,
                ["failure_reason"] = reason
            };
        }

        private static JObject ContentDescribeFailure(
            JObject runtime,
            ContentSemanticKeyParts request,
            string reason,
            string currentCatalogSha256)
        {
            return new JObject
            {
                ["schema"] = ContentDescribeSchema,
                ["found"] = false,
                ["runtime"] = runtime.DeepClone(),
                ["semantic_key"] = request.Raw,
                ["failure_reason"] = reason,
                ["current_catalog_sha256"] = currentCatalogSha256 == null
                    ? JValue.CreateNull()
                    : new JValue(currentCatalogSha256)
            };
        }

        private ContentRuntimeContext ContentResolveRuntime()
        {
            ResolveGameAndBattleManagers();
            if (_game == null)
                throw new InvalidOperationException("Songs of Conquest IGame is unavailable.");
            var server = GetMember(_game, "server");
            var serverContext = GetMember(server, "Context");
            var clientSettings = ResolveContextService(
                serverContext, "SongsOfConquest.Client.Settings.IClientSettings");
            var debug = GetMember(clientSettings, "Debug");
            var selectedProfile = GetMember(debug, "ContentProfile");
            var contentProfile = ContentIdentityText(
                Convert.ToString(selectedProfile, CultureInfo.InvariantCulture),
                "content profile",
                256);
            var gameVersion = ContentIdentityText(Application.version, "game version", 256);
            var adapter = "reflection-v" + SocRlBridge.BridgeMetadata.Version;

            var fingerprintDocument = new JObject
            {
                ["schema"] = "soc-content-runtime-fingerprint/1",
                ["game_version"] = gameVersion,
                ["unity_version"] = ContentIdentityText(
                    Application.unityVersion, "Unity version", 256),
                ["content_profile"] = contentProfile,
                ["bridge_version"] = SocRlBridge.BridgeMetadata.Version,
                ["adapter"] = adapter,
                ["runtime_modules"] = ContentRuntimeModuleIdentities()
            };
            var fingerprint = ContentCanonicalSha256(fingerprintDocument);
            var identity = new JObject
            {
                ["schema"] = ContentRuntimeSchema,
                ["game_version"] = gameVersion,
                ["content_profile"] = contentProfile,
                ["bridge_version"] = SocRlBridge.BridgeMetadata.Version,
                ["adapter"] = adapter,
                ["runtime_fingerprint_sha256"] = fingerprint
            };
            return new ContentRuntimeContext
            {
                ServerContext = serverContext,
                ClientSettings = clientSettings,
                SelectedContentProfile = selectedProfile,
                Identity = identity
            };
        }

        private static JObject ContentUnavailableRuntimeIdentity()
        {
            var gameVersion = string.IsNullOrWhiteSpace(Application.version)
                ? "unavailable"
                : Application.version.Trim();
            var adapter = "reflection-v" + SocRlBridge.BridgeMetadata.Version;
            var document = new JObject
            {
                ["schema"] = "soc-content-runtime-fingerprint/1",
                ["game_version"] = gameVersion,
                ["content_profile"] = "unavailable",
                ["bridge_version"] = SocRlBridge.BridgeMetadata.Version,
                ["adapter"] = adapter
            };
            return new JObject
            {
                ["schema"] = ContentRuntimeSchema,
                ["game_version"] = gameVersion,
                ["content_profile"] = "unavailable",
                ["bridge_version"] = SocRlBridge.BridgeMetadata.Version,
                ["adapter"] = adapter,
                ["runtime_fingerprint_sha256"] = ContentCanonicalSha256(document)
            };
        }

        private static JArray ContentRuntimeModuleIdentities()
        {
            var typeNames = new[]
            {
                "SongsOfConquest.FactionTypes",
                "SongsOfConquest.SpellTypes",
                "SongsOfConquest.TroopAbilityType",
                "SongsOfConquest.BattleMapEntities",
                "SongsOfConquest.Server.Adventure.Map.Provider.LevelType",
                "SongsOfConquest.TroopUpgradeType",
                "SongsOfConquest.Common.IFactionLookup",
                "SongsOfConquest.Common.Gamestate.Unit.IUnitDefinition",
                "SongsOfConquest.Common.Gamestate.Unit.UnitDefinition",
                "SongsOfConquest.Common.IWielderManifest",
                "SongsOfConquest.Common.Spells.ISpellManifest",
                "SongsOfConquest.Common.ITroopAbilityManifest",
                "SongsOfConquest.Common.Details.IMapEntityManifestRetriever"
            };
            var modules = new Dictionary<Guid, Module>();
            var bridgeModule = typeof(ReflectionSocGameAdapter).Module;
            modules[bridgeModule.ModuleVersionId] = bridgeModule;
            foreach (var typeName in typeNames)
            {
                var type = FindLoadedType(typeName);
                if (type == null) continue;
                modules[type.Module.ModuleVersionId] = type.Module;
            }
            var entries = modules.Values.Select(module => new JObject
                {
                    ["assembly"] = module.Assembly.FullName,
                    ["module_mvid"] = module.ModuleVersionId.ToString("D")
                })
                .OrderBy(item => item["assembly"].Value<string>(), ContentUtf8Comparer.Instance)
                .ThenBy(item => item["module_mvid"].Value<string>(), ContentUtf8Comparer.Instance)
                .ToArray();
            return new JArray(entries);
        }

        private ContentCatalogSnapshot ContentBuildCatalog(
            ContentRuntimeContext runtime,
            string kind)
        {
            List<ContentCatalogItem> items;
            switch (kind)
            {
                case "faction":
                    items = ContentBuildFactions(runtime);
                    break;
                case "commander":
                    items = ContentBuildCommanders(runtime);
                    break;
                case "spell":
                    items = ContentBuildSpells(runtime);
                    break;
                case "troop_ability":
                    items = ContentBuildTroopAbilities(runtime);
                    break;
                case "battle_map_entity":
                    items = ContentBuildBattleMapEntities(runtime);
                    break;
                case "battle_map":
                    items = ContentBuildBattleMaps(runtime);
                    break;
                case "unit_definition":
                    items = ContentBuildUnitDefinitions(runtime);
                    break;
                case "unit_variant":
                    items = ContentBuildUnitVariants(runtime);
                    break;
                default:
                    throw new ContentKindException(
                        "kind_unavailable", "Unknown content kind.", false);
            }
            return ContentAssembleCatalog(runtime, kind, items);
        }

        private ContentCatalogSnapshot ContentAssembleCatalog(
            ContentRuntimeContext runtime,
            string kind,
            List<ContentCatalogItem> items)
        {
            if (items == null || items.Count > ContentMaxDefinitionsPerKind)
                throw new ContentKindException(
                    "manifest_unavailable", "Content definition count exceeds the bound.");

            var semanticKeys = new HashSet<string>(StringComparer.Ordinal);
            var locatorKeys = new HashSet<string>(StringComparer.Ordinal);
            foreach (var item in items)
            {
                if (item == null || item.Locator == null || item.Definition == null ||
                    item.Provenance == null || item.Availability == null)
                {
                    throw new ContentKindException(
                        "missing_definition", "Content catalog contained a partial item.");
                }
                var parsed = ContentParseSemanticKey(item.SemanticKey);
                if (!string.Equals(parsed.Kind, kind, StringComparison.Ordinal))
                    throw new ContentKindException(
                        "locator_kind_mismatch", "Semantic key kind mismatch.");
                if (!semanticKeys.Add(item.SemanticKey))
                    throw new ContentKindException(
                        "duplicate_semantic_key", "Duplicate semantic content key.");
                var locatorKey = Convert.ToBase64String(ContentCanonicalBytes(item.Locator));
                if (!locatorKeys.Add(locatorKey))
                    throw new ContentKindException(
                        "duplicate_source_locator", "Duplicate typed source locator.");
            }

            var sourceEntries = items.Select(item => new JObject
                {
                    ["locator"] = item.Locator.DeepClone()
                })
                .OrderBy(
                    entry => (JObject)entry["locator"],
                    ContentCanonicalTokenComparer.Instance)
                .ToArray();
            var sourceType = ContentSourceType(kind);
            var manifestDigestDocument = new JObject
            {
                ["source_type"] = sourceType,
                ["entries"] = new JArray(sourceEntries.Select(entry => entry.DeepClone()))
            };
            var manifestSha256 = ContentCanonicalSha256(manifestDigestDocument);
            var sourceManifest = new JObject
            {
                ["source_type"] = sourceType,
                ["entry_count"] = sourceEntries.Length,
                ["entries"] = new JArray(sourceEntries),
                ["sha256"] = manifestSha256
            };

            var orderedItems = items
                .OrderBy(item => item.SemanticKey, ContentUtf8Comparer.Instance)
                .ToArray();
            var bindings = new JArray(orderedItems.Select(item => new JObject
            {
                ["semantic_key"] = item.SemanticKey,
                ["locator"] = item.Locator.DeepClone(),
                ["provenance"] = item.Provenance.DeepClone(),
                ["availability"] = item.Availability.DeepClone()
            }));
            var summaries = new JArray(orderedItems.Select(item => new JObject
            {
                ["semantic_key"] = item.SemanticKey,
                ["display_name_key"] = item.Definition["display_name_key"].DeepClone(),
                ["description_key"] = item.Definition["description_key"].DeepClone(),
                ["definition_sha256"] = item.Definition["definition_sha256"].DeepClone()
            }));

            var digestDocument = new JObject
            {
                ["runtime"] = runtime.Identity.DeepClone(),
                ["kind"] = kind,
                ["source_manifest"] = sourceManifest.DeepClone(),
                ["bindings"] = bindings.DeepClone(),
                ["definitions"] = summaries.DeepClone()
            };
            var catalogSha256 = ContentCanonicalSha256(digestDocument);
            var listResponse = new JObject
            {
                ["schema"] = ContentListSchema,
                ["listed"] = true,
                ["runtime"] = runtime.Identity.DeepClone(),
                ["kind"] = kind,
                ["source_manifest"] = sourceManifest,
                ["bindings"] = bindings,
                ["definitions"] = summaries,
                ["catalog_sha256"] = catalogSha256
            };
            ContentEnsureWireBound(listResponse);
            return new ContentCatalogSnapshot
            {
                SourceType = sourceType,
                SourceManifestSha256 = manifestSha256,
                CatalogSha256 = catalogSha256,
                Count = items.Count,
                ListResponse = listResponse,
                Definitions = orderedItems.ToDictionary(
                    item => item.SemanticKey,
                    item => (JObject)item.Definition.DeepClone(),
                    StringComparer.Ordinal)
            };
        }

        private List<ContentCatalogItem> ContentBuildFactions(ContentRuntimeContext runtime)
        {
            var factionType = ContentRequireEnumType("SongsOfConquest.FactionTypes");
            var extensionType = FindLoadedType("SongsOfConquest.FactionTypesExtensions")
                ?? throw new ContentKindException(
                    "backend_unavailable", "FactionTypesExtensions is unavailable.", false);
            var lookup = ContentResolveService(
                runtime.ServerContext, "SongsOfConquest.Common.IFactionLookup");
            ContentRequireExactRuntimeType(
                lookup,
                "SongsOfConquest.Common.Gamestate.Faction.FactionLookup",
                "IFactionLookup service");
            var manifest = GetMember(lookup, "_manifest")
                ?? throw new ContentKindException(
                    "manifest_unavailable", "FactionManifest is unavailable.");
            ContentRequireExactRuntimeType(
                manifest,
                "SongsOfConquest.Common.Gamestate.Faction.FactionManifest",
                "FactionLookup._manifest");

            var enumValues = ContentDistinctEnumValues(factionType)
                .Where(value =>
                {
                    var name = Enum.GetName(factionType, value);
                    var id = Convert.ToInt64(value, CultureInfo.InvariantCulture);
                    return name != "Random" && name != "None" && id != 99 && id != 100;
                })
                .ToArray();
            var manifestCount = ContentRequiredNonnegativeInt(
                GetMember(manifest, "FactionCount"), "FactionManifest.FactionCount");
            if (manifestCount != enumValues.Length || manifestCount > ContentMaxDefinitionsPerKind)
            {
                throw new ContentKindException(
                    "binding_roundtrip_mismatch",
                    "FactionManifest count does not match non-sentinel FactionTypes.");
            }

            var items = new List<ContentCatalogItem>(manifestCount);
            var indexes = new HashSet<int>();
            var ids = new HashSet<int>();
            for (var enumPosition = 0; enumPosition < enumValues.Length; enumPosition++)
            {
                var enumValue = enumValues[enumPosition];
                var symbol = ContentEngineSymbol(
                    Enum.GetName(factionType, enumValue), "FactionTypes symbol");
                var id64 = Convert.ToInt64(enumValue, CultureInfo.InvariantCulture);
                if (id64 < 0 || id64 > ushort.MaxValue)
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch", "FactionTypes ID is outside UInt16.");
                var id = (int)id64;
                var indexValue = ContentInvokeExactStatic(
                    extensionType, "GetFactionIndex", enumValue);
                var factionIndex = ContentRequiredNonnegativeInt(
                    indexValue, "FactionTypesExtensions.GetFactionIndex");
                if (!indexes.Add(factionIndex) || !ids.Add(id))
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch", "Faction identity is not bijective.");

                var byIndex = Invoke(manifest, "GetFactionByIndex", factionIndex);
                var byId = Invoke(manifest, "GetFactionById", (ushort)id);
                if (byIndex == null || byId == null || !ReferenceEquals(byIndex, byId) ||
                    ContentRequiredNonnegativeInt(
                        GetMember(byIndex, "FactionIndex"),
                        "FactionDefinition.FactionIndex") != factionIndex ||
                    ContentRequiredUShort(GetMember(byIndex, "Id"), "FactionDefinition.Id") != id)
                {
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "FactionTypes symbol/ID/index did not retrieve one definition.");
                }

                var locator = ContentFactionLocator(factionIndex, id, symbol);
                var semanticKey = ContentSemanticKey(
                    ContentOfficialNamespace, "faction", symbol);
                var displayNameKey = ContentLocalizationKey(
                    GetMember(byIndex, "NameKey"), "FactionDefinition.NameKey");
                var descriptionKey = ContentLocalizationKey(
                    GetMember(byIndex, "DescriptionKey"),
                    "FactionDefinition.DescriptionKey");
                var availabilityStatus = Invoke(lookup, "GetFactionAvailability", enumValue);
                var availability = ContentDefinitionAvailability(
                    runtime,
                    byIndex,
                    ContentResolveService(
                        runtime.ServerContext, "SongsOfConquest.Addons.IAddonManager"),
                    availabilityStatus,
                    gameConfigAvailable: true,
                    evaluateCampaignAvailability: false);
                var properties = ContentProperties(
                    ContentProperty(
                        "gameplay.fully_playable",
                        "boolean",
                        ContentRequiredBool(
                            GetMember(byIndex, "FullyPlayable"),
                            "FactionDefinition.FullyPlayable")));
                var definition = ContentDefinition(
                    semanticKey,
                    displayNameKey,
                    descriptionKey,
                    properties,
                    new JArray());
                items.Add(new ContentCatalogItem
                {
                    SemanticKey = semanticKey,
                    Locator = locator,
                    Provenance = ContentOfficialProvenance(),
                    Availability = availability,
                    Definition = definition
                });
            }

            if (!indexes.SetEquals(Enumerable.Range(0, manifestCount)))
                throw new ContentKindException(
                    "binding_roundtrip_mismatch",
                    "FactionManifest indexes are not a complete contiguous bijection.");
            return items;
        }

        private List<ContentCatalogItem> ContentBuildUnitDefinitions(
            ContentRuntimeContext runtime)
        {
            var families = ContentResolveUnitFamilies(runtime);
            return families.Select(family =>
            {
                var semanticKey = ContentSemanticKey(
                    ContentOfficialNamespace, "unit_definition", family.BaseKey);
                var relationships = new List<JObject>
                {
                    ContentRelationship(
                        "belongs_to_faction",
                        ContentSemanticKey(
                            ContentOfficialNamespace,
                            "faction",
                            family.Faction.Symbol))
                };
                relationships.AddRange(family.Variants.Select(variant =>
                    ContentRelationship(
                        "has_variant",
                        ContentSemanticKey(
                            ContentOfficialNamespace,
                            "unit_variant",
                            variant.BaseKey))));
                return new ContentCatalogItem
                {
                    SemanticKey = semanticKey,
                    Locator = ContentUnitFamilyLocator(family),
                    Provenance = ContentOfficialProvenance(),
                    Availability = (JObject)family.Vanilla.Availability.DeepClone(),
                    Definition = ContentDefinition(
                        semanticKey,
                        family.Vanilla.NameKey,
                        family.Vanilla.DescriptionKey,
                        ContentProperties(),
                        ContentRelationships(relationships.ToArray()))
                };
            }).ToList();
        }

        private List<ContentCatalogItem> ContentBuildUnitVariants(
            ContentRuntimeContext runtime)
        {
            var families = ContentResolveUnitFamilies(runtime);
            var items = new List<ContentCatalogItem>();
            foreach (var family in families)
            {
                var familyKey = ContentSemanticKey(
                    ContentOfficialNamespace, "unit_definition", family.BaseKey);
                var factionKey = ContentSemanticKey(
                    ContentOfficialNamespace, "faction", family.Faction.Symbol);
                foreach (var variant in family.Variants)
                {
                    var semanticKey = ContentSemanticKey(
                        ContentOfficialNamespace, "unit_variant", variant.BaseKey);
                    var definition = variant.Definition;
                    if (GetMember(definition, "Stats") == null)
                        throw new ContentKindException(
                            "semantic_coverage_incomplete",
                            "IUnitDefinition.Stats is unavailable.");
                    items.Add(new ContentCatalogItem
                    {
                        SemanticKey = semanticKey,
                        Locator = new JObject
                        {
                            ["type"] = "troop_definition_ref",
                            ["family"] = ContentUnitFamilyLocator(family),
                            ["upgrade_slot"] = variant.UpgradeSlot,
                            ["upgrade_value"] = variant.UpgradeValue,
                            ["base_key"] = variant.BaseKey
                        },
                        Provenance = ContentOfficialProvenance(),
                        Availability = (JObject)variant.Availability.DeepClone(),
                        Definition = ContentDefinition(
                            semanticKey,
                            variant.NameKey,
                            variant.DescriptionKey,
                            ContentProperties(
                                ContentProperty(
                                    "combat.defense",
                                    "integer",
                                    ContentRequiredInt(
                                        GetMember(definition, "Defense"),
                                        "IUnitDefinition.Defense")),
                                ContentProperty(
                                    "combat.has_stats_variant",
                                    "boolean",
                                    ContentRequiredBool(
                                        GetMember(definition, "HasStatsVariant"),
                                        "IUnitDefinition.HasStatsVariant")),
                                ContentProperty(
                                    "combat.health",
                                    "integer",
                                    ContentRequiredInt(
                                        GetMember(definition, "Health"),
                                        "IUnitDefinition.Health")),
                                ContentProperty(
                                    "combat.initiative",
                                    "integer",
                                    ContentRequiredInt(
                                        GetMember(definition, "Initiative"),
                                        "IUnitDefinition.Initiative")),
                                ContentProperty(
                                    "combat.melee_offense",
                                    "integer",
                                    ContentRequiredInt(
                                        GetMember(definition, "MeleeOffense"),
                                        "IUnitDefinition.MeleeOffense")),
                                ContentProperty(
                                    "combat.movement",
                                    "integer",
                                    ContentRequiredInt(
                                        GetMember(definition, "Movement"),
                                        "IUnitDefinition.Movement")),
                                ContentProperty(
                                    "combat.ranged_offense",
                                    "integer",
                                    ContentRequiredInt(
                                        GetMember(definition, "RangedOffense"),
                                        "IUnitDefinition.RangedOffense")),
                                ContentProperty(
                                    "combat.tier",
                                    "integer",
                                    ContentRequiredInt(
                                        GetMember(definition, "Tier"),
                                        "IUnitDefinition.Tier"))),
                            ContentRelationships(
                                ContentRelationship("belongs_to_faction", factionKey),
                                ContentRelationship(
                                    "belongs_to_unit_definition", familyKey)))
                    });
                }
            }
            return items;
        }

        private List<ContentUnitFamilyBinding> ContentResolveUnitFamilies(
            ContentRuntimeContext runtime)
        {
            var factions = ContentResolveFactionLocators(runtime);
            var lookup = ContentResolveService(
                runtime.ServerContext, "SongsOfConquest.Common.IFactionLookup");
            ContentRequireExactRuntimeType(
                lookup,
                "SongsOfConquest.Common.Gamestate.Faction.FactionLookup",
                "IFactionLookup service");
            var addonManager = ContentResolveService(
                runtime.ServerContext, "SongsOfConquest.Addons.IAddonManager");
            var unitType = FindLoadedType(
                    "SongsOfConquest.Common.Gamestate.Unit.UnitDefinition")
                ?? throw new ContentKindException(
                    "backend_unavailable", "UnitDefinition type is unavailable.", false);
            var entryType = FindLoadedType(
                    "SongsOfConquest.Common.Gamestate.Faction.FactionDefinition+UnitDefinitionEntry")
                ?? throw new ContentKindException(
                    "backend_unavailable", "UnitDefinitionEntry type is unavailable.", false);
            var upgradeType = ContentRequireEnumType("SongsOfConquest.TroopUpgradeType");
            var upgrades = ContentExactTroopUpgradeValues(upgradeType);
            var families = new List<ContentUnitFamilyBinding>();
            var familyBaseKeys = new HashSet<string>(StringComparer.Ordinal);
            var variantBaseKeys = new HashSet<string>(StringComparer.Ordinal);

            foreach (var faction in factions.OrderBy(pair => pair.Key))
            {
                var factionIndex = faction.Key;
                var factionDefinition = Invoke(lookup, "GetFaction", factionIndex);
                ContentRequireExactRuntimeType(
                    factionDefinition,
                    "SongsOfConquest.Common.Gamestate.Faction.FactionDefinition",
                    "IFactionLookup.GetFaction result");
                if (ContentRequiredNonnegativeInt(
                        GetMember(factionDefinition, "FactionIndex"),
                        "IFactionDefinition.FactionIndex") != factionIndex)
                {
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "Unit source faction index did not roundtrip.");
                }
                var factionLanguageKey = ContentLocalizationKey(
                    GetMember(factionDefinition, "LanguageKey"),
                    "IFactionDefinition.LanguageKey");
                var unitCount = ContentRequiredNonnegativeInt(
                    Invoke(lookup, "GetUnitCount", factionIndex),
                    "IFactionLookup.GetUnitCount");
                if (unitCount != ContentRequiredNonnegativeInt(
                        GetMember(factionDefinition, "UnitCount"),
                        "IFactionDefinition.UnitCount") ||
                    unitCount > ContentMaxDefinitionsPerKind)
                {
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "Faction unit-family count did not roundtrip.");
                }

                for (var unitIndex = 0; unitIndex < unitCount; unitIndex++)
                {
                    var entry = Invoke(factionDefinition, "GetUnit", unitIndex);
                    if (entry == null || entry.GetType() != entryType)
                        throw new ContentKindException(
                            "missing_definition",
                            "IFactionDefinition.GetUnit did not return UnitDefinitionEntry.");
                    var variants = new List<ContentUnitVariantBinding>();
                    foreach (var slot in ContentTroopUpgradeSlots)
                    {
                        var directDefinition = GetMember(entry, slot);
                        if (directDefinition == null)
                            throw new ContentKindException(
                                "missing_definition",
                                "Every UnitDefinitionEntry upgrade slot must be non-null.");
                        if (directDefinition.GetType() != unitType)
                            throw new ContentKindException(
                                "binding_roundtrip_mismatch",
                                "UnitDefinitionEntry slot is not an exact UnitDefinition.");
                        var upgradeValue = upgrades[slot];
                        var lookupDefinition = Invoke(
                            lookup,
                            "GetUnit",
                            factionIndex,
                            unitIndex,
                            upgradeValue.EnumValue);
                        if (!ReferenceEquals(directDefinition, lookupDefinition) ||
                            ContentRequiredNonnegativeInt(
                                GetMember(lookupDefinition, "FactionIndex"),
                                "IUnitDefinition.FactionIndex") != factionIndex ||
                            ContentRequiredNonnegativeInt(
                                GetMember(lookupDefinition, "UnitIndex"),
                                "IUnitDefinition.UnitIndex") != unitIndex)
                        {
                            throw new ContentKindException(
                                "binding_roundtrip_mismatch",
                                "Unit slot did not roundtrip through IFactionLookup.GetUnit.");
                        }
                        var names = ContentQualifyUnitNames(
                            lookupDefinition, factionLanguageKey);
                        if (!variantBaseKeys.Add(names.BaseKey))
                            throw new ContentKindException(
                                "duplicate_semantic_key",
                                "IUnitDefinition.BaseKey is not globally unique.");
                        variants.Add(new ContentUnitVariantBinding
                        {
                            UpgradeSlot = slot,
                            UpgradeValue = upgradeValue.NumericValue,
                            Definition = lookupDefinition,
                            BaseKey = names.BaseKey,
                            NameKey = names.NameKey,
                            DescriptionKey = names.DescriptionKey,
                            Availability = ContentDefinitionAvailability(
                                runtime,
                                lookupDefinition,
                                addonManager,
                                authoritativeStatus: null,
                                gameConfigAvailable: true,
                                evaluateCampaignAvailability: false)
                        });
                    }
                    if (variants.Count != ContentTroopUpgradeSlots.Length)
                        throw new ContentKindException(
                            "missing_definition",
                            "UnitDefinitionEntry did not produce the exact six variants.");
                    var vanilla = variants.SingleOrDefault(
                        variant => variant.UpgradeSlot == "Vanilla");
                    if (vanilla == null)
                        throw new ContentKindException(
                            "missing_definition",
                            "UnitDefinitionEntry.Vanilla must be non-null.");
                    if (!familyBaseKeys.Add(vanilla.BaseKey))
                        throw new ContentKindException(
                            "duplicate_semantic_key",
                            "Vanilla BaseKey is not globally unique across unit families.");
                    families.Add(new ContentUnitFamilyBinding
                    {
                        Faction = faction.Value,
                        UnitIndex = unitIndex,
                        BaseKey = vanilla.BaseKey,
                        Vanilla = vanilla,
                        Variants = variants
                    });
                    if (families.Count > ContentMaxDefinitionsPerKind ||
                        variantBaseKeys.Count > ContentMaxDefinitionsPerKind)
                    {
                        throw new ContentKindException(
                            "manifest_unavailable",
                            "Unit content source exceeds the per-kind bound.");
                    }
                }
            }
            return families;
        }

        private static Dictionary<string, ContentTroopUpgradeValue>
            ContentExactTroopUpgradeValues(Type upgradeType)
        {
            var values = ContentDistinctEnumValues(upgradeType);
            if (values.Length != ContentTroopUpgradeSlots.Length)
                throw new ContentKindException(
                    "binding_roundtrip_mismatch",
                    "TroopUpgradeType is not the exact six-slot enum.");
            var result = new Dictionary<string, ContentTroopUpgradeValue>(
                StringComparer.Ordinal);
            foreach (var slot in ContentTroopUpgradeSlots)
            {
                object value;
                try { value = Enum.Parse(upgradeType, slot, false); }
                catch (Exception ex)
                {
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "TroopUpgradeType slot is unavailable: " + ex.Message);
                }
                if (!Enum.IsDefined(upgradeType, value) ||
                    !string.Equals(Enum.GetName(upgradeType, value), slot, StringComparison.Ordinal))
                {
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "TroopUpgradeType symbol did not roundtrip.");
                }
                var numeric = Convert.ToInt64(value, CultureInfo.InvariantCulture);
                if (numeric < int.MinValue || numeric > int.MaxValue)
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "TroopUpgradeType value is outside Int32.");
                result.Add(slot, new ContentTroopUpgradeValue
                {
                    EnumValue = value,
                    NumericValue = (int)numeric
                });
            }
            if (!new HashSet<object>(values).SetEquals(
                    result.Values.Select(item => item.EnumValue)))
            {
                throw new ContentKindException(
                    "binding_roundtrip_mismatch",
                    "TroopUpgradeType contains an unbound slot.");
            }
            return result;
        }

        private static ContentUnitQualifiedNames ContentQualifyUnitNames(
            object definition,
            string factionLanguageKey)
        {
            var localName = ContentLocalizationKey(
                GetMember(definition, "NameKeyNoPath"),
                "IUnitDefinition.NameKeyNoPath");
            var baseKey = ContentUnitBaseKey(
                GetMember(definition, "BaseKey"), "IUnitDefinition.BaseKey");
            var nameKey = ContentLocalizationKey(
                GetMember(definition, "NameKey"), "IUnitDefinition.NameKey");
            var descriptionKey = ContentLocalizationKey(
                GetMember(definition, "DescriptionKey"),
                "IUnitDefinition.DescriptionKey");
            if (!string.Equals(
                    baseKey,
                    factionLanguageKey + "/" + localName,
                    StringComparison.Ordinal) ||
                !string.Equals(nameKey, baseKey + "/Name", StringComparison.Ordinal) ||
                !string.Equals(
                    descriptionKey,
                    baseKey + "/Description",
                    StringComparison.Ordinal))
            {
                throw new ContentKindException(
                    "semantic_local_name_unproven",
                    "IUnitDefinition BaseKey/localization-key formula did not roundtrip.");
            }
            return new ContentUnitQualifiedNames
            {
                BaseKey = baseKey,
                NameKey = nameKey,
                DescriptionKey = descriptionKey
            };
        }

        private static string ContentUnitBaseKey(object value, string path)
        {
            string text;
            try
            {
                text = ContentSemanticComponent(
                    Convert.ToString(value, CultureInfo.InvariantCulture), path);
            }
            catch (Exception ex)
            {
                throw new ContentKindException(
                    "semantic_local_name_unproven",
                    path + " is not a bounded case-preserved key: " + ex.Message);
            }
            if (!text.Contains("/") || text.StartsWith("/", StringComparison.Ordinal) ||
                text.EndsWith("/", StringComparison.Ordinal) || text.Contains("\\") ||
                text.Split('/').Any(part => part.Length == 0 || part == "." || part == ".."))
            {
                throw new ContentKindException(
                    "semantic_local_name_unproven",
                    path + " is not a canonical faction/unit localization key.");
            }
            return text;
        }

        private static JObject ContentUnitFamilyLocator(ContentUnitFamilyBinding family)
        {
            return new JObject
            {
                ["type"] = "unit_family_ref",
                ["faction"] = family.Faction.Locator.DeepClone(),
                ["unit_index"] = family.UnitIndex,
                ["base_key"] = family.BaseKey
            };
        }

        private sealed class ContentUnitFamilyBinding
        {
            public ContentFactionBinding Faction;
            public int UnitIndex;
            public string BaseKey;
            public ContentUnitVariantBinding Vanilla;
            public List<ContentUnitVariantBinding> Variants;
        }

        private sealed class ContentUnitVariantBinding
        {
            public string UpgradeSlot;
            public int UpgradeValue;
            public object Definition;
            public string BaseKey;
            public string NameKey;
            public string DescriptionKey;
            public JObject Availability;
        }

        private sealed class ContentTroopUpgradeValue
        {
            public object EnumValue;
            public int NumericValue;
        }

        private sealed class ContentUnitQualifiedNames
        {
            public string BaseKey;
            public string NameKey;
            public string DescriptionKey;
        }

        private List<ContentCatalogItem> ContentBuildCommanders(ContentRuntimeContext runtime)
        {
            var factions = ContentResolveFactionLocators(runtime);
            var manifest = ContentResolveService(
                runtime.ServerContext, "SongsOfConquest.Common.IWielderManifest");
            ContentRequireExactRuntimeType(
                manifest,
                "SongsOfConquest.Common.WielderManifest",
                "IWielderManifest service");
            var addonManager = ContentResolveService(
                runtime.ServerContext, "SongsOfConquest.Addons.IAddonManager");
            var all = Invoke(manifest, "GetAllWielders", false);
            var entries = ProbeEnumerate(all).ToArray();
            var declaredCount = ContentRequiredNonnegativeInt(
                GetMember(manifest, "Count"), "IWielderManifest.Count");
            if (entries.Length != declaredCount || entries.Length > ContentMaxDefinitionsPerKind)
                throw new ContentKindException(
                    "binding_roundtrip_mismatch", "IWielderManifest count mismatch.");

            var items = new List<ContentCatalogItem>(entries.Length);
            foreach (var entry in entries)
            {
                var registryKey = ContentEngineSymbol(
                    Convert.ToString(GetMember(entry, "Key"), CultureInfo.InvariantCulture),
                    "IWielderManifest dictionary key");
                var definition = GetMember(entry, "Value")
                    ?? throw new ContentKindException(
                        "missing_definition", "IWielderManifest contained a null definition.");
                var uniqueName = ContentEngineSymbol(
                    Convert.ToString(
                        GetMember(definition, "UniqueName"), CultureInfo.InvariantCulture),
                    "ICommanderDefinition.UniqueName");
                // WielderManifest stores every internal/mod entry under the exact
                // CurrentCulture lowercase of ICommanderDefinition.UniqueName while
                // the case-preserved definition field is the public typed locator.
                // Verify that registry roundtrip; never promote its lowercase key.
                var expectedRegistryKey = uniqueName.ToLower(CultureInfo.CurrentCulture);
                if (!string.Equals(registryKey, expectedRegistryKey, StringComparison.Ordinal))
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "IWielderManifest key does not roundtrip case-preserved UniqueName.");
                if (ContentRequiredBool(
                        GetMember(definition, "IsMod"), "ICommanderDefinition.IsMod"))
                {
                    // ICommanderDefinition exposes IsMod but no unique
                    // modServiceIdentifier.  A display/mod name is not provenance.
                    throw new ContentKindException(
                        "provenance_unknown",
                        "A mod commander has no authoritative modServiceIdentifier binding.");
                }

                var factionIndex = ContentRequiredNonnegativeInt(
                    GetMember(definition, "FactionIndex"),
                    "ICommanderDefinition.FactionIndex");
                if (!factions.TryGetValue(factionIndex, out var faction))
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "Commander faction does not bind an exact faction_ref.");
                var localName = faction.Symbol + "/" + uniqueName;
                var semanticKey = ContentSemanticKey(
                    ContentOfficialNamespace, "commander", localName);
                var factionKey = ContentSemanticKey(
                    ContentOfficialNamespace, "faction", faction.Symbol);
                var properties = ContentProperties(
                    ContentProperty(
                        "gameplay.purchasable_by_ai",
                        "boolean",
                        ContentRequiredBool(
                            GetMember(definition, "IsPurchasableByAis"),
                            "ICommanderDefinition.IsPurchasableByAis")),
                    ContentProperty(
                        "gameplay.purchasable_by_players",
                        "boolean",
                        ContentRequiredBool(
                            GetMember(definition, "IsPurchasableByPlayers"),
                            "ICommanderDefinition.IsPurchasableByPlayers")),
                    ContentProperty(
                        "gameplay.selectable_in_level_editor",
                        "boolean",
                        ContentRequiredBool(
                            GetMember(definition, "SelectableInTheLevelEditor"),
                            "ICommanderDefinition.SelectableInTheLevelEditor")),
                    ContentProperty(
                        "gameplay.show_in_codex",
                        "boolean",
                        ContentRequiredBool(
                            GetMember(definition, "ShowInCodex"),
                            "ICommanderDefinition.ShowInCodex")));
                var relationships = ContentRelationships(
                    ContentRelationship("belongs_to_faction", factionKey));
                var semanticDefinition = ContentDefinition(
                    semanticKey,
                    ContentLocalizationKey(
                        GetMember(definition, "NameKey"),
                        "ICommanderDefinition.NameKey"),
                    ContentLocalizationKey(
                        GetMember(definition, "DescriptionKey"),
                        "ICommanderDefinition.DescriptionKey"),
                    properties,
                    relationships);
                items.Add(new ContentCatalogItem
                {
                    SemanticKey = semanticKey,
                    Locator = new JObject
                    {
                        ["type"] = "commander_definition",
                        ["faction"] = faction.Locator.DeepClone(),
                        ["unique_name"] = uniqueName
                    },
                    Provenance = ContentOfficialProvenance(),
                    Availability = ContentDefinitionAvailability(
                        runtime,
                        definition,
                        addonManager,
                        authoritativeStatus: null,
                        gameConfigAvailable: true,
                        evaluateCampaignAvailability: true),
                    Definition = semanticDefinition
                });
            }
            return items;
        }

        private sealed class ContentFactionBinding
        {
            public string Symbol;
            public JObject Locator;
        }

        private Dictionary<int, ContentFactionBinding> ContentResolveFactionLocators(
            ContentRuntimeContext runtime)
        {
            var items = ContentBuildFactions(runtime);
            var result = new Dictionary<int, ContentFactionBinding>();
            foreach (var item in items)
            {
                var index = item.Locator["faction_index"].Value<int>();
                result.Add(index, new ContentFactionBinding
                {
                    Symbol = item.Locator["faction_symbol"].Value<string>(),
                    Locator = (JObject)item.Locator.DeepClone()
                });
            }
            return result;
        }

        private static JObject ContentFactionLocator(int index, int id, string symbol)
        {
            return new JObject
            {
                ["type"] = "faction_ref",
                ["faction_index"] = index,
                ["faction_id"] = id,
                ["faction_symbol"] = symbol
            };
        }

        private static object[] ContentIncludedProfiles(ContentRuntimeContext runtime)
        {
            if (runtime.IncludedContentProfiles != null)
                return runtime.IncludedContentProfiles;
            var included = ProbeEnumerate(ContentInvokeUniqueExtension(
                    "GetAllIncludedTypes", runtime.SelectedContentProfile))
                .Where(item => item != null)
                .ToArray();
            if (included.Length == 0 || included.Length > 64 ||
                included.Distinct().Count() != included.Length)
            {
                throw new ContentKindException(
                    "binding_roundtrip_mismatch",
                    "Selected ContentProfile inclusion closure is empty, duplicate, or oversized.");
            }
            runtime.IncludedContentProfiles = included;
            return included;
        }

        private JObject ContentDefinitionAvailability(
            ContentRuntimeContext runtime,
            object definition,
            object addonManager,
            object authoritativeStatus,
            bool gameConfigAvailable,
            bool evaluateCampaignAvailability)
        {
            var requiredProfile = GetMember(definition, "ContentProfile");
            var contentProfileAvailable = ContentIncludedProfiles(runtime)
                .Any(profile => Equals(profile, requiredProfile));
            var addonProfile = GetMember(definition, "AddonProfile");
            return ContentAvailabilityFromParts(
                contentProfileAvailable,
                addonProfile,
                addonManager,
                evaluateCampaignAvailability,
                authoritativeStatus,
                gameConfigAvailable,
                Convert.ToString(requiredProfile, CultureInfo.InvariantCulture));
        }

        private JObject ContentBlueprintAvailability(
            ContentRuntimeContext runtime,
            object blueprint,
            object addonManager,
            object gameConfig)
        {
            var requiredProfile = GetMember(blueprint, "ContentProfile");
            var contentProfileAvailable = ContentIncludedProfiles(runtime)
                .Any(profile => Equals(profile, requiredProfile));
            // IMapEntityBlueprint exposes GetAvailabilityStatus but its concrete
            // MapEntityBlueprint keeps AddonProfile in this exact serialized field.
            var addonProfile = GetMember(blueprint, "_addonProfile");
            var status = Invoke(
                blueprint,
                "GetAvailabilityStatus",
                gameConfig,
                addonManager,
                runtime.SelectedContentProfile);
            return ContentAvailabilityFromParts(
                contentProfileAvailable,
                addonProfile,
                addonManager,
                evaluateCampaignAvailability: false,
                status,
                gameConfigAvailable: !string.Equals(
                    Convert.ToString(status, CultureInfo.InvariantCulture),
                    "BannedFromGameConfig",
                    StringComparison.Ordinal),
                requiredProfile: Convert.ToString(
                    requiredProfile, CultureInfo.InvariantCulture));
        }

        private JObject ContentAvailabilityFromParts(
            bool contentProfileAvailable,
            object addonProfile,
            object addonManager,
            bool evaluateCampaignAvailability,
            object authoritativeStatus,
            bool gameConfigAvailable,
            string requiredProfile)
        {
            if (addonProfile == null || addonManager == null)
                throw new ContentKindException(
                    "kind_unavailable", "Content availability services are unavailable.");
            var addonAvailable = ContentRequiredBool(
                Invoke(addonProfile, "CanBeUsed", addonManager),
                "AddonProfile.CanBeUsed");
            var requiresOwnership = ContentRequiredBool(
                GetMember(addonProfile, "RequiresOwnership"),
                "AddonProfile.RequiresOwnership");
            var preventsUseInOlderCampaigns = evaluateCampaignAvailability &&
                ContentRequiredBool(
                    GetMember(addonProfile, "PreventUseInOlderCampaigns"),
                    "AddonProfile.PreventUseInOlderCampaigns");
            var requiredAddons = new JArray();
            object includedAddon = null;
            if (requiresOwnership || preventsUseInOlderCampaigns)
            {
                includedAddon = GetMember(addonProfile, "IncludedInAddon");
                if (includedAddon == null || !includedAddon.GetType().IsEnum ||
                    !Enum.IsDefined(includedAddon.GetType(), includedAddon))
                {
                    throw new ContentKindException(
                        "kind_unavailable", "Required add-on identity is not an enum member.");
                }
                requiredAddons.Add(ContentIdentityText(
                    Enum.GetName(includedAddon.GetType(), includedAddon),
                    "required add-on",
                    256));
            }
            else if (!addonAvailable)
            {
                throw new ContentKindException(
                    "kind_unavailable", "AddonProfile availability is internally inconsistent.");
            }

            var campaignAvailable = !preventsUseInOlderCampaigns || ContentRequiredBool(
                Invoke(addonManager, "AllowedInCurrentCampaign", includedAddon),
                "IAddonManager.AllowedInCurrentCampaign");

            if (authoritativeStatus != null)
            {
                var status = Convert.ToString(
                    authoritativeStatus, CultureInfo.InvariantCulture);
                var expected = contentProfileAvailable && addonAvailable && gameConfigAvailable
                    ? "Available"
                    : !contentProfileAvailable
                        ? "NotInContentProfile"
                        : !gameConfigAvailable
                            ? "BannedFromGameConfig"
                            : "DoesNotOwnRequiredAddon";
                if (!string.Equals(status, expected, StringComparison.Ordinal))
                {
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "Authoritative availability status disagrees with its dimensions.");
                }
            }

            var available = contentProfileAvailable && addonAvailable &&
                            campaignAvailable && gameConfigAvailable;
            return new JObject
            {
                ["available"] = available,
                ["content_profile_available"] = contentProfileAvailable,
                ["addon_available"] = addonAvailable,
                ["campaign_available"] = campaignAvailable,
                ["game_config_available"] = gameConfigAvailable,
                ["battle_fixture_usable"] = JValue.CreateNull(),
                ["required_content_profile"] = ContentIdentityText(
                    requiredProfile, "required content profile", 256),
                ["required_addons"] = requiredAddons
            };
        }

        private static JObject ContentAlwaysAvailable()
        {
            return new JObject
            {
                ["available"] = true,
                ["content_profile_available"] = true,
                ["addon_available"] = true,
                ["campaign_available"] = true,
                ["game_config_available"] = true,
                ["battle_fixture_usable"] = JValue.CreateNull(),
                ["required_content_profile"] = JValue.CreateNull(),
                ["required_addons"] = new JArray()
            };
        }

        private static JObject ContentOfficialProvenance()
        {
            return new JObject
            {
                ["origin"] = "official",
                ["namespace"] = ContentOfficialNamespace,
                ["mod_service_identifier"] = JValue.CreateNull()
            };
        }

        private static JObject ContentLocalEditorProvenance()
        {
            return new JObject
            {
                ["origin"] = "local_editor",
                ["namespace"] = ContentLocalEditorNamespace,
                ["mod_service_identifier"] = JValue.CreateNull()
            };
        }

        private List<ContentCatalogItem> ContentBuildSpells(ContentRuntimeContext runtime)
        {
            var enumType = ContentRequireEnumType("SongsOfConquest.SpellTypes");
            var manifest = ContentResolveService(
                runtime.ServerContext, "SongsOfConquest.Common.Spells.ISpellManifest");
            ContentRequireExactRuntimeType(
                manifest,
                "SongsOfConquest.Common.Spells.SpellManifest",
                "ISpellManifest service");
            var definitions = ProbeEnumerate(Invoke(manifest, "GetAll"))
                .Where(item => item != null)
                .ToArray();
            return ContentBuildEnumCatalog(
                "spell",
                enumType,
                definitions,
                definition => ContentRequiredUShort(
                    GetMember(definition, "Id"), "ISpellDefinition.Id"),
                (definition, semanticKey) =>
                {
                    var tiers = ProbeEnumerate(GetMember(definition, "Tiers")).ToArray();
                    if (tiers.Length == 0 || tiers.Length > 1024)
                        throw new ContentKindException(
                            "semantic_coverage_incomplete", "Spell tier list is invalid.");
                    return ContentDefinition(
                        semanticKey,
                        ContentLocalizationKey(
                            GetMember(definition, "NameKey"), "ISpellDefinition.NameKey"),
                        ContentLocalizationKey(
                            GetMember(definition, "DescriptionKey"),
                            "ISpellDefinition.DescriptionKey"),
                        ContentProperties(
                            ContentProperty(
                                "spell.converted_cost",
                                "integer",
                                ContentRequiredInt(
                                    GetMember(definition, "ConvertedCost"),
                                    "ISpellDefinition.ConvertedCost")),
                            ContentProperty(
                                "spell.lowest_tier",
                                "integer",
                                ContentRequiredInt(
                                    GetMember(definition, "LowestAvailableTier"),
                                    "ISpellDefinition.LowestAvailableTier")),
                            ContentProperty("spell.tier_count", "integer", tiers.Length)),
                        new JArray());
                },
                allowedMissingSentinels: Array.Empty<string>());
        }

        private List<ContentCatalogItem> ContentBuildTroopAbilities(
            ContentRuntimeContext runtime)
        {
            var enumType = ContentRequireEnumType("SongsOfConquest.TroopAbilityType");
            var manifest = ContentResolveService(
                runtime.ServerContext, "SongsOfConquest.Common.ITroopAbilityManifest");
            ContentRequireExactRuntimeType(
                manifest,
                "SongsOfConquest.Common.TroopAbilityManifest",
                "ITroopAbilityManifest service");
            var rawObjects = GetMember(manifest, "_objects");
            var definitions = ProbeEnumerate(rawObjects).Where(item => item != null).ToArray();
            return ContentBuildEnumCatalog(
                "troop_ability",
                enumType,
                definitions,
                definition => ContentRequiredUShort(
                    GetMember(definition, "Id"), "ITroopAbilityDefinition.Id"),
                (definition, semanticKey) => ContentDefinition(
                    semanticKey,
                    ContentLocalizationKey(
                        GetMember(definition, "NameKey"),
                        "ITroopAbilityDefinition.NameKey"),
                    ContentLocalizationKey(
                        GetMember(definition, "DescriptionKey"),
                        "ITroopAbilityDefinition.DescriptionKey"),
                    ContentProperties(
                        ContentProperty(
                            "ability.can_be_aborted",
                            "boolean",
                            ContentRequiredBool(
                                GetMember(definition, "CanBeAborted"),
                                "ITroopAbilityDefinition.CanBeAborted")),
                        ContentProperty(
                            "ability.ends_turn",
                            "boolean",
                            ContentRequiredBool(
                                GetMember(definition, "EndsTurn"),
                                "ITroopAbilityDefinition.EndsTurn")),
                        ContentProperty(
                            "ability.movement_cost",
                            "integer",
                            ContentRequiredInt(
                                GetMember(definition, "MovementCost"),
                                "ITroopAbilityDefinition.MovementCost")),
                        ContentProperty(
                            "ability.triggers_reload",
                            "boolean",
                            ContentRequiredBool(
                                GetMember(definition, "TriggersReload"),
                                "ITroopAbilityDefinition.TriggersReload"))),
                    new JArray()),
                // TroopAbilityType.None is the command/state sentinel for no ability;
                // it is not a TroopAbilityDefinition and must not fabricate one.
                allowedMissingSentinels: new[] { "None" });
        }

        private List<ContentCatalogItem> ContentBuildBattleMapEntities(
            ContentRuntimeContext runtime)
        {
            var enumType = ContentRequireEnumType("SongsOfConquest.BattleMapEntities");
            var retriever = ContentResolveService(
                runtime.ServerContext,
                "SongsOfConquest.Common.Details.IMapEntityManifestRetriever");
            ContentRequireExactRuntimeType(
                retriever,
                "SongsOfConquest.Common.Details.MapEntityManifestRetriever",
                "IMapEntityManifestRetriever service");
            var settings = GetMember(retriever, "_settings");
            var manifest = GetMember(settings, "BattleManifest")
                ?? throw new ContentKindException(
                    "manifest_unavailable", "Battle IMapEntityManifest is unavailable.");
            ContentRequireExactRuntimeType(
                manifest,
                "SongsOfConquest.Common.Entities.MapEntityManifest",
                "MapEntityManifestRetriever.Settings.BattleManifest");
            var definitions = ProbeEnumerate(Invoke(manifest, "GetAllBlueprints"))
                .Where(item => item != null)
                .ToArray();
            var addonManager = ContentResolveService(
                runtime.ServerContext, "SongsOfConquest.Addons.IAddonManager");
            var gameConfig = ContentResolveService(
                runtime.ServerContext, "Lavapotion.GameConfig.IGameConfig");
            return ContentBuildEnumCatalog(
                "battle_map_entity",
                enumType,
                definitions,
                definition => ContentRequiredUShort(
                    GetMember(definition, "Id"), "IMapEntityBlueprint.Id"),
                (definition, semanticKey) => ContentDefinition(
                    semanticKey,
                    ContentLocalizationKey(
                        GetMember(definition, "NameKey"), "IMapEntityBlueprint.NameKey"),
                    ContentLocalizationKey(
                        GetMember(definition, "DescriptionKey"),
                        "IMapEntityBlueprint.DescriptionKey"),
                    ContentProperties(
                        ContentProperty(
                            "map_entity.is_visible_in_game",
                            "boolean",
                            ContentRequiredBool(
                                GetMember(definition, "IsVisibleInGame"),
                                "IMapEntityBlueprint.IsVisibleInGame")),
                        ContentProperty(
                            "map_entity.show_description_in_minimenu",
                            "boolean",
                            ContentRequiredBool(
                                GetMember(definition, "ShowDescriptionInMinimenu"),
                                "IMapEntityBlueprint.ShowDescriptionInMinimenu"))),
                    new JArray()),
                allowedMissingSentinels: Array.Empty<string>(),
                availabilityFactory: definition => ContentBlueprintAvailability(
                    runtime, definition, addonManager, gameConfig));
        }

        private List<ContentCatalogItem> ContentBuildEnumCatalog(
            string kind,
            Type enumType,
            object[] definitions,
            Func<object, int> idSelector,
            Func<object, string, JObject> definitionFactory,
            string[] allowedMissingSentinels,
            Func<object, JObject> availabilityFactory = null)
        {
            if (definitions.Length > ContentMaxDefinitionsPerKind)
                throw new ContentKindException(
                    "manifest_unavailable", "Enum manifest exceeds the definition bound.");
            var allowedSentinels = new HashSet<string>(
                allowedMissingSentinels ?? Array.Empty<string>(), StringComparer.Ordinal);
            var enumById = new Dictionary<int, object>();
            var symbolById = new Dictionary<int, string>();
            foreach (var enumValue in ContentDistinctEnumValues(enumType))
            {
                var numeric = Convert.ToInt64(enumValue, CultureInfo.InvariantCulture);
                if (numeric < int.MinValue || numeric > int.MaxValue)
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch", "Enum value is outside Int32.");
                var id = (int)numeric;
                var symbol = ContentEngineSymbol(
                    Enum.GetName(enumType, enumValue), enumType.FullName + " symbol");
                if (enumById.ContainsKey(id) || symbolById.Values.Contains(symbol))
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch", "Enum symbols and values are not bijective.");
                enumById.Add(id, enumValue);
                symbolById.Add(id, symbol);
            }

            var seenIds = new HashSet<int>();
            var items = new List<ContentCatalogItem>(definitions.Length);
            foreach (var definition in definitions)
            {
                var id = idSelector(definition);
                if (!seenIds.Add(id))
                    throw new ContentKindException(
                        "duplicate_source_locator", "Manifest contains a duplicate enum ID.");
                if (!enumById.TryGetValue(id, out var enumValue))
                    throw new ContentKindException(
                        "extra_definition", "Manifest definition has no authoritative enum member.");
                var symbol = symbolById[id];
                var roundtrip = Enum.Parse(enumType, symbol, false);
                if (!Equals(roundtrip, enumValue))
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch", "Enum symbol/value roundtrip failed.");
                var semanticKey = ContentSemanticKey(
                    ContentOfficialNamespace, kind, symbol);
                items.Add(new ContentCatalogItem
                {
                    SemanticKey = semanticKey,
                    Locator = new JObject
                    {
                        ["type"] = "enum_ref",
                        ["engine_symbol"] = symbol,
                        ["engine_value"] = id
                    },
                    Provenance = ContentOfficialProvenance(),
                    Availability = availabilityFactory == null
                        ? ContentAlwaysAvailable()
                        : availabilityFactory(definition),
                    Definition = definitionFactory(definition, semanticKey)
                });
            }

            foreach (var pair in symbolById)
            {
                if (seenIds.Contains(pair.Key)) continue;
                if (allowedSentinels.Contains(pair.Value)) continue;
                throw new ContentKindException(
                    "missing_definition",
                    enumType.FullName + " member lacks a manifest definition: " + pair.Value);
            }
            return items;
        }

        private static Type ContentRequireEnumType(string fullName)
        {
            var type = FindLoadedType(fullName);
            if (type == null || !type.IsEnum)
                throw new ContentKindException(
                    "backend_unavailable", "Loaded enum type unavailable: " + fullName, false);
            return type;
        }

        private static object[] ContentDistinctEnumValues(Type enumType)
        {
            var values = GetCachedEnumValues(enumType).Cast<object>().ToArray();
            var numeric = new HashSet<long>();
            var symbols = new HashSet<string>(StringComparer.Ordinal);
            foreach (var value in values)
            {
                var number = Convert.ToInt64(value, CultureInfo.InvariantCulture);
                var symbol = Enum.GetName(enumType, value);
                if (symbol == null || !numeric.Add(number) || !symbols.Add(symbol))
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "Authoritative enum contains aliases or unnamed values: " + enumType.FullName);
            }
            return values;
        }

        private List<ContentCatalogItem> ContentBuildBattleMaps(ContentRuntimeContext runtime)
        {
            var levelType = ContentRequireEnumType(
                "SongsOfConquest.Server.Adventure.Map.Provider.LevelType");
            var extensions = FindLoadedType(
                    "SongsOfConquest.Server.Adventure.Map.Provider.LevelTypeExtensions")
                ?? throw new ContentKindException(
                    "backend_unavailable", "LevelTypeExtensions is unavailable.", false);
            var allBattleTypes = ContentInvokeExactStatic(
                extensions, "GetAllBattleLevelTypes") as IEnumerable;
            if (allBattleTypes == null)
                throw new ContentKindException(
                    "binding_roundtrip_mismatch",
                    "GetAllBattleLevelTypes did not return an enumerable.");
            var battleTypes = allBattleTypes.Cast<object>().ToArray();
            if (battleTypes.Length == 0 || battleTypes.Length > 64)
                throw new ContentKindException(
                    "manifest_unavailable", "Battle LevelType source is empty or oversized.");
            var typeValues = new HashSet<int>();
            var typeSymbols = new HashSet<string>(StringComparer.Ordinal);
            foreach (var typeValue in battleTypes)
            {
                if (typeValue == null || typeValue.GetType() != levelType ||
                    !Enum.IsDefined(levelType, typeValue))
                {
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "GetAllBattleLevelTypes returned a non-LevelType value.");
                }
                var numeric = Convert.ToInt64(typeValue, CultureInfo.InvariantCulture);
                if (numeric < int.MinValue || numeric > int.MaxValue)
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch", "LevelType is outside Int32.");
                var symbol = Enum.GetName(levelType, typeValue);
                if (!typeValues.Add((int)numeric) || !typeSymbols.Add(symbol))
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch", "Battle LevelType values are not bijective.");
            }

            var internalSerializer = ContentResolveService(
                runtime.ServerContext,
                "SongsOfConquest.Server.Adventure.Map.Provider.IInternalLevelSerializer");
            ContentRequireExactRuntimeType(
                internalSerializer,
                "SongsOfConquest.Server.Adventure.Map.Provider.InternalLevelSerializer",
                "IInternalLevelSerializer service");
            var localSerializer = ContentResolveService(
                runtime.ServerContext,
                "SongsOfConquest.Server.Adventure.Map.Provider.ILocalLevelSerializer");
            ContentRequireExactRuntimeType(
                localSerializer,
                "SongsOfConquest.Server.Adventure.Map.Provider.LocalLevelSerializer",
                "ILocalLevelSerializer service");
            var addonManager = ContentResolveService(
                runtime.ServerContext, "SongsOfConquest.Addons.IAddonManager");
            var items = new List<ContentCatalogItem>();
            foreach (var battleType in battleTypes)
            {
                var symbol = ContentEngineSymbol(
                    Enum.GetName(levelType, battleType), "LevelType symbol");
                var numeric = Convert.ToInt32(battleType, CultureInfo.InvariantCulture);
                ContentAppendInternalMaps(
                    items,
                    runtime,
                    internalSerializer,
                    addonManager,
                    battleType,
                    symbol,
                    numeric);
                ContentAppendLocalMaps(
                    items,
                    localSerializer,
                    battleType,
                    symbol,
                    numeric);
                if (items.Count > ContentMaxDefinitionsPerKind)
                    throw new ContentKindException(
                        "manifest_unavailable", "Battle map source exceeds the per-kind bound.");
            }
            return items;
        }

        private void ContentAppendInternalMaps(
            List<ContentCatalogItem> items,
            ContentRuntimeContext runtime,
            object serializer,
            object addonManager,
            object levelType,
            string levelTypeSymbol,
            int levelTypeValue)
        {
            // skipAddonCheck=true preserves unavailable-but-installed add-on maps so
            // availability is metadata instead of silently changing content identity.
            var definitions = ProbeEnumerate(Invoke(
                serializer,
                "GetAll",
                levelType,
                runtime.SelectedContentProfile,
                true)).ToArray();
            if (definitions.Length > ContentMaxDefinitionsPerKind)
                throw new ContentKindException(
                    "manifest_unavailable", "Internal map listing exceeds the bound.");
            foreach (var sourceDefinition in definitions)
            {
                var relativePath = ContentRelativePath(
                    Convert.ToString(
                        GetMember(sourceDefinition, "Path"), CultureInfo.InvariantCulture),
                    "InternalLevelDefinition.Path");
                var pathTuple = Invoke(
                    serializer, "GetInternalEditorSavePath", levelType, relativePath);
                var resourcePath = Convert.ToString(
                    GetMember(pathTuple, "Item1"), CultureInfo.InvariantCulture);
                if (string.IsNullOrWhiteSpace(resourcePath))
                    throw new ContentKindException(
                        "manifest_unavailable", "Internal map resource path is unavailable.");
                var asset = LoadFixtureInternalTextAsset(serializer, resourcePath);
                byte[] rawBytes;
                try { rawBytes = asset == null ? null : asset.bytes; }
                catch
                {
                    throw new ContentKindException(
                        "manifest_unavailable", "Internal map raw bytes are unavailable.");
                }
                ContentRequireRawMapBytes(rawBytes);
                // The digest is intentionally computed before any compatibility or
                // deserialization call.  The parsed map below consumes this same array.
                var rawContentSha256 = Sha256(rawBytes);
                var map = LoadFixtureMapFromCapturedBytes(
                    serializer,
                    rawBytes,
                    relativePath,
                    allowUncompressedJson: false);
                var metadata = GetMember(map, "Metadata");

                var exclusive = ContentRequiredBool(
                    GetMember(sourceDefinition, "IsExclusiveToAddon"),
                    "InternalLevelDefinition.IsExclusiveToAddon");
                var requiredAddons = new JArray();
                var addonAvailable = true;
                if (exclusive)
                {
                    var addon = GetMember(sourceDefinition, "ExclusiveAddon");
                    if (addon == null || !addon.GetType().IsEnum ||
                        !Enum.IsDefined(addon.GetType(), addon))
                    {
                        throw new ContentKindException(
                            "kind_unavailable", "Internal map add-on identity is unavailable.");
                    }
                    requiredAddons.Add(ContentIdentityText(
                        Enum.GetName(addon.GetType(), addon), "map required add-on", 256));
                    addonAvailable = ContentRequiredBool(
                        Invoke(addonManager, "OwnsAddons", addon),
                        "IAddonManager.OwnsAddons");
                }
                var availability = ContentMapAvailability(
                    addonAvailable, requiredAddons, battleFixtureUsable: null);
                ContentAppendMapItem(
                    items,
                    "internal",
                    ContentOfficialNamespace,
                    ContentOfficialProvenance(),
                    levelTypeSymbol,
                    levelTypeValue,
                    relativePath,
                    rawContentSha256,
                    metadata,
                    availability);
            }
        }

        private void ContentAppendLocalMaps(
            List<ContentCatalogItem> items,
            object serializer,
            object levelType,
            string levelTypeSymbol,
            int levelTypeValue)
        {
            var fileSystemPathType = FindLoadedType("Bitwave.Platform.FileSystemPath")
                ?? throw new ContentKindException(
                    "backend_unavailable", "FileSystemPath is unavailable.", false);
            var listType = typeof(List<>).MakeGenericType(fileSystemPathType);
            var listed = Activator.CreateInstance(listType) as IList
                ?? throw new ContentKindException(
                    "backend_unavailable", "Could not allocate local map listing.", false);
            var listTask = Invoke(
                serializer, "List", levelType, listed, default(CancellationToken));
            AwaitTaskLike(listTask);
            if (listed.Count > ContentMaxDefinitionsPerKind)
                throw new ContentKindException(
                    "manifest_unavailable", "Local map listing exceeds the bound.");

            var fileSystemManager = GetMember(serializer, "_fileSystemManager");
            var localManagerType = FindLoadedType("Bitwave.Platform.LocalFileSystemManager")
                ?? throw new ContentKindException(
                    "backend_unavailable", "LocalFileSystemManager is unavailable.", false);
            if (fileSystemManager == null || !localManagerType.IsInstanceOfType(fileSystemManager))
                throw new ContentKindException(
                    "backend_unavailable",
                    "Local level provider is not backed by LocalFileSystemManager.",
                    false);

            var prefix = "Levels/" + levelTypeSymbol + "/";
            foreach (var path in listed)
            {
                if (path == null || !fileSystemPathType.IsInstanceOfType(path))
                    throw new ContentKindException(
                        "manifest_unavailable", "Local map listing contained an invalid path.");
                var logicalPath = Convert.ToString(
                    GetMember(path, "Path"), CultureInfo.InvariantCulture);
                if (string.IsNullOrWhiteSpace(logicalPath) ||
                    !logicalPath.StartsWith(prefix, StringComparison.Ordinal))
                {
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "Local map path escaped its exact provider level root.");
                }
                var relativePath = ContentRelativePath(
                    logicalPath.Substring(prefix.Length), "FileSystemPath.Path");
                if (!relativePath.EndsWith(".bytes", StringComparison.Ordinal))
                    throw new ContentKindException(
                        "binding_roundtrip_mismatch",
                        "Local map provider returned a non-.bytes source path.");

                var resolveTask = Invoke(
                    fileSystemManager, "ResolvePath", path, default(CancellationToken));
                var resolvedPath = Convert.ToString(
                    AwaitTaskLike(resolveTask), CultureInfo.InvariantCulture);
                if (string.IsNullOrWhiteSpace(resolvedPath) || !File.Exists(resolvedPath))
                    throw new ContentKindException(
                        "manifest_unavailable", "Local map file is unavailable.");
                var rawBytes = ContentReadStableLocalMapBytes(resolvedPath);
                ContentRequireRawMapBytes(rawBytes);
                // Hash the exact provider bytes before compatibility conversion.
                var rawContentSha256 = Sha256(rawBytes);
                var map = LoadFixtureMapFromCapturedBytes(
                    serializer,
                    rawBytes,
                    relativePath,
                    allowUncompressedJson: true);
                var metadata = GetMember(map, "Metadata");
                ContentAppendMapItem(
                    items,
                    "local_editor",
                    ContentLocalEditorNamespace,
                    ContentLocalEditorProvenance(),
                    levelTypeSymbol,
                    levelTypeValue,
                    relativePath,
                    rawContentSha256,
                    metadata,
                    ContentMapAvailability(
                        addonAvailable: true,
                        requiredAddons: new JArray(),
                        battleFixtureUsable: null));
            }
        }

        private static byte[] ContentReadStableLocalMapBytes(string resolvedPath)
        {
            try
            {
                var before = ContentCaptureLocalMapFileIdentity(resolvedPath);
                if (before.Length <= 0 || before.Length > ContentMaxMapRawBytes)
                    throw new ContentKindException(
                        "manifest_unavailable", "Local map raw payload exceeds the bound.");

                var rawBytes = new byte[checked((int)before.Length)];
                using (var stream = new FileStream(
                           before.FullPath,
                           FileMode.Open,
                           FileAccess.Read,
                           FileShare.Read,
                           81920,
                           FileOptions.SequentialScan))
                {
                    if (stream.Length != before.Length)
                        throw new ContentKindException(
                            "manifest_unavailable",
                            "Local map file changed before its bytes were read.");
                    var offset = 0;
                    while (offset < rawBytes.Length)
                    {
                        var read = stream.Read(rawBytes, offset, rawBytes.Length - offset);
                        if (read <= 0)
                            throw new ContentKindException(
                                "manifest_unavailable",
                                "Local map file ended before its declared length.");
                        offset += read;
                    }
                    if (stream.ReadByte() != -1 || stream.Length != before.Length)
                        throw new ContentKindException(
                            "manifest_unavailable",
                            "Local map file changed while its bytes were read.");
                }

                var after = ContentCaptureLocalMapFileIdentity(before.FullPath);
                if (!ContentSameLocalMapFileIdentity(before, after) ||
                    rawBytes.LongLength != before.Length)
                {
                    throw new ContentKindException(
                        "manifest_unavailable",
                        "Local map file identity, length, or mtime changed while reading.");
                }
                return rawBytes;
            }
            catch (ContentKindException)
            {
                throw;
            }
            catch (Exception ex)
            {
                throw new ContentKindException(
                    "manifest_unavailable",
                    "Local map raw bytes could not be captured stably: " + ex.Message);
            }
        }

        private static ContentLocalMapFileIdentity ContentCaptureLocalMapFileIdentity(
            string path)
        {
            if (string.IsNullOrWhiteSpace(path))
                throw new ContentKindException(
                    "manifest_unavailable", "Local map file path is unavailable.");
            var canonicalPath = Path.GetFullPath(path);
            ContentRequireNoReparsePath(canonicalPath);
            var info = new FileInfo(canonicalPath);
            info.Refresh();
            if (!info.Exists ||
                (info.Attributes & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0)
            {
                throw new ContentKindException(
                    "manifest_unavailable",
                    "Local map path is not a regular non-reparse file.");
            }
            return new ContentLocalMapFileIdentity
            {
                FullPath = canonicalPath,
                Length = info.Length,
                CreationTimeUtcTicks = info.CreationTimeUtc.Ticks,
                LastWriteTimeUtcTicks = info.LastWriteTimeUtc.Ticks,
                Attributes = info.Attributes
            };
        }

        private static bool ContentSameLocalMapFileIdentity(
            ContentLocalMapFileIdentity left,
            ContentLocalMapFileIdentity right)
        {
            return left != null && right != null &&
                   string.Equals(left.FullPath, right.FullPath, StringComparison.Ordinal) &&
                   left.Length == right.Length &&
                   left.CreationTimeUtcTicks == right.CreationTimeUtcTicks &&
                   left.LastWriteTimeUtcTicks == right.LastWriteTimeUtcTicks &&
                   left.Attributes == right.Attributes;
        }

        private static void ContentRequireNoReparsePath(string path)
        {
            var current = Path.GetFullPath(path);
            while (true)
            {
                var attributes = File.GetAttributes(current);
                if ((attributes & FileAttributes.ReparsePoint) != 0)
                    throw new ContentKindException(
                        "manifest_unavailable",
                        "Local map path contains a symlink or reparse point.");
                var parent = Path.GetDirectoryName(current);
                if (string.IsNullOrWhiteSpace(parent) ||
                    string.Equals(parent, current, StringComparison.Ordinal))
                {
                    return;
                }
                current = parent;
            }
        }

        private sealed class ContentLocalMapFileIdentity
        {
            public string FullPath;
            public long Length;
            public long CreationTimeUtcTicks;
            public long LastWriteTimeUtcTicks;
            public FileAttributes Attributes;
        }

        private static void ContentAppendMapItem(
            List<ContentCatalogItem> items,
            string source,
            string contentNamespace,
            JObject provenance,
            string levelTypeSymbol,
            int levelTypeValue,
            string relativePath,
            string rawContentSha256,
            object metadata,
            JObject availability)
        {
            if (metadata == null)
                throw new ContentKindException(
                    "semantic_coverage_incomplete", "Battle map metadata is unavailable.");
            var size = GetMember(metadata, "Size");
            var width = ContentRequiredPositiveInt(
                GetMember(size, "x"), "MapFormat.Metadata.Size.x");
            var height = ContentRequiredPositiveInt(
                GetMember(size, "y"), "MapFormat.Metadata.Size.y");
            var humanPlayers = ContentRequiredNonnegativeInt(
                GetMember(metadata, "HumanPlayers"), "MapFormat.Metadata.HumanPlayers");
            var aiPlayers = ContentRequiredNonnegativeInt(
                GetMember(metadata, "AIPlayers"), "MapFormat.Metadata.AIPlayers");
            var randomlyGenerated = ContentRequiredBool(
                GetMember(metadata, "IsRandomlyGenerated"),
                "MapFormat.Metadata.IsRandomlyGenerated");
            var semanticKey = ContentSemanticKey(
                contentNamespace,
                "battle_map",
                levelTypeSymbol + "/" + relativePath);
            var locator = new JObject
            {
                ["type"] = "battle_map_ref",
                ["source"] = source,
                ["level_type_symbol"] = levelTypeSymbol,
                ["level_type_value"] = levelTypeValue,
                ["relative_path"] = relativePath,
                ["digest_domain"] = ContentMapDigestDomain,
                ["raw_content_sha256"] = rawContentSha256
            };
            var definition = ContentDefinition(
                semanticKey,
                displayNameKey: null,
                descriptionKey: null,
                ContentProperties(
                    ContentProperty("map.ai_players", "integer", aiPlayers),
                    ContentProperty("map.height", "integer", height),
                    ContentProperty("map.human_players", "integer", humanPlayers),
                    ContentProperty(
                        "map.randomly_generated", "boolean", randomlyGenerated),
                    ContentProperty("map.width", "integer", width)),
                new JArray());
            items.Add(new ContentCatalogItem
            {
                SemanticKey = semanticKey,
                Locator = locator,
                Provenance = provenance,
                Availability = availability,
                Definition = definition
            });
        }

        private static JObject ContentMapAvailability(
            bool addonAvailable,
            JArray requiredAddons,
            bool? battleFixtureUsable)
        {
            if (!addonAvailable && (requiredAddons == null || requiredAddons.Count == 0))
                throw new ContentKindException(
                    "kind_unavailable", "Map add-on unavailability lacks identity evidence.");
            return new JObject
            {
                ["available"] = addonAvailable,
                ["content_profile_available"] = true,
                ["addon_available"] = addonAvailable,
                ["campaign_available"] = true,
                ["game_config_available"] = true,
                ["battle_fixture_usable"] = battleFixtureUsable.HasValue
                    ? new JValue(battleFixtureUsable.Value)
                    : JValue.CreateNull(),
                ["required_content_profile"] = JValue.CreateNull(),
                ["required_addons"] = requiredAddons ?? new JArray()
            };
        }

        private static void ContentRequireRawMapBytes(byte[] rawBytes)
        {
            if (rawBytes == null || rawBytes.Length == 0 ||
                rawBytes.LongLength > ContentMaxMapRawBytes)
            {
                throw new ContentKindException(
                    "manifest_unavailable", "Map raw payload is empty or exceeds the bound.");
            }
        }

        private static JObject ContentDefinition(
            string semanticKey,
            string displayNameKey,
            string descriptionKey,
            JArray properties,
            JArray relationships)
        {
            properties = properties ?? throw new ArgumentNullException(nameof(properties));
            relationships = relationships ?? throw new ArgumentNullException(nameof(relationships));
            if (properties.Count > ContentMaxPropertiesPerDefinition ||
                relationships.Count > ContentMaxRelationshipsPerDefinition)
            {
                throw new ContentKindException(
                    "semantic_coverage_incomplete", "Semantic definition exceeds its bounds.");
            }
            var digestDocument = new JObject
            {
                ["semantic_key"] = semanticKey,
                ["display_name_key"] = displayNameKey == null
                    ? JValue.CreateNull()
                    : new JValue(displayNameKey),
                ["description_key"] = descriptionKey == null
                    ? JValue.CreateNull()
                    : new JValue(descriptionKey),
                ["properties"] = properties.DeepClone(),
                ["relationships"] = relationships.DeepClone()
            };
            var result = (JObject)digestDocument.DeepClone();
            result["definition_sha256"] = ContentCanonicalSha256(digestDocument);
            return result;
        }

        private static JObject ContentProperty(string name, string valueType, object value)
        {
            return new JObject
            {
                ["name"] = name,
                ["value_type"] = valueType,
                ["value"] = value == null ? JValue.CreateNull() : JToken.FromObject(value)
            };
        }

        private static JArray ContentProperties(params JObject[] properties)
        {
            var ordered = (properties ?? Array.Empty<JObject>())
                .OrderBy(item => item["name"].Value<string>(), ContentUtf8Comparer.Instance)
                .ToArray();
            if (ordered.Select(item => item["name"].Value<string>())
                .Distinct(StringComparer.Ordinal).Count() != ordered.Length)
            {
                throw new ContentKindException(
                    "semantic_coverage_incomplete", "Duplicate semantic property name.");
            }
            return new JArray(ordered);
        }

        private static JObject ContentRelationship(string relation, string target)
        {
            return new JObject
            {
                ["relation"] = relation,
                ["target"] = target
            };
        }

        private static JArray ContentRelationships(params JObject[] relationships)
        {
            var ordered = (relationships ?? Array.Empty<JObject>())
                .OrderBy(
                    item => item["relation"].Value<string>(), ContentUtf8Comparer.Instance)
                .ThenBy(item => item["target"].Value<string>(), ContentUtf8Comparer.Instance)
                .ToArray();
            var identities = ordered.Select(item =>
                    item["relation"].Value<string>() + "\0" + item["target"].Value<string>())
                .ToArray();
            if (identities.Distinct(StringComparer.Ordinal).Count() != identities.Length)
                throw new ContentKindException(
                    "semantic_coverage_incomplete", "Duplicate semantic relationship.");
            return new JArray(ordered);
        }

        private static string ContentSourceType(string kind)
        {
            return kind == "battle_map_entity" || kind == "spell" ||
                   kind == "troop_ability"
                ? "enum"
                : "registry";
        }

        private static void ContentRequireExactRuntimeType(
            object value,
            string fullName,
            string path)
        {
            var expected = FindLoadedType(fullName);
            if (expected == null || value == null || value.GetType() != expected)
            {
                throw new ContentKindException(
                    "backend_unavailable",
                    path + " is not the qualified exact runtime type " + fullName + ".",
                    false);
            }
        }

        private static object ContentResolveService(object context, string typeName)
        {
            try { return ResolveContextService(context, typeName); }
            catch (Exception ex)
            {
                throw new ContentKindException(
                    "backend_unavailable",
                    "Authoritative runtime service is unavailable: " + typeName + ". " +
                    Unwrap(ex).Message,
                    false);
            }
        }

        private static object ContentInvokeExactStatic(
            Type declaringType,
            string methodName,
            params object[] arguments)
        {
            arguments = arguments ?? Array.Empty<object>();
            var candidates = declaringType
                .GetMethods(BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic)
                .Where(method => method.Name == methodName &&
                                 method.GetParameters().Length == arguments.Length)
                .Where(method => ContentParametersAccept(method.GetParameters(), arguments))
                .ToArray();
            if (candidates.Length != 1)
                throw new ContentKindException(
                    "backend_unavailable",
                    "Expected one exact static binding: " + declaringType.FullName + "." + methodName,
                    false);
            try { return candidates[0].Invoke(null, arguments); }
            catch (Exception ex)
            {
                throw new ContentKindException(
                    "binding_roundtrip_mismatch",
                    "Static runtime binding failed: " + Unwrap(ex).Message);
            }
        }

        private static bool ContentParametersAccept(ParameterInfo[] parameters, object[] values)
        {
            for (var index = 0; index < parameters.Length; index++)
            {
                if (values[index] == null)
                {
                    if (parameters[index].ParameterType.IsValueType &&
                        Nullable.GetUnderlyingType(parameters[index].ParameterType) == null)
                        return false;
                    continue;
                }
                if (!parameters[index].ParameterType.IsInstanceOfType(values[index]))
                    return false;
            }
            return true;
        }

        private static object ContentInvokeUniqueExtension(string methodName, object argument)
        {
            if (argument == null)
                throw new ContentKindException(
                    "backend_unavailable", "Extension argument is unavailable.", false);
            var matches = new List<MethodInfo>();
            foreach (var assembly in AppDomain.CurrentDomain.GetAssemblies())
            {
                Type[] types;
                try { types = assembly.GetTypes(); }
                catch (ReflectionTypeLoadException ex)
                {
                    types = ex.Types.Where(type => type != null).ToArray();
                }
                catch { continue; }
                foreach (var type in types)
                {
                    MethodInfo[] methods;
                    try
                    {
                        methods = type.GetMethods(
                            BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic);
                    }
                    catch { continue; }
                    foreach (var method in methods)
                    {
                        if (method.Name != methodName || method.GetParameters().Length != 1 ||
                            !method.IsDefined(typeof(ExtensionAttribute), false))
                            continue;
                        if (method.GetParameters()[0].ParameterType.IsInstanceOfType(argument))
                            matches.Add(method);
                    }
                }
            }
            if (matches.Count != 1)
                throw new ContentKindException(
                    "backend_unavailable",
                    "Expected one authoritative extension binding: " + methodName,
                    false);
            try { return matches[0].Invoke(null, new[] { argument }); }
            catch (Exception ex)
            {
                throw new ContentKindException(
                    "binding_roundtrip_mismatch",
                    "Runtime extension failed: " + Unwrap(ex).Message);
            }
        }

        private static string[] ContentValidateProbeRequest(JObject parameters)
        {
            ContentExactKeys(parameters, "schema", "kinds");
            ContentRequireSchema(parameters["schema"], ContentProbeRequestSchema);
            if (!(parameters["kinds"] is JArray kinds) || kinds.Count == 0 ||
                kinds.Count > ContentKinds.Length)
                throw new ArgumentException("content probe kinds must be a non-empty bounded array");
            var result = new string[kinds.Count];
            var seen = new HashSet<string>(StringComparer.Ordinal);
            for (var index = 0; index < kinds.Count; index++)
            {
                if (kinds[index]?.Type != JTokenType.String)
                    throw new ArgumentException("content probe kind must be a string");
                var kind = kinds[index].Value<string>();
                if (!ContentKindSet.Contains(kind) || !seen.Add(kind))
                    throw new ArgumentException("content probe kind is unknown or duplicated");
                result[index] = kind;
            }
            var canonical = result.OrderBy(value => value, ContentUtf8Comparer.Instance).ToArray();
            if (!result.SequenceEqual(canonical, StringComparer.Ordinal))
                throw new ArgumentException("content probe kinds are not canonically ordered");
            return result;
        }

        private static string ContentValidateListRequest(JObject parameters)
        {
            ContentExactKeys(parameters, "schema", "kind");
            ContentRequireSchema(parameters["schema"], ContentListRequestSchema);
            if (parameters["kind"]?.Type != JTokenType.String)
                throw new ArgumentException("content list kind must be a string");
            var kind = parameters["kind"].Value<string>();
            if (!ContentKindSet.Contains(kind))
                throw new ArgumentException("content list kind is unsupported");
            return kind;
        }

        private static ContentSemanticKeyParts ContentValidateDescribeRequest(
            JObject parameters)
        {
            ContentExactKeys(
                parameters, "schema", "semantic_key", "expected_catalog_sha256");
            ContentRequireSchema(parameters["schema"], ContentDescribeRequestSchema);
            if (parameters["semantic_key"]?.Type != JTokenType.String)
                throw new ArgumentException("content describe semantic_key must be a string");
            if (parameters["expected_catalog_sha256"]?.Type != JTokenType.String)
                throw new ArgumentException(
                    "content describe expected_catalog_sha256 must be a string");
            var result = ContentParseSemanticKey(
                parameters["semantic_key"].Value<string>());
            result.ExpectedCatalogSha256 = ContentSha256Text(
                parameters["expected_catalog_sha256"].Value<string>());
            return result;
        }

        private static void ContentExactKeys(JObject value, params string[] expected)
        {
            if (value == null) throw new ArgumentNullException(nameof(value));
            var expectedSet = new HashSet<string>(expected, StringComparer.Ordinal);
            var actual = value.Properties().Select(property => property.Name).ToArray();
            if (actual.Length != expectedSet.Count || actual.Any(name => !expectedSet.Contains(name)))
                throw new ArgumentException("content request contains unsupported or missing fields");
        }

        private static void ContentRequireSchema(JToken token, string schema)
        {
            if (token?.Type != JTokenType.String ||
                !string.Equals(token.Value<string>(), schema, StringComparison.Ordinal))
                throw new ArgumentException("unsupported content request schema");
        }

        private static string ContentSemanticKey(
            string contentNamespace,
            string kind,
            string localName)
        {
            contentNamespace = ContentSemanticComponent(contentNamespace, "namespace");
            localName = ContentSemanticComponent(localName, "local_name");
            if (!ContentKindSet.Contains(kind))
                throw new ContentKindException(
                    "locator_kind_mismatch", "Semantic key kind is unsupported.");
            var result = ContentSemanticKeyPrefix +
                         ContentEncodeSemanticComponent(contentNamespace) + "/" +
                         kind + "/" + ContentEncodeSemanticComponent(localName);
            if (ContentStrictUtf8.GetByteCount(result) > ContentMaxSemanticKeyWireBytes)
                throw new ContentKindException(
                    "semantic_coverage_incomplete", "Semantic key exceeds its wire bound.");
            return result;
        }

        private static ContentSemanticKeyParts ContentParseSemanticKey(string raw)
        {
            raw = ContentRequiredTrimmedString(
                raw, "semantic_key", ContentMaxSemanticKeyWireBytes,
                ContentMaxSemanticKeyWireBytes);
            if (!raw.StartsWith(ContentSemanticKeyPrefix, StringComparison.Ordinal))
                throw new ArgumentException("semantic key has an unsupported prefix");
            var suffix = raw.Substring(ContentSemanticKeyPrefix.Length);
            var parts = suffix.Split('/');
            if (parts.Length != 3)
                throw new ArgumentException(
                    "semantic key must contain namespace/kind/local-name");
            var contentNamespace = ContentDecodeSemanticComponent(parts[0], "namespace");
            var kind = parts[1];
            if (!ContentKindSet.Contains(kind))
                throw new ArgumentException("semantic key kind is unsupported");
            var localName = ContentDecodeSemanticComponent(parts[2], "local_name");
            var canonical = ContentSemanticKeyPrefix +
                            ContentEncodeSemanticComponent(contentNamespace) + "/" +
                            kind + "/" + ContentEncodeSemanticComponent(localName);
            if (!string.Equals(raw, canonical, StringComparison.Ordinal))
                throw new ArgumentException("semantic key is not canonically encoded");
            return new ContentSemanticKeyParts
            {
                Raw = raw,
                Namespace = contentNamespace,
                Kind = kind,
                LocalName = localName
            };
        }

        private static string ContentEncodeSemanticComponent(string value)
        {
            var bytes = ContentStrictUtf8.GetBytes(value);
            var builder = new StringBuilder(bytes.Length * 3);
            foreach (var item in bytes)
            {
                var unreserved = (item >= (byte)'A' && item <= (byte)'Z') ||
                                 (item >= (byte)'a' && item <= (byte)'z') ||
                                 (item >= (byte)'0' && item <= (byte)'9') ||
                                 item == (byte)'-' || item == (byte)'.' ||
                                 item == (byte)'_' || item == (byte)'~';
                if (unreserved) builder.Append((char)item);
                else builder.Append('%').Append(item.ToString("X2", CultureInfo.InvariantCulture));
            }
            return builder.ToString();
        }

        private static string ContentDecodeSemanticComponent(string value, string path)
        {
            if (string.IsNullOrEmpty(value))
                throw new ArgumentException("semantic key " + path + " is empty");
            var bytes = new List<byte>(value.Length);
            for (var index = 0; index < value.Length; index++)
            {
                var character = value[index];
                if (character == '%')
                {
                    if (index + 2 >= value.Length ||
                        !ContentIsUpperHex(value[index + 1]) ||
                        !ContentIsUpperHex(value[index + 2]))
                    {
                        throw new ArgumentException(
                            "semantic key contains malformed or lowercase percent escape");
                    }
                    bytes.Add((byte)((ContentHexValue(value[index + 1]) << 4) |
                                     ContentHexValue(value[index + 2])));
                    index += 2;
                }
                else
                {
                    if (character > 0x7f)
                        throw new ArgumentException(
                            "semantic key encoded component contains raw non-ASCII data");
                    bytes.Add((byte)character);
                }
            }
            string decoded;
            try { decoded = ContentStrictUtf8.GetString(bytes.ToArray()); }
            catch (DecoderFallbackException ex)
            {
                throw new ArgumentException("semantic key is not valid UTF-8", ex);
            }
            decoded = ContentSemanticComponent(decoded, path);
            if (!string.Equals(
                    value, ContentEncodeSemanticComponent(decoded), StringComparison.Ordinal))
                throw new ArgumentException("semantic key is not minimally percent-encoded");
            return decoded;
        }

        private static bool ContentIsUpperHex(char value)
        {
            return (value >= '0' && value <= '9') || (value >= 'A' && value <= 'F');
        }

        private static int ContentHexValue(char value)
        {
            return value <= '9' ? value - '0' : value - 'A' + 10;
        }

        private static string ContentSemanticComponent(string value, string path)
        {
            value = ContentRequiredTrimmedString(value, path, 512, null);
            if (value == "." || value == ".." || !value.IsNormalized(NormalizationForm.FormC) ||
                ContentHasForbiddenUnicodeCategory(value))
            {
                throw new ArgumentException(path + " is not a canonical semantic component");
            }
            return value;
        }

        private static string ContentRelativePath(string value, string path)
        {
            value = ContentRequiredTrimmedString(value, path, 2048, 4096);
            if (!value.IsNormalized(NormalizationForm.FormC) ||
                ContentHasForbiddenUnicodeCategory(value) || value.Contains("\\") ||
                value.StartsWith("/", StringComparison.Ordinal) ||
                value.EndsWith("/", StringComparison.Ordinal))
            {
                throw new ContentKindException(
                    "binding_roundtrip_mismatch", path + " is not a canonical relative path.");
            }
            var parts = value.Split('/');
            if (parts.Any(part => part.Length == 0 || part == "." || part == ".."))
                throw new ContentKindException(
                    "binding_roundtrip_mismatch", path + " contains an invalid path segment.");
            return value;
        }

        private static string ContentEngineSymbol(string value, string path)
        {
            value = ContentRequiredTrimmedString(value, path, 512, null);
            if (!value.IsNormalized(NormalizationForm.FormC) ||
                ContentHasForbiddenUnicodeCategory(value))
                throw new ContentKindException(
                    "binding_roundtrip_mismatch", path + " is not canonical.");
            return value;
        }

        private static string ContentLocalizationKey(object value, string path)
        {
            var text = ContentRequiredTrimmedString(
                Convert.ToString(value, CultureInfo.InvariantCulture), path, 512, null);
            if (!text.IsNormalized(NormalizationForm.FormC) ||
                ContentHasForbiddenUnicodeCategory(text))
            {
                throw new ContentKindException(
                    "semantic_coverage_incomplete", path + " is not canonical.");
            }
            return text;
        }

        private static string ContentIdentityText(string value, string path, int maxLength)
        {
            var text = ContentRequiredTrimmedString(value, path, maxLength, null);
            if (!text.IsNormalized(NormalizationForm.FormC) ||
                ContentHasForbiddenUnicodeCategory(text))
                throw new ArgumentException(path + " is not canonical identity text");
            return text;
        }

        private static string ContentRequiredTrimmedString(
            string value,
            string path,
            int maxCodePoints,
            int? maxUtf8Bytes)
        {
            if (string.IsNullOrEmpty(value) ||
                !string.Equals(value, value.Trim(), StringComparison.Ordinal) ||
                ContentCodePointCount(value) > maxCodePoints)
                throw new ArgumentException(path + " must be a non-empty bounded trimmed string");
            try
            {
                var bytes = ContentStrictUtf8.GetByteCount(value);
                if (maxUtf8Bytes.HasValue && bytes > maxUtf8Bytes.Value)
                    throw new ArgumentException(path + " exceeds its UTF-8 byte bound");
            }
            catch (EncoderFallbackException ex)
            {
                throw new ArgumentException(path + " is not valid Unicode", ex);
            }
            return value;
        }

        private static int ContentCodePointCount(string value)
        {
            var count = 0;
            for (var index = 0; index < value.Length; index++)
            {
                if (char.IsHighSurrogate(value[index]))
                {
                    if (index + 1 >= value.Length || !char.IsLowSurrogate(value[index + 1]))
                        throw new ArgumentException("Unicode contains an unpaired surrogate");
                    index++;
                }
                else if (char.IsLowSurrogate(value[index]))
                    throw new ArgumentException("Unicode contains an unpaired surrogate");
                count++;
            }
            return count;
        }

        private static bool ContentHasForbiddenUnicodeCategory(string value)
        {
            for (var index = 0; index < value.Length; index++)
            {
                var category = CharUnicodeInfo.GetUnicodeCategory(value, index);
                if (char.IsHighSurrogate(value[index])) index++;
                switch (category)
                {
                    case UnicodeCategory.Control:
                    case UnicodeCategory.Format:
                    case UnicodeCategory.Surrogate:
                    case UnicodeCategory.PrivateUse:
                    case UnicodeCategory.OtherNotAssigned:
                        return true;
                }
            }
            return false;
        }

        private static string ContentSha256Text(string value)
        {
            if (value == null || value.Length != 64 ||
                value.Any(character =>
                    !(character >= '0' && character <= '9') &&
                    !(character >= 'a' && character <= 'f')))
                throw new ArgumentException("expected catalog digest must be lowercase SHA-256");
            return value;
        }

        private static bool ContentRequiredBool(object value, string path)
        {
            if (!(value is bool result))
                throw new ContentKindException(
                    "semantic_coverage_incomplete", path + " must be a boolean.");
            return result;
        }

        private static int ContentRequiredInt(object value, string path)
        {
            try
            {
                if (value == null || value.GetType().IsEnum)
                    throw new InvalidCastException();
                switch (Type.GetTypeCode(value.GetType()))
                {
                    case TypeCode.SByte:
                    case TypeCode.Byte:
                    case TypeCode.Int16:
                    case TypeCode.UInt16:
                    case TypeCode.Int32:
                    case TypeCode.UInt32:
                    case TypeCode.Int64:
                    case TypeCode.UInt64:
                        break;
                    default:
                        throw new InvalidCastException();
                }
                var result = Convert.ToInt64(value, CultureInfo.InvariantCulture);
                if (result < int.MinValue || result > int.MaxValue)
                    throw new OverflowException();
                return (int)result;
            }
            catch (Exception ex) when (!(ex is ContentKindException))
            {
                throw new ContentKindException(
                    "semantic_coverage_incomplete", path + " must fit Int32.");
            }
        }

        private static int ContentRequiredNonnegativeInt(object value, string path)
        {
            var result = ContentRequiredInt(value, path);
            if (result < 0)
                throw new ContentKindException(
                    "binding_roundtrip_mismatch", path + " must be non-negative.");
            return result;
        }

        private static int ContentRequiredPositiveInt(object value, string path)
        {
            var result = ContentRequiredInt(value, path);
            if (result <= 0)
                throw new ContentKindException(
                    "semantic_coverage_incomplete", path + " must be positive.");
            return result;
        }

        private static int ContentRequiredUShort(object value, string path)
        {
            var result = ContentRequiredInt(value, path);
            if (result < 0 || result > ushort.MaxValue)
                throw new ContentKindException(
                    "binding_roundtrip_mismatch", path + " must fit UInt16.");
            return result;
        }

        private static string ContentCanonicalSha256(JToken value)
        {
            var bytes = ContentCanonicalBytes(value);
            using (var digest = SHA256.Create())
            {
                return string.Concat(digest.ComputeHash(bytes)
                    .Select(item => item.ToString("x2", CultureInfo.InvariantCulture)));
            }
        }

        private static void ContentEnsureWireBound(JToken value)
        {
            var json = value.ToString(Newtonsoft.Json.Formatting.None);
            if (ContentStrictUtf8.GetByteCount(json) > ContentMaxWireBytes)
            {
                throw new ContentKindException(
                    "manifest_unavailable", "Content response exceeds the 64 MiB wire bound.");
            }
        }

        private static byte[] ContentCanonicalBytes(JToken value)
        {
            if (value == null) throw new ArgumentNullException(nameof(value));
            using (var stream = new MemoryStream())
            {
                var nodes = 0;
                ContentWriteCanonical(stream, value, 0, ref nodes);
                return stream.ToArray();
            }
        }

        private static void ContentWriteCanonical(
            Stream destination,
            JToken value,
            int depth,
            ref int nodes)
        {
            if (depth > ContentMaxCanonicalDepth || ++nodes > ContentMaxCanonicalNodes)
                throw new ArgumentException("content canonical document exceeds its bounds");
            switch (value.Type)
            {
                case JTokenType.Null:
                    ContentWriteAscii(destination, "N");
                    return;
                case JTokenType.Boolean:
                    ContentWriteAscii(destination, value.Value<bool>() ? "B1" : "B0");
                    return;
                case JTokenType.Integer:
                {
                    long integer;
                    try { integer = value.Value<long>(); }
                    catch (Exception ex)
                    {
                        throw new ArgumentException("canonical integer is not Int64", ex);
                    }
                    if (integer < -ContentMaxJsonInteger || integer > ContentMaxJsonInteger)
                        throw new ArgumentException("canonical integer exceeds JSON-safe range");
                    ContentWriteFrame(
                        destination,
                        (byte)'I',
                        Encoding.ASCII.GetBytes(
                            integer.ToString(CultureInfo.InvariantCulture)));
                    return;
                }
                case JTokenType.Float:
                {
                    var number = value.Value<double>();
                    if (double.IsNaN(number) || double.IsInfinity(number))
                        throw new ArgumentException("canonical number must be finite");
                    if (number == 0d) number = 0d;
                    var bytes = BitConverter.GetBytes(number);
                    if (BitConverter.IsLittleEndian) Array.Reverse(bytes);
                    destination.WriteByte((byte)'F');
                    destination.Write(bytes, 0, bytes.Length);
                    return;
                }
                case JTokenType.String:
                    ContentWriteFrame(
                        destination,
                        (byte)'S',
                        ContentStrictUtf8.GetBytes(value.Value<string>()));
                    return;
                case JTokenType.Array:
                {
                    var array = (JArray)value;
                    ContentWriteAscii(
                        destination,
                        "A" + array.Count.ToString(CultureInfo.InvariantCulture) + ":");
                    foreach (var item in array)
                        ContentWriteCanonical(destination, item, depth + 1, ref nodes);
                    return;
                }
                case JTokenType.Object:
                {
                    var objectValue = (JObject)value;
                    var properties = objectValue.Properties()
                        .OrderBy(property => property.Name, ContentUtf8Comparer.Instance)
                        .ToArray();
                    ContentWriteAscii(
                        destination,
                        "O" + properties.Length.ToString(CultureInfo.InvariantCulture) + ":");
                    foreach (var property in properties)
                    {
                        ContentWriteFrame(
                            destination,
                            (byte)'K',
                            ContentStrictUtf8.GetBytes(property.Name));
                        ContentWriteCanonical(
                            destination, property.Value, depth + 1, ref nodes);
                    }
                    return;
                }
                default:
                    throw new ArgumentException(
                        "unsupported canonical content token: " + value.Type);
            }
        }

        private static void ContentWriteFrame(Stream destination, byte tag, byte[] payload)
        {
            destination.WriteByte(tag);
            ContentWriteAscii(
                destination,
                payload.Length.ToString(CultureInfo.InvariantCulture) + ":");
            destination.Write(payload, 0, payload.Length);
        }

        private static void ContentWriteAscii(Stream destination, string value)
        {
            var bytes = Encoding.ASCII.GetBytes(value);
            destination.Write(bytes, 0, bytes.Length);
        }

        private sealed class ContentUtf8Comparer : IComparer<string>
        {
            public static readonly ContentUtf8Comparer Instance = new ContentUtf8Comparer();

            public int Compare(string left, string right)
            {
                if (ReferenceEquals(left, right)) return 0;
                if (left == null) return -1;
                if (right == null) return 1;
                return ContentCompareBytes(
                    ContentStrictUtf8.GetBytes(left), ContentStrictUtf8.GetBytes(right));
            }
        }

        private sealed class ContentCanonicalTokenComparer : IComparer<JObject>
        {
            public static readonly ContentCanonicalTokenComparer Instance =
                new ContentCanonicalTokenComparer();

            public int Compare(JObject left, JObject right)
            {
                if (ReferenceEquals(left, right)) return 0;
                if (left == null) return -1;
                if (right == null) return 1;
                return ContentCompareBytes(
                    ContentCanonicalBytes(left), ContentCanonicalBytes(right));
            }
        }

        private static int ContentCompareBytes(byte[] left, byte[] right)
        {
            var count = Math.Min(left.Length, right.Length);
            for (var index = 0; index < count; index++)
            {
                var difference = left[index].CompareTo(right[index]);
                if (difference != 0) return difference;
            }
            return left.Length.CompareTo(right.Length);
        }
    }
}
