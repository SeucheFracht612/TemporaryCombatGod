from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.cs"
BRIDGE_PLUGIN = ROOT / "bridge/SocRlBridge/BridgePlugin.cs"
BRIDGE_REQUEST = ROOT / "bridge/SocRlBridge/Protocol/BridgeRequest.cs"
BRIDGE_RESPONSE = ROOT / "bridge/SocRlBridge/Protocol/BridgeResponse.cs"
JSON_LINE_SERVER = ROOT / "bridge/SocRlBridge/Transport/JsonLineServer.cs"
TOMBSTONES = ROOT / "bridge/SocRlBridge/Game/BoundedOwnerTombstoneCache.cs"
UNBOUND_ADAPTER = ROOT / "bridge/SocRlBridge/Game/UnboundGameAdapter.cs"
FAKE_BRIDGE = ROOT / "src/soc_rl/fake_bridge.py"


def _method_source(source: str, signature: str, next_signature: str) -> str:
    start = source.index(signature)
    end = source.index(next_signature, start)
    return source[start:end]


def test_failed_clone_cleanup_uses_only_the_claimed_battle_manager_key() -> None:
    """A partial Deserialize must never redirect cleanup to the live bacteria graph."""

    source = ADAPTER.read_text(encoding="utf-8")
    cleanup = _method_source(
        source,
        "public void ClearBacteriaRuntimeForPool(string claimedBattleManagerKey)",
        "private static IDictionary GetBacteriaCache",
    )

    assert "ClearBacteriaRuntimeForPool(record.SimulationId)" in source
    assert "string.Equals(claimedBattleManagerKey, _battleManagerKey" in cleanup
    assert 'GetBacteriaSystem", claimedBattleManagerKey' in cleanup
    assert 'GetBacteriaSystem", BattleIdentifier' not in cleanup
    assert "TryInvoke(_battleManager, \"GetBacteriaSystem\"" not in cleanup


def test_simulation_facade_receives_claim_key_before_deserialize() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    construction = source.index("simulation = new BattleFacadeHandle(")
    deserialize = source.index("simulation.Deserialize(sourceSerialized)", construction)
    snippet = source[construction:deserialize]

    assert "simulationId," in snippet
    assert "pendingOpaqueIdentityAuthority);" in snippet


def test_snapshot_handles_are_caller_owned_tombstoned_and_strictly_validated() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    simulation_save = _method_source(
        source, "private object SimulationSaveState", "private object SimulationLoadState"
    )
    live_save = _method_source(
        source, "private object SaveState", "private object LoadState"
    )

    assert '"requested_snapshot_id"' in simulation_save
    assert '"requested_snapshot_id"' in live_save
    assert "ReserveRequestedSnapshotId(" in simulation_save
    assert "ReserveRequestedSnapshotId(" in live_save
    assert "_sdkSnapshotTombstones" in source
    assert "ResourceHandleDomain.LegacySnapshot" in source
    assert "Snapshot identifier has already been issued and cannot be reused" in source
    for operation in (
        "battle.sim.load_state",
        "battle.sim.release_state",
        "battle.sim.branch_step",
        "battle.load_state",
        "battle.release_state",
        "battle.branch_step",
    ):
        assert f'RequireSnapshotId(parameters, "{operation}")' in source


def test_failed_unconfirmed_claim_is_not_certified_as_a_clean_release() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    claim_attempt = source.index("record.ClaimAttempted = true;")
    claim_call = source.index(
        'Invoke(owningBattleManager, "ClaimBattlefield", simulationId)', claim_attempt
    )
    release = _method_source(
        source,
        "private void ReleaseIsolatedSimulationRecord",
        "private void HydrateClaimedSimulationLifecycle",
    )

    assert claim_attempt < claim_call
    assert "record.ClaimReturnedAndOwnershipConfirmed = true;" in source
    assert "record.ClaimAttempted &&" in release
    assert "!record.ClaimReturnedAndOwnershipConfirmed" in release
    assert "IsClaimed=false cannot prove clean pool or Context ownership" in release
    assert "PoisonSimulationBackend(" in release


def test_faulted_simulation_is_removed_from_ready_lifecycle_metrics() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    fault = _method_source(
        source,
        "private static void MarkSimulationFaulted",
        "private sealed class DispatchQueueBaseline",
    )

    assert "record.Ready = false;" in fault
    assert "record.Faulted = true;" in fault
    assert "record.LastLifecycleError = record.FaultReason;" in fault


