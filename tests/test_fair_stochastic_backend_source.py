from __future__ import annotations

import re
from pathlib import Path

from soc_rl.observation import AGENT_OBSERVATION_SCHEMA, OBSERVATION_SCHEMA
from soc_rl.stochastic import FairStochasticRuntimeIdentity
from soc_rl.stochastic_qualification_runner import (
    MAX_QUALIFICATION_MEASUREMENT_ROWS,
    MAX_QUALIFICATION_RNG_TRACE_ROWS_ACROSS_MODES,
    MAX_QUALIFICATION_SAMPLE_EXECUTIONS,
    MAX_QUALIFICATION_SETTLE_PASS_EXECUTIONS,
    MAX_QUALIFICATION_STABILITY_CAPTURES,
    QUALIFICATION_WORK_BUDGET_PROFILE,
)


ROOT = Path(__file__).resolve().parents[1]
GAME = ROOT / "bridge/SocRlBridge/Game"
ADAPTER = GAME / "ReflectionSocGameAdapter.cs"
UNBOUND = GAME / "UnboundGameAdapter.cs"
BACKEND = GAME / "ReflectionSocGameAdapter.FairStochasticBackend.cs"
POLICY = GAME / "ReflectionSocGameAdapter.FairStochasticPolicy.cs"
RUNTIME = GAME / "ReflectionSocGameAdapter.FairStochasticRuntime.cs"
CACHE = GAME / "ReflectionSocGameAdapter.FairStochasticRuntimeCache.cs"
INVENTORY = GAME / "ReflectionSocGameAdapter.FairStochasticRuntimeInventory.cs"
RNG_CONTROL = GAME / "FairStochasticRngControl.cs"
QUALIFICATION = (
    GAME / "ReflectionSocGameAdapter.FairStochasticQualificationRun.cs"
)
QUALIFICATION_CORE = (
    GAME / "ReflectionSocGameAdapter.FairStochasticQualificationCore.cs"
)
SEMANTIC_NORMALIZATION = (
    GAME / "ReflectionSocGameAdapter.PolicySemanticNormalization.cs"
)
PLUGIN = ROOT / "bridge/SocRlBridge/BridgePlugin.cs"
SECRET_TOMBSTONES = GAME / "BoundedSecretOwnerTombstoneCache.cs"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(source: str, start: str, end: str) -> str:
    begin = source.index(start)
    finish = source.index(end, begin)
    return source[begin:finish]


def _reflection_capability_branches(source: str) -> tuple[str, str]:
    method = _section(
        source,
        "public object Capabilities()",
        "public object HandleBattleRequest(",
    )
    live_marker = """            return new
            {
                schema = CapabilitySchema,
                adapter_profile = ReflectionLiveCapabilityProfile,"""
    live_begin = method.index(live_marker)
    return method[:live_begin], method[live_begin:]


def _assert_single_bool(source: str, field: str, expected: bool) -> None:
    values = re.findall(
        rf"^\s*{re.escape(field)}\s*=\s*(true|false),",
        source,
        flags=re.MULTILINE,
    )
    assert values == [str(expected).lower()], (
        f"expected exactly one {field}={str(expected).lower()} assignment in "
        f"the selected capability branch, got {values!r}"
    )


def test_productive_rpcs_are_routed_but_public_claims_remain_false() -> None:
    adapter = _read(ADAPTER)
    unbound = _read(UNBOUND)
    reflection_no_battle, reflection_live = _reflection_capability_branches(adapter)
    for suffix in (
        "runtime_preflight",
        "session_open",
        "session_release",
        "branch",
        "branch_commit",
        "branch_rollback",
        "continuation_observe",
        "continuation_legal_actions",
        "continuation_release",
        "metrics",
        "runtime_cache_metrics",
        "qualification_run",
    ):
        assert f'case "battle.sim.fair_stochastic_{suffix}"' in adapter

    implemented_fields = (
        "runtime_preflight",
        "session_open",
        "session_release",
        "branch",
        "branch_commit",
        "branch_rollback",
        "continuations",
        "metrics",
        "runtime_cache_metrics",
        "probe",
        "qualification_run",
    )
    productive_fields = (
        "runtime_preflight",
        "session_open",
        "branch",
        "continuations",
        "qualification_run",
    )

    _assert_single_bool(reflection_no_battle, "game_bound", False)
    _assert_single_bool(reflection_live, "game_bound", True)
    for branch in (reflection_no_battle, reflection_live):
        for field in implemented_fields:
            _assert_single_bool(
                branch,
                f"battle_sim_fair_stochastic_{field}_implemented",
                True,
            )
        for field in productive_fields:
            _assert_single_bool(
                branch,
                f"battle_sim_fair_stochastic_{field}",
                False,
            )
        _assert_single_bool(branch, "fair_stochastic_probe_qualified", False)
        _assert_single_bool(branch, "competitive_search_ready", False)
        _assert_single_bool(branch, "search_ready", False)

    # Probe is qualification-only callability, not productive/search readiness.
    _assert_single_bool(
        reflection_no_battle, "battle_sim_fair_stochastic_probe", False
    )
    _assert_single_bool(reflection_live, "battle_sim_fair_stochastic_probe", True)

    _assert_single_bool(unbound, "game_bound", False)
    for field in implemented_fields:
        _assert_single_bool(
            unbound,
            f"battle_sim_fair_stochastic_{field}_implemented",
            False,
        )
    for field in productive_fields:
        _assert_single_bool(
            unbound,
            f"battle_sim_fair_stochastic_{field}",
            False,
        )
    _assert_single_bool(unbound, "battle_sim_fair_stochastic_probe", False)
    _assert_single_bool(unbound, "fair_stochastic_probe_qualified", False)
    _assert_single_bool(unbound, "competitive_search_ready", False)

    assert (
        'fair_stochastic_qualification_run_status = '
        '"qualification_only_raw_measurements_implemented_runtime_evidence_required"'
        in reflection_live
    )
    assert "qualification_only_raw_measurements" not in reflection_no_battle
    assert "qualification_only_raw_measurements" not in unbound


