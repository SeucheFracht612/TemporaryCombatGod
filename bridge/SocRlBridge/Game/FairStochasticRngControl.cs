using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using HarmonyLib;

namespace SocRlBridge.Game
{
    /// <summary>
    /// Enforces the RNG boundary while one fair stochastic sample is executing.
    ///
    /// UnityEngine.Random is controlled by the surrounding simulation transaction:
    /// the complete process state is replaced with the node-derived state before
    /// restore/step and restored on every exit.  System.Random needs an additional
    /// instance boundary because SoC uses both seeded and parameterless helpers.
    /// Every constructor reached in this scope is therefore reseeded from the
    /// secret node key, and every use must prove that the instance was constructed
    /// in the same scope.  The source constructor seed is never an input.
    ///
    /// Named helpers are admitted only when their scanned transitive RNG closure
    /// reaches one of those controlled channels.  Ambient/native entropy and
    /// Unity.Mathematics.Random currently have no inlining-safe controller; their
    /// exact managed callers receive a dormant prefix which throws only if that
    /// path is actually reached during a fair sample.  This makes irrelevant game
    /// and client code non-blocking without pretending an unsafe battle path is
    /// supported.
    /// </summary>
    internal static class FairStochasticRngControl
    {
        internal const string Schema = "soc-fair-stochastic-rng-control/1";
        internal const string HarmonyOwner =
            "dev.socrl.bridge.fair-stochastic-rng-control";
        internal const string UnitySandboxCallsiteId =
            "controller.unity_random_state_sandbox";
        internal const string InstanceSeedRewriteCallsiteId =
            "controller.instance_random_seed_rewrite";

        private const int QualificationTraceMaxRows = 4096;
        private const long QualificationTraceMaxExecutions = 1000000;

        private static readonly object InstallLock = new object();
        private static readonly Harmony Patcher = new Harmony(HarmonyOwner);
        private static readonly HashSet<string> InstalledPatchKeys =
            new HashSet<string>(StringComparer.Ordinal);
        private static readonly ConditionalWeakTable<System.Random, SystemRandomMarker>
            SystemRandomMarkers =
                new ConditionalWeakTable<System.Random, SystemRandomMarker>();

        [ThreadStatic]
        private static SampleScope _currentScope;

        [ThreadStatic]
        private static bool _internalSystemRandomConstruction;

        [ThreadStatic]
        private static QualificationTraceScope _currentQualificationTrace;

        [ThreadStatic]
        private static int _parameterlessSystemRandomConstructorDepth;

        [ThreadStatic]
        private static int _systemRandomUseDepth;

        private static string _activeManifestSha256;
        private static IReadOnlyDictionary<string,
            FairStochasticRngManifest.FairStochasticRngCallsite[]>
            _activeCallsitesByCaller =
                new Dictionary<string,
                    FairStochasticRngManifest.FairStochasticRngCallsite[]>(
                        StringComparer.Ordinal);
        private static FairStochasticRngControlResult _lastResult;
        private static long _nextScopeId;
        private static int _activeSampleCount;
        private static int _activeQualificationTraceCount;
        private static bool _installationSelfTest;

        private sealed class SystemRandomMarker
        {
            internal long ScopeId;
        }

        private sealed class ParameterlessConstructorPatchState
        {
            internal bool Scoped;
            internal bool Closed;
        }

        private sealed class SystemRandomUsePatchState
        {
            internal bool Entered;
            internal bool Closed;
        }

        internal sealed class QualificationTraceRow
        {
            internal string CallsiteId { get; }
            internal string Channel { get; }
            internal long Executions { get; private set; }
            internal long SandboxedExecutions { get; private set; }
            internal long SourceStreamExecutions { get; private set; }
            internal string ManifestSha256 { get; }

            internal QualificationTraceRow(
                string callsiteId,
                string channel,
                string manifestSha256)
            {
                CallsiteId = callsiteId;
                Channel = channel;
                ManifestSha256 = manifestSha256;
            }

            internal void Increment(
                long executions,
                long sandboxedExecutions,
                long sourceStreamExecutions)
            {
                Executions = checked(Executions + executions);
                SandboxedExecutions = checked(
                    SandboxedExecutions + sandboxedExecutions);
                SourceStreamExecutions = checked(
                    SourceStreamExecutions + sourceStreamExecutions);
            }

            internal QualificationTraceRow Clone()
            {
                var clone = new QualificationTraceRow(
                    CallsiteId, Channel, ManifestSha256);
                clone.Increment(
                    Executions, SandboxedExecutions, SourceStreamExecutions);
                return clone;
            }
        }

        internal sealed class QualificationTraceSnapshot
        {
            internal string PhaseId { get; }
            internal QualificationTraceRow[] Rows { get; }
            internal IReadOnlyDictionary<string, int> ChannelTotals { get; }

            internal QualificationTraceSnapshot(
                string phaseId,
                IEnumerable<QualificationTraceRow> rows)
            {
                PhaseId = phaseId;
                Rows = (rows ?? Array.Empty<QualificationTraceRow>())
                    .Select(row => row.Clone())
                    .OrderBy(row => row.CallsiteId, StringComparer.Ordinal)
                    .ToArray();
                var totals = new Dictionary<string, int>(StringComparer.Ordinal)
                {
                    ["unity_random"] = 0,
                    ["instance_random_seed"] = 0,
                    ["system_random"] = 0,
                    ["ambient_helper"] = 0
                };
                foreach (var row in Rows)
                {
                    if (!totals.ContainsKey(row.Channel))
                        throw new InvalidOperationException(
                            "Qualification trace contains an unknown RNG channel.");
                    totals[row.Channel] = checked(totals[row.Channel] + 1);
                }
                ChannelTotals = totals;
            }
        }

        /// <summary>
        /// Bounded controller-only aggregation for one qualification phase.
        /// Rows are created only by actual sample execution.  Drain returns and
        /// clears the current rows; Reset clears them without returning evidence.
        /// </summary>
        internal sealed class QualificationTraceScope : IDisposable
        {
            private readonly Dictionary<string, QualificationTraceRow> _rows =
                new Dictionary<string, QualificationTraceRow>(StringComparer.Ordinal);
            private bool _disposed;
            private long _executions;
            private readonly int _ownerThreadId;

            internal string PhaseId { get; }

            internal QualificationTraceScope(string phaseId)
            {
                if (string.IsNullOrWhiteSpace(phaseId) || phaseId.Length > 128)
                    throw new ArgumentException(
                        "Qualification RNG trace phase_id must contain 1..128 characters.",
                        nameof(phaseId));
                PhaseId = phaseId;
                _ownerThreadId =
                    System.Threading.Thread.CurrentThread.ManagedThreadId;
            }

            internal void Reset()
            {
                RequireOwnerAndIdle();
                _rows.Clear();
                _executions = 0;
            }

            internal QualificationTraceSnapshot Drain()
            {
                RequireOwnerAndIdle();
                var snapshot = new QualificationTraceSnapshot(
                    PhaseId, _rows.Values);
                _rows.Clear();
                _executions = 0;
                return snapshot;
            }