def test_atomic_settling_stabilizes_complete_engine_state_including_unity_rng() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    settle = _method_source(
        source,
        "private object SettleSimulationAfterAction",
        "private static bool PumpSimulationReactiveSystems",
    )

    assert "randomBeforeCapture = UnityEngine.Random.state" in settle
    assert "randomAfterCapture = UnityEngine.Random.state" in settle
    assert "randomBeforeCapture.Equals(randomAfterCapture)" in settle
    assert "CompleteEngineStateHash(completeState)" in settle
    assert "previousCleanEngineStateHash" in settle
    assert "matchesPreviousCleanEngineState" in settle
    assert 'currentHash + ":" + currentRuntimeFingerprint' not in settle
    assert "engine_state_hashes = passEngineStateHashes.ToArray()" in settle
    assert "unity_rng_fingerprints = unityRngFingerprints.ToArray()" in settle
    assert (
        '"reactive-system-manager-tick+late-tick-until-complete-engine-state-stable"'
        in source
    )


def test_simulation_transactions_revalidate_freeze_and_dispatch_identity_at_exit() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    transaction = _method_source(
        source,
        "private T RunSimulationTransaction<T>",
        "private static void MarkSimulationFaulted",
    )
    dispatch = _method_source(
        source,
        "private object RequireCurrentSimulationDispatchQueue",
        "private static int RestoreDispatchQueueBaseline",
    )

    assert 'operation + ":pre-commit"' in transaction
    assert 'operation + ":dispatch-cleanup"' in transaction
    assert 'operation + ":publication"' in transaction
    assert 'operation + ":rollback"' in transaction
    assert transaction.count("RequireSimulationTransactionExitTopology(") >= 2
    assert "RestoreSimulationDispatchQueueBaseline(" in transaction
    assert "record.Battle.GetServerCommandDispatchQueue()" in dispatch
    assert "ReferenceEquals(current, record.ServerCommandDispatchQueue)" in dispatch
    assert "ReferenceEquals(current, baseline.DispatchQueue)" in dispatch
    assert "ReferenceEquals(messageQueue, baseline.MessageQueue)" in dispatch
    assert "TryVerifySimulationContextFrozen(record" in dispatch
    assert "currentTickableManager" in source
    assert "record.SimulationTickableManager" in source
    assert '"simulation Context TickableManager binding changed"' in source


def test_current_live_source_proof_detects_presence_and_binding_replacement() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    capture_current = _method_source(
        source,
        "private LiveSourceIsolationCheckpoint CaptureCurrentLiveSourceIsolationCheckpoint",
        "private SnapshotRecord CaptureAttachedSnapshot",
    )
    difference = _method_source(
        source,
        "private static string LiveSourceIsolationDifference",
        "private void RestoreSimulationSnapshotCore",
    )

    assert "CaptureCurrentLiveSourceIsolationCheckpoint" in source
    assert "InvalidateBindings();" in capture_current
    assert "out var absenceProven" in capture_current
    assert "if (absenceProven) return null;" in capture_current
    assert '"Could not prove the current live-source binding: "' in capture_current
    assert "Battle = source" in source
    assert '"live source presence changed"' in difference
    assert "before.Battle.HasSameRuntimeBinding(after.Battle)" in difference
    assert "ReferenceEquals(_facade, other._facade)" in source
    assert "ReferenceEquals(_battleManager, other._battleManager)" in source
    assert '"live source facade or battle-manager binding changed"' in difference


def test_troop_identity_comes_from_reference_and_initial_placement() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    troop_snapshot = _method_source(
        source,
        "public List<object> TroopSnapshot()",
        "private Dictionary<int, int> InitialFormationIndexes()",
    )
    formations = _method_source(
        source,
        "private Dictionary<int, int> InitialFormationIndexes()",
        "public bool TroopCoreSemanticsComplete",
    )

    assert 'FirstInt(troopReference, "FactionIndex")' in troop_snapshot
    assert 'FirstInt(troopReference, "UnitIndex")' in troop_snapshot
    assert 'TryMember(troopReference, "UpgradeType")' in troop_snapshot
    assert 'FirstInt(troop, "FactionIndex")' not in troop_snapshot
    assert 'FirstInt(troop, "FormationIndex")' not in troop_snapshot
    assert '"AttackerTroopPlacements"' in formations
    assert '"DefenderTroopPlacements"' in formations
    assert '"SpawnpointId"' in formations