def test_runtime_identity_matches_the_closed_python_contract() -> None:
    runtime = _read(RUNTIME)
    compute = _section(
        runtime,
        "private FairRuntimeBinding ComputeFairRuntimeBinding(",
        "private bool FairOperatorAllows(",
    )
    for field in FairStochasticRuntimeIdentity.__dataclass_fields__:
        assert f'["{field}"]' in compute
    assert f'["observation_schema"] = "{AGENT_OBSERVATION_SCHEMA}"' in compute
    assert f"source-wire:{OBSERVATION_SCHEMA}" in compute
    assert "QualificationReady" not in compute
    assert '["qualification_claimed"] = false' in runtime
    assert '["recheck_policy"] = "every_session_rpc"' in runtime


def test_runtime_identity_binds_complete_engine_state_settling_contract() -> None:
    runtime = _read(RUNTIME)
    compute = _section(
        runtime,
        "private FairRuntimeBinding ComputeFairRuntimeBinding(",
        "private bool FairOperatorAllows(",
    )

    assert '"combatgod-isolated-reactive-settling/2"' in runtime
    assert (
        '"complete-engine-state:serializer-json+unity-rng+bacteria-runtime"'
        in compute
    )
    assert '"unity-rng-stable-during-fingerprint"' in compute
    assert '"two-consecutive-clean-identical-engine-states"' in compute


def test_operator_allowlist_is_empty_by_default_private_and_epoch_only() -> None:
    plugin = _read(PLUGIN)
    runtime = _read(RUNTIME)
    compute = _section(
        runtime,
        "private FairRuntimeBinding ComputeFairRuntimeBinding(",
        "private bool FairOperatorAllows(",
    )
    runtime_object = compute[: compute.index("var runtimeDigest")]
    epoch = compute[compute.index("var epochDigest") :]

    assert '"OperatorAuthorizationAllowlistJson"' in plugin
    assert 'string.Empty' in plugin
    assert "document, entries, evidence digests" in plugin
    assert "FairRuntimeRequireExactFields(" in runtime
    assert "DuplicatePropertyNameHandling.Error" in runtime
    assert "FairRequireClosedJsonDocument(document)" in runtime
    assert "reader.TokenType == JsonToken.Comment" in runtime
    assert "FairOperatorAllowlistMaxUtf8Bytes" in runtime
    assert "duplicate triple" in runtime
    assert "FairOperatorAllows(" in _read(BACKEND)
    assert "allowlist-private-digest" not in runtime_object
    assert "allowlist-generation" not in runtime_object
    assert "allowlist-private-digest" in epoch
    assert "allowlist-generation" in epoch


def test_rng_inventory_is_execution_rooted_and_selected_dynamic_code_fails_closed() -> None:
    inventory = _read(INVENTORY)
    select = _section(
        inventory,
        "private static FairRngAssemblyInventory FairBuildRngAssemblyInventory(",
        "private static bool FairAddRegisteredBepInExPluginAssemblies(",
    )
    assert "AppDomain.CurrentDomain.GetAssemblies()" in select
    assert "FairStochasticRngManifest.IsLoadedSocGameAssembly(assembly)" in select
    assert "!assembly.IsDynamic" in select
    assert "selected.Add(assembly)" in select
    assert "assembly == null || assembly.IsDynamic" in inventory
    assert "patchMethod.Module.Assembly.IsDynamic" in inventory
    assert "FairCloseRngAssemblyDependencies(selected, loaded)" in select
    assert "if (!loadedByName.TryGetValue(name, out var matches))" in inventory
    assert '"Transpilers"' in inventory
    # An unrelated transpiler is identity-bound but is not a global negative
    # proof. Relevant foreign patches are rejected by the scoped controller.
    assert "count != 0" not in inventory


def test_structural_rng_gate_requires_the_build_bound_scoped_controller() -> None:
    cache = _read(CACHE)
    runtime = _read(RUNTIME)
    compute = _section(
        runtime,
        "private FairRuntimeBinding ComputeFairRuntimeBinding(",
        "private bool FairOperatorAllows(",
    )

    assert "manifest.ScanComplete" in cache
    assert "FairStochasticRngControl.EnsureInstalled(manifest)" in cache
    assert "control.Complete" in cache
    assert "rngControlComplete &&" in compute
    assert "FairBattleRngReachabilityControlImplemented" not in runtime
    assert '"battle-reachability-control"' in compute
    assert '"scoped-callsite-and-instance-guard"' in compute
    assert '"battle_rng_reachability_control_incomplete"' in compute
    assert "QualificationReady" not in compute