            internal void Record(
                string callsiteId,
                string channel,
                long executions,
                long sandboxedExecutions,
                long sourceStreamExecutions)
            {
                RequireOwner();
                if (!ReferenceEquals(_currentQualificationTrace, this) ||
                    _currentScope == null)
                    throw new InvalidOperationException(
                        "Qualification RNG evidence must be recorded inside its sample scope.");
                if (executions <= 0 || sandboxedExecutions < 0 ||
                    sourceStreamExecutions < 0 ||
                    sandboxedExecutions > executions ||
                    sourceStreamExecutions > executions)
                    throw new ArgumentOutOfRangeException(
                        nameof(executions),
                        "Qualification RNG counters are inconsistent.");
                var key = callsiteId + "|" + channel;
                if (!_rows.TryGetValue(key, out var row))
                {
                    if (_rows.Count >= QualificationTraceMaxRows)
                        throw new InvalidOperationException(
                            "Qualification RNG trace row bound exceeded.");
                    row = new QualificationTraceRow(
                        callsiteId, channel, _activeManifestSha256);
                    _rows.Add(key, row);
                }
                _executions = checked(_executions + executions);
                if (_executions > QualificationTraceMaxExecutions)
                    throw new InvalidOperationException(
                        "Qualification RNG trace execution bound exceeded.");
                row.Increment(
                    executions, sandboxedExecutions, sourceStreamExecutions);
            }

            public void Dispose()
            {
                if (_disposed) return;
                RequireOwnerAndIdle();
                if (!ReferenceEquals(_currentQualificationTrace, this))
                    throw new InvalidOperationException(
                        "Qualification RNG trace scope ownership changed.");
                _currentQualificationTrace = null;
                _disposed = true;
                try
                {
                    _rows.Clear();
                    _executions = 0;
                }
                finally
                {
                    ReleaseQualificationTraceLease();
                }
            }

            private void RequireOwnerAndIdle()
            {
                RequireOwner();
                if (_currentScope != null)
                    throw new InvalidOperationException(
                        "Qualification RNG trace cannot reset or drain during a sample.");
            }

            private void RequireOwner()
            {
                if (_disposed)
                    throw new ObjectDisposedException(nameof(QualificationTraceScope));
                if (_ownerThreadId !=
                    System.Threading.Thread.CurrentThread.ManagedThreadId)
                    throw new InvalidOperationException(
                        "Qualification RNG trace must stay on its owner thread.");
            }
        }

        internal sealed class FairStochasticRngControlResult
        {
            internal bool Complete { get; }
            internal string Sha256 { get; }
            internal int ControlledCallsites { get; }
            internal int RejectedCallsites { get; }
            internal string[] Issues { get; }

            internal FairStochasticRngControlResult(
                bool complete,
                string sha256,
                int controlledCallsites,
                int rejectedCallsites,
                IEnumerable<string> issues)
            {
                Complete = complete;
                Sha256 = sha256;
                ControlledCallsites = controlledCallsites;
                RejectedCallsites = rejectedCallsites;
                Issues = (issues ?? Array.Empty<string>())
                    .OrderBy(value => value, StringComparer.Ordinal)
                    .ToArray();
            }
        }

        internal sealed class SampleEvidence
        {
            internal int SystemRandomConstructors;
            internal int SystemRandomUses;
            internal int RejectedCallsiteEntries;

            internal SampleEvidence Clone()
            {
                return new SampleEvidence
                {
                    SystemRandomConstructors = SystemRandomConstructors,
                    SystemRandomUses = SystemRandomUses,
                    RejectedCallsiteEntries = RejectedCallsiteEntries
                };
            }
        }

        internal sealed class SampleScope : IDisposable
        {
            private byte[] _nodeKey;
            private bool _disposed;
            private int _systemConstructorIndex;

            internal long ScopeId { get; }
            internal SampleEvidence Evidence { get; } = new SampleEvidence();

            internal SampleScope(byte[] nodeKey)
            {
                if (nodeKey == null || nodeKey.Length != FairStochasticPrf.KeyBytes)
                    throw new ArgumentException(
                        "Fair stochastic node key must contain exactly 32 bytes.",
                        nameof(nodeKey));
                _nodeKey = (byte[])nodeKey.Clone();
                ScopeId = System.Threading.Interlocked.Increment(ref _nextScopeId);
                if (ScopeId <= 0)
                    throw new InvalidOperationException(
                        "Fair stochastic RNG scope identifier exhausted.");
            }

            internal int NextSystemRandomSeed()
            {
                if (_disposed || _nodeKey == null)
                    throw new ObjectDisposedException(nameof(SampleScope));
                var coordinate = checked(_systemConstructorIndex++);
                byte[] material = null;
                try
                {
                    material = FairStochasticPrf.DeriveRuntimeChannelSeed(
                        _nodeKey,
                        FairStochasticPrf.SystemRandomDomain,
                        coordinate);
                    var bits = ((uint)material[0] << 24) |
                               ((uint)material[1] << 16) |
                               ((uint)material[2] << 8) |
                               material[3];
                    Evidence.SystemRandomConstructors++;
                    return unchecked((int)bits);
                }
                finally
                {
                    FairStochasticPrf.Wipe(material);
                }
            }

            public void Dispose()
            {
                if (_disposed) return;
                if (!ReferenceEquals(_currentScope, this))
                    throw new InvalidOperationException(
                        "Fair stochastic RNG scopes must be disposed by their owner.");
                _currentScope = null;
                _disposed = true;
                try
                {
                    FairStochasticPrf.Wipe(_nodeKey);
                }
                finally
                {
                    _nodeKey = null;
                    ReleaseSampleLease();
                }
            }
        }

        internal static FairStochasticRngControlResult EnsureInstalled(
            FairStochasticRngManifest.FairStochasticRngManifestResult manifest)
        {
            if (manifest == null) throw new ArgumentNullException(nameof(manifest));
            lock (InstallLock)
            {
                if (_currentScope != null || _currentQualificationTrace != null ||
                    System.Threading.Volatile.Read(ref _activeSampleCount) != 0 ||
                    System.Threading.Volatile.Read(
                        ref _activeQualificationTraceCount) != 0)
                    throw new InvalidOperationException(
                        "RNG control cannot be rebound during a sample or qualification trace.");
                var issues = new List<string>();
                var controlled = new List<string>();
                var rejected = new List<string>();
                if (!manifest.ScanComplete)
                    issues.Add("rng_manifest_incomplete");

                try
                {
                    InstallSystemRandomController(manifest, issues);
                    InstallDerivedSystemRandomRejections(
                        manifest, rejected, issues);
                    BuildCallsiteControlPlan(
                        manifest, controlled, rejected, issues);
                    AuditRegisteredPlugins(manifest, issues);
                    AuditRelevantHarmonyPatches(manifest, issues);
                }
                catch (Exception ex)
                {
                    issues.Add("rng_control_install_exception:" +
                               (ex.GetType().FullName ?? ex.GetType().Name));
                }

                var canonical = CanonicalControlPayload(
                    manifest.Sha256, controlled, rejected, issues);
                var complete = manifest.ScanComplete && issues.Count == 0;
                if (complete)
                {
                    try
                    {
                        // Activate only for the self-test window after every patch
                        // has been installed.  Failure clears the activation below.
                        _activeManifestSha256 = manifest.Sha256;
                        _activeCallsitesByCaller = BuildRuntimeCallsiteIndex(manifest);
                        _installationSelfTest = true;
                        try { RunControllerSelfTest(); }
                        finally { _installationSelfTest = false; }
                    }
                    catch (Exception ex)
                    {
                        issues.Add("rng_control_self_test_failed:" +
                                   (ex.GetType().FullName ?? ex.GetType().Name));
                        complete = false;
                    }
                }

                if (!complete)
                {
                    _activeManifestSha256 = null;
                    _activeCallsitesByCaller =
                        new Dictionary<string,
                            FairStochasticRngManifest.FairStochasticRngCallsite[]>(
                                StringComparer.Ordinal);
                }
                canonical = CanonicalControlPayload(
                    manifest.Sha256, controlled, rejected, issues);
                _lastResult = new FairStochasticRngControlResult(
                    complete,
                    Sha256(canonical),
                    controlled.Count,
                    rejected.Count,
                    issues);
                return _lastResult;
            }
        }

