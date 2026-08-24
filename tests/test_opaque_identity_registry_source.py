from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bridge/SocRlBridge/Game/OpaqueBattleIdentityRegistry.cs"


def _source() -> str:
    return SOURCE.read_text(encoding="utf-8")


def _method(source: str, signature: str, next_signature: str) -> str:
    start = source.index(signature)
    end = source.index(next_signature, start)
    return source[start:end]


def test_key_and_reference_derivation_use_only_standard_independent_crypto() -> None:
    source = _source()

    for domain in (
        "combatgod.opaque-battle-identity/root/v1",
        "combatgod.opaque-battle-identity/reference/v1",
        "combatgod.opaque-battle-identity/descendant/v1",
        "combatgod.opaque-battle-identity/state-contribution/v1",
    ):
        assert domain in source
    assert "RandomNumberGenerator.Create()" in source
    assert "HMACSHA256" in source
    assert "SHA256.Create()" in source
    for forbidden in (
        "UnityEngine",
        "BattleRandom",
        "System.Random",
        "new Random(",
        "state_hash",
        "EngineStateHash",
    ):
        assert forbidden not in source


def test_each_kind_owns_separate_forward_reverse_generation_and_tombstone_state() -> None:
    source = _source()

    for state in ("Teams", "Troops", "Commanders", "MapEntities"):
        assert f"internal readonly KindState {state};" in source
    for index in (
        "ActiveByInternalId",
        "ActiveByReference",
        "RetiredByReference",
        "LatestGenerationByInternalId",
    ):
        assert index in source
    for wrapper in (
        "BindTeam",
        "BindTroop",
        "BindCommander",
        "BindMapEntity",
        "ResolveTeam",
        "ResolveTroop",
        "ResolveCommander",
        "ResolveMapEntity",
        "RetireTeam",
        "RetireTroop",
        "RetireCommander",
        "RetireMapEntity",
    ):
        assert f" {wrapper}(" in source


def test_birth_fingerprint_is_exact_lowercase_fixed_work_and_cannot_rebind_active() -> None:
    source = _source()
    bind = _method(
        source,
        "internal string Bind(",
        "internal int ResolveActive(",
    )

    assert "value.Length != BirthFingerprintBytes * 2" in source
    assert "LowerHexNibble" in source
    assert "value >= 'a' && value <= 'f'" in source
    assert "value >= 'A' && value <= 'F'" not in source
    assert "FixedTimeEquals(" in bind
    assert "Opaque battle identity is already active." in bind
    assert "existing.Reference" in bind
    assert "Math.Max(left.Length, right.Length)" in source


def test_retirement_tombstones_refs_and_reuse_consumes_a_new_generation() -> None:
    source = _source()
    retire = _method(
        source,
        "internal bool Retire(",
        "internal long StablePublicOrderOrdinal(",
    )
    generation = _method(
        source,
        "private static long NextGeneration(",
        "private static AllocationResult AllocateReference(",
    )

    assert "RetiredByReference.TryAdd" in retire
    assert "ActiveByInternalId.Remove" in retire
    assert "ActiveByReference.Remove" in retire
    assert "BirthFingerprint = CloneBytes(binding.BirthFingerprint)" in retire
    assert "BirthDomain = CloneBytes(binding.BirthDomain)" in retire
    assert "CollisionAttempt = binding.CollisionAttempt" in retire
    assert "LatestGenerationByInternalId" in generation
    assert "checked(latest + 1L)" in generation
    assert "RetiredByReference.ContainsKey(reference)" in source


def test_resolution_rejects_wrong_kind_unknown_and_tombstoned_refs_before_id_return() -> None:
    source = _source()
    resolve = _method(
        source,
        "internal int ResolveActive(",
        "internal bool Retire(",
    )

    syntax = resolve.index("RequireCanonicalReference(reference, expectedKind)")
    kind_state = resolve.index("_state.ForKind(expectedKind)")
    active_lookup = resolve.index("ActiveByReference.TryGetValue")
    forward_lookup = resolve.index("ActiveByInternalId.TryGetValue")
    result = resolve.index("return binding.InternalId")
    assert syntax < kind_state < active_lookup < forward_lookup < result
    assert "RetiredByReference" not in resolve
    assert "binding.Kind != expectedKind" in resolve
    assert "!binding.Active" in resolve
    assert "ReferenceEquals(binding, forward)" in resolve


def test_active_internal_id_lookup_returns_only_a_kind_checked_reverse_proven_ref() -> None:
    source = _source()
    lookup = _method(
        source,
        "internal string ReferenceForActiveInternalId(",
        "internal bool Retire(",
    )

    assert "RequireInternalId(internalId)" in lookup
    assert "_state.ForKind(expectedKind)" in lookup
    assert "ActiveByInternalId.TryGetValue" in lookup
    assert "binding.Kind != expectedKind" in lookup
    assert "ActiveByReference.TryGetValue" in lookup
    assert "ReferenceEquals(binding, reverse)" in lookup
    assert "RequireCanonicalReference(binding.Reference, expectedKind)" in lookup
    assert lookup.index("RequireCanonicalReference") < lookup.index(
        "return binding.Reference"
    )
    assert "return kindState" not in lookup
    assert "return _state" not in lookup