def test_scoped_rng_controller_reseeds_system_random_and_rejects_uncontrolled_paths() -> None:
    control = _read(RNG_CONTROL)
    backend = _read(BACKEND)
    sample = _section(
        backend,
        "private FairSampleExecution FairExecuteOneSample(",
        "private static void FairReleaseSampleExecution(",
    )

    assert "FairStochasticRngControl.EnterSample(childLineageKey)" in sample
    assert sample.index("EnterSample(childLineageKey)") < sample.index(
        "RestoreSimulationSnapshotCore(record, derived)"
    )
    assert sample.index("CaptureSimulationCheckpoint(") < sample.rindex("}")
    assert "ref int __0" in control
    assert "__0 = scope.NextSystemRandomSeed()" in control
    assert "CopySystemRandomState(template, __instance)" in control
    assert "ConditionalWeakTable<System.Random, SystemRandomMarker>" in control
    assert "was not constructed from this node's PRF stream" in control
    assert 'case "unity_engine_random"' in control
    assert 'case "system_random"' in control
    assert "IsUnityRandomMutation(callsite.CalleeMethod)" in control
    assert "unity-state-mutation-outside-controller-rejected" in control
    assert "derived-system-random-provenance-unavailable" in control
    assert "system-random-factory-or-unknown-member-rejected" in control
    assert "InstallDerivedSystemRandomRejections(" in control
    assert "derived_system_random_generic_uninstrumentable" in control
    assert 'case "unity_mathematics_random"' in control
    assert 'case "ambient_entropy"' in control
    assert "RejectedCallsiteCallerPrefix" in control
    assert "foreach (var hazard in manifest.Hazards)" in control
    assert '"unresolved-indirect-call-caller"' in control
    assert '"indirect-rng-reference-rejected"' in control
    assert "manifest.ManagedCalls" in control
    assert "AuditRegisteredPlugins(manifest, issues)" in control
    assert "registered_plugin_module_not_scanned" in control
    assert "uncontrolled_registered_plugin" not in control
    assert "AuditRelevantHarmonyPatches(manifest, issues)" in control
    assert '"dev.socrl.bridge.simulation-lifecycle"' in control
    assert "patchMethod.Module.Assembly" in control
    assert "owner.StartsWith" not in control
    assert "Concurrent fair stochastic RNG samples are forbidden" in control
    assert "RejectCrossThreadSampleExecution(" in control
    assert "outside the exclusive RNG owner scope" in control


def test_rng_qualification_trace_is_bounded_resettable_and_execution_only() -> None:
    control = _read(RNG_CONTROL)
    backend = _read(BACKEND)
    sample = _section(
        backend,
        "private FairSampleExecution FairExecuteOneSample(",
        "private static void FairReleaseSampleExecution(",
    )

    assert "BeginQualificationTrace(" in control
    assert "internal void Reset()" in control
    assert "internal QualificationTraceSnapshot Drain()" in control
    assert "QualificationTraceMaxRows = 4096" in control
    assert "QualificationTraceMaxExecutions = 1000000" in control
    assert '"controller.unity_random_state_sandbox"' in control
    assert '"controller.instance_random_seed_rewrite"' in control
    assert 'if (!cursorChanged) return;' in control
    assert '"unity_random"' in control
    assert '"instance_random_seed"' in control
    assert '"system_random"' in control
    assert '"ambient_helper"' in control
    assert "SourceStreamExecutions" in control
    assert "ResolveExecutingManifestCallsite(" in control
    assert "frame.GetILOffset()" in control
    assert "callsite.CallsiteId" in control

    readback = sample.index("fair stochastic derived RNG seed failed exact readback")
    instance_row = sample.index("RecordInstanceRandomSeedRewrite()")
    step = sample.index("var stepResult = Step(")
    capture = sample.index("CaptureSimulationCheckpoint(")
    unity_row = sample.index("RecordUnityRandomSandboxExecution(")
    assert readback < instance_row < step < capture < unity_row
    assert "!UnityEngine.Random.state.Equals(derived.UnityRandomState)" in sample


def test_rng_control_and_effective_harmony_order_are_runtime_identity_bound() -> None:
    runtime = _read(RUNTIME)
    compute = _section(
        runtime,
        "private FairRuntimeBinding ComputeFairRuntimeBinding(",
        "private bool FairOperatorAllows(",
    )
    patch_identity = _section(
        runtime,
        "private static string FairPatchIdentity(",
        "private static string FairHarmonyOrderingConstraint(",
    )

    assert '"runtime-control", rngControlSha256' in compute
    assert '"system-random", FairStochasticPrf.SystemRandomDomain' in compute
    assert '"harmony-topology/2"' in runtime
    for value in ("priority", "index", '"|before:"', '"|after:"'):
        assert value in patch_identity
    assert "position.ToString(CultureInfo.InvariantCulture)" in runtime
    for mutable_runtime_root in ('"core"', '"plugins"', '"patchers"', '"config"'):
        assert mutable_runtime_root in runtime
    assert 'Path.Combine(gameRoot, "doorstop_config.ini")' in runtime