        internal static SampleScope EnterSample(byte[] nodeKey)
        {
            lock (InstallLock)
            {
                if (string.IsNullOrWhiteSpace(_activeManifestSha256) ||
                    (!_installationSelfTest &&
                     (_lastResult == null || !_lastResult.Complete)))
                    throw new InvalidOperationException(
                        "Fair stochastic RNG control is not installed for the active runtime.");
                if (_currentScope != null)
                    throw new InvalidOperationException(
                        "Nested fair stochastic RNG scopes are forbidden.");
                if (System.Threading.Volatile.Read(ref _activeSampleCount) != 0)
                    throw new InvalidOperationException(
                        "Concurrent fair stochastic RNG samples are forbidden.");
                if (System.Threading.Volatile.Read(
                        ref _activeQualificationTraceCount) != 0 &&
                    _currentQualificationTrace == null)
                    throw new InvalidOperationException(
                        "A qualification RNG trace on another thread owns the controller.");
                var scope = new SampleScope(nodeKey);
                AcquireSampleLease();
                _currentScope = scope;
                return scope;
            }
        }

        internal static QualificationTraceScope BeginQualificationTrace(
            string phaseId)
        {
            lock (InstallLock)
            {
                if (string.IsNullOrWhiteSpace(_activeManifestSha256) ||
                    (!_installationSelfTest &&
                     (_lastResult == null || !_lastResult.Complete)))
                    throw new InvalidOperationException(
                        "Qualification RNG trace requires an active closed controller.");
                if (_currentScope != null)
                    throw new InvalidOperationException(
                        "Qualification RNG trace cannot begin during a sample.");
                if (_currentQualificationTrace != null)
                    throw new InvalidOperationException(
                        "Nested qualification RNG traces are forbidden.");
                if (System.Threading.Volatile.Read(ref _activeSampleCount) != 0 ||
                    System.Threading.Volatile.Read(
                        ref _activeQualificationTraceCount) != 0)
                    throw new InvalidOperationException(
                        "Qualification RNG traces require exclusive controller ownership.");
                var trace = new QualificationTraceScope(phaseId);
                AcquireQualificationTraceLease();
                _currentQualificationTrace = trace;
                return trace;
            }
        }

        private static void AcquireSampleLease()
        {
            if (System.Threading.Interlocked.CompareExchange(
                    ref _activeSampleCount, 1, 0) != 0)
                throw new InvalidOperationException(
                    "Fair stochastic RNG sample lease is already owned.");
        }

        private static void ReleaseSampleLease()
        {
            if (System.Threading.Interlocked.CompareExchange(
                    ref _activeSampleCount, 0, 1) != 1)
                throw new InvalidOperationException(
                    "Fair stochastic RNG sample lease ownership was lost.");
        }

        private static void AcquireQualificationTraceLease()
        {
            if (System.Threading.Interlocked.CompareExchange(
                    ref _activeQualificationTraceCount, 1, 0) != 0)
                throw new InvalidOperationException(
                    "Qualification RNG trace lease is already owned.");
        }

        private static void ReleaseQualificationTraceLease()
        {
            if (System.Threading.Interlocked.CompareExchange(
                    ref _activeQualificationTraceCount, 0, 1) != 1)
                throw new InvalidOperationException(
                    "Qualification RNG trace lease ownership was lost.");
        }

        /// <summary>
        /// Count a successful pre-deserialize replacement only after the exact
        /// typed/serialized readback has passed.  Merely opening a sample never
        /// creates this row.
        /// </summary>
        internal static void RecordInstanceRandomSeedRewrite()
        {
            RecordQualificationRow(
                InstanceSeedRewriteCallsiteId,
                "instance_random_seed",
                executions: 1,
                sandboxedExecutions: 1,
                sourceStreamExecutions: 0);
        }

        /// <summary>
        /// Count Unity RNG only when the caller observed that the installed
        /// node-derived cursor changed while executing/settling the action.
        /// Scope activation or state installation alone is deliberately not an
        /// execution.
        /// </summary>
        internal static void RecordUnityRandomSandboxExecution(
            bool cursorChanged)
        {
            if (!cursorChanged) return;
            RecordQualificationRow(
                UnitySandboxCallsiteId,
                "unity_random",
                executions: 1,
                sandboxedExecutions: 1,
                sourceStreamExecutions: 0);
        }

        private static void RecordQualificationRow(
            string callsiteId,
            string channel,
            long executions,
            long sandboxedExecutions,
            long sourceStreamExecutions)
        {
            var trace = _currentQualificationTrace;
            if (trace == null) return;
            trace.Record(
                callsiteId,
                channel,
                executions,
                sandboxedExecutions,
                sourceStreamExecutions);
        }

        private static IReadOnlyDictionary<string,
            FairStochasticRngManifest.FairStochasticRngCallsite[]>
            BuildRuntimeCallsiteIndex(
                FairStochasticRngManifest.FairStochasticRngManifestResult manifest)
        {
            return manifest.Callsites
                .GroupBy(
                    callsite => MethodKey(callsite.CallerMethod),
                    StringComparer.Ordinal)
                .ToDictionary(
                    group => group.Key,
                    group => group
                        .OrderBy(callsite => callsite.IlOffset)
                        .ToArray(),
                    StringComparer.Ordinal);
        }