def test_policy_visibility_uses_positive_runtime_manifests() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    category_policy = _method_source(
        source,
        "private static MapEntityCategoryExposure PolicyMapEntityCategoryExposure",
        "private static bool MapEntityCategoryBlocks",
    )
    enum_policy = _method_source(
        source,
        "private static bool TryPolicyVisibleEnumList",
        "private static Dictionary<string, int> ReadEssenceValues",
    )

    assert "default:" in category_policy
    assert "return MapEntityCategoryExposure.Unknown;" in category_policy
    assert "return MapEntityCategoryExposure.Expose;" in category_policy
    assert "mapCapture.MapEntitiesComplete = false;" in source
    assert "Enum.IsDefined(itemType, item)" in enum_policy
    assert "!allowedNames.Contains(name)" in enum_policy
    assert "PolicyVisibleBacteriaOwnerStatuses" in source
    assert "PolicyVisibleBattleTroopRestrictions" in source


def test_batch_branching_is_bounded_isolated_and_outer_atomic() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    batch = _method_source(
        source,
        "private object SimulationBatchBranchStep",
        "private enum SimulationTransactionMode",
    )

    assert "MaxSimulationBatchBranches = 32" in source
    assert 'case "battle.sim.batch_branch_step"' in source
    assert "RunSimulationTransaction(" in batch
    assert "SimulationTransactionMode.RestoreEntryAlways" in batch
    assert "SimulationBranchStep(" in batch
    assert "CaptureLiveSourceIsolationCheckpoint" in batch
    assert "LiveSourceIsolationDifference" in batch
    assert "PoisonSimulationBackend(" in batch
    assert "Task.Run" not in batch
    assert "new Thread" not in batch
    assert 'rng_semantics = "fixed_hidden_rng_exact_replay"' in batch


def test_capabilities_keep_engine_policy_and_rng_modes_separate() -> None:
    source = ADAPTER.read_text(encoding="utf-8")

    for expected in (
        'engine_state_access = "bridge_internal_only"',
        "engine_state_policy_exposed = false",
        "agent_observation_schema = AgentObservationSchema",
        "agent_observation_hidden_rng = false",
        "legal_action_set_schema = LegalActionSetSchema",
        "action_set_wire_schema = ActionWireSchema",
        "action_incomplete_reason_schema = ActionIncompleteReasonSchema",
        "stale_reason_schema = StaleReasonSchema",
        'legal_action_set_authority = "soc_runtime_validators"',
        'exact_replay_rng_mode = "fixed_hidden_rng_exact_replay"',
        "stochastic_branch_sampling = false",
        "chance_outcome_model = false",
        "battle_sim_fair_stochastic_probe = true",
        "fair_stochastic_probe_qualified = false",
        "competitive_search_ready = false",
    ):
        assert expected in source

    for declaration in (
        'private const string AgentObservationSchema = "soc-agent-observation/2"',
        'private const string LegalActionSetSchema = "soc-agent-legal-actions/1"',
        'private const string ActionWireSchema = "soc-actions/1"',
    ):
        assert declaration in source

    assert 'case "battle.sim.fair_stochastic_probe"' in source
    assert "return FairStochasticProbe(parameters);" in source


def test_policy_action_surface_uses_closed_safe_codes_without_rpc_routing() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    action_enumeration = _method_source(
        source,
        "public void AppendTroopAbilityActions",
        "public object BuildSpellTargetOptions",
    )

    assert 'private const string ActionWireSchema = "soc-actions/1"' in source
    assert "options_rpc" not in action_enumeration
    assert "Unwrap(ex).Message" not in action_enumeration
    assert '"spell:" + spellId' not in action_enumeration
    assert '"spell:" + spellName' not in action_enumeration
    assert "SafeActionIncompleteReasons" in source
    assert "SafeStepStaleReasons" in source
    assert "SafeSpellStaleReasons" in source


