using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string FairRuntimeSchema = "soc-fair-stochastic-runtime/1";
        private const string FairRuntimePreflightRequestSchema =
            "soc-fair-stochastic-runtime-preflight-request/1";
        private const string FairRuntimePreflightSchema =
            "soc-fair-stochastic-runtime-preflight/1";
        private const string FairRuntimePreflightReferenceSchema =
            "soc-fair-stochastic-runtime-preflight-reference/1";
        private const string FairAuthorizationReferenceSchema =
            "soc-fair-stochastic-qualification-authorization-reference/1";
        private const string FairAuthorizationProfile =
            "soc-fair-stochastic-real-game-qualification/2";
        private const string FairOperatorAllowlistSchema =
            "soc-fair-stochastic-operator-allowlist/1";
        private const string FairPreflightIdPrefix = "socrl-fair-preflight-";
        private const string FairRuntimeEpochPrefix = "socrl-runtime-epoch-";
        private const int FairOperatorAllowlistMaxEntries = 256;
        private const int FairOperatorAllowlistMaxUtf8Bytes = 1024 * 1024;

        private const string FairPrfContractSchema = "soc-fair-stochastic-prf/2";
        private const string FairRngControlProfile =
            "combatgod-dual-rng-control-profile/2";
        private const string FairSettlingProfile =
            "combatgod-isolated-reactive-settling/2";
        private readonly object _fairOperatorAllowlistLock = new object();
        private HashSet<string> _fairOperatorAllowlist =
            new HashSet<string>(StringComparer.Ordinal);
        private bool _fairOperatorAllowlistConfigured;
        private bool _fairOperatorAllowlistValid = true;
        private string _fairOperatorAllowlistCanonicalSha256 = Sha256("unconfigured");
        private long _fairOperatorAllowlistGeneration;

        private sealed class FairRuntimeBinding
        {
            public JObject Runtime;
            public string RuntimeIdentitySha256;
            public string RuntimeBindingEpoch;
            public bool ProductionBackendAvailable;
            public string BackendUnavailableReason;
            public string RngManifestSha256;
        }

        private sealed class FairFileManifest
        {
            public bool Complete;
            public string Sha256;
            public int FileCount;
        }

        /// <summary>
        /// Replace the bridge-side operator authorization pin set.
        ///
        /// The BepInEx configuration default is empty.  Empty or malformed input
        /// never authorizes a session.  The raw document, entries, and canonical
        /// allowlist digest are deliberately never returned by any RPC.  A
        /// monotone generation plus its private canonical digest enters only the
        /// runtime binding epoch, not RuntimeIdentity (which would be circular
        /// because allowlist entries themselves pin runtime_identity_sha256).
        /// </summary>
        internal bool ConfigureFairStochasticOperatorAuthorizationAllowlist(
            string document)
        {
            var entries = new HashSet<string>(StringComparer.Ordinal);
            var configured = !string.IsNullOrWhiteSpace(document);
            var valid = true;
            string canonicalDigest;
            try
            {
                if (!configured)
                {
                    canonicalDigest = Sha256("unconfigured");
                }
                else
                {
                    FairRequireClosedJsonDocument(document);
                    var parsed = JToken.Parse(
                        document,
                        new JsonLoadSettings
                        {
                            CommentHandling = CommentHandling.Ignore,
                            DuplicatePropertyNameHandling =
                                DuplicatePropertyNameHandling.Error,
                            LineInfoHandling = LineInfoHandling.Ignore
                        });
                    if (!(parsed is JObject root))
                        throw new ArgumentException(
                            "fair stochastic operator allowlist must be an object");
                    FairRuntimeRequireExactFields(
                        root,
                        "fair stochastic operator allowlist",
                        "schema",
                        "authorizations");
                    FairRuntimeRequireExactString(
                        root["schema"],
                        FairOperatorAllowlistSchema,
                        "fair stochastic operator allowlist.schema");
                    if (!(root["authorizations"] is JArray authorizations) ||
                        authorizations.Count > FairOperatorAllowlistMaxEntries)
                    {
                        throw new ArgumentException(
                            "fair stochastic operator allowlist authorizations must " +
                            "be an array with at most 256 entries");
                    }

                    var canonicalEntries = new JArray();
                    foreach (var token in authorizations)
                    {
                        if (!(token is JObject entry))
                            throw new ArgumentException(
                                "fair stochastic operator allowlist entries must be objects");
                        FairRuntimeRequireExactFields(
                            entry,
                            "fair stochastic operator allowlist entry",
                            "sampling_mode",
                            "runtime_identity_sha256",
                            "qualification_evidence_sha256");
                        var mode = FairRuntimeRequireSamplingMode(
                            entry["sampling_mode"],
                            "fair stochastic operator allowlist sampling_mode");
                        var runtimeDigest = FairRuntimeRequireSha256(
                            entry["runtime_identity_sha256"],
                            "fair stochastic operator allowlist runtime_identity_sha256");
                        var evidenceDigest = FairRuntimeRequireSha256(
                            entry["qualification_evidence_sha256"],
                            "fair stochastic operator allowlist qualification_evidence_sha256");
                        var key = FairAuthorizationTriple(
                            mode, runtimeDigest, evidenceDigest);
                        if (!entries.Add(key))
                            throw new ArgumentException(
                                "fair stochastic operator allowlist contains a duplicate triple");
                    }

                    foreach (var key in entries.OrderBy(value => value, StringComparer.Ordinal))
                    {
                        var fields = key.Split('|');
                        canonicalEntries.Add(new JObject
                        {
                            ["qualification_evidence_sha256"] = fields[2],
                            ["runtime_identity_sha256"] = fields[1],
                            ["sampling_mode"] = fields[0]
                        });
                    }
                    var canonical = new JObject
                    {
                        ["authorizations"] = canonicalEntries,
                        ["schema"] = FairOperatorAllowlistSchema
                    };
                    canonicalDigest = Sha256(
                        FairCanonicalJson(canonical));
                }
            }
            catch
            {
                entries.Clear();
                configured = false;
                valid = false;
                // Bind the epoch to this exact invalid configuration without ever
                // exposing its content or digest.  A correction necessarily moves
                // the generation and invalidates all pre-existing references.
                canonicalDigest = Sha256(
                    "invalid:" + Sha256(document ?? string.Empty));
            }

            lock (_fairOperatorAllowlistLock)
            {
                var nextGeneration = checked(
                    _fairOperatorAllowlistGeneration + 1L);
                _fairOperatorAllowlist = entries;
                _fairOperatorAllowlistConfigured = configured;
                _fairOperatorAllowlistValid = valid;
                _fairOperatorAllowlistCanonicalSha256 = canonicalDigest;
                _fairOperatorAllowlistGeneration = nextGeneration;
            }
            return configured && valid;
        }

        private static void FairRequireClosedJsonDocument(string document)
        {
            if (document == null)
                throw new ArgumentNullException(nameof(document));
            var utf8 = new UTF8Encoding(false, true);
            if (utf8.GetByteCount(document) > FairOperatorAllowlistMaxUtf8Bytes)
                throw new ArgumentException(
                    "fair stochastic operator allowlist exceeds its byte limit");
            using (var text = new StringReader(document))
            using (var reader = new JsonTextReader(text)
                   {
                       DateParseHandling = DateParseHandling.None,
                       FloatParseHandling = FloatParseHandling.Decimal,
                       MaxDepth = 32,
                       SupportMultipleContent = false
                   })
            {
                while (reader.Read())
                {
                    if (reader.TokenType == JsonToken.Comment)
                        throw new ArgumentException(
                            "fair stochastic operator allowlist must be strict JSON");
                }
            }
        }

        private object FairStochasticRuntimePreflight(JObject parameters)
        {
            FairRequireRequestBounds(
                parameters, "fair stochastic runtime preflight");
            RequireOnlyFields(
                parameters,
                "battle.sim.fair_stochastic_runtime_preflight",
                "schema",
                "simulation_id",
                "preflight_id",
                "root_state_id");
            FairRuntimeRequireExactString(
                parameters["schema"],
                FairRuntimePreflightRequestSchema,
                "fair stochastic runtime preflight schema");
            var record = RequireSimulation(parameters);
            var simulationId = record.SimulationId;
            RequireExactSdkIdentifier(
                simulationId,
                ResourceHandleDomain.Simulation,
                "fair stochastic runtime preflight simulation_id");
            var preflightId = FairRuntimeRequireCallerOwnedId(
                parameters["preflight_id"],
                FairPreflightIdPrefix,
                32,
                "fair stochastic runtime preflight preflight_id");
            var rootStateId = RequireHandleIdentifier(
                parameters,
                "root_state_id",
                "battle.sim.fair_stochastic_runtime_preflight");
            RequireExactSdkIdentifier(
                rootStateId,
                ResourceHandleDomain.EngineState,
                "fair stochastic runtime preflight root_state_id");
            var root = RequireOwnedEngineStateSnapshot(
                record,
                rootStateId,
                "battle.sim.fair_stochastic_runtime_preflight");
            RequireCompleteSnapshotIntegrity(root, "fair stochastic runtime preflight root");

            var binding = ComputeFairRuntimeBinding(
                record, forceFullByteRebind: true);
            return new JObject
            {
                ["schema"] = FairRuntimePreflightSchema,
                ["simulation_id"] = simulationId,
                ["preflight_id"] = preflightId,
                ["root_state_binding_sha256"] = CompleteEngineStateHash(root),
                ["runtime_binding_epoch"] = binding.RuntimeBindingEpoch,
                ["runtime"] = binding.Runtime.DeepClone(),
                ["runtime_identity_sha256"] = binding.RuntimeIdentitySha256,
                ["production_backend_available"] =
                    binding.ProductionBackendAvailable,
                ["qualification_claimed"] = false,
                ["recheck_policy"] = "every_session_rpc"
            };
        }

        private FairRuntimeBinding ComputeFairRuntimeBinding(
            IsolatedSimulationRecord record,
            bool forceFullByteRebind = false)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            var bridgeAssembly = typeof(ReflectionSocGameAdapter).Assembly;
            var bridgePath = SafeAssemblyLocation(bridgeAssembly);
            var gameRoot = FairResolveGameRoot();
            var expensive = FairGetRuntimeExpensiveBinding(
                gameRoot, bridgePath, forceFullByteRebind);
            var bridgeBinary = expensive.BridgeBinary;
            var gameFiles = expensive.GameFiles;
            var nativeRuntime = expensive.NativeRuntime;
            var contentAddons = expensive.ContentAddons;
            var modFiles = expensive.ModFiles;
            var rngManifestSha256 = expensive.RngManifestSha256;
            var rngManifestComplete = expensive.RngManifestComplete;
            var rngControlSha256 = expensive.RngControlSha256;
            var rngControlComplete = expensive.RngControlComplete;
            var harmonyComplete = expensive.HarmonyComplete;
            var assemblyTopologyComplete = expensive.AssemblyTopologyComplete;
            var modHarmonyTopology = expensive.ModHarmonyTopology;
            var runtimeTopology = expensive.RuntimeTopology;

            var contentProfile = FairResolveContentProfile(out var contentProfileComplete);
            var prfContractSha256 = Sha256(
                FairFrame(
                    "schema", FairPrfContractSchema,
                    "session", FairStochasticPrf.SessionDomain,
                    "node", FairStochasticPrf.NodeDomain,
                    "unity", FairStochasticPrf.UnityDomain,
                    "instance", FairStochasticPrf.InstanceSeedDomain,
                    "system-random", FairStochasticPrf.SystemRandomDomain,
                    "mathematics-random", FairStochasticPrf.MathematicsRandomDomain,
                    "sentinel-retry", FairStochasticPrf.SentinelRetryDomain,
                    "framing", "parent-lineage-key+semantic-action+sample-set-id+sample-index"));
            var rngProfileSha256 = Sha256(
                FairFrame(
                    "schema", FairRngControlProfile,
                    "callsite-manifest", rngManifestSha256,
                    "runtime-control", rngControlSha256,
                    "battle-reachability-control",
                    "scoped-callsite-and-instance-guard",
                    "unity-channel", "prf-initstate-sandboxed",
                    "instance-channel", "pre-deserialize-exactly-one-rewrite",
                    "system-random-channel", "node-prf-constructor-reseed+scope-instance-guard",
                    "mathematics-random-channel", "caller-entry-fail-closed-until-inlining-safe-control",
                    "ambient-entropy-channel", "caller-entry-fail-closed",
                    "source-rng", "excluded",
                    "sentinel-profile", "externally-qualified-build-specific-required"));
            var engineStateContractSha256 = Sha256(
                EngineStateHandleSchema + "|opaque-owner-bound-handle|" +
                "internal:serializer-json+unity-rng+bacteria-runtime|complete-hash");
            var observationContractSha256 = Sha256(
                "soc-agent-observation/2|source-wire:soc-battle/1|" +
                "closed-positive-policy-projection/1|" +
                "control-and-completeness-not-policy-input");
            var legalActionContractSha256 = Sha256(
                "soc-agent-legal-actions/1|soc-authoritative-validators|" +
                "closed-concrete-and-factorized-actions");
            var transitionContractSha256 = Sha256(
                "soc-sanitized-transition-outcome/3|closed-positive-observation|" +
                "finite-reward+opaque-team-role+terminal+accepted+stale");
            var settlingContractSha256 = Sha256(
                FairFrame(
                    "schema", FairSettlingProfile,
                    "scope", "simulation-local-reactive-system-manager-only",
                    "stability", "complete-engine-state:serializer-json+unity-rng+bacteria-runtime",
                    "capture", "unity-rng-stable-during-fingerprint",
                    "convergence", "two-consecutive-clean-identical-engine-states",
                    "failure", "bounded-fail-closed"));

            var runtime = new JObject
            {
                ["schema"] = FairRuntimeSchema,
                ["game_version"] = FairNonemptyRuntimeText(Application.version),
                ["unity_version"] = FairNonemptyRuntimeText(Application.unityVersion),
                ["runtime_platform"] = FairNonemptyRuntimeText(
                    Application.platform + ":" + RuntimeInformation.ProcessArchitecture),
                ["content_profile"] = FairNonemptyRuntimeText(contentProfile),
                ["bridge_name"] = "SocRlBridge",
                ["bridge_version"] = SocRlBridge.BridgeMetadata.Version,
                ["adapter"] = "reflection-v" + SocRlBridge.BridgeMetadata.Version,
                ["simulation_backend"] = "claimed-server-battle-container",
                ["game_bound"] = true,
                ["qualification_fixture"] = record.RootProvenance ==
                    SimulationRootProvenance.QualificationFixture,
                ["real_game"] = record.RootProvenance ==
                    SimulationRootProvenance.LiveBattle,
                ["callsite_manifest_sha256"] = rngManifestSha256,
                ["bridge_binary_sha256"] = bridgeBinary.Sha256,
                ["bridge_module_mvid"] =
                    bridgeAssembly.ManifestModule.ModuleVersionId.ToString("D"),
                ["game_files_manifest_sha256"] = gameFiles.Sha256,
                ["mod_harmony_topology_sha256"] = modHarmonyTopology,
                ["native_runtime_manifest_sha256"] = nativeRuntime.Sha256,
                ["content_addon_manifest_sha256"] = contentAddons.Sha256,
                ["prf_contract_schema"] = FairPrfContractSchema,
                ["prf_contract_sha256"] = prfContractSha256,
                ["rng_control_profile"] = FairRngControlProfile,
                ["rng_control_profile_sha256"] = rngProfileSha256,
                ["engine_state_schema"] = EngineStateHandleSchema,
                ["engine_state_contract_sha256"] = engineStateContractSha256,
                ["observation_schema"] = "soc-agent-observation/2",
                ["observation_contract_sha256"] = observationContractSha256,
                ["legal_action_schema"] = "soc-agent-legal-actions/1",
                ["legal_action_contract_sha256"] = legalActionContractSha256,
                ["sanitized_transition_schema"] = SanitizedTransitionSchema,
                ["sanitized_transition_contract_sha256"] =
                    transitionContractSha256,
                ["settling_profile"] = FairSettlingProfile,
                ["settling_contract_sha256"] = settlingContractSha256,
                ["runtime_topology_sha256"] = runtimeTopology
            };
            var runtimeDigest = Sha256(FairCanonicalJson(runtime));

            string allowlistDigest;
            long allowlistGeneration;
            bool allowlistValid;
            lock (_fairOperatorAllowlistLock)
            {
                allowlistDigest = _fairOperatorAllowlistCanonicalSha256;
                allowlistGeneration = _fairOperatorAllowlistGeneration;
                allowlistValid = _fairOperatorAllowlistValid;
            }
            var epochDigest = Sha256(
                FairFrame(
                    "schema", "fair-runtime-binding-epoch/1",
                    "runtime", runtimeDigest,
                    "runtime-lease-generation",
                    FairRuntimeLeaseGeneration().ToString(
                        CultureInfo.InvariantCulture),
                    "allowlist-private-digest", allowlistDigest,
                    "allowlist-generation", allowlistGeneration.ToString(
                        CultureInfo.InvariantCulture)));

            // This is structural capability only.  It never claims qualification:
            // Python's external evidence registry and the bridge-side exact-triple
            // operator allowlist remain mandatory at Open.  The scanner's
            // external-qualification marker is deliberately not consulted here:
            // it is evidence state, not an implementation-capability bit.
            var structuralReady =
                record.Ready &&
                !record.Faulted &&
                record.RootProvenance == SimulationRootProvenance.LiveBattle &&
                IsSimulationContextFrozen(record) &&
                bridgeBinary.Complete &&
                gameFiles.Complete &&
                nativeRuntime.Complete &&
                contentAddons.Complete &&
                modFiles.Complete &&
                harmonyComplete &&
                assemblyTopologyComplete &&
                contentProfileComplete &&
                rngManifestComplete &&
                rngControlComplete &&
                allowlistValid;

            return new FairRuntimeBinding
            {
                Runtime = runtime,
                RuntimeIdentitySha256 = runtimeDigest,
                RuntimeBindingEpoch = FairRuntimeEpochPrefix + epochDigest,
                ProductionBackendAvailable = structuralReady,
                BackendUnavailableReason = structuralReady
                    ? null
                    : !rngControlComplete
                        ? "battle_rng_reachability_control_incomplete"
                        : "structural_rng_sentinel_profile_unverified",
                RngManifestSha256 = rngManifestSha256
            };
        }

        private bool FairOperatorAllows(
            string samplingMode,
            string runtimeIdentitySha256,
            string qualificationEvidenceSha256)
        {
            var key = FairAuthorizationTriple(
                samplingMode,
                runtimeIdentitySha256,
                qualificationEvidenceSha256);
            lock (_fairOperatorAllowlistLock)
            {
                return _fairOperatorAllowlistConfigured &&
                       _fairOperatorAllowlistValid &&
                       _fairOperatorAllowlist.Contains(key);
            }
        }

        private static string FairAuthorizationTriple(
            string samplingMode,
            string runtimeIdentitySha256,
            string qualificationEvidenceSha256)
        {
            return samplingMode + "|" + runtimeIdentitySha256 + "|" +
                   qualificationEvidenceSha256;
        }

        private sealed class FairFileIdentity
        {
            public string FullPath;
            public long Length;
            public long CreationTimeUtcTicks;
            public long LastWriteTimeUtcTicks;
            public FileAttributes Attributes;
        }

        private static FairFileManifest FairHashSingleFile(string path)
        {
            if (string.IsNullOrWhiteSpace(path) || !File.Exists(path))
            {
                return new FairFileManifest
                {
                    Complete = false,
                    FileCount = 0,
                    Sha256 = Sha256("single-file-unavailable")
                };
            }
            try
            {
                var canonical = Path.GetFullPath(path);
                var root = Path.GetDirectoryName(canonical);
                var digest = FairStableFileSha256(canonical, root);
                return new FairFileManifest
                {
                    Complete = true,
                    FileCount = 1,
                    Sha256 = digest
                };
            }
            catch
            {
                return new FairFileManifest
                {
                    Complete = false,
                    FileCount = 0,
                    Sha256 = Sha256("single-file-unreadable")
                };
            }
        }

        private static FairFileManifest FairHashManifest(
            IEnumerable<string> selectedPaths,
            string root,
            string schema)
        {
            try
            {
                if (selectedPaths == null || string.IsNullOrWhiteSpace(root))
                    throw new InvalidOperationException("manifest roots are unavailable");
                var canonicalRoot = Path.GetFullPath(root)
                    .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                var paths = selectedPaths
                    .Where(path => !string.IsNullOrWhiteSpace(path))
                    .Select(Path.GetFullPath)
                    .Distinct(StringComparer.Ordinal)
                    .OrderBy(path => path, StringComparer.Ordinal)
                    .ToArray();
                if (paths.Length == 0)
                    throw new InvalidOperationException("manifest selected no files");
                var builder = new StringBuilder();
                AppendCanonicalHashPart(builder, "schema", schema);
                foreach (var path in paths)
                {
                    var relative = FairRelativePath(canonicalRoot, path);
                    var identity = FairCaptureFileIdentity(path, canonicalRoot);
                    AppendCanonicalHashPart(builder, "path", relative);
                    AppendCanonicalHashPart(
                        builder,
                        "length",
                        identity.Length.ToString(CultureInfo.InvariantCulture));
                    AppendCanonicalHashPart(
                        builder,
                        "sha256",
                        FairStableFileSha256(path, canonicalRoot, identity));
                }
                return new FairFileManifest
                {
                    Complete = true,
                    FileCount = paths.Length,
                    Sha256 = Sha256(builder.ToString())
                };
            }
            catch
            {
                return new FairFileManifest
                {
                    Complete = false,
                    FileCount = 0,
                    Sha256 = Sha256("manifest-unavailable:" + schema)
                };
            }
        }

        private static IEnumerable<string> FairGameFiles(string gameRoot)
        {
            if (string.IsNullOrWhiteSpace(gameRoot)) return Array.Empty<string>();
            var paths = new List<string>();
            var managed = Path.Combine(Application.dataPath, "Managed");
            if (!Directory.Exists(managed)) return Array.Empty<string>();
            paths.AddRange(Directory.EnumerateFiles(
                managed, "*", SearchOption.AllDirectories));
            paths.AddRange(FairExistingFiles(
                Path.Combine(Application.dataPath, "ScriptingAssemblies.json"),
                Process.GetCurrentProcess().MainModule?.FileName));
            return paths;
        }

        private static IEnumerable<string> FairNativeRuntimeFiles(string gameRoot)
        {
            if (string.IsNullOrWhiteSpace(gameRoot)) return Array.Empty<string>();
            var paths = new List<string>();
            paths.AddRange(Directory.EnumerateFiles(
                Path.Combine(Application.dataPath, "Plugins"),
                "*",
                SearchOption.AllDirectories));
            var mono = Path.Combine(gameRoot, "MonoBleedingEdge", "EmbedRuntime");
            if (Directory.Exists(mono))
                paths.AddRange(Directory.EnumerateFiles(
                    mono, "*", SearchOption.AllDirectories));
            paths.AddRange(FairExistingFiles(
                Path.Combine(gameRoot, "UnityPlayer.dll"),
                Path.Combine(gameRoot, "UnityPlayer.so"),
                Path.Combine(gameRoot, "GameAssembly.dll")));
            return paths;
        }

        private static IEnumerable<string> FairContentAddonFiles(string gameRoot)
        {
            if (string.IsNullOrWhiteSpace(gameRoot)) return Array.Empty<string>();
            var paths = new List<string>();
            foreach (var directoryName in new[] { "Resources", "StreamingAssets" })
            {
                var directory = Path.Combine(Application.dataPath, directoryName);
                if (Directory.Exists(directory))
                    paths.AddRange(Directory.EnumerateFiles(
                        directory, "*", SearchOption.AllDirectories));
            }
            if (Directory.Exists(Application.dataPath))
            {
                paths.AddRange(Directory.EnumerateFiles(
                    Application.dataPath, "*.assets", SearchOption.TopDirectoryOnly));
                paths.AddRange(Directory.EnumerateFiles(
                    Application.dataPath, "*.resS", SearchOption.TopDirectoryOnly));
                paths.AddRange(Directory.EnumerateFiles(
                    Application.dataPath, "level*", SearchOption.TopDirectoryOnly));
                paths.AddRange(FairExistingFiles(
                    Path.Combine(Application.dataPath, "globalgamemanagers")));
            }
            return paths;
        }

        private static IEnumerable<string> FairModFiles(string gameRoot)
        {
            if (string.IsNullOrWhiteSpace(gameRoot)) return Array.Empty<string>();
            var paths = new List<string>();
            var bepInEx = Path.Combine(gameRoot, "BepInEx");
            foreach (var directoryName in new[]
                     {
                         "core", "plugins", "patchers", "config"
                     })
            {
                var directory = Path.Combine(bepInEx, directoryName);
                if (Directory.Exists(directory))
                    paths.AddRange(Directory.EnumerateFiles(
                        directory, "*", SearchOption.AllDirectories));
            }
            paths.AddRange(FairExistingFiles(
                Path.Combine(gameRoot, "doorstop_config.ini"),
                Path.Combine(gameRoot, "winhttp.dll"),
                Path.Combine(gameRoot, "version.dll")));
            return paths;
        }

        private static IEnumerable<string> FairExistingFiles(params string[] paths)
        {
            return (paths ?? Array.Empty<string>()).Where(
                path => !string.IsNullOrWhiteSpace(path) && File.Exists(path));
        }

        private static string FairResolveGameRoot()
        {
            try
            {
                var data = Path.GetFullPath(Application.dataPath);
                return Directory.GetParent(data)?.FullName;
            }
            catch
            {
                return null;
            }
        }

        private static string FairRelativePath(string root, string path)
        {
            var canonical = Path.GetFullPath(path);
            var prefix = root + Path.DirectorySeparatorChar;
            if (!canonical.StartsWith(prefix, StringComparison.Ordinal) &&
                !string.Equals(canonical, root, StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "manifest file escaped its selected game root");
            }
            var relative = canonical.Length == root.Length
                ? "."
                : canonical.Substring(prefix.Length);
            return relative.Replace(Path.DirectorySeparatorChar, '/');
        }

        private static string FairSha256File(string path)
        {
            using (var stream = new FileStream(
                       path,
                       FileMode.Open,
                       FileAccess.Read,
                       FileShare.Read))
            using (var sha = SHA256.Create())
            {
                var hash = sha.ComputeHash(stream);
                return string.Concat(hash.Select(value => value.ToString("x2")));
            }
        }

        private static string FairStableFileSha256(
            string path,
            string root,
            FairFileIdentity expectedIdentity = null)
        {
            var before = FairCaptureFileIdentity(path, root);
            if (expectedIdentity != null &&
                !FairSameFileIdentity(expectedIdentity, before))
                throw new IOException(
                    "runtime identity file changed before hashing");
            var first = FairSha256File(before.FullPath);
            var middle = FairCaptureFileIdentity(before.FullPath, root);
            var second = FairSha256File(before.FullPath);
            var after = FairCaptureFileIdentity(before.FullPath, root);
            if (!FairSameFileIdentity(before, middle) ||
                !FairSameFileIdentity(middle, after) ||
                !string.Equals(first, second, StringComparison.Ordinal))
                throw new IOException(
                    "runtime identity file changed while hashing");
            return first;
        }

        private static FairFileIdentity FairCaptureFileIdentity(
            string path,
            string root)
        {
            if (string.IsNullOrWhiteSpace(path) ||
                string.IsNullOrWhiteSpace(root))
                throw new IOException("runtime identity file path is unavailable");
            var canonicalRoot = Path.GetFullPath(root)
                .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            var canonicalPath = Path.GetFullPath(path);
            FairRelativePath(canonicalRoot, canonicalPath);
            FairRequireNoReparsePath(canonicalRoot, canonicalPath);
            var info = new FileInfo(canonicalPath);
            info.Refresh();
            if (!info.Exists)
                throw new FileNotFoundException(
                    "runtime identity file disappeared", canonicalPath);
            if ((info.Attributes & FileAttributes.ReparsePoint) != 0)
                throw new IOException(
                    "runtime identity refuses reparse-point files");
            return new FairFileIdentity
            {
                FullPath = canonicalPath,
                Length = info.Length,
                CreationTimeUtcTicks = info.CreationTimeUtc.Ticks,
                LastWriteTimeUtcTicks = info.LastWriteTimeUtc.Ticks,
                Attributes = info.Attributes
            };
        }

        private static bool FairSameFileIdentity(
            FairFileIdentity left,
            FairFileIdentity right)
        {
            return left != null && right != null &&
                   string.Equals(left.FullPath, right.FullPath, StringComparison.Ordinal) &&
                   left.Length == right.Length &&
                   left.CreationTimeUtcTicks == right.CreationTimeUtcTicks &&
                   left.LastWriteTimeUtcTicks == right.LastWriteTimeUtcTicks &&
                   left.Attributes == right.Attributes;
        }

        private static void FairRequireNoReparsePath(string root, string path)
        {
            var canonicalRoot = Path.GetFullPath(root)
                .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            var current = Path.GetFullPath(path);
            while (true)
            {
                var attributes = File.GetAttributes(current);
                if ((attributes & FileAttributes.ReparsePoint) != 0)
                    throw new IOException(
                        "runtime identity path contains a reparse point");
                if (string.Equals(current, canonicalRoot, StringComparison.Ordinal))
                    return;
                var parent = Path.GetDirectoryName(current);
                if (string.IsNullOrWhiteSpace(parent) ||
                    string.Equals(parent, current, StringComparison.Ordinal))
                    throw new IOException(
                        "runtime identity path escaped its selected root");
                current = parent.TrimEnd(
                    Path.DirectorySeparatorChar,
                    Path.AltDirectorySeparatorChar);
            }
        }

        private static string FairLoadedAssemblyTopologySha256(out bool complete)
        {
            try
            {
                var builder = new StringBuilder();
                AppendCanonicalHashPart(
                    builder, "schema", "loaded-assembly-topology/1");
                foreach (var assembly in AppDomain.CurrentDomain.GetAssemblies()
                             .OrderBy(
                                 value => value.FullName ?? string.Empty,
                                 StringComparer.Ordinal))
                {
                    AppendCanonicalHashPart(
                        builder, "assembly", assembly.FullName ?? string.Empty);
                    foreach (var module in assembly.GetModules()
                                 .OrderBy(value => value.Name, StringComparer.Ordinal))
                    {
                        AppendCanonicalHashPart(
                            builder,
                            "module",
                            module.Name + "|" + module.ModuleVersionId.ToString("D"));
                    }
                }
                complete = true;
                return Sha256(builder.ToString());
            }
            catch
            {
                complete = false;
                return Sha256("loaded-assembly-topology-unavailable");
            }
        }

        private static string FairHarmonyTopologySha256(out bool complete)
        {
            try
            {
                var harmonyType = Type.GetType("HarmonyLib.Harmony, 0Harmony", false)
                    ?? throw new TypeLoadException("HarmonyLib.Harmony");
                var allPatched = harmonyType.GetMethod(
                    "GetAllPatchedMethods",
                    BindingFlags.Public | BindingFlags.Static)
                    ?? throw new MissingMethodException(
                        harmonyType.FullName, "GetAllPatchedMethods");
                var getPatchInfo = harmonyType.GetMethod(
                    "GetPatchInfo",
                    BindingFlags.Public | BindingFlags.Static,
                    null,
                    new[] { typeof(MethodBase) },
                    null)
                    ?? throw new MissingMethodException(
                        harmonyType.FullName, "GetPatchInfo(MethodBase)");
                if (!(allPatched.Invoke(null, null) is IEnumerable methods))
                    throw new InvalidOperationException(
                        "Harmony patched-method inventory is unavailable");
                var methodList = methods.Cast<object>()
                    .OfType<MethodBase>()
                    .OrderBy(FairMethodIdentity, StringComparer.Ordinal)
                    .ToArray();
                var builder = new StringBuilder();
                AppendCanonicalHashPart(builder, "schema", "harmony-topology/2");
                foreach (var method in methodList)
                {
                    AppendCanonicalHashPart(
                        builder, "original", FairMethodIdentity(method));
                    var patchInfo = getPatchInfo.Invoke(null, new object[] { method });
                    if (patchInfo == null)
                        throw new InvalidOperationException(
                            "Harmony returned no PatchInfo for a patched method");
                    foreach (var category in new[]
                             {
                                 "Prefixes", "Postfixes", "Transpilers", "Finalizers"
                             })
                    {
                        var patches = ProbeTryMember(patchInfo, category) as IEnumerable
                            ?? throw new InvalidOperationException(
                                "Harmony PatchInfo is missing " + category);
                        var position = 0;
                        foreach (var patch in patches.Cast<object>())
                        {
                            AppendCanonicalHashPart(
                                builder,
                                "patch",
                                position.ToString(CultureInfo.InvariantCulture) + "|" +
                                FairPatchIdentity(category, patch));
                            position++;
                        }
                    }
                }
                complete = true;
                return Sha256(builder.ToString());
            }
            catch
            {
                complete = false;
                return Sha256("harmony-topology-unavailable");
            }
        }

        private static string FairPatchIdentity(string category, object patch)
        {
            if (patch == null)
                throw new InvalidOperationException("Harmony patch record was null");
            var method = ProbeTryMember(patch, "PatchMethod") as MethodBase;
            var owner = Convert.ToString(
                ProbeTryMember(patch, "owner") ?? ProbeTryMember(patch, "Owner"),
                CultureInfo.InvariantCulture) ?? string.Empty;
            var priority = Convert.ToString(
                ProbeTryMember(patch, "priority") ?? ProbeTryMember(patch, "Priority"),
                CultureInfo.InvariantCulture) ?? string.Empty;
            var index = Convert.ToString(
                ProbeTryMember(patch, "index") ?? ProbeTryMember(patch, "Index"),
                CultureInfo.InvariantCulture) ?? string.Empty;
            var before = FairHarmonyOrderingConstraint(patch, "before", "Before");
            var after = FairHarmonyOrderingConstraint(patch, "after", "After");
            return category + "|" + owner + "|" + priority + "|" + index +
                   "|before:" + before + "|after:" + after + "|" +
                   (method == null ? "<missing>" : FairMethodIdentity(method));
        }

        private static string FairHarmonyOrderingConstraint(
            object patch,
            string fieldName,
            string propertyName)
        {
            var value = ProbeTryMember(patch, fieldName) ??
                        ProbeTryMember(patch, propertyName);
            if (!(value is IEnumerable enumerable)) return "<missing>";
            return string.Join(",", enumerable.Cast<object>()
                .Select(item => Convert.ToString(
                    item, CultureInfo.InvariantCulture) ?? string.Empty)
                .OrderBy(item => item, StringComparer.Ordinal));
        }

        private static string FairMethodIdentity(MethodBase method)
        {
            if (method == null) throw new ArgumentNullException(nameof(method));
            return method.Module.ModuleVersionId.ToString("D") + ":" +
                   method.MetadataToken.ToString("x8", CultureInfo.InvariantCulture) +
                   ":" + (method.DeclaringType?.FullName ?? "<global>") + "." +
                   method.Name;
        }

        private string FairResolveContentProfile(out bool complete)
        {
            try
            {
                var server = ProbeTryMember(_game, "server");
                var context = ProbeTryMember(server, "Context")
                    ?? throw new InvalidOperationException("server Context unavailable");
                var clientSettings = ResolveContextService(
                    context, "SongsOfConquest.Client.Settings.IClientSettings");
                var debug = GetMember(clientSettings, "Debug");
                var profile = Convert.ToString(
                    GetMember(debug, "ContentProfile"),
                    CultureInfo.InvariantCulture);
                if (string.IsNullOrWhiteSpace(profile))
                    throw new InvalidOperationException("content profile unavailable");
                complete = true;
                return profile;
            }
            catch
            {
                complete = false;
                return "unavailable";
            }
        }

        private static string SafeAssemblyLocation(Assembly assembly)
        {
            try { return assembly?.Location; }
            catch { return null; }
        }

        private static string FairCanonicalJson(JToken value)
        {
            return FairCanonicalizeJson(value).ToString(Formatting.None);
        }

        private static JToken FairCanonicalizeJson(JToken value)
        {
            if (value == null) throw new ArgumentNullException(nameof(value));
            if (value is JObject objectValue)
            {
                var result = new JObject();
                foreach (var property in objectValue.Properties()
                             .OrderBy(item => item.Name, StringComparer.Ordinal))
                {
                    result[property.Name] = FairCanonicalizeJson(property.Value);
                }
                return result;
            }
            if (value is JArray arrayValue)
                return new JArray(arrayValue.Select(FairCanonicalizeJson));
            if (value.Type == JTokenType.Integer ||
                value.Type == JTokenType.String ||
                value.Type == JTokenType.Boolean ||
                value.Type == JTokenType.Null ||
                value.Type == JTokenType.Float)
            {
                return value.DeepClone();
            }
            throw new ArgumentException(
                "canonical fair stochastic JSON contains an unsupported token");
        }

        private static string FairFrame(params string[] fields)
        {
            if (fields == null || fields.Length % 2 != 0)
                throw new ArgumentException("canonical framing requires label/value pairs");
            var builder = new StringBuilder();
            for (var index = 0; index < fields.Length; index += 2)
                AppendCanonicalHashPart(builder, fields[index], fields[index + 1]);
            return builder.ToString();
        }

        private static string FairNonemptyRuntimeText(string value)
        {
            if (string.IsNullOrWhiteSpace(value)) return "unavailable";
            var trimmed = value.Trim();
            return trimmed.Length <= 256 ? trimmed : trimmed.Substring(0, 256);
        }

        private static string FairRuntimeRequireSamplingMode(
            JToken token,
            string path)
        {
            if (token == null || token.Type != JTokenType.String)
                throw new ArgumentException(path + " must be a JSON string");
            var value = token.Value<string>();
            if (!string.Equals(value, "sealed_competitive", StringComparison.Ordinal) &&
                !string.Equals(
                    value, "controller_reproducible", StringComparison.Ordinal))
            {
                throw new ArgumentException(path + " is unsupported");
            }
            return value;
        }

        private static string FairRuntimeRequireSha256(JToken token, string path)
        {
            if (token == null || token.Type != JTokenType.String)
                throw new ArgumentException(path + " must be a JSON string");
            var value = token.Value<string>();
            if (value == null || value.Length != 64 || value.Any(character =>
                    (character < '0' || character > '9') &&
                    (character < 'a' || character > 'f')))
            {
                throw new ArgumentException(
                    path + " must be a lowercase SHA-256 digest");
            }
            return value;
        }

        private static string FairRuntimeRequireCallerOwnedId(
            JToken token,
            string prefix,
            int hexCharacters,
            string path)
        {
            if (token == null || token.Type != JTokenType.String)
                throw new ArgumentException(path + " must be a JSON string");
            var value = token.Value<string>();
            if (value == null || !value.StartsWith(prefix, StringComparison.Ordinal) ||
                value.Length != prefix.Length + hexCharacters)
            {
                throw new ArgumentException(
                    path + " has an unsupported caller-owned namespace or width");
            }
            for (var index = prefix.Length; index < value.Length; index++)
            {
                var character = value[index];
                if ((character < '0' || character > '9') &&
                    (character < 'a' || character > 'f'))
                    throw new ArgumentException(
                        path + " must contain lowercase hexadecimal digits");
            }
            return value;
        }

        private static void FairRuntimeRequireExactString(
            JToken token,
            string expected,
            string path)
        {
            if (token == null || token.Type != JTokenType.String ||
                !string.Equals(token.Value<string>(), expected, StringComparison.Ordinal))
                throw new ArgumentException(path + " is unsupported");
        }

        private static void FairRuntimeRequireExactFields(
            JObject value,
            string path,
            params string[] fields)
        {
            if (value == null) throw new ArgumentNullException(nameof(value));
            var expected = new HashSet<string>(
                fields ?? Array.Empty<string>(), StringComparer.Ordinal);
            var actual = value.Properties()
                .Select(property => property.Name)
                .ToArray();
            var unknown = actual.Where(field => !expected.Contains(field)).ToArray();
            var missing = expected.Where(field => value.Property(
                field, StringComparison.Ordinal) == null).ToArray();
            if (unknown.Length != 0 || missing.Length != 0)
                throw new ArgumentException(path + " does not match its closed schema");
        }
    }
}