def test_private_stable_ordinal_requires_both_active_indices_to_agree() -> None:
    source = _source()
    ordinal = _method(
        source,
        "internal long StablePublicOrderOrdinal(",
        "internal int[] ActiveInternalIds(",
    )

    assert "RequireCanonicalReference(reference, expectedKind)" in ordinal
    assert "ActiveByReference.TryGetValue" in ordinal
    assert "binding.Kind != expectedKind" in ordinal
    assert "ActiveByInternalId.TryGetValue" in ordinal
    assert "ReferenceEquals(binding, forward)" in ordinal
    assert "return binding.AllocationOrdinal" in ordinal


def test_collision_attempt_is_bounded_persisted_and_cryptographically_revalidated() -> None:
    source = _source()
    allocate = _method(
        source,
        "private static AllocationResult AllocateReference(",
        "private static bool ReferenceWasIssued(",
    )
    validate = _method(
        source,
        "private static void ValidateKindState(",
        "private static void ObserveGeneration(",
    )

    assert "retry < MaxCollisionAttempts" in allocate
    assert "CollisionAttempt = retry" in allocate
    assert "collision retry limit was reached" in allocate
    assert source.count("internal int CollisionAttempt;") == 3
    assert source.count("CollisionAttempt = CollisionAttempt") == 2
    assert "WriteInt32BigEndian(stream, binding.CollisionAttempt)" in source
    assert validate.count("ReferenceMatchesDerivation(") == 2
    assert validate.count("CollisionAttempt >= MaxCollisionAttempts") == 2
    assert "birthDomain" in source
    assert "FixedTimeAsciiEquals(reference, expected)" in source


def test_capacity_checks_fail_closed_without_tombstone_eviction() -> None:
    source = _source()
    bind = _method(
        source,
        "internal string Bind(",
        "internal int ResolveActive(",
    )
    retire = _method(
        source,
        "internal bool Retire(",
        "internal long StablePublicOrderOrdinal(",
    )

    assert "MaxActiveBindingsPerKind" in bind
    assert "MaxTotalIssuedBindings" in bind
    assert "MaxRetiredBindingsPerKind" in retire
    assert "registry capacity is exhausted" in bind
    assert "registry capacity is exhausted" in retire
    assert "RetiredByReference.Remove" not in source
    assert "Evict" not in source
    assert "state.NextAllocationOrdinal != TotalIssuedBindings(state)" in source


def test_registry_and_snapshot_expose_only_aggregate_owned_resource_metrics() -> None:
    source = _source()
    snapshot_start = source.index("internal sealed class Snapshot")
    snapshot_first_sync = source.index(
        "private readonly object _sync", snapshot_start
    )
    snapshot_end = source.index(
        "private readonly object _sync", snapshot_first_sync + 1
    )
    snapshot = source[snapshot_start:snapshot_end]
    registry_metrics = source[snapshot_end : source.index("internal string BindTeam")]

    for surface in (snapshot, registry_metrics):
        assert "internal int ActiveBindingCount" in surface
        assert "internal int RetiredBindingCount" in surface
        assert "internal int IssuedBindingCount" in surface
        assert "internal long EstimatedOwnedBytes" in surface
        assert "CountActiveBindings(_state)" in surface
        assert "CountRetiredBindings(_state)" in surface
        assert "CountIssuedBindings(_state)" in surface
        assert "EstimateOwnedBytes(_state)" in surface

    estimate = _method(
        source,
        "private static long EstimateOwnedBytes(",
        "private static long IssuedBindings(",
    )
    assert "EstimatedRegistryBaseBytes" in estimate
    assert "EstimatedBytesPerIssuedBinding" in estimate
    assert "CountIssuedBindings(state)" in estimate
    assert "checked(" in estimate
    assert "high-water dictionary capacity" in estimate
    for forbidden in (
        "InternalId",
        "Reference",
        "KindLabel",
        "BirthFingerprint",
        "BirthDomain",
        "SecretKey",
    ):
        assert forbidden not in estimate


