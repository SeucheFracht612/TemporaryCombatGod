using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private sealed class FairRngAssemblyInventory
        {
            public bool Complete;
            public Assembly[] Assemblies;
            public string CanonicalKey;
        }

        /// <summary>
        /// Select the complete execution closure rooted in first-party game code,
        /// this bridge, registered BepInEx plugins, and every Harmony participant.
        /// Arbitrary unrelated assemblies loaded by the CLR are not evidence that
        /// they are battle-reachable. Dynamic code still fails closed whenever it
        /// is a selected plugin, patch participant, or transitive dependency.
        /// </summary>
        private static FairRngAssemblyInventory FairBuildRngAssemblyInventory(
            string gameRoot)
        {
            var selected = new HashSet<Assembly>();
            var complete = true;
            Assembly[] loaded;
            try
            {
                loaded = AppDomain.CurrentDomain.GetAssemblies();
            }
            catch
            {
                return FairUnavailableRngAssemblyInventory();
            }

            foreach (var assembly in loaded)
            {
                if (assembly == null)
                    return FairUnavailableRngAssemblyInventory();
                if (!assembly.IsDynamic &&
                    FairStochasticRngManifest.IsLoadedSocGameAssembly(assembly))
                    selected.Add(assembly);
            }
            selected.Add(typeof(ReflectionSocGameAdapter).Assembly);

            try
            {
                var pluginRoot = Path.GetFullPath(
                        Path.Combine(gameRoot ?? string.Empty, "BepInEx", "plugins"))
                    .TrimEnd(
                        Path.DirectorySeparatorChar,
                        Path.AltDirectorySeparatorChar);
                foreach (var assembly in loaded)
                {
                    var location = SafeAssemblyLocation(assembly);
                    if (string.IsNullOrWhiteSpace(location)) continue;
                    var canonical = Path.GetFullPath(location);
                    if (FairPathIsWithin(pluginRoot, canonical))
                        selected.Add(assembly);
                }
            }
            catch
            {
                complete = false;
            }

            if (!FairAddRegisteredBepInExPluginAssemblies(selected))
                complete = false;
            if (!FairAddHarmonyParticipantAssemblies(selected))
                complete = false;
            if (!FairCloseRngAssemblyDependencies(selected, loaded))
                complete = false;
            var assemblies = selected
                .Where(assembly => assembly != null)
                .OrderBy(FairRuntimeAssemblyKey, StringComparer.Ordinal)
                .ToArray();
            if (assemblies.Length == 0)
                complete = false;
            return new FairRngAssemblyInventory
            {
                Complete = complete,
                Assemblies = assemblies,
                CanonicalKey = string.Join(
                    "\n", assemblies.Select(FairRuntimeAssemblyKey))
            };
        }

        private static bool FairAddRegisteredBepInExPluginAssemblies(
            ISet<Assembly> selected)
        {
            try
            {
                var chainloader = Type.GetType(
                    "BepInEx.Bootstrap.Chainloader, BepInEx", false);
                if (chainloader == null) return false;
                var property = chainloader.GetProperty(
                    "PluginInfos",
                    BindingFlags.Public | BindingFlags.Static);
                if (!(property?.GetValue(null, null) is IDictionary plugins))
                    return false;
                foreach (DictionaryEntry entry in plugins)
                {
                    var instance = ProbeTryMember(entry.Value, "Instance");
                    var assembly = instance?.GetType().Assembly;
                    if (assembly == null || assembly.IsDynamic) return false;
                    selected.Add(assembly);
                }
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static bool FairAddHarmonyParticipantAssemblies(
            ISet<Assembly> selected)
        {
            try
            {
                var harmonyType = Type.GetType(
                    "HarmonyLib.Harmony, 0Harmony", false);
                if (harmonyType == null) return false;
                var allPatched = harmonyType.GetMethod(
                    "GetAllPatchedMethods",
                    BindingFlags.Public | BindingFlags.Static);
                var getPatchInfo = harmonyType.GetMethod(
                    "GetPatchInfo",
                    BindingFlags.Public | BindingFlags.Static,
                    null,
                    new[] { typeof(MethodBase) },
                    null);
                if (allPatched == null || getPatchInfo == null ||
                    !(allPatched.Invoke(null, null) is IEnumerable methods))
                    return false;
                foreach (var original in methods.Cast<object>().OfType<MethodBase>())
                {
                    if (original.Module?.Assembly == null ||
                        original.Module.Assembly.IsDynamic) return false;
                    // Framework originals (notably the controller's dormant
                    // System.Random hooks) are known channel endpoints, not
                    // additional application execution roots.  Their effective
                    // patches are still fully bound by the Harmony topology.
                    var originalAssembly = original.Module.Assembly;
                    var originalAssemblyName =
                        originalAssembly.GetName().Name ?? string.Empty;
                    if (!FairIsImmutableFrameworkAssembly(originalAssemblyName))
                        selected.Add(originalAssembly);
                    var patchInfo = getPatchInfo.Invoke(null, new object[] { original });
                    if (patchInfo == null) return false;
                    foreach (var category in new[]
                             {
                                 "Prefixes", "Postfixes", "Finalizers", "Transpilers"
                             })
                    {
                        if (!(ProbeTryMember(patchInfo, category) is IEnumerable patches))
                            return false;
                        foreach (var patch in patches)
                        {
                            var patchMethod = ProbeTryMember(
                                patch, "PatchMethod") as MethodBase;
                            if (patchMethod?.Module?.Assembly == null ||
                                patchMethod.Module.Assembly.IsDynamic) return false;
                            selected.Add(patchMethod.Module.Assembly);
                        }
                    }
                }
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static bool FairCloseRngAssemblyDependencies(
            ISet<Assembly> selected,
            IEnumerable<Assembly> loadedAssemblies)
        {
            try
            {
                var loadedByName = (loadedAssemblies ?? Array.Empty<Assembly>())
                    .Where(assembly => assembly != null)
                    .GroupBy(
                        assembly => assembly.GetName().Name ?? string.Empty,
                        StringComparer.Ordinal)
                    .ToDictionary(
                        group => group.Key,
                        group => group.ToArray(),
                        StringComparer.Ordinal);
                var pending = new Queue<Assembly>(selected);
                var visited = new HashSet<Assembly>();
                while (pending.Count != 0)
                {
                    var assembly = pending.Dequeue();
                    if (assembly == null || !visited.Add(assembly)) continue;
                    if (assembly.IsDynamic) return false;
                    AssemblyName[] references;
                    try
                    {
                        references = assembly.GetReferencedAssemblies();
                    }
                    catch
                    {
                        return false;
                    }
                    foreach (var reference in references)
                    {
                        var name = reference?.Name ?? string.Empty;
                        if (FairIsImmutableFrameworkAssembly(name)) continue;
                        // An unloaded reference cannot execute in this runtime
                        // snapshot. A later lazy load changes loaded-assembly
                        // topology and forces a new bind before another session
                        // operation. Loaded ambiguity or dynamic code is unsafe.
                        if (!loadedByName.TryGetValue(name, out var matches))
                            continue;
                        if (matches.Length != 1 || matches[0].IsDynamic)
                            return false;
                        if (selected.Add(matches[0]))
                            pending.Enqueue(matches[0]);
                    }
                }
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static bool FairIsImmutableFrameworkAssembly(string name)
        {
            if (string.IsNullOrWhiteSpace(name)) return false;
            return string.Equals(name, "mscorlib", StringComparison.Ordinal) ||
                   string.Equals(name, "netstandard", StringComparison.Ordinal) ||
                   string.Equals(name, "System", StringComparison.Ordinal) ||
                   name.StartsWith("System.", StringComparison.Ordinal) ||
                   string.Equals(name, "Microsoft.CSharp", StringComparison.Ordinal) ||
                   string.Equals(name, "Microsoft.Win32.Primitives", StringComparison.Ordinal) ||
                   string.Equals(name, "Mono.Security", StringComparison.Ordinal) ||
                   string.Equals(name, "UnityEngine", StringComparison.Ordinal) ||
                   name.StartsWith("UnityEngine.", StringComparison.Ordinal) ||
                   name.StartsWith("Unity.", StringComparison.Ordinal);
        }

        private static FairRngAssemblyInventory FairUnavailableRngAssemblyInventory()
        {
            return new FairRngAssemblyInventory
            {
                Complete = false,
                Assemblies = Array.Empty<Assembly>(),
                CanonicalKey = string.Empty
            };
        }

        private static bool FairPathIsWithin(string root, string path)
        {
            if (string.IsNullOrWhiteSpace(root) || string.IsNullOrWhiteSpace(path))
                return false;
            return string.Equals(root, path, StringComparison.Ordinal) ||
                   path.StartsWith(
                       root + Path.DirectorySeparatorChar,
                       StringComparison.Ordinal);
        }

        private static string FairRuntimeAssemblyKey(Assembly assembly)
        {
            try
            {
                var modules = assembly.GetModules(false)
                    .OrderBy(module => module.Name, StringComparer.Ordinal)
                    .Select(module =>
                        (module.Name ?? string.Empty) + "|" +
                        module.ModuleVersionId.ToString("D"));
                return (assembly.FullName ?? string.Empty) + "|" +
                       string.Join(",", modules);
            }
            catch
            {
                return (assembly?.FullName ?? string.Empty) +
                       "|identity-unavailable";
            }
        }
    }
}
