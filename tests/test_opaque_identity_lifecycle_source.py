from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GAME = ROOT / "bridge/SocRlBridge/Game"
ADAPTER = GAME / "ReflectionSocGameAdapter.cs"
LIFECYCLE = GAME / "ReflectionSocGameAdapter.OpaqueIdentityLifecycle.cs"
DECISION_LEASES = GAME / "ReflectionSocGameAdapter.DecisionLeases.cs"
REGISTRY = GAME / "OpaqueBattleIdentityRegistry.cs"
FAIR = GAME / "ReflectionSocGameAdapter.FairStochastic.cs"
FAIR_BACKEND = GAME / "ReflectionSocGameAdapter.FairStochasticBackend.cs"
FAIR_QUALIFICATION = (
    GAME / "ReflectionSocGameAdapter.FairStochasticQualificationCore.cs"
)
PLUGIN = ROOT / "bridge/SocRlBridge/BridgePlugin.cs"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(source: str, start: str, end: str) -> str:
    start_index = source.index(start)
    return source[start_index : source.index(end, start_index)]


def _snapshot_initializers(source: str) -> list[str]:
    result: list[str] = []
    cursor = 0
    while True:
        start = source.find("new SnapshotRecord", cursor)
        if start < 0:
            return result
        brace = source.index("{", start)
        depth = 0
        for index in range(brace, len(source)):
            if source[index] == "{":
                depth += 1
            elif source[index] == "}":
                depth -= 1
                if depth == 0:
                    result.append(source[start : index + 1])
                    cursor = index + 1
                    break
        else:  # pragma: no cover - a malformed C# source fails much earlier
            raise AssertionError("unterminated SnapshotRecord initializer")


def test_live_registry_owner_survives_cache_invalidation_and_has_real_release_hooks() -> (
    None
):
    adapter = _read(ADAPTER)
    lifecycle = _read(LIFECYCLE)
    decision_leases = _read(DECISION_LEASES)
    plugin = _read(PLUGIN)

    get_or_create = _section(
        lifecycle,
        "private AuthoritativeOpaqueIdentityOwner GetOrCreateLiveOpaqueIdentityAuthority",
        "private void ReleaseSupersededLiveOpaqueIdentityAuthority",
    )
    invalidate = _section(
        adapter,
        "private void InvalidateBindings()",
        "private void ResolveGameAndBattleManagers()",
    )
    manager_disposal = _section(
        adapter,
        "internal void CompleteBattleManagerDisposal",
        "private void RemoveSimulationSnapshots",
    )
    superseded = _section(
        lifecycle,
        "private void ReleaseSupersededLiveOpaqueIdentityAuthority",
        "private void ReleaseLiveOpaqueIdentityAuthoritiesForManager",
    )

    assert "_liveOpaqueIdentityAuthorities" in lifecycle
    assert "ReferenceEquals(owner.BattleManager, battleManager)" in get_or_create
    assert "ReferenceEquals(owner.AuthorityAnchor, authorityAnchor)" in get_or_create
    assert "return existing" in get_or_create
    assert "ReleaseSupersededLiveOpaqueIdentityAuthority" in get_or_create
    assert "_liveOpaqueIdentityAuthorities" not in invalidate
    assert "ReleaseLiveOpaqueIdentityAuthoritiesForManager" not in invalidate
    assert (
        "ReleaseLiveOpaqueIdentityAuthoritiesForManager(battleManager)"
        in manager_disposal
    )
    assert "remaining.Dispose()" in manager_disposal
    assert "pair.Value.Dispose()" in superseded
    assert "RetireAndDisposeOpaqueIdentityAuthority(owner)" in superseded
    owner_retirement = _section(
        decision_leases,
        "private void RetireAndDisposeOpaqueIdentityAuthority(\n            AuthoritativeOpaqueIdentityOwner owner)",
        "private static void ThrowDecisionAuthorityCleanupErrors",
    )
    assert "InvalidateDecisionAuthority(owner)" in owner_retirement
    assert "owner.Dispose()" in owner_retirement
    assert "CompleteBattleManagerDisposal(__instance, __exception)" in plugin


