using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using Newtonsoft.Json.Linq;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string FairRuntimeCacheMetricsSchema =
            "soc-fair-stochastic-runtime-cache-metrics/1";

        private readonly object _fairRuntimeCacheLock = new object();
        private FairRuntimeExpensiveBinding _fairRuntimeCache;
        private long _fairRuntimeCacheHits;
        private long _fairRuntimeCacheRecomputes;
        private long _fairRuntimeMetadataRechecks;
        private long _fairRuntimeFullByteRebinds;
        private long _fairRuntimeLeaseGeneration;

        private sealed class FairRuntimeExpensiveBinding
        {
            public string ProbeKey;
            public FairFileManifest BridgeBinary;
            public FairFileManifest GameFiles;
            public FairFileManifest NativeRuntime;
            public FairFileManifest ContentAddons;
            public FairFileManifest ModFiles;
            public string RngManifestSha256;
            public bool RngManifestComplete;
            public string RngControlSha256;
            public bool RngControlComplete;
            public string HarmonyTopology;
            public bool HarmonyComplete;
            public string AssemblyTopology;
            public bool AssemblyTopologyComplete;
            public string ModHarmonyTopology;
            public string RuntimeTopology;
        }

        private sealed class FairRuntimeCacheProbe
        {
            public bool Complete;
            public string Key;
        }

        /// <summary>
        /// Install dormant RNG guards during plugin Awake, before game battle
        /// methods are normally JIT-compiled. Runtime preflight repeats the exact
        /// inventory/control reconciliation so later assembly or patch changes
        /// still invalidate the lease.
        /// </summary>
        internal bool InitializeFairStochasticRngControl()
        {
            try
            {
                var gameRoot = FairResolveGameRoot();
                var before = FairBuildRngAssemblyInventory(gameRoot);
                if (!before.Complete) return false;
                var manifest = FairStochasticRngManifest.ScanAssemblies(
                    before.Assemblies,
                    requireRuntimeRoots: true);
                var control = FairStochasticRngControl.EnsureInstalled(manifest);
                var after = FairBuildRngAssemblyInventory(gameRoot);
                var stable = after.Complete &&
                             string.Equals(
                                 before.CanonicalKey,
                                 after.CanonicalKey,
                                 StringComparison.Ordinal);
                lock (_fairRuntimeCacheLock)
                {
                    _fairRuntimeCache = null;
                    _fairRuntimeLeaseGeneration = checked(
                        _fairRuntimeLeaseGeneration + 1L);
                }
                return stable && manifest.ScanComplete && control.Complete;
            }
            catch
            {
                lock (_fairRuntimeCacheLock)
                {
                    _fairRuntimeCache = null;
                    _fairRuntimeLeaseGeneration = checked(
                        _fairRuntimeLeaseGeneration + 1L);
                }
                return false;
            }
        }

        private FairRuntimeExpensiveBinding FairGetRuntimeExpensiveBinding(
            string gameRoot,
            string bridgePath,
            bool forceFullByteRebind)
        {
            var probe = FairBuildRuntimeCacheProbe(gameRoot, bridgePath);
            lock (_fairRuntimeCacheLock)
            {
                if (!forceFullByteRebind &&
                    probe.Complete &&
                    _fairRuntimeCache != null &&
                    string.Equals(
                        probe.Key,
                        _fairRuntimeCache.ProbeKey,
                        StringComparison.Ordinal))
                {
                    _fairRuntimeCacheHits = checked(_fairRuntimeCacheHits + 1L);
                    return _fairRuntimeCache;
                }
            }

            var recomputed = FairRecomputeRuntimeExpensiveBinding(
                gameRoot, bridgePath, probe);
            lock (_fairRuntimeCacheLock)
            {
                _fairRuntimeCacheRecomputes = checked(
                    _fairRuntimeCacheRecomputes + 1L);
                _fairRuntimeFullByteRebinds = checked(
                    _fairRuntimeFullByteRebinds + 1L);
                var priorProbeKey = _fairRuntimeCache?.ProbeKey;
                if (!string.Equals(
                        priorProbeKey,
                        recomputed.ProbeKey,
                        StringComparison.Ordinal))
                {
                    _fairRuntimeLeaseGeneration = checked(
                        _fairRuntimeLeaseGeneration + 1L);
                }
                _fairRuntimeCache = recomputed.ProbeKey == null
                    ? null
                    : recomputed;
            }
            return recomputed;
        }

        private FairRuntimeExpensiveBinding
            FairRecomputeRuntimeExpensiveBinding(
                string gameRoot,
                string bridgePath,
                FairRuntimeCacheProbe before)
        {
            var bridgeBinary = FairHashSingleFile(bridgePath);
            var gameFiles = FairHashManifest(
                FairGameFiles(gameRoot), gameRoot, "game-files/1");
            var nativeRuntime = FairHashManifest(
                FairNativeRuntimeFiles(gameRoot), gameRoot, "native-runtime/1");
            var contentAddons = FairHashManifest(
                FairContentAddonFiles(gameRoot), gameRoot, "content-addons/1");
            var modFiles = FairHashManifest(
                FairModFiles(gameRoot), gameRoot, "mods/1");

            FairStochasticRngManifest.FairStochasticRngManifestResult manifest = null;
            var manifestComplete = false;
            FairStochasticRngControl.FairStochasticRngControlResult control = null;
            var controlComplete = false;
            try
            {
                var inventoryBefore = FairBuildRngAssemblyInventory(gameRoot);
                if (inventoryBefore.Complete)
                {
                    manifest = FairStochasticRngManifest.ScanAssemblies(
                        inventoryBefore.Assemblies,
                        requireRuntimeRoots: true);
                    control = FairStochasticRngControl.EnsureInstalled(manifest);
                    var inventoryAfter = FairBuildRngAssemblyInventory(gameRoot);
                    manifestComplete =
                        inventoryAfter.Complete &&
                        string.Equals(
                            inventoryBefore.CanonicalKey,
                            inventoryAfter.CanonicalKey,
                            StringComparison.Ordinal) &&
                        manifest.ScanComplete;
                    controlComplete = manifestComplete && control.Complete;
                }
            }
            catch
            {
                manifestComplete = false;
                controlComplete = false;
            }

            var harmonyTopology = FairHarmonyTopologySha256(
                out var harmonyComplete);
            var assemblyTopology = FairLoadedAssemblyTopologySha256(
                out var assemblyComplete);
            var modHarmonyTopology = Sha256(
                FairFrame(
                    "schema", "mod-harmony-topology/1",
                    "mod-files", modFiles.Sha256,
                    "loaded-assemblies", assemblyTopology,
                    "harmony-patches", harmonyTopology));
            var runtimeTopology = Sha256(
                FairFrame(
                    "schema", "fair-runtime-topology/1",
                    "game-files", gameFiles.Sha256,
                    "mod-harmony", modHarmonyTopology,
                    "native-runtime", nativeRuntime.Sha256,
                    "content-addons", contentAddons.Sha256,
                    "freeze-profile", "parent-subcontext+normal-tick+late-tick-detached",
                    "dispatch-profile", "both-server-dispatch-queues-restored"));

            // The first qualification read remains byte-complete and race-safe.
            // Cache publication happens only if a fresh metadata/topology probe
            // exactly matches the probe captured before all byte and IL reads.
            var after = FairBuildRuntimeCacheProbe(gameRoot, bridgePath);
            var stable = before != null && before.Complete && after.Complete &&
                         string.Equals(before.Key, after.Key, StringComparison.Ordinal);
            if (!stable)
            {
                bridgeBinary.Complete = false;
                gameFiles.Complete = false;
                nativeRuntime.Complete = false;
                contentAddons.Complete = false;
                modFiles.Complete = false;
                manifestComplete = false;
                controlComplete = false;
                harmonyComplete = false;
                assemblyComplete = false;
            }
            return new FairRuntimeExpensiveBinding
            {
                ProbeKey = stable ? after.Key : null,
                BridgeBinary = bridgeBinary,
                GameFiles = gameFiles,
                NativeRuntime = nativeRuntime,
                ContentAddons = contentAddons,
                ModFiles = modFiles,
                RngManifestSha256 = manifest?.Sha256 ??
                                    Sha256("rng-manifest-unavailable"),
                RngManifestComplete = manifestComplete,
                RngControlSha256 = control?.Sha256 ??
                                   Sha256("rng-control-unavailable"),
                RngControlComplete = controlComplete,
                HarmonyTopology = harmonyTopology,
                HarmonyComplete = harmonyComplete,
                AssemblyTopology = assemblyTopology,
                AssemblyTopologyComplete = assemblyComplete,
                ModHarmonyTopology = modHarmonyTopology,
                RuntimeTopology = runtimeTopology
            };
        }

        private FairRuntimeCacheProbe FairBuildRuntimeCacheProbe(
            string gameRoot,
            string bridgePath)
        {
            lock (_fairRuntimeCacheLock)
            {
                _fairRuntimeMetadataRechecks = checked(
                    _fairRuntimeMetadataRechecks + 1L);
            }
            try
            {
                // Full stable byte binding is forced at Preflight and Open.  Once
                // a session owns that immutable-runtime lease, each RPC performs
                // this cheap complete path/file identity plus assembly/Harmony
                // topology recheck.  Deliberate filesystem mutation that restores
                // all identities is outside the local operator trust boundary;
                // it is not misrepresented as an adversarial byte proof.
                var bridgeRoot = Path.GetDirectoryName(Path.GetFullPath(bridgePath));
                var bridge = FairFileIdentityManifestKey(
                    new[] { bridgePath }, bridgeRoot, "bridge-binary/1");
                var game = FairFileIdentityManifestKey(
                    FairGameFiles(gameRoot), gameRoot, "game-files/1");
                var native = FairFileIdentityManifestKey(
                    FairNativeRuntimeFiles(gameRoot), gameRoot, "native-runtime/1");
                var content = FairFileIdentityManifestKey(
                    FairContentAddonFiles(gameRoot), gameRoot, "content-addons/1");
                var mods = FairFileIdentityManifestKey(
                    FairModFiles(gameRoot), gameRoot, "mods/1");
                var inventory = FairBuildRngAssemblyInventory(gameRoot);
                var harmony = FairHarmonyTopologySha256(out var harmonyComplete);
                var assemblies = FairLoadedAssemblyTopologySha256(
                    out var assemblyComplete);
                var complete = inventory.Complete &&
                               harmonyComplete && assemblyComplete;
                return new FairRuntimeCacheProbe
                {
                    Complete = complete,
                    Key = Sha256(
                        FairFrame(
                            "schema", "fair-runtime-cache-probe/1",
                            "bridge", bridge,
                            "game", game,
                            "native", native,
                            "content", content,
                            "mods", mods,
                            "rng-inventory", inventory.CanonicalKey,
                            "harmony", harmony,
                            "assemblies", assemblies))
                };
            }
            catch
            {
                return new FairRuntimeCacheProbe
                {
                    Complete = false,
                    Key = null
                };
            }
        }

        private long FairRuntimeLeaseGeneration()
        {
            lock (_fairRuntimeCacheLock)
                return _fairRuntimeLeaseGeneration;
        }

        private static string FairFileIdentityManifestKey(
            IEnumerable<string> selectedPaths,
            string root,
            string schema)
        {
            if (selectedPaths == null || string.IsNullOrWhiteSpace(root))
                throw new IOException("runtime cache manifest root is unavailable");
            var canonicalRoot = Path.GetFullPath(root)
                .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            var paths = selectedPaths
                .Where(path => !string.IsNullOrWhiteSpace(path))
                .Select(Path.GetFullPath)
                .Distinct(StringComparer.Ordinal)
                .OrderBy(path => path, StringComparer.Ordinal)
                .ToArray();
            if (paths.Length == 0)
                throw new IOException("runtime cache manifest selected no files");
            var builder = new System.Text.StringBuilder();
            AppendCanonicalHashPart(builder, "schema", schema);
            foreach (var path in paths)
            {
                var identity = FairCaptureFileIdentity(path, canonicalRoot);
                AppendCanonicalHashPart(
                    builder, "path", FairRelativePath(canonicalRoot, path));
                AppendCanonicalHashPart(
                    builder,
                    "length",
                    identity.Length.ToString(CultureInfo.InvariantCulture));
                AppendCanonicalHashPart(
                    builder,
                    "creation-utc-ticks",
                    identity.CreationTimeUtcTicks.ToString(CultureInfo.InvariantCulture));
                AppendCanonicalHashPart(
                    builder,
                    "last-write-utc-ticks",
                    identity.LastWriteTimeUtcTicks.ToString(CultureInfo.InvariantCulture));
                AppendCanonicalHashPart(
                    builder,
                    "attributes",
                    ((int)identity.Attributes).ToString(CultureInfo.InvariantCulture));
            }
            return Sha256(builder.ToString());
        }

        private object FairStochasticRuntimeCacheMetrics(JObject parameters)
        {
            FairRequireRequestBounds(
                parameters, "fair stochastic runtime cache metrics");
            RequireOnlyFields(
                parameters,
                "battle.sim.fair_stochastic_runtime_cache_metrics",
                "simulation_id");
            var record = RequireSimulation(parameters);
            ComputeFairRuntimeBinding(record);
            lock (_fairRuntimeCacheLock)
            {
                return new JObject
                {
                    ["schema"] = FairRuntimeCacheMetricsSchema,
                    ["cache_present"] = _fairRuntimeCache != null,
                    ["cache_hits"] = _fairRuntimeCacheHits,
                    ["cache_recomputes"] = _fairRuntimeCacheRecomputes,
                    ["metadata_topology_rechecks"] =
                        _fairRuntimeMetadataRechecks,
                    ["stable_double_hash_rebinds"] =
                        _fairRuntimeFullByteRebinds,
                    ["runtime_lease_generation"] =
                        _fairRuntimeLeaseGeneration
                };
            }
        }
    }
}
