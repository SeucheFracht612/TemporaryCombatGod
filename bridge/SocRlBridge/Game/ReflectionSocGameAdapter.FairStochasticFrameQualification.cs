using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string FairFrameQualificationBeginRequestSchema =
            "soc-fair-stochastic-frame-qualification-lease-begin-request/1";
        private const string FairFrameQualificationBeginSchema =
            "soc-fair-stochastic-frame-qualification-lease-begin/1";
        private const string FairFrameQualificationCheckRequestSchema =
            "soc-fair-stochastic-frame-qualification-lease-check-request/1";
        private const string FairFrameQualificationCheckSchema =
            "soc-fair-stochastic-frame-qualification-lease-check/1";
        private const string FairFrameQualificationFinalizeRequestSchema =
            "soc-fair-stochastic-frame-qualification-lease-finalize-request/1";
        private const string FairFrameQualificationFinalizeSchema =
            "soc-fair-stochastic-frame-qualification-lease-finalize/1";
        private const string FairFrameQualificationAbortRequestSchema =
            "soc-fair-stochastic-frame-qualification-lease-abort-request/1";
        private const string FairFrameQualificationAbortSchema =
            "soc-fair-stochastic-frame-qualification-lease-abort/1";
        private const string FairFrameQualificationLeaseIdPrefix =
            "socrl-fair-frame-lease-";
        private const string FairFrameQualificationCleanupCapabilityPrefix =
            "socrl-fair-frame-cleanup-";
        private const string FairFrameQualificationOwnerKind =
            "fair-stochastic-frame-qualification";
        private const string FairFrameQualificationIdlePhase = "idle";
        private const string FairFrameQualificationPostActionPhase = "post_action";
        private const int FairFrameQualificationMinimumChecks = 5;
        private const int FairFrameQualificationMaximumChecks = 1024;
        private static readonly string[] FairFrameBeginResponseFields =
        {
            "schema", "simulation_id", "lease_id", "phase", "status",
            "required_check_count", "accepted_check_count", "begin_frame_count",
            "cleanup_complete", "terminal_cache_metrics"
        };
        private static readonly string[] FairFrameCheckResponseFields =
        {
            "schema", "simulation_id", "lease_id", "phase", "status",
            "check_index", "frame_count", "frame_counter_wrapped",
            "accepted_check_count", "reactive_queue_depth",
            "shared_dispatch_queue_depth", "complete_engine_state_unchanged",
            "queues_empty", "runtime_binding_unchanged", "live_state_unchanged",
            "topology_unchanged"
        };
        private static readonly string[] FairFrameFinalizeResponseFields =
        {
            "schema", "simulation_id", "lease_id", "phase", "result_code",
            "finalized", "already_absent", "required_check_count",
            "accepted_check_count", "distinct_frame_count", "begin_frame_count",
            "last_frame_count", "frame_counter_wrapped", "reactive_queue_depth",
            "shared_dispatch_queue_depth", "complete_engine_state_unchanged",
            "queues_empty", "runtime_binding_unchanged", "live_state_unchanged",
            "topology_unchanged", "continuation_observe_count",
            "continuation_legal_actions_count", "continuation_release_count",
            "branch_commit_count", "branch_rollback_count",
            "session_release_count", "idempotent_retry_count", "cleanup_complete",
            "production_lifecycle_before", "production_lifecycle_after",
            "terminal_cache_metrics"
        };
        private static readonly string[] FairFrameAbortResponseFields =
        {
            "schema", "simulation_id", "lease_id", "phase", "result_code",
            "aborted", "already_absent", "cleanup_complete",
            "terminal_cache_metrics"
        };
        private static readonly string[] FairFrameTerminalMetricsFields =
        {
            "active_leases", "tombstone_count", "tombstone_capacity",
            "tombstone_insertions", "tombstone_evictions",
            "already_absent_hits", "authority_mismatch_rejections",
            "high_water_active_leases"
        };

        private sealed class FairQualificationFrameLeaseRecord
        {
            internal string SimulationId;
            internal string LeaseId;
            internal byte[] CleanupCapabilityDigest;
            internal string BeginFingerprintSha256;
            internal string QualificationRunId;
            internal string SamplingMode;
            internal string Phase;
            internal int RequiredCheckCount;
            internal int BeginFrameCount;
            internal int LastAcceptedFrameCount;
            internal int AcceptedCheckCount;
            internal JObject LastAcceptedCheckResponse;
            internal SnapshotRecord CallerRoot;
            internal FairRuntimeBinding RuntimeBinding;
            internal FairQualificationLiveCheckpoint LiveCheckpoint;
            internal FairQualificationProductionSession Production;
            internal FairQualificationProductionRequest HeldRequest;
            internal string HeldContinuationId;
            internal JObject HeldAction;
            internal JArray Actions;
            internal JObject ProductionLifecycleBefore;
            internal JObject BeginResponse;
            internal bool CleanupStarted;
        }

        private sealed class FairFrameQualificationProof
        {
            internal int ReactiveQueueDepth;
            internal int SharedDispatchQueueDepth;
        }

        private sealed class FairFrameQualificationResponseCoordinates
        {
            internal string SimulationId;
            internal string LeaseId;
            internal string Phase;
            internal int RequiredCheckCount;
            internal int AcceptedCheckCount;
            internal int BeginFrameCount;
            internal int LastAcceptedFrameCount;
        }

        private object FairStochasticFrameQualificationBegin(JObject parameters)
        {
            var transportSeed = parameters?["controller_seed"] as JArray;
            byte[] cleanupCapability = null;
            byte[] controllerSeed = null;
            byte[] rootLineageKey = null;
            byte[] activeCapabilityDigest = null;
            SnapshotRecord root = null;
            IsolatedSimulationRecord record = null;
            FairSimulationLifecycle lifecycle = null;
            FairQualificationFrameLeaseRecord lease = null;
            try
            {
                FairRequireWireBounds(
                    parameters,
                    "fair stochastic frame qualification begin",
                    4 * 1024 * 1024);
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_qualification_frame_begin",
                    "schema",
                    "qualification_run_id",
                    "simulation_id",
                    "lease_id",
                    "cleanup_capability",
                    "root_state_id",
                    "preflight",
                    "sampling_mode",
                    "phase",
                    "mechanism",
                    "controller_seed",
                    "actions",
                    "required_check_count");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairFrameQualificationBeginRequestSchema,
                    "frame qualification begin schema");
                var qualificationRunId = FairRuntimeRequireCallerOwnedId(
                    parameters["qualification_run_id"],
                    FairQualificationRunIdPrefix,
                    32,
                    "frame qualification begin qualification_run_id");
                record = RequireSimulation(parameters);
                var leaseId = FairRuntimeRequireCallerOwnedId(
                    parameters["lease_id"],
                    FairFrameQualificationLeaseIdPrefix,
                    32,
                    "frame qualification begin lease_id");
                cleanupCapability = FairRequireCapability(
                    parameters["cleanup_capability"],
                    FairFrameQualificationCleanupCapabilityPrefix,
                    "frame qualification begin cleanup_capability");
                var rootStateId = RequireHandleIdentifier(
                    parameters,
                    "root_state_id",
                    "battle.sim.fair_stochastic_qualification_frame_begin");
                RequireExactSdkIdentifier(
                    rootStateId,
                    ResourceHandleDomain.EngineState,
                    "frame qualification begin root_state_id");
                root = RequireOwnedEngineStateSnapshot(
                    record,
                    rootStateId,
                    "battle.sim.fair_stochastic_qualification_frame_begin");
                RequireCompleteSnapshotIntegrity(
                    root, "frame qualification caller root");
                var mode = FairRuntimeRequireSamplingMode(
                    parameters["sampling_mode"],
                    "frame qualification sampling_mode");
                var phase = FairRequireFrameQualificationPhase(
                    parameters["phase"],
                    "frame qualification phase");
                FairRuntimeRequireExactString(
                    parameters["mechanism"],
                    FairMechanism,
                    "frame qualification mechanism");
                controllerSeed = FairReadControllerSeed(
                    parameters["controller_seed"], mode);
                var requiredChecks = FairRequireQualificationInteger(
                    parameters["required_check_count"],
                    FairFrameQualificationMinimumChecks,
                    FairFrameQualificationMaximumChecks,
                    "frame qualification required_check_count");
                var actions = FairValidateBranchActions(parameters["actions"]);
                if (actions.Count < 2)
                    throw new ArgumentException(
                        "frame qualification requires at least two concrete actions");

                var binding = ComputeFairRuntimeBinding(
                    record, forceFullByteRebind: true);
                FairRequireFrameQualificationRealGameRuntime(binding);
                FairValidatePreflightReference(
                    parameters["preflight"],
                    CompleteEngineStateHash(root),
                    binding);
                var beginFingerprint = FairFrameQualificationBeginFingerprint(
                    parameters, controllerSeed);

                lifecycle = FairLifecycleFor(record.SimulationId, create: true);
                var active = lifecycle.FrameQualificationLease;
                if (active != null)
                {
                    FairFrameRequireActiveAuthority(
                        lifecycle, active, leaseId, cleanupCapability);
                    if (lifecycle.FrameQualificationTerminalResults.TryGet(
                            leaseId,
                            record.SimulationId,
                            FairFrameQualificationOwnerKind,
                            cleanupCapability,
                            out _,
                            out _))
                        throw new InvalidOperationException(
                            "frame qualification active/terminal ownership invariant failed");
                    if (!string.Equals(
                            active.BeginFingerprintSha256,
                            beginFingerprint,
                            StringComparison.Ordinal))
                    {
                        lifecycle.FrameQualificationAuthorityMismatchRejections++;
                        throw new InvalidOperationException(
                            "frame qualification begin replay changed");
                    }
                    if (active.BeginResponse != null)
                    {
                        FairCaptureFrameQualificationProof(record, active);
                        return FairFrameAttachTerminalCacheMetrics(
                            lifecycle,
                            (JObject)active.BeginResponse.DeepClone());
                    }

                    // A prior Begin failed after publishing its rollback authority.
                    // Retry cleanup under the same capability before attempting a
                    // fresh transaction.  Failed cleanup deliberately keeps the
                    // record and all restoration material alive for Abort/retry.
                    if (!FairCleanupFrameQualificationLease(
                            record,
                            lifecycle,
                            active,
                            preferProductionRelease: true))
                        throw new InvalidOperationException(
                            "frame qualification begin cleanup is incomplete");
                }

                if (lifecycle.FrameQualificationTerminalResults.TryGet(
                        leaseId,
                        record.SimulationId,
                        FairFrameQualificationOwnerKind,
                        cleanupCapability,
                        out var terminal,
                        out var terminalMismatch))
                {
                    if (!string.Equals(
                            terminal["schema"]?.Value<string>(),
                            FairFrameQualificationBeginSchema,
                            StringComparison.Ordinal))
                        throw new InvalidOperationException(
                            "frame qualification lease identifier was already issued");
                    return FairFrameAttachTerminalCacheMetrics(
                        lifecycle, terminal);
                }
                if (terminalMismatch)
                {
                    lifecycle.FrameQualificationAuthorityMismatchRejections++;
                    throw new InvalidOperationException(
                        "frame qualification cleanup authority mismatch");
                }
                if (lifecycle.Sessions.Count != 0)
                    throw new InvalidOperationException(
                        "frame qualification requires exclusive fair lifecycle ownership");

                var beginFrame = FairRequireUsableUnityFrameCount();
                if (!TryVerifySimulationContextFrozen(record, out var freezeError))
                    throw new InvalidOperationException(
                        "frame qualification begin requires a completely frozen simulation topology: " +
                        (freezeError ?? "unknown topology error"));
                var reactiveDepth = FairQualificationReactiveQueueDepth(record);
                var dispatchDepth = FairFrameQualificationSharedDispatchQueueDepth(record);
                if (reactiveDepth != 0 || dispatchDepth != 0)
                    throw new InvalidOperationException(
                        "frame qualification begin requires empty simulation/reactive dispatch queues");
                var live = FairCaptureQualificationLiveCheckpoint();
                var productionBefore =
                    FairQualificationProductionLifecycleMetrics(lifecycle);

                activeCapabilityDigest =
                    BoundedHashedOwnerResultCache.ComputeOwnershipDigest(
                        record.SimulationId,
                        FairFrameQualificationOwnerKind,
                        cleanupCapability);
                lease = new FairQualificationFrameLeaseRecord
                {
                    SimulationId = record.SimulationId,
                    LeaseId = leaseId,
                    CleanupCapabilityDigest = activeCapabilityDigest,
                    BeginFingerprintSha256 = beginFingerprint,
                    QualificationRunId = qualificationRunId,
                    SamplingMode = mode,
                    Phase = phase,
                    RequiredCheckCount = requiredChecks,
                    BeginFrameCount = beginFrame,
                    LastAcceptedFrameCount = beginFrame,
                    CallerRoot = root,
                    RuntimeBinding = binding,
                    LiveCheckpoint = live,
                    ProductionLifecycleBefore = productionBefore,
                    Actions = new JArray(actions.Select(
                        action => action.DeepClone()))
                };
                lifecycle.FrameQualificationLease = lease;
                lifecycle.HighWaterActiveFrameQualificationLeases = Math.Max(
                    lifecycle.HighWaterActiveFrameQualificationLeases, 1);
                activeCapabilityDigest = null;

                rootLineageKey = string.Equals(
                    mode, FairQualificationControllerMode, StringComparison.Ordinal)
                    ? FairStochasticPrf.CreateControllerRootKey(controllerSeed)
                    : FairStochasticPrf.CreateSealedRootKey();
                lease.Production = FairQualificationCreateProductionSession(
                    record, root, rootLineageKey, mode);

                if (string.Equals(
                        phase,
                        FairFrameQualificationPostActionPhase,
                        StringComparison.Ordinal) &&
                    !FairFramePrepareNonterminalContinuation(
                        record,
                        lease,
                        counters: null,
                        coordinatePrefix: "frame-begin"))
                {
                    if (!FairCleanupFrameQualificationLease(
                            record,
                            lifecycle,
                            lease,
                            preferProductionRelease: true))
                        throw new InvalidOperationException(
                            "frame qualification terminal-only cleanup is incomplete");
                    var response = new JObject
                    {
                        ["schema"] = FairFrameQualificationBeginSchema,
                        ["simulation_id"] = record.SimulationId,
                        ["lease_id"] = leaseId,
                        ["phase"] = phase,
                        ["status"] = "no_nonterminal_continuation",
                        ["required_check_count"] = requiredChecks,
                        ["accepted_check_count"] = 0,
                        ["begin_frame_count"] = beginFrame,
                        ["cleanup_complete"] = true
                    };
                    lease = null;
                    return FairFrameStoreTerminalResult(
                        lifecycle,
                        leaseId,
                        record.SimulationId,
                        cleanupCapability,
                        response);
                }

                if (string.Equals(
                        phase,
                        FairFrameQualificationPostActionPhase,
                        StringComparison.Ordinal))
                {
                    var heldContinuation = FairFrameHeldContinuation(lease);
                    RestoreSimulationSnapshotCore(record, heldContinuation.State);
                    record.UnityRandomState = heldContinuation.State.UnityRandomState;
                }
                var beginResponse = new JObject
                {
                    ["schema"] = FairFrameQualificationBeginSchema,
                    ["simulation_id"] = record.SimulationId,
                    ["lease_id"] = leaseId,
                    ["phase"] = phase,
                    ["status"] = "holding",
                    ["required_check_count"] = requiredChecks,
                    ["accepted_check_count"] = 0,
                    ["begin_frame_count"] = beginFrame,
                    ["cleanup_complete"] = false
                };
                lease.BeginResponse = beginResponse;
                FairCaptureFrameQualificationProof(record, lease);
                return FairFrameAttachTerminalCacheMetrics(
                    lifecycle, (JObject)beginResponse.DeepClone());
            }
            catch (Exception beginError)
            {
                if (lease != null &&
                    lifecycle != null &&
                    ReferenceEquals(lifecycle.FrameQualificationLease, lease) &&
                    !FairCleanupFrameQualificationLease(
                        record,
                        lifecycle,
                        lease,
                        preferProductionRelease: true))
                    throw new AggregateException(
                        "frame qualification begin failed and cleanup remains incomplete",
                        beginError,
                        new InvalidOperationException(
                            "frame qualification rollback authority remains active"));
                throw;
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(activeCapabilityDigest);
                FairStochasticPrf.Wipe(rootLineageKey);
                FairStochasticPrf.Wipe(controllerSeed);
                BoundedSecretOwnerTombstoneCache.Wipe(cleanupCapability);
                FairScrubTransportSeed(transportSeed);
                parameters?.Remove("controller_seed");
                parameters?.Remove("cleanup_capability");
                parameters?.Remove("root_state_id");
            }
        }

        private object FairStochasticFrameQualificationCheck(JObject parameters)
        {
            byte[] cleanupCapability = null;
            try
            {
                FairRequireWireBounds(
                    parameters,
                    "fair stochastic frame qualification check",
                    16 * 1024);
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_qualification_frame_check",
                    "schema",
                    "simulation_id",
                    "lease_id",
                    "cleanup_capability",
                    "expected_check_index");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairFrameQualificationCheckRequestSchema,
                    "frame qualification check schema");
                var record = RequireSimulation(parameters);
                var leaseId = FairRuntimeRequireCallerOwnedId(
                    parameters["lease_id"],
                    FairFrameQualificationLeaseIdPrefix,
                    32,
                    "frame qualification check lease_id");
                cleanupCapability = FairRequireCapability(
                    parameters["cleanup_capability"],
                    FairFrameQualificationCleanupCapabilityPrefix,
                    "frame qualification check cleanup_capability");
                var expectedIndex = FairRequireQualificationInteger(
                    parameters["expected_check_index"],
                    1,
                    FairFrameQualificationMaximumChecks,
                    "frame qualification expected_check_index");
                var lifecycle = FairLifecycleFor(
                    record.SimulationId, create: false)
                    ?? throw new InvalidOperationException(
                        "frame qualification lease is unavailable");
                var lease = lifecycle.FrameQualificationLease
                    ?? throw new InvalidOperationException(
                        "frame qualification lease is unavailable");
                FairFrameRequireActiveAuthority(
                    lifecycle, lease, leaseId, cleanupCapability);

                if (expectedIndex == lease.AcceptedCheckCount &&
                    lease.LastAcceptedCheckResponse != null)
                    return FairFrameRequireResponseShape(
                        (JObject)lease.LastAcceptedCheckResponse.DeepClone(),
                        FairFrameCheckResponseFields,
                        "frame qualification check response");
                if (expectedIndex != checked(lease.AcceptedCheckCount + 1) ||
                    expectedIndex > lease.RequiredCheckCount)
                    throw new InvalidOperationException(
                        "frame qualification check index is not the next expected index");

                var currentFrame = FairRequireUsableUnityFrameCount();
                if (currentFrame < lease.LastAcceptedFrameCount)
                    throw new InvalidOperationException(
                        "frame qualification Unity frame counter regressed or wrapped");
                if (currentFrame == lease.LastAcceptedFrameCount)
                {
                    return FairFrameRequireResponseShape(
                        new JObject
                        {
                            ["schema"] = FairFrameQualificationCheckSchema,
                            ["simulation_id"] = record.SimulationId,
                            ["lease_id"] = lease.LeaseId,
                            ["phase"] = lease.Phase,
                            ["status"] = "pending_frame_advance",
                            ["check_index"] = expectedIndex,
                            ["frame_count"] = currentFrame,
                            ["accepted_check_count"] = lease.AcceptedCheckCount,
                            ["reactive_queue_depth"] = JValue.CreateNull(),
                            ["shared_dispatch_queue_depth"] = JValue.CreateNull(),
                            ["complete_engine_state_unchanged"] = false,
                            ["queues_empty"] = false,
                            ["runtime_binding_unchanged"] = false,
                            ["live_state_unchanged"] = false,
                            ["topology_unchanged"] = false,
                            ["frame_counter_wrapped"] = false
                        },
                        FairFrameCheckResponseFields,
                        "frame qualification check response");
                }

                var proof = FairCaptureFrameQualificationProof(record, lease);
                lease.AcceptedCheckCount = expectedIndex;
                lease.LastAcceptedFrameCount = currentFrame;
                var response = new JObject
                {
                    ["schema"] = FairFrameQualificationCheckSchema,
                    ["simulation_id"] = record.SimulationId,
                    ["lease_id"] = lease.LeaseId,
                    ["phase"] = lease.Phase,
                    ["status"] = "accepted",
                    ["check_index"] = expectedIndex,
                    ["frame_count"] = currentFrame,
                    ["accepted_check_count"] = lease.AcceptedCheckCount,
                    ["reactive_queue_depth"] = proof.ReactiveQueueDepth,
                    ["shared_dispatch_queue_depth"] =
                        proof.SharedDispatchQueueDepth,
                    ["complete_engine_state_unchanged"] = true,
                    ["queues_empty"] = true,
                    ["runtime_binding_unchanged"] = true,
                    ["live_state_unchanged"] = true,
                    ["topology_unchanged"] = true,
                    ["frame_counter_wrapped"] = false
                };
                lease.LastAcceptedCheckResponse = response;
                return FairFrameRequireResponseShape(
                    (JObject)response.DeepClone(),
                    FairFrameCheckResponseFields,
                    "frame qualification check response");
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(cleanupCapability);
                parameters?.Remove("cleanup_capability");
            }
        }

        private sealed class FairFrameQualificationProductionCounters
        {
            internal int ContinuationObserve;
            internal int ContinuationLegalActions;
            internal int ContinuationRelease;
            internal int BranchCommit;
            internal int BranchRollback;
            internal int SessionRelease;
            internal int LostAckRetry;
        }

        private object FairStochasticFrameQualificationFinalize(JObject parameters)
        {
            byte[] cleanupCapability = null;
            FairSimulationLifecycle lifecycle = null;
            IsolatedSimulationRecord record = null;
            FairQualificationFrameLeaseRecord lease = null;
            try
            {
                FairRequireWireBounds(
                    parameters,
                    "fair stochastic frame qualification finalize",
                    16 * 1024);
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_qualification_frame_finalize",
                    "schema",
                    "simulation_id",
                    "lease_id",
                    "cleanup_capability");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairFrameQualificationFinalizeRequestSchema,
                    "frame qualification finalize schema");
                record = RequireSimulation(parameters);
                var leaseId = FairRuntimeRequireCallerOwnedId(
                    parameters["lease_id"],
                    FairFrameQualificationLeaseIdPrefix,
                    32,
                    "frame qualification finalize lease_id");
                cleanupCapability = FairRequireCapability(
                    parameters["cleanup_capability"],
                    FairFrameQualificationCleanupCapabilityPrefix,
                    "frame qualification finalize cleanup_capability");
                lifecycle = FairLifecycleFor(record.SimulationId, create: false)
                    ?? throw new InvalidOperationException(
                        "frame qualification lease is unavailable");
                lease = lifecycle.FrameQualificationLease;
                if (lease == null)
                {
                    if (!lifecycle.FrameQualificationTerminalResults.TryGet(
                            leaseId,
                            record.SimulationId,
                            FairFrameQualificationOwnerKind,
                            cleanupCapability,
                            out var terminal,
                            out var mismatch))
                    {
                        if (mismatch)
                            lifecycle.FrameQualificationAuthorityMismatchRejections++;
                        throw new InvalidOperationException(
                            "frame qualification lease is unavailable");
                    }
                    if (string.Equals(
                            terminal["schema"]?.Value<string>(),
                            FairFrameQualificationFinalizeSchema,
                            StringComparison.Ordinal))
                        return FairFrameAttachTerminalCacheMetrics(
                            lifecycle, terminal);
                    return FairFrameAttachTerminalCacheMetrics(
                        lifecycle,
                        FairFrameAlreadyAbsentFinalizeResponse(
                            record.SimulationId, leaseId, terminal));
                }
                FairFrameRequireActiveAuthority(
                    lifecycle, lease, leaseId, cleanupCapability);
                var responseCoordinates =
                    FairFrameCaptureResponseCoordinates(lease);

                if (lease.AcceptedCheckCount < lease.RequiredCheckCount)
                {
                    var current = FairRequireUsableUnityFrameCount();
                    if (current < lease.LastAcceptedFrameCount)
                        throw new InvalidOperationException(
                            "frame qualification Unity frame counter regressed or wrapped");
                    return FairFrameAttachTerminalCacheMetrics(
                        lifecycle,
                        FairFrameFinalizeResponse(
                            responseCoordinates,
                            resultCode: "insufficient_frames",
                            finalized: false,
                            alreadyAbsent: false,
                            cleanupComplete: false,
                            proofPassed: false,
                            productionBefore: lease.ProductionLifecycleBefore,
                            productionAfter:
                                FairQualificationProductionLifecycleMetrics(lifecycle),
                            counters:
                                new FairFrameQualificationProductionCounters()));
                }

                var counters = new FairFrameQualificationProductionCounters();
                var proofPassed = false;
                var cleanupComplete = false;
                var finalized = false;
                var resultCode = "proof_failed";
                var productionBefore = (JObject)
                    lease.ProductionLifecycleBefore.DeepClone();
                JObject productionAfter = null;
                try
                {
                    FairCaptureFrameQualificationProof(record, lease);
                    proofPassed = true;
                    if (string.Equals(
                            lease.Phase,
                            FairFrameQualificationIdlePhase,
                            StringComparison.Ordinal) &&
                        !FairFramePrepareNonterminalContinuation(
                            record,
                            lease,
                            counters,
                            "frame-finalize-idle"))
                        throw new InvalidOperationException(
                            "frame qualification idle lifecycle found no nonterminal continuation");
                    FairFrameExerciseProductionFinalize(record, lease, counters);
                    FairFrameRestoreCallerRoot(record, lease.CallerRoot);
                    FairFrameVerifyRestoredRoot(record, lease);
                    productionAfter =
                        FairQualificationProductionLifecycleMetrics(lifecycle);
                    FairQualificationRequireNoActiveProductionResources(
                        productionAfter,
                        "frame qualification finalize");
                    cleanupComplete = true;
                    finalized = true;
                    resultCode = "finalized";
                }
                catch
                {
                    cleanupComplete = FairCleanupFrameQualificationLease(
                        record, lifecycle, lease, preferProductionRelease: true);
                    resultCode = cleanupComplete ? "proof_failed" : "cleanup_failed";
                    try
                    {
                        productionAfter =
                            FairQualificationProductionLifecycleMetrics(lifecycle);
                    }
                    catch
                    {
                        productionAfter = null;
                    }
                }
                finally
                {
                    if (finalized)
                    {
                        lifecycle.FrameQualificationLease = null;
                        FairReleaseFrameQualificationLeaseReferences(lease);
                    }
                }

                var response = FairFrameFinalizeResponse(
                    responseCoordinates,
                    resultCode,
                    finalized,
                    alreadyAbsent: false,
                    cleanupComplete,
                    proofPassed: finalized && proofPassed,
                    productionBefore,
                    productionAfter,
                    counters);
                return cleanupComplete
                    ? FairFrameStoreTerminalResult(
                        lifecycle,
                        leaseId,
                        record.SimulationId,
                        cleanupCapability,
                        response)
                    : FairFrameAttachTerminalCacheMetrics(lifecycle, response);
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(cleanupCapability);
                parameters?.Remove("cleanup_capability");
            }
        }

        private object FairStochasticFrameQualificationAbort(JObject parameters)
        {
            byte[] cleanupCapability = null;
            try
            {
                FairRequireWireBounds(
                    parameters,
                    "fair stochastic frame qualification abort",
                    16 * 1024);
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_qualification_frame_abort",
                    "schema",
                    "simulation_id",
                    "lease_id",
                    "cleanup_capability");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairFrameQualificationAbortRequestSchema,
                    "frame qualification abort schema");
                var record = RequireSimulation(parameters);
                var leaseId = FairRuntimeRequireCallerOwnedId(
                    parameters["lease_id"],
                    FairFrameQualificationLeaseIdPrefix,
                    32,
                    "frame qualification abort lease_id");
                cleanupCapability = FairRequireCapability(
                    parameters["cleanup_capability"],
                    FairFrameQualificationCleanupCapabilityPrefix,
                    "frame qualification abort cleanup_capability");
                var lifecycle = FairLifecycleFor(record.SimulationId, create: true);
                var lease = lifecycle.FrameQualificationLease;
                if (lease == null)
                {
                    if (!lifecycle.FrameQualificationTerminalResults.TryGet(
                            leaseId,
                            record.SimulationId,
                            FairFrameQualificationOwnerKind,
                            cleanupCapability,
                            out var terminal,
                            out var mismatch))
                    {
                        if (mismatch)
                            lifecycle.FrameQualificationAuthorityMismatchRejections++;
                        throw new InvalidOperationException(
                            "frame qualification lease is unavailable");
                    }
                    return FairFrameAttachTerminalCacheMetrics(
                        lifecycle,
                        new JObject
                        {
                            ["schema"] = FairFrameQualificationAbortSchema,
                            ["simulation_id"] = record.SimulationId,
                            ["lease_id"] = leaseId,
                            ["phase"] = FairRequireFrameQualificationPhase(
                                terminal["phase"],
                                "frame qualification terminal phase"),
                            ["result_code"] = "already_absent",
                            ["aborted"] = false,
                            ["already_absent"] = true,
                            ["cleanup_complete"] = true
                        });
                }
                FairFrameRequireActiveAuthority(
                    lifecycle, lease, leaseId, cleanupCapability);
                var responsePhase = lease.Phase;
                var cleanupComplete = FairCleanupFrameQualificationLease(
                    record, lifecycle, lease, preferProductionRelease: true);
                var response = new JObject
                {
                    ["schema"] = FairFrameQualificationAbortSchema,
                    ["simulation_id"] = record.SimulationId,
                    ["lease_id"] = leaseId,
                    ["phase"] = responsePhase,
                    ["result_code"] = cleanupComplete ? "aborted" : "cleanup_failed",
                    ["aborted"] = cleanupComplete,
                    ["already_absent"] = false,
                    ["cleanup_complete"] = cleanupComplete
                };
                return cleanupComplete
                    ? FairFrameStoreTerminalResult(
                        lifecycle,
                        leaseId,
                        record.SimulationId,
                        cleanupCapability,
                        response)
                    : FairFrameAttachTerminalCacheMetrics(lifecycle, response);
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(cleanupCapability);
                parameters?.Remove("cleanup_capability");
            }
        }

        private void FairFrameExerciseProductionFinalize(
            IsolatedSimulationRecord record,
            FairQualificationFrameLeaseRecord lease,
            FairFrameQualificationProductionCounters counters)
        {
            var owned = lease.Production
                ?? throw new InvalidOperationException(
                    "frame qualification production session is unavailable");
            FairQualificationCallProductionContinuationObserve(
                record, owned, lease.HeldContinuationId);
            counters.ContinuationObserve++;
            FairQualificationCallProductionContinuationLegalActions(
                record, owned, lease.HeldContinuationId);
            counters.ContinuationLegalActions++;

            var rollbackRequest = FairQualificationCallProductionBranch(
                record,
                owned,
                continuationId: null,
                actions: new[] { lease.HeldAction },
                coordinate: "frame-finalize-rollback");
            var rollback = FairQualificationCallProductionRollback(
                record, owned, rollbackRequest);
            counters.BranchRollback++;
            var rollbackRetry = FairQualificationCallProductionRollback(
                record, owned, rollbackRequest);
            counters.BranchRollback++;
            if (!rollback["rolled_back"].Value<bool>() ||
                !rollbackRetry["already_absent"].Value<bool>())
                throw new InvalidOperationException(
                    "frame qualification production rollback was not idempotent");
            counters.LostAckRetry++;

            var releaseRequestId = FairNewIdentifier("");
            Func<JObject> release = () =>
                (JObject)FairStochasticContinuationRelease(new JObject
                {
                    ["schema"] = FairContinuationReleaseRequestSchema,
                    ["simulation_id"] = record.SimulationId,
                    ["session_id"] = owned.Session.SessionId,
                    ["session_creation_token"] = owned.SessionToken,
                    ["request_id"] = releaseRequestId,
                    ["runtime_identity_sha256"] =
                        owned.Session.RuntimeIdentitySha256,
                    ["runtime_binding_epoch"] =
                        owned.Session.RuntimeBindingEpoch,
                    ["continuation_ids"] = new JArray(lease.HeldContinuationId)
                });
            var released = release();
            counters.ContinuationRelease++;
            var releaseRetry = release();
            counters.ContinuationRelease++;
            if (!released["released"].Value<bool>() ||
                released["released_count"].Value<int>() != 1 ||
                !releaseRetry["released"].Value<bool>() ||
                releaseRetry["already_absent_count"].Value<int>() != 1)
                throw new InvalidOperationException(
                    "frame qualification continuation release was not idempotent");
            counters.LostAckRetry++;

            Func<JObject> commit = () =>
                (JObject)FairStochasticBranchCommit(new JObject
                {
                    ["schema"] = FairBranchCommitRequestSchema,
                    ["simulation_id"] = record.SimulationId,
                    ["session_id"] = owned.Session.SessionId,
                    ["session_creation_token"] = owned.SessionToken,
                    ["request_id"] = lease.HeldRequest.RequestId,
                    ["request_creation_token"] = lease.HeldRequest.RequestToken,
                    ["runtime_identity_sha256"] =
                        owned.Session.RuntimeIdentitySha256,
                    ["runtime_binding_epoch"] =
                        owned.Session.RuntimeBindingEpoch
                });
            var committed = commit();
            counters.BranchCommit++;
            var commitRetry = commit();
            counters.BranchCommit++;
            if (!committed["committed"].Value<bool>() ||
                !commitRetry["committed"].Value<bool>() ||
                !commitRetry["already_absent"].Value<bool>())
                throw new InvalidOperationException(
                    "frame qualification production commit was not idempotent");
            counters.LostAckRetry++;

            var sessionReleaseRequestId = FairNewIdentifier("");
            Func<JObject> releaseSession = () =>
                (JObject)FairStochasticSessionRelease(new JObject
                {
                    ["schema"] = FairSessionReleaseRequestSchema,
                    ["simulation_id"] = record.SimulationId,
                    ["session_id"] = owned.Session.SessionId,
                    ["session_creation_token"] = owned.SessionToken,
                    ["request_id"] = sessionReleaseRequestId,
                    ["runtime_identity_sha256"] =
                        owned.Session.RuntimeIdentitySha256,
                    ["runtime_binding_epoch"] =
                        owned.Session.RuntimeBindingEpoch
                });
            var sessionReleased = releaseSession();
            counters.SessionRelease++;
            var sessionReleaseRetry = releaseSession();
            counters.SessionRelease++;
            if (!sessionReleased["released"].Value<bool>() ||
                sessionReleased["already_absent"].Value<bool>() ||
                !sessionReleaseRetry["released"].Value<bool>() ||
                !sessionReleaseRetry["already_absent"].Value<bool>())
                throw new InvalidOperationException(
                    "frame qualification production session release was not idempotent");
            counters.LostAckRetry++;
        }

        private bool FairFramePrepareNonterminalContinuation(
            IsolatedSimulationRecord record,
            FairQualificationFrameLeaseRecord lease,
            FairFrameQualificationProductionCounters counters,
            string coordinatePrefix)
        {
            var owned = lease?.Production
                ?? throw new InvalidOperationException(
                    "frame qualification production session is unavailable");
            if (owned.Session == null || owned.Session.Continuations.Count != 0 ||
                lease.HeldContinuationId != null || lease.HeldRequest != null)
                throw new InvalidOperationException(
                    "frame qualification continuation preparation was not pristine");
            var actions = lease.Actions?.OfType<JObject>().ToArray() ??
                          Array.Empty<JObject>();
            if (actions.Length < 2)
                throw new InvalidOperationException(
                    "frame qualification action corpus is unavailable");

            for (var actionIndex = 0; actionIndex < actions.Length; actionIndex++)
            {
                var request = FairQualificationCallProductionBranch(
                    record,
                    owned,
                    continuationId: null,
                    actions: new[] { actions[actionIndex] },
                    coordinate: coordinatePrefix + "." + actionIndex.ToString(
                        CultureInfo.InvariantCulture));
                var continuations = FairQualificationProductionContinuations(
                    request.Response).Where(value => value != null).ToArray();
                if (continuations.Length > 1)
                    throw new InvalidOperationException(
                        "frame qualification single-action branch published multiple continuations");
                if (continuations.Length == 1)
                {
                    lease.HeldRequest = request;
                    lease.HeldContinuationId = continuations[0];
                    lease.HeldAction = (JObject)actions[actionIndex].DeepClone();
                    FairFrameHeldContinuation(lease);
                    return true;
                }

                var rollback = FairQualificationCallProductionRollback(
                    record, owned, request);
                if (counters != null) counters.BranchRollback++;
                var rollbackRetry = FairQualificationCallProductionRollback(
                    record, owned, request);
                if (counters != null)
                {
                    counters.BranchRollback++;
                    counters.LostAckRetry++;
                }
                if (!rollback["rolled_back"].Value<bool>() ||
                    !rollbackRetry["already_absent"].Value<bool>())
                    throw new InvalidOperationException(
                        "frame qualification terminal branch rollback was not idempotent");
            }
            return false;
        }

        private static FairContinuationRecord FairFrameHeldContinuation(
            FairQualificationFrameLeaseRecord lease)
        {
            var owned = lease?.Production;
            if (owned?.Session == null ||
                owned.Session.Continuations.Count != 1 ||
                lease.HeldContinuationId == null ||
                !owned.Session.Continuations.TryGetValue(
                    lease.HeldContinuationId, out var held) ||
                held?.State == null)
                throw new InvalidOperationException(
                    "frame qualification did not retain exactly one nonterminal continuation");
            return held;
        }

        private static FairFrameQualificationResponseCoordinates
            FairFrameCaptureResponseCoordinates(
                FairQualificationFrameLeaseRecord lease)
        {
            if (lease == null)
                throw new ArgumentNullException(nameof(lease));
            return new FairFrameQualificationResponseCoordinates
            {
                SimulationId = lease.SimulationId,
                LeaseId = lease.LeaseId,
                Phase = lease.Phase,
                RequiredCheckCount = lease.RequiredCheckCount,
                AcceptedCheckCount = lease.AcceptedCheckCount,
                BeginFrameCount = lease.BeginFrameCount,
                LastAcceptedFrameCount = lease.LastAcceptedFrameCount
            };
        }

        private static JObject FairFrameFinalizeResponse(
            FairFrameQualificationResponseCoordinates coordinates,
            string resultCode,
            bool finalized,
            bool alreadyAbsent,
            bool cleanupComplete,
            bool proofPassed,
            JObject productionBefore,
            JObject productionAfter,
            FairFrameQualificationProductionCounters counters)
        {
            return new JObject
            {
                ["schema"] = FairFrameQualificationFinalizeSchema,
                ["simulation_id"] = coordinates.SimulationId,
                ["lease_id"] = coordinates.LeaseId,
                ["phase"] = coordinates.Phase,
                ["result_code"] = resultCode,
                ["finalized"] = finalized,
                ["already_absent"] = alreadyAbsent,
                ["required_check_count"] = coordinates.RequiredCheckCount,
                ["accepted_check_count"] = coordinates.AcceptedCheckCount,
                ["distinct_frame_count"] = alreadyAbsent
                    ? 0
                    : checked(coordinates.AcceptedCheckCount + 1),
                ["begin_frame_count"] = coordinates.BeginFrameCount,
                ["last_frame_count"] = coordinates.LastAcceptedFrameCount,
                ["frame_counter_wrapped"] = false,
                ["complete_engine_state_unchanged"] = proofPassed,
                ["reactive_queue_depth"] = proofPassed
                    ? new JValue(0)
                    : JValue.CreateNull(),
                ["shared_dispatch_queue_depth"] = proofPassed
                    ? new JValue(0)
                    : JValue.CreateNull(),
                ["queues_empty"] = proofPassed,
                ["runtime_binding_unchanged"] = proofPassed,
                ["live_state_unchanged"] = proofPassed,
                ["topology_unchanged"] = proofPassed,
                ["continuation_observe_count"] = counters.ContinuationObserve,
                ["continuation_legal_actions_count"] =
                    counters.ContinuationLegalActions,
                ["continuation_release_count"] = counters.ContinuationRelease,
                ["branch_commit_count"] = counters.BranchCommit,
                ["branch_rollback_count"] = counters.BranchRollback,
                ["session_release_count"] = counters.SessionRelease,
                ["idempotent_retry_count"] = counters.LostAckRetry,
                ["production_lifecycle_before"] =
                    productionBefore?.DeepClone() ?? JValue.CreateNull(),
                ["production_lifecycle_after"] =
                    productionAfter?.DeepClone() ?? JValue.CreateNull(),
                ["cleanup_complete"] = cleanupComplete
            };
        }

        private static JObject FairFrameAlreadyAbsentFinalizeResponse(
            string simulationId,
            string leaseId,
            JObject terminal)
        {
            var required = terminal?["required_check_count"]?.Value<int>() ??
                           FairFrameQualificationMinimumChecks;
            var accepted = terminal?["accepted_check_count"]?.Value<int>() ?? 0;
            var begin = terminal?["begin_frame_count"]?.Value<int>() ?? 0;
            var last = terminal?["last_frame_count"]?.Value<int>() ?? begin;
            var coordinates = new FairFrameQualificationResponseCoordinates
            {
                SimulationId = simulationId,
                LeaseId = leaseId,
                Phase = FairRequireFrameQualificationPhase(
                    terminal?["phase"],
                    "frame qualification terminal phase"),
                RequiredCheckCount = required,
                AcceptedCheckCount = accepted,
                BeginFrameCount = begin,
                LastAcceptedFrameCount = last
            };
            return FairFrameFinalizeResponse(
                coordinates,
                "already_absent",
                finalized: false,
                alreadyAbsent: true,
                cleanupComplete: true,
                proofPassed: false,
                productionBefore: null,
                productionAfter: null,
                counters: new FairFrameQualificationProductionCounters());
        }

        private FairFrameQualificationProof FairCaptureFrameQualificationProof(
            IsolatedSimulationRecord record,
            FairQualificationFrameLeaseRecord lease)
        {
            if (lease?.Production?.Session == null)
                throw new InvalidOperationException(
                    "frame qualification production session is unavailable");
            SnapshotRecord expectedState;
            if (string.Equals(
                    lease.Phase,
                    FairFrameQualificationIdlePhase,
                    StringComparison.Ordinal))
            {
                if (lease.Production.Session.Continuations.Count != 0 ||
                    lease.HeldContinuationId != null || lease.HeldRequest != null)
                    throw new InvalidOperationException(
                        "idle frame qualification mutated before its final check");
                expectedState = lease.CallerRoot;
            }
            else
            {
                expectedState = FairFrameHeldContinuation(lease).State;
            }
            if (!TryVerifySimulationContextFrozen(record, out var topologyError))
                throw new InvalidOperationException(
                    "frame qualification simulation freeze topology changed: " +
                    (topologyError ?? "unknown topology error"));
            var reactiveDepth = FairQualificationReactiveQueueDepth(record);
            var dispatchDepth = FairFrameQualificationSharedDispatchQueueDepth(record);
            if (reactiveDepth != 0 || dispatchDepth != 0)
                throw new InvalidOperationException(
                    "frame qualification observed a non-empty simulation/reactive dispatch queue");
            var binding = ComputeFairRuntimeBinding(
                record, forceFullByteRebind: true);
            FairRequireQualificationBinding(
                lease.RuntimeBinding, binding, "frame qualification check");
            var live = FairCaptureQualificationLiveCheckpoint();
            FairRequireQualificationLiveUnchanged(
                lease.LiveCheckpoint, live, "frame qualification check");
            var checkpoint = CaptureSimulationCheckpoint(
                record, record.UnityRandomState);
            try
            {
                RequireExactEngineStateEquality(
                    expectedState,
                    checkpoint,
                    "frame qualification held EngineState changed between RPCs");
            }
            finally
            {
                FairReleasePrivateCheckpoint(checkpoint);
            }
            return new FairFrameQualificationProof
            {
                ReactiveQueueDepth = reactiveDepth,
                SharedDispatchQueueDepth = dispatchDepth
            };
        }

        private void FairFrameVerifyRestoredRoot(
            IsolatedSimulationRecord record,
            FairQualificationFrameLeaseRecord lease,
            FairQualificationLiveCheckpoint expectedLiveCheckpoint = null)
        {
            if (!TryVerifySimulationContextFrozen(record, out var topologyError))
                throw new InvalidOperationException(
                    "frame qualification exit topology changed: " +
                    (topologyError ?? "unknown topology error"));
            if (FairQualificationReactiveQueueDepth(record) != 0 ||
                FairFrameQualificationSharedDispatchQueueDepth(record) != 0)
                throw new InvalidOperationException(
                    "frame qualification exit queues were not empty");
            var binding = ComputeFairRuntimeBinding(
                record, forceFullByteRebind: true);
            FairRequireQualificationBinding(
                lease.RuntimeBinding, binding, "frame qualification exit");
            FairRequireQualificationLiveUnchanged(
                expectedLiveCheckpoint ?? lease.LiveCheckpoint,
                FairCaptureQualificationLiveCheckpoint(),
                "frame qualification exit");
            var rootProof = CaptureSimulationCheckpoint(
                record, record.UnityRandomState);
            try
            {
                RequireExactEngineStateEquality(
                    lease.CallerRoot,
                    rootProof,
                    "frame qualification did not restore the caller root");
            }
            finally
            {
                FairReleasePrivateCheckpoint(rootProof);
            }
        }

        private static void FairRequireFrameQualificationRealGameRuntime(
            FairRuntimeBinding binding)
        {
            var runtime = binding?.Runtime;
            if (runtime?["real_game"]?.Type != JTokenType.Boolean ||
                !runtime["real_game"].Value<bool>() ||
                runtime["qualification_fixture"]?.Type != JTokenType.Boolean ||
                runtime["qualification_fixture"].Value<bool>())
                throw new InvalidOperationException(
                    "frame qualification requires a bound non-fixture real-game runtime");
        }

        private static int FairRequireUsableUnityFrameCount()
        {
            var frame = Time.frameCount;
            if (frame < 0)
                throw new InvalidOperationException(
                    "Unity frame counter is unavailable, negative, regressed, or wrapped");
            return frame;
        }

        private int FairFrameQualificationSharedDispatchQueueDepth(
            IsolatedSimulationRecord record)
        {
            var queue = RequireCurrentSimulationDispatchQueue(
                record, null, "frame-qualification-queue-capture");
            var baseline = CaptureDispatchQueueBaseline(queue);
            return checked(
                baseline.MessageItems.Count + baseline.ServerClientItems.Count);
        }

        private static string FairFrameQualificationBeginFingerprint(
            JObject parameters,
            byte[] controllerSeed)
        {
            var clone = (JObject)parameters.DeepClone();
            clone.Remove("cleanup_capability");
            clone.Remove("controller_seed");
            clone["controller_seed_sha256"] = controllerSeed == null
                ? JValue.CreateNull()
                : new JValue(Sha256(string.Join(
                    ",", controllerSeed.Select(
                        value => value.ToString(
                            CultureInfo.InvariantCulture)))));
            return Sha256(FairCanonicalJson(clone));
        }

        private static string FairRequireFrameQualificationPhase(
            JToken token,
            string path)
        {
            if (token?.Type != JTokenType.String)
                throw new ArgumentException(path + " must be a string");
            var value = token.Value<string>();
            if (!string.Equals(
                    value,
                    FairFrameQualificationIdlePhase,
                    StringComparison.Ordinal) &&
                !string.Equals(
                    value,
                    FairFrameQualificationPostActionPhase,
                    StringComparison.Ordinal))
                throw new ArgumentException(path + " is unsupported");
            return value;
        }

        private static JObject FairFrameStoreTerminalResult(
            FairSimulationLifecycle lifecycle,
            string leaseId,
            string simulationId,
            byte[] cleanupCapability,
            JObject response)
        {
            if (lifecycle.FrameQualificationLease != null)
                throw new InvalidOperationException(
                    "frame qualification terminal result cannot coexist with an active lease");
            lifecycle.FrameQualificationTerminalResults.Touch(
                leaseId,
                simulationId,
                FairFrameQualificationOwnerKind,
                cleanupCapability,
                response);
            var enriched = FairFrameAttachTerminalCacheMetrics(
                lifecycle, response);
            lifecycle.FrameQualificationTerminalResults.Touch(
                leaseId,
                simulationId,
                FairFrameQualificationOwnerKind,
                cleanupCapability,
                enriched);
            return enriched;
        }

        private void FairRequireFrameQualificationRpcAccess(
            string method,
            JObject parameters)
        {
            if (string.IsNullOrEmpty(method) ||
                !method.StartsWith("battle.sim.", StringComparison.Ordinal) ||
                parameters?["simulation_id"]?.Type != JTokenType.String)
                return;
            var simulationId = parameters["simulation_id"].Value<string>();
            if (string.IsNullOrEmpty(simulationId) ||
                !_fairSimulationLifecycles.TryGetValue(
                    simulationId, out var lifecycle) ||
                lifecycle.FrameQualificationLease == null)
                return;
            switch (method)
            {
                case "battle.sim.fair_stochastic_qualification_frame_begin":
                case "battle.sim.fair_stochastic_qualification_frame_check":
                case "battle.sim.fair_stochastic_qualification_frame_finalize":
                case "battle.sim.fair_stochastic_qualification_frame_abort":
                case "battle.sim.destroy":
                    return;
                default:
                    throw new InvalidOperationException(
                        "simulation RPC is blocked by an active frame qualification lease");
            }
        }

        private static void FairFrameRequireActiveAuthority(
            FairSimulationLifecycle lifecycle,
            FairQualificationFrameLeaseRecord lease,
            string leaseId,
            byte[] cleanupCapability)
        {
            var digest = BoundedHashedOwnerResultCache.ComputeOwnershipDigest(
                lease.SimulationId,
                FairFrameQualificationOwnerKind,
                cleanupCapability);
            try
            {
                if (string.Equals(lease.LeaseId, leaseId, StringComparison.Ordinal) &&
                    BoundedSecretOwnerTombstoneCache.FixedTimeEquals(
                        lease.CleanupCapabilityDigest, digest))
                    return;
                lifecycle.FrameQualificationAuthorityMismatchRejections++;
                throw new InvalidOperationException(
                    "frame qualification cleanup authority mismatch");
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(digest);
            }
        }

        private static JObject FairFrameAttachTerminalCacheMetrics(
            FairSimulationLifecycle lifecycle,
            JObject response)
        {
            var owned = (JObject)response.DeepClone();
            owned.Remove("terminal_cache_metrics");
            var metrics = lifecycle.FrameQualificationTerminalResults.Metrics();
            owned["terminal_cache_metrics"] = new JObject
            {
                ["active_leases"] =
                    lifecycle.FrameQualificationLease == null ? 0 : 1,
                ["tombstone_count"] = metrics.Count,
                ["tombstone_capacity"] = metrics.Capacity,
                ["tombstone_insertions"] = metrics.Insertions,
                ["tombstone_evictions"] = metrics.Evictions,
                ["already_absent_hits"] = metrics.AlreadyAbsentHits,
                ["authority_mismatch_rejections"] = checked(
                    metrics.AuthorityMismatchRejections +
                    lifecycle.FrameQualificationAuthorityMismatchRejections),
                ["high_water_active_leases"] =
                    lifecycle.HighWaterActiveFrameQualificationLeases
            };
            FairFrameRequireResponseShape(
                (JObject)owned["terminal_cache_metrics"],
                FairFrameTerminalMetricsFields,
                "frame qualification terminal metrics");
            var schema = owned["schema"]?.Value<string>();
            if (string.Equals(
                    schema,
                    FairFrameQualificationBeginSchema,
                    StringComparison.Ordinal))
                return FairFrameRequireResponseShape(
                    owned,
                    FairFrameBeginResponseFields,
                    "frame qualification begin response");
            if (string.Equals(
                    schema,
                    FairFrameQualificationFinalizeSchema,
                    StringComparison.Ordinal))
                return FairFrameRequireResponseShape(
                    owned,
                    FairFrameFinalizeResponseFields,
                    "frame qualification finalize response");
            if (string.Equals(
                    schema,
                    FairFrameQualificationAbortSchema,
                    StringComparison.Ordinal))
                return FairFrameRequireResponseShape(
                    owned,
                    FairFrameAbortResponseFields,
                    "frame qualification abort response");
            throw new InvalidOperationException(
                "frame qualification terminal response schema is unsupported");
        }

        private static JObject FairFrameRequireResponseShape(
            JObject response,
            IReadOnlyCollection<string> expectedFields,
            string path)
        {
            if (response == null || expectedFields == null)
                throw new InvalidOperationException(path + " is unavailable");
            var actual = new HashSet<string>(
                response.Properties().Select(property => property.Name),
                StringComparer.Ordinal);
            if (actual.Count != expectedFields.Count ||
                expectedFields.Any(field => !actual.Contains(field)))
                throw new InvalidOperationException(path + " shape is inconsistent");
            return response;
        }

        private void FairFrameRestoreCallerRoot(
            IsolatedSimulationRecord record,
            SnapshotRecord root)
        {
            if (record == null || root == null)
                throw new InvalidOperationException(
                    "frame qualification root restoration is unavailable");
            RestoreSimulationSnapshotCore(record, root);
            record.UnityRandomState = root.UnityRandomState;
            var proof = CaptureSimulationCheckpoint(record, record.UnityRandomState);
            try
            {
                RequireExactEngineStateEquality(
                    root,
                    proof,
                    "frame qualification root restoration was not exact");
            }
            finally
            {
                FairReleasePrivateCheckpoint(proof);
            }
        }

        private bool FairCleanupFrameQualificationLease(
            IsolatedSimulationRecord record,
            FairSimulationLifecycle lifecycle,
            FairQualificationFrameLeaseRecord lease,
            bool preferProductionRelease)
        {
            if (lease == null) return true;
            if (lifecycle == null ||
                !ReferenceEquals(lifecycle.FrameQualificationLease, lease) ||
                lease.CleanupStarted)
                return false;
            lease.CleanupStarted = true;
            var complete = false;
            try
            {
                FairQualificationLiveCheckpoint cleanupLiveCheckpoint;
                try
                {
                    // Historical Begin-to-now drift invalidates qualification,
                    // but it must not make owner-authorized cleanup impossible.
                    // Prove instead that this cleanup attempt itself does not
                    // mutate the independently progressing rendered live battle.
                    cleanupLiveCheckpoint =
                        FairCaptureQualificationLiveCheckpoint();
                }
                catch
                {
                    return false;
                }
                try
                {
                    if (preferProductionRelease &&
                        lease.Production?.Lifecycle?.Sessions.ContainsKey(
                            lease.Production.Session.SessionId) == true)
                        FairQualificationReleaseProductionSession(
                            record, lease.Production);
                }
                catch
                {
                    // Abort cleanup may use the in-process release path after a
                    // production RPC failed.  Completion is still contingent on
                    // the measured zero-resource and exact-root proofs below.
                }
                try
                {
                    FairQualificationForceReleaseProductionSession(
                        lease.Production);
                }
                catch
                {
                    return false;
                }

                try
                {
                    FairFrameRestoreCallerRoot(record, lease.CallerRoot);
                    FairFrameVerifyRestoredRoot(
                        record, lease, cleanupLiveCheckpoint);
                    var metrics =
                        FairQualificationProductionLifecycleMetrics(lifecycle);
                    FairQualificationRequireNoActiveProductionResources(
                        metrics,
                        "frame qualification cleanup");
                    if (lease.Production?.Session != null &&
                        lifecycle.Sessions.ContainsKey(
                            lease.Production.Session.SessionId))
                        throw new InvalidOperationException(
                            "frame qualification cleanup retained its production session");
                    complete = true;
                    return true;
                }
                catch
                {
                    return false;
                }
            }
            finally
            {
                if (complete)
                {
                    lifecycle.FrameQualificationLease = null;
                    FairReleaseFrameQualificationLeaseReferences(lease);
                }
                else
                {
                    // This is a reentrancy guard, not a terminal state.  Preserve
                    // the hashed authority and every root/runtime reference so the
                    // same caller can retry Abort/Finalize/Destroy cleanup.
                    lease.CleanupStarted = false;
                }
            }
        }

        private static void FairReleaseFrameQualificationLeaseReferences(
            FairQualificationFrameLeaseRecord lease)
        {
            if (lease == null) return;
            BoundedSecretOwnerTombstoneCache.Wipe(
                lease.CleanupCapabilityDigest);
            lease.CleanupCapabilityDigest = null;
            lease.SimulationId = null;
            lease.LeaseId = null;
            lease.BeginFingerprintSha256 = null;
            lease.QualificationRunId = null;
            lease.SamplingMode = null;
            lease.Phase = null;
            lease.RequiredCheckCount = 0;
            lease.BeginFrameCount = 0;
            lease.LastAcceptedFrameCount = 0;
            lease.AcceptedCheckCount = 0;
            lease.RuntimeBinding = null;
            lease.LiveCheckpoint = null;
            lease.CallerRoot = null;
            if (lease.HeldRequest != null)
            {
                lease.HeldRequest.RequestId = null;
                lease.HeldRequest.RequestToken = null;
                lease.HeldRequest.SampleSetId = null;
                lease.HeldRequest.Response = null;
            }
            lease.HeldRequest = null;
            lease.HeldContinuationId = null;
            lease.HeldAction = null;
            lease.Actions = null;
            lease.Production = null;
            lease.ProductionLifecycleBefore = null;
            lease.BeginResponse = null;
            lease.LastAcceptedCheckResponse = null;
        }

        private void FairForceReleaseFrameQualificationLeaseForSimulationDestroy(
            string simulationId,
            FairSimulationLifecycle lifecycle)
        {
            var lease = lifecycle?.FrameQualificationLease;
            if (lease == null) return;
            throw new InvalidOperationException(
                "active frame qualification lease survived pre-destroy cleanup");
        }

        private bool FairAbortActiveFrameQualificationLeaseForSimulationDestroy(
            IsolatedSimulationRecord record)
        {
            if (record == null ||
                !_fairSimulationLifecycles.TryGetValue(
                    record.SimulationId, out var lifecycle) ||
                lifecycle.FrameQualificationLease == null)
                return true;
            return FairCleanupFrameQualificationLease(
                record,
                lifecycle,
                lifecycle.FrameQualificationLease,
                preferProductionRelease: true);
        }
    }
}