        private static void InstallSystemRandomController(
            FairStochasticRngManifest.FairStochasticRngManifestResult manifest,
            ICollection<string> issues)
        {
            var constructors = typeof(System.Random).GetConstructors(
                BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            foreach (var constructor in constructors)
            {
                var parameters = constructor.GetParameters();
                if (parameters.Length == 0)
                {
                    PatchOnce(
                        constructor,
                        "system-random-parameterless-constructor",
                        prefix: Method(
                            nameof(SystemRandomParameterlessConstructorPrefix)),
                        postfix: Method(nameof(SystemRandomParameterlessConstructorPostfix)),
                        finalizer: Method(
                            nameof(SystemRandomParameterlessConstructorFinalizer)),
                        issues);
                }
                else if (parameters.Length == 1 &&
                         parameters[0].ParameterType == typeof(int))
                {
                    PatchOnce(
                        constructor,
                        "system-random-seeded-constructor",
                        Method(nameof(SystemRandomSeededConstructorPrefix)),
                        Method(nameof(SystemRandomSeededConstructorPostfix)),
                        null,
                        issues);
                }
                else
                {
                    issues.Add(
                        "unsupported_system_random_constructor:" +
                        MethodKey(constructor));
                }
            }

            var randomMethods = typeof(System.Random).GetMethods(
                    BindingFlags.Instance | BindingFlags.Public |
                    BindingFlags.NonPublic | BindingFlags.DeclaredOnly)
                .Where(IsSystemRandomOutputMethod)
                .Concat(manifest.Callsites
                    .Where(callsite => string.Equals(
                        callsite.Classification,
                        "system_random",
                        StringComparison.Ordinal))
                    .Select(callsite => callsite.CalleeMethod)
                    .Where(method => method != null && !method.IsConstructor))
                .Distinct()
                .ToArray();
            foreach (var method in randomMethods)
            {
                PatchOnce(
                    method,
                    "system-random-use",
                    Method(nameof(SystemRandomUsePrefix)),
                    Method(nameof(SystemRandomUsePostfix)),
                    Method(nameof(SystemRandomUseFinalizer)),
                    issues);
            }
        }

        private static bool IsSystemRandomOutputMethod(MethodInfo method)
        {
            if (method == null || method.IsStatic || method.IsAbstract ||
                method.ContainsGenericParameters)
                return false;
            var name = method.Name ?? string.Empty;
            return name.StartsWith("Next", StringComparison.Ordinal) ||
                   string.Equals(name, "Sample", StringComparison.Ordinal) ||
                   string.Equals(name, "InternalSample", StringComparison.Ordinal) ||
                   string.Equals(
                       name, "GetSampleForLargeRange", StringComparison.Ordinal);
        }

        private static void InstallDerivedSystemRandomRejections(
            FairStochasticRngManifest.FairStochasticRngManifestResult manifest,
            ICollection<string> rejected,
            ICollection<string> issues)
        {
            foreach (var type in manifest.DerivedSystemRandomTypes)
            {
                var methods = type.GetMethods(
                        BindingFlags.DeclaredOnly | BindingFlags.Instance |
                        BindingFlags.Static | BindingFlags.Public |
                        BindingFlags.NonPublic)
                    .Cast<MethodBase>()
                    .Concat(type.GetConstructors(
                        BindingFlags.DeclaredOnly | BindingFlags.Instance |
                        BindingFlags.Static | BindingFlags.Public |
                        BindingFlags.NonPublic))
                    .Concat(type.TypeInitializer == null
                        ? Array.Empty<MethodBase>()
                        : new MethodBase[] { type.TypeInitializer })
                    .Distinct()
                    .OrderBy(MethodKey, StringComparer.Ordinal)
                    .ToArray();
                rejected.Add(
                    "derived-system-random-type:" +
                    type.Module.ModuleVersionId.ToString("D") + ":" +
                    (type.FullName ?? type.Name ?? "<unnamed>"));
                foreach (var method in methods)
                {
                    if (method.IsAbstract) continue;
                    if (method.ContainsGenericParameters)
                    {
                        var guardCount = InstallRejectedEntryGuards(
                            method,
                            "derived-system-random-generic-entry",
                            manifest,
                            issues);
                        if (guardCount == 0)
                            issues.Add(
                                "derived_system_random_generic_uninstrumentable:" +
                                MethodKey(method));
                        continue;
                    }
                    PatchOnce(
                        method,
                        "derived-system-random-entry",
                        Method(nameof(RejectedCallsiteCallerPrefix)),
                        null,
                        null,
                        issues);
                }
            }
        }

        private static void BuildCallsiteControlPlan(
            FairStochasticRngManifest.FairStochasticRngManifestResult manifest,
            ICollection<string> controlled,
            ICollection<string> rejected,
            ICollection<string> issues)
        {
            var byCaller = manifest.Callsites
                .GroupBy(callsite => MethodKey(callsite.CallerMethod), StringComparer.Ordinal)
                .ToDictionary(
                    group => group.Key,
                    group => group.ToArray(),
                    StringComparer.Ordinal);
            var memo = new Dictionary<string, HelperAssessment>(StringComparer.Ordinal);

            foreach (var callsite in manifest.Callsites)
            {
                var assessment = AssessCallsite(
                    callsite, byCaller, memo, new HashSet<string>(StringComparer.Ordinal));
                if (assessment.Safe && assessment.HasControlledSink)
                {
                    controlled.Add(callsite.CanonicalKey + "|" + assessment.Profile);
                    continue;
                }

                var guardCount = InstallRejectedEntryGuards(
                    callsite.CallerMethod,
                    "rejected-callsite-caller",
                    manifest,
                    issues);
                rejected.Add(callsite.CanonicalKey + "|runtime-entry-guards:" +
                             guardCount.ToString(CultureInfo.InvariantCulture));
            }

            foreach (var hazard in manifest.Hazards)
            {
                var guardCount = InstallRejectedEntryGuards(
                    hazard.CallerMethod,
                    "unresolved-indirect-call-caller",
                    manifest,
                    issues);
                rejected.Add(hazard.CanonicalKey + "|runtime-entry-guards:" +
                             guardCount.ToString(CultureInfo.InvariantCulture));
            }
        }

        private static int InstallRejectedEntryGuards(
            MethodBase rejectedCaller,
            string profile,
            FairStochasticRngManifest.FairStochasticRngManifestResult manifest,
            ICollection<string> issues)
        {
            var targets = new Dictionary<string, MethodBase>(StringComparer.Ordinal);
            CollectRejectedEntryGuardTargets(
                rejectedCaller,
                manifest,
                targets,
                new HashSet<string>(StringComparer.Ordinal));
            foreach (var target in targets.Values)
            {
                PatchOnce(
                    target,
                    profile,
                    Method(nameof(RejectedCallsiteCallerPrefix)),
                    null,
                    null,
                    issues);
            }
            if (targets.Count == 0 && LooksBattleRelevant(rejectedCaller))
            {
                issues.Add(
                    "battle_rng_rejected_entry_uninstrumentable:" +
                    MethodKey(rejectedCaller));
            }
            return targets.Count;
        }

        private static void CollectRejectedEntryGuardTargets(
            MethodBase method,
            FairStochasticRngManifest.FairStochasticRngManifestResult manifest,
            IDictionary<string, MethodBase> targets,
            ISet<string> visiting)
        {
            if (method == null) return;
            var key = MethodKey(method);
            if (!visiting.Add(key)) return;
            try
            {
                if (!method.IsAbstract && !method.ContainsGenericParameters)
                {
                    targets[key] = method;
                    return;
                }

                var incoming = manifest.ManagedCalls
                    .Where(edge => string.Equals(
                        MethodKey(edge.CalleeMethod),
                        key,
                        StringComparison.Ordinal))
                    .ToArray();
                foreach (var edge in incoming)
                {
                    // ResolveMethod preserves a closed generic instantiation at a
                    // concrete caller. Patch that exact runtime body when possible;
                    // otherwise move the dormant guard one managed caller upward.
                    if (!edge.CalleeMethod.IsAbstract &&
                        !edge.CalleeMethod.ContainsGenericParameters)
                    {
                        targets[MethodKey(edge.CalleeMethod)] = edge.CalleeMethod;
                    }
                    else
                    {
                        CollectRejectedEntryGuardTargets(
                            edge.CallerMethod,
                            manifest,
                            targets,
                            visiting);
                    }
                }
            }
            finally
            {
                visiting.Remove(key);
            }
        }

        private sealed class HelperAssessment
        {
            internal bool Safe;
            internal bool HasControlledSink;
            internal string Profile;
        }

        private static HelperAssessment AssessCallsite(
            FairStochasticRngManifest.FairStochasticRngCallsite callsite,
            IReadOnlyDictionary<string, FairStochasticRngManifest.FairStochasticRngCallsite[]>
                byCaller,
            IDictionary<string, HelperAssessment> memo,
            ISet<string> visiting)
        {
            if (string.Equals(
                    callsite.InvocationKind,
                    "function_pointer",
                    StringComparison.Ordinal) ||
                string.Equals(
                    callsite.InvocationKind,
                    "virtual_function_pointer",
                    StringComparison.Ordinal) ||
                string.Equals(
                    callsite.InvocationKind,
                    "method_token",
                    StringComparison.Ordinal))
                return Rejected("indirect-rng-reference-rejected");
            if (ReferenceEquals(
                    callsite.CallerMethod.Module.Assembly,
                    typeof(FairStochasticRngControl).Assembly))
            {
                // Controller orchestration is byte-bound separately and is the
                // code that opens/closes this scope.  In particular its session
                // entropy and bookkeeping clocks run outside the sample scope;
                // patching an open generic outer transaction method would neither
                // guard the nested callback nor improve reachability evidence.
                return Controlled("byte-bound-bridge-controller-boundary");
            }
            switch (callsite.Classification)
            {
                case "unity_engine_random":
                    if (IsUnityRandomMutation(callsite.CalleeMethod))
                        return Rejected(
                            "unity-state-mutation-outside-controller-rejected");
                    return Controlled("unity-state-prf-sandbox");
                case "system_random":
                    if (!ReferenceEquals(
                            callsite.CalleeMethod?.DeclaringType,
                            typeof(System.Random)))
                        return Rejected(
                            "derived-system-random-provenance-unavailable");
                    if (!IsControlledSystemRandomMember(callsite.CalleeMethod))
                        return Rejected(
                            "system-random-factory-or-unknown-member-rejected");
                    return Controlled("system-random-node-prf-instance");
                case "unity_mathematics_random":
                    return Rejected("mathematics-random-inlining-safe-control-unavailable");
                case "ambient_entropy":
                    return Rejected("ambient-entropy-rejected");
                case "native_call_unclassified":
                    return Rejected("unclassified-native-call-rejected");
                case "random_named_type":
                case "random_named_member":
                    return AssessNamedHelper(
                        callsite.CalleeMethod, byCaller, memo, visiting);
                default:
                    return Rejected("unknown-rng-classification");
            }
        }

        private static bool IsUnityRandomMutation(MethodBase method)
        {
            var name = method?.Name ?? string.Empty;
            return string.Equals(name, "InitState", StringComparison.Ordinal) ||
                   name.StartsWith("set_", StringComparison.Ordinal);
        }

        private static bool IsControlledSystemRandomMember(MethodBase method)
        {
            if (method is ConstructorInfo constructor)
            {
                var parameters = constructor.GetParameters();
                return parameters.Length == 0 ||
                       (parameters.Length == 1 &&
                        parameters[0].ParameterType == typeof(int));
            }
            return method is MethodInfo output &&
                   IsSystemRandomOutputMethod(output);
        }

        private static HelperAssessment AssessNamedHelper(
            MethodBase method,
            IReadOnlyDictionary<string, FairStochasticRngManifest.FairStochasticRngCallsite[]>
                byCaller,
            IDictionary<string, HelperAssessment> memo,
            ISet<string> visiting)
        {
            var key = MethodKey(method);
            if (memo.TryGetValue(key, out var cached)) return cached;
            if (!visiting.Add(key))
            {
                // A recursion edge is not a source by itself.  The surrounding
                // strongly-connected walk must still discover a controlled sink.
                return new HelperAssessment
                {
                    Safe = true,
                    HasControlledSink = false,
                    Profile = "recursive-helper-edge"
                };
            }

            try
            {
                if (!byCaller.TryGetValue(key, out var nested) || nested.Length == 0)
                    return memo[key] = Rejected("named-helper-has-no-proven-rng-sink");

                var hasSink = false;
                foreach (var child in nested)
                {
                    var childAssessment = AssessCallsite(
                        child, byCaller, memo, visiting);
                    if (!childAssessment.Safe)
                        return memo[key] = Rejected(
                            "named-helper-reaches-" + childAssessment.Profile);
                    hasSink |= childAssessment.HasControlledSink;
                }
                return memo[key] = hasSink
                    ? Controlled("transitive-controlled-helper")
                    : Rejected("named-helper-cycle-has-no-proven-rng-sink");
            }
            finally
            {
                visiting.Remove(key);
            }
        }

        private static HelperAssessment Controlled(string profile)
        {
            return new HelperAssessment
            {
                Safe = true,
                HasControlledSink = true,
                Profile = profile
            };
        }

        private static HelperAssessment Rejected(string profile)
        {
            return new HelperAssessment
            {
                Safe = false,
                HasControlledSink = false,
                Profile = profile
            };
        }

        private static void AuditRegisteredPlugins(
            FairStochasticRngManifest.FairStochasticRngManifestResult manifest,
            ICollection<string> issues)
        {
            try
            {
                if (manifest == null)
                    throw new ArgumentNullException(nameof(manifest));
                var scannedModules = new HashSet<string>(
                    manifest.Assemblies.Select(module =>
                        module.AssemblyName + "|" + module.ModuleVersionId),
                    StringComparer.Ordinal);
                var chainloader = Type.GetType(
                    "BepInEx.Bootstrap.Chainloader, BepInEx", false)
                    ?? throw new TypeLoadException("BepInEx.Bootstrap.Chainloader");
                var property = chainloader.GetProperty(
                    "PluginInfos", BindingFlags.Public | BindingFlags.Static)
                    ?? throw new MissingMemberException(
                        chainloader.FullName, "PluginInfos");
                if (!(property.GetValue(null, null) is IDictionary plugins))
                    throw new InvalidOperationException(
                        "BepInEx plugin registry is unavailable.");
                foreach (DictionaryEntry entry in plugins)
                {
                    var instance = Member(entry.Value, "Instance");
                    var assembly = instance?.GetType().Assembly;
                    if (assembly == null)
                    {
                        issues.Add("registered_plugin_identity_unavailable");
                        continue;
                    }
                    if (assembly.IsDynamic)
                    {
                        issues.Add("registered_plugin_dynamic_assembly");
                        continue;
                    }
                    var assemblyName = assembly.GetName().Name ?? string.Empty;
                    foreach (var module in assembly.GetModules(false))
                    {
                        var key = assemblyName + "|" +
                                  module.ModuleVersionId.ToString("D")
                                      .ToLowerInvariant();
                        if (!scannedModules.Contains(key))
                            issues.Add(
                                "registered_plugin_module_not_scanned:" + key);
                    }
                }
            }
            catch (Exception ex)
            {
                issues.Add("registered_plugin_audit_failed:" +
                           (ex.GetType().FullName ?? ex.GetType().Name));
            }
        }

        private static void AuditRelevantHarmonyPatches(
            FairStochasticRngManifest.FairStochasticRngManifestResult manifest,
            ICollection<string> issues)
        {
            var relevant = new HashSet<string>(
                manifest.Callsites.SelectMany(callsite => new[]
                {
                    MethodKey(callsite.CallerMethod),
                    MethodKey(callsite.CalleeMethod)
                }),
                StringComparer.Ordinal);
            try
            {
                foreach (var original in Harmony.GetAllPatchedMethods())
                {
                    var info = Harmony.GetPatchInfo(original)
                        ?? throw new InvalidOperationException(
                            "Harmony returned no patch information.");
                    if (!relevant.Contains(MethodKey(original)) &&
                        !LooksBattleRelevant(original))
                        continue;
                    foreach (var category in new[]
                             {
                                 "Prefixes", "Postfixes", "Finalizers", "Transpilers"
                             })
                    {
                        if (!(Member(info, category) is IEnumerable patches))
                            throw new InvalidOperationException(
                                "Harmony patch category is unavailable: " + category);
                        foreach (var patch in patches)
                        {
                            var owner = Convert.ToString(
                                Member(patch, "owner") ?? Member(patch, "Owner"),
                                CultureInfo.InvariantCulture) ?? string.Empty;
                            var patchMethod =
                                Member(patch, "PatchMethod") as MethodBase;
                            var bridgeOwned = patchMethod?.Module?.Assembly != null &&
                                ReferenceEquals(
                                    patchMethod.Module.Assembly,
                                    typeof(FairStochasticRngControl).Assembly) &&
                                (string.Equals(
                                     owner,
                                     HarmonyOwner,
                                     StringComparison.Ordinal) ||
                                 string.Equals(
                                     owner,
                                     "dev.socrl.bridge.simulation-lifecycle",
                                     StringComparison.Ordinal));
                            if (!bridgeOwned)
                            {
                                issues.Add(
                                    "foreign_relevant_harmony_patch:" + category + ":" +
                                    MethodKey(original));
                            }
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                issues.Add("relevant_harmony_audit_failed:" +
                           (ex.GetType().FullName ?? ex.GetType().Name));
            }
        }

        private static bool LooksBattleRelevant(MethodBase method)
        {
            var name = method?.DeclaringType?.FullName ?? string.Empty;
            return name.IndexOf("Battle", StringComparison.Ordinal) >= 0 ||
                   name.IndexOf("Bacteria", StringComparison.Ordinal) >= 0 ||
                   name.IndexOf("Troop", StringComparison.Ordinal) >= 0 ||
                   name.IndexOf("Spell", StringComparison.Ordinal) >= 0 ||
                   string.Equals(name, "System.Random", StringComparison.Ordinal) ||
                   string.Equals(
                       name, "Unity.Mathematics.Random", StringComparison.Ordinal) ||
                   string.Equals(name, "UnityEngine.Random", StringComparison.Ordinal);
        }

        private static void PatchOnce(
            MethodBase original,
            string profile,
            MethodInfo prefix,
            MethodInfo postfix,
            MethodInfo finalizer,
            ICollection<string> issues)
        {
            if (original == null)
            {
                issues.Add("rng_guard_original_missing:" + profile);
                return;
            }
            if (original.IsAbstract || original.ContainsGenericParameters)
            {
                issues.Add("rng_guard_original_unpatchable:" + MethodKey(original));
                return;
            }
            var key = profile + "|" + MethodKey(original);
            if (InstalledPatchKeys.Contains(key)) return;
            try
            {
                Patcher.Patch(
                    original,
                    prefix: prefix == null
                        ? null
                        : new HarmonyMethod(prefix) { priority = Priority.First },
                    postfix: postfix == null
                        ? null
                        : new HarmonyMethod(postfix) { priority = Priority.Last },
                    finalizer: finalizer == null
                        ? null
                        : new HarmonyMethod(finalizer) { priority = Priority.Last });
                InstalledPatchKeys.Add(key);
            }
            catch (Exception ex)
            {
                issues.Add(
                    "rng_guard_patch_failed:" + MethodKey(original) + ":" +
                    (ex.GetType().FullName ?? ex.GetType().Name));
            }
        }

        private static MethodInfo Method(string name)
        {
            return typeof(FairStochasticRngControl).GetMethod(
                       name, BindingFlags.Static | BindingFlags.NonPublic)
                   ?? throw new MissingMethodException(
                       typeof(FairStochasticRngControl).FullName, name);
        }

        private static void SystemRandomSeededConstructorPrefix(
            ref int __0,
            out bool __state,
            MethodBase __originalMethod)
        {
            var scope = _currentScope;
            RejectCrossThreadSampleExecution(
                scope, "System.Random constructor");
            __state = scope != null && !_internalSystemRandomConstruction;
            if (__state)
            {
                if (_parameterlessSystemRandomConstructorDepth == 0)
                    ValidateAndTraceSystemRandomCallsite(__originalMethod);
                __0 = scope.NextSystemRandomSeed();
            }
        }

        private static void SystemRandomSeededConstructorPostfix(
            System.Random __instance,
            bool __state)
        {
            if (__state)
                MarkSystemRandom(__instance, RequireScope());
        }

        private static void SystemRandomParameterlessConstructorPrefix(
            out ParameterlessConstructorPatchState __state,
            MethodBase __originalMethod)
        {
            __state = new ParameterlessConstructorPatchState();
            RejectCrossThreadSampleExecution(
                _currentScope, "System.Random constructor");
            if (_currentScope == null || _internalSystemRandomConstruction) return;
            ValidateAndTraceSystemRandomCallsite(__originalMethod);
            __state.Scoped = true;
            _parameterlessSystemRandomConstructorDepth = checked(
                _parameterlessSystemRandomConstructorDepth + 1);
        }

        private static void SystemRandomParameterlessConstructorPostfix(
            System.Random __instance,
            ParameterlessConstructorPatchState __state)
        {
            var scope = _currentScope;
            try
            {
                if (scope == null || _internalSystemRandomConstruction ||
                    __state == null || !__state.Scoped)
                    return;
                if (IsSystemRandomOwnedBy(__instance, scope.ScopeId)) return;

                var seed = scope.NextSystemRandomSeed();
                System.Random template = null;
                _internalSystemRandomConstruction = true;
                try
                {
                    template = new System.Random(seed);
                    CopySystemRandomState(template, __instance);
                }
                finally
                {
                    _internalSystemRandomConstruction = false;
                }
                MarkSystemRandom(__instance, scope);
            }
            finally
            {
                CloseParameterlessConstructorState(__state);
            }
        }

        private static Exception SystemRandomParameterlessConstructorFinalizer(
            Exception __exception,
            ParameterlessConstructorPatchState __state)
        {
            CloseParameterlessConstructorState(__state);
            return __exception;
        }

        private static void CloseParameterlessConstructorState(
            ParameterlessConstructorPatchState state)
        {
            if (state == null || !state.Scoped || state.Closed) return;
            if (_parameterlessSystemRandomConstructorDepth <= 0)
                throw new InvalidOperationException(
                    "System.Random parameterless constructor guard underflowed.");
            _parameterlessSystemRandomConstructorDepth--;
            state.Closed = true;
        }

        private static void SystemRandomUsePrefix(
            System.Random __instance,
            MethodBase __originalMethod,
            out SystemRandomUsePatchState __state)
        {
            __state = new SystemRandomUsePatchState();
            if (__instance == null)
                throw new InvalidOperationException(
                    "System.Random RNG guard received no instance.");
            if (_internalSystemRandomConstruction) return;
            var scope = _currentScope;
            RejectCrossThreadSampleExecution(scope, "System.Random output");
            if (scope == null)
            {
                if (SystemRandomMarkers.TryGetValue(__instance, out _))
                    throw new InvalidOperationException(
                        "A fair-sample System.Random instance escaped its owner scope.");
                return;
            }
            if (!IsSystemRandomOwnedBy(__instance, scope.ScopeId))
                throw new InvalidOperationException(
                    "Fair stochastic sample reached a System.Random instance " +
                    "that was not constructed from this node's PRF stream.");
            if (_systemRandomUseDepth == 0)
                ValidateAndTraceSystemRandomCallsite(__originalMethod);
            _systemRandomUseDepth = checked(_systemRandomUseDepth + 1);
            __state.Entered = true;
            scope.Evidence.SystemRandomUses++;
        }

        private static void SystemRandomUsePostfix(
            SystemRandomUsePatchState __state)
        {
            CloseSystemRandomUseState(__state);
        }

        private static Exception SystemRandomUseFinalizer(
            Exception __exception,
            SystemRandomUsePatchState __state)
        {
            CloseSystemRandomUseState(__state);
            return __exception;
        }

        private static void CloseSystemRandomUseState(
            SystemRandomUsePatchState state)
        {
            if (state == null || !state.Entered || state.Closed) return;
            if (_systemRandomUseDepth <= 0)
                throw new InvalidOperationException(
                    "System.Random use guard underflowed.");
            _systemRandomUseDepth--;
            state.Closed = true;
        }

        private static void ValidateAndTraceSystemRandomCallsite(
            MethodBase sinkMethod)
        {
            // The global instance guard is the production hot path.  Expensive
            // managed-stack attribution is enabled only for an explicit bounded
            // qualification phase, where every emitted row must be executable
            // evidence rather than a static guess.
            if (_currentQualificationTrace == null) return;
            var callsite = ResolveExecutingManifestCallsite(sinkMethod);
            if (!string.Equals(
                    callsite.Classification,
                    "system_random",
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "System.Random runtime hook resolved a non-System.Random callsite.");
            RecordQualificationRow(
                callsite.CallsiteId,
                "system_random",
                executions: 1,
                sandboxedExecutions: 1,
                sourceStreamExecutions: 0);
        }

        /// <summary>
        /// Resolve the direct managed source call from the live stack to the
        /// build-bound manifest.  Harmony wrappers and generic instantiations are
        /// skipped by MVID+metadata-token identity.  Multiple identical calls in
        /// one method require a usable IL offset; ambiguity fails the sample.
        /// </summary>
        private static FairStochasticRngManifest.FairStochasticRngCallsite
            ResolveExecutingManifestCallsite(MethodBase sinkMethod)
        {
            if (sinkMethod == null)
                throw new ArgumentNullException(nameof(sinkMethod));
            var targets = new HashSet<string>(StringComparer.Ordinal)
            {
                MethodKey(sinkMethod)
            };
            var frames = new StackTrace(false).GetFrames();
            if (frames == null || frames.Length == 0)
                throw new InvalidOperationException(
                    "RNG runtime callsite stack is unavailable.");

            foreach (var frame in frames)
            {
                var method = frame?.GetMethod();
                if (method == null) continue;
                var callerKey = MethodKey(method);
                if (_activeCallsitesByCaller.TryGetValue(
                        callerKey, out var callerCallsites))
                {
                    var resolved = new Dictionary<string,
                        FairStochasticRngManifest.FairStochasticRngCallsite>(
                            StringComparer.Ordinal);
                    var candidates = new List<
                        FairStochasticRngManifest.FairStochasticRngCallsite>();
                    foreach (var candidate in callerCallsites)
                    {
                        var calleeKey = MethodKey(candidate.CalleeMethod);
                        FairStochasticRngManifest.FairStochasticRngCallsite sink;
                        if (targets.Contains(calleeKey))
                        {
                            sink = candidate;
                        }
                        else
                        {
                            sink = ResolveUniqueTransitiveSink(
                                candidate.CalleeMethod,
                                MethodKey(sinkMethod),
                                new HashSet<string>(StringComparer.Ordinal));
                            if (sink == null) continue;
                        }
                        candidates.Add(candidate);
                        resolved[candidate.CallsiteId] = sink;
                    }
                    if (candidates.Count != 0)
                    {
                        var selected = SelectRuntimeCallsite(
                            candidates.ToArray(), frame.GetILOffset());
                        // The first matched edge is the exact source invocation.
                        // Higher named-helper edges are provenance/path evidence,
                        // not additional RNG executions, so they are not counted.
                        return resolved[selected.CallsiteId];
                    }
                }
                targets.Add(callerKey);
            }
            throw new InvalidOperationException(
                "Fair stochastic sample reached a System.Random callsite absent " +
                "from the active build-bound manifest.");
        }

        private static FairStochasticRngManifest.FairStochasticRngCallsite
            ResolveUniqueTransitiveSink(
                MethodBase method,
                string sinkMethodKey,
                ISet<string> visiting)
        {
            var methodKey = MethodKey(method);
            if (!visiting.Add(methodKey)) return null;
            try
            {
                if (!_activeCallsitesByCaller.TryGetValue(
                        methodKey, out var nested))
                    return null;
                var matches = new Dictionary<string,
                    FairStochasticRngManifest.FairStochasticRngCallsite>(
                        StringComparer.Ordinal);
                foreach (var candidate in nested)
                {
                    if (string.Equals(
                            MethodKey(candidate.CalleeMethod),
                            sinkMethodKey,
                            StringComparison.Ordinal))
                    {
                        matches[candidate.CallsiteId] = candidate;
                        continue;
                    }
                    if (!string.Equals(
                            candidate.Classification,
                            "random_named_type",
                            StringComparison.Ordinal) &&
                        !string.Equals(
                            candidate.Classification,
                            "random_named_member",
                            StringComparison.Ordinal))
                        continue;
                    var transitive = ResolveUniqueTransitiveSink(
                        candidate.CalleeMethod, sinkMethodKey, visiting);
                    if (transitive != null)
                        matches[transitive.CallsiteId] = transitive;
                }
                if (matches.Count > 1)
                    throw new InvalidOperationException(
                        "Runtime helper path reaches multiple indistinguishable " +
                        "RNG callsites for the same source method.");
                return matches.Count == 1 ? matches.Values.Single() : null;
            }
            finally
            {
                visiting.Remove(methodKey);
            }
        }

        private static FairStochasticRngManifest.FairStochasticRngCallsite
            SelectRuntimeCallsite(
                IReadOnlyList<
                    FairStochasticRngManifest.FairStochasticRngCallsite> candidates,
                int frameIlOffset)
        {
            if (candidates == null || candidates.Count == 0)
                throw new ArgumentException(
                    "At least one RNG callsite candidate is required.",
                    nameof(candidates));
            if (candidates.Count == 1) return candidates[0];
            if (frameIlOffset < 0)
                throw new InvalidOperationException(
                    "RNG runtime callsite is ambiguous and the stack has no IL offset.");

            var beforeOrAt = candidates
                .Where(candidate => candidate.IlOffset <= frameIlOffset)
                .OrderByDescending(candidate => candidate.IlOffset)
                .ToArray();
            if (beforeOrAt.Length == 0)
                throw new InvalidOperationException(
                    "RNG runtime callsite IL offset precedes every manifest candidate.");
            var nearestOffset = beforeOrAt[0].IlOffset;
            var nearest = beforeOrAt
                .Where(candidate => candidate.IlOffset == nearestOffset)
                .ToArray();
            if (nearest.Length != 1)
                throw new InvalidOperationException(
                    "RNG runtime callsite IL offset does not identify one manifest edge.");
            return nearest[0];
        }

        private static void RejectedCallsiteCallerPrefix(MethodBase __originalMethod)
        {
            var scope = _currentScope;
            RejectCrossThreadSampleExecution(
                scope, "rejected RNG/entropy caller");
            if (scope == null) return;
            scope.Evidence.RejectedCallsiteEntries++;
            throw new InvalidOperationException(
                "Fair stochastic sample reached an RNG/entropy callsite without " +
                "an inlining-safe node-derived controller: " + MethodKey(__originalMethod));
        }

        private static void RejectCrossThreadSampleExecution(
            SampleScope threadScope,
            string channel)
        {
            if (threadScope == null &&
                System.Threading.Volatile.Read(ref _activeSampleCount) != 0)
                throw new InvalidOperationException(
                    "Fair stochastic sample reached " + channel +
                    " on a thread outside the exclusive RNG owner scope.");
        }

        private static SampleScope RequireScope()
        {
            return _currentScope ?? throw new InvalidOperationException(
                "Fair stochastic RNG callback ran without an owner scope.");
        }

        private static void MarkSystemRandom(
            System.Random random,
            SampleScope scope)
        {
            if (random == null || scope == null)
                throw new ArgumentNullException(
                    random == null ? nameof(random) : nameof(scope));
            SystemRandomMarkers.Remove(random);
            SystemRandomMarkers.Add(
                random, new SystemRandomMarker { ScopeId = scope.ScopeId });
        }

        private static bool IsSystemRandomOwnedBy(
            System.Random random,
            long scopeId)
        {
            return random != null &&
                   SystemRandomMarkers.TryGetValue(random, out var marker) &&
                   marker.ScopeId == scopeId;
        }

        private static void CopySystemRandomState(
            System.Random source,
            System.Random destination)
        {
            if (source == null || destination == null)
                throw new ArgumentNullException(
                    source == null ? nameof(source) : nameof(destination));
            var fields = new List<FieldInfo>();
            for (var type = typeof(System.Random);
                 type != null && type != typeof(object);
                 type = type.BaseType)
            {
                fields.AddRange(type.GetFields(
                    BindingFlags.Instance | BindingFlags.Public |
                    BindingFlags.NonPublic | BindingFlags.DeclaredOnly));
            }
            if (fields.Count == 0)
                throw new InvalidOperationException(
                    "System.Random exposes no state fields for parameterless reseeding.");
            foreach (var field in fields)
            {
                var value = field.GetValue(source);
                if (value is Array array)
                    value = array.Clone();
                field.SetValue(destination, value);
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void RunControllerSelfTest()
        {
            var keyA = Enumerable.Range(0, FairStochasticPrf.KeyBytes)
                .Select(index => checked((byte)(index + 1)))
                .ToArray();
            var keyB = Enumerable.Range(0, FairStochasticPrf.KeyBytes)
                .Select(index => checked((byte)(255 - index)))
                .ToArray();
            try
            {
                using (var trace = BeginQualificationTrace(
                           "rng-control-installation-self-test"))
                {
                    trace.Reset();
                    var first = SelfTestSequence(keyA, 7, parameterless: false);
                    var second = SelfTestSequence(
                        keyA, int.MinValue, parameterless: false);
                    var unseededFirst = SelfTestSequence(
                        keyA, 0, parameterless: true);
                    var unseededSecond = SelfTestSequence(
                        keyA, 1234, parameterless: true);
                    var otherNode = SelfTestSequence(
                        keyB, 7, parameterless: false);
                    if (!first.SequenceEqual(second) ||
                        !unseededFirst.SequenceEqual(unseededSecond) ||
                        first.SequenceEqual(otherNode))
                        throw new InvalidOperationException(
                            "System.Random node-derived reseeding self-test failed.");

                    var outside = new System.Random(123);
                    using (EnterSample(keyA))
                    {
                        var rejected = false;
                        try { outside.Next(); }
                        catch (InvalidOperationException) { rejected = true; }
                        if (!rejected)
                            throw new InvalidOperationException(
                                "Pre-scope System.Random instance was not rejected.");
                    }

                    var evidence = trace.Drain();
                    if (evidence.Rows.Length == 0 ||
                        evidence.Rows.Any(row =>
                            !string.Equals(
                                row.Channel,
                                "system_random",
                                StringComparison.Ordinal) ||
                            row.Executions <= 0 ||
                            row.SandboxedExecutions != row.Executions ||
                            row.SourceStreamExecutions != 0))
                        throw new InvalidOperationException(
                            "System.Random executable callsite trace self-test failed.");
                }
            }
            finally
            {
                FairStochasticPrf.Wipe(keyA);
                FairStochasticPrf.Wipe(keyB);
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static int[] SelfTestSequence(
            byte[] nodeKey,
            int sourceSeed,
            bool parameterless)
        {
            using (EnterSample(nodeKey))
            {
                var random = parameterless
                    ? new System.Random()
                    : new System.Random(sourceSeed);
                return new[] { random.Next(), random.Next(), random.Next() };
            }
        }

        private static string CanonicalControlPayload(
            string manifestSha256,
            IEnumerable<string> controlled,
            IEnumerable<string> rejected,
            IEnumerable<string> issues)
        {
            var builder = new StringBuilder();
            Frame(builder, "schema", Schema);
            Frame(builder, "manifest", manifestSha256 ?? string.Empty);
            Frame(builder, "unity", "complete-state-prf-sandbox");
            Frame(builder, "system-random", "constructor-prf-reseed+scope-instance-guard");
            Frame(builder, "mathematics-random", "caller-entry-rejected");
            Frame(builder, "ambient-entropy", "caller-entry-rejected");
            Frame(builder, "harmony-owner", HarmonyOwner);
            Frame(builder, "sample-lease", "exclusive-process-wide");
            Frame(builder, "cross-thread-rng", "reject-outside-owner-scope");
            Frame(builder, "runtime-callsite-id", "sha256-of-manifest-canonical-key");
            Frame(builder, "runtime-callsite-resolution",
                "managed-stack-mvid-token-il-offset+unique-transitive-sink");
            Frame(builder, "qualification-trace",
                "actual-executed-distinct-rows-reset-drain");
            Frame(builder, "qualification-trace-unity-callsite",
                UnitySandboxCallsiteId);
            Frame(builder, "qualification-trace-instance-callsite",
                InstanceSeedRewriteCallsiteId);
            Frame(builder, "qualification-trace-max-rows",
                QualificationTraceMaxRows.ToString(CultureInfo.InvariantCulture));
            Frame(builder, "qualification-trace-max-executions",
                QualificationTraceMaxExecutions.ToString(CultureInfo.InvariantCulture));
            foreach (var value in (controlled ?? Array.Empty<string>())
                         .OrderBy(item => item, StringComparer.Ordinal))
                Frame(builder, "controlled", value);
            foreach (var value in (rejected ?? Array.Empty<string>())
                         .OrderBy(item => item, StringComparer.Ordinal))
                Frame(builder, "rejected", value);
            foreach (var value in (issues ?? Array.Empty<string>())
                         .OrderBy(item => item, StringComparer.Ordinal))
                Frame(builder, "issue", value);
            return builder.ToString();
        }

        private static object Member(object target, string name)
        {
            if (target == null || string.IsNullOrEmpty(name)) return null;
            var type = target.GetType();
            var property = type.GetProperty(
                name, BindingFlags.Instance | BindingFlags.Public |
                      BindingFlags.NonPublic);
            if (property != null) return property.GetValue(target, null);
            var field = type.GetField(
                name, BindingFlags.Instance | BindingFlags.Public |
                      BindingFlags.NonPublic);
            return field?.GetValue(target);
        }

        private static string MethodKey(MethodBase method)
        {
            if (method == null) return "<missing>";
            try
            {
                return method.Module.ModuleVersionId.ToString("D") + ":" +
                       method.MetadataToken.ToString("x8", CultureInfo.InvariantCulture);
            }
            catch
            {
                return (method.DeclaringType?.AssemblyQualifiedName ?? "<global>") +
                       ":" + (method.Name ?? "<unnamed>");
            }
        }

        private static void Frame(StringBuilder builder, string label, string value)
        {
            builder.Append(Encoding.UTF8.GetByteCount(label).ToString(
                CultureInfo.InvariantCulture));
            builder.Append(':');
            builder.Append(label);
            builder.Append(Encoding.UTF8.GetByteCount(value).ToString(
                CultureInfo.InvariantCulture));
            builder.Append(':');
            builder.Append(value);
        }

        private static string Sha256(string value)
        {
            using (var sha = SHA256.Create())
            {
                var digest = sha.ComputeHash(Encoding.UTF8.GetBytes(value));
                return string.Concat(digest.Select(octet => octet.ToString(
                    "x2", CultureInfo.InvariantCulture)));
            }
        }
    }
}