def test_csharp_request_envelope_is_parsed_without_json_coercion() -> None:
    request = BRIDGE_REQUEST.read_text(encoding="utf-8")
    server = JSON_LINE_SERVER.read_text(encoding="utf-8")
    plugin = BRIDGE_PLUGIN.read_text(encoding="utf-8")

    assert "TryParseStrict" in request
    assert "JToken.Load(" in request
    assert "DuplicatePropertyNameHandling.Error" in request
    assert "BoundedJsonTextReader" in request
    assert "MaxJsonDepth = 64" in request
    assert "MaxJsonTokens = 100000" in request
    assert "MaxJsonNumberCharacters = 128" in request
    assert "FloatParseHandling.Decimal" in request
    assert "HasOverlongJsonNumberToken(json)" in request
    assert all(f'"{field}"' in request for field in ("protocol", "id", "method", "params"))
    assert "JTokenType.String" in request
    assert 'envelope["params"] is JObject' in request
    assert "unsupported=[" in request
    assert "JsonConvert.DeserializeObject<BridgeRequest>" not in server
    assert '"invalid_request"' in server
    assert '"protocol_mismatch"' in server
    assert "BridgeRequest.ValidationError(request)" in plugin


def test_csharp_transport_bounds_request_lines_before_json_parsing() -> None:
    server = JSON_LINE_SERVER.read_text(encoding="utf-8")
    handle_client = _method_source(
        server,
        "private void HandleClient(TcpClient client)",
        "private static string ReadBoundedLine",
    )
    bounded_reader = _method_source(
        server,
        "private static string ReadBoundedLine",
        "public void Dispose()",
    )

    assert "MaxRequestCharacters = 8 * 1024 * 1024" in server
    assert "ReadBoundedLine(reader)" in handle_client
    assert ".ReadLine()" not in handle_client
    assert "reader.Read()" in bounded_reader
    assert "line.Length >= MaxRequestCharacters" in bounded_reader
    assert "JsonConvert" not in bounded_reader
    assert "exceeds the transport character limit" in bounded_reader
    assert 'line.Append((char)next)' in bounded_reader


def test_csharp_transport_rejects_invalid_utf8_instead_of_replacing_it() -> None:
    server = JSON_LINE_SERVER.read_text(encoding="utf-8")

    assert "throwOnInvalidBytes: true" in server
    assert "new UTF8Encoding(false)" not in server


def test_csharp_response_serialization_keeps_success_and_failure_disjoint() -> None:
    response = BRIDGE_RESPONSE.read_text(encoding="utf-8")

    assert "ShouldSerializeresult() => ok" in response
    assert "ShouldSerializeerror() => !ok" in response
    assert "ShouldSerializedata() => data != null" in response
    assert "Failure code must be non-empty" in response
    assert "Failure message must be non-empty" in response


def test_engine_state_and_simulation_cleanup_use_owner_bound_no_aba_tombstones() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    tombstones = TOMBSTONES.read_text(encoding="utf-8")

    assert "SdkSimulationTombstoneCapacity = 4096" in source
    assert "SdkEngineStateTombstoneCapacity = 8192" in source
    assert "SdkSnapshotTombstoneCapacity = 4096" in source
    assert "_sdkSimulationTombstones.TryAcknowledgeAbsent(" in source
    assert "_sdkEngineStateTombstones.TryAcknowledgeAbsent(" in source
    assert "_sdkSnapshotTombstones.TryAcknowledgeAbsent(" in source
    assert "_issuedCustomSimulationIds" in source
    assert '"requested_state_id"' in source
    assert 'SdkEngineStateIdPrefix = "socrl-client-state-"' in source
    assert "EngineState identifier has already been issued and cannot be reused" in source
    assert "Active ownership is authoritative" in source
    assert "LinkedList<string> _recency" in tombstones
    assert "if (_entries.Count <= _capacity) return" in tombstones
    assert "_evictions++" in tombstones
    assert "entry.Domain != domain" in tombstones
    assert "AlreadyAbsentHits" in tombstones

    create = _method_source(
        source,
        "private object CreateIsolatedSimulation(JObject parameters)",
        "private object DestroyIsolatedSimulation",
    )
    reserve = create.index("_issuedCustomSimulationIds.Add(simulationId)")
    capacity_probe = create.index('Invoke(owningBattleManager, "CanClaimBattlefield"')
    assert reserve < capacity_probe
    assert "A delayed cleanup from a no-spare" in create


def test_owner_disposal_tombstones_live_snapshots_and_sdk_simulations() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    disposal = _method_source(
        source,
        "internal void CompleteBattleManagerDisposal",
        "private void RemoveSimulationSnapshots",
    )

    assert "_sdkSimulationTombstones.Touch(" in disposal
    assert "_sdkSnapshotTombstones.Touch(" in disposal
    assert "remaining.HandleDomain == ResourceHandleDomain.LegacySnapshot" in disposal
    assert "string.IsNullOrWhiteSpace(remaining.SimulationId)" in disposal


