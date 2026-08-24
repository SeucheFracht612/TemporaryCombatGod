using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using Newtonsoft.Json.Linq;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string FairQualificationRunRequestSchema =
            "soc-fair-stochastic-qualification-run-request/2";
        private const string FairQualificationPlanSchema =
            "soc-fair-stochastic-qualification-plan/1";
        private const string FairQualificationRunIdPrefix =
            "socrl-fair-qualification-";
        private const string FairQualificationWorkBudgetProfile =
            "soc-fair-stochastic-qualification-work-budget/1";
        private const long FairQualificationMaxSampleExecutions = 50000L;
        private const long FairQualificationMaxSettlePassExecutions = 5000000L;
        private const long FairQualificationMaxStabilityCaptures = 50000L;
        private const long FairQualificationMaxMeasurementRows = 100000L;
        private const long FairQualificationMaxRngTraceRowsAcrossModes = 8192L;

        private static readonly string[] FairQualificationFaults =
        {
            "action_execution",
            "lost_ack_retry",
            "malformed_response_rollback",
            "response_publication",
            "sanitization",
            "serialization",
            "settling"
        };

        /// <summary>
        /// Validate, bind and execute the unpublished qualification-only
        /// transaction.  The implementation publishes raw measurements only; it
        /// cannot create production sessions/continuations, pass bits, evidence or
        /// registry entries.
        /// </summary>
        private object FairStochasticQualificationRun(JObject parameters)
        {
            var transportSeed = parameters?["controller_seed"] as JArray;
            byte[] controllerSeed = null;
            try
            {
                FairRequireWireBounds(
                    parameters,
                    "fair stochastic qualification run",
                    4 * 1024 * 1024);
                RequireOnlyFields(
                    parameters,
                    "battle.sim.fair_stochastic_qualification_run",
                    "schema",
                    "qualification_run_id",
                    "fixture_id",
                    "latent_visibility_inventory_sha256",
                    "simulation_id",
                    "root_state_id",
                    "preflight",
                    "mechanism",
                    "controller_seed",
                    "actions",
                    "plan");
                FairRuntimeRequireExactString(
                    parameters["schema"],
                    FairQualificationRunRequestSchema,
                    "fair stochastic qualification run schema");
                var qualificationRunId = FairRuntimeRequireCallerOwnedId(
                    parameters["qualification_run_id"],
                    FairQualificationRunIdPrefix,
                    32,
                    "fair stochastic qualification_run_id");
                var fixtureId = FairRequireIdentifier(
                    parameters["fixture_id"],
                    "fair stochastic qualification fixture_id");
                var latentVisibilityInventorySha256 =
                    FairRuntimeRequireSha256(
                        parameters["latent_visibility_inventory_sha256"],
                        "fair stochastic qualification " +
                        "latent_visibility_inventory_sha256");
                var record = RequireSimulation(parameters);
                var rootStateId = RequireHandleIdentifier(
                    parameters,
                    "root_state_id",
                    "battle.sim.fair_stochastic_qualification_run");
                RequireExactSdkIdentifier(
                    rootStateId,
                    ResourceHandleDomain.EngineState,
                    "fair stochastic qualification root_state_id");
                var root = RequireOwnedEngineStateSnapshot(
                    record,
                    rootStateId,
                    "battle.sim.fair_stochastic_qualification_run");
                RequireCompleteSnapshotIntegrity(
                    root, "fair stochastic qualification root");

                var binding = ComputeFairRuntimeBinding(
                    record, forceFullByteRebind: true);
                FairValidatePreflightReference(
                    parameters["preflight"],
                    CompleteEngineStateHash(root),
                    binding);
                FairRuntimeRequireExactString(
                    parameters["mechanism"],
                    FairMechanism,
                    "fair stochastic qualification mechanism");
                controllerSeed = FairReadControllerSeed(
                    parameters["controller_seed"],
                    "controller_reproducible");
                var actions = FairValidateBranchActions(parameters["actions"]);
                if (actions.Count < 2)
                    throw new ArgumentException(
                        "fair stochastic qualification requires at least two actions");
                FairValidateQualificationPlan(parameters["plan"], actions);

                return FairExecuteStochasticQualificationCore(
                    qualificationRunId,
                    fixtureId,
                    latentVisibilityInventorySha256,
                    record,
                    root,
                    binding,
                    (JObject)parameters["preflight"].DeepClone(),
                    controllerSeed,
                    actions,
                    (JObject)parameters["plan"].DeepClone());
            }
            finally
            {
                FairStochasticPrf.Wipe(controllerSeed);
                FairScrubTransportSeed(transportSeed);
                parameters?.Remove("controller_seed");
                parameters?.Remove("root_state_id");
            }
        }

        private static void FairValidateQualificationPlan(
            JToken token,
            IReadOnlyCollection<JObject> actions)
        {
            if (!(token is JObject plan))
                throw new ArgumentException(
                    "fair stochastic qualification plan must be an object");
            FairRuntimeRequireExactFields(
                plan,
                "fair stochastic qualification plan",
                "schema",
                "sampling_modes",
                "samples_per_action",
                "trajectory_depth",
                "trajectory_repeats",
                "tree_depth",
                "tree_branching",
                "tree_max_nodes",
                "lifecycle_cycles",
                "frame_checks",
                "settle_pass_limit",
                "distribution_specs",
                "failure_injections");
            FairRuntimeRequireExactString(
                plan["schema"],
                FairQualificationPlanSchema,
                "fair stochastic qualification plan schema");
            if (!(plan["sampling_modes"] is JArray modes) || modes.Count != 2)
                throw new ArgumentException(
                    "fair stochastic qualification must exercise both modes");
            FairRuntimeRequireExactString(
                modes[0], "controller_reproducible", "qualification sampling_modes[0]");
            FairRuntimeRequireExactString(
                modes[1], "sealed_competitive", "qualification sampling_modes[1]");

            FairRequireQualificationInteger(
                plan["samples_per_action"], 1, FairMaxSamplesPerAction,
                "qualification samples_per_action");
            FairRequireQualificationInteger(
                plan["trajectory_depth"], 1, FairMaxContinuationDepth,
                "qualification trajectory_depth");
            FairRequireQualificationInteger(
                plan["trajectory_repeats"], 1, 1024,
                "qualification trajectory_repeats");
            var treeDepth = FairRequireQualificationInteger(
                plan["tree_depth"], 1, FairMaxContinuationDepth,
                "qualification tree_depth");
            FairRequireQualificationInteger(
                plan["tree_branching"], 1, FairMaxActionsPerBranch,
                "qualification tree_branching");
            var maxNodes = FairRequireQualificationInteger(
                plan["tree_max_nodes"], 1, 100000,
                "qualification tree_max_nodes");
            if (maxNodes < checked(treeDepth + 1))
                throw new ArgumentException(
                    "qualification tree_max_nodes cannot cover tree_depth");
            FairRequireQualificationInteger(
                plan["lifecycle_cycles"], 1, 100000,
                "qualification lifecycle_cycles");
            FairRequireQualificationInteger(
                plan["frame_checks"], 1, 100000,
                "qualification frame_checks");
            FairRequireQualificationInteger(
                plan["settle_pass_limit"], 1, 100000,
                "qualification settle_pass_limit");
            FairValidateQualificationDistributionSpecs(
                plan["distribution_specs"],
                actions);
            FairValidateQualificationFaults(plan["failure_injections"]);
            FairValidateQualificationWorkBudget(plan, actions.Count);
        }

        private static void FairValidateQualificationWorkBudget(
            JObject plan,
            int actionCount)
        {
            if (plan == null) throw new ArgumentNullException(nameof(plan));
            if (actionCount < 2 || actionCount > FairMaxActionsPerBranch)
                throw new ArgumentOutOfRangeException(nameof(actionCount));
            try
            {
                var samplesPerAction = plan["samples_per_action"].Value<long>();
                var trajectoryDepth = plan["trajectory_depth"].Value<long>();
                var trajectoryRepeats = plan["trajectory_repeats"].Value<long>();
                var treeMaxNodes = plan["tree_max_nodes"].Value<long>();
                var lifecycleCycles = plan["lifecycle_cycles"].Value<long>();
                var frameChecks = plan["frame_checks"].Value<long>();
                var settlePassLimit = plan["settle_pass_limit"].Value<long>();
                var distributionSpecs = (JArray)plan["distribution_specs"];
                var distributionSamples = distributionSpecs.Aggregate(
                    0L,
                    (total, item) => checked(
                        total + item["minimum_samples"].Value<long>()));
                var faults = ((JArray)plan["failure_injections"])
                    .Select(item => item.Value<string>())
                    .ToArray();
                var lostAckExtra = faults.Contains(
                    "lost_ack_retry", StringComparer.Ordinal) ? 1L : 0L;
                var actions = (long)actionCount;

                // This is an upper bound over every actual qualification-only
                // sample call. Tree work assumes every permitted node expands;
                // terminal states may make the realized count smaller.
                var sampleExecutions = checked(
                    2L * actions +                                      // RNG trace
                    8L +                                                // hidden-source pairs
                    6L * (actions - 1L) * samplesPerAction +            // sibling sets
                    2L * trajectoryRepeats * trajectoryDepth +         // replay trajectories
                    2L +                                                // mode contract
                    distributionSamples +
                    4L * trajectoryRepeats * trajectoryDepth +         // continuations
                    2L +                                                // post-action quiescence
                    2L * lifecycleCycles * (treeMaxNodes + 2L) +       // tree + rollback/retry
                    2L +                                                // live safety
                    2L * (faults.LongLength + lostAckExtra) +          // atomicity
                    2L * (actions + 1L) +                              // policy artifacts
                    4L);                                               // semantic identity pairs
                var settlePassExecutions = checked(
                    sampleExecutions * settlePassLimit);
                var stabilityCaptures = checked(
                    4L * trajectoryRepeats * trajectoryDepth +
                    4L * frameChecks);
                var measurementRows = checked(
                    FairQualificationMaxRngTraceRowsAcrossModes +
                    4L +
                    2L * (actions - 1L) * samplesPerAction +
                    trajectoryRepeats +
                    3L +
                    distributionSpecs.Count +
                    2L * trajectoryRepeats * trajectoryDepth +
                    4L +
                    2L +
                    2L +
                    2L * faults.LongLength +
                    8L);

                FairRequireQualificationWorkWithinLimit(
                    "sample_executions",
                    sampleExecutions,
                    FairQualificationMaxSampleExecutions);
                FairRequireQualificationWorkWithinLimit(
                    "settle_pass_executions",
                    settlePassExecutions,
                    FairQualificationMaxSettlePassExecutions);
                FairRequireQualificationWorkWithinLimit(
                    "stability_captures",
                    stabilityCaptures,
                    FairQualificationMaxStabilityCaptures);
                FairRequireQualificationWorkWithinLimit(
                    "measurement_rows",
                    measurementRows,
                    FairQualificationMaxMeasurementRows);
            }
            catch (OverflowException ex)
            {
                throw new ArgumentException(
                    FairQualificationWorkBudgetProfile +
                    " arithmetic overflowed; plan rejected",
                    ex);
            }
        }

        private static void FairRequireQualificationWorkWithinLimit(
            string counter,
            long value,
            long limit)
        {
            if (value < 0L || value > limit)
                throw new ArgumentOutOfRangeException(
                    "plan",
                    FairQualificationWorkBudgetProfile + " " + counter +
                    " estimate " + value.ToString(CultureInfo.InvariantCulture) +
                    " exceeds " + limit.ToString(CultureInfo.InvariantCulture));
        }

        private static void FairValidateQualificationDistributionSpecs(
            JToken token,
            IReadOnlyCollection<JObject> actions)
        {
            if (!(token is JArray specs) || specs.Count > 4096)
                throw new ArgumentException(
                    "qualification distribution_specs must be a bounded array");
            if (actions == null || actions.Count < 2)
                throw new ArgumentException(
                    "qualification distribution specs require bound actions");
            var actionDigests = new HashSet<string>(
                actions.Select(action => Sha256(FairCanonicalJson(action))),
                StringComparer.Ordinal);
            var priorKey = string.Empty;
            for (var index = 0; index < specs.Count; index++)
            {
                if (!(specs[index] is JObject spec))
                    throw new ArgumentException(
                        "qualification distribution spec must be an object");
                var path = "qualification distribution_specs[" +
                           index.ToString(CultureInfo.InvariantCulture) + "]";
                FairRuntimeRequireExactFields(
                    spec,
                    path,
                    "case_id",
                    "sampling_mode",
                    "action_sha256",
                    "outcome_projection",
                    "bin_labels",
                    "sanitized_transition_sha256_bins",
                    "expected_probability_ppm",
                    "minimum_samples",
                    "maximum_total_variation_ppm");
                var caseId = FairRequireIdentifier(spec["case_id"], path + ".case_id");
                var mode = FairRuntimeRequireSamplingMode(
                    spec["sampling_mode"], path + ".sampling_mode");
                var actionSha256 = FairRuntimeRequireSha256(
                    spec["action_sha256"], path + ".action_sha256");
                if (!actionDigests.Contains(actionSha256))
                    throw new ArgumentException(
                        "qualification distribution action_sha256 is not bound " +
                        "to a submitted action");
                FairRuntimeRequireExactString(
                    spec["outcome_projection"],
                    "canonical_sanitized_transition_sha256",
                    path + ".outcome_projection");
                var key = caseId + "|" + mode;
                if (string.CompareOrdinal(priorKey, key) >= 0)
                    throw new ArgumentException(
                        "qualification distribution specs must be unique and sorted");
                priorKey = key;
                if (!(spec["bin_labels"] is JArray labels) || labels.Count < 2 ||
                    !(spec["sanitized_transition_sha256_bins"] is JArray transitionBins) ||
                    !(spec["expected_probability_ppm"] is JArray probabilities) ||
                    labels.Count != transitionBins.Count ||
                    labels.Count != probabilities.Count || labels.Count > 4096)
                    throw new ArgumentException(
                        "qualification distribution vectors are invalid");
                var uniqueLabels = new HashSet<string>(StringComparer.Ordinal);
                var uniqueTransitionDigests = new HashSet<string>(StringComparer.Ordinal);
                long total = 0;
                for (var item = 0; item < labels.Count; item++)
                {
                    if (labels[item].Type != JTokenType.String ||
                        string.IsNullOrWhiteSpace(labels[item].Value<string>()) ||
                        !uniqueLabels.Add(labels[item].Value<string>()))
                        throw new ArgumentException(
                            "qualification distribution labels must be unique text");
                    if (item == labels.Count - 1)
                    {
                        if (!string.Equals(
                                labels[item].Value<string>(),
                                "unmatched",
                                StringComparison.Ordinal) ||
                            transitionBins[item].Type != JTokenType.Null)
                            throw new ArgumentException(
                                "qualification distribution requires a final null unmatched bin");
                    }
                    else
                    {
                        var transitionDigest = FairRuntimeRequireSha256(
                            transitionBins[item],
                            path + ".sanitized_transition_sha256_bins[" +
                            item.ToString(CultureInfo.InvariantCulture) + "]");
                        if (!uniqueTransitionDigests.Add(transitionDigest))
                            throw new ArgumentException(
                                "qualification transition digests must be unique");
                    }
                    total = checked(total + FairRequireQualificationInteger(
                        probabilities[item],
                        0,
                        1000000,
                        path + ".expected_probability_ppm[" + item + "]"));
                }
                if (total != 1000000L)
                    throw new ArgumentException(
                        "qualification distribution probabilities must sum to 1000000");
                FairRequireQualificationInteger(
                    spec["minimum_samples"], 100, 10000000,
                    path + ".minimum_samples");
                FairRequireQualificationInteger(
                    spec["maximum_total_variation_ppm"], 0, 1000000,
                    path + ".maximum_total_variation_ppm");
            }
        }

        private static void FairValidateQualificationFaults(JToken token)
        {
            if (!(token is JArray faults) ||
                faults.Count > FairQualificationFaults.Length)
                throw new ArgumentException(
                    "qualification failure_injections must be a bounded array");
            var values = faults.Select((value, index) =>
            {
                if (value.Type != JTokenType.String ||
                    string.IsNullOrWhiteSpace(value.Value<string>()))
                    throw new ArgumentException(
                        "qualification failure injection must be text");
                return value.Value<string>();
            }).ToArray();
            if (!values.SequenceEqual(
                    values.Distinct(StringComparer.Ordinal)
                        .OrderBy(value => value, StringComparer.Ordinal),
                    StringComparer.Ordinal) ||
                values.Any(value => !FairQualificationFaults.Contains(
                    value, StringComparer.Ordinal)))
                throw new ArgumentException(
                    "qualification failure injections are unsupported or noncanonical");
        }

        private static int FairRequireQualificationInteger(
            JToken token,
            int minimum,
            int maximum,
            string path)
        {
            var value = FairRequireInt32(token, path);
            if (value < minimum || value > maximum)
                throw new ArgumentOutOfRangeException(path);
            return value;
        }
    }
}
