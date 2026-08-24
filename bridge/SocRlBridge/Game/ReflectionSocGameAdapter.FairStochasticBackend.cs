using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string FairSessionOpenRequestSchema =
            "soc-fair-stochastic-session-open-request/1";
        private const string FairSessionOpenSchema =
            "soc-fair-stochastic-session-open/1";
        private const string FairSessionSchema = "soc-fair-stochastic-session/1";
        private const string FairSessionReleaseRequestSchema =
            "soc-fair-stochastic-session-release-request/1";
        private const string FairSessionReleaseSchema =
            "soc-fair-stochastic-session-release/1";
        private const string FairBranchRequestSchema =
            "soc-fair-stochastic-branch-request/1";
        private const string FairBranchCommitRequestSchema =
            "soc-fair-stochastic-branch-commit-request/1";
        private const string FairBranchCommitSchema =
            "soc-fair-stochastic-branch-commit/1";
        private const string FairBranchRollbackRequestSchema =
            "soc-fair-stochastic-branch-rollback-request/1";
        private const string FairBranchRollbackSchema =
            "soc-fair-stochastic-branch-rollback/1";
        private const string FairContinuationSchema =
            "soc-stochastic-continuation/1";
        private const string FairContinuationReferenceRequestSchema =
            "soc-stochastic-continuation-reference-request/1";
        private const string FairContinuationObservationSchema =
            "soc-stochastic-continuation-observation/1";
        private const string FairContinuationLegalActionsSchema =
            "soc-stochastic-continuation-legal-actions/1";
        private const string FairContinuationReleaseRequestSchema =
            "soc-stochastic-continuation-release-request/1";
        private const string FairContinuationReleaseSchema =
            "soc-stochastic-continuation-release/1";
        private const string FairLifecycleMetricsSchema =
            "soc-fair-stochastic-lifecycle-metrics/1";

        private const string FairSessionIdPrefix = "socrl-fair-session-";
        private const string FairSessionTokenPrefix =
            "socrl-fair-session-claim-";
        private const string FairRequestTokenPrefix =
            "socrl-fair-request-claim-";
        private const string FairSampleSetIdPrefix =
            "socrl-fair-sample-set-";
        private const string FairContinuationIdPrefix =
            "socrl-fair-continuation-";
        private const string FairLineageIdPrefix = "socrl-fair-lineage-";
        private const string FairMechanism = "independent_continuation_samples";
        private const string FairCheckpointByteAccounting =
            "conservative_retained_bytes_v2";

        private const int FairMaxSessionsPerSimulation = 4;
        private const int FairMaxActionsPerBranch = 32;
        private const int FairMaxSamplesPerAction = 32;
        private const int FairMaxOutcomesPerCall = 32;
        private const int FairMaxContinuationsPerSession = 1024;
        private const int FairMaxContinuationsPerSimulation = 2048;
        private const int FairMaxContinuationDepth = 128;
        private const int FairMaxReleaseBatch = 256;
        private const long FairMaxCheckpointBytes = 4L * 1024L * 1024L;
        private const long FairMaxCheckpointBytesPerSession = 256L * 1024L * 1024L;
        private const long FairMaxCheckpointBytesPerSimulation = 512L * 1024L * 1024L;
        private const int FairMaxRequestLedgerEntriesPerSession = 4096;
        private const long FairMaxRequestLedgerBytesPerSession =
            256L * 1024L * 1024L;
        private const int FairMaxRequestTombstonesPerSession = 8192;
        private const int FairMaxSessionTombstonesPerSimulation = 4096;
        private const int FairMaxContinuationTombstonesPerSession = 8192;
        private const int FairMaxFrameQualificationTerminalResultsPerSimulation = 32;
        private const int FairMaxInflightPerSession = 1;
        private const int FairMaxRequestBytes = 1024 * 1024;
        private const int FairMaxResponseBytes = 64 * 1024 * 1024;
        private const int FairMaxWireDepth = 48;
        private const int FairMaxWireNodes = 250000;

        private readonly Dictionary<string, FairSimulationLifecycle>
            _fairSimulationLifecycles =
                new Dictionary<string, FairSimulationLifecycle>(StringComparer.Ordinal);

        private sealed class FairSimulationLifecycle
        {
            public readonly Dictionary<string, FairSessionRecord> Sessions =
                new Dictionary<string, FairSessionRecord>(StringComparer.Ordinal);
            public readonly BoundedSecretOwnerTombstoneCache SessionTombstones =
                new BoundedSecretOwnerTombstoneCache(
                    FairMaxSessionTombstonesPerSimulation);
            public readonly BoundedHashedOwnerResultCache
                FrameQualificationTerminalResults =
                    new BoundedHashedOwnerResultCache(
                        FairMaxFrameQualificationTerminalResultsPerSimulation);
            public FairQualificationFrameLeaseRecord FrameQualificationLease;
            public int HighWaterActiveFrameQualificationLeases;
            public long FrameQualificationAuthorityMismatchRejections;
            public long ActiveCheckpointBytes;
            public int HighWaterActiveSessions;
            public int HighWaterActiveContinuations;
            public long HighWaterCheckpointBytes;
            public int HighWaterInflightOperations;
            public long CompactedTerminalRequestCount;
            public long TotalBranchRequests;
            public long TotalSamples;
            public long OwnershipMismatchRejections;
            public int HighWaterRequestTombstones;
            public int HighWaterContinuationTombstones;
            public long ReleasedRequestTombstoneInsertions;
            public long ReleasedRequestTombstoneEvictions;
            public long ReleasedRequestAlreadyAbsentHits;
            public long ReleasedRequestAuthorityMismatchRejects;
            public long ReleasedContinuationTombstoneInsertions;
            public long ReleasedContinuationTombstoneEvictions;
            public long ReleasedContinuationAlreadyAbsentHits;
            public long ReleasedContinuationAuthorityMismatchRejects;
        }

        private sealed class FairSessionRecord
        {
            public string SimulationId;
            public string SessionId;
            public byte[] SessionCapability;
            public string LineageId;
            public int SessionIndex;
            public string SamplingMode;
            public byte[] RootLineageKey;
            public SnapshotRecord RootState;
            public long RootCheckpointBytes;
            public string RuntimeIdentitySha256;
            public string RuntimeBindingEpoch;
            public string PreflightId;
            public string RootStateBindingSha256;
            public string AuthorizationReferenceSha256;
            public string QualificationEvidenceSha256;
            public string OpenFingerprintSha256;
            public JObject Runtime;
            public JObject Descriptor;
            public readonly Dictionary<string, FairContinuationRecord> Continuations =
                new Dictionary<string, FairContinuationRecord>(StringComparer.Ordinal);
            public readonly Dictionary<string, FairRequestRecord> RequestLedger =
                new Dictionary<string, FairRequestRecord>(StringComparer.Ordinal);
            public readonly BoundedSecretOwnerTombstoneCache RequestTombstones =
                new BoundedSecretOwnerTombstoneCache(
                    FairMaxRequestTombstonesPerSession);
            public readonly BoundedSecretOwnerTombstoneCache ContinuationTombstones =
                new BoundedSecretOwnerTombstoneCache(
                    FairMaxContinuationTombstonesPerSession);
            public long RequestLedgerBytes;
            public long ActiveCheckpointBytes;
            public bool Inflight;
            // Constructed only by the unpublished qualification core. Public Open
            // never sets this bit. It permits exercising the real lifecycle while
            // productive availability remains deliberately false.
            public bool QualificationOnly;
            public string QualificationInjectedFault;
        }

        private sealed class FairContinuationRecord
        {
            public string ContinuationId;
            public string ParentContinuationId;
            public int Depth;
            public string OriginRequestId;
            public SnapshotRecord State;
            public byte[] LineageKey;
            public long CheckpointBytes;
        }

        private sealed class FairRequestRecord
        {
            public string RequestId;
            public byte[] RequestCapability;
            public string RequestFingerprintSha256;
            public string ResponseCanonical;
            public int ResponseBytes;
            public readonly List<string> ContinuationIds = new List<string>();
        }

        private sealed class FairSampleExecution
        {
            public JObject Transition;
            public SnapshotRecord Successor;
            public byte[] ChildLineageKey;
            public long CheckpointBytes;
            public bool Terminal;
        }

        private object FairStochasticSessionOpen(JObject parameters)
        {
            var transportSeed = parameters?["controller_seed"] as JArray;
            byte[] sessionCapability = null;
            byte[] controllerSeed = null;
            string simulationId = null;
            string sessionId = null;
            FairSimulationLifecycle lifecycle = null;
            SnapshotRecord pendingRootCopy = null;
            FairSessionRecord pendingSession = null;
            var collisionWithActiveOwner = false;
            try
            {
                FairRequireRequestBounds(parameters, "fair stochastic session open");
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_session_open",
                    "schema",
                    "simulation_id",
                    "session_id",
                    "session_creation_token",
                    "root_state_id",
                    "preflight",
                    "authorization",
                    "sampling_mode",
                    "mechanism",
                    "controller_seed");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairSessionOpenRequestSchema,
                    "fair stochastic session open schema");
                var record = RequireSimulation(parameters);
                simulationId = record.SimulationId;
                RequireExactSdkIdentifier(
                    simulationId,
                    ResourceHandleDomain.Simulation,
                    "fair stochastic session open simulation_id");
                sessionId = FairRuntimeRequireCallerOwnedId(
                    parameters["session_id"],
                    FairSessionIdPrefix,
                    32,
                    "fair stochastic session open session_id");
                sessionCapability = FairRequireCapability(
                    parameters["session_creation_token"],
                    FairSessionTokenPrefix,
                    "fair stochastic session open session_creation_token");
                lifecycle = FairLifecycleFor(simulationId, create: true);

                if (lifecycle.Sessions.TryGetValue(sessionId, out var existing))
                {
                    if (!BoundedSecretOwnerTombstoneCache.FixedTimeEquals(
                            existing.SessionCapability, sessionCapability))
                    {
                        lifecycle.OwnershipMismatchRejections++;
                        collisionWithActiveOwner = true;
                        return FairSessionOpenFailure(
                            simulationId,
                            sessionId,
                            "session_id_already_issued",
                            qualificationRequired: true);
                    }
                    var replayFingerprint = FairSessionOpenFingerprint(parameters);
                    if (!string.Equals(
                            existing.OpenFingerprintSha256,
                            replayFingerprint,
                            StringComparison.Ordinal))
                    {
                        lifecycle.OwnershipMismatchRejections++;
                        collisionWithActiveOwner = true;
                        return FairSessionOpenFailure(
                            simulationId,
                            sessionId,
                            "session_id_already_issued",
                            qualificationRequired: true);
                    }
                    FairRequireCurrentRuntimeBinding(record, existing);
                    return FairSessionOpenSuccess(
                        simulationId, sessionId, existing.Descriptor);
                }

                if (lifecycle.SessionTombstones.TryAcknowledgeAbsent(
                        sessionId,
                        simulationId,
                        "fair-stochastic-session",
                        sessionCapability,
                        out var tombstoneMismatch))
                {
                    return FairSessionOpenFailure(
                        simulationId,
                        sessionId,
                        "session_id_already_issued",
                        qualificationRequired: true);
                }
                if (tombstoneMismatch)
                {
                    lifecycle.OwnershipMismatchRejections++;
                    collisionWithActiveOwner = true;
                    return FairSessionOpenFailure(
                        simulationId,
                        sessionId,
                        "session_id_already_issued",
                        qualificationRequired: true);
                }
                if (lifecycle.Sessions.Count >= FairMaxSessionsPerSimulation)
                {
                    FairTouchSessionTombstone(
                        lifecycle, simulationId, sessionId, sessionCapability);
                    return FairSessionOpenFailure(
                        simulationId,
                        sessionId,
                        "capacity_exhausted",
                        qualificationRequired: false);
                }

                // Qualification fixtures deliberately use fixed, disclosed seeds.
                // They are valid evidence containers but never real-game roots for
                // productive stochastic sessions, regardless of an operator pin.
                if (record.RootProvenance !=
                    SimulationRootProvenance.LiveBattle)
                {
                    FairTouchSessionTombstone(
                        lifecycle, simulationId, sessionId, sessionCapability);
                    return FairSessionOpenFailure(
                        simulationId,
                        sessionId,
                        "backend_unqualified",
                        qualificationRequired: true);
                }

                var rootStateId = RequireHandleIdentifier(
                    parameters,
                    "root_state_id",
                    "battle.sim.fair_stochastic_session_open");
                RequireExactSdkIdentifier(
                    rootStateId,
                    ResourceHandleDomain.EngineState,
                    "fair stochastic session open root_state_id");
                var root = RequireOwnedEngineStateSnapshot(
                    record,
                    rootStateId,
                    "battle.sim.fair_stochastic_session_open");
                RequireCompleteSnapshotIntegrity(root, "fair stochastic session root");
                var rootBinding = CompleteEngineStateHash(root);
                // Open re-establishes the byte-complete immutable-runtime lease;
                // later session RPCs recheck its cheap identity/topology epoch.
                var binding = ComputeFairRuntimeBinding(
                    record, forceFullByteRebind: true);
                var runtimeQualificationFixture =
                    binding.Runtime?["qualification_fixture"];
                var runtimeRealGame = binding.Runtime?["real_game"];
                if (runtimeQualificationFixture?.Type != JTokenType.Boolean ||
                    runtimeQualificationFixture.Value<bool>() ||
                    runtimeRealGame?.Type != JTokenType.Boolean ||
                    !runtimeRealGame.Value<bool>())
                {
                    FairTouchSessionTombstone(
                        lifecycle, simulationId, sessionId, sessionCapability);
                    return FairSessionOpenFailure(
                        simulationId,
                        sessionId,
                        "backend_unqualified",
                        qualificationRequired: true);
                }

                var mode = FairRuntimeRequireSamplingMode(
                    parameters["sampling_mode"],
                    "fair stochastic session open sampling_mode");
                FairRuntimeRequireExactString(
                    parameters["mechanism"],
                    FairMechanism,
                    "fair stochastic session open mechanism");
                controllerSeed = FairReadControllerSeed(
                    parameters["controller_seed"], mode);

                var preflight = FairValidatePreflightReference(
                    parameters["preflight"],
                    rootBinding,
                    binding);
                var authorization = FairValidateAuthorizationReference(
                    parameters["authorization"], mode, binding);
                var evidenceDigest = authorization["qualification_evidence_sha256"]
                    .Value<string>();

                if (!binding.ProductionBackendAvailable)
                {
                    FairTouchSessionTombstone(
                        lifecycle, simulationId, sessionId, sessionCapability);
                    return FairSessionOpenFailure(
                        simulationId,
                        sessionId,
                        "backend_unqualified",
                        qualificationRequired: true);
                }
                if (!FairOperatorAllows(
                        mode,
                        binding.RuntimeIdentitySha256,
                        evidenceDigest))
                {
                    FairTouchSessionTombstone(
                        lifecycle, simulationId, sessionId, sessionCapability);
                    return FairSessionOpenFailure(
                        simulationId,
                        sessionId,
                        "qualification_unavailable",
                        qualificationRequired: true);
                }

                pendingRootCopy = FairClonePrivateCheckpoint(
                    root, "fair-session:" + sessionId);
                var rootBytes = FairCheckpointBytes(pendingRootCopy);
                FairRequireCheckpointCapacity(
                    lifecycle,
                    null,
                    rootBytes,
                    additionalContinuations: 0);
                byte[] rootKey = null;
                try
                {
                    rootKey = string.Equals(
                        mode, "sealed_competitive", StringComparison.Ordinal)
                        ? FairStochasticPrf.CreateSealedRootKey()
                        : FairStochasticPrf.CreateControllerRootKey(controllerSeed);
                    var sessionIndex = FairNextSessionIndex(lifecycle);
                    var lineageId = FairNewIdentifier(FairLineageIdPrefix);
                    var authorizationDigest = Sha256(
                        FairCanonicalJson(authorization));
                    var openFingerprint = FairSessionOpenFingerprint(parameters);
                    // Construct the owner incrementally so every secret/checkpoint
                    // already acquired remains reachable by the outer finally even
                    // if a later assignment, descriptor build, or publication step
                    // faults.
                    pendingSession = new FairSessionRecord();
                    pendingSession.SimulationId = simulationId;
                    pendingSession.SessionId = sessionId;
                    pendingSession.SessionCapability =
                        FairCloneSecret(sessionCapability);
                    pendingSession.LineageId = lineageId;
                    pendingSession.SessionIndex = sessionIndex;
                    pendingSession.SamplingMode = mode;
                    pendingSession.RootLineageKey = rootKey;
                    rootKey = null;
                    pendingSession.RootState = pendingRootCopy;
                    pendingRootCopy = null;
                    pendingSession.RootCheckpointBytes = rootBytes;
                    pendingSession.ActiveCheckpointBytes = rootBytes;
                    pendingSession.RuntimeIdentitySha256 =
                        binding.RuntimeIdentitySha256;
                    pendingSession.RuntimeBindingEpoch =
                        binding.RuntimeBindingEpoch;
                    pendingSession.PreflightId =
                        preflight["preflight_id"].Value<string>();
                    pendingSession.RootStateBindingSha256 = rootBinding;
                    pendingSession.AuthorizationReferenceSha256 =
                        authorizationDigest;
                    pendingSession.QualificationEvidenceSha256 = evidenceDigest;
                    pendingSession.OpenFingerprintSha256 = openFingerprint;
                    pendingSession.Runtime = (JObject)binding.Runtime.DeepClone();
                    pendingSession.Descriptor =
                        FairSessionDescriptor(pendingSession);
                    var priorActiveBytes = lifecycle.ActiveCheckpointBytes;
                    var nextActiveBytes = checked(priorActiveBytes + rootBytes);
                    var priorHighWaterSessions = lifecycle.HighWaterActiveSessions;
                    var priorHighWaterContinuations =
                        lifecycle.HighWaterActiveContinuations;
                    var priorHighWaterBytes = lifecycle.HighWaterCheckpointBytes;
                    var priorHighWaterInflight =
                        lifecycle.HighWaterInflightOperations;
                    var published = false;
                    try
                    {
                        // The full-byte Open binding is an entry lease.  Recheck its
                        // cheap identity/topology epoch at the publication boundary
                        // so a lazy load or Harmony change cannot acquire ownership.
                        FairRequireCurrentRuntimeBinding(record, pendingSession);
                        lifecycle.Sessions.Add(sessionId, pendingSession);
                        published = true;
                        lifecycle.ActiveCheckpointBytes = nextActiveBytes;
                        FairUpdateHighWater(lifecycle);
                        var response = FairSessionOpenSuccess(
                            simulationId, sessionId, pendingSession.Descriptor);
                        pendingSession = null; // lifecycle owns it atomically
                        return response;
                    }
                    catch
                    {
                        if (published) lifecycle.Sessions.Remove(sessionId);
                        lifecycle.ActiveCheckpointBytes = priorActiveBytes;
                        lifecycle.HighWaterActiveSessions = priorHighWaterSessions;
                        lifecycle.HighWaterActiveContinuations =
                            priorHighWaterContinuations;
                        lifecycle.HighWaterCheckpointBytes = priorHighWaterBytes;
                        lifecycle.HighWaterInflightOperations =
                            priorHighWaterInflight;
                        throw;
                    }
                }
                finally
                {
                    if (pendingSession != null)
                    {
                        var abandonedSession = pendingSession;
                        pendingSession = null;
                        FairReleaseSessionResources(
                            lifecycle,
                            abandonedSession,
                            accountLifecycleBytes: false);
                    }
                    var abandonedRoot = pendingRootCopy;
                    pendingRootCopy = null;
                    FairReleasePrivateCheckpoint(abandonedRoot);
                    FairStochasticPrf.Wipe(rootKey);
                }
            }
            catch
            {
                // A caller-owned ID that reached this mutating endpoint is never
                // silently reusable after an ambiguous exception.  Do not overwrite
                // a foreign active/tombstoned claim discovered above.
                if (!collisionWithActiveOwner &&
                    lifecycle != null &&
                    simulationId != null &&
                    sessionId != null &&
                    sessionCapability != null &&
                    !lifecycle.Sessions.ContainsKey(sessionId))
                {
                    try
                    {
                        FairTouchSessionTombstone(
                            lifecycle,
                            simulationId,
                            sessionId,
                            sessionCapability);
                    }
                    catch
                    {
                        // Preserve the primary validation/runtime exception. A
                        // tombstone collision is already an ownership rejection.
                    }
                }
                throw;
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(sessionCapability);
                FairStochasticPrf.Wipe(controllerSeed);
                if (pendingSession != null && lifecycle != null)
                {
                    var abandonedSession = pendingSession;
                    pendingSession = null;
                    FairReleaseSessionResources(
                        lifecycle,
                        abandonedSession,
                        accountLifecycleBytes: false);
                }
                var abandonedRoot = pendingRootCopy;
                pendingRootCopy = null;
                FairReleasePrivateCheckpoint(abandonedRoot);
                FairScrubTransportSeed(transportSeed);
                parameters?.Remove("controller_seed");
                parameters?.Remove("session_creation_token");
            }
        }

        private object FairStochasticSessionRelease(JObject parameters)
        {
            byte[] capability = null;
            try
            {
                FairRequireRequestBounds(parameters, "fair stochastic session release");
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_session_release",
                    "schema",
                    "simulation_id",
                    "session_id",
                    "session_creation_token",
                    "request_id",
                    "runtime_identity_sha256",
                    "runtime_binding_epoch");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairSessionReleaseRequestSchema,
                    "fair stochastic session release schema");
                var record = RequireSimulation(parameters);
                // Even a lost-ACK cleanup against a tombstone recomputes the
                // current exact runtime. Cleanup may still target the session's
                // old binding, but no session RPC skips the TOCTOU recheck.
                ComputeFairRuntimeBinding(record);
                var simulationId = record.SimulationId;
                var sessionId = FairRuntimeRequireCallerOwnedId(
                    parameters["session_id"],
                    FairSessionIdPrefix,
                    32,
                    "fair stochastic session release session_id");
                var requestId = FairRequireIdentifier(
                    parameters["request_id"],
                    "fair stochastic session release request_id");
                var runtimeDigest = FairRuntimeRequireSha256(
                    parameters["runtime_identity_sha256"],
                    "fair stochastic session release runtime identity");
                var runtimeEpoch = FairRequireIdentifier(
                    parameters["runtime_binding_epoch"],
                    "fair stochastic session release runtime epoch");
                capability = FairRequireCapability(
                    parameters["session_creation_token"],
                    FairSessionTokenPrefix,
                    "fair stochastic session release capability");
                var lifecycle = FairLifecycleFor(simulationId, create: true);
                if (!lifecycle.Sessions.TryGetValue(sessionId, out var session))
                {
                    var alreadyAbsent = lifecycle.SessionTombstones.TryAcknowledgeAbsent(
                        sessionId,
                        simulationId,
                        "fair-stochastic-session",
                        capability,
                        out var mismatch);
                    if (mismatch)
                    {
                        lifecycle.OwnershipMismatchRejections++;
                        throw new InvalidOperationException(
                            "fair stochastic session release ownership mismatch");
                    }
                    if (!alreadyAbsent)
                    {
                        // Known-target cleanup after a rejected/ambiguous Open is
                        // allowed to establish the terminal claim for its own token.
                        FairTouchSessionTombstone(
                            lifecycle,
                            simulationId,
                            sessionId,
                            capability);
                    }
                    return FairSessionReleaseResponse(
                        simulationId,
                        sessionId,
                        requestId,
                        runtimeDigest,
                        runtimeEpoch,
                        releasedContinuationCount: 0,
                        alreadyAbsent: true);
                }

                FairRequireSessionCapability(lifecycle, session, capability);
                FairRequireSessionRequestBinding(
                    session, runtimeDigest, runtimeEpoch);
                // Cleanup remains permitted after an epoch change, but the exact
                // current runtime is still recomputed before any resource is touched.
                ComputeFairRuntimeBinding(record);
                var releasedCount = session.Continuations.Count;
                FairReleaseSessionResources(lifecycle, session);
                lifecycle.Sessions.Remove(sessionId);
                FairTouchSessionTombstone(
                    lifecycle,
                    simulationId,
                    sessionId,
                    capability);
                return FairSessionReleaseResponse(
                    simulationId,
                    sessionId,
                    requestId,
                    runtimeDigest,
                    runtimeEpoch,
                    releasedCount,
                    alreadyAbsent: false);
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(capability);
                parameters?.Remove("session_creation_token");
            }
        }

        private object FairStochasticLifecycleMetrics(JObject parameters)
        {
            FairRequireRequestBounds(parameters, "fair stochastic lifecycle metrics");
            RequireOnlyFields(
                parameters,
                "battle.sim.fair_stochastic_metrics",
                "simulation_id");
            var record = RequireSimulation(parameters);
            ComputeFairRuntimeBinding(record); // mandatory per-RPC topology recheck
            var lifecycle = FairLifecycleFor(record.SimulationId, create: false);
            var sessions = lifecycle?.Sessions.Values.ToArray() ??
                           Array.Empty<FairSessionRecord>();
            var activeContinuations = sessions.Sum(
                session => session.Continuations.Count);
            var inflight = sessions.Count(session => session.Inflight);
            var requestLedgers = sessions.Sum(session => session.RequestLedger.Count);
            var requestLedgerBytes = sessions.Sum(
                session => session.RequestLedgerBytes);
            var requestTombstones = sessions.Sum(
                session => session.RequestTombstones.Count);
            var continuationTombstones = sessions.Sum(
                session => session.ContinuationTombstones.Count);
            var response = new JObject
            {
                ["schema"] = FairLifecycleMetricsSchema,
                ["active_sessions"] = sessions.Length,
                ["active_continuations"] = activeContinuations,
                ["checkpoint_byte_accounting"] =
                    FairCheckpointByteAccounting,
                ["active_checkpoint_bytes"] =
                    lifecycle?.ActiveCheckpointBytes ?? 0L,
                ["inflight_operations"] = inflight,
                ["request_ledger_entries"] = requestLedgers,
                ["request_ledger_bytes"] = requestLedgerBytes,
                ["request_tombstones"] = requestTombstones,
                ["session_tombstones"] =
                    lifecycle?.SessionTombstones.Count ?? 0,
                ["continuation_tombstones"] = continuationTombstones,
                ["high_water_active_sessions"] =
                    lifecycle?.HighWaterActiveSessions ?? 0,
                ["high_water_active_continuations"] =
                    lifecycle?.HighWaterActiveContinuations ?? 0,
                ["high_water_checkpoint_bytes"] =
                    lifecycle?.HighWaterCheckpointBytes ?? 0L,
                ["high_water_inflight_operations"] =
                    lifecycle?.HighWaterInflightOperations ?? 0,
                ["compacted_terminal_request_count"] =
                    lifecycle?.CompactedTerminalRequestCount ?? 0L,
                ["total_branch_requests"] =
                    lifecycle?.TotalBranchRequests ?? 0L,
                ["total_samples"] = lifecycle?.TotalSamples ?? 0L,
                ["ownership_mismatch_rejections"] =
                    lifecycle?.OwnershipMismatchRejections ?? 0L
            };
            FairRequireResponseBounds(
                response, "fair stochastic lifecycle metrics response");
            return response;
        }

        private object FairStochasticBranch(JObject parameters)
        {
            byte[] suppliedSessionCapability = null;
            byte[] requestCapability = null;
            FairSessionRecord session = null;
            FairSimulationLifecycle lifecycle = null;
            string requestId = null;
            var requestCollision = false;
            var operationStarted = false;
            var unpublished = new List<FairContinuationRecord>();
            try
            {
                FairRequireRequestBounds(parameters, "fair stochastic branch");
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_branch",
                    "schema",
                    "simulation_id",
                    "session_id",
                    "session_creation_token",
                    "request_id",
                    "request_creation_token",
                    "sample_set_id",
                    "runtime_identity_sha256",
                    "runtime_binding_epoch",
                    "source",
                    "sampling_mode",
                    "mechanism",
                    "samples_per_action",
                    "actions");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairBranchRequestSchema,
                    "fair stochastic branch schema");
                var record = RequireSimulation(parameters);
                lifecycle = FairLifecycleFor(record.SimulationId, create: false)
                    ?? throw new KeyNotFoundException(
                        "fair stochastic session is unavailable");
                session = FairRequireSessionForRpc(
                    record,
                    parameters,
                    cleanupAllowedAfterRuntimeChange: false,
                    out suppliedSessionCapability);
                requestId = FairRequireIdentifier(
                    parameters["request_id"],
                    "fair stochastic branch request_id");
                requestCapability = FairRequireCapability(
                    parameters["request_creation_token"],
                    FairRequestTokenPrefix,
                    "fair stochastic branch request_creation_token");
                var sampleSetId = FairRuntimeRequireCallerOwnedId(
                    parameters["sample_set_id"],
                    FairSampleSetIdPrefix,
                    64,
                    "fair stochastic branch sample_set_id");
                var mode = FairRuntimeRequireSamplingMode(
                    parameters["sampling_mode"],
                    "fair stochastic branch sampling_mode");
                if (!string.Equals(mode, session.SamplingMode, StringComparison.Ordinal))
                    throw new InvalidOperationException(
                        "fair stochastic branch sampling mode changed");
                FairRuntimeRequireExactString(
                    parameters["mechanism"],
                    FairMechanism,
                    "fair stochastic branch mechanism");
                var samplesPerAction = FairRequireInt32(
                    parameters["samples_per_action"],
                    "fair stochastic branch samples_per_action");
                if (samplesPerAction < 1 ||
                    samplesPerAction > FairMaxSamplesPerAction)
                    throw new ArgumentOutOfRangeException(
                        "samples_per_action",
                        "fair stochastic samples_per_action must be in [1,32]");
                var actions = FairValidateBranchActions(parameters["actions"]);
                if (checked(actions.Count * samplesPerAction) >
                    FairMaxOutcomesPerCall)
                    throw new ArgumentOutOfRangeException(
                        "actions",
                        "fair stochastic branch cannot exceed 32 outcomes");
                var requestFingerprint = FairBranchRequestFingerprint(parameters);

                if (session.RequestLedger.TryGetValue(requestId, out var replay))
                {
                    if (!BoundedSecretOwnerTombstoneCache.FixedTimeEquals(
                            replay.RequestCapability, requestCapability) ||
                        !string.Equals(
                            replay.RequestFingerprintSha256,
                            requestFingerprint,
                            StringComparison.Ordinal))
                    {
                        lifecycle.OwnershipMismatchRejections++;
                        requestCollision = true;
                        throw new InvalidOperationException(
                            "fair stochastic request ownership or replay mismatch");
                    }
                    FairRequireCurrentRuntimeBinding(record, session);
                    return JObject.Parse(
                        replay.ResponseCanonical,
                        new JsonLoadSettings
                        {
                            CommentHandling = CommentHandling.Ignore,
                            DuplicatePropertyNameHandling =
                                DuplicatePropertyNameHandling.Error,
                            LineInfoHandling = LineInfoHandling.Ignore
                        });
                }
                if (session.RequestTombstones.TryAcknowledgeAbsent(
                        requestId,
                        session.SessionId,
                        "fair-stochastic-request",
                        requestCapability,
                        out var requestTombstoneMismatch))
                {
                    requestCollision = true;
                    throw new InvalidOperationException(
                        "fair stochastic request has already reached a terminal acknowledgement");
                }
                if (requestTombstoneMismatch)
                {
                    lifecycle.OwnershipMismatchRejections++;
                    requestCollision = true;
                    throw new InvalidOperationException(
                        "fair stochastic request ownership mismatch");
                }
                if (session.RequestLedger.Count >=
                    FairMaxRequestLedgerEntriesPerSession)
                    throw new InvalidOperationException(
                        "fair stochastic request ledger capacity exhausted");

                SnapshotRecord parentState;
                byte[] parentLineageKey;
                string parentContinuationId;
                int successorDepth;
                FairResolveBranchSource(
                    session,
                    parameters["source"],
                    out parentState,
                    out parentLineageKey,
                    out parentContinuationId,
                    out successorDepth);

                FairBeginSessionOperation(lifecycle, session);
                operationStarted = true;
                var branchDispatchBaseline = CaptureDispatchQueueBaseline(
                    RequireCurrentSimulationDispatchQueue(
                        record, null, "fair_stochastic_branch:entry"));
                var liveBefore = CaptureCurrentLiveSourceIsolationCheckpoint();
                JArray branchRows = null;
                Exception branchError = null;
                try
                {
                    branchRows = RunSimulationTransaction(
                        record,
                        SimulationTransactionMode.RestoreEntryAlways,
                        "fair_stochastic_branch",
                        transaction => FairBuildUnpublishedBranches(
                            record,
                            session,
                            parentState,
                            parentLineageKey,
                            parentContinuationId,
                            successorDepth,
                            requestId,
                            sampleSetId,
                            actions,
                            samplesPerAction,
                            unpublished,
                            transaction));
                }
                catch (Exception ex)
                {
                    branchError = ex;
                }

                Exception liveIsolationError = null;
                try
                {
                    var liveAfter = CaptureCurrentLiveSourceIsolationCheckpoint();
                    var difference = LiveSourceIsolationDifference(liveBefore, liveAfter);
                    if (difference != null)
                        throw new InvalidOperationException(difference);
                }
                catch (Exception ex)
                {
                    liveIsolationError = ex;
                    PoisonSimulationBackend(
                        record,
                        "Fair stochastic branch could not prove complete live-source isolation.");
                }
                if (branchError != null && liveIsolationError != null)
                    throw new AggregateException(
                        "Fair stochastic branch and live-source isolation both failed.",
                        branchError,
                        liveIsolationError);
                if (liveIsolationError != null)
                    throw new InvalidOperationException(
                        "Fair stochastic branch changed or could not verify the live source.",
                        liveIsolationError);
                if (branchError != null)
                    System.Runtime.ExceptionServices.ExceptionDispatchInfo
                        .Capture(branchError).Throw();

                var additionalBytes = unpublished.Sum(item => item.CheckpointBytes);
                FairRequireCheckpointCapacity(
                    lifecycle,
                    session,
                    additionalBytes,
                    unpublished.Count);
                var expectedSessionActive = checked(
                    session.Continuations.Count + unpublished.Count);
                var expectedSimulationActive = checked(
                    lifecycle.Sessions.Values.Sum(
                        value => value.Continuations.Count) + unpublished.Count);
                var response = new JObject
                {
                    ["schema"] = FairStochasticBranchSchema,
                    ["simulation_id"] = session.SimulationId,
                    ["session_id"] = session.SessionId,
                    ["request_id"] = requestId,
                    ["runtime_identity_sha256"] =
                        session.RuntimeIdentitySha256,
                    ["runtime_binding_epoch"] = session.RuntimeBindingEpoch,
                    ["sampling_mode"] = session.SamplingMode,
                    ["mechanism"] = FairMechanism,
                    ["live_hidden_rng_independent"] = true,
                    ["external_authorization_bound"] = !session.QualificationOnly,
                    ["authorization_reference_sha256"] =
                        session.AuthorizationReferenceSha256,
                    ["samples_per_action"] = samplesPerAction,
                    ["active_continuations_in_session"] = expectedSessionActive,
                    ["active_continuations_in_simulation"] =
                        expectedSimulationActive,
                    ["branches"] = branchRows
                };
                FairRequireResponseBounds(response, "fair stochastic branch response");
                var canonicalResponse = response.ToString(Formatting.None);
                var responseBytes = Encoding.UTF8.GetByteCount(canonicalResponse);
                if (checked(session.RequestLedgerBytes + responseBytes) >
                    FairMaxRequestLedgerBytesPerSession)
                    throw new InvalidOperationException(
                        "fair stochastic response-ledger byte capacity exhausted");

                var nextLedgerBytes = checked(
                    session.RequestLedgerBytes + responseBytes);
                var nextSessionCheckpointBytes = checked(
                    session.ActiveCheckpointBytes + additionalBytes);
                var nextSimulationCheckpointBytes = checked(
                    lifecycle.ActiveCheckpointBytes + additionalBytes);
                var nextBranchRequests = checked(
                    lifecycle.TotalBranchRequests + 1L);
                var nextTotalSamples = checked(
                    lifecycle.TotalSamples +
                    (long)actions.Count * samplesPerAction);
                var published = new List<string>();
                FairRequestRecord newLedger = null;
                var ledgerPublished = false;
                var priorLedgerBytes = session.RequestLedgerBytes;
                var priorSessionCheckpointBytes = session.ActiveCheckpointBytes;
                var priorSimulationCheckpointBytes =
                    lifecycle.ActiveCheckpointBytes;
                var priorBranchRequests = lifecycle.TotalBranchRequests;
                var priorTotalSamples = lifecycle.TotalSamples;
                var priorHighWaterSessions = lifecycle.HighWaterActiveSessions;
                var priorHighWaterContinuations =
                    lifecycle.HighWaterActiveContinuations;
                var priorHighWaterBytes = lifecycle.HighWaterCheckpointBytes;
                var priorHighWaterInflight =
                    lifecycle.HighWaterInflightOperations;
                try
                {
                    FairMaybeInjectQualificationProductionFault(
                        session, "response_publication");
                    var liveAtPublication =
                        CaptureCurrentLiveSourceIsolationCheckpoint();
                    var publicationDifference = LiveSourceIsolationDifference(
                        liveBefore, liveAtPublication);
                    if (publicationDifference != null)
                    {
                        PoisonSimulationBackend(
                            record,
                            "Fair stochastic branch lost live-source isolation before publication.");
                        throw new InvalidOperationException(publicationDifference);
                    }
                    RequireSimulationTransactionExitTopology(
                        record,
                        branchDispatchBaseline,
                        "fair_stochastic_branch:publication");
                    FairRequireCurrentRuntimeBinding(record, session);
                    foreach (var continuation in unpublished)
                    {
                        session.Continuations.Add(
                            continuation.ContinuationId, continuation);
                        published.Add(continuation.ContinuationId);
                    }
                    newLedger = new FairRequestRecord
                    {
                        RequestId = requestId,
                        RequestCapability = FairCloneSecret(requestCapability),
                        RequestFingerprintSha256 = requestFingerprint,
                        ResponseCanonical = canonicalResponse,
                        ResponseBytes = responseBytes
                    };
                    newLedger.ContinuationIds.AddRange(published);
                    session.RequestLedger.Add(requestId, newLedger);
                    ledgerPublished = true;
                    session.RequestLedgerBytes = nextLedgerBytes;
                    session.ActiveCheckpointBytes = nextSessionCheckpointBytes;
                    lifecycle.ActiveCheckpointBytes = nextSimulationCheckpointBytes;
                    lifecycle.TotalBranchRequests = nextBranchRequests;
                    lifecycle.TotalSamples = nextTotalSamples;
                    FairUpdateHighWater(lifecycle);
                    unpublished.Clear(); // ownership transferred atomically
                    return response;
                }
                catch
                {
                    foreach (var continuationId in published)
                        session.Continuations.Remove(continuationId);
                    if (session.RequestLedger.TryGetValue(requestId, out var ledger))
                    {
                        session.RequestLedger.Remove(requestId);
                        BoundedSecretOwnerTombstoneCache.Wipe(
                            ledger.RequestCapability);
                    }
                    else if (!ledgerPublished && newLedger != null)
                    {
                        BoundedSecretOwnerTombstoneCache.Wipe(
                            newLedger.RequestCapability);
                    }
                    session.RequestLedgerBytes = priorLedgerBytes;
                    session.ActiveCheckpointBytes = priorSessionCheckpointBytes;
                    lifecycle.ActiveCheckpointBytes =
                        priorSimulationCheckpointBytes;
                    lifecycle.TotalBranchRequests = priorBranchRequests;
                    lifecycle.TotalSamples = priorTotalSamples;
                    lifecycle.HighWaterActiveSessions = priorHighWaterSessions;
                    lifecycle.HighWaterActiveContinuations =
                        priorHighWaterContinuations;
                    lifecycle.HighWaterCheckpointBytes = priorHighWaterBytes;
                    lifecycle.HighWaterInflightOperations = priorHighWaterInflight;
                    throw;
                }
            }
            catch
            {
                if (!requestCollision &&
                    session != null &&
                    requestId != null &&
                    requestCapability != null &&
                    !session.RequestLedger.ContainsKey(requestId))
                {
                    try
                    {
                        session.RequestTombstones.Touch(
                            requestId,
                            session.SessionId,
                            "fair-stochastic-request",
                            requestCapability);
                    }
                    catch
                    {
                        // Preserve the primary failure; mismatched tombstone
                        // authority already means this request cannot be reused.
                    }
                }
                throw;
            }
            finally
            {
                if (operationStarted)
                    FairEndSessionOperation(lifecycle, session);
                foreach (var continuation in unpublished)
                    FairReleaseContinuationSecret(continuation);
                BoundedSecretOwnerTombstoneCache.Wipe(requestCapability);
                BoundedSecretOwnerTombstoneCache.Wipe(
                    suppliedSessionCapability);
                parameters?.Remove("session_creation_token");
                parameters?.Remove("request_creation_token");
                parameters?.Remove("sample_set_id");
            }
        }

        private object FairStochasticBranchCommit(JObject parameters)
        {
            byte[] sessionCapability = null;
            byte[] requestCapability = null;
            FairSessionRecord session = null;
            FairSimulationLifecycle lifecycle = null;
            var operationStarted = false;
            try
            {
                FairRequireRequestBounds(parameters, "fair stochastic branch commit");
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_branch_commit",
                    "schema",
                    "simulation_id",
                    "session_id",
                    "session_creation_token",
                    "request_id",
                    "request_creation_token",
                    "runtime_identity_sha256",
                    "runtime_binding_epoch");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairBranchCommitRequestSchema,
                    "fair stochastic branch commit schema");
                var record = RequireSimulation(parameters);
                lifecycle = FairLifecycleFor(record.SimulationId, create: false)
                    ?? throw new KeyNotFoundException(
                        "fair stochastic session is unavailable");
                session = FairRequireSessionForRpc(
                    record,
                    parameters,
                    cleanupAllowedAfterRuntimeChange: true,
                    out sessionCapability);
                var requestId = FairRequireIdentifier(
                    parameters["request_id"],
                    "fair stochastic branch commit request_id");
                requestCapability = FairRequireCapability(
                    parameters["request_creation_token"],
                    FairRequestTokenPrefix,
                    "fair stochastic branch commit request_creation_token");
                FairBeginSessionOperation(lifecycle, session);
                operationStarted = true;

                var alreadyAbsent = false;
                if (session.RequestLedger.TryGetValue(requestId, out var ledger))
                {
                    if (!BoundedSecretOwnerTombstoneCache.FixedTimeEquals(
                            ledger.RequestCapability, requestCapability))
                    {
                        lifecycle.OwnershipMismatchRejections++;
                        throw new InvalidOperationException(
                            "fair stochastic commit request ownership mismatch");
                    }
                    if (ledger.ContinuationIds.Count != 0)
                        throw new InvalidOperationException(
                            "fair stochastic request still owns active continuations");
                    FairCompactTerminalRequest(
                        lifecycle, session, ledger, requestCapability);
                }
                else
                {
                    alreadyAbsent = session.RequestTombstones.TryAcknowledgeAbsent(
                        requestId,
                        session.SessionId,
                        "fair-stochastic-request",
                        requestCapability,
                        out var mismatch);
                    if (mismatch)
                    {
                        lifecycle.OwnershipMismatchRejections++;
                        throw new InvalidOperationException(
                            "fair stochastic commit request ownership mismatch");
                    }
                    if (!alreadyAbsent)
                        throw new KeyNotFoundException(
                            "fair stochastic request is unavailable for commit");
                }
                var response = new JObject
                {
                    ["schema"] = FairBranchCommitSchema,
                    ["simulation_id"] = session.SimulationId,
                    ["session_id"] = session.SessionId,
                    ["request_id"] = requestId,
                    ["runtime_identity_sha256"] =
                        session.RuntimeIdentitySha256,
                    ["runtime_binding_epoch"] = session.RuntimeBindingEpoch,
                    ["committed"] = true,
                    ["already_absent"] = alreadyAbsent
                };
                FairRequireResponseBounds(
                    response, "fair stochastic branch commit response");
                return response;
            }
            finally
            {
                if (operationStarted)
                    FairEndSessionOperation(lifecycle, session);
                BoundedSecretOwnerTombstoneCache.Wipe(sessionCapability);
                BoundedSecretOwnerTombstoneCache.Wipe(requestCapability);
                parameters?.Remove("session_creation_token");
                parameters?.Remove("request_creation_token");
            }
        }

        private object FairStochasticBranchRollback(JObject parameters)
        {
            byte[] sessionCapability = null;
            byte[] requestCapability = null;
            FairSessionRecord session = null;
            FairSimulationLifecycle lifecycle = null;
            var operationStarted = false;
            try
            {
                FairRequireRequestBounds(parameters, "fair stochastic branch rollback");
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_branch_rollback",
                    "schema",
                    "simulation_id",
                    "session_id",
                    "session_creation_token",
                    "request_id",
                    "request_creation_token",
                    "runtime_identity_sha256",
                    "runtime_binding_epoch");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairBranchRollbackRequestSchema,
                    "fair stochastic branch rollback schema");
                var record = RequireSimulation(parameters);
                lifecycle = FairLifecycleFor(record.SimulationId, create: false)
                    ?? throw new KeyNotFoundException(
                        "fair stochastic session is unavailable");
                session = FairRequireSessionForRpc(
                    record,
                    parameters,
                    cleanupAllowedAfterRuntimeChange: true,
                    out sessionCapability);
                var requestId = FairRequireIdentifier(
                    parameters["request_id"],
                    "fair stochastic branch rollback request_id");
                requestCapability = FairRequireCapability(
                    parameters["request_creation_token"],
                    FairRequestTokenPrefix,
                    "fair stochastic branch rollback request_creation_token");
                FairBeginSessionOperation(lifecycle, session);
                operationStarted = true;

                var released = 0;
                var alreadyAbsent = false;
                if (session.RequestLedger.TryGetValue(requestId, out var ledger))
                {
                    if (!BoundedSecretOwnerTombstoneCache.FixedTimeEquals(
                            ledger.RequestCapability, requestCapability))
                    {
                        lifecycle.OwnershipMismatchRejections++;
                        throw new InvalidOperationException(
                            "fair stochastic rollback request ownership mismatch");
                    }
                    foreach (var continuationId in ledger.ContinuationIds.ToArray())
                    {
                        if (FairRemoveContinuation(
                                lifecycle,
                                session,
                                continuationId,
                                establishTombstone: true,
                                compactOriginRequest: false))
                            released++;
                    }
                    session.RequestTombstones.Touch(
                        requestId,
                        session.SessionId,
                        "fair-stochastic-request",
                        requestCapability);
                    if (session.RequestLedgerBytes < ledger.ResponseBytes ||
                        !session.RequestLedger.Remove(requestId))
                        throw new InvalidOperationException(
                            "fair stochastic request ledger accounting is inconsistent");
                    session.RequestLedgerBytes -= ledger.ResponseBytes;
                    BoundedSecretOwnerTombstoneCache.Wipe(
                        ledger.RequestCapability);
                }
                else
                {
                    alreadyAbsent = session.RequestTombstones.TryAcknowledgeAbsent(
                        requestId,
                        session.SessionId,
                        "fair-stochastic-request",
                        requestCapability,
                        out var mismatch);
                    if (mismatch)
                    {
                        lifecycle.OwnershipMismatchRejections++;
                        throw new InvalidOperationException(
                            "fair stochastic rollback request ownership mismatch");
                    }
                    if (!alreadyAbsent)
                    {
                        session.RequestTombstones.Touch(
                            requestId,
                            session.SessionId,
                            "fair-stochastic-request",
                            requestCapability);
                        alreadyAbsent = true;
                    }
                }
                return new JObject
                {
                    ["schema"] = FairBranchRollbackSchema,
                    ["simulation_id"] = session.SimulationId,
                    ["session_id"] = session.SessionId,
                    ["request_id"] = requestId,
                    ["runtime_identity_sha256"] =
                        session.RuntimeIdentitySha256,
                    ["runtime_binding_epoch"] = session.RuntimeBindingEpoch,
                    ["rolled_back"] = true,
                    ["released_continuation_count"] = released,
                    ["already_absent"] = alreadyAbsent
                };
            }
            finally
            {
                if (operationStarted)
                    FairEndSessionOperation(lifecycle, session);
                BoundedSecretOwnerTombstoneCache.Wipe(sessionCapability);
                BoundedSecretOwnerTombstoneCache.Wipe(requestCapability);
                parameters?.Remove("session_creation_token");
                parameters?.Remove("request_creation_token");
            }
        }

        private object FairStochasticContinuationObserve(JObject parameters)
        {
            return FairWithContinuation(
                parameters,
                "battle.sim.fair_stochastic_continuation_observe",
                (record, lifecycle, session, continuation) =>
                {
                    var observation = FairRunWithLiveSourceProof(
                        record,
                        "fair_stochastic_continuation_observe",
                        () => RunSimulationTransaction(
                            record,
                            SimulationTransactionMode.RestoreEntryAlways,
                            "fair_stochastic_continuation_observe",
                            transaction =>
                            {
                                RestoreSimulationSnapshotCore(record, continuation.State);
                                UnityEngine.Random.state = continuation.State.UnityRandomState;
                                var capture = CaptureObservation(record.Battle);
                                using (var proof = CaptureSimulationCheckpoint(
                                           record,
                                           continuation.State.UnityRandomState))
                                {
                                    RequireExactEngineStateEquality(
                                        continuation.State,
                                        proof,
                                        "Continuation observation changed its complete EngineState.");
                                }
                                return FairPositiveProjectObservation(capture.Observation);
                            }));
                    return new JObject
                    {
                        ["schema"] = FairContinuationObservationSchema,
                        ["simulation_id"] = session.SimulationId,
                        ["session_id"] = session.SessionId,
                        ["continuation_id"] = continuation.ContinuationId,
                        ["runtime_identity_sha256"] =
                            session.RuntimeIdentitySha256,
                        ["runtime_binding_epoch"] = session.RuntimeBindingEpoch,
                        ["observation"] = observation
                    };
                });
        }

        private object FairStochasticContinuationLegalActions(JObject parameters)
        {
            return FairWithContinuation(
                parameters,
                "battle.sim.fair_stochastic_continuation_legal_actions",
                (record, lifecycle, session, continuation) =>
                {
                    var legalActions = FairRunWithLiveSourceProof(
                        record,
                        "fair_stochastic_continuation_legal_actions",
                        () => RunSimulationTransaction(
                            record,
                            SimulationTransactionMode.RestoreEntryAlways,
                            "fair_stochastic_continuation_legal_actions",
                            transaction =>
                            {
                                RestoreSimulationSnapshotCore(record, continuation.State);
                                UnityEngine.Random.state = continuation.State.UnityRandomState;
                                var raw = BuildActionSetPayload(record.Battle);
                                using (var proof = CaptureSimulationCheckpoint(
                                           record,
                                           continuation.State.UnityRandomState))
                                {
                                    RequireExactEngineStateEquality(
                                        continuation.State,
                                        proof,
                                        "Continuation legal-action enumeration changed its complete EngineState.");
                                }
                                return FairPositiveProjectLegalActions(raw);
                            }));
                    return new JObject
                    {
                        ["schema"] = FairContinuationLegalActionsSchema,
                        ["simulation_id"] = session.SimulationId,
                        ["session_id"] = session.SessionId,
                        ["continuation_id"] = continuation.ContinuationId,
                        ["runtime_identity_sha256"] =
                            session.RuntimeIdentitySha256,
                        ["runtime_binding_epoch"] = session.RuntimeBindingEpoch,
                        ["legal_actions"] = legalActions
                    };
                });
        }

        private object FairStochasticContinuationRelease(JObject parameters)
        {
            byte[] sessionCapability = null;
            FairSessionRecord session = null;
            FairSimulationLifecycle lifecycle = null;
            var operationStarted = false;
            try
            {
                FairRequireRequestBounds(parameters, "fair stochastic continuation release");
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_continuation_release",
                    "schema",
                    "simulation_id",
                    "session_id",
                    "session_creation_token",
                    "request_id",
                    "runtime_identity_sha256",
                    "runtime_binding_epoch",
                    "continuation_ids");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairContinuationReleaseRequestSchema,
                    "fair stochastic continuation release schema");
                var record = RequireSimulation(parameters);
                lifecycle = FairLifecycleFor(record.SimulationId, create: false)
                    ?? throw new KeyNotFoundException(
                        "fair stochastic session is unavailable");
                session = FairRequireSessionForRpc(
                    record,
                    parameters,
                    cleanupAllowedAfterRuntimeChange: true,
                    out sessionCapability);
                var requestId = FairRequireIdentifier(
                    parameters["request_id"],
                    "fair stochastic continuation release request_id");
                if (!(parameters["continuation_ids"] is JArray ids) ||
                    ids.Count < 1 || ids.Count > FairMaxReleaseBatch)
                    throw new ArgumentOutOfRangeException(
                        "continuation_ids",
                        "continuation release must contain between 1 and 256 IDs");
                var values = ids.Select((token, index) =>
                        FairRequireIdentifier(
                            token,
                            "fair stochastic continuation release id[" + index + "]"))
                    .ToArray();
                if (values.Distinct(StringComparer.Ordinal).Count() != values.Length)
                    throw new ArgumentException(
                        "continuation release contains duplicate IDs");
                FairBeginSessionOperation(lifecycle, session);
                operationStarted = true;
                var released = 0;
                var absent = 0;
                foreach (var continuationId in values)
                {
                    if (FairRemoveContinuation(
                            lifecycle,
                            session,
                            continuationId,
                            establishTombstone: true,
                            compactOriginRequest: true))
                    {
                        released++;
                        continue;
                    }
                    var acknowledged = session.ContinuationTombstones
                        .TryAcknowledgeAbsent(
                            continuationId,
                            session.SessionId,
                            "fair-stochastic-continuation",
                            session.SessionCapability,
                            out var mismatch);
                    if (mismatch)
                    {
                        lifecycle.OwnershipMismatchRejections++;
                        throw new InvalidOperationException(
                            "continuation release ownership mismatch");
                    }
                    if (!acknowledged)
                    {
                        session.ContinuationTombstones.Touch(
                            continuationId,
                            session.SessionId,
                            "fair-stochastic-continuation",
                            session.SessionCapability);
                    }
                    absent++;
                }
                return new JObject
                {
                    ["schema"] = FairContinuationReleaseSchema,
                    ["simulation_id"] = session.SimulationId,
                    ["session_id"] = session.SessionId,
                    ["request_id"] = requestId,
                    ["runtime_identity_sha256"] =
                        session.RuntimeIdentitySha256,
                    ["runtime_binding_epoch"] = session.RuntimeBindingEpoch,
                    ["released"] = true,
                    ["released_count"] = released,
                    ["already_absent_count"] = absent
                };
            }
            finally
            {
                if (operationStarted)
                    FairEndSessionOperation(lifecycle, session);
                BoundedSecretOwnerTombstoneCache.Wipe(sessionCapability);
                parameters?.Remove("session_creation_token");
            }
        }

        private object FairWithContinuation(
            JObject parameters,
            string operation,
            Func<IsolatedSimulationRecord, FairSimulationLifecycle,
                FairSessionRecord, FairContinuationRecord, JObject> callback)
        {
            byte[] sessionCapability = null;
            FairSessionRecord session = null;
            FairSimulationLifecycle lifecycle = null;
            var operationStarted = false;
            try
            {
                FairRequireRequestBounds(parameters, operation);
                RequireOnlyFields(
                    parameters,
                    operation,
                    "schema",
                    "simulation_id",
                    "session_id",
                    "session_creation_token",
                    "runtime_identity_sha256",
                    "runtime_binding_epoch",
                    "continuation_id");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairContinuationReferenceRequestSchema,
                    operation + " schema");
                var record = RequireSimulation(parameters);
                lifecycle = FairLifecycleFor(record.SimulationId, create: false)
                    ?? throw new KeyNotFoundException(
                        "fair stochastic session is unavailable");
                session = FairRequireSessionForRpc(
                    record,
                    parameters,
                    cleanupAllowedAfterRuntimeChange: false,
                    out sessionCapability);
                var continuationId = FairRequireIdentifier(
                    parameters["continuation_id"],
                    operation + " continuation_id");
                if (!session.Continuations.TryGetValue(
                        continuationId, out var continuation))
                    throw new KeyNotFoundException(
                        "fair stochastic continuation is unavailable");
                FairBeginSessionOperation(lifecycle, session);
                operationStarted = true;
                var response = callback(
                    record, lifecycle, session, continuation);
                // Observation/legal-action responses are publications too.  Do not
                // return data produced across a lazy assembly/Harmony epoch change.
                FairRequireCurrentRuntimeBinding(record, session);
                FairRequireResponseBounds(response, operation + " response");
                return response;
            }
            finally
            {
                if (operationStarted)
                    FairEndSessionOperation(lifecycle, session);
                BoundedSecretOwnerTombstoneCache.Wipe(sessionCapability);
                parameters?.Remove("session_creation_token");
            }
        }

        private T FairRunWithLiveSourceProof<T>(
            IsolatedSimulationRecord record,
            string operation,
            Func<T> callback)
        {
            var before = CaptureCurrentLiveSourceIsolationCheckpoint();
            T result = default(T);
            Exception primary = null;
            try
            {
                result = callback();
            }
            catch (Exception ex)
            {
                primary = ex;
            }

            Exception isolation = null;
            try
            {
                // Resolve again rather than trusting the entry handle.  This detects
                // live-source absent->present, present->absent, and A->B replacement.
                var after = CaptureCurrentLiveSourceIsolationCheckpoint();
                var difference = LiveSourceIsolationDifference(before, after);
                if (difference != null)
                    throw new InvalidOperationException(difference);
            }
            catch (Exception ex)
            {
                isolation = ex;
                PoisonSimulationBackend(
                    record,
                    operation + " could not prove complete live-source isolation.");
            }

            if (primary != null && isolation != null)
                throw new AggregateException(
                    operation + " and live-source isolation both failed.",
                    primary,
                    isolation);
            if (isolation != null)
                throw new InvalidOperationException(
                    operation + " changed or could not verify the live source.",
                    isolation);
            if (primary != null)
                System.Runtime.ExceptionServices.ExceptionDispatchInfo
                    .Capture(primary).Throw();
            return result;
        }

        private JArray FairBuildUnpublishedBranches(
            IsolatedSimulationRecord record,
            FairSessionRecord session,
            SnapshotRecord parentState,
            byte[] parentLineageKey,
            string parentContinuationId,
            int successorDepth,
            string requestId,
            string sampleSetId,
            IReadOnlyList<JObject> actions,
            int samplesPerAction,
            List<FairContinuationRecord> unpublished,
            SimulationTransactionContext transaction)
        {
            var rows = new JArray();
            var stochasticActionCoordinates =
                FairBuildStochasticActionCoordinates(
                    record, parentState, actions);
            for (var actionIndex = 0; actionIndex < actions.Count; actionIndex++)
            {
                var action = actions[actionIndex];
                var stochasticActionCoordinate =
                    stochasticActionCoordinates[actionIndex];
                var outcomes = new JArray();
                for (var sampleIndex = 0;
                     sampleIndex < samplesPerAction;
                     sampleIndex++)
                {
                    byte[] childKey = null;
                    SnapshotRecord derived = null;
                    FairSampleExecution execution = null;
                    FairSampleExecution callbackOwnedExecution = null;
                    FairContinuationRecord pendingContinuation = null;
                    try
                    {
                        int instanceSeed;
                        derived = FairDeriveSampleRoot(
                            parentState,
                            parentLineageKey,
                            stochasticActionCoordinate,
                            sampleSetId,
                            sampleIndex,
                            out childKey,
                            out instanceSeed);
                        try
                        {
                            execution = RunSimulationQueueIsolation(
                                record,
                                () =>
                                {
                                    callbackOwnedExecution = FairExecuteOneSample(
                                        record,
                                        session,
                                        derived,
                                        action,
                                        instanceSeed,
                                        childKey);
                                    return callbackOwnedExecution;
                                },
                                onSuppressed: transaction.AddSuppressedMessages);
                            callbackOwnedExecution = null;
                        }
                        catch
                        {
                            FairReleaseSampleExecution(callbackOwnedExecution);
                            callbackOwnedExecution = null;
                            throw;
                        }
                        childKey = null; // execution owns it
                        JObject continuationDescriptor;
                        if (execution.Terminal)
                        {
                            FairStochasticPrf.Wipe(execution.ChildLineageKey);
                            execution.ChildLineageKey = null;
                            continuationDescriptor = null;
                        }
                        else
                        {
                            var continuationId = FairNewContinuationId(
                                session, unpublished);
                            pendingContinuation = new FairContinuationRecord
                            {
                                ContinuationId = continuationId,
                                ParentContinuationId = parentContinuationId,
                                Depth = successorDepth,
                                OriginRequestId = requestId,
                                State = execution.Successor,
                                LineageKey = execution.ChildLineageKey,
                                CheckpointBytes = execution.CheckpointBytes
                            };
                            // Transfer both private resources before publishing the
                            // record into the aggregate unpublished owner. If Add or
                            // descriptor construction faults, the per-sample finally
                            // or outer unpublished cleanup has exactly one owner.
                            execution.Successor = null;
                            execution.ChildLineageKey = null;
                            execution.CheckpointBytes = 0;
                            unpublished.Add(pendingContinuation);
                            pendingContinuation = null;
                            continuationDescriptor = new JObject
                            {
                                ["schema"] = FairContinuationSchema,
                                ["simulation_id"] = session.SimulationId,
                                ["session_id"] = session.SessionId,
                                ["lineage_id"] = session.LineageId,
                                ["continuation_id"] = continuationId,
                                ["parent_continuation_id"] =
                                    parentContinuationId == null
                                        ? JValue.CreateNull()
                                        : new JValue(parentContinuationId),
                                ["depth"] = successorDepth,
                                ["action_index"] = actionIndex,
                                ["sample_index"] = sampleIndex,
                                ["opaque"] = true,
                                ["policy_visible"] = false
                            };
                        }
                        outcomes.Add(new JObject
                        {
                            ["transition"] = execution.Transition,
                            ["continuation"] = continuationDescriptor == null
                                ? JValue.CreateNull()
                                : continuationDescriptor
                        });
                    }
                    finally
                    {
                        FairReleaseContinuationSecret(pendingContinuation);
                        FairReleaseSampleExecution(callbackOwnedExecution);
                        FairReleaseSampleExecution(execution);
                        FairReleasePrivateCheckpoint(derived);
                        FairStochasticPrf.Wipe(childKey);
                    }
                }
                rows.Add(new JObject
                {
                    ["action"] = action.DeepClone(),
                    ["outcomes"] = outcomes
                });
            }
            return rows;
        }

        private FairSampleExecution FairExecuteOneSample(
            IsolatedSimulationRecord record,
            FairSessionRecord session,
            SnapshotRecord derived,
            JObject action,
            int instanceSeed,
            byte[] childLineageKey)
        {
            SnapshotRecord successor = null;
            try
            {
                // Cover Deserialize/runtime reconstruction, authoritative command
                // execution, synchronous reactive settling, and successor capture.
                // The guard clones the key and never exposes it to SoC or policy data.
                using (FairStochasticRngControl.EnterSample(childLineageKey))
                {
                RestoreSimulationSnapshotCore(record, derived);
                UnityEngine.Random.state = derived.UnityRandomState;
                if (record.Battle.InstanceRandomSeed != instanceSeed ||
                    ReadExactlyOneFairProbeInstanceSeed(record.Battle.Serialize()) !=
                    instanceSeed)
                    throw new InvalidOperationException(
                        "fair stochastic derived RNG seed failed exact readback");
                FairStochasticRngControl.RecordInstanceRandomSeedRewrite();
                FairMaybeInjectQualificationProductionFault(
                    session, "action_execution");
                var stepResult = Step(
                    record.Battle,
                    new JObject { ["action"] = action.DeepClone() },
                    () =>
                    {
                        FairMaybeInjectQualificationProductionFault(
                            session, "settling");
                        SettleSimulationAfterAction(record);
                    });
                FairMaybeInjectQualificationProductionFault(
                    session, "sanitization");
                var transition = FairSanitizeProductionTransition(
                    stepResult,
                    action);
                FairMaybeInjectQualificationProductionFault(
                    session, "serialization");
                var terminal = transition["terminated"].Value<bool>() ||
                               transition["truncated"].Value<bool>();
                long checkpointBytes = 0;
                if (!terminal)
                {
                    successor = CaptureSimulationCheckpoint(
                        record, UnityEngine.Random.state);
                    successor.OwnerKey = "fair-continuation";
                    checkpointBytes = FairCheckpointBytes(successor);
                }
                FairStochasticRngControl.RecordUnityRandomSandboxExecution(
                    !UnityEngine.Random.state.Equals(derived.UnityRandomState));
                return new FairSampleExecution
                {
                    Transition = transition,
                    Successor = successor,
                    ChildLineageKey = childLineageKey,
                    CheckpointBytes = checkpointBytes,
                    Terminal = terminal
                };
                }
            }
            catch
            {
                FairReleasePrivateCheckpoint(successor);
                FairStochasticPrf.Wipe(childLineageKey);
                throw;
            }
        }

        private static void FairReleaseSampleExecution(FairSampleExecution execution)
        {
            if (execution == null) return;
            FairStochasticPrf.Wipe(execution.ChildLineageKey);
            execution.ChildLineageKey = null;
            FairReleasePrivateCheckpoint(execution.Successor);
            execution.Successor = null;
            execution.Transition = null;
            execution.CheckpointBytes = 0;
        }

        private static void FairMaybeInjectQualificationProductionFault(
            FairSessionRecord session,
            string point)
        {
            if (session != null && session.QualificationOnly &&
                string.Equals(
                    session.QualificationInjectedFault,
                    point,
                    StringComparison.Ordinal))
                throw new FairQualificationInjectedFault(point);
        }

        private static SnapshotRecord FairDeriveSampleRoot(
            SnapshotRecord parentState,
            byte[] parentLineageKey,
            JObject stochasticActionCoordinate,
            string sampleSetId,
            int sampleIndex,
            out byte[] childLineageKey,
            out int instanceSeed)
        {
            byte[] nodeKey = null;
            byte[] unityMaterial = null;
            byte[] instanceMaterial = null;
            SnapshotRecord derived = null;
            childLineageKey = null;
            instanceSeed = 0;
            try
            {
                using (var material = FairStochasticPrf.DeriveSample(
                           parentLineageKey,
                           stochasticActionCoordinate,
                           sampleSetId,
                           sampleIndex))
                {
                    nodeKey = material.TakeNodeKey();
                    unityMaterial = material.TakeUnityMaterial();
                    instanceMaterial = material.TakeInstanceSeedMaterial();
                }
                var unitySeed = FairProbeInt32FromBigEndian(unityMaterial);
                instanceSeed = FairProbeInt32FromBigEndian(instanceMaterial);
                var retries = 0;
                while (instanceSeed == 0 || instanceSeed == -1)
                {
                    retries++;
                    if (retries > FairProbeMaxSentinelRetries)
                        throw new InvalidOperationException(
                            "fair stochastic sentinel retry bound exhausted");
                    FairStochasticPrf.Wipe(instanceMaterial);
                    instanceMaterial = FairStochasticPrf.DeriveSentinelRetry(
                        nodeKey,
                        FairStochasticPrf.InstanceSeedDomain,
                        retries);
                    instanceSeed = FairProbeInt32FromBigEndian(instanceMaterial);
                }
                var unityState = InitializeIndependentFairProbeUnityState(unitySeed);
                var rewritten = RewriteExactlyOneFairProbeInstanceSeed(
                    parentState.Serialized, instanceSeed);
                derived = new SnapshotRecord
                {
                    HandleDomain = ResourceHandleDomain.InternalCheckpoint,
                    OwnerKey = parentState.OwnerKey,
                    RootProvenance = parentState.RootProvenance,
                    BattleIdentifier = parentState.BattleIdentifier,
                    SimulationId = parentState.SimulationId,
                    OwningServerBattleManager =
                        parentState.OwningServerBattleManager,
                    StateHash = Sha256(rewritten),
                    Serialized = rewritten,
                    UnityRandomState = unityState,
                    SimulationBacteriaRuntime = CloneBacteriaRuntimeSnapshot(
                        parentState.SimulationBacteriaRuntime),
                    OpaqueIdentityRegistrySnapshot =
                        parentState.OpaqueIdentityRegistrySnapshot?.DeepClone()
                };
                derived.EngineStateHash = CompleteEngineStateHash(derived);
                childLineageKey = nodeKey;
                nodeKey = null;
                var result = derived;
                derived = null;
                return result;
            }
            finally
            {
                FairReleasePrivateCheckpoint(derived);
                FairStochasticPrf.Wipe(nodeKey);
                FairStochasticPrf.Wipe(unityMaterial);
                FairStochasticPrf.Wipe(instanceMaterial);
            }
        }

        private static void FairResolveBranchSource(
            FairSessionRecord session,
            JToken token,
            out SnapshotRecord parentState,
            out byte[] parentLineageKey,
            out string parentContinuationId,
            out int successorDepth)
        {
            if (!(token is JObject source))
                throw new ArgumentException(
                    "fair stochastic branch source must be an object");
            var kind = source["kind"]?.Value<string>();
            if (string.Equals(kind, "session_root", StringComparison.Ordinal))
            {
                FairRuntimeRequireExactFields(
                    source, "fair stochastic session-root source", "kind");
                parentState = session.RootState;
                parentLineageKey = session.RootLineageKey;
                parentContinuationId = null;
                successorDepth = 1;
                return;
            }
            if (string.Equals(kind, "continuation", StringComparison.Ordinal))
            {
                FairRuntimeRequireExactFields(
                    source,
                    "fair stochastic continuation source",
                    "kind",
                    "continuation_id");
                var continuationId = FairRequireIdentifier(
                    source["continuation_id"],
                    "fair stochastic source continuation_id");
                if (!session.Continuations.TryGetValue(
                        continuationId, out var continuation))
                    throw new KeyNotFoundException(
                        "fair stochastic source continuation is unavailable");
                if (continuation.Depth >= FairMaxContinuationDepth)
                    throw new InvalidOperationException(
                        "fair stochastic continuation depth limit reached");
                parentState = continuation.State;
                parentLineageKey = continuation.LineageKey;
                parentContinuationId = continuation.ContinuationId;
                successorDepth = checked(continuation.Depth + 1);
                return;
            }
            throw new ArgumentException(
                "fair stochastic branch source kind is unsupported");
        }

        private static List<JObject> FairValidateBranchActions(JToken token)
        {
            if (!(token is JArray values) ||
                values.Count < 1 || values.Count > FairMaxActionsPerBranch)
                throw new ArgumentOutOfRangeException(
                    "actions",
                    "fair stochastic actions must contain between 1 and 32 entries");
            var result = new List<JObject>(values.Count);
            var identities = new HashSet<string>(StringComparer.Ordinal);
            for (var index = 0; index < values.Count; index++)
            {
                if (!(values[index] is JObject action))
                    throw new ArgumentException(
                        "fair stochastic actions must contain only objects");
                var owned = ValidateFairProbeAction(
                    action,
                    "fair stochastic actions[" + index + "]");
                byte[] identity = null;
                try
                {
                    identity = FairStochasticPrf.CanonicalSemanticAction(owned);
                    if (!identities.Add(Convert.ToBase64String(identity)))
                        throw new ArgumentException(
                            "fair stochastic actions contain duplicate semantic actions");
                }
                finally
                {
                    FairStochasticPrf.Wipe(identity);
                }
                result.Add(owned);
            }
            return result;
        }

        private static string FairBranchRequestFingerprint(JObject parameters)
        {
            var clone = (JObject)parameters.DeepClone();
            clone.Remove("session_creation_token");
            clone.Remove("request_creation_token");
            return Sha256(FairCanonicalJson(clone));
        }

        private static int FairRequireInt32(JToken token, string path)
        {
            if (token == null || token.Type != JTokenType.Integer)
                throw new ArgumentException(path + " must be an Int32 JSON integer");
            var value = token.Value<long>();
            if (value < int.MinValue || value > int.MaxValue)
                throw new ArgumentOutOfRangeException(path);
            return (int)value;
        }

        private static void FairBeginSessionOperation(
            FairSimulationLifecycle lifecycle,
            FairSessionRecord session)
        {
            if (session.Inflight)
                throw new InvalidOperationException(
                    "fair stochastic session in-flight limit reached");
            session.Inflight = true;
            FairUpdateHighWater(lifecycle);
        }

        private static void FairEndSessionOperation(
            FairSimulationLifecycle lifecycle,
            FairSessionRecord session)
        {
            if (session == null) return;
            session.Inflight = false;
            if (lifecycle != null) FairUpdateHighWater(lifecycle);
        }

        private static string FairNewContinuationId(
            FairSessionRecord session,
            IEnumerable<FairContinuationRecord> unpublished)
        {
            var reserved = new HashSet<string>(
                (unpublished ?? Enumerable.Empty<FairContinuationRecord>())
                    .Where(value => value != null)
                    .Select(value => value.ContinuationId),
                StringComparer.Ordinal);
            for (var attempt = 0; attempt < 16; attempt++)
            {
                var candidate = FairNewIdentifier(FairContinuationIdPrefix);
                if (!session.Continuations.ContainsKey(candidate) &&
                    !session.ContinuationTombstones.ContainsIdentifier(candidate) &&
                    !reserved.Contains(candidate))
                    return candidate;
            }
            throw new CryptographicException(
                "could not allocate a collision-free stochastic continuation ID");
        }

        private static bool FairRemoveContinuation(
            FairSimulationLifecycle lifecycle,
            FairSessionRecord session,
            string continuationId,
            bool establishTombstone,
            bool compactOriginRequest)
        {
            if (!session.Continuations.TryGetValue(
                    continuationId, out var continuation)) return false;
            FairRequestRecord origin = null;
            if (compactOriginRequest)
            {
                if (string.IsNullOrWhiteSpace(continuation.OriginRequestId) ||
                    !session.RequestLedger.TryGetValue(
                        continuation.OriginRequestId, out origin) ||
                    !origin.ContinuationIds.Contains(continuationId))
                    throw new InvalidOperationException(
                        "fair stochastic continuation lost its request-ledger owner");
            }
            if (continuation.CheckpointBytes < 0 ||
                session.ActiveCheckpointBytes < continuation.CheckpointBytes ||
                lifecycle.ActiveCheckpointBytes < continuation.CheckpointBytes)
                throw new InvalidOperationException(
                    "fair stochastic continuation byte accounting is inconsistent");
            if (establishTombstone)
            {
                session.ContinuationTombstones.Touch(
                    continuationId,
                    session.SessionId,
                    "fair-stochastic-continuation",
                    session.SessionCapability);
            }
            if (!session.Continuations.Remove(continuationId))
                throw new InvalidOperationException(
                    "fair stochastic continuation index changed during release");
            try
            {
                session.ActiveCheckpointBytes -= continuation.CheckpointBytes;
                lifecycle.ActiveCheckpointBytes -= continuation.CheckpointBytes;
                if (origin != null)
                {
                    if (!origin.ContinuationIds.Remove(continuationId))
                        throw new InvalidOperationException(
                            "fair stochastic request ledger changed during release");
                    if (origin.ContinuationIds.Count == 0)
                        FairCompactTerminalRequest(
                            lifecycle, session, origin, origin.RequestCapability);
                }
            }
            finally
            {
                FairReleaseContinuationSecret(continuation);
            }
            return true;
        }

        private static void FairCompactTerminalRequest(
            FairSimulationLifecycle lifecycle,
            FairSessionRecord session,
            FairRequestRecord ledger,
            byte[] suppliedCapability)
        {
            if (lifecycle == null || session == null || ledger == null)
                throw new ArgumentNullException("fair stochastic terminal request");
            if (ledger.ContinuationIds.Count != 0)
                throw new InvalidOperationException(
                    "fair stochastic request is not terminal");
            if (!BoundedSecretOwnerTombstoneCache.FixedTimeEquals(
                    ledger.RequestCapability, suppliedCapability))
                throw new InvalidOperationException(
                    "fair stochastic terminal request ownership mismatch");
            if (ledger.ResponseBytes < 0 ||
                session.RequestLedgerBytes < ledger.ResponseBytes ||
                !session.RequestLedger.TryGetValue(
                    ledger.RequestId, out var indexed) ||
                !ReferenceEquals(indexed, ledger))
                throw new InvalidOperationException(
                    "fair stochastic terminal request accounting is inconsistent");
            var nextCompacted = checked(
                lifecycle.CompactedTerminalRequestCount + 1L);
            session.RequestTombstones.Touch(
                ledger.RequestId,
                session.SessionId,
                "fair-stochastic-request",
                suppliedCapability);
            if (!session.RequestLedger.Remove(ledger.RequestId))
                throw new InvalidOperationException(
                    "fair stochastic terminal request index changed during compaction");
            session.RequestLedgerBytes -= ledger.ResponseBytes;
            BoundedSecretOwnerTombstoneCache.Wipe(ledger.RequestCapability);
            lifecycle.CompactedTerminalRequestCount = nextCompacted;
        }

        private static JObject FairSessionOpenFailure(
            string simulationId,
            string sessionId,
            string reason,
            bool qualificationRequired)
        {
            return new JObject
            {
                ["schema"] = FairSessionOpenSchema,
                ["opened"] = false,
                ["simulation_id"] = simulationId,
                ["session_id"] = sessionId,
                ["reason"] = reason,
                ["qualification_required"] = qualificationRequired
            };
        }

        private static JObject FairSessionOpenSuccess(
            string simulationId,
            string sessionId,
            JObject descriptor)
        {
            return new JObject
            {
                ["schema"] = FairSessionOpenSchema,
                ["opened"] = true,
                ["simulation_id"] = simulationId,
                ["session_id"] = sessionId,
                ["session"] = descriptor.DeepClone()
            };
        }

        private static JObject FairSessionReleaseResponse(
            string simulationId,
            string sessionId,
            string requestId,
            string runtimeDigest,
            string runtimeEpoch,
            int releasedContinuationCount,
            bool alreadyAbsent)
        {
            return new JObject
            {
                ["schema"] = FairSessionReleaseSchema,
                ["simulation_id"] = simulationId,
                ["session_id"] = sessionId,
                ["request_id"] = requestId,
                ["runtime_identity_sha256"] = runtimeDigest,
                ["runtime_binding_epoch"] = runtimeEpoch,
                ["released"] = true,
                ["released_continuation_count"] = releasedContinuationCount,
                ["already_absent"] = alreadyAbsent
            };
        }

        private static JObject FairSessionDescriptor(FairSessionRecord session)
        {
            return new JObject
            {
                ["schema"] = FairSessionSchema,
                ["simulation_id"] = session.SimulationId,
                ["session_id"] = session.SessionId,
                ["lineage_id"] = session.LineageId,
                ["session_index"] = session.SessionIndex,
                ["sampling_mode"] = session.SamplingMode,
                ["mechanism"] = FairMechanism,
                ["live_hidden_rng_independent"] = true,
                ["external_authorization_bound"] = !session.QualificationOnly,
                ["authorization_reference_sha256"] =
                    session.AuthorizationReferenceSha256,
                ["runtime_identity_sha256"] = session.RuntimeIdentitySha256,
                ["runtime_binding_epoch"] = session.RuntimeBindingEpoch,
                ["preflight_id"] = session.PreflightId,
                ["root_state_binding_sha256"] =
                    session.RootStateBindingSha256,
                ["runtime"] = session.Runtime.DeepClone(),
                ["root_state_copied"] = true,
                ["root_key_semantics"] = "session_lineage",
                ["opaque"] = true,
                ["policy_visible"] = false,
                ["limits"] = FairSessionLimits()
            };
        }

        private static JObject FairSessionLimits()
        {
            return new JObject
            {
                ["max_sessions_per_simulation"] = FairMaxSessionsPerSimulation,
                ["max_actions_per_branch"] = FairMaxActionsPerBranch,
                ["max_samples_per_action"] = FairMaxSamplesPerAction,
                ["max_outcomes_per_call"] = FairMaxOutcomesPerCall,
                ["max_active_continuations_per_session"] =
                    FairMaxContinuationsPerSession,
                ["max_active_continuations_per_simulation"] =
                    FairMaxContinuationsPerSimulation,
                ["max_continuation_depth"] = FairMaxContinuationDepth,
                ["max_release_batch"] = FairMaxReleaseBatch,
                ["checkpoint_byte_accounting"] =
                    FairCheckpointByteAccounting,
                ["max_checkpoint_bytes"] = FairMaxCheckpointBytes,
                ["max_active_checkpoint_bytes_per_session"] =
                    FairMaxCheckpointBytesPerSession,
                ["max_active_checkpoint_bytes_per_simulation"] =
                    FairMaxCheckpointBytesPerSimulation,
                ["max_request_ledger_entries_per_session"] =
                    FairMaxRequestLedgerEntriesPerSession,
                ["max_request_ledger_bytes_per_session"] =
                    FairMaxRequestLedgerBytesPerSession,
                ["max_request_tombstones_per_session"] =
                    FairMaxRequestTombstonesPerSession,
                ["max_session_tombstones_per_simulation"] =
                    FairMaxSessionTombstonesPerSimulation,
                ["max_continuation_tombstones_per_session"] =
                    FairMaxContinuationTombstonesPerSession,
                ["max_inflight_operations_per_session"] =
                    FairMaxInflightPerSession,
                ["max_request_bytes"] = FairMaxRequestBytes,
                ["max_response_bytes"] = FairMaxResponseBytes
            };
        }

        private JObject FairValidatePreflightReference(
            JToken token,
            string rootBinding,
            FairRuntimeBinding binding)
        {
            if (!(token is JObject value))
                throw new ArgumentException(
                    "fair stochastic preflight reference must be an object");
            FairRuntimeRequireExactFields(
                value,
                "fair stochastic preflight reference",
                "schema",
                "preflight_id",
                "root_state_binding_sha256",
                "runtime_identity_sha256",
                "runtime_binding_epoch",
                "recheck_policy");
            FairRuntimeRequireExactString(
                value["schema"],
                FairRuntimePreflightReferenceSchema,
                "fair stochastic preflight reference schema");
            FairRuntimeRequireCallerOwnedId(
                value["preflight_id"],
                FairPreflightIdPrefix,
                32,
                "fair stochastic preflight reference preflight_id");
            if (!string.Equals(
                    FairRuntimeRequireSha256(
                        value["root_state_binding_sha256"],
                        "fair stochastic preflight root binding"),
                    rootBinding,
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "fair stochastic root state changed after preflight");
            if (!string.Equals(
                    FairRuntimeRequireSha256(
                        value["runtime_identity_sha256"],
                        "fair stochastic preflight runtime identity"),
                    binding.RuntimeIdentitySha256,
                    StringComparison.Ordinal) ||
                !string.Equals(
                    FairRequireIdentifier(
                        value["runtime_binding_epoch"],
                        "fair stochastic preflight runtime epoch"),
                    binding.RuntimeBindingEpoch,
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "fair stochastic runtime changed after preflight");
            FairRuntimeRequireExactString(
                value["recheck_policy"],
                "every_session_rpc",
                "fair stochastic preflight recheck policy");
            return (JObject)value.DeepClone();
        }

        private JObject FairValidateAuthorizationReference(
            JToken token,
            string mode,
            FairRuntimeBinding binding)
        {
            if (!(token is JObject value))
                throw new ArgumentException(
                    "fair stochastic authorization reference must be an object");
            FairRuntimeRequireExactFields(
                value,
                "fair stochastic authorization reference",
                "schema",
                "profile",
                "authority",
                "sampling_mode",
                "runtime_identity_sha256",
                "qualification_evidence_sha256",
                "operator_authorized",
                "bridge_operator_allowlist_required");
            FairRuntimeRequireExactString(
                value["schema"],
                FairAuthorizationReferenceSchema,
                "fair stochastic authorization reference schema");
            FairRuntimeRequireExactString(
                value["profile"],
                FairAuthorizationProfile,
                "fair stochastic authorization profile");
            FairRuntimeRequireExactString(
                value["authority"],
                "external_operator_registry",
                "fair stochastic authorization authority");
            if (!string.Equals(
                    FairRuntimeRequireSamplingMode(
                        value["sampling_mode"],
                        "fair stochastic authorization sampling mode"),
                    mode,
                    StringComparison.Ordinal))
                throw new ArgumentException(
                    "fair stochastic authorization sampling mode mismatch");
            if (!string.Equals(
                    FairRuntimeRequireSha256(
                        value["runtime_identity_sha256"],
                        "fair stochastic authorization runtime identity"),
                    binding.RuntimeIdentitySha256,
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "fair stochastic authorization targets another runtime");
            FairRuntimeRequireSha256(
                value["qualification_evidence_sha256"],
                "fair stochastic authorization evidence digest");
            FairRequireTrue(
                value["operator_authorized"],
                "fair stochastic authorization operator_authorized");
            FairRequireTrue(
                value["bridge_operator_allowlist_required"],
                "fair stochastic authorization bridge allowlist requirement");
            return (JObject)value.DeepClone();
        }

        private FairSimulationLifecycle FairLifecycleFor(
            string simulationId,
            bool create)
        {
            if (_fairSimulationLifecycles.TryGetValue(
                    simulationId, out var lifecycle))
                return lifecycle;
            if (!create) return null;
            lifecycle = new FairSimulationLifecycle();
            _fairSimulationLifecycles.Add(simulationId, lifecycle);
            return lifecycle;
        }

        private static int FairNextSessionIndex(FairSimulationLifecycle lifecycle)
        {
            var occupied = new HashSet<int>(
                lifecycle.Sessions.Values.Select(session => session.SessionIndex));
            for (var index = 0; index < FairMaxSessionsPerSimulation; index++)
                if (!occupied.Contains(index)) return index;
            throw new InvalidOperationException(
                "fair stochastic session capacity is exhausted");
        }

        private static SnapshotRecord FairClonePrivateCheckpoint(
            SnapshotRecord source,
            string owner)
        {
            if (source == null) throw new ArgumentNullException(nameof(source));
            RequireCompleteSnapshotIntegrity(source, "fair stochastic private clone");
            SnapshotRecord clone = null;
            try
            {
                clone = new SnapshotRecord
                {
                    HandleDomain = ResourceHandleDomain.InternalCheckpoint,
                    OwnerKey = owner,
                    RootProvenance = source.RootProvenance,
                    BattleIdentifier = source.BattleIdentifier,
                    SimulationId = source.SimulationId,
                    OwningServerBattleManager = source.OwningServerBattleManager,
                    StateHash = source.StateHash,
                    EngineStateHash = source.EngineStateHash,
                    Serialized = source.Serialized,
                    UnityRandomState = source.UnityRandomState,
                    SimulationBacteriaRuntime = CloneBacteriaRuntimeSnapshot(
                        source.SimulationBacteriaRuntime),
                    OpaqueIdentityRegistrySnapshot =
                        source.OpaqueIdentityRegistrySnapshot?.DeepClone()
                };
                RequireCompleteSnapshotIntegrity(
                    clone,
                    "fair stochastic private clone");
                var result = clone;
                clone = null;
                return result;
            }
            finally
            {
                FairReleasePrivateCheckpoint(clone);
            }
        }

        private static long FairCheckpointBytes(SnapshotRecord state)
        {
            RequireCompleteSnapshotIntegrity(state, "fair stochastic checkpoint size");
            // This is intentionally a conservative retained-ownership charge, not
            // UTF-8 wire size or a claim to reproduce a particular CLR allocator.
            // Snapshot strings are UTF-16 in memory; the independently cloned
            // Bacteria collection topology, arrays, dictionary entries and opaque
            // engine-value references are all charged as well.  The versioned
            // accounting name is emitted in descriptors and lifecycle metrics.
            var total = 512L; // SnapshotRecord plus reference/alignment allowance.
            total = checked(total + FairRetainedStringBytes(state.OwnerKey));
            total = checked(total + FairRetainedStringBytes(state.BattleIdentifier));
            total = checked(total + FairRetainedStringBytes(state.SimulationId));
            total = checked(total + FairRetainedStringBytes(state.StateHash));
            total = checked(total + FairRetainedStringBytes(state.EngineStateHash));
            total = checked(total + FairRetainedStringBytes(state.Serialized));
            total = checked(total + 256L); // Unity RNG state/value-type allowance.
            total = checked(
                total + FairRetainedBacteriaBytes(state.SimulationBacteriaRuntime));
            total = checked(
                total + state.OpaqueIdentityEstimatedOwnedBytes);
            if (total > FairMaxCheckpointBytes)
                throw new InvalidOperationException(
                    "fair stochastic checkpoint exceeds the /2 conservative retained-byte limit");
            return total;
        }

        private static long FairRetainedBacteriaBytes(
            BacteriaRuntimeSnapshot snapshot)
        {
            if (snapshot == null)
                throw new InvalidOperationException(
                    "fair stochastic checkpoint is missing Bacteria runtime");
            var total = 512L;
            total = checked(
                total + FairRetainedStringBytes(snapshot.ImmutableFingerprint));

            var modifierSets = snapshot.ModifierSets ?? new List<object>();
            total = checked(total + 128L + (long)modifierSets.Count * 16L);
            foreach (var modifierSet in modifierSets)
                total = checked(total + FairRetainedOpaqueValueBytes(modifierSet));

            var instances = snapshot.Instances ??
                            new Dictionary<int, BacteriaInstanceRuntimeSnapshot>();
            total = checked(total + 256L + (long)instances.Count * 128L);
            foreach (var pair in instances)
            {
                var instance = pair.Value
                    ?? throw new InvalidOperationException(
                        "fair stochastic checkpoint contains a null Bacteria instance");
                total = checked(total + 512L);
                total = checked(
                    total + FairRetainedStringBytes(instance.RuntimeTypeName));

                var scalars = instance.ScalarFields ??
                              new Dictionary<string, object>();
                total = checked(total + 256L + (long)scalars.Count * 128L);
                foreach (var scalar in scalars)
                {
                    total = checked(
                        total + FairRetainedStringBytes(scalar.Key));
                    total = checked(
                        total + FairRetainedOpaqueValueBytes(scalar.Value));
                }

                var lists = instance.ModifierLists ??
                            new Dictionary<string, object[]>();
                total = checked(total + 256L + (long)lists.Count * 128L);
                foreach (var list in lists)
                {
                    total = checked(total + FairRetainedStringBytes(list.Key));
                    var values = list.Value ?? Array.Empty<object>();
                    total = checked(total + 128L + (long)values.Length * 16L);
                    foreach (var value in values)
                        total = checked(
                            total + FairRetainedOpaqueValueBytes(value));
                }
                total = checked(
                    total + FairRetainedOpaqueValueBytes(instance.DurationType));
                total = checked(total + 64L); // duration scalar/flags allowance.
            }
            return total;
        }

        private static long FairRetainedStringBytes(string value)
        {
            if (value == null) return 0L;
            return checked(64L + (long)value.Length * sizeof(char));
        }

        private static long FairRetainedOpaqueValueBytes(object value)
        {
            if (value == null) return 16L;
            if (value is string text) return FairRetainedStringBytes(text);
            if (value is Array array)
                return checked(256L + (long)array.LongLength * 1024L);
            // Snapshot collections retain references to immutable SoC values. A
            // deliberately high fixed charge covers the reference plus ordinary
            // boxed/value-object payload without recursively walking mutable game
            // graphs (which would itself make snapshotting unsafe and unbounded).
            return 1024L;
        }

        private static void FairRequireCheckpointCapacity(
            FairSimulationLifecycle lifecycle,
            FairSessionRecord session,
            long additionalBytes,
            int additionalContinuations)
        {
            if (additionalBytes < 0 || additionalContinuations < 0)
                throw new ArgumentOutOfRangeException(nameof(additionalBytes));
            if (session != null &&
                checked(session.ActiveCheckpointBytes + additionalBytes) >
                FairMaxCheckpointBytesPerSession)
                throw new InvalidOperationException(
                    "fair stochastic session checkpoint-byte capacity exhausted");
            if (checked(lifecycle.ActiveCheckpointBytes + additionalBytes) >
                FairMaxCheckpointBytesPerSimulation)
                throw new InvalidOperationException(
                    "fair stochastic simulation checkpoint-byte capacity exhausted");
            if (session != null &&
                checked(session.Continuations.Count + additionalContinuations) >
                FairMaxContinuationsPerSession)
                throw new InvalidOperationException(
                    "fair stochastic session continuation capacity exhausted");
            var active = lifecycle.Sessions.Values.Sum(
                value => value.Continuations.Count);
            if (checked(active + additionalContinuations) >
                FairMaxContinuationsPerSimulation)
                throw new InvalidOperationException(
                    "fair stochastic simulation continuation capacity exhausted");
        }

        private static void FairUpdateHighWater(FairSimulationLifecycle lifecycle)
        {
            var continuations = lifecycle.Sessions.Values.Sum(
                session => session.Continuations.Count);
            var inflight = lifecycle.Sessions.Values.Count(session => session.Inflight);
            lifecycle.HighWaterActiveSessions = Math.Max(
                lifecycle.HighWaterActiveSessions, lifecycle.Sessions.Count);
            lifecycle.HighWaterActiveContinuations = Math.Max(
                lifecycle.HighWaterActiveContinuations, continuations);
            lifecycle.HighWaterCheckpointBytes = Math.Max(
                lifecycle.HighWaterCheckpointBytes, lifecycle.ActiveCheckpointBytes);
            lifecycle.HighWaterInflightOperations = Math.Max(
                lifecycle.HighWaterInflightOperations, inflight);
        }

        private static void FairReleaseSessionResources(
            FairSimulationLifecycle lifecycle,
            FairSessionRecord session,
            bool accountLifecycleBytes = true)
        {
            var requestTombstones = session.RequestTombstones.Metrics();
            var continuationTombstones = session.ContinuationTombstones.Metrics();
            lifecycle.HighWaterRequestTombstones = Math.Max(
                lifecycle.HighWaterRequestTombstones,
                requestTombstones.Count);
            lifecycle.HighWaterContinuationTombstones = Math.Max(
                lifecycle.HighWaterContinuationTombstones,
                continuationTombstones.Count);
            lifecycle.ReleasedRequestTombstoneInsertions = checked(
                lifecycle.ReleasedRequestTombstoneInsertions +
                requestTombstones.Insertions);
            lifecycle.ReleasedRequestTombstoneEvictions = checked(
                lifecycle.ReleasedRequestTombstoneEvictions +
                requestTombstones.Evictions);
            lifecycle.ReleasedRequestAlreadyAbsentHits = checked(
                lifecycle.ReleasedRequestAlreadyAbsentHits +
                requestTombstones.AlreadyAbsentHits);
            lifecycle.ReleasedRequestAuthorityMismatchRejects = checked(
                lifecycle.ReleasedRequestAuthorityMismatchRejects +
                requestTombstones.AuthorityMismatchRejects);
            lifecycle.ReleasedContinuationTombstoneInsertions = checked(
                lifecycle.ReleasedContinuationTombstoneInsertions +
                continuationTombstones.Insertions);
            lifecycle.ReleasedContinuationTombstoneEvictions = checked(
                lifecycle.ReleasedContinuationTombstoneEvictions +
                continuationTombstones.Evictions);
            lifecycle.ReleasedContinuationAlreadyAbsentHits = checked(
                lifecycle.ReleasedContinuationAlreadyAbsentHits +
                continuationTombstones.AlreadyAbsentHits);
            lifecycle.ReleasedContinuationAuthorityMismatchRejects = checked(
                lifecycle.ReleasedContinuationAuthorityMismatchRejects +
                continuationTombstones.AuthorityMismatchRejects);
            foreach (var continuation in session.Continuations.Values)
                FairReleaseContinuationSecret(continuation);
            session.Continuations.Clear();
            foreach (var request in session.RequestLedger.Values)
                BoundedSecretOwnerTombstoneCache.Wipe(request.RequestCapability);
            session.RequestLedger.Clear();
            session.RequestLedgerBytes = 0;
            session.RequestTombstones.Dispose();
            session.ContinuationTombstones.Dispose();
            FairStochasticPrf.Wipe(session.RootLineageKey);
            session.RootLineageKey = null;
            BoundedSecretOwnerTombstoneCache.Wipe(session.SessionCapability);
            session.SessionCapability = null;
            if (accountLifecycleBytes)
            {
                lifecycle.ActiveCheckpointBytes = checked(
                    lifecycle.ActiveCheckpointBytes - session.ActiveCheckpointBytes);
            }
            session.ActiveCheckpointBytes = 0;
            FairReleasePrivateCheckpoint(session.RootState);
            session.RootState = null;
            session.RootCheckpointBytes = 0;
        }

        private static void FairReleaseContinuationSecret(
            FairContinuationRecord continuation)
        {
            if (continuation == null) return;
            FairStochasticPrf.Wipe(continuation.LineageKey);
            continuation.LineageKey = null;
            FairReleasePrivateCheckpoint(continuation.State);
            continuation.State = null;
            continuation.CheckpointBytes = 0;
        }

        private static void FairReleasePrivateCheckpoint(SnapshotRecord state)
        {
            if (state == null) return;
            state.Dispose();
            // Strings are immutable, so overwrite every retained reference and
            // reset the value-type RNG cursor before relinquishing the private
            // controller checkpoint to GC.
            state.OwnerKey = null;
            state.BattleIdentifier = null;
            state.SimulationId = null;
            state.OwningServerBattleManager = null;
            state.StateHash = null;
            state.EngineStateHash = null;
            state.Serialized = null;
            state.UnityRandomState = default(UnityEngine.Random.State);
            state.SimulationBacteriaRuntime = null;
        }

        private void ReleaseFairStochasticSimulationResources(string simulationId)
        {
            if (!_fairSimulationLifecycles.TryGetValue(
                    simulationId, out var lifecycle))
                return;
            FairForceReleaseFrameQualificationLeaseForSimulationDestroy(
                simulationId, lifecycle);
            foreach (var session in lifecycle.Sessions.Values)
                FairReleaseSessionResources(lifecycle, session);
            lifecycle.Sessions.Clear();
            lifecycle.SessionTombstones.Dispose();
            lifecycle.FrameQualificationTerminalResults.Dispose();
            _fairSimulationLifecycles.Remove(simulationId);
        }

        private static void FairTouchSessionTombstone(
            FairSimulationLifecycle lifecycle,
            string simulationId,
            string sessionId,
            byte[] capability)
        {
            lifecycle.SessionTombstones.Touch(
                sessionId,
                simulationId,
                "fair-stochastic-session",
                capability);
        }

        private static void FairRequireSessionCapability(
            FairSimulationLifecycle lifecycle,
            FairSessionRecord session,
            byte[] supplied)
        {
            if (BoundedSecretOwnerTombstoneCache.FixedTimeEquals(
                    session.SessionCapability, supplied)) return;
            lifecycle.OwnershipMismatchRejections++;
            throw new InvalidOperationException(
                "fair stochastic session capability ownership mismatch");
        }

        private FairSessionRecord FairRequireSessionForRpc(
            IsolatedSimulationRecord record,
            JObject parameters,
            bool cleanupAllowedAfterRuntimeChange,
            out byte[] suppliedCapability)
        {
            var sessionId = FairRuntimeRequireCallerOwnedId(
                parameters["session_id"],
                FairSessionIdPrefix,
                32,
                "fair stochastic session_id");
            suppliedCapability = FairRequireCapability(
                parameters["session_creation_token"],
                FairSessionTokenPrefix,
                "fair stochastic session_creation_token");
            var lifecycle = FairLifecycleFor(record.SimulationId, create: false)
                ?? throw new KeyNotFoundException(
                    "fair stochastic session is unavailable");
            if (!lifecycle.Sessions.TryGetValue(sessionId, out var session))
                throw new KeyNotFoundException(
                    "fair stochastic session is unavailable");
            FairRequireSessionCapability(lifecycle, session, suppliedCapability);
            var requestedRuntime = FairRuntimeRequireSha256(
                parameters["runtime_identity_sha256"],
                "fair stochastic request runtime identity");
            var requestedEpoch = FairRequireIdentifier(
                parameters["runtime_binding_epoch"],
                "fair stochastic request runtime epoch");
            FairRequireSessionRequestBinding(
                session, requestedRuntime, requestedEpoch);
            var current = ComputeFairRuntimeBinding(record);
            var changed =
                (!session.QualificationOnly && !current.ProductionBackendAvailable) ||
                !string.Equals(
                    current.RuntimeIdentitySha256,
                    session.RuntimeIdentitySha256,
                    StringComparison.Ordinal) ||
                !string.Equals(
                    current.RuntimeBindingEpoch,
                    session.RuntimeBindingEpoch,
                    StringComparison.Ordinal);
            if (changed && !cleanupAllowedAfterRuntimeChange)
                throw new InvalidOperationException(
                    "fair stochastic runtime identity or binding epoch changed");
            return session;
        }

        private void FairRequireCurrentRuntimeBinding(
            IsolatedSimulationRecord record,
            FairSessionRecord session)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            if (session == null) throw new ArgumentNullException(nameof(session));
            var current = ComputeFairRuntimeBinding(record);
            if ((!session.QualificationOnly && !current.ProductionBackendAvailable) ||
                !string.Equals(
                    current.RuntimeIdentitySha256,
                    session.RuntimeIdentitySha256,
                    StringComparison.Ordinal) ||
                !string.Equals(
                    current.RuntimeBindingEpoch,
                    session.RuntimeBindingEpoch,
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "fair stochastic runtime identity or binding epoch changed");
        }

        private static void FairRequireSessionRequestBinding(
            FairSessionRecord session,
            string runtimeDigest,
            string runtimeEpoch)
        {
            if (!string.Equals(
                    session.RuntimeIdentitySha256,
                    runtimeDigest,
                    StringComparison.Ordinal) ||
                !string.Equals(
                    session.RuntimeBindingEpoch,
                    runtimeEpoch,
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "fair stochastic request is bound to another runtime or epoch");
        }

        private static string FairSessionOpenFingerprint(JObject parameters)
        {
            var clone = (JObject)parameters.DeepClone();
            // The seed is private transport material, but it is semantically part
            // of a controller_reproducible Open.  Canonical hashing retains only
            // its digest and prevents a lost-ACK retry with a different seed from
            // adopting the first session.  The raw request array is scrubbed by
            // the endpoint finally block and is never retained or logged.
            clone.Remove("session_creation_token");
            return Sha256(FairCanonicalJson(clone));
        }

        private static byte[] FairReadControllerSeed(JToken token, string mode)
        {
            if (string.Equals(mode, "sealed_competitive", StringComparison.Ordinal))
            {
                if (token != null && token.Type != JTokenType.Null)
                    throw new ArgumentException(
                        "sealed_competitive forbids a controller seed");
                return null;
            }
            if (!(token is JArray values) || values.Count != FairStochasticPrf.KeyBytes)
                throw new ArgumentException(
                    "controller_reproducible requires a mutable 32-byte seed array");
            var result = new byte[FairStochasticPrf.KeyBytes];
            try
            {
                for (var index = 0; index < result.Length; index++)
                {
                    var value = values[index];
                    if (value == null || value.Type != JTokenType.Integer)
                        throw new ArgumentException(
                            "controller seed entries must be byte integers");
                    var number = value.Value<long>();
                    if (number < byte.MinValue || number > byte.MaxValue)
                        throw new ArgumentOutOfRangeException(
                            "controller_seed",
                            "controller seed entries must be in [0,255]");
                    result[index] = (byte)number;
                }
                return result;
            }
            catch
            {
                FairStochasticPrf.Wipe(result);
                throw;
            }
        }

        private static void FairScrubTransportSeed(JArray seed)
        {
            if (seed == null) return;
            for (var index = 0; index < seed.Count; index++)
                seed[index] = new JValue(0);
        }

        private static byte[] FairRequireCapability(
            JToken token,
            string prefix,
            string path)
        {
            var value = FairRuntimeRequireCallerOwnedId(
                token, prefix, 64, path);
            var result = new byte[32];
            try
            {
                var suffix = value.Substring(prefix.Length);
                for (var index = 0; index < result.Length; index++)
                {
                    result[index] = byte.Parse(
                        suffix.Substring(index * 2, 2),
                        NumberStyles.AllowHexSpecifier,
                        CultureInfo.InvariantCulture);
                }
                return result;
            }
            catch
            {
                BoundedSecretOwnerTombstoneCache.Wipe(result);
                throw;
            }
        }

        private static byte[] FairCloneSecret(byte[] value)
        {
            if (value == null || value.Length != 32)
                throw new ArgumentException(
                    "fair stochastic secret must contain 256 bits", nameof(value));
            var clone = new byte[value.Length];
            Buffer.BlockCopy(value, 0, clone, 0, value.Length);
            return clone;
        }

        private static string FairNewIdentifier(string prefix)
        {
            var bytes = new byte[16];
            try
            {
                using (var generator = RandomNumberGenerator.Create())
                    generator.GetBytes(bytes);
                var builder = new StringBuilder(prefix, prefix.Length + 32);
                foreach (var value in bytes) builder.Append(value.ToString("x2"));
                return builder.ToString();
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(bytes);
            }
        }

        private static string FairNewCapabilityToken(string prefix)
        {
            var bytes = new byte[32];
            try
            {
                using (var generator = RandomNumberGenerator.Create())
                    generator.GetBytes(bytes);
                var builder = new StringBuilder(prefix, prefix.Length + 64);
                foreach (var value in bytes) builder.Append(value.ToString("x2"));
                return builder.ToString();
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(bytes);
            }
        }

        private static string FairRequireIdentifier(JToken token, string path)
        {
            if (token == null || token.Type != JTokenType.String)
                throw new ArgumentException(path + " must be a JSON string");
            var value = token.Value<string>();
            if (string.IsNullOrEmpty(value) || value.Length > 128 ||
                !FairIdentifierCharacter(value[0], first: true) ||
                value.Skip(1).Any(character =>
                    !FairIdentifierCharacter(character, first: false)))
                throw new ArgumentException(path + " must be a closed opaque identifier");
            return value;
        }

        private static bool FairIdentifierCharacter(char value, bool first)
        {
            var alphaNumeric =
                (value >= 'a' && value <= 'z') ||
                (value >= 'A' && value <= 'Z') ||
                (value >= '0' && value <= '9');
            return alphaNumeric || (!first &&
                (value == '.' || value == '_' || value == ':' || value == '-'));
        }

        private static void FairRequireTrue(JToken token, string path)
        {
            if (token == null || token.Type != JTokenType.Boolean ||
                !token.Value<bool>())
                throw new ArgumentException(path + " must be true");
        }

        private static void FairRequireRequestBounds(JToken value, string path)
        {
            FairRequireWireBounds(value, path, FairMaxRequestBytes);
        }

        private static void FairRequireResponseBounds(JToken value, string path)
        {
            FairRequireWireBounds(value, path, FairMaxResponseBytes);
        }

        private static void FairRequireWireBounds(
            JToken value,
            string path,
            int byteLimit)
        {
            if (value == null) throw new ArgumentNullException(nameof(value));
            var nodes = 0;
            var pending = new Stack<Tuple<JToken, int>>();
            pending.Push(Tuple.Create(value, 0));
            while (pending.Count != 0)
            {
                var current = pending.Pop();
                nodes++;
                if (nodes > FairMaxWireNodes)
                    throw new ArgumentException(path + " exceeds the wire-node limit");
                if (current.Item2 > FairMaxWireDepth)
                    throw new ArgumentException(path + " exceeds the wire-depth limit");
                foreach (var child in current.Item1.Children())
                    pending.Push(Tuple.Create(child, current.Item2 + 1));
            }
            var bytes = Encoding.UTF8.GetByteCount(value.ToString(Formatting.None));
            if (bytes > byteLimit)
                throw new ArgumentException(path + " exceeds the wire-byte limit");
        }
    }
}