def test_runtime_lease_full_binds_at_preflight_open_then_rechecks_cheap_topology() -> None:
    cache = _read(CACHE)
    runtime = _read(RUNTIME)
    probe = _section(
        cache,
        "private FairRuntimeCacheProbe FairBuildRuntimeCacheProbe(",
        "private long FairRuntimeLeaseGeneration()",
    )
    recompute = _section(
        cache,
        "private FairRuntimeExpensiveBinding\n"
        "            FairRecomputeRuntimeExpensiveBinding(",
        "private FairRuntimeCacheProbe FairBuildRuntimeCacheProbe(",
    )
    stable_hash = _section(
        runtime,
        "private static string FairStableFileSha256(",
        "private static FairFileIdentity FairCaptureFileIdentity(",
    )

    for manifest in (
        "FairHashSingleFile(bridgePath)",
        "FairHashManifest(\n                FairGameFiles(gameRoot)",
        "FairHashManifest(\n                FairNativeRuntimeFiles(gameRoot)",
        "FairHashManifest(\n                FairContentAddonFiles(gameRoot)",
        "FairHashManifest(\n                FairModFiles(gameRoot)",
    ):
        assert manifest in recompute
        assert manifest not in probe
    assert "FairFileIdentityManifestKey(" in probe
    assert "FairBuildRngAssemblyInventory(gameRoot)" in probe
    assert "FairHarmonyTopologySha256" in probe
    assert "FairLoadedAssemblyTopologySha256" in probe
    assert "var first = FairSha256File" in stable_hash
    assert "var second = FairSha256File" in stable_hash
    assert "FairSameFileIdentity(before, middle)" in stable_hash
    assert "FairSameFileIdentity(middle, after)" in stable_hash
    preflight = _section(
        runtime,
        "private object FairStochasticRuntimePreflight(JObject parameters)",
        "private FairRuntimeBinding ComputeFairRuntimeBinding(",
    )
    opened = _section(
        _read(BACKEND),
        "private object FairStochasticSessionOpen(JObject parameters)",
        "private object FairStochasticSessionRelease(JObject parameters)",
    )
    assert "forceFullByteRebind: true" in preflight
    assert "forceFullByteRebind: true" in opened
    assert "runtime-lease-generation" in runtime
    assert "metadata_topology_rechecks" in cache
    assert "stable_double_hash_rebinds" in cache
    assert "_fairRuntimeCacheHits" in cache
    assert "_fairRuntimeCacheRecomputes" in cache


def test_session_and_request_capabilities_are_256_bit_fixed_work_and_scrubbed() -> None:
    backend = _read(BACKEND)
    tombstones = _read(SECRET_TOMBSTONES)
    capability = _section(
        backend,
        "private static byte[] FairRequireCapability(",
        "private static byte[] FairCloneSecret(",
    )

    assert "token, prefix, 64, path" in capability
    assert "new byte[32]" in capability
    assert "FixedTimeEquals" in tombstones
    assert "var maximum = Math.Max(left.Length, right.Length)" in tombstones
    assert "Volatile.Write" in tombstones
    for field in (
        'parameters?.Remove("session_creation_token")',
        'parameters?.Remove("request_creation_token")',
        'parameters?.Remove("sample_set_id")',
    ):
        assert field in backend
    assert "FairScrubTransportSeed(transportSeed)" in backend


def test_sample_prf_uses_private_sample_set_not_request_identity() -> None:
    backend = _read(BACKEND)
    derive = _section(
        backend,
        "private static SnapshotRecord FairDeriveSampleRoot(",
        "private static void FairResolveBranchSource(",
    )
    assert "parentLineageKey," in derive
    assert "stochasticActionCoordinate," in derive
    assert "sampleSetId," in derive
    assert "sampleIndex" in derive
    assert "requestId" not in derive
    assert 'FairSampleSetIdPrefix,\n                    64' in backend
    assert 'clone.Remove("request_creation_token")' in backend
    assert 'clone.Remove("session_creation_token")' in backend


def test_session_open_publication_owns_and_rolls_back_every_private_resource() -> None:
    backend = _read(BACKEND)
    opened = _section(
        backend,
        "private object FairStochasticSessionOpen(JObject parameters)",
        "private object FairStochasticSessionRelease(JObject parameters)",
    )

    assert "SnapshotRecord pendingRootCopy = null" in opened
    assert "FairSessionRecord pendingSession = null" in opened
    assert "pendingSession.RootLineageKey = rootKey" in opened
    assert "pendingSession.RootState = pendingRootCopy" in opened
    assert "pendingSession = null; // lifecycle owns it atomically" in opened
    assert "if (published) lifecycle.Sessions.Remove(sessionId)" in opened
    assert "lifecycle.ActiveCheckpointBytes = priorActiveBytes" in opened
    assert "HighWaterActiveSessions = priorHighWaterSessions" in opened
    assert "FairReleaseSessionResources(" in opened
    assert "FairReleasePrivateCheckpoint(abandonedRoot)" in opened


