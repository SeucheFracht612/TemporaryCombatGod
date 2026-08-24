using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string FairProbeRequestSchema =
            "soc-fair-stochastic-probe-request/1";
        private const string FairProbeResponseSchema =
            "soc-fair-stochastic-probe/1";
        private const string FairProbeIdPrefix = "socrl-fair-probe-";
        private const string FairProbeSamplingMode = "controller_reproducible";
        private const string FairProbeMechanism =
            "independent_continuation_samples";
        // A qualification probe is intentionally replayable.  Production branch
        // requests must supply their own controller-selected sample_set_id; neither
        // the probe/session/request handle nor execution order is a PRF input.
        private const string FairProbeSampleSetId =
            "combatgod.qualification-probe.sample-set/v1";
        private const int FairProbeMaxActions = 32;
        private const int FairProbeMaxSamplesPerAction = 32;
        private const int FairProbeMaxOutcomes = 32;
        private const int FairProbeMaxSentinelRetries = 16;

        // This digest identifies the absence of a scanner result.  A normal
        // incomplete scan returns its own build-bound manifest digest instead.
        // It is not qualification evidence and cannot authorize production use.
        private const string FairProbeUnavailableManifestSha256 =
            "5373353d4d67d8485127168820cb5d03a5319eec6c5d50c769e1a70d99bfcf73";

        private static readonly HashSet<string> FairProbeFailureCodes =
            new HashSet<string>(StringComparer.Ordinal)
            {
                "atomic_publication_failed",
                "distribution_check_failed",
                "lifecycle_cleanup_failed",
                "rng_source_unverified",
                "seed_scrub_unverified",
                "sentinel_manifest_incomplete",
                "settle_failed",
                "unsupported_runtime"
            };

        private static readonly HashSet<string> FairProbeForbiddenObservationKeys =
            new HashSet<string>(StringComparer.Ordinal)
            {
                "control",
                "state_hash",
                "engine_state_hash",
                "battle_identifier",
                "snapshot_id",
                "state_id",
                "session_id",
                "continuation_id",
                "simulation_id",
                "instance_random_seed",
                "random_seed",
                "rng_state",
                "serializer_reference_id",
                "serializer_ref_id",
                "built_in_ai_target",
                "blackboard",
                "utility_score"
            };

        private sealed class FairProbeValidatedRequest
        {
            public string SimulationId;
            public string ProbeId;
            public string RootStateId;
            public int SamplesPerAction;
            public byte[] ControllerSeed;
            public List<JObject> Actions;
        }

        private sealed class FairProbeExecutionEvidence
        {
            public int ObservedSentinelRejections;
            public int VerifiedPreDeserializeRewrites;
            public int ExpectedPreDeserializeRewrites;

            public bool EverySeedRewriteVerified =>
                ExpectedPreDeserializeRewrites > 0 &&
                VerifiedPreDeserializeRewrites == ExpectedPreDeserializeRewrites;
        }

        private sealed class FairProbeRuntimeFailure : Exception
        {
            public readonly string FailureCode;

            public FairProbeRuntimeFailure(string failureCode, Exception inner = null)
                : base("Fair stochastic qualification probe failed closed.", inner)
            {
                if (!FairProbeFailureCodes.Contains(failureCode))
                    throw new ArgumentOutOfRangeException(nameof(failureCode));
                FailureCode = failureCode;
            }
        }

        /// <summary>
        /// Execute an unpublished, qualification-only stochastic sample probe.
        ///
        /// This endpoint can produce evidence but cannot produce sessions,
        /// continuations, capability claims, or qualification.  All branches stay
        /// local until the complete batch has executed and the source container,
        /// live battle, process RNG, shared dispatch queues, and root EngineState
        /// have been proved unchanged.
        /// </summary>
        private object FairStochasticProbe(JObject parameters)
        {
            // Capture the mutable transport array before validation so malformed
            // requests are scrubbed too.  A non-array value is rejected and cannot
            // be treated as secret material by this endpoint.
            var transportSeed = parameters?["controller_seed"] as JArray;
            FairProbeValidatedRequest request = null;
            byte[] controllerSeed = null;
            byte[] rootKey = null;
            var manifestSha256 = FairProbeUnavailableManifestSha256;

            try
            {
                request = ValidateFairProbeRequest(parameters);
                controllerSeed = request.ControllerSeed;
                request.ControllerSeed = null;

                FairStochasticRngManifest.FairStochasticRngManifestResult manifest;
                try
                {
                    manifest = FairStochasticRngManifest.ScanLoadedSocGameAssemblies();
                    manifestSha256 = manifest.Sha256;
                }
                catch (Exception)
                {
                    return FairProbeFailureResponse(
                        request,
                        "unsupported_runtime",
                        manifestSha256,
                        sourceUnityRngUnchanged: false,
                        sourceInstanceRandomSeedIgnored: false,
                        preDeserializeSeedScrubbing: false,
                        atomicPublication: true,
                        observedSentinelRejections: 0);
                }

                if (!manifest.ScanComplete)
                {
                    return FairProbeFailureResponse(
                        request,
                        "rng_source_unverified",
                        manifestSha256,
                        sourceUnityRngUnchanged: false,
                        sourceInstanceRandomSeedIgnored: false,
                        preDeserializeSeedScrubbing: false,
                        atomicPublication: true,
                        observedSentinelRejections: 0);
                }

                IsolatedSimulationRecord record;
                try
                {
                    record = RequireSimulation(parameters);
                }
                catch (Exception)
                {
                    return FairProbeFailureResponse(
                        request,
                        "unsupported_runtime",
                        manifestSha256,
                        sourceUnityRngUnchanged: false,
                        sourceInstanceRandomSeedIgnored: false,
                        preDeserializeSeedScrubbing: false,
                        atomicPublication: true,
                        observedSentinelRejections: 0);
                }

                SnapshotRecord rootState;
                try
                {
                    rootState = RequireOwnedEngineStateSnapshot(
                        record,
                        request.RootStateId,
                        "battle.sim.fair_stochastic_probe");
                }
                catch (Exception)
                {
                    return FairProbeFailureResponse(
                        request,
                        "rng_source_unverified",
                        manifestSha256,
                        sourceUnityRngUnchanged: false,
                        sourceInstanceRandomSeedIgnored: false,
                        preDeserializeSeedScrubbing: false,
                        atomicPublication: true,
                        observedSentinelRejections: 0);
                }

                try
                {
                    rootKey = FairStochasticPrf.CreateControllerRootKey(controllerSeed);
                }
                catch (Exception)
                {
                    return FairProbeFailureResponse(
                        request,
                        "rng_source_unverified",
                        manifestSha256,
                        sourceUnityRngUnchanged: false,
                        sourceInstanceRandomSeedIgnored: false,
                        preDeserializeSeedScrubbing: false,
                        atomicPublication: true,
                        observedSentinelRejections: 0);
                }

                return ExecuteFairProbe(
                    record,
                    rootState,
                    request,
                    rootKey,
                    manifestSha256);
            }
            finally
            {
                FairStochasticPrf.Wipe(rootKey);
                FairStochasticPrf.Wipe(controllerSeed);
                if (request != null)
                {
                    FairStochasticPrf.Wipe(request.ControllerSeed);
                    request.ControllerSeed = null;
                }
                ScrubFairProbeTransportSeed(transportSeed);
                // Redaction is type-independent: a malformed scalar/object seed is
                // not byte material we can overwrite, but it is still removed from
                // the mutable private request envelope before control returns.
                parameters?.Remove("controller_seed");
            }
        }

        private object ExecuteFairProbe(
            IsolatedSimulationRecord record,
            SnapshotRecord rootState,
            FairProbeValidatedRequest request,
            byte[] rootKey,
            string manifestSha256)
        {
            var evidence = new FairProbeExecutionEvidence
            {
                ExpectedPreDeserializeRewrites = checked(
                    request.Actions.Count * request.SamplesPerAction)
            };

            string rootHashBefore;
            string rootSerializedBefore;
            UnityEngine.Random.State rootRandomBefore;
            try
            {
                rootHashBefore = CompleteEngineStateHash(rootState);
                rootSerializedBefore = rootState.Serialized;
                rootRandomBefore = rootState.UnityRandomState;
            }
            catch (Exception)
            {
                return FairProbeFailureResponse(
                    request,
                    "rng_source_unverified",
                    manifestSha256,
                    sourceUnityRngUnchanged: false,
                    sourceInstanceRandomSeedIgnored: false,
                    preDeserializeSeedScrubbing: false,
                    atomicPublication: true,
                    observedSentinelRejections: 0);
            }

            var processRandomBefore = UnityEngine.Random.state;
            var simulationRandomBefore = record.UnityRandomState;
            BattleFacadeHandle liveSource = null;
            LiveSourceIsolationCheckpoint liveBefore = null;
            try
            {
                liveSource = TryGetBattle(out var live, out _) ? live : null;
                liveBefore = CaptureLiveSourceIsolationCheckpoint(liveSource);
            }
            catch (Exception)
            {
                return FairProbeFailureResponse(
                    request,
                    "unsupported_runtime",
                    manifestSha256,
                    sourceUnityRngUnchanged: false,
                    sourceInstanceRandomSeedIgnored: false,
                    preDeserializeSeedScrubbing: false,
                    atomicPublication: true,
                    observedSentinelRejections: 0);
            }

            JArray unpublishedBranches = null;
            Exception executionError = null;
            try
            {
                unpublishedBranches = RunSimulationTransaction(
                    record,
                    SimulationTransactionMode.RestoreEntryAlways,
                    "fair_stochastic_probe",
                    transaction => BuildUnpublishedFairProbeBranches(
                        record,
                        rootState,
                        request,
                        rootKey,
                        transaction,
                        evidence));
            }
            catch (Exception ex)
            {
                executionError = ex;
            }

            var sourceUnityRngUnchanged = false;
            var sourceInstanceRandomSeedIgnored = false;
            var isolationVerified = false;
            try
            {
                var liveAfter = CaptureLiveSourceIsolationCheckpoint(liveSource);
                var liveDifference = LiveSourceIsolationDifference(liveBefore, liveAfter);
                var rootHashAfter = CompleteEngineStateHash(rootState);
                var rootUnchanged =
                    string.Equals(rootHashBefore, rootHashAfter, StringComparison.Ordinal) &&
                    string.Equals(
                        rootSerializedBefore,
                        rootState.Serialized,
                        StringComparison.Ordinal);
                var processRandomUnchanged =
                    UnityEngine.Random.state.Equals(processRandomBefore);
                var simulationRandomUnchanged =
                    record.UnityRandomState.Equals(simulationRandomBefore);
                var rootRandomUnchanged =
                    rootState.UnityRandomState.Equals(rootRandomBefore);

                sourceUnityRngUnchanged =
                    processRandomUnchanged &&
                    simulationRandomUnchanged &&
                    rootRandomUnchanged &&
                    liveDifference == null;
                // This diagnostic is deliberately structural evidence only: the
                // PRF has no source-seed input, every sample rewrites the field
                // before Deserialize and verifies readback, and the root handle is
                // unchanged.  It is not empirical outcome-independence evidence and
                // cannot qualify the runtime.
                sourceInstanceRandomSeedIgnored =
                    rootUnchanged && evidence.EverySeedRewriteVerified;
                isolationVerified =
                    sourceUnityRngUnchanged && rootUnchanged && !record.Faulted;

                if (!processRandomUnchanged)
                    UnityEngine.Random.state = processRandomBefore;
                if (!simulationRandomUnchanged)
                    record.UnityRandomState = simulationRandomBefore;
                if (liveDifference != null)
                {
                    PoisonSimulationBackend(
                        record,
                        "Fair stochastic qualification probe could not prove live-source isolation.");
                }
                else if (!rootUnchanged || !processRandomUnchanged || !simulationRandomUnchanged)
                {
                    MarkSimulationFaulted(
                        record,
                        "Fair stochastic qualification probe could not prove atomic source restoration.");
                }
            }
            catch (Exception)
            {
                MarkSimulationFaulted(
                    record,
                    "Fair stochastic qualification probe source-isolation verification failed.");
                isolationVerified = false;
            }

            if (!isolationVerified)
            {
                return FairProbeFailureResponse(
                    request,
                    "lifecycle_cleanup_failed",
                    manifestSha256,
                    sourceUnityRngUnchanged,
                    sourceInstanceRandomSeedIgnored,
                    evidence.EverySeedRewriteVerified,
                    atomicPublication: false,
                    evidence.ObservedSentinelRejections);
            }

            if (executionError != null)
            {
                var classified = FindFairProbeRuntimeFailure(executionError);
                var failureCode = record.Faulted
                    ? "lifecycle_cleanup_failed"
                    : classified?.FailureCode ?? "atomic_publication_failed";
                return FairProbeFailureResponse(
                    request,
                    failureCode,
                    manifestSha256,
                    sourceUnityRngUnchanged,
                    sourceInstanceRandomSeedIgnored,
                    evidence.EverySeedRewriteVerified,
                    atomicPublication: classified != null && !record.Faulted,
                    evidence.ObservedSentinelRejections);
            }

            if (unpublishedBranches == null ||
                unpublishedBranches.Count != request.Actions.Count ||
                !evidence.EverySeedRewriteVerified)
            {
                return FairProbeFailureResponse(
                    request,
                    "atomic_publication_failed",
                    manifestSha256,
                    sourceUnityRngUnchanged,
                    sourceInstanceRandomSeedIgnored,
                    evidence.EverySeedRewriteVerified,
                    atomicPublication: false,
                    evidence.ObservedSentinelRejections);
            }

            // The structural scanner deliberately cannot prove the complete
            // build-specific sentinel set.  A successful probe is useful external
            // evidence, but this field stays false until that external evidence is
            // aggregated and separately authorized.
            return FairProbeResponse(
                request,
                complete: true,
                failureCode: null,
                branches: unpublishedBranches,
                manifestSha256,
                sourceUnityRngUnchanged,
                sourceInstanceRandomSeedIgnored,
                preDeserializeSeedScrubbing: true,
                atomicPublication: true,
                sentinelManifestComplete: false,
                evidence.ObservedSentinelRejections);
        }

        private JArray BuildUnpublishedFairProbeBranches(
            IsolatedSimulationRecord record,
            SnapshotRecord rootState,
            FairProbeValidatedRequest request,
            byte[] rootKey,
            SimulationTransactionContext transaction,
            FairProbeExecutionEvidence evidence)
        {
            var branches = new JArray();
            var stochasticActionCoordinates =
                FairBuildStochasticActionCoordinates(
                    record, rootState, request.Actions);
            for (var actionIndex = 0;
                 actionIndex < request.Actions.Count;
                 actionIndex++)
            {
                var action = request.Actions[actionIndex];
                var stochasticActionCoordinate =
                    stochasticActionCoordinates[actionIndex];
                var outcomes = new JArray();
                for (var sampleIndex = 0;
                     sampleIndex < request.SamplesPerAction;
                     sampleIndex++)
                {
                    int sentinelRejections;
                    int derivedInstanceSeed;
                    SnapshotRecord derivedState;
                    try
                    {
                        derivedState = DeriveFairProbeRoot(
                            rootState,
                            rootKey,
                            stochasticActionCoordinate,
                            sampleIndex,
                            out derivedInstanceSeed,
                            out sentinelRejections);
                    }
                    catch (FairProbeRuntimeFailure)
                    {
                        throw;
                    }
                    catch (Exception ex)
                    {
                        throw new FairProbeRuntimeFailure(
                            "rng_source_unverified", ex);
                    }
                    evidence.ObservedSentinelRejections = checked(
                        evidence.ObservedSentinelRejections + sentinelRejections);

                    JObject transition = null;
                    try
                    {
                        transition = RunSimulationQueueIsolation(
                            record,
                            () => ExecuteOneFairProbeSample(
                                record,
                                derivedState,
                                action,
                                derivedInstanceSeed,
                                evidence),
                            onSuppressed: transaction.AddSuppressedMessages);
                    }
                    catch (FairProbeRuntimeFailure)
                    {
                        throw;
                    }
                    catch (Exception ex)
                    {
                        throw new FairProbeRuntimeFailure(
                            "atomic_publication_failed", ex);
                    }

                    outcomes.Add(new JObject
                    {
                        ["transition"] = transition
                    });
                }

                branches.Add(new JObject
                {
                    ["action"] = action.DeepClone(),
                    ["outcomes"] = outcomes
                });
            }
            return branches;
        }

        private JObject ExecuteOneFairProbeSample(
            IsolatedSimulationRecord record,
            SnapshotRecord derivedState,
            JObject action,
            int derivedInstanceSeed,
            FairProbeExecutionEvidence evidence)
        {
            try
            {
                // InstanceRandomSeed was rewritten in the cloned serializer tree
                // before this call.  Restore executes Deserialize and all runtime
                // reconstruction from the independently initialized Unity state.
                RestoreSimulationSnapshotCore(record, derivedState);
                UnityEngine.Random.state = derivedState.UnityRandomState;
                if (record.Battle.InstanceRandomSeed != derivedInstanceSeed)
                    throw new FairProbeRuntimeFailure("rng_source_unverified");
                if (ReadExactlyOneFairProbeInstanceSeed(record.Battle.Serialize()) !=
                    derivedInstanceSeed)
                {
                    throw new FairProbeRuntimeFailure("rng_source_unverified");
                }
                evidence.VerifiedPreDeserializeRewrites++;

                object stepResult;
                try
                {
                    stepResult = Step(
                        record.Battle,
                        new JObject { ["action"] = action.DeepClone() },
                        () =>
                        {
                            try
                            {
                                SettleSimulationAfterAction(record);
                            }
                            catch (Exception ex)
                            {
                                throw new FairProbeRuntimeFailure(
                                    "settle_failed", ex);
                            }
                        });
                }
                catch (FairProbeRuntimeFailure)
                {
                    throw;
                }
                catch (Exception ex)
                {
                    throw new FairProbeRuntimeFailure(
                        "distribution_check_failed", ex);
                }

                var transition = SanitizeFairProbeTransition(
                    stepResult,
                    action);

                // Capture is deliberately discarded: it proves the action returned
                // a complete settled EngineState without publishing a handle or hash.
                try
                {
                    using (CaptureSimulationCheckpoint(
                               record,
                               UnityEngine.Random.state))
                    {
                    }
                }
                catch (Exception ex)
                {
                    throw new FairProbeRuntimeFailure("settle_failed", ex);
                }
                return transition;
            }
            catch (FairProbeRuntimeFailure)
            {
                throw;
            }
            catch (Exception ex)
            {
                throw new FairProbeRuntimeFailure("rng_source_unverified", ex);
            }
        }

        private static SnapshotRecord DeriveFairProbeRoot(
            SnapshotRecord rootState,
            byte[] rootKey,
            JObject stochasticActionCoordinate,
            int sampleIndex,
            out int derivedInstanceSeed,
            out int sentinelRejections)
        {
            byte[] nodeKey = null;
            byte[] unityMaterial = null;
            byte[] instanceMaterial = null;
            sentinelRejections = 0;
            derivedInstanceSeed = 0;

            try
            {
                using (var material = FairStochasticPrf.DeriveSample(
                           rootKey,
                           stochasticActionCoordinate,
                           FairProbeSampleSetId,
                           sampleIndex))
                {
                    nodeKey = material.TakeNodeKey();
                    unityMaterial = material.TakeUnityMaterial();
                    instanceMaterial = material.TakeInstanceSeedMaterial();
                }

                var unitySeed = FairProbeInt32FromBigEndian(unityMaterial);
                derivedInstanceSeed = FairProbeInt32FromBigEndian(instanceMaterial);

                // 0 and -1 are the conservative known lower-bound sentinel class
                // for SoC-local seeded helpers.  This does not assert that the set
                // is complete; successful responses permanently report
                // sentinel_manifest_complete=false until external qualification.
                while (derivedInstanceSeed == 0 || derivedInstanceSeed == -1)
                {
                    sentinelRejections++;
                    if (sentinelRejections > FairProbeMaxSentinelRetries)
                    {
                        throw new FairProbeRuntimeFailure(
                            "sentinel_manifest_incomplete");
                    }

                    FairStochasticPrf.Wipe(instanceMaterial);
                    instanceMaterial = FairStochasticPrf.DeriveSentinelRetry(
                        nodeKey,
                        FairStochasticPrf.InstanceSeedDomain,
                        sentinelRejections);
                    derivedInstanceSeed =
                        FairProbeInt32FromBigEndian(instanceMaterial);
                }

                var derivedUnityState = InitializeIndependentFairProbeUnityState(
                    unitySeed);
                var rewritten = RewriteExactlyOneFairProbeInstanceSeed(
                    rootState.Serialized,
                    derivedInstanceSeed);
                if (ReadExactlyOneFairProbeInstanceSeed(rewritten) !=
                    derivedInstanceSeed)
                {
                    throw new FairProbeRuntimeFailure("rng_source_unverified");
                }

                SnapshotRecord derived = null;
                try
                {
                    derived = new SnapshotRecord
                    {
                        HandleDomain = ResourceHandleDomain.InternalCheckpoint,
                        OwnerKey = rootState.OwnerKey,
                        RootProvenance = rootState.RootProvenance,
                        BattleIdentifier = rootState.BattleIdentifier,
                        SimulationId = rootState.SimulationId,
                        OwningServerBattleManager = rootState.OwningServerBattleManager,
                        StateHash = Sha256(rewritten),
                        Serialized = rewritten,
                        UnityRandomState = derivedUnityState,
                        SimulationBacteriaRuntime = CloneBacteriaRuntimeSnapshot(
                            rootState.SimulationBacteriaRuntime),
                        OpaqueIdentityRegistrySnapshot =
                            rootState.OpaqueIdentityRegistrySnapshot?.DeepClone()
                    };
                    derived.EngineStateHash = CompleteEngineStateHash(derived);
                    var result = derived;
                    derived = null;
                    return result;
                }
                finally
                {
                    FairReleasePrivateCheckpoint(derived);
                }
            }
            finally
            {
                FairStochasticPrf.Wipe(nodeKey);
                FairStochasticPrf.Wipe(unityMaterial);
                FairStochasticPrf.Wipe(instanceMaterial);
            }
        }

        /// <summary>
        /// Interpret the first four PRF octets as a two's-complement signed Int32
        /// in network (big-endian) byte order.  No platform-endian BitConverter,
        /// modulo, clamp, textual conversion, or source RNG value participates.
        /// </summary>
        private static int FairProbeInt32FromBigEndian(byte[] material)
        {
            if (material == null || material.Length != FairStochasticPrf.KeyBytes)
                throw new ArgumentException(
                    "Fair stochastic seed material must contain exactly 32 bytes.",
                    nameof(material));
            var bits = ((uint)material[0] << 24) |
                       ((uint)material[1] << 16) |
                       ((uint)material[2] << 8) |
                       material[3];
            return unchecked((int)bits);
        }

        private static UnityEngine.Random.State InitializeIndependentFairProbeUnityState(
            int seed)
        {
            var processRandom = UnityEngine.Random.state;
            try
            {
                UnityEngine.Random.InitState(seed);
                return UnityEngine.Random.state;
            }
            finally
            {
                UnityEngine.Random.state = processRandom;
            }
        }

        private static string RewriteExactlyOneFairProbeInstanceSeed(
            string serialized,
            int derivedInstanceSeed)
        {
            if (string.IsNullOrWhiteSpace(serialized))
                throw new FairProbeRuntimeFailure("rng_source_unverified");

            var parsed = JToken.Parse(
                serialized,
                new JsonLoadSettings
                {
                    CommentHandling = CommentHandling.Ignore,
                    DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error,
                    LineInfoHandling = LineInfoHandling.Ignore
                });
            var clone = parsed.DeepClone();
            var matches = FairProbeInstanceSeedProperties(clone).ToArray();
            if (matches.Length != 1 || matches[0].Value.Type != JTokenType.Integer)
                throw new FairProbeRuntimeFailure("rng_source_unverified");
            ReadFairProbeInt32(matches[0].Value, "EngineState InstanceRandomSeed");
            matches[0].Value = new JValue(derivedInstanceSeed);

            var rewritten = clone.ToString(Formatting.None);
            if (ReadExactlyOneFairProbeInstanceSeed(rewritten) != derivedInstanceSeed)
                throw new FairProbeRuntimeFailure("rng_source_unverified");
            return rewritten;
        }

        private static int ReadExactlyOneFairProbeInstanceSeed(string serialized)
        {
            var parsed = JToken.Parse(
                serialized,
                new JsonLoadSettings
                {
                    CommentHandling = CommentHandling.Ignore,
                    DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error,
                    LineInfoHandling = LineInfoHandling.Ignore
                });
            var matches = FairProbeInstanceSeedProperties(parsed).ToArray();
            if (matches.Length != 1)
                throw new FairProbeRuntimeFailure("rng_source_unverified");
            return ReadFairProbeInt32(
                matches[0].Value,
                "EngineState InstanceRandomSeed");
        }

        private static IEnumerable<JProperty> FairProbeInstanceSeedProperties(
            JToken root)
        {
            if (root == null) yield break;
            foreach (var property in FairProbeDescendantsAndSelf(root).OfType<JProperty>())
            {
                if (string.Equals(
                        property.Name,
                        "InstanceRandomSeed",
                        StringComparison.Ordinal) ||
                    string.Equals(
                        property.Name,
                        "_instanceRandomSeed",
                        StringComparison.Ordinal))
                {
                    yield return property;
                }
            }
        }

        private static JObject SanitizeFairProbeTransition(
            object stepResult,
            JObject expectedAction)
        {
            var result = BuildSanitizedPolicyTransition(
                stepResult, expectedAction);
            if (result["accepted"]?.Value<bool>() != true ||
                result["stale_action"]?.Value<bool>() != false)
                throw new FairProbeRuntimeFailure("distribution_check_failed");
            return result;
        }

        private static void RejectFairProbeHiddenObservationKeys(JToken token)
        {
            foreach (var property in FairProbeDescendantsAndSelf(token).OfType<JProperty>())
            {
                if (FairProbeForbiddenObservationKeys.Contains(property.Name))
                    throw new FairProbeRuntimeFailure("distribution_check_failed");
            }
        }

        private static FairProbeValidatedRequest ValidateFairProbeRequest(
            JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.fair_stochastic_probe",
                "schema",
                "simulation_id",
                "probe_id",
                "root_state_id",
                "sampling_mode",
                "mechanism",
                "controller_seed",
                "samples_per_action",
                "actions");

            FairProbeRequireExactString(
                parameters["schema"],
                FairProbeRequestSchema,
                "fair stochastic probe schema");
            var simulationId = RequireHandleIdentifier(
                parameters,
                "simulation_id",
                "battle.sim.fair_stochastic_probe");
            RequireExactSdkIdentifier(
                simulationId,
                ResourceHandleDomain.Simulation,
                "fair stochastic probe simulation_id");
            var probeId = FairProbeRequireCallerOwnedId(
                parameters["probe_id"],
                FairProbeIdPrefix,
                "fair stochastic probe probe_id");
            var rootStateId = RequireHandleIdentifier(
                parameters,
                "root_state_id",
                "battle.sim.fair_stochastic_probe");
            RequireExactSdkIdentifier(
                rootStateId,
                ResourceHandleDomain.EngineState,
                "fair stochastic probe root_state_id");
            FairProbeRequireExactString(
                parameters["sampling_mode"],
                FairProbeSamplingMode,
                "fair stochastic probe sampling_mode");
            FairProbeRequireExactString(
                parameters["mechanism"],
                FairProbeMechanism,
                "fair stochastic probe mechanism");

            if (!(parameters["controller_seed"] is JArray seedArray) ||
                seedArray.Count != FairStochasticPrf.KeyBytes)
            {
                throw new ArgumentException(
                    "fair stochastic probe controller_seed must be a mutable 32-byte JSON array");
            }
            var controllerSeed = new byte[FairStochasticPrf.KeyBytes];
            try
            {
                for (var index = 0; index < controllerSeed.Length; index++)
                {
                    var token = seedArray[index];
                    if (token == null || token.Type != JTokenType.Integer)
                        throw new ArgumentException(
                            "fair stochastic probe controller_seed entries must be byte integers");
                    var value = token.Value<long>();
                    if (value < byte.MinValue || value > byte.MaxValue)
                        throw new ArgumentOutOfRangeException(
                            "controller_seed",
                            "fair stochastic probe controller_seed entries must be in [0,255]");
                    controllerSeed[index] = (byte)value;
                }

                var samplesPerAction = ReadFairProbeInt32(
                    parameters["samples_per_action"],
                    "fair stochastic probe samples_per_action");
                if (samplesPerAction < 1 ||
                    samplesPerAction > FairProbeMaxSamplesPerAction)
                {
                    throw new ArgumentOutOfRangeException(
                        "samples_per_action",
                        "fair stochastic probe samples_per_action must be between 1 and 32");
                }

                if (!(parameters["actions"] is JArray actionTokens) ||
                    actionTokens.Count < 1 ||
                    actionTokens.Count > FairProbeMaxActions)
                {
                    throw new ArgumentOutOfRangeException(
                        "actions",
                        "fair stochastic probe actions must contain between 1 and 32 entries");
                }
                if (checked(actionTokens.Count * samplesPerAction) >
                    FairProbeMaxOutcomes)
                {
                    throw new ArgumentOutOfRangeException(
                        "actions",
                        "fair stochastic probe cannot exceed 32 total outcomes");
                }

                var actions = new List<JObject>(actionTokens.Count);
                var identities = new HashSet<string>(StringComparer.Ordinal);
                for (var index = 0; index < actionTokens.Count; index++)
                {
                    if (!(actionTokens[index] is JObject action))
                        throw new ArgumentException(
                            "fair stochastic probe actions must contain only objects");
                    var owned = ValidateFairProbeAction(
                        action,
                        "fair stochastic probe actions[" +
                        index.ToString(CultureInfo.InvariantCulture) + "]");
                    byte[] identity = null;
                    try
                    {
                        identity = FairStochasticPrf.CanonicalSemanticAction(owned);
                        var identityText = Convert.ToBase64String(identity);
                        if (!identities.Add(identityText))
                            throw new ArgumentException(
                                "fair stochastic probe actions contain a duplicate semantic action");
                    }
                    finally
                    {
                        FairStochasticPrf.Wipe(identity);
                    }
                    actions.Add(owned);
                }

                var result = new FairProbeValidatedRequest
                {
                    SimulationId = simulationId,
                    ProbeId = probeId,
                    RootStateId = rootStateId,
                    SamplesPerAction = samplesPerAction,
                    ControllerSeed = controllerSeed,
                    Actions = actions
                };
                controllerSeed = null;
                return result;
            }
            finally
            {
                FairStochasticPrf.Wipe(controllerSeed);
            }
        }

        private static JObject ValidateFairProbeAction(JObject action, string path)
        {
            if (action == null) throw new ArgumentNullException(nameof(action));
            var typeToken = action["type"];
            if (typeToken == null || typeToken.Type != JTokenType.String ||
                string.IsNullOrWhiteSpace(typeToken.Value<string>()))
            {
                throw new ArgumentException(path + ".type must be a non-empty string");
            }
            var type = typeToken.Value<string>();

            switch (type)
            {
                case "move":
                    FairProbeRequireExactObjectFields(
                        action, path, "type", "troop_ref", "team_ref", "to");
                    FairRequireOpaqueReference(action["troop_ref"], DecisionLeaseRegistry.TroopReferencePrefix, path + ".troop_ref");
                    FairRequireOpaqueReference(action["team_ref"], DecisionLeaseRegistry.TeamReferencePrefix, path + ".team_ref");
                    ValidateFairProbePoint(action["to"], path + ".to");
                    break;
                case "attack":
                    FairProbeRequireExactObjectFields(
                        action, path, "type", "troop_ref", "team_ref", "target");
                    FairRequireOpaqueReference(action["troop_ref"], DecisionLeaseRegistry.TroopReferencePrefix, path + ".troop_ref");
                    FairRequireOpaqueReference(action["team_ref"], DecisionLeaseRegistry.TeamReferencePrefix, path + ".team_ref");
                    ValidateFairProbePoint(action["target"], path + ".target");
                    break;
                case "wait":
                case "end_turn":
                    FairProbeRequireExactObjectFields(
                        action, path, "type", "troop_ref", "team_ref");
                    FairRequireOpaqueReference(action["troop_ref"], DecisionLeaseRegistry.TroopReferencePrefix, path + ".troop_ref");
                    FairRequireOpaqueReference(action["team_ref"], DecisionLeaseRegistry.TeamReferencePrefix, path + ".team_ref");
                    break;
                case "cast_spell":
                    FairProbeRequireAllowedObjectFields(
                        action,
                        path,
                        new[] { "type", "team_ref", "commander_ref", "spell_id", "spell", "targets" });
                    FairProbeRequireFields(
                        action, path, "type", "team_ref", "commander_ref", "spell_id", "spell", "targets");
                    FairRequireOpaqueReference(action["team_ref"], DecisionLeaseRegistry.TeamReferencePrefix, path + ".team_ref");
                    FairRequireOpaqueReference(action["commander_ref"], DecisionLeaseRegistry.CommanderReferencePrefix, path + ".commander_ref");
                    ReadFairProbeInt32(action["spell_id"], path + ".spell_id");
                    ValidateFairProbeOptionalDisplayIdentifier(
                        action["spell"], path + ".spell");
                    if (!(action["targets"] is JArray spellTargets))
                        throw new ArgumentException(path + ".targets must be an array");
                    for (var index = 0; index < spellTargets.Count; index++)
                        ValidateFairProbePoint(
                            spellTargets[index],
                            path + ".targets[" +
                            index.ToString(CultureInfo.InvariantCulture) + "]");
                    break;
                case "use_troop_ability":
                    FairProbeRequireAllowedObjectFields(
                        action,
                        path,
                        new[]
                        {
                            "type", "troop_ref", "team_ref", "ability_id", "ability", "target"
                        });
                    FairProbeRequireFields(
                        action, path, "type", "troop_ref", "team_ref", "ability_id", "ability", "target");
                    FairRequireOpaqueReference(action["troop_ref"], DecisionLeaseRegistry.TroopReferencePrefix, path + ".troop_ref");
                    FairRequireOpaqueReference(action["team_ref"], DecisionLeaseRegistry.TeamReferencePrefix, path + ".team_ref");
                    if (action["ability_id"] != null &&
                        action["ability_id"].Type != JTokenType.Null)
                    {
                        ReadFairProbeInt32(
                            action["ability_id"], path + ".ability_id");
                    }
                    ValidateFairProbeOptionalDisplayIdentifier(
                        action["ability"], path + ".ability");
                    if (action["target"] != null &&
                        action["target"].Type != JTokenType.Null)
                    {
                        ValidateFairProbePoint(action["target"], path + ".target");
                    }
                    break;
                default:
                    throw new ArgumentException(path + ".type is unsupported");
            }
            return (JObject)action.DeepClone();
        }

        private static void ValidateFairProbePoint(JToken token, string path)
        {
            if (!(token is JObject point))
                throw new ArgumentException(path + " must be an object");
            FairProbeRequireExactObjectFields(point, path, "x", "y");
            ReadFairProbeInt32(point["x"], path + ".x");
            ReadFairProbeInt32(point["y"], path + ".y");
        }

        private static void ValidateFairProbeOptionalDisplayIdentifier(
            JToken token,
            string path)
        {
            if (token == null || token.Type == JTokenType.Null) return;
            if (token.Type != JTokenType.String ||
                string.IsNullOrWhiteSpace(token.Value<string>()))
            {
                throw new ArgumentException(path + " must be a non-empty string or null");
            }
        }

        private static JObject FairProbeFailureResponse(
            FairProbeValidatedRequest request,
            string failureCode,
            string manifestSha256,
            bool sourceUnityRngUnchanged,
            bool sourceInstanceRandomSeedIgnored,
            bool preDeserializeSeedScrubbing,
            bool atomicPublication,
            int observedSentinelRejections)
        {
            if (!FairProbeFailureCodes.Contains(failureCode))
                throw new ArgumentOutOfRangeException(nameof(failureCode));
            return FairProbeResponse(
                request,
                complete: false,
                failureCode,
                branches: new JArray(),
                manifestSha256,
                sourceUnityRngUnchanged,
                sourceInstanceRandomSeedIgnored,
                preDeserializeSeedScrubbing,
                atomicPublication,
                sentinelManifestComplete: false,
                observedSentinelRejections);
        }

        private static JObject FairProbeResponse(
            FairProbeValidatedRequest request,
            bool complete,
            string failureCode,
            JArray branches,
            string manifestSha256,
            bool sourceUnityRngUnchanged,
            bool sourceInstanceRandomSeedIgnored,
            bool preDeserializeSeedScrubbing,
            bool atomicPublication,
            bool sentinelManifestComplete,
            int observedSentinelRejections)
        {
            if (request == null) throw new ArgumentNullException(nameof(request));
            if (string.IsNullOrWhiteSpace(manifestSha256) || manifestSha256.Length != 64)
                throw new InvalidOperationException(
                    "Fair stochastic manifest digest is unavailable.");
            if (complete == (failureCode != null))
                throw new InvalidOperationException(
                    "Fair stochastic probe completion and failure code disagree.");
            if (complete && (branches == null || branches.Count == 0))
                throw new InvalidOperationException(
                    "A complete fair stochastic probe requires unpublished branches.");
            if (!complete && (branches == null || branches.Count != 0))
                throw new InvalidOperationException(
                    "An incomplete fair stochastic probe cannot publish branches.");

            return new JObject
            {
                ["schema"] = FairProbeResponseSchema,
                ["simulation_id"] = request.SimulationId,
                ["probe_id"] = request.ProbeId,
                ["sampling_mode"] = FairProbeSamplingMode,
                ["mechanism"] = FairProbeMechanism,
                ["qualification_only"] = true,
                ["competitive_usable"] = false,
                ["real_game_qualified"] = false,
                ["complete"] = complete,
                ["failure_code"] = failureCode == null
                    ? JValue.CreateNull()
                    : new JValue(failureCode),
                ["samples_per_action"] = request.SamplesPerAction,
                ["branches"] = branches,
                ["diagnostics"] = new JObject
                {
                    ["source_unity_rng_unchanged"] = sourceUnityRngUnchanged,
                    ["source_instance_random_seed_ignored"] =
                        sourceInstanceRandomSeedIgnored,
                    ["pre_deserialize_seed_scrubbing"] =
                        preDeserializeSeedScrubbing,
                    ["atomic_publication"] = atomicPublication,
                    ["sentinel_manifest_complete"] = sentinelManifestComplete,
                    ["sentinel_manifest_sha256"] = manifestSha256,
                    ["observed_sentinel_rejections"] = observedSentinelRejections
                }
            };
        }

        private static FairProbeRuntimeFailure FindFairProbeRuntimeFailure(
            Exception exception)
        {
            if (exception == null) return null;
            if (exception is FairProbeRuntimeFailure direct) return direct;
            if (exception is AggregateException aggregate)
            {
                foreach (var inner in aggregate.InnerExceptions)
                {
                    var found = FindFairProbeRuntimeFailure(inner);
                    if (found != null) return found;
                }
            }
            return FindFairProbeRuntimeFailure(exception.InnerException);
        }

        private static void ScrubFairProbeTransportSeed(JArray seed)
        {
            if (seed == null) return;
            for (var index = 0; index < seed.Count; index++)
                seed[index] = new JValue(0);
        }

        private static bool FairProbeRequireBoolean(JToken token)
        {
            if (token == null || token.Type != JTokenType.Boolean)
                throw new FairProbeRuntimeFailure("distribution_check_failed");
            return token.Value<bool>();
        }

        private static int ReadFairProbeInt32(JToken token, string path)
        {
            if (token == null || token.Type != JTokenType.Integer)
                throw new ArgumentException(path + " must be an Int32 JSON integer");
            var value = token.Value<long>();
            if (value < int.MinValue || value > int.MaxValue)
                throw new ArgumentOutOfRangeException(
                    path,
                    "fair stochastic probe integer is outside Int32 range");
            return (int)value;
        }

        private static string FairProbeRequireCallerOwnedId(
            JToken token,
            string prefix,
            string path)
        {
            if (token == null || token.Type != JTokenType.String)
                throw new ArgumentException(path + " must be a JSON string");
            var value = token.Value<string>();
            if (value == null || !value.StartsWith(prefix, StringComparison.Ordinal) ||
                value.Length != prefix.Length + 32)
            {
                throw new ArgumentException(
                    path + " must use its exact caller-owned 128-bit namespace");
            }
            for (var index = prefix.Length; index < value.Length; index++)
            {
                var character = value[index];
                if ((character < '0' || character > '9') &&
                    (character < 'a' || character > 'f'))
                {
                    throw new ArgumentException(
                        path + " must contain 32 lowercase hexadecimal digits");
                }
            }
            return value;
        }

        private static void FairProbeRequireExactString(
            JToken token,
            string expected,
            string path)
        {
            if (token == null || token.Type != JTokenType.String ||
                !string.Equals(token.Value<string>(), expected, StringComparison.Ordinal))
            {
                throw new ArgumentException(path + " is unsupported");
            }
        }

        private static void FairProbeRequireExactObjectFields(
            JObject value,
            string path,
            params string[] expected)
        {
            FairProbeRequireAllowedObjectFields(value, path, expected);
            FairProbeRequireFields(value, path, expected);
        }

        private static void FairProbeRequireAllowedObjectFields(
            JObject value,
            string path,
            IEnumerable<string> allowedFields)
        {
            if (value == null) throw new ArgumentNullException(nameof(value));
            var allowed = new HashSet<string>(
                allowedFields ?? Array.Empty<string>(), StringComparer.Ordinal);
            var unknown = value.Properties()
                .Select(property => property.Name)
                .Where(name => !allowed.Contains(name))
                .OrderBy(name => name, StringComparer.Ordinal)
                .ToArray();
            if (unknown.Length != 0)
                throw new ArgumentException(
                    path + " has unsupported fields: " + string.Join(",", unknown));
        }

        private static void FairProbeRequireFields(
            JObject value,
            string path,
            params string[] requiredFields)
        {
            var missing = (requiredFields ?? Array.Empty<string>())
                .Where(field => value.Property(field, StringComparison.Ordinal) == null)
                .OrderBy(field => field, StringComparer.Ordinal)
                .ToArray();
            if (missing.Length != 0)
                throw new ArgumentException(
                    path + " is missing fields: " + string.Join(",", missing));
        }

        private static IEnumerable<JToken> FairProbeDescendantsAndSelf(JToken root)
        {
            if (root == null) yield break;
            var pending = new Stack<JToken>();
            pending.Push(root);
            while (pending.Count != 0)
            {
                var current = pending.Pop();
                yield return current;
                var children = current.Children().ToArray();
                for (var index = children.Length - 1; index >= 0; index--)
                    pending.Push(children[index]);
            }
        }
    }
}