def test_client_facades_never_receive_or_create_registry_authority() -> None:
    adapter = _read(ADAPTER)
    clients = _section(
        adapter,
        "private BattleFacadeHandle TryGetClientBattleFacade",
        "private sealed class DelegateSuppression",
    )
    live = _section(
        adapter,
        "private bool TryGetBattle(\n            out BattleFacadeHandle battle,",
        "private static object TryGetLocalContainer",
    )

    assert "GetOrCreateLiveOpaqueIdentityAuthority" in live
    assert "opaqueIdentityAuthority: opaqueIdentityAuthority" in live
    assert "new BattleFacadeHandle(facade, _clientBattleManager)" in clients
    assert "new BattleFacadeHandle(byId, _clientBattleManager)" in clients
    assert "OpaqueIdentity" not in clients
    assert "new OpaqueBattleIdentityRegistry" not in clients


def test_facade_exposes_synchronized_kind_specific_ref_resolution_and_ordering() -> (
    None
):
    lifecycle = _read(LIFECYCLE)
    facade = _section(
        lifecycle,
        "private sealed partial class BattleFacadeHandle",
        "private Dictionary<int, string> CaptureOpaqueBirthFingerprints",
    )

    for kind in ("Team", "Troop", "Commander", "MapEntity"):
        assert f"Opaque{kind}ReferenceForInternalId" in facade
        assert f"ResolveOpaque{kind}Reference" in facade
        assert f"Opaque{kind}StableOrderOrdinal" in facade
        assert f"OpaqueBattleIdentityKind.{kind}" in facade

    internal_lookup = _section(
        facade,
        "private string OpaqueReferenceForActiveInternalId",
        "private int ResolveOpaqueReference",
    )
    reverse_lookup = _section(
        facade,
        "private int ResolveOpaqueReference",
        "private long OpaqueStableOrderOrdinal",
    )
    ordinal_lookup = _section(
        facade,
        "private long OpaqueStableOrderOrdinal",
        "private OpaqueBattleIdentityRegistry RequireOpaqueIdentityRegistry",
    )
    for helper in (internal_lookup, reverse_lookup, ordinal_lookup):
        assert "SynchronizeOpaqueIdentityRegistry()" in helper
        assert "RequireOpaqueIdentityRegistry()" in helper
        assert "ActiveByInternalId" not in helper
        assert "ActiveByReference" not in helper
    assert "ReferenceForActiveInternalId(expectedKind, internalId)" in internal_lookup
    assert "ResolveActive(" in reverse_lookup
    assert "StablePublicOrderOrdinal(" in ordinal_lookup


def test_isolated_creation_uses_private_unique_descendants_and_fixture_roots() -> None:
    adapter = _read(ADAPTER)
    lifecycle = _read(LIFECYCLE)
    create = _section(
        adapter,
        "private object CreateIsolatedSimulation(\n            JObject parameters,",
        "private void VerifySimulationCreationSourceUnchanged",
    )
    destination_context = _section(
        lifecycle,
        "private static byte[] CreateOpaqueIdentityDestinationContext",
        "private sealed partial class SnapshotRecord",
    )

    assert "independentOpaqueIdentityRoot: true" in adapter
    assert "if (independentOpaqueIdentityRoot)" in create
    assert "new OpaqueBattleIdentityRegistry()" in create
    assert "CreateOpaqueIdentityDestinationContext" in create
    assert "explicitSourceState.OpaqueIdentityRegistrySnapshot" in create
    assert "?.ForkDescendant(descendantContext)" in create
    assert "source.ForkOpaqueIdentityRegistry" in create
    assert "CreateIsolatedOpaqueIdentityAuthority" in create
    assert "pendingOpaqueIdentityAuthority?.Dispose()" in create
    assert "RandomNumberGenerator.Create()" in destination_context
    assert "generator.GetBytes(nonce)" in destination_context
    assert "SHA256.Create()" in destination_context
    assert '"destination"' in destination_context
    assert '"creation_capability"' in destination_context
    assert '"one_time_private_claim_nonce"' in destination_context
    assert destination_context.count("WipeForOwner") >= 2


