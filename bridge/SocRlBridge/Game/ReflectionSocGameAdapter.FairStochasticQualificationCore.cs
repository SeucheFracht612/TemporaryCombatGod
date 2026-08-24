using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string FairQualificationCoreReportSchema =
            "soc-fair-stochastic-qualification-core-report/4";
        private const string FairQualificationControllerMode =
            "controller_reproducible";
        private const string FairQualificationSealedMode =
            "sealed_competitive";
        private const string FairQualificationTransitionProjection =
            "canonical_sanitized_transition_sha256";

        private static readonly string[] FairQualificationPhases =
        {
            "entry",
            "rng_coverage",
            "sibling_fairness",
            "reproducibility",
            "distribution_checks",
            "complete_state_continuation",
            "isolation_and_settling",
            "tree_lifecycle_stress",
            "live_safety",
            "atomicity",
            "policy_leakage",
            "exit"
        };

        private sealed class FairQualificationPlanRecord
        {
            public JObject Wire;
            public int SamplesPerAction;
            public int TrajectoryDepth;
            public int TrajectoryRepeats;
            public int TreeDepth;
            public int TreeBranching;
            public int TreeMaxNodes;
            public int LifecycleCycles;
            public int FrameChecks;
            public int SettlePassLimit;
            public readonly List<FairQualificationDistributionSpecRecord>
                DistributionSpecs =
                    new List<FairQualificationDistributionSpecRecord>();
            public string[] FailureInjections;
        }

        private sealed class FairQualificationDistributionSpecRecord
        {
            public JObject Wire;
            public string CaseId;
            public string SamplingMode;
            public string ActionSha256;
            public string[] BinLabels;
            public string[] TransitionBins;
            public int MinimumSamples;
        }

        private sealed class FairQualificationResourceTracker : IDisposable
        {
            private readonly Dictionary<SnapshotRecord, long> _checkpoints =
                new Dictionary<SnapshotRecord, long>();

            public FairQualificationResourceTracker(int settlePassLimit)
            {
                if (settlePassLimit < 1 || settlePassLimit > 100000)
                    throw new ArgumentOutOfRangeException(
                        nameof(settlePassLimit));
                SettlePassLimit = settlePassLimit;
            }

            public int ActiveCheckpoints => _checkpoints.Count;
            public long ActiveCheckpointBytes { get; private set; }
            public long OpaqueIdentityActiveBindings => _checkpoints.Keys.Sum(
                checkpoint => (long)checkpoint.OpaqueIdentityActiveBindingCount);
            public long OpaqueIdentityRetiredBindings => _checkpoints.Keys.Sum(
                checkpoint => (long)checkpoint.OpaqueIdentityRetiredBindingCount);
            public long OpaqueIdentityIssuedBindings => _checkpoints.Keys.Sum(
                checkpoint => (long)checkpoint.OpaqueIdentityIssuedBindingCount);
            public long OpaqueIdentityOwnedBytes => _checkpoints.Keys.Sum(
                checkpoint => checkpoint.OpaqueIdentityEstimatedOwnedBytes);
            public int InflightOperations { get; set; }
            public int SettlePassLimit { get; }

            public SnapshotRecord Track(SnapshotRecord checkpoint)
            {
                if (checkpoint == null) throw new ArgumentNullException(nameof(checkpoint));
                if (_checkpoints.ContainsKey(checkpoint))
                    throw new InvalidOperationException(
                        "qualification checkpoint already has an owner");
                try
                {
                    var bytes = FairCheckpointBytes(checkpoint);
                    var total = checked(ActiveCheckpointBytes + bytes);
                    _checkpoints.Add(checkpoint, bytes);
                    ActiveCheckpointBytes = total;
                    return checkpoint;
                }
                catch
                {
                    _checkpoints.Remove(checkpoint);
                    FairReleasePrivateCheckpoint(checkpoint);
                    throw;
                }
            }

            public void Release(SnapshotRecord checkpoint)
            {
                if (checkpoint == null) return;
                if (!_checkpoints.TryGetValue(checkpoint, out var bytes))
                    throw new InvalidOperationException(
                        "qualification checkpoint has no matching owner");
                _checkpoints.Remove(checkpoint);
                try
                {
                    ActiveCheckpointBytes = checked(
                        ActiveCheckpointBytes - bytes);
                }
                finally
                {
                    FairReleasePrivateCheckpoint(checkpoint);
                }
            }

            public void Dispose()
            {
                var errors = new List<Exception>();
                foreach (var checkpoint in _checkpoints.Keys.ToArray())
                {
                    try { FairReleasePrivateCheckpoint(checkpoint); }
                    catch (Exception ex) { errors.Add(ex); }
                    finally { _checkpoints.Remove(checkpoint); }
                }
                ActiveCheckpointBytes = 0;
                InflightOperations = 0;
                if (errors.Count != 0)
                    throw new AggregateException(
                        "qualification checkpoint cleanup failed",
                        errors);
            }
        }

        private sealed class FairQualificationSample
        {
            public JObject Transition;
            public SnapshotRecord State;
            public byte[] ChildLineageKey;
            public bool Terminal;
            public int SuppressedMessages;
            public SimulationStepTiming Timing;
        }

        private sealed class FairQualificationTreeNode
        {
            public SnapshotRecord State;
            public byte[] LineageKey;
            public int Depth;
            public bool Terminal;
        }

        private sealed class FairQualificationSemanticRoot
        {
            public SnapshotRecord State;
            public JObject Observation;
            public JObject LegalActions;
            public FairPolicySemanticReferenceIndex ReferenceIndex;
            public string RegistryContributionSha256;
        }

        private sealed class FairQualificationLiveCheckpoint
        {
            public LiveSourceIsolationCheckpoint Source;
            public string CompleteStateSha256;
            public string UnityRngSha256;
            public string RenderStateSha256;
        }

        private sealed class FairQualificationInjectedFault : Exception
        {
            public string Fault { get; }

            public FairQualificationInjectedFault(string fault)
                : base("Qualification fault injected at " + fault + ".")
            {
                Fault = fault;
            }
        }

        private object FairExecuteStochasticQualificationCore(
            string qualificationRunId,
            string fixtureId,
            string latentVisibilityInventorySha256,
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            FairRuntimeBinding entryBinding,
            JObject preflight,
            byte[] controllerSeed,
            IReadOnlyList<JObject> actions,
            JObject planWire)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            if (root == null) throw new ArgumentNullException(nameof(root));
            if (entryBinding == null) throw new ArgumentNullException(nameof(entryBinding));
            if (controllerSeed == null ||
                controllerSeed.Length != FairStochasticPrf.KeyBytes)
                throw new ArgumentException(
                    "qualification controller seed has the wrong length");

            var plan = FairParseQualificationPlan(planWire);
            var tracker = new FairQualificationResourceTracker(
                plan.SettlePassLimit);
            byte[] controllerRootKey = null;
            byte[] sealedRootKey = null;
            var rootHashBefore = CompleteEngineStateHash(root);
            SnapshotRecord recordStateBefore = null;
            JObject report = null;
            try
            {
                recordStateBefore = CaptureSimulationCheckpoint(
                    record, record.UnityRandomState);
                var liveBefore = FairCaptureQualificationLiveCheckpoint();
                var resourcesBefore =
                    FairCaptureQualificationResources(record, tracker);
                controllerRootKey =
                    FairStochasticPrf.CreateControllerRootKey(controllerSeed);
                sealedRootKey = FairStochasticPrf.CreateSealedRootKey();

                report = FairRunWithLiveSourceProof(
                    record,
                    "fair_stochastic_qualification_run",
                    () => RunSimulationTransaction(
                        record,
                        SimulationTransactionMode.RestoreEntryAlways,
                        "fair_stochastic_qualification_run",
                        transaction => FairBuildQualificationCoreReport(
                            qualificationRunId,
                            fixtureId,
                            latentVisibilityInventorySha256,
                            record,
                            root,
                            entryBinding,
                            preflight,
                            controllerRootKey,
                            sealedRootKey,
                            actions,
                            plan,
                            tracker,
                            transaction)));

                if (tracker.ActiveCheckpoints != 0 ||
                    tracker.ActiveCheckpointBytes != 0 ||
                    tracker.InflightOperations != 0)
                    throw new InvalidOperationException(
                        "qualification returned with privately owned resources");

                var recordStateAfter = CaptureSimulationCheckpoint(
                    record, record.UnityRandomState);
                try
                {
                    RequireExactEngineStateEquality(
                        recordStateBefore,
                        recordStateAfter,
                        "Qualification changed its isolated root container.");
                }
                finally
                {
                    FairReleasePrivateCheckpoint(recordStateAfter);
                }

                if (!string.Equals(
                        rootHashBefore,
                        CompleteEngineStateHash(root),
                        StringComparison.Ordinal))
                    throw new InvalidOperationException(
                        "qualification changed the caller-owned root EngineState");

                var resourcesAfter =
                    FairCaptureQualificationResources(record, tracker);
                if (!JToken.DeepEquals(resourcesBefore, resourcesAfter))
                    throw new InvalidOperationException(
                        "qualification resource topology changed across the transaction");

                var liveAfter = FairCaptureQualificationLiveCheckpoint();
                FairRequireQualificationLiveUnchanged(
                    liveBefore, liveAfter, "qualification exit");
                FairQualificationBindLiveBoundaryMeasurements(
                    report,
                    liveBefore,
                    liveAfter);

                var finalBinding = ComputeFairRuntimeBinding(
                    record, forceFullByteRebind: true);
                FairRequireQualificationBinding(
                    entryBinding, finalBinding, "qualification final publication");
                FairRequireResponseBounds(
                    report, "fair stochastic qualification core report");
                return report;
            }
            finally
            {
                try
                {
                    tracker.Dispose();
                }
                finally
                {
                    try
                    {
                        FairStochasticPrf.Wipe(controllerRootKey);
                    }
                    finally
                    {
                        try
                        {
                            FairStochasticPrf.Wipe(sealedRootKey);
                        }
                        finally
                        {
                            FairReleasePrivateCheckpoint(recordStateBefore);
                        }
                    }
                }
            }
        }

        private JObject FairBuildQualificationCoreReport(
            string qualificationRunId,
            string fixtureId,
            string latentVisibilityInventorySha256,
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            FairRuntimeBinding expectedBinding,
            JObject preflight,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            IReadOnlyList<JObject> actions,
            FairQualificationPlanRecord plan,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            var phases = new JArray();
            var qualificationRootHash = CompleteEngineStateHash(root);
            var measurements = new JObject
            {
                ["rng_executed_channel_totals"] = new JObject(),
                ["rng_callsites"] = new JArray(),
                ["hidden_source_pairs"] = new JArray(),
                ["sibling_streams"] = new JArray(),
                ["reproducibility"] = new JArray(),
                ["mode_contract_trials"] = new JArray(),
                ["distributions"] = new JArray(),
                ["continuations"] = new JArray(),
                ["synchronous_quiescence_diagnostics"] = new JArray(),
                ["lifecycle"] = new JArray(),
                ["live_safety"] = new JArray(),
                ["atomicity"] = new JArray(),
                ["policy_artifacts"] = new JArray(),
                ["semantic_identity_pairs"] = new JArray()
            };

            FairAppendQualificationPhase(
                phases, "entry", record, root, qualificationRootHash,
                expectedBinding, forceFull: true);

            FairQualificationCollectRngCoverage(
                record, root, controllerRootKey, sealedRootKey,
                actions, measurements, tracker, transaction);
            FairAppendQualificationPhase(
                phases, "rng_coverage", record, root,
                qualificationRootHash, expectedBinding);

            FairQualificationCollectSiblingFairness(
                record, root, controllerRootKey, sealedRootKey,
                actions, plan, (JArray)measurements["sibling_streams"],
                tracker, transaction);
            FairAppendQualificationPhase(
                phases, "sibling_fairness", record, root,
                qualificationRootHash, expectedBinding);

            FairQualificationCollectReproducibility(
                record, root, controllerRootKey, sealedRootKey,
                actions, plan, measurements, tracker, transaction);
            FairAppendQualificationPhase(
                phases, "reproducibility", record, root,
                qualificationRootHash, expectedBinding);

            FairQualificationCollectDistributions(
                record, root, controllerRootKey, sealedRootKey,
                actions, plan, (JArray)measurements["distributions"],
                tracker, transaction);
            FairAppendQualificationPhase(
                phases, "distribution_checks", record, root,
                qualificationRootHash, expectedBinding);

            FairQualificationCollectContinuations(
                record, root, controllerRootKey, sealedRootKey,
                plan, (JArray)measurements["continuations"],
                tracker, transaction);
            FairAppendQualificationPhase(
                phases, "complete_state_continuation", record, root,
                qualificationRootHash, expectedBinding);

            FairQualificationCollectQuiescence(
                record, root, controllerRootKey, sealedRootKey,
                actions[0], plan,
                (JArray)measurements["synchronous_quiescence_diagnostics"],
                tracker, transaction);
            FairAppendQualificationPhase(
                phases, "isolation_and_settling", record, root,
                qualificationRootHash, expectedBinding);

            FairQualificationCollectLifecycle(
                record, root, controllerRootKey, sealedRootKey,
                plan, (JArray)measurements["lifecycle"],
                tracker, transaction);
            FairAppendQualificationPhase(
                phases, "tree_lifecycle_stress", record, root,
                qualificationRootHash, expectedBinding);

            FairQualificationCollectLiveSafety(
                record, root, controllerRootKey, sealedRootKey,
                actions[0], (JArray)measurements["live_safety"],
                tracker, transaction);
            FairAppendQualificationPhase(
                phases, "live_safety", record, root,
                qualificationRootHash, expectedBinding);

            FairQualificationCollectAtomicity(
                record, root, controllerRootKey, sealedRootKey,
                actions[0], plan, (JArray)measurements["atomicity"],
                tracker, transaction);
            FairAppendQualificationPhase(
                phases, "atomicity", record, root,
                qualificationRootHash, expectedBinding);

            FairQualificationCollectPolicyArtifacts(
                record, root, controllerRootKey, sealedRootKey,
                actions, (JArray)measurements["policy_artifacts"],
                tracker, transaction);
            FairQualificationCollectSemanticIdentityPairs(
                record, root, controllerRootKey, sealedRootKey,
                actions, (JArray)measurements["semantic_identity_pairs"],
                tracker, transaction);
            FairAppendQualificationPhase(
                phases, "policy_leakage", record, root,
                qualificationRootHash, expectedBinding);

            FairAppendQualificationPhase(
                phases, "exit", record, root, qualificationRootHash,
                expectedBinding, forceFull: true);
            if (phases.Count != FairQualificationPhases.Length)
                throw new InvalidOperationException(
                    "qualification phase binding coverage is incomplete");

            return new JObject
            {
                ["schema"] = FairQualificationCoreReportSchema,
                ["qualification_run_id"] = qualificationRunId,
                ["fixture_id"] = fixtureId,
                ["latent_visibility_inventory_sha256"] =
                    latentVisibilityInventorySha256,
                ["simulation_id"] = record.SimulationId,
                ["mechanism"] = FairMechanism,
                ["qualification_only"] = true,
                ["competitive_usable"] = false,
                ["production_handles_published"] = false,
                ["preflight"] = preflight.DeepClone(),
                ["plan"] = plan.Wire.DeepClone(),
                ["actions"] = new JArray(actions.Select(action => action.DeepClone())),
                ["phase_bindings"] = phases,
                ["measurements"] = measurements
            };
        }

        private void FairAppendQualificationPhase(
            JArray phases,
            string phase,
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            string expectedRootHash,
            FairRuntimeBinding expected,
            bool forceFull = false)
        {
            var expectedIndex = phases.Count;
            if (expectedIndex >= FairQualificationPhases.Length ||
                !string.Equals(
                    FairQualificationPhases[expectedIndex],
                    phase,
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "qualification phases were not executed in canonical order");
            if (!string.Equals(
                    CompleteEngineStateHash(root),
                    expectedRootHash,
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "qualification root EngineState binding changed");
            var current = ComputeFairRuntimeBinding(record, forceFull);
            FairRequireQualificationBinding(expected, current, phase);
            phases.Add(new JObject
            {
                ["phase"] = phase,
                ["runtime_identity_sha256"] = current.RuntimeIdentitySha256,
                ["runtime_binding_epoch"] = current.RuntimeBindingEpoch
            });
        }

        private static void FairRequireQualificationBinding(
            FairRuntimeBinding expected,
            FairRuntimeBinding actual,
            string operation)
        {
            if (expected == null || actual == null ||
                !string.Equals(
                    expected.RuntimeIdentitySha256,
                    actual.RuntimeIdentitySha256,
                    StringComparison.Ordinal) ||
                !string.Equals(
                    expected.RuntimeBindingEpoch,
                    actual.RuntimeBindingEpoch,
                    StringComparison.Ordinal) ||
                !JToken.DeepEquals(expected.Runtime, actual.Runtime))
                throw new InvalidOperationException(
                    operation + ": fair stochastic runtime binding changed");
        }

        private static FairQualificationPlanRecord FairParseQualificationPlan(
            JObject plan)
        {
            if (plan == null) throw new ArgumentNullException(nameof(plan));
            var parsed = new FairQualificationPlanRecord
            {
                Wire = (JObject)plan.DeepClone(),
                SamplesPerAction = plan["samples_per_action"].Value<int>(),
                TrajectoryDepth = plan["trajectory_depth"].Value<int>(),
                TrajectoryRepeats = plan["trajectory_repeats"].Value<int>(),
                TreeDepth = plan["tree_depth"].Value<int>(),
                TreeBranching = plan["tree_branching"].Value<int>(),
                TreeMaxNodes = plan["tree_max_nodes"].Value<int>(),
                LifecycleCycles = plan["lifecycle_cycles"].Value<int>(),
                FrameChecks = plan["frame_checks"].Value<int>(),
                SettlePassLimit = plan["settle_pass_limit"].Value<int>(),
                FailureInjections = ((JArray)plan["failure_injections"])
                    .Select(value => value.Value<string>()).ToArray()
            };
            foreach (var token in (JArray)plan["distribution_specs"])
            {
                var wire = (JObject)token;
                parsed.DistributionSpecs.Add(
                    new FairQualificationDistributionSpecRecord
                    {
                        Wire = (JObject)wire.DeepClone(),
                        CaseId = wire["case_id"].Value<string>(),
                        SamplingMode = wire["sampling_mode"].Value<string>(),
                        ActionSha256 = wire["action_sha256"].Value<string>(),
                        BinLabels = ((JArray)wire["bin_labels"])
                            .Select(value => value.Value<string>()).ToArray(),
                        TransitionBins = ((JArray)wire[
                                "sanitized_transition_sha256_bins"])
                            .Select(value => value.Type == JTokenType.Null
                                ? null
                                : value.Value<string>()).ToArray(),
                        MinimumSamples = wire["minimum_samples"].Value<int>()
                    });
            }
            return parsed;
        }

        private FairQualificationLiveCheckpoint
            FairCaptureQualificationLiveCheckpoint()
        {
            var source = CaptureCurrentLiveSourceIsolationCheckpoint();
            if (source == null)
                throw new InvalidOperationException(
                    "real-game stochastic qualification requires a live source battle");
            var unity = Sha256(
                UnityRandomStateFingerprint(source.ProcessRandomState));
            var complete = Sha256(FairFrame(
                "schema", "fair-qualification-live-complete-state/1",
                "battle", source.BattleIdentifier,
                "serialized", source.Serialized,
                "bacteria", source.BacteriaFingerprint,
                "unity", unity));
            return new FairQualificationLiveCheckpoint
            {
                Source = source,
                CompleteStateSha256 = complete,
                UnityRngSha256 = unity,
                RenderStateSha256 = FairCaptureQualificationRenderStateSha256(
                    source.BattleIdentifier)
            };
        }

        private string FairCaptureQualificationRenderStateSha256(
            string battleIdentifier)
        {
            var client = TryGetClientBattleFacade(battleIdentifier);
            if (client == null)
                return Sha256("fair-qualification-render-state/1|absent");
            return WithPreservedUnityRandom(() =>
            {
                var before = client.Serialize();
                var bacteria = client.CaptureBacteriaRuntimeSnapshot();
                var after = client.Serialize();
                if (!string.Equals(before, after, StringComparison.Ordinal))
                    throw new InvalidOperationException(
                        "client/render battle changed during qualification capture");
                return Sha256(FairFrame(
                    "schema", "fair-qualification-render-state/1",
                    "battle", client.BattleIdentifier,
                    "serialized", before,
                    "bacteria", BacteriaRuntimeFingerprint(bacteria)));
            });
        }

        private static void FairRequireQualificationLiveUnchanged(
            FairQualificationLiveCheckpoint before,
            FairQualificationLiveCheckpoint after,
            string operation)
        {
            if (before == null || after == null)
                throw new InvalidOperationException(
                    operation + ": live proof is unavailable");
            var difference = LiveSourceIsolationDifference(
                before.Source, after.Source);
            if (difference != null ||
                !string.Equals(
                    before.CompleteStateSha256,
                    after.CompleteStateSha256,
                    StringComparison.Ordinal) ||
                !string.Equals(
                    before.UnityRngSha256,
                    after.UnityRngSha256,
                    StringComparison.Ordinal) ||
                !string.Equals(
                    before.RenderStateSha256,
                    after.RenderStateSha256,
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    operation + ": live/render state changed: " +
                    (difference ?? "render digest mismatch"));
        }

        private static void FairQualificationBindLiveBoundaryMeasurements(
            JObject report,
            FairQualificationLiveCheckpoint before,
            FairQualificationLiveCheckpoint after)
        {
            if (!(report?["measurements"]?["live_safety"] is JArray rows) ||
                rows.Count != 2)
                throw new InvalidOperationException(
                    "qualification live-safety measurement coverage is incomplete");
            var modes = new HashSet<string>(StringComparer.Ordinal);
            foreach (var token in rows)
            {
                if (!(token is JObject row))
                    throw new InvalidOperationException(
                        "qualification live-safety measurement is malformed");
                var mode = row["sampling_mode"]?.Value<string>();
                if (!modes.Add(mode ?? string.Empty))
                    throw new InvalidOperationException(
                        "qualification live-safety modes are not unique");
                row["before_complete_state_sha256"] =
                    before.CompleteStateSha256;
                row["after_complete_state_sha256"] =
                    after.CompleteStateSha256;
                row["before_unity_rng_sha256"] = before.UnityRngSha256;
                row["after_unity_rng_sha256"] = after.UnityRngSha256;
                row["before_render_state_sha256"] = before.RenderStateSha256;
                row["after_render_state_sha256"] = after.RenderStateSha256;
            }
            if (!modes.SetEquals(FairQualificationModes()))
                throw new InvalidOperationException(
                    "qualification live-safety modes are incomplete");
        }

        private JObject FairCaptureQualificationResources(
            IsolatedSimulationRecord record,
            FairQualificationResourceTracker tracker)
        {
            ResolveGameAndBattleManagers();
            var activeBattles = GetMember(_serverBattleManager, "AllActiveBattles")
                as IEnumerable
                ?? throw new InvalidOperationException(
                    "qualification cannot enumerate server battles");
            var serverBattleCount = 0;
            foreach (var battle in activeBattles)
            {
                if (battle == null)
                    throw new InvalidOperationException(
                        "qualification encountered a null server battle");
                serverBattleCount++;
            }

            var tickables = ProbeEnumerate(
                ProbeTryMember(record.SimulationContext, "_tickables"))
                .Count(value => value != null);
            var lateTickables = ProbeEnumerate(
                ProbeTryMember(record.SimulationContext, "_lateTickables"))
                .Count(value => value != null);
            var processor = record.Battle.GetServerCommandProcessor();
            var responseDelegate = processor == null
                ? null
                : ProbeTryMember(processor, "OnResponseExecuted") as Delegate;
            var subscribers = responseDelegate?.GetInvocationList().Length ?? 0;
            var queue = RequireCurrentSimulationDispatchQueue(
                record, null, "qualification-resource-capture");
            var queueBaseline = CaptureDispatchQueueBaseline(queue);
            var dispatchEntries = checked(
                queueBaseline.MessageItems.Count +
                queueBaseline.ServerClientItems.Count);

            var lifecycle = FairLifecycleFor(record.SimulationId, create: false);
            var sessions = lifecycle?.Sessions.Values.ToArray() ??
                           Array.Empty<FairSessionRecord>();
            var continuations = sessions.Sum(session => session.Continuations.Count);
            var ledgers = sessions.Sum(session => session.RequestLedger.Count);
            var inflight = sessions.Count(session => session.Inflight);
            var checkpointBytes = lifecycle?.ActiveCheckpointBytes ?? 0L;
            var publicIdentitySnapshots = _snapshots.Values.ToArray();
            if (publicIdentitySnapshots.Any(snapshot =>
                    snapshot?.OpaqueIdentityRegistrySnapshot == null))
            {
                throw new InvalidOperationException(
                    "qualification found a complete-state handle without opaque identity registry ownership");
            }
            var fairIdentitySnapshots = sessions
                .SelectMany(session =>
                    new[] { session.RootState }
                        .Concat(session.Continuations.Values.Select(
                            continuation => continuation.State)))
                .ToArray();
            if (fairIdentitySnapshots.Any(snapshot =>
                    snapshot?.OpaqueIdentityRegistrySnapshot == null))
            {
                throw new InvalidOperationException(
                    "qualification found a private checkpoint without opaque identity registry ownership");
            }
            if (_simulations.Values.Any(candidate =>
                    candidate == null
                    || (candidate.BattlefieldClaimed && candidate.Battle == null)
                    || (candidate.Battle != null
                        && !candidate.Battle.HasOpaqueIdentityAuthority)))
            {
                throw new InvalidOperationException(
                    "qualification found a simulation without opaque identity registry authority");
            }
            var simulationAuthorities = _simulations.Values
                .Where(candidate => candidate.Battle != null)
                .Select(candidate => candidate.Battle)
                .Distinct()
                .ToArray();
            var liveAuthorities = _liveOpaqueIdentityAuthorities
                .Where(authority => authority != null && !authority.IsDisposed)
                .ToArray();
            var opaqueActiveBindings = checked(
                liveAuthorities.Sum(
                    authority => (long)authority.ActiveBindingCount)
                + simulationAuthorities.Sum(
                    battle => (long)battle.OpaqueIdentityActiveBindingCount)
                + publicIdentitySnapshots.Sum(
                    snapshot => (long)snapshot.OpaqueIdentityActiveBindingCount)
                + fairIdentitySnapshots.Sum(
                    snapshot => (long)snapshot.OpaqueIdentityActiveBindingCount)
                + tracker.OpaqueIdentityActiveBindings);
            var opaqueRetiredBindings = checked(
                liveAuthorities.Sum(
                    authority => (long)authority.RetiredBindingCount)
                + simulationAuthorities.Sum(
                    battle => (long)battle.OpaqueIdentityRetiredBindingCount)
                + publicIdentitySnapshots.Sum(
                    snapshot => (long)snapshot.OpaqueIdentityRetiredBindingCount)
                + fairIdentitySnapshots.Sum(
                    snapshot => (long)snapshot.OpaqueIdentityRetiredBindingCount)
                + tracker.OpaqueIdentityRetiredBindings);
            var opaqueIssuedBindings = checked(
                liveAuthorities.Sum(
                    authority => (long)authority.IssuedBindingCount)
                + simulationAuthorities.Sum(
                    battle => (long)battle.OpaqueIdentityIssuedBindingCount)
                + publicIdentitySnapshots.Sum(
                    snapshot => (long)snapshot.OpaqueIdentityIssuedBindingCount)
                + fairIdentitySnapshots.Sum(
                    snapshot => (long)snapshot.OpaqueIdentityIssuedBindingCount)
                + tracker.OpaqueIdentityIssuedBindings);
            var opaqueOwnedBytes = checked(
                liveAuthorities.Sum(
                    authority => authority.EstimatedOwnedBytes)
                + simulationAuthorities.Sum(
                    battle => battle.OpaqueIdentityEstimatedOwnedBytes)
                + publicIdentitySnapshots.Sum(
                    snapshot => snapshot.OpaqueIdentityEstimatedOwnedBytes)
                + fairIdentitySnapshots.Sum(
                    snapshot => snapshot.OpaqueIdentityEstimatedOwnedBytes)
                + tracker.OpaqueIdentityOwnedBytes);

            return new JObject
            {
                ["server_battles"] = serverBattleCount,
                ["snapshots"] = checked(_snapshots.Count + tracker.ActiveCheckpoints),
                ["continuations"] = checked(
                    continuations + tracker.ActiveCheckpoints),
                ["subscribers"] = subscribers,
                ["tickables"] = tickables,
                ["late_tickables"] = lateTickables,
                ["dispatch_queue_entries"] = dispatchEntries,
                ["registry_entries"] = checked(
                    _simulations.Count + _snapshots.Count + sessions.Length +
                    continuations + ledgers),
                ["opaque_identity_active_bindings"] = opaqueActiveBindings,
                ["opaque_identity_retired_bindings"] = opaqueRetiredBindings,
                ["opaque_identity_issued_bindings"] = opaqueIssuedBindings,
                ["opaque_identity_estimated_owned_bytes"] = opaqueOwnedBytes,
                ["checkpoint_bytes"] = checked(
                    checkpointBytes + tracker.ActiveCheckpointBytes),
                ["inflight_operations"] = checked(
                    inflight + tracker.InflightOperations)
            };
        }

        private FairQualificationSample FairQualificationRunSample(
            IsolatedSimulationRecord record,
            SnapshotRecord parentState,
            byte[] parentLineageKey,
            JObject action,
            string sampleSetId,
            int sampleIndex,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction,
            string injectedFault = null)
        {
            if (tracker == null) throw new ArgumentNullException(nameof(tracker));
            byte[] childKey = null;
            SnapshotRecord derived = null;
            FairQualificationSample result = null;
            tracker.InflightOperations = checked(tracker.InflightOperations + 1);
            try
            {
                var stochasticActionCoordinate =
                    FairBuildStochasticActionCoordinates(
                        record,
                        parentState,
                        new[] { action })[0];
                int instanceSeed;
                derived = FairDeriveSampleRoot(
                    parentState,
                    parentLineageKey,
                    stochasticActionCoordinate,
                    sampleSetId,
                    sampleIndex,
                    out childKey,
                    out instanceSeed);
                var timing = new SimulationStepTiming();
                var suppressed = 0;
                result = RunSimulationQueueIsolation(
                    record,
                    () =>
                    {
                        result = FairQualificationExecuteAndRestoreParent(
                            record,
                            parentState,
                            () => FairQualificationExecuteOneSample(
                                record,
                                derived,
                                action,
                                instanceSeed,
                                childKey,
                                timing,
                                tracker,
                                injectedFault),
                            tracker);
                        return result;
                    },
                    timing,
                    count =>
                    {
                        suppressed = checked(suppressed + count);
                        transaction?.AddSuppressedMessages(count);
                    });
                childKey = null; // result owns it
                result.SuppressedMessages = suppressed;
                return result;
            }
            catch
            {
                FairQualificationReleaseSample(result, tracker);
                throw;
            }
            finally
            {
                tracker.InflightOperations = checked(
                    tracker.InflightOperations - 1);
                FairReleasePrivateCheckpoint(derived);
                FairStochasticPrf.Wipe(childKey);
            }
        }

        private FairQualificationSample
            FairQualificationExecuteAndRestoreParent(
                IsolatedSimulationRecord record,
                SnapshotRecord parentState,
                Func<FairQualificationSample> execute,
                FairQualificationResourceTracker tracker)
        {
            FairQualificationSample execution = null;
            Exception executionError = null;
            Exception restoreError = null;
            try
            {
                execution = execute();
            }
            catch (Exception ex)
            {
                executionError = ex;
            }

            try
            {
                RestoreSimulationSnapshotCore(record, parentState);
                UnityEngine.Random.state = parentState.UnityRandomState;
                var proof = CaptureSimulationCheckpoint(
                    record, parentState.UnityRandomState);
                try
                {
                    RequireExactEngineStateEquality(
                        parentState,
                        proof,
                        "Qualification sample did not restore its parent.");
                }
                finally
                {
                    FairReleasePrivateCheckpoint(proof);
                }
            }
            catch (Exception ex)
            {
                restoreError = ex;
            }

            if (executionError == null && restoreError == null)
                return execution;

            FairQualificationReleaseSample(execution, tracker);
            if (executionError != null && restoreError != null)
                throw new AggregateException(
                    "qualification sample execution and parent restoration failed",
                    executionError,
                    restoreError);
            var error = executionError ?? restoreError;
            System.Runtime.ExceptionServices.ExceptionDispatchInfo
                .Capture(error)
                .Throw();
            throw new InvalidOperationException(
                "unreachable qualification sample error path");
        }

        private FairQualificationSample FairQualificationExecuteOneSample(
            IsolatedSimulationRecord record,
            SnapshotRecord derived,
            JObject action,
            int instanceSeed,
            byte[] childLineageKey,
            SimulationStepTiming timing,
            FairQualificationResourceTracker tracker,
            string injectedFault)
        {
            SnapshotRecord successor = null;
            try
            {
                using (FairStochasticRngControl.EnterSample(childLineageKey))
                {
                    RestoreSimulationSnapshotCore(record, derived);
                    UnityEngine.Random.state = derived.UnityRandomState;
                    if (record.Battle.InstanceRandomSeed != instanceSeed ||
                        ReadExactlyOneFairProbeInstanceSeed(
                            record.Battle.Serialize()) != instanceSeed)
                        throw new InvalidOperationException(
                            "qualification sample RNG seed failed exact readback");
                    FairStochasticRngControl.RecordInstanceRandomSeedRewrite();

                    FairQualificationMaybeInject(
                        injectedFault, "action_execution");
                    var stepResult = Step(
                        record.Battle,
                        new JObject { ["action"] = action.DeepClone() },
                        () =>
                        {
                            FairQualificationMaybeInject(
                                injectedFault, "settling");
                            SettleSimulationAfterAction(
                                record,
                                timing,
                                tracker.SettlePassLimit);
                        });
                    FairQualificationMaybeInject(injectedFault, "sanitization");
                    var transition = FairSanitizeProductionTransition(
                        stepResult,
                        action);
                    FairQualificationMaybeInject(injectedFault, "serialization");
                    var capturedSuccessor = CaptureSimulationCheckpoint(
                        record, UnityEngine.Random.state);
                    successor = tracker.Track(capturedSuccessor);
                    FairStochasticRngControl.RecordUnityRandomSandboxExecution(
                        !UnityEngine.Random.state.Equals(
                            derived.UnityRandomState));

                    if (string.Equals(
                            injectedFault,
                            "malformed_response_rollback",
                            StringComparison.Ordinal))
                    {
                        var malformed = (JObject)transition.DeepClone();
                        malformed.Remove("schema");
                        FairQualificationRequireSanitizedTransition(malformed);
                        throw new InvalidOperationException(
                            "malformed transition injection was not rejected");
                    }

                    if (string.Equals(
                            injectedFault,
                            "response_publication",
                            StringComparison.Ordinal))
                    {
                        FairCanonicalJson(transition);
                        throw new FairQualificationInjectedFault(
                            "response_publication");
                    }

                    var result = new FairQualificationSample
                    {
                        Transition = transition,
                        State = successor,
                        ChildLineageKey = childLineageKey,
                        Terminal = transition["terminated"].Value<bool>() ||
                                   transition["truncated"].Value<bool>(),
                        Timing = timing
                    };
                    successor = null;
                    return result;
                }
            }
            finally
            {
                if (successor != null) tracker.Release(successor);
            }
        }

        private static void FairQualificationMaybeInject(
            string requested,
            string point)
        {
            if (string.Equals(requested, point, StringComparison.Ordinal))
                throw new FairQualificationInjectedFault(point);
        }

        private static void FairQualificationRequireSanitizedTransition(
            JObject transition)
        {
            if (transition == null)
                throw new ArgumentNullException(nameof(transition));
            FairRuntimeRequireExactFields(
                transition,
                "qualification sanitized transition",
                "schema",
                "observation",
                "reward",
                "reward_perspective_team_ref",
                "reward_perspective_role",
                "terminated",
                "truncated",
                "accepted",
                "stale_action",
                "stale_reason");
            FairRuntimeRequireExactString(
                transition["schema"],
                SanitizedTransitionSchema,
                "qualification sanitized transition schema");
        }

        private static void FairQualificationReleaseSample(
            FairQualificationSample sample,
            FairQualificationResourceTracker tracker)
        {
            if (sample == null) return;
            FairStochasticPrf.Wipe(sample.ChildLineageKey);
            sample.ChildLineageKey = null;
            if (sample.State != null)
            {
                tracker.Release(sample.State);
                sample.State = null;
            }
            sample.Transition = null;
            sample.Timing = null;
        }

        private static string FairQualificationModeSampleSet(
            string phase,
            string mode,
            int coordinate)
        {
            return "socrl-fair-sample-set-qualification." + phase + "." +
                   mode + "." + coordinate.ToString(
                       CultureInfo.InvariantCulture);
        }

        private static byte[] FairQualificationModeKey(
            string mode,
            byte[] controllerRootKey,
            byte[] sealedRootKey)
        {
            if (string.Equals(
                    mode, FairQualificationControllerMode,
                    StringComparison.Ordinal))
                return controllerRootKey;
            if (string.Equals(
                    mode, FairQualificationSealedMode,
                    StringComparison.Ordinal))
                return sealedRootKey;
            throw new ArgumentOutOfRangeException(nameof(mode));
        }

        private static IEnumerable<string> FairQualificationModes()
        {
            yield return FairQualificationControllerMode;
            yield return FairQualificationSealedMode;
        }

        private static string FairQualificationTransitionSha256(
            JObject transition)
        {
            FairQualificationRequireSanitizedTransition(transition);
            return Sha256(FairCanonicalJson(transition));
        }

        private static string FairQualificationPublicObservationSha256(
            JObject transition)
        {
            return Sha256(FairCanonicalJson(transition["observation"]));
        }

        private static string FairQualificationUnitySha256(
            SnapshotRecord state)
        {
            return Sha256(UnityRandomStateFingerprint(state.UnityRandomState));
        }

        private static string FairQualificationInstanceSha256(
            SnapshotRecord state)
        {
            return Sha256(ReadExactlyOneFairProbeInstanceSeed(state.Serialized)
                .ToString(CultureInfo.InvariantCulture));
        }

        private static string FairQualificationBacteriaSha256(
            SnapshotRecord state)
        {
            return Sha256(BacteriaRuntimeFingerprint(
                state.SimulationBacteriaRuntime));
        }

        private void FairQualificationCollectSiblingFairness(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            IReadOnlyList<JObject> actions,
            FairQualificationPlanRecord plan,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            var baseline = actions.Take(Math.Max(1, actions.Count - 1)).ToArray();
            var permuted = baseline.AsEnumerable().Reverse().ToArray();
            var augmented = actions.ToArray();
            foreach (var mode in FairQualificationModes())
            {
                var key = FairQualificationModeKey(
                    mode, controllerRootKey, sealedRootKey);
                for (var actionIndex = 0;
                     actionIndex < baseline.Length;
                     actionIndex++)
                {
                    var action = baseline[actionIndex];
                    var actionSha = Sha256(FairCanonicalJson(action));
                    for (var sampleIndex = 0;
                         sampleIndex < plan.SamplesPerAction;
                         sampleIndex++)
                    {
                        var sampleSet = FairQualificationModeSampleSet(
                            "siblings", mode, actionIndex);
                        var baselineDigest =
                            FairQualificationExecuteFromSiblingSet(
                                record, root, key, baseline, action,
                                sampleSet, sampleIndex, tracker, transaction);
                        var permutedDigest =
                            FairQualificationExecuteFromSiblingSet(
                                record, root, key, permuted, action,
                                sampleSet, sampleIndex, tracker, transaction);
                        var augmentedDigest =
                            FairQualificationExecuteFromSiblingSet(
                                record, root, key, augmented, action,
                                sampleSet, sampleIndex, tracker, transaction);
                        rows.Add(new JObject
                        {
                            ["case_id"] = "sibling-" + mode + "-" +
                                actionIndex.ToString("D3", CultureInfo.InvariantCulture) +
                                "-" + sampleIndex.ToString(
                                    "D3", CultureInfo.InvariantCulture),
                            ["sampling_mode"] = mode,
                            ["action_sha256"] = actionSha,
                            ["sample_index"] = sampleIndex,
                            ["baseline_transition_sha256"] = baselineDigest,
                            ["permuted_transition_sha256"] = permutedDigest,
                            ["augmented_transition_sha256"] = augmentedDigest
                        });
                    }
                }
            }
        }

        private string FairQualificationExecuteFromSiblingSet(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] lineageKey,
            IReadOnlyList<JObject> siblingSet,
            JObject requestedAction,
            string sampleSet,
            int sampleIndex,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            var requested = FairCanonicalJson(requestedAction);
            var bound = siblingSet.SingleOrDefault(
                action => string.Equals(
                    FairCanonicalJson(action), requested, StringComparison.Ordinal));
            if (bound == null)
                throw new InvalidOperationException(
                    "qualification sibling set lost its bound action");
            FairQualificationSample sample = null;
            try
            {
                sample = FairQualificationRunSample(
                    record, root, lineageKey, bound, sampleSet, sampleIndex,
                    tracker, transaction);
                return FairQualificationTransitionSha256(sample.Transition);
            }
            finally
            {
                FairQualificationReleaseSample(sample, tracker);
            }
        }

        private void FairQualificationCollectReproducibility(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            IReadOnlyList<JObject> submittedActions,
            FairQualificationPlanRecord plan,
            JObject measurements,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            var reproducibility = (JArray)measurements["reproducibility"];
            for (var repeat = 0; repeat < plan.TrajectoryRepeats; repeat++)
            {
                var sampleSet = FairQualificationModeSampleSet(
                    "reproducibility", FairQualificationControllerMode, repeat);
                var first = FairQualificationRunTrajectory(
                    record, root, controllerRootKey, sampleSet,
                    plan.TrajectoryDepth, tracker, transaction);
                var second = FairQualificationRunTrajectory(
                    record, root, controllerRootKey, sampleSet,
                    plan.TrajectoryDepth, tracker, transaction);
                if (first.Depth < 1 || second.Depth < 1)
                    throw new InvalidOperationException(
                        "qualification reproducibility root had no executable " +
                        "validator-certified action");
                reproducibility.Add(new JObject
                {
                    ["case_id"] = "reproducibility-controller-" +
                        repeat.ToString("D4", CultureInfo.InvariantCulture),
                    ["sampling_mode"] = FairQualificationControllerMode,
                    ["depth"] = Math.Min(first.Depth, second.Depth),
                    ["first_public_tree_sha256"] = first.PublicSha256,
                    ["second_public_tree_sha256"] = second.PublicSha256,
                    ["first_complete_tree_sha256"] = first.CompleteSha256,
                    ["second_complete_tree_sha256"] = second.CompleteSha256
                });
            }

            var modeTrials = (JArray)measurements["mode_contract_trials"];
            FairQualificationSample controllerAccepted = null;
            FairQualificationSample sealedAccepted = null;
            try
            {
                controllerAccepted = FairQualificationRunSample(
                    record,
                    root,
                    controllerRootKey,
                    submittedActions[0],
                    FairQualificationModeSampleSet(
                        "mode-contract", FairQualificationControllerMode, 0),
                    0,
                    tracker,
                    transaction);
                modeTrials.Add(new JObject
                {
                    ["case_id"] = "mode-controller-seed-accepted",
                    ["sampling_mode"] = FairQualificationControllerMode,
                    ["controller_seed_supplied"] = true,
                    ["result_code"] = "accepted",
                    ["published_results"] = 1,
                    ["secret_fields_emitted"] = 0
                });

                sealedAccepted = FairQualificationRunSample(
                    record,
                    root,
                    sealedRootKey,
                    submittedActions[0],
                    FairQualificationModeSampleSet(
                        "mode-contract", FairQualificationSealedMode, 0),
                    0,
                    tracker,
                    transaction);
                modeTrials.Add(new JObject
                {
                    ["case_id"] = "mode-sealed-no-seed-accepted",
                    ["sampling_mode"] = FairQualificationSealedMode,
                    ["controller_seed_supplied"] = false,
                    ["result_code"] = "accepted",
                    ["published_results"] = 1,
                    ["secret_fields_emitted"] = 0
                });

                var rejected = false;
                try
                {
                    FairReadControllerSeed(
                        new JArray(Enumerable.Repeat(17, 32)),
                        FairQualificationSealedMode);
                }
                catch (ArgumentException)
                {
                    rejected = true;
                }
                if (!rejected)
                    throw new InvalidOperationException(
                        "sealed qualification mode accepted a controller seed");
                modeTrials.Add(new JObject
                {
                    ["case_id"] = "mode-sealed-controller-seed-rejected",
                    ["sampling_mode"] = FairQualificationSealedMode,
                    ["controller_seed_supplied"] = true,
                    ["result_code"] = "controller_seed_forbidden",
                    ["published_results"] = 0,
                    ["secret_fields_emitted"] = 0
                });
            }
            finally
            {
                FairQualificationReleaseSample(controllerAccepted, tracker);
                FairQualificationReleaseSample(sealedAccepted, tracker);
            }
        }

        private sealed class FairQualificationTrajectoryDigest
        {
            public int Depth;
            public string PublicSha256;
            public string CompleteSha256;
        }

        private FairQualificationTrajectoryDigest FairQualificationRunTrajectory(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] rootLineageKey,
            string sampleSet,
            int requestedDepth,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            SnapshotRecord currentState = null;
            byte[] currentKey = null;
            var publicDigests = new JArray();
            var completeDigests = new JArray();
            var depth = 0;
            try
            {
                currentState = tracker.Track(
                    FairClonePrivateCheckpoint(
                        root, "fair-qualification-trajectory"));
                currentKey = (byte[])rootLineageKey.Clone();
                for (var index = 0; index < requestedDepth; index++)
                {
                    var legal = FairQualificationLegalActions(
                        record, currentState, maximum: 1);
                    if (legal.Count == 0) break;
                    FairQualificationSample sample = null;
                    try
                    {
                        sample = FairQualificationRunSample(
                            record,
                            currentState,
                            currentKey,
                            legal[0],
                            sampleSet,
                            index,
                            tracker,
                            transaction);
                        publicDigests.Add(
                            FairQualificationTransitionSha256(sample.Transition));
                        completeDigests.Add(
                            CompleteEngineStateHash(sample.State));
                        depth++;
                        if (sample.Terminal) break;

                        tracker.Release(currentState);
                        currentState = sample.State;
                        sample.State = null;
                        FairStochasticPrf.Wipe(currentKey);
                        currentKey = sample.ChildLineageKey;
                        sample.ChildLineageKey = null;
                    }
                    finally
                    {
                        FairQualificationReleaseSample(sample, tracker);
                    }
                }
                return new FairQualificationTrajectoryDigest
                {
                    Depth = depth,
                    PublicSha256 = Sha256(FairCanonicalJson(publicDigests)),
                    CompleteSha256 = Sha256(FairCanonicalJson(completeDigests))
                };
            }
            finally
            {
                if (currentState != null) tracker.Release(currentState);
                FairStochasticPrf.Wipe(currentKey);
            }
        }

        private void FairQualificationCollectDistributions(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            IReadOnlyList<JObject> actions,
            FairQualificationPlanRecord plan,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            var actionsByDigest = actions.ToDictionary(
                action => Sha256(FairCanonicalJson(action)),
                action => action,
                StringComparer.Ordinal);
            foreach (var spec in plan.DistributionSpecs)
            {
                if (!actionsByDigest.TryGetValue(
                        spec.ActionSha256, out var action))
                    throw new InvalidOperationException(
                        "qualification distribution action binding disappeared");
                var counts = new int[spec.BinLabels.Length];
                var key = FairQualificationModeKey(
                    spec.SamplingMode, controllerRootKey, sealedRootKey);
                var sampleSet = FairQualificationModeSampleSet(
                    "distribution." + spec.CaseId,
                    spec.SamplingMode,
                    0);
                for (var sampleIndex = 0;
                     sampleIndex < spec.MinimumSamples;
                     sampleIndex++)
                {
                    FairQualificationSample sample = null;
                    try
                    {
                        sample = FairQualificationRunSample(
                            record, root, key, action, sampleSet, sampleIndex,
                            tracker, transaction);
                        var digest = FairQualificationTransitionSha256(
                            sample.Transition);
                        var bin = Array.FindIndex(
                            spec.TransitionBins,
                            value => value != null && string.Equals(
                                value, digest, StringComparison.Ordinal));
                        if (bin < 0) bin = counts.Length - 1;
                        counts[bin] = checked(counts[bin] + 1);
                    }
                    finally
                    {
                        FairQualificationReleaseSample(sample, tracker);
                    }
                }
                rows.Add(new JObject
                {
                    ["case_id"] = spec.CaseId,
                    ["sampling_mode"] = spec.SamplingMode,
                    ["action_sha256"] = spec.ActionSha256,
                    ["outcome_projection"] =
                        FairQualificationTransitionProjection,
                    ["bin_labels"] = new JArray(spec.BinLabels),
                    ["sanitized_transition_sha256_bins"] = new JArray(
                        spec.TransitionBins.Select(value => value == null
                            ? JValue.CreateNull()
                            : new JValue(value))),
                    ["observed_counts"] = new JArray(counts),
                    ["preregistration_sha256"] =
                        Sha256(FairCanonicalJson(spec.Wire))
                });
            }
        }

        private void FairQualificationCollectContinuations(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            FairQualificationPlanRecord plan,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            foreach (var mode in FairQualificationModes())
            {
                var rootKey = FairQualificationModeKey(
                    mode, controllerRootKey, sealedRootKey);
                for (var repeat = 0;
                     repeat < plan.TrajectoryRepeats;
                     repeat++)
                {
                    SnapshotRecord currentState = null;
                    byte[] currentKey = null;
                    try
                    {
                        currentState = tracker.Track(
                            FairClonePrivateCheckpoint(
                                root, "fair-qualification-continuation"));
                        currentKey = (byte[])rootKey.Clone();
                        var sampleSet = FairQualificationModeSampleSet(
                            "continuation", mode, repeat);
                        for (var depth = 1;
                             depth <= plan.TrajectoryDepth;
                             depth++)
                        {
                            var legal = FairQualificationLegalActions(
                                record, currentState, maximum: 1);
                            if (legal.Count == 0) break;
                            FairQualificationSample first = null;
                            FairQualificationSample replayed = null;
                            try
                            {
                                first = FairQualificationRunSample(
                                    record, currentState, currentKey, legal[0],
                                    sampleSet, depth - 1, tracker, transaction);
                                replayed = FairQualificationRunSample(
                                    record, currentState, currentKey, legal[0],
                                    sampleSet, depth - 1, tracker, transaction);
                                var settleHashes =
                                    FairQualificationSettleEngineStateHashes(first);
                                rows.Add(new JObject
                                {
                                    ["case_id"] = "continuation-" + mode + "-" +
                                        repeat.ToString(
                                            "D4", CultureInfo.InvariantCulture),
                                    ["sampling_mode"] = mode,
                                    ["depth"] = depth,
                                    ["first_serialized_sha256"] =
                                        first.State.StateHash,
                                    ["replayed_serialized_sha256"] =
                                        replayed.State.StateHash,
                                    ["first_unity_rng_sha256"] =
                                        FairQualificationUnitySha256(first.State),
                                    ["replayed_unity_rng_sha256"] =
                                        FairQualificationUnitySha256(replayed.State),
                                    ["first_instance_rng_sha256"] =
                                        FairQualificationInstanceSha256(first.State),
                                    ["replayed_instance_rng_sha256"] =
                                        FairQualificationInstanceSha256(replayed.State),
                                    ["first_bacteria_sha256"] =
                                        FairQualificationBacteriaSha256(first.State),
                                    ["replayed_bacteria_sha256"] =
                                        FairQualificationBacteriaSha256(replayed.State),
                                    ["first_public_sha256"] =
                                        FairQualificationTransitionSha256(
                                            first.Transition),
                                    ["replayed_public_sha256"] =
                                        FairQualificationTransitionSha256(
                                            replayed.Transition),
                                    ["settle_hashes"] = settleHashes
                                });

                                if (first.Terminal) break;
                                tracker.Release(currentState);
                                currentState = first.State;
                                first.State = null;
                                FairStochasticPrf.Wipe(currentKey);
                                currentKey = first.ChildLineageKey;
                                first.ChildLineageKey = null;
                            }
                            finally
                            {
                                FairQualificationReleaseSample(first, tracker);
                                FairQualificationReleaseSample(replayed, tracker);
                            }
                        }
                    }
                    finally
                    {
                        if (currentState != null) tracker.Release(currentState);
                        FairStochasticPrf.Wipe(currentKey);
                    }
                }
            }
        }

        private static JArray FairQualificationSettleEngineStateHashes(
            FairQualificationSample sample)
        {
            if (sample?.Timing == null || sample.Timing.SettlePasses.Count < 2)
                throw new InvalidOperationException(
                    "qualification sample omitted the atomic settle trace");
            var result = new JArray();
            foreach (var pass in sample.Timing.SettlePasses)
            {
                if (pass == null || string.IsNullOrEmpty(pass.EngineStateHash))
                    throw new InvalidOperationException(
                        "qualification settle trace omitted a complete EngineState hash");
                result.Add(pass.EngineStateHash);
            }
            var count = result.Count;
            if (!string.Equals(
                    result[count - 2].Value<string>(),
                    result[count - 1].Value<string>(),
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "qualification settle trace did not end with two stable complete EngineStates");
            return result;
        }

        private void FairQualificationCollectQuiescence(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            JObject action,
            FairQualificationPlanRecord plan,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            foreach (var mode in FairQualificationModes())
            {
                RestoreSimulationSnapshotCore(record, root);
                UnityEngine.Random.state = root.UnityRandomState;
                rows.Add(FairQualificationCaptureQuiescenceRowIsolated(
                    record,
                    root,
                    mode,
                    "idle",
                    plan.FrameChecks,
                    settlePasses: 0,
                    settleLimit: plan.SettlePassLimit,
                    priorSuppressedMessages: 0,
                    transaction));

                FairQualificationSample sample = null;
                try
                {
                    sample = FairQualificationRunSample(
                        record,
                        root,
                        FairQualificationModeKey(
                            mode, controllerRootKey, sealedRootKey),
                        action,
                        FairQualificationModeSampleSet(
                            "quiescence", mode, 0),
                        0,
                        tracker,
                        transaction);
                    rows.Add(FairQualificationCaptureQuiescenceRowIsolated(
                        record,
                        sample.State,
                        mode,
                        "post_action",
                        plan.FrameChecks,
                        sample.Timing?.SettlingPasses ?? 0,
                        plan.SettlePassLimit,
                        sample.SuppressedMessages,
                        transaction));
                }
                finally
                {
                    FairQualificationReleaseSample(sample, tracker);
                    RestoreSimulationSnapshotCore(record, root);
                    UnityEngine.Random.state = root.UnityRandomState;
                }
            }
        }

        private JObject FairQualificationCaptureQuiescenceRowIsolated(
            IsolatedSimulationRecord record,
            SnapshotRecord state,
            string mode,
            string phase,
            int checks,
            int settlePasses,
            int settleLimit,
            int priorSuppressedMessages,
            SimulationTransactionContext transaction)
        {
            var suppressed = 0;
            var row = RunSimulationQueueIsolation(
                record,
                () => FairQualificationQuiescenceRow(
                    record,
                    state,
                    mode,
                    phase,
                    checks,
                    settlePasses,
                    settleLimit,
                    sharedDispatchMessages: 0),
                onSuppressed: count =>
                {
                    suppressed = checked(suppressed + count);
                    transaction?.AddSuppressedMessages(count);
                });
            row["shared_dispatch_messages"] = checked(
                priorSuppressedMessages + suppressed);
            return row;
        }

        private JObject FairQualificationQuiescenceRow(
            IsolatedSimulationRecord record,
            SnapshotRecord state,
            string mode,
            string phase,
            int checks,
            int settlePasses,
            int settleLimit,
            int sharedDispatchMessages)
        {
            var hashes = new JArray();
            var queues = new JArray();
            RestoreSimulationSnapshotCore(record, state);
            UnityEngine.Random.state = state.UnityRandomState;
            for (var index = 0; index < checks; index++)
            {
                if (!TryVerifySimulationContextFrozen(record, out var freezeError))
                    throw new InvalidOperationException(
                        "qualification quiescence lost freeze topology: " +
                        freezeError);
                var checkpoint = CaptureSimulationCheckpoint(
                    record, state.UnityRandomState);
                try { hashes.Add(CompleteEngineStateHash(checkpoint)); }
                finally { FairReleasePrivateCheckpoint(checkpoint); }
                queues.Add(FairQualificationReactiveQueueDepth(record));
            }
            return new JObject
            {
                ["case_id"] = "quiescence-" + mode + "-" + phase,
                ["sampling_mode"] = mode,
                ["phase"] = phase,
                ["state_hashes"] = hashes,
                ["reactive_queue_depths"] = queues,
                // This is a synchronous call-route diagnostic, not an across-frame
                // tick measurement. The external gate remains closed until a held
                // private continuation is sampled by distinct Unity-frame RPCs.
                ["non_simulation_tick_count"] = 0,
                ["shared_dispatch_messages"] = sharedDispatchMessages,
                ["settle_passes"] = settlePasses,
                ["settle_limit"] = settleLimit
            };
        }

        private static int FairQualificationReactiveQueueDepth(
            IsolatedSimulationRecord record)
        {
            var found = false;
            var total = 0;
            foreach (var tickable in ProbeEnumerate(
                         ProbeTryMember(record.SimulationContext, "_tickables")))
            {
                if (tickable == null) continue;
                var type = tickable.GetType();
                var fullName = type.FullName ?? type.Name;
                if (!fullName.EndsWith(
                        ".ReactiveSystemManager", StringComparison.Ordinal) &&
                    !string.Equals(
                        type.Name, "ReactiveSystemManager", StringComparison.Ordinal))
                    continue;
                found = true;
                foreach (var member in new[] { "_tasks", "_queuedTasks" })
                    total = checked(total + ProbeEnumerate(
                        ProbeTryMember(tickable, member)).Count());
            }
            if (!found)
                throw new InvalidOperationException(
                    "qualification cannot inspect a simulation-local reactive queue");
            return total;
        }

        private List<JObject> FairQualificationLegalActions(
            IsolatedSimulationRecord record,
            SnapshotRecord state,
            int maximum)
        {
            if (maximum < 1) throw new ArgumentOutOfRangeException(nameof(maximum));
            RestoreSimulationSnapshotCore(record, state);
            UnityEngine.Random.state = state.UnityRandomState;
            var projected = FairPositiveProjectLegalActions(
                BuildActionSetPayload(record.Battle));
            // Factorized cast_spell_choice entries require a separate target
            // resolution transaction and are not executable semantic actions.
            // Trajectory qualification therefore selects only the already
            // concrete validator-certified action array.
            var values = ((JArray)projected["actions"])
                .OfType<JObject>()
                .Select(value => (JObject)value.DeepClone())
                .OrderBy(FairCanonicalJson, StringComparer.Ordinal)
                .Take(maximum)
                .ToList();
            if (values.Count == 0 &&
                !projected["complete"].Value<bool>())
                throw new InvalidOperationException(
                    "qualification legal action set was incomplete");
            return values;
        }

        private void FairQualificationCollectLifecycle(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            FairQualificationPlanRecord plan,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            if (FairLifecycleFor(record.SimulationId, create: false) != null)
                throw new InvalidOperationException(
                    "qualification production-lifecycle sandbox requires an unused fair lifecycle");
            FairLifecycleFor(record.SimulationId, create: true);
            try
            {
                foreach (var mode in FairQualificationModes())
                {
                    var lifecycle = FairLifecycleFor(
                        record.SimulationId, create: false);
                    var rootKey = FairQualificationModeKey(
                        mode, controllerRootKey, sealedRootKey);
                    var before = FairCaptureQualificationResources(record, tracker);
                    var productionBefore =
                        FairQualificationProductionLifecycleMetrics(lifecycle);
                    var cyclesCompleted = 0;
                    var visitedNodes = 0;
                    var maxDepth = 0;
                    var branchingReached = 0;
                    var malformedAttempts = 0;
                    var malformedSucceeded = 0;
                    var lostAckAttempts = 0;
                    var lostAckSucceeded = 0;

                    for (var cycle = 0; cycle < plan.LifecycleCycles; cycle++)
                    {
                        var cycleBefore =
                            FairCaptureQualificationResources(record, tracker);
                        var exercised = FairQualificationRunProductionLifecycleCycle(
                            record,
                            root,
                            rootKey,
                            mode,
                            cycle,
                            plan);
                        visitedNodes = Math.Max(
                            visitedNodes, exercised.VisitedNodes);
                        maxDepth = Math.Max(
                            maxDepth, exercised.MaxDepth);
                        branchingReached = Math.Max(
                            branchingReached, exercised.BranchingReached);
                        malformedAttempts++;
                        if (exercised.MalformedRollbackSucceeded)
                            malformedSucceeded++;
                        lostAckAttempts++;
                        if (exercised.LostAckRetrySucceeded)
                            lostAckSucceeded++;

                        var cycleAfter =
                            FairCaptureQualificationResources(record, tracker);
                        if (!JToken.DeepEquals(cycleBefore, cycleAfter))
                            throw new InvalidOperationException(
                                "qualification production lifecycle cycle leaked a resource");
                        FairQualificationRequireNoActiveProductionResources(
                            FairQualificationProductionLifecycleMetrics(lifecycle),
                            "qualification production lifecycle cycle");
                        cyclesCompleted++;
                    }

                    var after = FairCaptureQualificationResources(record, tracker);
                    var productionAfter =
                        FairQualificationProductionLifecycleMetrics(lifecycle);
                    rows.Add(new JObject
                    {
                        ["case_id"] = "lifecycle-" + mode,
                        ["sampling_mode"] = mode,
                        ["cycles_completed"] = cyclesCompleted,
                        ["visited_nodes"] = visitedNodes,
                        ["max_depth_reached"] = maxDepth,
                        ["branching_reached"] = branchingReached,
                        ["malformed_rollbacks_attempted"] = malformedAttempts,
                        ["malformed_rollbacks_succeeded"] = malformedSucceeded,
                        ["lost_ack_retries_attempted"] = lostAckAttempts,
                        ["lost_ack_retries_succeeded"] = lostAckSucceeded,
                        ["resources_before"] = before,
                        ["resources_after"] = after,
                        ["production_lifecycle_before"] = productionBefore,
                        ["production_lifecycle_after"] = productionAfter
                    });
                }
            }
            finally
            {
                ReleaseFairStochasticSimulationResources(record.SimulationId);
            }
        }

        private sealed class FairQualificationTreeMetrics
        {
            public int VisitedNodes;
            public int MaxDepth;
            public int BranchingReached;
        }

        private sealed class FairQualificationProductionLifecycleResult
        {
            public int VisitedNodes;
            public int MaxDepth;
            public int BranchingReached;
            public bool MalformedRollbackSucceeded;
            public bool LostAckRetrySucceeded;
        }

        private sealed class FairQualificationProductionSession
        {
            public FairSimulationLifecycle Lifecycle;
            public FairSessionRecord Session;
            public string SessionToken;
        }

        private sealed class FairQualificationProductionNode
        {
            public string ContinuationId;
            public int Depth;
        }

        private sealed class FairQualificationProductionRequest
        {
            public string RequestId;
            public string RequestToken;
            public string SampleSetId;
            public JObject Response;
            public bool Terminal;
        }

        private static JObject FairQualificationProductionLifecycleMetrics(
            FairSimulationLifecycle lifecycle)
        {
            var sessions = lifecycle?.Sessions.Values.ToArray() ??
                           Array.Empty<FairSessionRecord>();
            var sessionTombstones = lifecycle?.SessionTombstones.Metrics();
            var activeRequestMetrics = sessions.Select(
                    session => session.RequestTombstones.Metrics())
                .ToArray();
            var activeContinuationMetrics = sessions.Select(
                    session => session.ContinuationTombstones.Metrics())
                .ToArray();
            return new JObject
            {
                ["active_sessions"] = sessions.Length,
                ["active_continuations"] = sessions.Sum(
                    session => session.Continuations.Count),
                ["request_ledger_entries"] = sessions.Sum(
                    session => session.RequestLedger.Count),
                ["request_ledger_bytes"] = sessions.Sum(
                    session => session.RequestLedgerBytes),
                ["active_checkpoint_bytes"] =
                    lifecycle?.ActiveCheckpointBytes ?? 0L,
                ["inflight_operations"] = sessions.Count(
                    session => session.Inflight),
                ["session_tombstone_count"] = sessionTombstones?.Count ?? 0,
                ["session_tombstone_capacity"] =
                    sessionTombstones?.Capacity ?? FairMaxSessionTombstonesPerSimulation,
                ["session_tombstone_insertions"] =
                    sessionTombstones?.Insertions ?? 0L,
                ["session_tombstone_evictions"] =
                    sessionTombstones?.Evictions ?? 0L,
                ["session_already_absent_hits"] =
                    sessionTombstones?.AlreadyAbsentHits ?? 0L,
                ["session_authority_mismatch_rejects"] =
                    sessionTombstones?.AuthorityMismatchRejects ?? 0L,
                ["request_tombstone_count"] = activeRequestMetrics.Sum(
                    value => value.Count),
                ["request_tombstone_high_water"] = Math.Max(
                    lifecycle?.HighWaterRequestTombstones ?? 0,
                    activeRequestMetrics.Select(value => value.Count)
                        .DefaultIfEmpty(0).Max()),
                ["request_tombstone_capacity_per_session"] =
                    FairMaxRequestTombstonesPerSession,
                ["request_tombstone_insertions"] = checked(
                    (lifecycle?.ReleasedRequestTombstoneInsertions ?? 0L) +
                    activeRequestMetrics.Sum(value => value.Insertions)),
                ["request_tombstone_evictions"] = checked(
                    (lifecycle?.ReleasedRequestTombstoneEvictions ?? 0L) +
                    activeRequestMetrics.Sum(value => value.Evictions)),
                ["request_already_absent_hits"] = checked(
                    (lifecycle?.ReleasedRequestAlreadyAbsentHits ?? 0L) +
                    activeRequestMetrics.Sum(value => value.AlreadyAbsentHits)),
                ["request_authority_mismatch_rejects"] = checked(
                    (lifecycle?.ReleasedRequestAuthorityMismatchRejects ?? 0L) +
                    activeRequestMetrics.Sum(
                        value => value.AuthorityMismatchRejects)),
                ["continuation_tombstone_count"] = activeContinuationMetrics.Sum(
                    value => value.Count),
                ["continuation_tombstone_high_water"] = Math.Max(
                    lifecycle?.HighWaterContinuationTombstones ?? 0,
                    activeContinuationMetrics.Select(value => value.Count)
                        .DefaultIfEmpty(0).Max()),
                ["continuation_tombstone_capacity_per_session"] =
                    FairMaxContinuationTombstonesPerSession,
                ["continuation_tombstone_insertions"] = checked(
                    (lifecycle?.ReleasedContinuationTombstoneInsertions ?? 0L) +
                    activeContinuationMetrics.Sum(value => value.Insertions)),
                ["continuation_tombstone_evictions"] = checked(
                    (lifecycle?.ReleasedContinuationTombstoneEvictions ?? 0L) +
                    activeContinuationMetrics.Sum(value => value.Evictions)),
                ["continuation_already_absent_hits"] = checked(
                    (lifecycle?.ReleasedContinuationAlreadyAbsentHits ?? 0L) +
                    activeContinuationMetrics.Sum(
                        value => value.AlreadyAbsentHits)),
                ["continuation_authority_mismatch_rejects"] = checked(
                    (lifecycle?.ReleasedContinuationAuthorityMismatchRejects ?? 0L) +
                    activeContinuationMetrics.Sum(
                        value => value.AuthorityMismatchRejects)),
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
        }

        private static void FairQualificationRequireNoActiveProductionResources(
            JObject metrics,
            string path)
        {
            foreach (var field in new[]
                     {
                         "active_sessions",
                         "active_continuations",
                         "request_ledger_entries",
                         "request_ledger_bytes",
                         "active_checkpoint_bytes",
                         "inflight_operations",
                         "request_tombstone_count",
                         "continuation_tombstone_count"
                     })
            {
                if (metrics[field].Value<long>() != 0)
                    throw new InvalidOperationException(
                        path + " retained production resource " + field);
            }
        }

        private FairQualificationProductionLifecycleResult
            FairQualificationRunProductionLifecycleCycle(
                IsolatedSimulationRecord record,
                SnapshotRecord root,
                byte[] rootLineageKey,
                string mode,
                int cycle,
                FairQualificationPlanRecord plan)
        {
            var owned = FairQualificationCreateProductionSession(
                record, root, rootLineageKey, mode);
            var requests = new List<FairQualificationProductionRequest>();
            try
            {
                var result = new FairQualificationProductionLifecycleResult
                {
                    VisitedNodes = 1,
                    MaxDepth = 0,
                    BranchingReached = 0
                };
                var queue = new Queue<FairQualificationProductionNode>();
                queue.Enqueue(new FairQualificationProductionNode
                {
                    ContinuationId = null,
                    Depth = 0
                });
                var firstRequest = true;
                while (queue.Count != 0 &&
                       result.VisitedNodes < plan.TreeMaxNodes)
                {
                    var node = queue.Dequeue();
                    if (node.Depth >= plan.TreeDepth) continue;
                    List<JObject> legal;
                    if (node.ContinuationId == null)
                    {
                        legal = FairQualificationLegalActions(
                            record, root, plan.TreeBranching);
                    }
                    else
                    {
                        FairQualificationCallProductionContinuationObserve(
                            record, owned, node.ContinuationId);
                        var legalResponse =
                            FairQualificationCallProductionContinuationLegalActions(
                                record, owned, node.ContinuationId);
                        legal = ((JArray)legalResponse["legal_actions"]["actions"])
                            .OfType<JObject>()
                            .Select(value => (JObject)value.DeepClone())
                            .OrderBy(FairCanonicalJson, StringComparer.Ordinal)
                            .Take(plan.TreeBranching)
                            .ToList();
                    }
                    var remaining = plan.TreeMaxNodes - result.VisitedNodes;
                    if (legal.Count > remaining)
                        legal = legal.Take(remaining).ToList();
                    if (legal.Count == 0) continue;
                    result.BranchingReached = Math.Max(
                        result.BranchingReached, legal.Count);

                    var request = FairQualificationCallProductionBranch(
                        record,
                        owned,
                        node.ContinuationId,
                        legal,
                        "tree." + cycle.ToString(CultureInfo.InvariantCulture) +
                        "." + requests.Count.ToString(CultureInfo.InvariantCulture));
                    requests.Add(request);
                    if (firstRequest)
                    {
                        var replay = FairQualificationCallProductionBranch(
                            record,
                            owned,
                            node.ContinuationId,
                            legal,
                            "tree." + cycle.ToString(CultureInfo.InvariantCulture) +
                            "." + (requests.Count - 1).ToString(
                                CultureInfo.InvariantCulture),
                            request.RequestId,
                            request.RequestToken,
                            request.SampleSetId);
                        result.LostAckRetrySucceeded = JToken.DeepEquals(
                            request.Response, replay.Response);
                        firstRequest = false;
                    }

                    foreach (var continuation in
                             FairQualificationProductionContinuations(
                                 request.Response))
                    {
                        var depth = checked(node.Depth + 1);
                        result.VisitedNodes++;
                        result.MaxDepth = Math.Max(result.MaxDepth, depth);
                        if (continuation != null && depth < plan.TreeDepth)
                        {
                            queue.Enqueue(new FairQualificationProductionNode
                            {
                                ContinuationId = continuation,
                                Depth = depth
                            });
                        }
                    }
                }

                if (requests.Count == 0)
                    throw new InvalidOperationException(
                        "qualification production tree did not execute a branch request");
                var malformedRequest = requests[requests.Count - 1];
                var malformed = (JObject)malformedRequest.Response.DeepClone();
                malformed.Remove("schema");
                try
                {
                    FairRuntimeRequireExactFields(
                        malformed,
                        "qualification malformed production branch",
                        "schema",
                        "simulation_id",
                        "session_id",
                        "request_id",
                        "runtime_identity_sha256",
                        "runtime_binding_epoch",
                        "sampling_mode",
                        "mechanism",
                        "live_hidden_rng_independent",
                        "external_authorization_bound",
                        "authorization_reference_sha256",
                        "samples_per_action",
                        "active_continuations_in_session",
                        "active_continuations_in_simulation",
                        "branches");
                    throw new InvalidOperationException(
                        "qualification malformed production response was accepted");
                }
                catch (ArgumentException)
                {
                    var rollback = FairQualificationCallProductionRollback(
                        record, owned, malformedRequest);
                    var retry = FairQualificationCallProductionRollback(
                        record, owned, malformedRequest);
                    malformedRequest.Terminal = true;
                    result.MalformedRollbackSucceeded =
                        rollback["rolled_back"].Value<bool>() &&
                        retry["rolled_back"].Value<bool>() &&
                        retry["already_absent"].Value<bool>();
                }

                foreach (var request in requests.AsEnumerable().Reverse())
                {
                    if (request.Terminal) continue;
                    var rollback = FairQualificationCallProductionRollback(
                        record, owned, request);
                    if (!rollback["rolled_back"].Value<bool>())
                        throw new InvalidOperationException(
                            "qualification production rollback was not acknowledged");
                    request.Terminal = true;
                }

                FairQualificationExerciseProductionCommitAndRelease(
                    record, root, owned, cycle);
                FairQualificationReleaseProductionSession(record, owned);
                return result;
            }
            finally
            {
                FairQualificationForceReleaseProductionSession(owned);
            }
        }

        private FairQualificationProductionSession
            FairQualificationCreateProductionSession(
                IsolatedSimulationRecord record,
                SnapshotRecord root,
                byte[] rootLineageKey,
                string mode)
        {
            var lifecycle = FairLifecycleFor(record.SimulationId, create: false)
                ?? throw new InvalidOperationException(
                    "qualification production lifecycle sandbox disappeared");
            SnapshotRecord rootCopy = null;
            FairSessionRecord session = null;
            byte[] capability = null;
            var registered = false;
            var lifecycleBytesAccounted = false;
            try
            {
                var sessionId = FairNewIdentifier(FairSessionIdPrefix);
                var sessionToken = FairNewCapabilityToken(FairSessionTokenPrefix);
                capability = FairRequireCapability(
                    new JValue(sessionToken),
                    FairSessionTokenPrefix,
                    "qualification production session capability");
                var binding = ComputeFairRuntimeBinding(record);
                rootCopy = FairClonePrivateCheckpoint(
                    root, "fair-qualification-production:" + sessionId);
                var rootBytes = FairCheckpointBytes(rootCopy);
                FairRequireCheckpointCapacity(
                    lifecycle, null, rootBytes, additionalContinuations: 0);
                session = new FairSessionRecord
                {
                    SimulationId = record.SimulationId,
                    SessionId = sessionId,
                    SessionCapability = FairCloneSecret(capability),
                    LineageId = FairNewIdentifier(FairLineageIdPrefix),
                    SessionIndex = FairNextSessionIndex(lifecycle),
                    SamplingMode = mode,
                    RootLineageKey = FairCloneSecret(rootLineageKey),
                    RootState = rootCopy,
                    RootCheckpointBytes = rootBytes,
                    ActiveCheckpointBytes = rootBytes,
                    RuntimeIdentitySha256 = binding.RuntimeIdentitySha256,
                    RuntimeBindingEpoch = binding.RuntimeBindingEpoch,
                    PreflightId = FairNewIdentifier("qualification-preflight-"),
                    RootStateBindingSha256 = CompleteEngineStateHash(root),
                    AuthorizationReferenceSha256 = Sha256(
                        "qualification-only-authorization"),
                    QualificationEvidenceSha256 = Sha256(
                        "qualification-only-evidence"),
                    OpenFingerprintSha256 = Sha256(
                        "qualification-only-open:" + sessionId),
                    Runtime = (JObject)binding.Runtime.DeepClone(),
                    QualificationOnly = true
                };
                rootCopy = null;
                session.Descriptor = FairSessionDescriptor(session);
                lifecycle.Sessions.Add(sessionId, session);
                registered = true;
                lifecycle.ActiveCheckpointBytes = checked(
                    lifecycle.ActiveCheckpointBytes + rootBytes);
                lifecycleBytesAccounted = true;
                FairUpdateHighWater(lifecycle);
                var result = new FairQualificationProductionSession
                {
                    Lifecycle = lifecycle,
                    Session = session,
                    SessionToken = sessionToken
                };
                session = null;
                return result;
            }
            finally
            {
                BoundedSecretOwnerTombstoneCache.Wipe(capability);
                FairReleasePrivateCheckpoint(rootCopy);
                if (session != null)
                {
                    if (registered)
                        lifecycle.Sessions.Remove(session.SessionId);
                    FairReleaseSessionResources(
                        lifecycle,
                        session,
                        accountLifecycleBytes: lifecycleBytesAccounted);
                }
            }
        }

        private FairQualificationProductionRequest
            FairQualificationCallProductionBranch(
                IsolatedSimulationRecord record,
                FairQualificationProductionSession owned,
                string continuationId,
                IReadOnlyList<JObject> actions,
                string coordinate,
                string requestId = null,
                string requestToken = null,
                string sampleSetId = null)
        {
            if (string.IsNullOrEmpty(coordinate))
                throw new ArgumentException(
                    "qualification production branch coordinate is required",
                    nameof(coordinate));
            requestId = requestId ?? FairNewIdentifier("");
            requestToken = requestToken ??
                           FairNewCapabilityToken(FairRequestTokenPrefix);
            sampleSetId = sampleSetId ??
                          FairNewCapabilityToken(FairSampleSetIdPrefix);
            var source = continuationId == null
                ? new JObject { ["kind"] = "session_root" }
                : new JObject
                {
                    ["kind"] = "continuation",
                    ["continuation_id"] = continuationId
                };
            var response = (JObject)FairStochasticBranch(new JObject
            {
                ["schema"] = FairBranchRequestSchema,
                ["simulation_id"] = record.SimulationId,
                ["session_id"] = owned.Session.SessionId,
                ["session_creation_token"] = owned.SessionToken,
                ["request_id"] = requestId,
                ["request_creation_token"] = requestToken,
                ["sample_set_id"] = sampleSetId,
                ["runtime_identity_sha256"] =
                    owned.Session.RuntimeIdentitySha256,
                ["runtime_binding_epoch"] = owned.Session.RuntimeBindingEpoch,
                ["source"] = source,
                ["sampling_mode"] = owned.Session.SamplingMode,
                ["mechanism"] = FairMechanism,
                ["samples_per_action"] = 1,
                ["actions"] = new JArray(
                    actions.Select(action => action.DeepClone()))
            });
            return new FairQualificationProductionRequest
            {
                RequestId = requestId,
                RequestToken = requestToken,
                SampleSetId = sampleSetId,
                Response = response
            };
        }

        private static List<string> FairQualificationProductionContinuations(
            JObject response)
        {
            var result = new List<string>();
            foreach (var branch in ((JArray)response["branches"]).OfType<JObject>())
            foreach (var outcome in ((JArray)branch["outcomes"]).OfType<JObject>())
            {
                var descriptor = outcome["continuation"] as JObject;
                result.Add(descriptor?["continuation_id"]?.Value<string>());
            }
            return result;
        }

        private JObject FairQualificationCallProductionContinuationObserve(
            IsolatedSimulationRecord record,
            FairQualificationProductionSession owned,
            string continuationId)
        {
            return (JObject)FairStochasticContinuationObserve(new JObject
            {
                ["schema"] = FairContinuationReferenceRequestSchema,
                ["simulation_id"] = record.SimulationId,
                ["session_id"] = owned.Session.SessionId,
                ["session_creation_token"] = owned.SessionToken,
                ["runtime_identity_sha256"] =
                    owned.Session.RuntimeIdentitySha256,
                ["runtime_binding_epoch"] = owned.Session.RuntimeBindingEpoch,
                ["continuation_id"] = continuationId
            });
        }

        private JObject FairQualificationCallProductionContinuationLegalActions(
            IsolatedSimulationRecord record,
            FairQualificationProductionSession owned,
            string continuationId)
        {
            return (JObject)FairStochasticContinuationLegalActions(new JObject
            {
                ["schema"] = FairContinuationReferenceRequestSchema,
                ["simulation_id"] = record.SimulationId,
                ["session_id"] = owned.Session.SessionId,
                ["session_creation_token"] = owned.SessionToken,
                ["runtime_identity_sha256"] =
                    owned.Session.RuntimeIdentitySha256,
                ["runtime_binding_epoch"] = owned.Session.RuntimeBindingEpoch,
                ["continuation_id"] = continuationId
            });
        }

        private JObject FairQualificationCallProductionRollback(
            IsolatedSimulationRecord record,
            FairQualificationProductionSession owned,
            FairQualificationProductionRequest request)
        {
            return (JObject)FairStochasticBranchRollback(new JObject
            {
                ["schema"] = FairBranchRollbackRequestSchema,
                ["simulation_id"] = record.SimulationId,
                ["session_id"] = owned.Session.SessionId,
                ["session_creation_token"] = owned.SessionToken,
                ["request_id"] = request.RequestId,
                ["request_creation_token"] = request.RequestToken,
                ["runtime_identity_sha256"] =
                    owned.Session.RuntimeIdentitySha256,
                ["runtime_binding_epoch"] = owned.Session.RuntimeBindingEpoch
            });
        }

        private void FairQualificationExerciseProductionCommitAndRelease(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            FairQualificationProductionSession owned,
            int cycle)
        {
            var legal = FairQualificationLegalActions(record, root, maximum: 1);
            if (legal.Count == 0)
                throw new InvalidOperationException(
                    "qualification commit exercise requires a legal root action");
            var request = FairQualificationCallProductionBranch(
                record,
                owned,
                continuationId: null,
                actions: legal,
                coordinate: "commit." + cycle.ToString(
                    CultureInfo.InvariantCulture));
            var continuationIds = FairQualificationProductionContinuations(
                    request.Response)
                .Where(value => value != null)
                .ToArray();
            if (continuationIds.Length == 0)
                throw new InvalidOperationException(
                    "qualification commit exercise requires a nonterminal continuation");
            FairQualificationCallProductionContinuationObserve(
                record, owned, continuationIds[0]);
            FairQualificationCallProductionContinuationLegalActions(
                record, owned, continuationIds[0]);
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
                    ["runtime_binding_epoch"] = owned.Session.RuntimeBindingEpoch,
                    ["continuation_ids"] = new JArray(continuationIds)
                });
            var released = release();
            var releaseRetry = release();
            if (!released["released"].Value<bool>() ||
                released["released_count"].Value<int>() != continuationIds.Length ||
                !releaseRetry["released"].Value<bool>() ||
                releaseRetry["already_absent_count"].Value<int>() !=
                continuationIds.Length)
                throw new InvalidOperationException(
                    "qualification production continuation release was not idempotent");

            Func<JObject> commit = () =>
                (JObject)FairStochasticBranchCommit(new JObject
                {
                    ["schema"] = FairBranchCommitRequestSchema,
                    ["simulation_id"] = record.SimulationId,
                    ["session_id"] = owned.Session.SessionId,
                    ["session_creation_token"] = owned.SessionToken,
                    ["request_id"] = request.RequestId,
                    ["request_creation_token"] = request.RequestToken,
                    ["runtime_identity_sha256"] =
                        owned.Session.RuntimeIdentitySha256,
                    ["runtime_binding_epoch"] = owned.Session.RuntimeBindingEpoch
                });
            var committed = commit();
            var commitRetry = commit();
            if (!committed["committed"].Value<bool>() ||
                !commitRetry["committed"].Value<bool>() ||
                !commitRetry["already_absent"].Value<bool>())
                throw new InvalidOperationException(
                    "qualification production request commit was not idempotent");
        }

        private void FairQualificationReleaseProductionSession(
            IsolatedSimulationRecord record,
            FairQualificationProductionSession owned)
        {
            var requestId = FairNewIdentifier("");
            Func<JObject> release = () =>
                (JObject)FairStochasticSessionRelease(new JObject
                {
                    ["schema"] = FairSessionReleaseRequestSchema,
                    ["simulation_id"] = record.SimulationId,
                    ["session_id"] = owned.Session.SessionId,
                    ["session_creation_token"] = owned.SessionToken,
                    ["request_id"] = requestId,
                    ["runtime_identity_sha256"] =
                        owned.Session.RuntimeIdentitySha256,
                    ["runtime_binding_epoch"] = owned.Session.RuntimeBindingEpoch
                });
            var released = release();
            var retry = release();
            if (!released["released"].Value<bool>() ||
                released["already_absent"].Value<bool>() ||
                !retry["released"].Value<bool>() ||
                !retry["already_absent"].Value<bool>())
                throw new InvalidOperationException(
                    "qualification production session release was not idempotent");
        }

        private static void FairQualificationForceReleaseProductionSession(
            FairQualificationProductionSession owned)
        {
            if (owned?.Lifecycle == null || owned.Session == null) return;
            if (!owned.Lifecycle.Sessions.TryGetValue(
                    owned.Session.SessionId, out var active)) return;
            FairReleaseSessionResources(owned.Lifecycle, active);
            owned.Lifecycle.Sessions.Remove(active.SessionId);
        }

        private FairQualificationTreeMetrics FairQualificationRunTreeCycle(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] rootLineageKey,
            string mode,
            int cycle,
            FairQualificationPlanRecord plan,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            var queue = new Queue<FairQualificationTreeNode>();
            var rootNode = new FairQualificationTreeNode
            {
                State = tracker.Track(FairClonePrivateCheckpoint(
                    root, "fair-qualification-tree")),
                LineageKey = (byte[])rootLineageKey.Clone(),
                Depth = 0,
                Terminal = false
            };
            queue.Enqueue(rootNode);
            var metrics = new FairQualificationTreeMetrics
            {
                VisitedNodes = 1,
                MaxDepth = 0,
                BranchingReached = 0
            };
            var coordinate = 0;
            try
            {
                while (queue.Count != 0 &&
                       metrics.VisitedNodes < plan.TreeMaxNodes)
                {
                    var node = queue.Dequeue();
                    try
                    {
                        if (node.Terminal || node.Depth >= plan.TreeDepth)
                            continue;
                        var legal = FairQualificationLegalActions(
                            record, node.State, plan.TreeBranching);
                        metrics.BranchingReached = Math.Max(
                            metrics.BranchingReached, legal.Count);
                        foreach (var action in legal)
                        {
                            if (metrics.VisitedNodes >= plan.TreeMaxNodes) break;
                            FairQualificationSample sample = null;
                            try
                            {
                                sample = FairQualificationRunSample(
                                    record,
                                    node.State,
                                    node.LineageKey,
                                    action,
                                    FairQualificationModeSampleSet(
                                        "tree." + cycle.ToString(
                                            CultureInfo.InvariantCulture),
                                        mode,
                                        coordinate),
                                    0,
                                    tracker,
                                    transaction);
                                coordinate++;
                                var depth = checked(node.Depth + 1);
                                metrics.VisitedNodes++;
                                metrics.MaxDepth = Math.Max(
                                    metrics.MaxDepth, depth);
                                if (!sample.Terminal)
                                {
                                    queue.Enqueue(new FairQualificationTreeNode
                                    {
                                        State = sample.State,
                                        LineageKey = sample.ChildLineageKey,
                                        Depth = depth,
                                        Terminal = false
                                    });
                                    sample.State = null;
                                    sample.ChildLineageKey = null;
                                }
                            }
                            finally
                            {
                                FairQualificationReleaseSample(sample, tracker);
                            }
                        }
                    }
                    finally
                    {
                        FairQualificationReleaseTreeNode(node, tracker);
                    }
                }
                return metrics;
            }
            finally
            {
                while (queue.Count != 0)
                    FairQualificationReleaseTreeNode(queue.Dequeue(), tracker);
            }
        }

        private static void FairQualificationReleaseTreeNode(
            FairQualificationTreeNode node,
            FairQualificationResourceTracker tracker)
        {
            if (node == null) return;
            if (node.State != null)
            {
                tracker.Release(node.State);
                node.State = null;
            }
            FairStochasticPrf.Wipe(node.LineageKey);
            node.LineageKey = null;
        }

        private bool FairQualificationExerciseLostAckRetry(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] rootKey,
            string mode,
            int coordinate,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            var legal = FairQualificationLegalActions(record, root, maximum: 1);
            if (legal.Count == 0) return false;
            FairQualificationSample first = null;
            FairQualificationSample retry = null;
            try
            {
                var sampleSet = FairQualificationModeSampleSet(
                    "lost-ack", mode, coordinate);
                first = FairQualificationRunSample(
                    record, root, rootKey, legal[0], sampleSet, 0,
                    tracker, transaction);
                // The first aggregate is intentionally not adopted or published.
                // Retrying the same semantic coordinate must reproduce both public
                // output and the complete successor before both are discarded.
                retry = FairQualificationRunSample(
                    record, root, rootKey, legal[0], sampleSet, 0,
                    tracker, transaction);
                return string.Equals(
                           FairQualificationTransitionSha256(first.Transition),
                           FairQualificationTransitionSha256(retry.Transition),
                           StringComparison.Ordinal) &&
                       string.Equals(
                           CompleteEngineStateHash(first.State),
                           CompleteEngineStateHash(retry.State),
                           StringComparison.Ordinal);
            }
            finally
            {
                FairQualificationReleaseSample(first, tracker);
                FairQualificationReleaseSample(retry, tracker);
            }
        }

        private bool FairQualificationExerciseInjectedFault(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] rootKey,
            string mode,
            string fault,
            int coordinate,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            var legal = FairQualificationLegalActions(record, root, maximum: 1);
            if (legal.Count == 0) return false;
            var observed = false;
            try
            {
                FairQualificationSample unexpected = null;
                try
                {
                    unexpected = FairQualificationRunSample(
                        record,
                        root,
                        rootKey,
                        legal[0],
                        FairQualificationModeSampleSet(
                            "fault." + fault, mode, coordinate),
                        0,
                        tracker,
                        transaction,
                        injectedFault: fault);
                }
                finally
                {
                    FairQualificationReleaseSample(unexpected, tracker);
                }
            }
            catch (FairQualificationInjectedFault injected)
            {
                observed = string.Equals(
                    injected.Fault, fault, StringComparison.Ordinal);
            }
            catch (ArgumentException)
                when (string.Equals(
                    fault,
                    "malformed_response_rollback",
                    StringComparison.Ordinal))
            {
                observed = true;
            }
            return observed;
        }

        private void FairQualificationCollectLiveSafety(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            JObject action,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            foreach (var mode in FairQualificationModes())
            {
                var before = FairCaptureQualificationLiveCheckpoint();
                FairQualificationSample sample = null;
                try
                {
                    sample = FairQualificationRunSample(
                        record,
                        root,
                        FairQualificationModeKey(
                            mode, controllerRootKey, sealedRootKey),
                        action,
                        FairQualificationModeSampleSet(
                            "live-safety", mode, 0),
                        0,
                        tracker,
                        transaction);
                }
                finally
                {
                    var suppressed = sample?.SuppressedMessages ?? 0;
                    FairQualificationReleaseSample(sample, tracker);
                    var after = FairCaptureQualificationLiveCheckpoint();
                    FairRequireQualificationLiveUnchanged(
                        before, after, "qualification live safety " + mode);
                    rows.Add(new JObject
                    {
                        ["case_id"] = "live-safety-" + mode,
                        ["sampling_mode"] = mode,
                        ["before_complete_state_sha256"] =
                            before.CompleteStateSha256,
                        ["after_complete_state_sha256"] =
                            after.CompleteStateSha256,
                        ["before_unity_rng_sha256"] =
                            before.UnityRngSha256,
                        ["after_unity_rng_sha256"] =
                            after.UnityRngSha256,
                        ["before_render_state_sha256"] =
                            before.RenderStateSha256,
                        ["after_render_state_sha256"] =
                            after.RenderStateSha256,
                        ["shared_dispatch_messages"] = suppressed
                    });
                }
            }
        }

        private void FairQualificationCollectAtomicity(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            JObject action,
            FairQualificationPlanRecord plan,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            if (FairLifecycleFor(record.SimulationId, create: false) != null)
                throw new InvalidOperationException(
                    "qualification atomicity sandbox requires an unused fair lifecycle");
            FairLifecycleFor(record.SimulationId, create: true);
            try
            {
                foreach (var mode in FairQualificationModes())
                {
                    var key = FairQualificationModeKey(
                        mode, controllerRootKey, sealedRootKey);
                    for (var index = 0;
                         index < plan.FailureInjections.Length;
                         index++)
                    {
                        var fault = plan.FailureInjections[index];
                        SnapshotRecord beforeState = null;
                        SnapshotRecord afterState = null;
                        FairQualificationProductionSession owned = null;
                        var retainedPublications = -1;
                        var orphanedResources = -1;
                        try
                        {
                            RestoreSimulationSnapshotCore(record, root);
                            UnityEngine.Random.state = root.UnityRandomState;
                            beforeState = CaptureSimulationCheckpoint(
                                record, root.UnityRandomState);
                            var beforeResources =
                                FairCaptureQualificationResources(record, tracker);
                            var productionBefore =
                                FairQualificationProductionLifecycleMetrics(
                                    FairLifecycleFor(
                                        record.SimulationId, create: false));
                            owned = FairQualificationCreateProductionSession(
                                record, root, key, mode);
                            var observed = FairQualificationExerciseProductionFault(
                                record, owned, action, fault, index);
                            retainedPublications = checked(
                                owned.Session.RequestLedger.Count +
                                owned.Session.Continuations.Count);
                            orphanedResources = checked(
                                retainedPublications +
                                (owned.Session.Inflight ? 1 : 0));
                            if (!observed)
                                throw new InvalidOperationException(
                                    "qualification production fault was not observed: " +
                                    fault);
                            FairQualificationReleaseProductionSession(record, owned);

                            RestoreSimulationSnapshotCore(record, root);
                            UnityEngine.Random.state = root.UnityRandomState;
                            afterState = CaptureSimulationCheckpoint(
                                record, root.UnityRandomState);
                            var afterResources =
                                FairCaptureQualificationResources(record, tracker);
                            var productionAfter =
                                FairQualificationProductionLifecycleMetrics(
                                    FairLifecycleFor(
                                        record.SimulationId, create: false));
                            FairQualificationRequireNoActiveProductionResources(
                                productionAfter,
                                "qualification production atomicity fault");
                            rows.Add(new JObject
                            {
                                ["case_id"] = "atomicity-" + mode + "-" + fault,
                                ["sampling_mode"] = mode,
                                ["fault"] = fault,
                                ["before_state_sha256"] =
                                    CompleteEngineStateHash(beforeState),
                                ["after_state_sha256"] =
                                    CompleteEngineStateHash(afterState),
                                ["resources_before"] = beforeResources,
                                ["resources_after"] = afterResources,
                                ["published_results"] = retainedPublications,
                                ["orphaned_resources"] = orphanedResources,
                                ["production_lifecycle_before"] = productionBefore,
                                ["production_lifecycle_after"] = productionAfter
                            });
                        }
                        finally
                        {
                            FairQualificationForceReleaseProductionSession(owned);
                            FairReleasePrivateCheckpoint(beforeState);
                            FairReleasePrivateCheckpoint(afterState);
                        }
                    }
                }
            }
            finally
            {
                ReleaseFairStochasticSimulationResources(record.SimulationId);
            }
        }

        private bool FairQualificationExerciseProductionFault(
            IsolatedSimulationRecord record,
            FairQualificationProductionSession owned,
            JObject action,
            string fault,
            int coordinate)
        {
            FairQualificationProductionRequest request = null;
            if (string.Equals(fault, "lost_ack_retry", StringComparison.Ordinal))
            {
                request = FairQualificationCallProductionBranch(
                    record,
                    owned,
                    continuationId: null,
                    actions: new[] { action },
                    coordinate: "atomic-lost-ack." + coordinate.ToString(
                        CultureInfo.InvariantCulture));
                var replay = FairQualificationCallProductionBranch(
                    record,
                    owned,
                    continuationId: null,
                    actions: new[] { action },
                    coordinate: "atomic-lost-ack." + coordinate.ToString(
                        CultureInfo.InvariantCulture),
                    requestId: request.RequestId,
                    requestToken: request.RequestToken,
                    sampleSetId: request.SampleSetId);
                var reproduced = JToken.DeepEquals(
                    request.Response, replay.Response);
                var rollback = FairQualificationCallProductionRollback(
                    record, owned, request);
                var rollbackRetry = FairQualificationCallProductionRollback(
                    record, owned, request);
                return reproduced &&
                       rollback["rolled_back"].Value<bool>() &&
                       rollbackRetry["already_absent"].Value<bool>();
            }
            if (string.Equals(
                    fault,
                    "malformed_response_rollback",
                    StringComparison.Ordinal))
            {
                request = FairQualificationCallProductionBranch(
                    record,
                    owned,
                    continuationId: null,
                    actions: new[] { action },
                    coordinate: "atomic-malformed." + coordinate.ToString(
                        CultureInfo.InvariantCulture));
                var malformed = (JObject)request.Response.DeepClone();
                malformed.Remove("schema");
                var rejected = false;
                try
                {
                    FairRuntimeRequireExactFields(
                        malformed,
                        "qualification malformed atomic response",
                        "schema");
                }
                catch (ArgumentException)
                {
                    rejected = true;
                }
                var rollback = FairQualificationCallProductionRollback(
                    record, owned, request);
                var rollbackRetry = FairQualificationCallProductionRollback(
                    record, owned, request);
                return rejected && rollback["rolled_back"].Value<bool>() &&
                       rollbackRetry["already_absent"].Value<bool>();
            }

            owned.Session.QualificationInjectedFault = fault;
            try
            {
                request = FairQualificationCallProductionBranch(
                    record,
                    owned,
                    continuationId: null,
                    actions: new[] { action },
                    coordinate: "atomic-fault." + coordinate.ToString(
                        CultureInfo.InvariantCulture));
            }
            catch (FairQualificationInjectedFault injected)
            {
                return string.Equals(
                    injected.Fault, fault, StringComparison.Ordinal);
            }
            finally
            {
                owned.Session.QualificationInjectedFault = null;
                if (request != null)
                    FairQualificationCallProductionRollback(
                        record, owned, request);
            }
            return false;
        }

        private void FairQualificationCollectPolicyArtifacts(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            IReadOnlyList<JObject> actions,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            foreach (var mode in FairQualificationModes())
            {
                RestoreSimulationSnapshotCore(record, root);
                UnityEngine.Random.state = root.UnityRandomState;
                var observation = FairPositiveProjectObservation(
                    ObserveInternal(record.Battle));
                var legal = FairPositiveProjectLegalActions(
                    BuildActionSetPayload(record.Battle));
                FairQualificationAddPolicyArtifact(
                    rows, mode, "agent_observation", observation);
                FairQualificationAddPolicyArtifact(
                    rows, mode, "legal_action_set", legal);

                var key = FairQualificationModeKey(
                    mode, controllerRootKey, sealedRootKey);
                FairQualificationSample transitionSample = null;
                try
                {
                    transitionSample = FairQualificationRunSample(
                        record,
                        root,
                        key,
                        actions[0],
                        FairQualificationModeSampleSet(
                            "policy-transition", mode, 0),
                        0,
                        tracker,
                        transaction);
                    FairQualificationAddPolicyArtifact(
                        rows,
                        mode,
                        "sanitized_transition",
                        (JObject)transitionSample.Transition.DeepClone());
                }
                finally
                {
                    FairQualificationReleaseSample(transitionSample, tracker);
                }

                var branches = new JArray();
                for (var actionIndex = 0;
                     actionIndex < actions.Count;
                     actionIndex++)
                {
                    FairQualificationSample sample = null;
                    try
                    {
                        sample = FairQualificationRunSample(
                            record,
                            root,
                            key,
                            actions[actionIndex],
                            FairQualificationModeSampleSet(
                                "policy-branch", mode, actionIndex),
                            0,
                            tracker,
                            transaction);
                        branches.Add(new JObject
                        {
                            ["action"] = actions[actionIndex].DeepClone(),
                            ["outcomes"] = new JArray(
                                sample.Transition.DeepClone())
                        });
                    }
                    finally
                    {
                        FairQualificationReleaseSample(sample, tracker);
                    }
                }
                FairQualificationAddPolicyArtifact(
                    rows,
                    mode,
                    "fair_branch_result",
                    new JObject
                    {
                        ["schema"] = FairStochasticBranchSchema,
                        ["sampling_mode"] = mode,
                        ["mechanism"] = FairMechanism,
                        ["branches"] = branches
                    });
            }
        }

        private static void FairQualificationAddPolicyArtifact(
            JArray rows,
            string mode,
            string kind,
            JObject payload)
        {
            var owned = (JObject)payload.DeepClone();
            rows.Add(new JObject
            {
                ["case_id"] = "policy-" + mode + "-" + kind.Replace('_', '-'),
                ["sampling_mode"] = mode,
                ["kind"] = kind,
                ["payload"] = owned,
                ["payload_sha256"] = Sha256(FairCanonicalJson(owned))
            });
        }

        private void FairQualificationCollectSemanticIdentityPairs(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            IReadOnlyList<JObject> actions,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            if (actions == null || actions.Count == 0)
                throw new InvalidOperationException(
                    "semantic identity qualification requires an action");

            RestoreSimulationSnapshotCore(record, root);
            UnityEngine.Random.state = root.UnityRandomState;
            var sourceObservation = FairPositiveProjectObservation(
                ObserveInternal(record.Battle));
            var sourceIndex = new FairPolicySemanticReferenceIndex();
            sourceIndex.RegisterObservation(
                sourceObservation,
                "semantic_identity.source_observation");
            using (var sourceProof = CaptureSimulationCheckpoint(
                       record, root.UnityRandomState))
            {
                RequireExactEngineStateEquality(
                    root,
                    sourceProof,
                    "Semantic identity source projection changed its root state.");
            }

            foreach (var mode in FairQualificationModes())
            {
                FairQualificationSemanticRoot left = null;
                FairQualificationSemanticRoot right = null;
                try
                {
                    left = FairQualificationCreateIndependentSemanticRoot(
                        record, root, tracker, mode + ".left");
                    right = FairQualificationCreateIndependentSemanticRoot(
                        record, root, tracker, mode + ".right");
                    if (string.Equals(
                            left.RegistryContributionSha256,
                            right.RegistryContributionSha256,
                            StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(
                            "independently created opaque identity roots collided");
                    }

                    var leftAction = left.ReferenceIndex.RebindObjectFrom(
                        sourceIndex,
                        actions[0],
                        "semantic_identity.left.action");
                    var rightAction = right.ReferenceIndex.RebindObjectFrom(
                        sourceIndex,
                        actions[0],
                        "semantic_identity.right.action");
                    FairQualificationRequireLegalReboundAction(
                        left.LegalActions, leftAction, "semantic_identity.left");
                    FairQualificationRequireLegalReboundAction(
                        right.LegalActions, rightAction, "semantic_identity.right");

                    var key = FairQualificationModeKey(
                        mode, controllerRootKey, sealedRootKey);
                    var leftTransitions = FairQualificationCaptureSemanticTransition(
                        record,
                        left,
                        key,
                        leftAction,
                        mode,
                        "left",
                        tracker,
                        transaction);
                    var rightTransitions = FairQualificationCaptureSemanticTransition(
                        record,
                        right,
                        key,
                        rightAction,
                        mode,
                        "right",
                        tracker,
                        transaction);

                    var leftRawBundle = FairQualificationSemanticRawBundle(
                        left, leftTransitions);
                    var rightRawBundle = FairQualificationSemanticRawBundle(
                        right, rightTransitions);
                    var leftRawBundleSha256 = Sha256(
                        FairCanonicalJson(leftRawBundle));
                    var rightRawBundleSha256 = Sha256(
                        FairCanonicalJson(rightRawBundle));
                    var leftReferenceSetSha256 =
                        left.ReferenceIndex.ReferenceSetSha256();
                    var rightReferenceSetSha256 =
                        right.ReferenceIndex.ReferenceSetSha256();

                    var leftNormalizedObservationSha256 = Sha256(
                        FairCanonicalJson(left.ReferenceIndex.NormalizeObject(
                            left.Observation,
                            "semantic_identity.left.observation")));
                    var rightNormalizedObservationSha256 = Sha256(
                        FairCanonicalJson(right.ReferenceIndex.NormalizeObject(
                            right.Observation,
                            "semantic_identity.right.observation")));
                    var leftNormalizedLegalActionsSha256 = Sha256(
                        FairCanonicalJson(left.ReferenceIndex.NormalizeObject(
                            left.LegalActions,
                            "semantic_identity.left.legal_actions")));
                    var rightNormalizedLegalActionsSha256 = Sha256(
                        FairCanonicalJson(right.ReferenceIndex.NormalizeObject(
                            right.LegalActions,
                            "semantic_identity.right.legal_actions")));
                    var leftNormalizedTransitionsSha256 = Sha256(
                        FairCanonicalJson(left.ReferenceIndex.NormalizeArray(
                            leftTransitions,
                            "semantic_identity.left.transitions")));
                    var rightNormalizedTransitionsSha256 = Sha256(
                        FairCanonicalJson(right.ReferenceIndex.NormalizeArray(
                            rightTransitions,
                            "semantic_identity.right.transitions")));

                    if (string.Equals(
                            leftRawBundleSha256,
                            rightRawBundleSha256,
                            StringComparison.Ordinal) ||
                        string.Equals(
                            leftReferenceSetSha256,
                            rightReferenceSetSha256,
                            StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(
                            "opaque identity randomization was not observed");
                    }
                    FairQualificationRequireEqualSemanticDigest(
                        leftNormalizedObservationSha256,
                        rightNormalizedObservationSha256,
                        "observation");
                    FairQualificationRequireEqualSemanticDigest(
                        leftNormalizedLegalActionsSha256,
                        rightNormalizedLegalActionsSha256,
                        "legal_actions");
                    FairQualificationRequireEqualSemanticDigest(
                        leftNormalizedTransitionsSha256,
                        rightNormalizedTransitionsSha256,
                        "transitions");

                    rows.Add(new JObject
                    {
                        ["case_id"] = "semantic-identity-" + mode,
                        ["sampling_mode"] = mode,
                        ["normalization_schema"] =
                            FairPolicySemanticNormalizationSchema,
                        ["independent_identity_roots"] = true,
                        ["left_raw_bundle_sha256"] = leftRawBundleSha256,
                        ["right_raw_bundle_sha256"] = rightRawBundleSha256,
                        ["left_opaque_reference_set_sha256"] =
                            leftReferenceSetSha256,
                        ["right_opaque_reference_set_sha256"] =
                            rightReferenceSetSha256,
                        ["left_normalized_observation_sha256"] =
                            leftNormalizedObservationSha256,
                        ["right_normalized_observation_sha256"] =
                            rightNormalizedObservationSha256,
                        ["left_normalized_legal_actions_sha256"] =
                            leftNormalizedLegalActionsSha256,
                        ["right_normalized_legal_actions_sha256"] =
                            rightNormalizedLegalActionsSha256,
                        ["left_normalized_transitions_sha256"] =
                            leftNormalizedTransitionsSha256,
                        ["right_normalized_transitions_sha256"] =
                            rightNormalizedTransitionsSha256
                    });
                }
                finally
                {
                    try
                    {
                        FairQualificationReleaseSemanticRoot(left, tracker);
                    }
                    finally
                    {
                        try
                        {
                            FairQualificationReleaseSemanticRoot(right, tracker);
                        }
                        finally
                        {
                            RestoreSimulationSnapshotCore(record, root);
                            UnityEngine.Random.state = root.UnityRandomState;
                        }
                    }
                }
            }
            if (rows.Count != 2)
                throw new InvalidOperationException(
                    "semantic identity qualification did not cover both modes");
        }

        private FairQualificationSemanticRoot
            FairQualificationCreateIndependentSemanticRoot(
                IsolatedSimulationRecord record,
                SnapshotRecord root,
                FairQualificationResourceTracker tracker,
                string coordinate)
        {
            OpaqueBattleIdentityRegistry independentRegistry = null;
            OpaqueBattleIdentityRegistry.Snapshot emptyRoot = null;
            SnapshotRecord captured = null;
            try
            {
                RestoreSimulationSnapshotCore(record, root);
                UnityEngine.Random.state = root.UnityRandomState;
                independentRegistry = new OpaqueBattleIdentityRegistry();
                emptyRoot = independentRegistry.CaptureSnapshot();
                record.Battle.RestoreOpaqueIdentityRegistry(emptyRoot);

                var observation = FairPositiveProjectObservation(
                    ObserveInternal(record.Battle));
                var legalActions = FairPositiveProjectLegalActions(
                    BuildActionSetPayload(record.Battle));
                var referenceIndex = new FairPolicySemanticReferenceIndex();
                referenceIndex.RegisterObservation(
                    observation,
                    "semantic_identity." + coordinate + ".observation");

                captured = tracker.Track(CaptureSimulationCheckpoint(
                    record, root.UnityRandomState));
                if (!string.Equals(
                        captured.StateHash,
                        root.StateHash,
                        StringComparison.Ordinal) ||
                    !string.Equals(
                        UnityRandomStateFingerprint(captured.UnityRandomState),
                        UnityRandomStateFingerprint(root.UnityRandomState),
                        StringComparison.Ordinal) ||
                    !string.Equals(
                        BacteriaRuntimeFingerprint(
                            captured.SimulationBacteriaRuntime),
                        BacteriaRuntimeFingerprint(root.SimulationBacteriaRuntime),
                        StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "semantic identity rekey changed authoritative battle semantics");
                }
                var originalContribution = OpaqueIdentitySnapshotContribution(
                    root.OpaqueIdentityRegistrySnapshot);
                var rekeyedContribution = OpaqueIdentitySnapshotContribution(
                    captured.OpaqueIdentityRegistrySnapshot);
                if (string.Equals(
                        originalContribution,
                        rekeyedContribution,
                        StringComparison.Ordinal) ||
                    string.Equals(
                        CompleteEngineStateHash(root),
                        CompleteEngineStateHash(captured),
                        StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "semantic identity rekey did not create an independent root");
                }

                var result = new FairQualificationSemanticRoot
                {
                    State = captured,
                    Observation = observation,
                    LegalActions = legalActions,
                    ReferenceIndex = referenceIndex,
                    RegistryContributionSha256 = rekeyedContribution
                };
                captured = null;
                return result;
            }
            finally
            {
                if (captured != null) tracker.Release(captured);
                emptyRoot?.Dispose();
                independentRegistry?.Dispose();
            }
        }

        private JArray FairQualificationCaptureSemanticTransition(
            IsolatedSimulationRecord record,
            FairQualificationSemanticRoot semanticRoot,
            byte[] modeKey,
            JObject action,
            string mode,
            string side,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            FairQualificationSample sample = null;
            try
            {
                // Both sides intentionally use the exact same semantic sample
                // coordinate.  The PRF action coordinate is independently rebuilt
                // from each root's public occurrence aliases by the shared
                // production path.
                sample = FairQualificationRunSample(
                    record,
                    semanticRoot.State,
                    modeKey,
                    action,
                    FairQualificationModeSampleSet(
                        "semantic-identity", mode, 0),
                    0,
                    tracker,
                    transaction);
                var transition = (JObject)sample.Transition.DeepClone();
                semanticRoot.ReferenceIndex.RegisterObservation(
                    (JObject)transition["observation"],
                    "semantic_identity." + side + ".transition.observation");
                return new JArray(new JObject
                {
                    ["action"] = action.DeepClone(),
                    ["transition"] = transition
                });
            }
            finally
            {
                FairQualificationReleaseSample(sample, tracker);
            }
        }

        private static JObject FairQualificationSemanticRawBundle(
            FairQualificationSemanticRoot semanticRoot,
            JArray transitions)
        {
            return new JObject
            {
                ["schema"] = "soc-policy-semantic-raw-bundle/1",
                ["observation"] = semanticRoot.Observation.DeepClone(),
                ["legal_actions"] = semanticRoot.LegalActions.DeepClone(),
                ["transitions"] = transitions.DeepClone()
            };
        }

        private static void FairQualificationRequireLegalReboundAction(
            JObject legalActions,
            JObject action,
            string path)
        {
            if (legalActions?["complete"]?.Value<bool>() != true ||
                !(legalActions["actions"] is JArray values))
            {
                throw new InvalidOperationException(
                    path + " has no complete authoritative legal action set");
            }
            var expected = FairCanonicalJson(action);
            if (!values.OfType<JObject>().Any(candidate => string.Equals(
                    FairCanonicalJson(candidate),
                    expected,
                    StringComparison.Ordinal)))
            {
                throw new InvalidOperationException(
                    path + " semantic action is not validator-certified");
            }
        }

        private static void FairQualificationRequireEqualSemanticDigest(
            string left,
            string right,
            string artifact)
        {
            if (!string.Equals(left, right, StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "semantic opaque-identity invariance failed for " + artifact);
        }

        private static void FairQualificationReleaseSemanticRoot(
            FairQualificationSemanticRoot semanticRoot,
            FairQualificationResourceTracker tracker)
        {
            if (semanticRoot == null) return;
            if (semanticRoot.State != null)
            {
                tracker.Release(semanticRoot.State);
                semanticRoot.State = null;
            }
            semanticRoot.Observation = null;
            semanticRoot.LegalActions = null;
            semanticRoot.ReferenceIndex = null;
            semanticRoot.RegistryContributionSha256 = null;
        }

        private void FairQualificationCollectHiddenSourcePairs(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            JObject action,
            JArray rows,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            foreach (var mode in FairQualificationModes())
            {
                var key = FairQualificationModeKey(
                    mode, controllerRootKey, sealedRootKey);
                for (var pair = 0; pair < 2; pair++)
                {
                    SnapshotRecord left = null;
                    SnapshotRecord right = null;
                    FairQualificationSample leftSample = null;
                    FairQualificationSample rightSample = null;
                    try
                    {
                        left = FairQualificationHiddenSourceVariant(
                            root, 100003 + pair * 2, tracker);
                        right = FairQualificationHiddenSourceVariant(
                            root, 100004 + pair * 2, tracker);
                        var sampleSet = FairQualificationModeSampleSet(
                            "hidden-source", mode, pair);
                        leftSample = FairQualificationRunSample(
                            record, left, key, action, sampleSet, 0,
                            tracker, transaction);
                        rightSample = FairQualificationRunSample(
                            record, right, key, action, sampleSet, 0,
                            tracker, transaction);
                        var leftPublic = new JArray(
                            FairQualificationTransitionSha256(
                                leftSample.Transition));
                        var rightPublic = new JArray(
                            FairQualificationTransitionSha256(
                                rightSample.Transition));
                        rows.Add(new JObject
                        {
                            ["case_id"] = "hidden-source-" + mode + "-" +
                                pair.ToString("D2", CultureInfo.InvariantCulture),
                            ["sampling_mode"] = mode,
                            ["left_source_state_sha256"] =
                                CompleteEngineStateHash(left),
                            ["right_source_state_sha256"] =
                                CompleteEngineStateHash(right),
                            ["controller_coordinate_sha256"] = Sha256(FairFrame(
                                "schema", "fair-qualification-coordinate/1",
                                "mode", mode,
                                "action", Sha256(FairCanonicalJson(action)),
                                "sample-set", sampleSet,
                                "sample-index", "0")),
                            ["left_public_samples_sha256"] =
                                Sha256(FairCanonicalJson(leftPublic)),
                            ["right_public_samples_sha256"] =
                                Sha256(FairCanonicalJson(rightPublic))
                        });
                    }
                    finally
                    {
                        FairQualificationReleaseSample(leftSample, tracker);
                        FairQualificationReleaseSample(rightSample, tracker);
                        if (left != null) tracker.Release(left);
                        if (right != null) tracker.Release(right);
                    }
                }
            }
        }

        private static SnapshotRecord FairQualificationHiddenSourceVariant(
            SnapshotRecord root,
            int hiddenSeed,
            FairQualificationResourceTracker tracker)
        {
            var variant = FairClonePrivateCheckpoint(
                root, "fair-qualification-hidden-source");
            try
            {
                variant.Serialized = RewriteExactlyOneFairProbeInstanceSeed(
                    variant.Serialized, hiddenSeed);
                variant.StateHash = Sha256(variant.Serialized);
                variant.UnityRandomState =
                    InitializeIndependentFairProbeUnityState(hiddenSeed);
                variant.EngineStateHash = CompleteEngineStateHash(variant);
                var owned = variant;
                variant = null;
                return tracker.Track(owned);
            }
            catch
            {
                FairReleasePrivateCheckpoint(variant);
                throw;
            }
        }

        private void FairQualificationCollectRngCoverage(
            IsolatedSimulationRecord record,
            SnapshotRecord root,
            byte[] controllerRootKey,
            byte[] sealedRootKey,
            IReadOnlyList<JObject> actions,
            JObject measurements,
            FairQualificationResourceTracker tracker,
            SimulationTransactionContext transaction)
        {
            var totals = (JObject)measurements[
                "rng_executed_channel_totals"];
            var callsites = (JArray)measurements["rng_callsites"];
            foreach (var mode in FairQualificationModes())
            {
                FairStochasticRngControl.QualificationTraceSnapshot snapshot;
                using (var trace =
                       FairStochasticRngControl.BeginQualificationTrace(
                           "qualification.rng_coverage." + mode))
                {
                    trace.Reset();
                    var key = FairQualificationModeKey(
                        mode, controllerRootKey, sealedRootKey);
                    for (var actionIndex = 0;
                         actionIndex < actions.Count;
                         actionIndex++)
                    {
                        FairQualificationSample sample = null;
                        try
                        {
                            sample = FairQualificationRunSample(
                                record,
                                root,
                                key,
                                actions[actionIndex],
                                FairQualificationModeSampleSet(
                                    "rng-coverage", mode, actionIndex),
                                0,
                                tracker,
                                transaction);
                        }
                        finally
                        {
                            FairQualificationReleaseSample(sample, tracker);
                        }
                    }
                    snapshot = trace.Drain();
                }

                var modeTotals = new JObject();
                foreach (var channel in new[]
                         {
                             "unity_random",
                             "instance_random_seed",
                             "system_random",
                             "ambient_helper"
                         })
                {
                    if (!snapshot.ChannelTotals.TryGetValue(
                            channel, out var count))
                        throw new InvalidOperationException(
                            "qualification RNG trace omitted channel " + channel);
                    modeTotals[channel] = count;
                }
                totals[mode] = modeTotals;
                foreach (var row in snapshot.Rows)
                {
                    callsites.Add(new JObject
                    {
                        ["callsite_id"] = row.CallsiteId,
                        ["sampling_mode"] = mode,
                        ["channel"] = row.Channel,
                        ["executions"] = row.Executions,
                        ["sandboxed_executions"] =
                            row.SandboxedExecutions,
                        ["source_stream_executions"] =
                            row.SourceStreamExecutions,
                        ["manifest_sha256"] = row.ManifestSha256
                    });
                }
            }

            FairQualificationCollectHiddenSourcePairs(
                record,
                root,
                controllerRootKey,
                sealedRootKey,
                actions[0],
                (JArray)measurements["hidden_source_pairs"],
                tracker,
                transaction);
        }
    }
}