def test_sdk_handle_namespaces_and_snapshot_domains_fail_closed() -> None:
    source = ADAPTER.read_text(encoding="utf-8")

    assert 'ReservedSdkIdPrefix = "socrl-client-"' in source
    assert "SdkIdentifierHexLength = 32" in source
    assert "IsExactSdkIdentifier(" in source
    assert "character < 'a' || character > 'f'" in source
    assert "malformed or cross-domain reserved SDK handle namespace" in source
    assert "snapshot.HandleDomain != ResourceHandleDomain.LegacySnapshot" in source
    assert "state.HandleDomain != ResourceHandleDomain.EngineState" in source
    assert "requested handle is unavailable for this authority domain" in source
    assert "HandleDomain = ResourceHandleDomain.InternalCheckpoint" in source
    assert "Published snapshot cloning requires a public resource domain" in source

    simulation_load = _method_source(
        source, "private object SimulationLoadState", "private object SimulationReleaseState"
    )
    simulation_branch = _method_source(
        source,
        "private object SimulationBranchStep",
        "private object SimulationEngineStateStep",
    )
    simulation_batch = _method_source(
        source,
        "private object SimulationBatchBranchStep",
        "private enum SimulationTransactionMode",
    )
    assert "RequireOwnedSimulationLegacySnapshot(" in simulation_load
    assert "RequireOwnedSimulationLegacySnapshot(" in simulation_branch
    assert "RequireOwnedSimulationLegacySnapshot(" in simulation_batch
    assert "RequireOwnedEngineStateSnapshot(" not in simulation_load
    assert "RequireOwnedEngineStateSnapshot(" not in simulation_branch
    assert "RequireOwnedEngineStateSnapshot(" not in simulation_batch


def test_attached_snapshots_capture_restore_and_verify_bacteria_exactly() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    save = _method_source(source, "private object SaveState", "private object LoadState")
    load = _method_source(source, "private object LoadState", "private object BranchStep")
    branch = _method_source(source, "private object BranchStep", "private object ReleaseState")
    restore = _method_source(
        source,
        "private void RestoreAttachedSnapshotCore",
        "private static void MirrorAttachedServerStateToClient",
    )

    assert "CaptureAttachedSnapshot(" in save
    assert "ResourceHandleDomain.LegacySnapshot" in save
    assert "RestoreAttachedSnapshotCore(battle, snapshot)" in load
    assert "RestoreAttachedSnapshotCore(battle, entry)" in load
    assert "SimulationBacteriaRuntime" in branch
    assert "BacteriaRuntimeSnapshotsEqual(" in branch
    assert "RestoreAttachedSnapshotCore(battle, liveEntry)" in branch
    assert "RebuildBacteriaRuntime()" not in load
    assert "battle.RebuildBacteriaRuntime()" not in branch
    assert "battle.RestoreBacteriaRuntimeSnapshot(" in restore
    assert "RequireExactEngineStateEquality(" in restore


def test_fork_creation_uses_owned_source_simulation_without_live_anchor() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    fork = _method_source(
        source,
        "private object SimulationForkEngineState",
        "private SnapshotRecord RestoreEngineStateIntoFork",
    )
    create_start = source.index("private object CreateIsolatedSimulation(JObject parameters)")
    create_end = source.index("private object DestroyIsolatedSimulation", create_start)
    create = source[create_start:create_end]

    assert "isolatedSource: sourceRecord" in fork
    assert "explicitSourceState: sourceState" in fork
    assert "CaptureActiveSimulationIsolationCheckpoints(forkId)" in fork
    assert "VerifyActiveSimulationIsolationCheckpoints(" in fork
    assert "destinationRecord.OwningServerBattleManager" in fork
    assert "sourceRecord.OwningServerBattleManager" in fork
    assert "usesIsolatedSource" in create
    assert "isolatedSource.ParentServerContext" in create
    assert "source.CaptureEffectiveBattleStartUnits()" in create
    assert "The isolated creation source is not an active, owned, frozen container" in create