def test_snapshot_descendant_fork_is_immutable_and_fork_proves_separation() -> None:
    registry = _read(REGISTRY)
    adapter = _read(ADAPTER)
    snapshot_fork = _section(
        registry,
        "internal OpaqueBattleIdentityRegistry ForkDescendant(\n                byte[] descendantContext)",
        "public void Dispose()",
    )
    fork_rpc = _section(
        adapter,
        "private object SimulationForkEngineState",
        "private SnapshotRecord RestoreEngineStateIntoFork",
    )

    assert "sourceCopy = _state.DeepClone()" in snapshot_fork
    assert "sourceRegistry.ForkDescendant(localContext)" in snapshot_fork
    assert "sourceRegistry.Dispose()" in snapshot_fork
    assert "sourceHandleHashBefore = CompleteEngineStateHash(sourceState)" in fork_rpc
    assert "OpaqueIdentityInheritedBindingsMatch" in fork_rpc
    assert "sourceState.OpaqueIdentityRegistrySnapshot" in fork_rpc
    assert (
        "Fork destination did not separate its future opaque identity allocation domain"
        in fork_rpc
    )
    assert "VerifyForkSourceUnchanged" in fork_rpc
    assert "destinationProof?.Dispose()" in fork_rpc
    assert "destinationCheckpoint?.Dispose()" in fork_rpc
    assert "DisposeActiveSimulationIsolationCheckpoints" in fork_rpc


def test_every_complete_snapshot_initializer_owns_a_registry_snapshot() -> None:
    sources = [
        _read(ADAPTER),
        _read(FAIR),
        _read(FAIR_BACKEND),
    ]
    initializers = [
        initializer
        for source in sources
        for initializer in _snapshot_initializers(source)
    ]

    # Capture, attached capture, public clone, settle probe, fair root/continuation
    # derivation and fair private clone all construct complete records.
    assert len(initializers) >= 7
    for initializer in initializers:
        assert "OpaqueIdentityRegistrySnapshot =" in initializer
    assert sum(".DeepClone()" in initializer for initializer in initializers) >= 4


def test_capture_clone_restore_and_hash_cover_exact_registry_state() -> None:
    adapter = _read(ADAPTER)
    lifecycle = _read(LIFECYCLE)
    capture = _section(
        adapter,
        "private SnapshotRecord CaptureSimulationCheckpoint",
        "private static LiveSourceIsolationCheckpoint CaptureLiveSourceIsolationCheckpoint",
    )
    attached = _section(
        adapter,
        "private SnapshotRecord CaptureAttachedSnapshot",
        "private void RestoreAttachedSnapshotCore",
    )
    restore_attached = _section(
        adapter,
        "private void RestoreAttachedSnapshotCore",
        "private static void MirrorAttachedServerStateToClient",
    )
    restore_sim = _section(
        adapter,
        "private void RestoreSimulationSnapshotCore",
        "private void VerifySimulationCheckpoint",
    )
    complete_hash = _section(
        adapter,
        "private static string CompleteEngineStateHash",
        "private static string OpaqueIdentitySnapshotContribution",
    )
    snapshot_owner = _section(
        lifecycle,
        "private sealed partial class SnapshotRecord : IDisposable",
        "private sealed partial class BattleFacadeHandle",
    )

    for checkpoint in (capture, attached):
        assert "CaptureOpaqueIdentityRegistrySnapshot" in checkpoint
        assert "OpaqueIdentityRegistrySnapshot = opaqueIdentity" in checkpoint
        assert "opaqueIdentity?.Dispose()" in checkpoint
    assert "OpaqueIdentityRegistryFingerprint" in adapter
    assert "OpaqueIdentitySnapshotContribution" in attached
    assert "RestoreOpaqueIdentityRegistry" in restore_attached
    assert restore_attached.index(
        "RestoreOpaqueIdentityRegistry"
    ) < restore_attached.index("battle.Deserialize")
    assert "RestoreOpaqueIdentityRegistry" in restore_sim
    assert restore_sim.index("RestoreOpaqueIdentityRegistry") < restore_sim.index(
        "record.Battle.Deserialize"
    )
    assert 'EngineStateHashSchema = "soc-engine-state-hash/2"' in adapter
    assert '"soc-engine-state-hash-input/2"' in complete_hash
    assert '"opaque_identity_registry"' in complete_hash
    assert "OpaqueIdentityRegistrySnapshot == null" in complete_hash
    assert "OpaqueIdentityRegistrySnapshot?.Dispose()" in snapshot_owner
    assert "OpaqueIdentityRegistrySnapshot = null" in snapshot_owner