def test_snapshot_clone_and_restore_are_deep_and_ownership_safe() -> None:
    source = _source()
    snapshot_start = source.index("internal sealed class Snapshot")
    snapshot_first_sync = source.index(
        "private readonly object _sync", snapshot_start
    )
    snapshot_end = source.index(
        "private readonly object _sync", snapshot_first_sync + 1
    )
    snapshot = source[snapshot_start:snapshot_end]
    restore = _method(
        source,
        "internal void Restore(Snapshot snapshot)",
        "internal OpaqueBattleIdentityRegistry ForkDescendant(",
    )

    assert "_state = source.DeepClone()" in snapshot
    assert "return new Snapshot(_state)" in snapshot
    assert "return _state.DeepClone()" in snapshot
    assert "_state.DisposeSecrets()" in snapshot
    assert "snapshot.CopyState()" in restore
    assert "_state = replacement" in restore
    assert "previous.DisposeSecrets()" in restore
    assert "CloneBytes(BirthFingerprint)" in source
    assert "CloneBytes(BirthDomain)" in source
    assert "AddUnique(clone.ActiveByInternalId" in source
    assert "AddUnique(clone.ActiveByReference" in source
    assert "clone.RetiredByReference" in source
    assert "AddUnique(" in source


def test_descendant_forks_preserve_inherited_maps_but_separate_future_refs() -> None:
    source = _source()
    mutable_registry = source[source.index("internal void Restore(Snapshot snapshot)") :]
    fork = _method(
        mutable_registry,
        "internal OpaqueBattleIdentityRegistry ForkDescendant(",
        "internal bool InheritedBindingsMatch(",
    )
    derive = _method(
        source,
        "private static byte[] DeriveDescendantAllocationDomain(",
        "private static bool ReferenceMatchesDerivation(",
    )

    assert "descendantContext.Length != DescendantContextBytes" in fork
    assert "localContext = CloneBytes(descendantContext)" in fork
    assert "Wipe(localContext)" in fork
    assert "childState = _state.DeepClone()" in fork
    assert "childState.AllocationDomain = descendantDomain" in fork
    assert "NextDescendantOrdinal" not in source
    assert re.search(r"_state\.[A-Za-z0-9_]+\s*=", fork) is None
    assert "Bind(" not in fork
    assert "Retire(" not in fork
    assert "Frames(label, parentDomain, descendantContext)" in derive
    assert "RandomNumberGenerator" not in derive
    assert "allocationDomain" in _method(
        source,
        "private static string DeriveReference(",
        "private static byte[] DeriveRootAllocationDomain(",
    )
    assert "BirthDomain = CloneBytes(_state.AllocationDomain)" in source


def test_canonical_contribution_covers_every_future_affecting_field_and_index() -> None:
    source = _source()
    contribution = _method(
        source,
        "private static byte[] ComputeCanonicalStateContribution(",
        "private static void WriteCanonicalKindState(",
    )
    kind_state = _method(
        source,
        "private static void WriteCanonicalKindState(",
        "private static void WriteActiveBinding(",
    )
    active = _method(
        source,
        "private static void WriteActiveBinding(",
        "private static void WriteRetiredBinding(",
    )
    retired = _method(
        source,
        "private static void WriteRetiredBinding(",
        "private static void ValidateState(",
    )

    for expected in (
        "state.SecretKey",
        "state.AllocationDomain",
        "state.NextAllocationOrdinal",
        "state.Teams",
        "state.Troops",
        "state.Commanders",
        "state.MapEntities",
    ):
        assert expected in contribution
    for expected in (
        "ActiveByInternalId",
        "ActiveByReference",
        "RetiredByReference",
        "LatestGenerationByInternalId",
    ):
        assert expected in kind_state
    for field in (
        "Kind",
        "InternalId",
        "Reference",
        "BirthFingerprint",
        "BirthDomain",
        "Generation",
        "AllocationOrdinal",
        "CollisionAttempt",
    ):
        assert f"binding.{field}" in active
        assert f"binding.{field}" in retired
    assert "SHA256.Create()" in contribution


def test_disposal_wipes_every_owned_secret_copy_and_clears_indices() -> None:
    source = _source()

    assert "Wipe(SecretKey)" in source
    assert "Wipe(AllocationDomain)" in source
    assert source.count("Wipe(BirthFingerprint)") == 2
    assert source.count("Wipe(BirthDomain)") == 2
    assert "System.Threading.Volatile.Write" in source
    for index in (
        "ActiveByInternalId.Clear()",
        "ActiveByReference.Clear()",
        "RetiredByReference.Clear()",
        "LatestGenerationByInternalId.Clear()",
    ):
        assert index in source
    assert "previous.DisposeSecrets()" in source


def test_errors_never_interpolate_or_concatenate_sensitive_values() -> None:
    source = _source()

    assert '$"' not in source
    for value in (
        "internalId",
        "reference",
        "birthFingerprint",
        "SecretKey",
        "BirthFingerprint",
        "BirthDomain",
        "descendantContext",
    ):
        assert re.search(
            rf"throw[\s\S]{{0,300}}\+\s*{re.escape(value)}\b", source
        ) is None
        assert re.search(
            rf"throw[\s\S]{{0,300}}string\.Format\([^;]*\b{re.escape(value)}\b",
            source,
        ) is None
    assert "Opaque battle identity is unavailable." in source
    assert "Opaque battle identity registry state is invalid." in source