def test_productive_open_rejects_fixture_and_rechecks_real_game_runtime_at_exit() -> None:
    backend = _read(BACKEND)
    opened = _section(
        backend,
        "private object FairStochasticSessionOpen(JObject parameters)",
        "private object FairStochasticSessionRelease(JObject parameters)",
    )

    assert "if (record.RootProvenance !=" in opened
    assert "SimulationRootProvenance.LiveBattle" in opened
    assert '"backend_unqualified"' in opened
    assert 'binding.Runtime?["qualification_fixture"]' in opened
    assert 'binding.Runtime?["real_game"]' in opened
    assert "runtimeQualificationFixture.Value<bool>()" in opened
    assert "!runtimeRealGame.Value<bool>()" in opened
    publication = opened.index("lifecycle.Sessions.Add(sessionId, pendingSession)")
    exit_check = opened.rindex(
        "FairRequireCurrentRuntimeBinding(record, pendingSession)", 0, publication
    )
    assert exit_check < publication
    runtime = _read(RUNTIME)
    compute = _section(
        runtime,
        "private FairRuntimeBinding ComputeFairRuntimeBinding(",
        "private bool FairOperatorAllows(",
    )
    assert (
        "record.RootProvenance == SimulationRootProvenance.LiveBattle &&"
        in compute
    )
    current_binding = _section(
        backend,
        "private void FairRequireCurrentRuntimeBinding(",
        "private static void FairRequireSessionRequestBinding(",
    )
    assert "!current.ProductionBackendAvailable" in current_binding


def test_fixture_root_provenance_is_fail_closed_and_inherited_by_forks() -> None:
    """A fixed-seed fixture must never become a productive root via state fork."""

    adapter = _read(ADAPTER)
    backend = _read(BACKEND)
    runtime = _read(RUNTIME)

    provenance = _section(
        adapter,
        "private enum SimulationRootProvenance",
        "private sealed class IsolatedSimulationRecord",
    )
    assert "Unknown = 0" in provenance
    assert "LiveBattle = 1" in provenance
    assert "QualificationFixture = 2" in provenance

    fixture = _section(
        adapter,
        "private object CreateFixture(JObject parameters)",
        "private object FixtureCreateFailure(",
    )
    assert (
        "explicitRootProvenance:\n"
        "                        SimulationRootProvenance.QualificationFixture"
        in fixture
    )
    assert "record.QualificationFixture = true" not in fixture

    create = _section(
        adapter,
        "private object CreateIsolatedSimulation(\n"
        "            JObject parameters,",
        "private object DestroyIsolatedSimulation(JObject parameters)",
    )
    assert "SimulationRootProvenance.Unknown" in create
    assert "explicitSourceState.RootProvenance !=" in create
    assert "isolatedSource.RootProvenance" in create
    assert (
        "destinationRootProvenance = isolatedSource.RootProvenance" in create
    )
    assert "RootProvenance = destinationRootProvenance" in create

    owned_state = _section(
        adapter,
        "private SnapshotRecord RequireOwnedEngineStateSnapshot(",
        "private SnapshotRecord RequireOwnedSimulationLegacySnapshot(",
    )
    assert "record.RootProvenance == SimulationRootProvenance.Unknown" in owned_state
    assert "state.RootProvenance != record.RootProvenance" in owned_state
    checkpoint = _section(
        adapter,
        "private SnapshotRecord CaptureSimulationCheckpoint(",
        "private static LiveSourceIsolationCheckpoint",
    )
    assert "RootProvenance = record.RootProvenance" in checkpoint

    # Private sample/checkpoint copies must retain the same label. A default enum
    # value is Unknown, so a future missed copy remains unavailable rather than live.
    assert "RootProvenance = parentState.RootProvenance" in backend
    assert "RootProvenance = source.RootProvenance" in backend
    assert (
        "record.RootProvenance == SimulationRootProvenance.LiveBattle &&"
        in runtime
    )
    assert "[\"real_game\"] = record.RootProvenance ==" in runtime


def test_continuation_responses_recheck_runtime_and_live_source_by_fresh_resolution() -> None:
    backend = _read(BACKEND)
    continuation = _section(
        backend,
        "private object FairWithContinuation(",
        "private T FairRunWithLiveSourceProof<T>(",
    )
    live_proof = _section(
        backend,
        "private T FairRunWithLiveSourceProof<T>(",
        "private JArray FairBuildUnpublishedBranches(",
    )

    assert "FairRequireCurrentRuntimeBinding(record, session)" in continuation
    assert live_proof.count("CaptureCurrentLiveSourceIsolationCheckpoint()") == 2
    assert "CaptureLiveSourceIsolationCheckpoint(source)" not in live_proof


def test_branch_revalidates_runtime_live_source_and_topology_before_publication() -> None:
    backend = _read(BACKEND)
    branch = _section(
        backend,
        "private object FairStochasticBranch(JObject parameters)",
        "private object FairStochasticBranchCommit(JObject parameters)",
    )

    replay_return = branch.index("return JObject.Parse(")
    assert (
        branch.rindex("FairRequireCurrentRuntimeBinding(record, session)", 0, replay_return)
        < replay_return
    )
    assert branch.count("CaptureCurrentLiveSourceIsolationCheckpoint()") >= 3
    assert (
        'RequireCurrentSimulationDispatchQueue(\n'
        '                        record, null, "fair_stochastic_branch:entry")'
        in branch
    )
    publication = branch.index("session.Continuations.Add(")
    for gate in (
        "LiveSourceIsolationDifference(\n                        liveBefore, liveAtPublication)",
        "RequireSimulationTransactionExitTopology(\n                        record,\n                        branchDispatchBaseline,\n                        \"fair_stochastic_branch:publication\")",
        "FairRequireCurrentRuntimeBinding(record, session)",
    ):
        assert branch.rindex(gate, 0, publication) < publication