def test_runtime_bound_birth_reconciliation_is_transactional_and_shape_strict() -> None:
    lifecycle = _read(LIFECYCLE)
    synchronize = _section(
        lifecycle,
        "private void SynchronizeOpaqueIdentityRegistry",
        "private Dictionary<int, string> CaptureOpaqueBirthFingerprints",
    )
    fingerprints = _section(
        lifecycle,
        "private Dictionary<int, string> CaptureOpaqueBirthFingerprints",
        "private static void ReconcileOpaqueKind",
    )
    shape = _section(
        lifecycle,
        "private string OpaqueIdentityRuntimeShapeFingerprint",
        "private static string OpaqueIdentityMemberDescriptor",
    )

    assert "using (var rollback = registry.CaptureSnapshot())" in synchronize
    assert "registry.Restore(rollback)" in synchronize
    assert "Authoritative opaque identity synchronization failed closed." in synchronize
    for kind in ("Team", "Troop", "Commander", "MapEntity"):
        assert f"OpaqueBattleIdentityKind.{kind}" in synchronize
        assert f"case OpaqueBattleIdentityKind.{kind}" in fingerprints
    for discriminator in (
        '"FactionIndex"',
        '"UnitIndex"',
        '"UpgradeType"',
        "ExactCommanderReferenceName",
        '"TeamFactionIndex"',
        '"DefinitionFactionIndex"',
        '"BlueprintId"',
    ):
        assert discriminator in fingerprints
    for runtime_contract in (
        '"BattleState"',
        '"ServerBattleTroopFacade"',
        '"ServerMapEntityManager"',
        '"_highestChildId"',
        '"GenerateUniqueId"',
        '"OnBeforeSerialize"',
        '"Create"',
        '"CreateState"',
        "ModuleVersionId",
        "MetadataToken",
    ):
        assert runtime_contract in shape
    assert "ReturnType != typeof(int)" in shape
    assert "ReturnType != typeof(void)" in shape


def test_all_public_snapshot_removals_dispose_the_owned_record() -> None:
    adapter = _read(ADAPTER)
    lifecycle = _read(LIFECYCLE)
    combined = adapter + "\n" + lifecycle
    removal_offsets = []
    cursor = 0
    while True:
        offset = combined.find("_snapshots.Remove(", cursor)
        if offset < 0:
            break
        removal_offsets.append(offset)
        cursor = offset + 1

    assert len(removal_offsets) == 6
    for offset in removal_offsets:
        cleanup_window = combined[offset : offset + 1_400]
        assert ".Dispose()" in cleanup_window

    for method_start, method_end, owned_name in (
        (
            "private object SimulationReleaseEngineState",
            "private object SimulationEngineStateHash",
            "existing.Dispose()",
        ),
        (
            "private object SimulationReleaseState",
            "private object SimulationBranchStep",
            "snapshot.Dispose()",
        ),
        (
            "private object ReleaseState",
            "private BattleFacadeHandle RequireBattle",
            "snapshot.Dispose()",
        ),
        (
            "private void RemoveSimulationSnapshots",
            "private object ListIsolatedSimulations",
            "snapshot.Dispose()",
        ),
    ):
        assert owned_name in _section(adapter, method_start, method_end)


def test_public_release_tombstone_failures_cannot_bypass_registry_disposal() -> None:
    adapter = _read(ADAPTER)
    releases = (
        _section(
            adapter,
            "private object SimulationReleaseEngineState",
            "private object SimulationEngineStateHash",
        ),
        _section(
            adapter,
            "private object SimulationReleaseState",
            "private object SimulationBranchStep",
        ),
        _section(
            adapter,
            "private object ReleaseState",
            "private static void ThrowSnapshotReleaseErrors",
        ),
    )

    for release in releases:
        removed = release.index("_snapshots.Remove(")
        touch = release.index("Tombstones.Touch(", removed)
        guaranteed_cleanup = release.index("finally", touch)
        dispose = release.index(".Dispose()", guaranteed_cleanup)
        aggregated = release.index("ThrowSnapshotReleaseErrors(", dispose)
        assert removed < touch < guaranteed_cleanup < dispose < aggregated

    helper = _section(
        adapter,
        "private static void ThrowSnapshotReleaseErrors",
        "private BattleFacadeHandle RequireBattle",
    )
    assert "new AggregateException(message, tombstoneError, disposeError)" in helper
    assert "ExceptionDispatchInfo.Capture(error).Throw()" in helper


def test_temporary_rollback_lost_publish_and_fair_records_have_cleanup() -> None:
    adapter = _read(ADAPTER)
    fair = _read(FAIR)
    fair_backend = _read(FAIR_BACKEND)
    transaction = _section(
        adapter,
        "private T RunSimulationTransaction<T>",
        "private static void MarkSimulationFaulted",
    )
    save = _section(adapter, "private object SaveState", "private object LoadState")

    assert "committed?.Dispose()" in transaction
    assert "entry?.Dispose()" in transaction
    assert "if (!published) snapshot.Dispose()" in save
    assert "FairReleasePrivateCheckpoint" in fair
    assert "FairReleasePrivateCheckpoint" in fair_backend
    release_private = _section(
        fair_backend,
        "private static void FairReleasePrivateCheckpoint",
        "private void ReleaseFairStochasticSimulationResources",
    )
    assert "state.Dispose()" in release_private


