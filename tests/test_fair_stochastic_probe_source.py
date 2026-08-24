from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT
    / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.FairStochastic.cs"
)


def _source() -> str:
    return SOURCE.read_text(encoding="utf-8")


def _method(source: str, start: str, end: str) -> str:
    begin = source.index(start)
    finish = source.index(end, begin)
    return source[begin:finish]


def test_probe_request_is_closed_owned_bounded_and_semantically_unique() -> None:
    source = _source()
    validator = _method(
        source,
        "private static FairProbeValidatedRequest ValidateFairProbeRequest",
        "private static JObject ValidateFairProbeAction",
    )

    assert '"soc-fair-stochastic-probe-request/1"' in source
    assert '"socrl-fair-probe-"' in source
    assert '"controller_reproducible"' in source
    assert '"independent_continuation_samples"' in source
    for field in (
        "schema",
        "simulation_id",
        "probe_id",
        "root_state_id",
        "sampling_mode",
        "mechanism",
        "controller_seed",
        "samples_per_action",
        "actions",
    ):
        assert f'"{field}"' in validator
    assert "RequireExactSdkIdentifier(" in validator
    assert "ResourceHandleDomain.Simulation" in validator
    assert "ResourceHandleDomain.EngineState" in validator
    assert "seedArray.Count != FairStochasticPrf.KeyBytes" in validator
    assert "token.Type != JTokenType.Integer" in validator
    assert "value < byte.MinValue || value > byte.MaxValue" in validator
    assert "FairProbeMaxActions = 32" in source
    assert "FairProbeMaxSamplesPerAction = 32" in source
    assert "FairProbeMaxOutcomes = 32" in source
    assert "FairStochasticPrf.CanonicalSemanticAction(owned)" in validator
    assert "duplicate semantic action" in validator


def test_probe_validates_the_closed_concrete_action_surface() -> None:
    source = _source()
    actions = _method(
        source,
        "private static JObject ValidateFairProbeAction",
        "private static void ValidateFairProbePoint",
    )

    for action_type in (
        "move",
        "attack",
        "wait",
        "end_turn",
        "cast_spell",
        "use_troop_ability",
    ):
        assert f'case "{action_type}"' in actions
    assert "FairProbeRequireExactObjectFields(" in actions
    assert "FairProbeRequireAllowedObjectFields(" in actions
    assert "ReadFairProbeInt32(" in actions
    assert "ValidateFairProbePoint(" in actions
    assert "ValidateFairProbeOptionalDisplayIdentifier(" in actions
    assert 'default:\n                    throw new ArgumentException(path + ".type is unsupported")' in actions


def test_secret_derivation_is_action_sample_only_and_every_buffer_is_wiped() -> None:
    source = _source()
    derive = _method(
        source,
        "private static SnapshotRecord DeriveFairProbeRoot",
        "private static int FairProbeInt32FromBigEndian",
    )
    endpoint = _method(
        source,
        "private object FairStochasticProbe(JObject parameters)",
        "private object ExecuteFairProbe(",
    )

    assert (
        "FairStochasticPrf.DeriveSample(\n"
        "                           rootKey,\n"
        "                           stochasticActionCoordinate,\n"
        "                           FairProbeSampleSetId,\n"
        "                           sampleIndex)"
        in derive
    )
    prf_call = derive[
        derive.index("FairStochasticPrf.DeriveSample(") :
        derive.index(")", derive.index("FairStochasticPrf.DeriveSample(")) + 1
    ]
    for forbidden in (
        "rootState",
        "SimulationId",
        "EngineStateHash",
        "StateHash",
        "DateTime",
        "Guid",
        "UnityEngine.Random",
    ):
        assert forbidden not in prf_call
    for secret in ("nodeKey", "unityMaterial", "instanceMaterial"):
        assert f"FairStochasticPrf.Wipe({secret})" in derive
    assert "FairStochasticPrf.Wipe(rootKey)" in endpoint
    assert "FairStochasticPrf.Wipe(controllerSeed)" in endpoint
    assert "ScrubFairProbeTransportSeed(transportSeed)" in endpoint
    assert 'parameters?.Remove("controller_seed")' in endpoint
    assert "finally" in endpoint


def test_integer_conversion_and_sentinel_retry_are_explicit_and_fail_closed() -> None:
    source = _source()
    conversion = _method(
        source,
        "private static int FairProbeInt32FromBigEndian",
        "private static UnityEngine.Random.State InitializeIndependentFairProbeUnityState",
    )
    derive = _method(
        source,
        "private static SnapshotRecord DeriveFairProbeRoot",
        "private static int FairProbeInt32FromBigEndian",
    )

    assert "network (big-endian) byte order" in source
    for shift in ("<< 24", "<< 16", "<< 8"):
        assert shift in conversion
    assert "unchecked((int)bits)" in conversion
    assert "BitConverter" not in conversion
    assert "derivedInstanceSeed == 0 || derivedInstanceSeed == -1" in derive
    assert "FairProbeMaxSentinelRetries" in derive
    assert "FairStochasticPrf.DeriveSentinelRetry(" in derive
    assert "FairStochasticPrf.InstanceSeedDomain" in derive
    assert '"sentinel_manifest_incomplete"' in derive