def test_branch_publication_restores_every_counter_and_highwater_on_fault() -> None:
    backend = _read(BACKEND)
    branch = _section(
        backend,
        "private object FairStochasticBranch(JObject parameters)",
        "private object FairStochasticBranchRollback(JObject parameters)",
    )
    for field in (
        "priorLedgerBytes",
        "priorSessionCheckpointBytes",
        "priorSimulationCheckpointBytes",
        "priorBranchRequests",
        "priorTotalSamples",
        "priorHighWaterSessions",
        "priorHighWaterContinuations",
        "priorHighWaterBytes",
        "priorHighWaterInflight",
    ):
        assert f"var {field}" in branch
    for restoration in (
        "session.RequestLedgerBytes = priorLedgerBytes",
        "session.ActiveCheckpointBytes = priorSessionCheckpointBytes",
        "lifecycle.TotalBranchRequests = priorBranchRequests",
        "lifecycle.TotalSamples = priorTotalSamples",
        "lifecycle.HighWaterInflightOperations = priorHighWaterInflight",
    ):
        assert restoration in branch
    assert "session.Continuations.Remove(continuationId)" in branch
    assert "session.RequestLedger.Remove(requestId)" in branch


def test_terminal_request_ack_compacts_without_a_4096_call_lifetime_limit() -> None:
    backend = _read(BACKEND)
    commit = _section(
        backend,
        "private object FairStochasticBranchCommit(JObject parameters)",
        "private object FairStochasticBranchRollback(JObject parameters)",
    )
    remove = _section(
        backend,
        "private static bool FairRemoveContinuation(",
        "private static JObject FairSessionOpenFailure(",
    )

    assert "ledger.ContinuationIds.Count != 0" in commit
    assert "FairCompactTerminalRequest(" in commit
    assert "TryAcknowledgeAbsent(" in commit
    assert "fair stochastic request is unavailable for commit" in commit
    assert "origin.ContinuationIds.Remove(continuationId)" in remove
    assert "origin.ContinuationIds.Count == 0" in remove
    assert "FairCompactTerminalRequest(" in remove
    assert "session.RequestLedger.Remove(ledger.RequestId)" in remove
    assert "FairMaxRequestLedgerBytesPerSession" in backend
    assert '["request_ledger_bytes"] = requestLedgerBytes' in backend
    assert '["compacted_terminal_request_count"]' in backend


def test_sample_owned_state_and_lineage_are_released_on_every_fault_boundary() -> None:
    backend = _read(BACKEND)
    build = _section(
        backend,
        "private JArray FairBuildUnpublishedBranches(",
        "private FairSampleExecution FairExecuteOneSample(",
    )
    execute = _section(
        backend,
        "private FairSampleExecution FairExecuteOneSample(",
        "private static void FairReleaseSampleExecution(",
    )
    release = _section(
        backend,
        "private static void FairReleaseSampleExecution(",
        "private static SnapshotRecord FairDeriveSampleRoot(",
    )
    derive = _section(
        backend,
        "private static SnapshotRecord FairDeriveSampleRoot(",
        "private static void FairResolveBranchSource(",
    )

    for owner in (
        "SnapshotRecord derived = null",
        "FairSampleExecution callbackOwnedExecution = null",
        "FairContinuationRecord pendingContinuation = null",
    ):
        assert owner in build
    assert "FairReleaseContinuationSecret(pendingContinuation)" in build
    assert "FairReleaseSampleExecution(callbackOwnedExecution)" in build
    assert "FairReleaseSampleExecution(execution)" in build
    assert "FairReleasePrivateCheckpoint(derived)" in build
    assert "FairReleasePrivateCheckpoint(successor)" in execute
    assert "FairStochasticPrf.Wipe(execution.ChildLineageKey)" in release
    assert "FairReleasePrivateCheckpoint(execution.Successor)" in release
    assert "SnapshotRecord derived = null" in derive
    assert "FairReleasePrivateCheckpoint(derived)" in derive


def test_checkpoint_limit_uses_versioned_conservative_retained_accounting() -> None:
    backend = _read(BACKEND)
    accounting = _section(
        backend,
        "private static long FairCheckpointBytes(SnapshotRecord state)",
        "private static void FairRequireCheckpointCapacity(",
    )

    assert '"conservative_retained_bytes_v2"' in backend
    assert "FairRetainedStringBytes(state.Serialized)" in accounting
    assert "value.Length * sizeof(char)" in accounting
    assert "FairRetainedBacteriaBytes" in accounting
    assert "modifierSets.Count * 16L" in accounting
    assert "instances.Count * 128L" in accounting
    assert "values.Length * 16L" in accounting
    assert "256L); // Unity RNG state/value-type allowance" in accounting
    assert "Encoding.UTF8.GetByteCount(state.Serialized)" not in accounting