def test_authority_release_covers_unclaim_failure_retry_and_manager_disposal() -> None:
    adapter = _read(ADAPTER)
    decision_leases = _read(DECISION_LEASES)
    release = _section(
        adapter,
        "private void ReleaseIsolatedSimulationRecord",
        "private void HydrateClaimedSimulationLifecycle",
    )
    manager_disposal = _section(
        adapter,
        "internal void CompleteBattleManagerDisposal",
        "private void RemoveSimulationSnapshots",
    )

    assert release.count("RetireAndDisposeOpaqueIdentityAuthority(record.Battle)") >= 6
    assert "if (record.CleanReleaseProven)" in release
    assert "if (ownerDisposed == true)" in release
    assert "if (unclaimError == null && claimedAfterCleanup == false)" in release
    assert "if (claimedAfterCleanup == false)" in release
    assert "RetireAndDisposeOpaqueIdentityAuthority(record.Battle)" in manager_disposal
    assert "ReleaseLiveOpaqueIdentityAuthoritiesForManager" in manager_disposal
    facade_retirement = _section(
        decision_leases,
        "private void RetireAndDisposeOpaqueIdentityAuthority(\n            BattleFacadeHandle battle)",
        "private void RetireAndDisposeOpaqueIdentityAuthority(\n            AuthoritativeOpaqueIdentityOwner owner)",
    )
    assert "InvalidateDecisionAuthority(battle)" in facade_retirement
    assert "battle.DisposeOpaqueIdentityAuthority()" in facade_retirement
    assert facade_retirement.index(
        "InvalidateDecisionAuthority(battle)"
    ) < facade_retirement.index("battle.DisposeOpaqueIdentityAuthority()")


def test_metrics_include_all_registry_ownership_and_fail_closed_on_holes() -> None:
    adapter = _read(ADAPTER)
    qualification = _read(FAIR_QUALIFICATION)
    metrics = _section(
        adapter,
        "private object SimulationMetrics",
        "private static object TombstoneMetricsReceipt",
    )
    resources = _section(
        qualification,
        "private JObject FairCaptureQualificationResources",
        "private FairQualificationSample FairQualificationRunSample",
    )

    assert 'SimulationMetricsSchema = "soc-sim-metrics/1"' in adapter
    assert "identitySnapshots = _snapshots.Values.ToArray()" in metrics
    assert "OpaqueIdentityRegistrySnapshot == null" in metrics
    assert "!record.Battle.HasOpaqueIdentityAuthority" in metrics
    assert 'accounting = "conservative_owned_bytes_v1"' in metrics
    for field in (
        "authority_count",
        "snapshot_count",
        "active_binding_count",
        "retired_binding_count",
        "issued_binding_count",
        "estimated_owned_bytes",
        "live_authorities",
        "simulation_authorities",
        "snapshots",
    ):
        assert field in metrics
    assert '"conservative_retained_bytes_v2"' in _read(FAIR_BACKEND)
    assert "state.OpaqueIdentityEstimatedOwnedBytes" in _read(FAIR_BACKEND)
    assert "publicIdentitySnapshots = _snapshots.Values.ToArray()" in resources
    assert "!candidate.Battle.HasOpaqueIdentityAuthority" in resources
    assert "liveAuthorities" in resources
    for field in (
        '"opaque_identity_active_bindings"',
        '"opaque_identity_retired_bindings"',
        '"opaque_identity_issued_bindings"',
        '"opaque_identity_estimated_owned_bytes"',
    ):
        assert field in resources


def test_identity_errors_do_not_interpolate_private_material() -> None:
    lifecycle = _read(LIFECYCLE)

    assert '$"' not in lifecycle
    for leaked_expression in (
        "+ internalId",
        "+ reference",
        "+ fingerprint",
        "+ descendantContext",
        "+ creationToken",
        "+ runtimeShape",
    ):
        assert leaked_expression not in lifecycle
    assert (
        "catch\n                    {\n                        registry.Restore(rollback);"
        in lifecycle
    )
    assert "Authoritative opaque identity synchronization failed closed." in lifecycle