def test_hidden_instance_seed_is_rewritten_once_before_deserialize_and_read_back() -> None:
    source = _source()
    rewrite = _method(
        source,
        "private static string RewriteExactlyOneFairProbeInstanceSeed",
        "private static int ReadExactlyOneFairProbeInstanceSeed",
    )
    sample = _method(
        source,
        "private JObject ExecuteOneFairProbeSample",
        "private static SnapshotRecord DeriveFairProbeRoot",
    )
    derive = _method(
        source,
        "private static SnapshotRecord DeriveFairProbeRoot",
        "private static int FairProbeInt32FromBigEndian",
    )

    assert "var clone = parsed.DeepClone();" in rewrite
    assert "DuplicatePropertyNameHandling.Error" in rewrite
    assert "matches.Length != 1" in rewrite
    assert "matches[0].Value.Type != JTokenType.Integer" in rewrite
    assert "matches[0].Value = new JValue(derivedInstanceSeed);" in rewrite
    assert '"InstanceRandomSeed"' in source
    assert '"_instanceRandomSeed"' in source
    assert "RewriteExactlyOneFairProbeInstanceSeed(" in derive
    assert derive.index("RewriteExactlyOneFairProbeInstanceSeed(") < derive.index(
        "new SnapshotRecord"
    )
    assert "RestoreSimulationSnapshotCore(record, derivedState);" in sample
    assert "record.Battle.InstanceRandomSeed != derivedInstanceSeed" in sample
    assert "ReadExactlyOneFairProbeInstanceSeed(record.Battle.Serialize())" in sample


def test_unity_rng_and_simulation_state_use_nested_atomic_isolation() -> None:
    source = _source()
    initialize = _method(
        source,
        "private static UnityEngine.Random.State InitializeIndependentFairProbeUnityState",
        "private static string RewriteExactlyOneFairProbeInstanceSeed",
    )
    execute = _method(
        source,
        "private object ExecuteFairProbe(",
        "private JArray BuildUnpublishedFairProbeBranches",
    )
    branches = _method(
        source,
        "private JArray BuildUnpublishedFairProbeBranches",
        "private JObject ExecuteOneFairProbeSample",
    )
    sample = _method(
        source,
        "private JObject ExecuteOneFairProbeSample",
        "private static SnapshotRecord DeriveFairProbeRoot",
    )

    assert "UnityEngine.Random.InitState(seed);" in initialize
    assert "return UnityEngine.Random.state;" in initialize
    assert "UnityEngine.Random.state = processRandom;" in initialize
    assert "finally" in initialize
    assert "SimulationTransactionMode.RestoreEntryAlways" in execute
    assert "CaptureLiveSourceIsolationCheckpoint" in execute
    assert "LiveSourceIsolationDifference" in execute
    assert "RunSimulationQueueIsolation(" in branches
    assert "transaction.AddSuppressedMessages" in branches
    assert "SettleSimulationAfterAction(record);" in sample
    assert "using (CaptureSimulationCheckpoint(" in sample
    assert "UnityEngine.Random.state))" in sample
    assert "PoisonSimulationBackend(" in execute
    assert "MarkSimulationFaulted(" in execute


def test_probe_returns_only_sanitized_unpublished_outcomes() -> None:
    source = _source()
    sanitize = _method(
        source,
        "private static JObject SanitizeFairProbeTransition",
        "private static void RejectFairProbeHiddenObservationKeys",
    )
    response = _method(
        source,
        "private static JObject FairProbeResponse",
        "private static FairProbeRuntimeFailure FindFairProbeRuntimeFailure",
    )

    assert "BuildSanitizedPolicyTransition(" in sanitize
    assert "JObject expectedAction" in sanitize
    assert 'result["accepted"]?.Value<bool>() != true' in sanitize
    assert 'result["stale_action"]?.Value<bool>() != false' in sanitize
    for forbidden in (
        "state_hash_before",
        "state_hash_after",
        "EngineStateHash",
        "UnityRandomState",
        "instance_random_seed",
    ):
        assert forbidden not in sanitize
    assert '["qualification_only"] = true' in response
    assert '["competitive_usable"] = false' in response
    assert '["real_game_qualified"] = false' in response
    assert '["sentinel_manifest_complete"] = sentinelManifestComplete' in response
    assert "probability" not in response
    assert "exception.Message" not in source
    assert "ex.Message" not in source


def test_execution_complete_is_deliberately_not_sentinel_or_runtime_qualified() -> None:
    source = _source()
    execute = _method(
        source,
        "private object ExecuteFairProbe(",
        "private JArray BuildUnpublishedFairProbeBranches",
    )

    successful_response = execute[execute.rindex("return FairProbeResponse(") :]
    assert "complete: true" in successful_response
    assert "failureCode: null" in successful_response
    assert "sentinelManifestComplete: false" in successful_response
    assert "cannot qualify the runtime" in execute
    assert "not empirical outcome-independence evidence" in execute


def test_incomplete_manifest_and_runtime_failures_publish_zero_branches() -> None:
    source = _source()
    endpoint = _method(
        source,
        "private object FairStochasticProbe(JObject parameters)",
        "private object ExecuteFairProbe(",
    )
    failure = _method(
        source,
        "private static JObject FairProbeFailureResponse",
        "private static JObject FairProbeResponse",
    )

    assert "FairStochasticRngManifest.ScanLoadedSocGameAssemblies()" in endpoint
    assert "if (!manifest.ScanComplete)" in endpoint
    assert '"rng_source_unverified"' in endpoint
    assert "branches: new JArray()" in failure
    assert "sentinelManifestComplete: false" in failure
    assert '"soc-fair-stochastic-probe/1"' in source
    assert "FairProbeUnavailableManifestSha256" in source
    assert '["branches"] = branches' in source
    assert "new SnapshotRecord" in source
    assert "_snapshots.Add" not in source
    assert "_snapshots[" not in source