def test_policy_boundary_is_positive_complete_and_transition_is_closed() -> None:
    policy = _read(POLICY)
    observation = _section(
        policy,
        "private static JObject FairPositiveProjectObservation(object value)",
        "private static JObject FairPositiveProjectLegalActions(object value)",
    )
    legal = _section(
        policy,
        "private static JObject FairPositiveProjectLegalActions(object value)",
        "private static JObject FairSanitizeProductionTransition(",
    )
    transition = _section(
        policy,
        "private static JObject FairSanitizeProductionTransition(",
        "private static JObject FairProjectBoard(JToken token)",
    )

    assert "FairRequireCompleteObservationProfile" in observation
    assert "new JObject" in observation
    assert '.Remove(' not in observation
    assert "if (!complete)" in legal
    assert '["actions"] = new JArray()' in legal
    assert '["spell_actions"] = new JArray()' in legal
    assert "ValidateFairProbeAction(" in legal
    assert "BuildSanitizedPolicyTransition" in transition
    assert 'result["accepted"]?.Value<bool>() != true' in transition
    assert 'result["stale_action"]?.Value<bool>() != false' in transition


def test_qualification_core_never_fabricates_measurements_or_handles() -> None:
    qualification = _read(QUALIFICATION)
    core = _read(QUALIFICATION_CORE)
    endpoint = _section(
        qualification,
        "private object FairStochasticQualificationRun(JObject parameters)",
        "private static void FairValidateQualificationPlan(",
    )
    report_builder = _section(
        core,
        "private JObject FairBuildQualificationCoreReport(",
        "private void FairAppendQualificationPhase(",
    )
    assert '"soc-fair-stochastic-qualification-run-request/2"' in qualification
    assert '"soc-fair-stochastic-qualification-core-report/4"' in core
    for binding_field in (
        '"fixture_id"',
        '"latent_visibility_inventory_sha256"',
    ):
        assert binding_field in endpoint
        assert binding_field in report_builder
    assert "FairValidatePreflightReference(" in endpoint
    assert endpoint.count("forceFullByteRebind: true") == 1
    assert core.count("forceFullByteRebind: true") == 1
    assert core.count("forceFull: true") == 2
    assert "FairExecuteStochasticQualificationCore(" in endpoint
    for collector in (
        "FairQualificationCollectRngCoverage(",
        "FairQualificationCollectSiblingFairness(",
        "FairQualificationCollectReproducibility(",
        "FairQualificationCollectDistributions(",
        "FairQualificationCollectContinuations(",
        "FairQualificationCollectQuiescence(",
        "FairQualificationCollectLifecycle(",
        "FairQualificationCollectLiveSafety(",
        "FairQualificationCollectAtomicity(",
        "FairQualificationCollectPolicyArtifacts(",
        "FairQualificationCollectSemanticIdentityPairs(",
    ):
        assert collector in core
    assert "FairStochasticRngControl.BeginQualificationTrace(" in core
    assert "FairSanitizeProductionTransition(" in core
    assert "stepResult," in core
    assert "action)" in core
    assert "FairQualificationTransitionSha256(sample.Transition)" in core
    assert "SettleSimulationAfterAction(" in core
    assert "tracker.SettlePassLimit" in core
    assert "FairQualificationExecuteAndRestoreParent(" in core
    assert "FairQualificationCaptureQuiescenceRowIsolated(" in core
    assert "FairQualificationBindLiveBoundaryMeasurements(" in core
    assert "tracker.Dispose()" in core
    assert "FairRequireQualificationLiveUnchanged(" in core
    assert "RequireExactEngineStateEquality(" in core
    assert "FairStochasticPrf.Wipe(controllerSeed)" in endpoint
    assert "FairScrubTransportSeed(transportSeed)" in endpoint
    assert 'parameters?.Remove("root_state_id")' in endpoint
    assert '"qualification_only"] = true' in core
    assert '"competitive_usable"] = false' in core
    assert '"production_handles_published"] = false' in core
    for production_path in (
        "FairStochasticBranch(",
        "FairStochasticBranchCommit(",
        "FairStochasticBranchRollback(",
        "FairStochasticContinuationObserve(",
        "FairStochasticContinuationLegalActions(",
        "FairStochasticContinuationRelease(",
        "FairStochasticSessionRelease(",
    ):
        assert production_path in core
    for forbidden in (
        '"passed"',
        '"session_id"',
        '"continuation_id"',
        '"real_game_qualified"',
        "FairSessionDescriptor(",
    ):
        assert forbidden not in endpoint
        assert forbidden not in report_builder