def test_engine_state_step_has_a_dedicated_strict_domain_route() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    engine_step = _method_source(
        source,
        "private object SimulationEngineStateStep",
        "private object SimulationOwnedStateStep",
    )
    legacy_step = _method_source(
        source,
        "private object SimulationBranchStep",
        "private object SimulationEngineStateStep",
    )

    assert 'case "battle.sim.engine_state_step"' in source
    assert 'EngineStateStepSchema = "soc-engine-state-step/1"' in source
    assert "RequireOwnedEngineStateSnapshot(" in engine_step
    assert '"state_id"' in engine_step
    assert '"snapshot_id"' not in engine_step
    assert "RequireOwnedSimulationLegacySnapshot(" in legacy_step
    assert '"snapshot_id"' in legacy_step
    assert 'battle_sim_engine_state_step = true' in source
    assert 'battle_sim_engine_state_step = false' in source


def test_tombstone_metrics_are_bounded_aggregate_only() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    metrics = _method_source(
        source,
        "private object SimulationMetrics",
        "private static object TombstoneMetricsReceipt",
    )
    receipt = _method_source(
        source,
        "private static object TombstoneMetricsReceipt",
        "private static long SafeProcessMetric",
    )

    assert 'SimulationMetricsSchema = "soc-sim-metrics/1"' in source
    assert "schema = SimulationMetricsSchema" in metrics
    assert "handle_tombstones = new" in metrics
    assert "sdk_simulation" in metrics
    assert "sdk_engine_state" in metrics
    assert "sdk_legacy_snapshot" in metrics
    assert "count = metrics.Count" in receipt
    assert "capacity = metrics.Capacity" in receipt
    assert "identifier" not in receipt
    assert "owner" not in receipt


def test_fixture_map_digest_and_runtime_map_share_one_captured_byte_identity() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    fixture_map = _method_source(
        source,
        "private static FixtureResolvedMap ResolveFixtureMap",
        "private static Tuple<int, int> ResolveFixtureSpawnpointCounts",
    )

    assert 'Invoke(serializer, "Load"' not in fixture_map
    assert "LoadBlockingUnsafe" not in fixture_map
    assert "RequireStableFixtureMapBytes" not in fixture_map
    assert fixture_map.count('Invoke(serializer, "GetAll"') == 1
    assert fixture_map.count('"GetInternalEditorSavePath"') == 1
    assert "ResolveListedFixtureLocalMapPath(" in fixture_map
    assert 'Invoke(serializer, "GetFilePath"' not in fixture_map
    assert fixture_map.count('"ResolvePath"') == 1
    assert fixture_map.count("File.ReadAllBytes(absoluteResolvedPath)") == 1
    assert '"Bitwave.Platform.LocalFileSystemManager"' in fixture_map
    assert "localFileSystemManagerType.IsInstanceOfType(fileSystemManager)" in fixture_map
    assert "Resources.Load(" not in fixture_map
    assert 'GetMember(serializer, "_dataLoader")' in fixture_map
    assert 'FindLoadedType("Lavapotion.Utilities.IDataLoader")' in fixture_map
    assert 'method.Name != "Load"' in fixture_map
    assert "MakeGenericMethod(typeof(TextAsset)).Invoke(" in fixture_map
    assert "Path.GetFullPath(resolvedPath)" in fixture_map
    assert fixture_map.count("LoadFixtureMapFromCapturedBytes(") == 3
    assert "RawContentSha256 = Sha256(rawBytes)" in fixture_map
    assert 'GetMember(serializer, "_compressionUtility")' in fixture_map
    assert 'GetMember(serializer, "_jsonSerializer")' in fixture_map
    assert 'GetMember(serializer, "_mapCompatibilityManager")' in fixture_map
    assert 'FindLoadedType("Bitwave.Platform.PlatformConstants")' in fixture_map
    assert 'GetStaticMember(platformConstants, "DEFAULT_ENCODING")' in fixture_map
    assert 'FindLoadedType("Lavapotion.Utilities.IJsonSerializer")' in fixture_map
    assert 'method.Name != "FromJson"' in fixture_map
    assert 'FindLoadedType("Lavapotion.Utilities.ICompressionUtility")' in fixture_map
    assert 'method.Name != "Decompress"' in fixture_map
    assert '"SongsOfConquest.Common.Map.IMapCompatibilityManager"' in fixture_map
    assert 'method.Name != "EnsureCompatibility"' in fixture_map
    assert "compatibilityManager, new[] { map, (object)false }" in fixture_map