def test_semantic_identity_evidence_uses_independent_roots_and_occurrence_aliases() -> None:
    core = _read(QUALIFICATION_CORE)
    normalization = _read(SEMANTIC_NORMALIZATION)
    collector = _section(
        core,
        "private void FairQualificationCollectSemanticIdentityPairs(",
        "private FairQualificationSemanticRoot\n            FairQualificationCreateIndependentSemanticRoot(",
    )
    create = _section(
        core,
        "private FairQualificationSemanticRoot\n            FairQualificationCreateIndependentSemanticRoot(",
        "private JArray FairQualificationCaptureSemanticTransition(",
    )

    assert '"soc-policy-semantic-normalization/1"' in normalization
    assert "new OpaqueBattleIdentityRegistry()" in create
    assert "CaptureSimulationCheckpoint(" in create
    assert "OpaqueIdentitySnapshotContribution(" in create
    assert "CompleteEngineStateHash(root)" in create
    assert "FairQualificationRunSample(" in core
    assert "FairQualificationRequireLegalReboundAction(" in collector
    assert '"independent_identity_roots"] = true' in collector
    for digest in (
        "left_raw_bundle_sha256",
        "right_raw_bundle_sha256",
        "left_opaque_reference_set_sha256",
        "right_opaque_reference_set_sha256",
        "left_normalized_observation_sha256",
        "right_normalized_observation_sha256",
        "left_normalized_legal_actions_sha256",
        "right_normalized_legal_actions_sha256",
        "left_normalized_transitions_sha256",
        "right_normalized_transitions_sha256",
    ):
        assert f'["{digest}"]' in collector

    # Normalization order comes from fixed public definition arrays and first
    # occurrence.  Opaque strings never participate in ordering.
    for definition_array in ("teams", "troops", "commanders", "map_entities"):
        assert f'observation["{definition_array}"]' in normalization
    assert "ReferencesInOccurrenceOrder" in normalization
    assert ".OrderBy(" not in normalization
    assert ".Sort(" not in normalization
    assert "Convert.FromBase64String" not in normalization
    assert "FairBuildStochasticActionCoordinates(" in normalization
    assert "RequireExactEngineStateEquality(" in normalization


def test_policy_artifacts_cover_every_submitted_action_in_both_modes() -> None:
    core = _read(QUALIFICATION_CORE)
    policy = _section(
        core,
        "private void FairQualificationCollectPolicyArtifacts(",
        "private static void FairQualificationAddPolicyArtifact(",
    )

    assert "foreach (var mode in FairQualificationModes())" in policy
    assert "actionIndex < actions.Count" in policy
    assert "FairQualificationRunSample(" in policy
    assert '["action"] = actions[actionIndex].DeepClone()' in policy
    assert '["outcomes"] = new JArray(' in policy
    assert '"agent_observation"' in policy
    assert '"legal_action_set"' in policy
    assert '"sanitized_transition"' in policy
    assert '"fair_branch_result"' in policy

    adapter = _read(ADAPTER)
    assert 'SanitizedTransitionSchema = "soc-sanitized-transition-outcome/3"' in adapter
    assert 'AgentObservationSchema = "soc-agent-observation/2"' in adapter
    assert 'LegalActionSetSchema = "soc-agent-legal-actions/1"' in adapter


def test_qualification_settling_uses_the_preregistered_pass_limit() -> None:
    adapter = _read(ADAPTER)
    core = _read(QUALIFICATION_CORE)
    settle = _section(
        adapter,
        "private object SettleSimulationAfterAction(",
        "private static bool PumpSimulationReactiveSystems(",
    )

    assert "int maxPasses = 16" in settle
    assert "maxPasses < 1 || maxPasses > 100000" in settle
    assert "pass < maxPasses" in settle
    assert "tracker.SettlePassLimit" in core


def test_qualification_work_budget_matches_the_python_contract() -> None:
    qualification = _read(QUALIFICATION)
    work = _section(
        qualification,
        "private static void FairValidateQualificationWorkBudget(",
        "private static void FairRequireQualificationWorkWithinLimit(",
    )

    assert f'"{QUALIFICATION_WORK_BUDGET_PROFILE}"' in qualification
    for name, value in (
        ("FairQualificationMaxSampleExecutions", MAX_QUALIFICATION_SAMPLE_EXECUTIONS),
        (
            "FairQualificationMaxSettlePassExecutions",
            MAX_QUALIFICATION_SETTLE_PASS_EXECUTIONS,
        ),
        (
            "FairQualificationMaxStabilityCaptures",
            MAX_QUALIFICATION_STABILITY_CAPTURES,
        ),
        (
            "FairQualificationMaxMeasurementRows",
            MAX_QUALIFICATION_MEASUREMENT_ROWS,
        ),
        (
            "FairQualificationMaxRngTraceRowsAcrossModes",
            MAX_QUALIFICATION_RNG_TRACE_ROWS_ACROSS_MODES,
        ),
    ):
        assert f"{name} = {value}L" in qualification

    for formula_term in (
        "6L * (actions - 1L) * samplesPerAction",
        "2L * trajectoryRepeats * trajectoryDepth",
        "4L * trajectoryRepeats * trajectoryDepth",
        "2L * lifecycleCycles * (treeMaxNodes + 2L)",
        "sampleExecutions * settlePassLimit",
        "4L * frameChecks",
        "2L * faults.LongLength",
    ):
        assert formula_term in work


def test_qualification_distributions_bind_public_transition_bins_to_actions() -> None:
    qualification = _read(QUALIFICATION)
    distribution = _section(
        qualification,
        "private static void FairValidateQualificationDistributionSpecs(",
        "private static void FairValidateQualificationFaults(",
    )
    assert '"action_sha256"' in distribution
    assert '"canonical_sanitized_transition_sha256"' in distribution
    assert '"sanitized_transition_sha256_bins"' in distribution
    assert '"unmatched"' in distribution
    assert "actionDigests.Contains(actionSha256)" in distribution
    assert "transitionBins[item].Type != JTokenType.Null" in distribution