def test_fixture_local_map_resolution_uses_soc_listing_and_exact_relative_path() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    resolver = _method_source(
        source,
        "private static object ResolveListedFixtureLocalMapPath",
        "private static TextAsset LoadFixtureInternalTextAsset",
    )

    assert '"Bitwave.Platform.FileSystemPath"' in resolver
    assert '"List"' in resolver
    assert '"Levels/" + levelName + "/"' in resolver
    assert 'GetMember(item, "Path")' in resolver
    assert "RequireFixtureMapRelativePath(" in resolver
    assert "expectedRelativePath" in resolver
    assert 'StringComparison.Ordinal' in resolver
    assert '"map_not_uniquely_available"' in resolver
    assert '"GetFilePath"' not in resolver


def test_simulation_lifecycle_requires_caller_claims_and_owner_capabilities() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    fake = FAKE_BRIDGE.read_text(encoding="utf-8")
    create = _method_source(
        source,
        "private object CreateIsolatedSimulation(JObject parameters)",
        "private object DestroyIsolatedSimulation",
    )
    destroy = _method_source(
        source,
        "private object DestroyIsolatedSimulation",
        "private object ListIsolatedSimulations",
    )
    fork = _method_source(
        source,
        "private object SimulationForkEngineState",
        "private SnapshotRecord RestoreEngineStateIntoFork",
    )
    fixture_parse = _method_source(
        source,
        "private static FixtureDescriptorRuntime ParseFixtureRequest",
        "private static void ValidateFixtureDescriptorJson",
    )
    owned_destroy = _method_source(
        source,
        "private static JObject OwnedSimulationDestroyParameters",
        "private static void RequireOnlyFields",
    )

    assert "requestedIdIsBridgeGenerated" not in source
    assert "forkIdIsBridgeGenerated" not in source
    assert "RequireCallerSelectedSimulationIdentifier(" in create
    assert 'parameters?["creation_token"]' in create
    assert "RequireSimulationCreationToken(" in create
    assert 'parameters?["expected_creation_token"]' in destroy
    assert "RequireSimulationCreationToken(" in destroy
    assert "SimulationCreationTokensEqual(" in destroy
    assert '"fork_simulation_id"' in fork
    assert "RequireCallerSelectedSimulationIdentifier(" in fork
    assert 'parameters?["creation_token"]' in fork
    assert "if (allowSimulationId)" in fixture_parse
    assert "RequireCallerSelectedSimulationIdentifier(" in fixture_parse
    assert 'parameters["creation_token"]' in fixture_parse
    assert '["expected_creation_token"] = record.CreationToken' in owned_destroy
    assert "if (record.CreationToken == null)" in owned_destroy
    assert "hmac.compare_digest(" in fake


def test_unbound_and_reflection_adapters_pin_fair_schema_but_keep_capability_false() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    unbound = UNBOUND_ADAPTER.read_text(encoding="utf-8")

    assert 'FairStochasticBranchSchema = "soc-fair-stochastic-branch/1"' in source
    assert 'fair_stochastic_branch_schema = "soc-fair-stochastic-branch/1"' in unbound
    assert "battle_sim_fair_stochastic_branch = false" in source
    assert "battle_sim_fair_stochastic_branch = false" in unbound


def test_fixture_runtime_is_server_only_fail_closed_and_reads_back_troop_refs() -> None:
    source = ADAPTER.read_text(encoding="utf-8")
    fixture = _method_source(
        source,
        "private object FixtureProbe",
        "private object FixtureCreateFailure",
    )
    readback = _method_source(
        source,
        "public void RequireFixtureStateReadback",
        "private static void RequireNormalFixtureEssence",
    )

    assert 'case "battle.fixture.probe"' in source
    assert 'case "battle.fixture.create"' in source
    assert '"no_server_battle_manager_anchor"' in fixture
    assert "BattlegroundsArmyValidator" in fixture
    assert "File.ReadAllBytes" in fixture
    assert "TextAsset" in fixture
    assert "GetEntitySpawnPoints" in fixture
    assert "CreateIsolatedSimulation(" in fixture
    assert "DestroyIsolatedSimulation(" in fixture
    assert "UnityEngine.Random.InitState" in fixture
    assert "ShowBattleCommand" not in fixture
    assert 'GetMember(reference, "FactionIndex")' in readback
    assert 'GetMember(reference, "UnitIndex")' in readback
    assert 'GetMember(reference, "Size")' in readback
    assert 'GetMember(reference, "UpgradeType")' in readback
    assert "Fixture troop reference roundtrip readback failed" in readback
