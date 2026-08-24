using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string OpaqueIdentityBirthFingerprintSchema =
            "soc-opaque-identity-birth-fingerprint/1";
        private const string OpaqueIdentityDestinationContextSchema =
            "soc-opaque-identity-destination-context/1";
        private const string OpaqueIdentityRuntimeShapeSchema =
            "soc-opaque-identity-runtime-shape/1";

        /// <summary>
        /// One authoritative registry owner. Live handles may be reconstructed after
        /// reflection-cache invalidation, but all handles for the same manager/container
        /// authority retain this owner until that authority is positively replaced or
        /// disposed. Isolated authorities use an unshared owner and wipe it on unclaim.
        /// </summary>
        private sealed class AuthoritativeOpaqueIdentityOwner : IDisposable
        {
            private readonly object _sync = new object();
            private OpaqueBattleIdentityRegistry _registry;
            private bool _disposed;

            internal readonly object BattleManager;
            internal readonly object AuthorityAnchor;
            internal readonly string BattleIdentifier;
            internal readonly bool LiveAuthority;
            private string _decisionBattleAuthority;
            private string _decisionSimulationLineage;

            internal AuthoritativeOpaqueIdentityOwner(
                object battleManager,
                object authorityAnchor,
                string battleIdentifier,
                OpaqueBattleIdentityRegistry ownedRegistry,
                bool liveAuthority)
            {
                BattleManager = battleManager
                    ?? throw new ArgumentNullException(nameof(battleManager));
                AuthorityAnchor = authorityAnchor
                    ?? throw new ArgumentNullException(nameof(authorityAnchor));
                if (string.IsNullOrWhiteSpace(battleIdentifier)
                    || !string.Equals(
                        battleIdentifier,
                        battleIdentifier.Trim(),
                        StringComparison.Ordinal))
                {
                    throw new ArgumentException(
                        "Opaque identity authority requires an exact battle key.",
                        nameof(battleIdentifier));
                }
                BattleIdentifier = battleIdentifier;
                _registry = ownedRegistry
                    ?? throw new ArgumentNullException(nameof(ownedRegistry));
                LiveAuthority = liveAuthority;
                _decisionBattleAuthority = CreatePrivateDecisionIdentifier("auth_");
                _decisionSimulationLineage = CreatePrivateDecisionIdentifier("lineage_");
            }

            internal OpaqueBattleIdentityRegistry Registry
            {
                get
                {
                    lock (_sync)
                    {
                        if (_disposed)
                            throw new ObjectDisposedException(GetType().FullName);
                        return _registry;
                    }
                }
            }

            internal int ActiveBindingCount => Registry.ActiveBindingCount;
            internal int RetiredBindingCount => Registry.RetiredBindingCount;
            internal int IssuedBindingCount => Registry.IssuedBindingCount;
            internal long EstimatedOwnedBytes => Registry.EstimatedOwnedBytes;
            internal string DecisionBattleAuthority
            {
                get
                {
                    lock (_sync)
                    {
                        if (_disposed)
                            throw new ObjectDisposedException(GetType().FullName);
                        return _decisionBattleAuthority;
                    }
                }
            }
            internal string DecisionSimulationLineage
            {
                get
                {
                    lock (_sync)
                    {
                        if (_disposed)
                            throw new ObjectDisposedException(GetType().FullName);
                        return _decisionSimulationLineage;
                    }
                }
            }
            internal bool IsDisposed
            {
                get
                {
                    lock (_sync) return _disposed;
                }
            }

            public void Dispose()
            {
                lock (_sync)
                {
                    if (_disposed) return;
                    _registry.Dispose();
                    _registry = null;
                    _decisionBattleAuthority = null;
                    _decisionSimulationLineage = null;
                    _disposed = true;
                }
            }

            private static string CreatePrivateDecisionIdentifier(string prefix)
            {
                byte[] bytes = null;
                try
                {
                    bytes = new byte[32];
                    using (var generator = RandomNumberGenerator.Create())
                        generator.GetBytes(bytes);
                    var result = new StringBuilder(prefix, prefix.Length + 64);
                    for (var index = 0; index < bytes.Length; index++)
                        result.Append(bytes[index].ToString("x2"));
                    return result.ToString();
                }
                finally
                {
                    OpaqueBattleIdentityRegistry.WipeForOwner(bytes);
                }
            }
        }

        private readonly List<AuthoritativeOpaqueIdentityOwner>
            _liveOpaqueIdentityAuthorities =
                new List<AuthoritativeOpaqueIdentityOwner>();

        private AuthoritativeOpaqueIdentityOwner GetOrCreateLiveOpaqueIdentityAuthority(
            object battleManager,
            object authorityAnchor,
            string battleIdentifier)
        {
            if (battleManager == null) throw new ArgumentNullException(nameof(battleManager));
            if (authorityAnchor == null) throw new ArgumentNullException(nameof(authorityAnchor));
            if (string.IsNullOrWhiteSpace(battleIdentifier))
                throw new InvalidOperationException(
                    "The authoritative live battle has no exact identity key.");

            var existing = _liveOpaqueIdentityAuthorities.FirstOrDefault(owner =>
                ReferenceEquals(owner.BattleManager, battleManager)
                && ReferenceEquals(owner.AuthorityAnchor, authorityAnchor)
                && string.Equals(
                    owner.BattleIdentifier,
                    battleIdentifier,
                    StringComparison.Ordinal));
            if (existing != null) return existing;

            // A BattleManager exposes one local authoritative container. Observing a
            // different anchor/key positively replaces the old live authority; mere
            // reflection-cache invalidation does not enter this path.
            var superseded = _liveOpaqueIdentityAuthorities
                .Where(owner => ReferenceEquals(owner.BattleManager, battleManager))
                .ToArray();
            foreach (var owner in superseded)
                ReleaseSupersededLiveOpaqueIdentityAuthority(owner);

            var created = new AuthoritativeOpaqueIdentityOwner(
                battleManager,
                authorityAnchor,
                battleIdentifier,
                new OpaqueBattleIdentityRegistry(),
                liveAuthority: true);
            _liveOpaqueIdentityAuthorities.Add(created);
            return created;
        }

        private void ReleaseSupersededLiveOpaqueIdentityAuthority(
            AuthoritativeOpaqueIdentityOwner owner)
        {
            if (owner == null) return;
            var cleanupErrors = new List<Exception>();
            var staleSnapshots = _snapshots
                .Where(pair =>
                    pair.Value != null
                    && string.IsNullOrWhiteSpace(pair.Value.SimulationId)
                    && ReferenceEquals(
                        pair.Value.OwningServerBattleManager,
                        owner.BattleManager)
                    && string.Equals(
                        pair.Value.BattleIdentifier,
                        owner.BattleIdentifier,
                        StringComparison.Ordinal))
                .ToArray();
            foreach (var pair in staleSnapshots)
            {
                try
                {
                    if (pair.Value.HandleDomain == ResourceHandleDomain.LegacySnapshot
                        && IsExactSdkIdentifier(
                            pair.Key,
                            ResourceHandleDomain.LegacySnapshot))
                    {
                        _sdkSnapshotTombstones.Touch(
                            pair.Key,
                            pair.Value.OwnerKey,
                            ResourceHandleDomain.LegacySnapshot);
                    }
                }
                catch (Exception ex)
                {
                    cleanupErrors.Add(ex);
                }
                finally
                {
                    _snapshots.Remove(pair.Key);
                    try { pair.Value.Dispose(); }
                    catch (Exception ex) { cleanupErrors.Add(ex); }
                }
            }
            _liveOpaqueIdentityAuthorities.Remove(owner);
            try { RetireAndDisposeOpaqueIdentityAuthority(owner); }
            catch (Exception ex) { cleanupErrors.Add(ex); }
            if (cleanupErrors.Count != 0)
                throw new AggregateException(
                    "Superseded live authority cleanup reported errors.",
                    cleanupErrors);
        }

        private void ReleaseLiveOpaqueIdentityAuthoritiesForManager(
            object battleManager)
        {
            if (battleManager == null) return;
            var owned = _liveOpaqueIdentityAuthorities
                .Where(owner => ReferenceEquals(owner.BattleManager, battleManager))
                .ToArray();
            var cleanupErrors = new List<Exception>();
            foreach (var owner in owned)
            {
                _liveOpaqueIdentityAuthorities.Remove(owner);
                try { RetireAndDisposeOpaqueIdentityAuthority(owner); }
                catch (Exception ex) { cleanupErrors.Add(ex); }
            }
            if (cleanupErrors.Count != 0)
                throw new AggregateException(
                    "Live authority cleanup reported errors.", cleanupErrors);
        }

        private static AuthoritativeOpaqueIdentityOwner CreateIsolatedOpaqueIdentityAuthority(
            object battleManager,
            object authorityAnchor,
            string battleIdentifier,
            OpaqueBattleIdentityRegistry ownedRegistry)
        {
            try
            {
                var owner = new AuthoritativeOpaqueIdentityOwner(
                    battleManager,
                    authorityAnchor,
                    battleIdentifier,
                    ownedRegistry,
                    liveAuthority: false);
                ownedRegistry = null;
                return owner;
            }
            finally
            {
                if (ownedRegistry != null) ownedRegistry.Dispose();
            }
        }

        private static byte[] CreateOpaqueIdentityDestinationContext(
            string simulationId,
            string creationToken)
        {
            if (string.IsNullOrWhiteSpace(simulationId)
                || string.IsNullOrWhiteSpace(creationToken))
            {
                throw new ArgumentException(
                    "Opaque identity destination context inputs are incomplete.");
            }

            byte[] nonce = null;
            byte[] input = null;
            try
            {
                nonce = new byte[32];
                using (var generator = RandomNumberGenerator.Create())
                    generator.GetBytes(nonce);
                var canonical = new StringBuilder();
                AppendCanonicalHashPart(
                    canonical,
                    "schema",
                    OpaqueIdentityDestinationContextSchema);
                AppendCanonicalHashPart(canonical, "destination", simulationId);
                AppendCanonicalHashPart(canonical, "creation_capability", creationToken);
                AppendCanonicalHashPart(
                    canonical,
                    "one_time_private_claim_nonce",
                    Convert.ToBase64String(nonce));
                input = Encoding.UTF8.GetBytes(canonical.ToString());
                using (var sha = SHA256.Create())
                    return sha.ComputeHash(input);
            }
            finally
            {
                OpaqueBattleIdentityRegistry.WipeForOwner(nonce);
                OpaqueBattleIdentityRegistry.WipeForOwner(input);
            }
        }

        private sealed partial class SnapshotRecord : IDisposable
        {
            private bool _opaqueIdentityDisposed;
            public OpaqueBattleIdentityRegistry.Snapshot OpaqueIdentityRegistrySnapshot;

            public int OpaqueIdentityActiveBindingCount =>
                OpaqueIdentityRegistrySnapshot?.ActiveBindingCount ?? 0;
            public int OpaqueIdentityRetiredBindingCount =>
                OpaqueIdentityRegistrySnapshot?.RetiredBindingCount ?? 0;
            public int OpaqueIdentityIssuedBindingCount =>
                OpaqueIdentityRegistrySnapshot?.IssuedBindingCount ?? 0;
            public long OpaqueIdentityEstimatedOwnedBytes =>
                OpaqueIdentityRegistrySnapshot?.EstimatedOwnedBytes ?? 0L;

            public void Dispose()
            {
                if (_opaqueIdentityDisposed) return;
                OpaqueIdentityRegistrySnapshot?.Dispose();
                OpaqueIdentityRegistrySnapshot = null;
                OwnerKey = null;
                BattleIdentifier = null;
                SimulationId = null;
                OwningServerBattleManager = null;
                StateHash = null;
                EngineStateHash = null;
                Serialized = null;
                UnityRandomState = default(UnityEngine.Random.State);
                SimulationBacteriaRuntime = null;
                _opaqueIdentityDisposed = true;
            }
        }

        private sealed partial class BattleFacadeHandle
        {
            private readonly AuthoritativeOpaqueIdentityOwner _opaqueIdentityAuthority;

            public bool HasOpaqueIdentityAuthority =>
                _opaqueIdentityAuthority != null
                && !_opaqueIdentityAuthority.IsDisposed;

            public int OpaqueIdentityActiveBindingCount =>
                RequireOpaqueIdentityRegistry().ActiveBindingCount;
            public int OpaqueIdentityRetiredBindingCount =>
                RequireOpaqueIdentityRegistry().RetiredBindingCount;
            public int OpaqueIdentityIssuedBindingCount =>
                RequireOpaqueIdentityRegistry().IssuedBindingCount;
            public long OpaqueIdentityEstimatedOwnedBytes =>
                RequireOpaqueIdentityRegistry().EstimatedOwnedBytes;
            public string DecisionBattleAuthority =>
                RequireOpaqueIdentityAuthority().DecisionBattleAuthority;
            public string DecisionSimulationLineage =>
                RequireOpaqueIdentityAuthority().DecisionSimulationLineage;

            public string OpaqueTeamReferenceForInternalId(int internalId) =>
                OpaqueReferenceForActiveInternalId(
                    OpaqueBattleIdentityKind.Team, internalId);
            public string OpaqueTroopReferenceForInternalId(int internalId) =>
                OpaqueReferenceForActiveInternalId(
                    OpaqueBattleIdentityKind.Troop, internalId);
            public string OpaqueCommanderReferenceForInternalId(int internalId) =>
                OpaqueReferenceForActiveInternalId(
                    OpaqueBattleIdentityKind.Commander, internalId);
            public string OpaqueMapEntityReferenceForInternalId(int internalId) =>
                OpaqueReferenceForActiveInternalId(
                    OpaqueBattleIdentityKind.MapEntity, internalId);

            public int ResolveOpaqueTeamReference(string reference) =>
                ResolveOpaqueReference(OpaqueBattleIdentityKind.Team, reference);
            public int ResolveOpaqueTroopReference(string reference) =>
                ResolveOpaqueReference(OpaqueBattleIdentityKind.Troop, reference);
            public int ResolveOpaqueCommanderReference(string reference) =>
                ResolveOpaqueReference(
                    OpaqueBattleIdentityKind.Commander, reference);
            public int ResolveOpaqueMapEntityReference(string reference) =>
                ResolveOpaqueReference(
                    OpaqueBattleIdentityKind.MapEntity, reference);

            public long OpaqueTeamStableOrderOrdinal(string reference) =>
                OpaqueStableOrderOrdinal(OpaqueBattleIdentityKind.Team, reference);
            public long OpaqueTroopStableOrderOrdinal(string reference) =>
                OpaqueStableOrderOrdinal(OpaqueBattleIdentityKind.Troop, reference);
            public long OpaqueCommanderStableOrderOrdinal(string reference) =>
                OpaqueStableOrderOrdinal(
                    OpaqueBattleIdentityKind.Commander, reference);
            public long OpaqueMapEntityStableOrderOrdinal(string reference) =>
                OpaqueStableOrderOrdinal(
                    OpaqueBattleIdentityKind.MapEntity, reference);

            public void DisposeOpaqueIdentityAuthority()
            {
                _opaqueIdentityAuthority?.Dispose();
            }

            public OpaqueBattleIdentityRegistry.Snapshot
                CaptureOpaqueIdentityRegistrySnapshot()
            {
                SynchronizeOpaqueIdentityRegistry();
                return RequireOpaqueIdentityRegistry().CaptureSnapshot();
            }

            public string OpaqueIdentityRegistryStateContribution()
            {
                SynchronizeOpaqueIdentityRegistry();
                var contribution = RequireOpaqueIdentityRegistry()
                    .CanonicalStateContribution();
                try
                {
                    return LowerHex(contribution);
                }
                finally
                {
                    OpaqueBattleIdentityRegistry.WipeForOwner(contribution);
                }
            }

            public void RestoreOpaqueIdentityRegistry(
                OpaqueBattleIdentityRegistry.Snapshot snapshot)
            {
                if (snapshot == null)
                    throw new InvalidOperationException(
                        "Complete EngineState is missing opaque identity state.");
                RequireOpaqueIdentityRegistry().Restore(snapshot);
            }

            public OpaqueBattleIdentityRegistry ForkOpaqueIdentityRegistry(
                byte[] descendantContext)
            {
                SynchronizeOpaqueIdentityRegistry();
                return RequireOpaqueIdentityRegistry().ForkDescendant(
                    descendantContext);
            }

            public bool OpaqueIdentityInheritedBindingsMatch(
                OpaqueBattleIdentityRegistry.Snapshot ancestor)
            {
                if (ancestor == null) return false;
                SynchronizeOpaqueIdentityRegistry();
                return RequireOpaqueIdentityRegistry()
                    .InheritedBindingsMatch(ancestor);
            }

            private string OpaqueReferenceForActiveInternalId(
                OpaqueBattleIdentityKind expectedKind,
                int internalId)
            {
                SynchronizeOpaqueIdentityRegistry();
                return RequireOpaqueIdentityRegistry()
                    .ReferenceForActiveInternalId(expectedKind, internalId);
            }

            private int ResolveOpaqueReference(
                OpaqueBattleIdentityKind expectedKind,
                string reference)
            {
                SynchronizeOpaqueIdentityRegistry();
                return RequireOpaqueIdentityRegistry().ResolveActive(
                    expectedKind, reference);
            }

            private long OpaqueStableOrderOrdinal(
                OpaqueBattleIdentityKind expectedKind,
                string reference)
            {
                SynchronizeOpaqueIdentityRegistry();
                return RequireOpaqueIdentityRegistry().StablePublicOrderOrdinal(
                    expectedKind, reference);
            }

            private OpaqueBattleIdentityRegistry RequireOpaqueIdentityRegistry()
            {
                return RequireOpaqueIdentityAuthority().Registry;
            }

            private AuthoritativeOpaqueIdentityOwner RequireOpaqueIdentityAuthority()
            {
                if (_opaqueIdentityAuthority == null ||
                    _opaqueIdentityAuthority.IsDisposed)
                    throw new InvalidOperationException(
                        "Authoritative server battle identity state is unavailable.");
                return _opaqueIdentityAuthority;
            }

            private void SynchronizeOpaqueIdentityRegistry()
            {
                var registry = RequireOpaqueIdentityRegistry();
                using (var rollback = registry.CaptureSnapshot())
                {
                    try
                    {
                        var runtimeShape = OpaqueIdentityRuntimeShapeFingerprint();
                        var teams = CaptureOpaqueBirthFingerprints(
                            OpaqueBattleIdentityKind.Team,
                            TryMember(Teams, "All"),
                            runtimeShape);
                        var troops = CaptureOpaqueBirthFingerprints(
                            OpaqueBattleIdentityKind.Troop,
                            TryMember(Troops, "All"),
                            runtimeShape);
                        var commanders = CaptureOpaqueBirthFingerprints(
                            OpaqueBattleIdentityKind.Commander,
                            TryMember(Commanders, "All"),
                            runtimeShape);
                        var mapEntities = CaptureOpaqueBirthFingerprints(
                            OpaqueBattleIdentityKind.MapEntity,
                            TryMember(MapEntities, "AllStates"),
                            runtimeShape);

                        ReconcileOpaqueKind(registry, OpaqueBattleIdentityKind.Team, teams);
                        ReconcileOpaqueKind(registry, OpaqueBattleIdentityKind.Troop, troops);
                        ReconcileOpaqueKind(
                            registry,
                            OpaqueBattleIdentityKind.Commander,
                            commanders);
                        ReconcileOpaqueKind(
                            registry,
                            OpaqueBattleIdentityKind.MapEntity,
                            mapEntities);

                        // Force full cryptographic state validation before committing
                        // the synchronization transaction.
                        var contribution = registry.CanonicalStateContribution();
                        OpaqueBattleIdentityRegistry.WipeForOwner(contribution);
                    }
                    catch
                    {
                        registry.Restore(rollback);
                        throw new InvalidOperationException(
                            "Authoritative opaque identity synchronization failed closed.");
                    }
                }
            }

            private Dictionary<int, string> CaptureOpaqueBirthFingerprints(
                OpaqueBattleIdentityKind kind,
                object collection,
                string runtimeShape)
            {
                if (collection == null || !(collection is IEnumerable))
                    throw new InvalidOperationException(
                        "Authoritative identity collection shape is unavailable.");

                var result = new Dictionary<int, string>();
                foreach (var item in Enumerate(collection))
                {
                    if (item == null)
                        throw new InvalidOperationException(
                            "Authoritative identity collection contains a null state.");
                    var id = FirstInt(item, "Id", "TeamId", "TeamID");
                    if (!id.HasValue || id.Value < 0)
                        throw new InvalidOperationException(
                            "Authoritative identity state has no valid internal identity.");

                    string[] discriminators;
                    switch (kind)
                    {
                        case OpaqueBattleIdentityKind.Team:
                        {
                            var faction = FirstInt(item, "FactionIndex");
                            var role = id.Value == AttackingTeamId
                                ? "attacker"
                                : id.Value == DefendingTeamId
                                    ? "defender"
                                    : null;
                            if (!faction.HasValue || role == null)
                                throw new InvalidOperationException(
                                    "Authoritative team birth shape is incomplete.");
                            discriminators = new[]
                            {
                                faction.Value.ToString(System.Globalization.CultureInfo.InvariantCulture),
                                role
                            };
                            break;
                        }
                        case OpaqueBattleIdentityKind.Troop:
                        {
                            var reference = TryMember(item, "Reference");
                            var faction = FirstInt(reference, "FactionIndex");
                            var unit = FirstInt(reference, "UnitIndex");
                            var upgrade = StableIdentifier(
                                TryMember(reference, "UpgradeType"));
                            if (!faction.HasValue || !unit.HasValue
                                || string.IsNullOrWhiteSpace(upgrade))
                            {
                                throw new InvalidOperationException(
                                    "Authoritative troop birth shape is incomplete.");
                            }
                            discriminators = new[]
                            {
                                faction.Value.ToString(System.Globalization.CultureInfo.InvariantCulture),
                                unit.Value.ToString(System.Globalization.CultureInfo.InvariantCulture),
                                upgrade
                            };
                            break;
                        }
                        case OpaqueBattleIdentityKind.Commander:
                        {
                            var reference = ExactCommanderReferenceName(
                                TryMember(item, "Reference"));
                            var faction = FirstInt(
                                item,
                                "TeamFactionIndex",
                                "DefinitionFactionIndex");
                            if (string.IsNullOrWhiteSpace(reference)
                                || !faction.HasValue)
                            {
                                throw new InvalidOperationException(
                                    "Authoritative commander birth shape is incomplete.");
                            }
                            discriminators = new[]
                            {
                                reference,
                                faction.Value.ToString(System.Globalization.CultureInfo.InvariantCulture)
                            };
                            break;
                        }
                        case OpaqueBattleIdentityKind.MapEntity:
                        {
                            var blueprint = FirstInt(item, "BlueprintId");
                            if (!blueprint.HasValue || blueprint.Value < 0)
                                throw new InvalidOperationException(
                                    "Authoritative map-entity birth shape is incomplete.");
                            discriminators = new[]
                            {
                                blueprint.Value.ToString(System.Globalization.CultureInfo.InvariantCulture)
                            };
                            break;
                        }
                        default:
                            throw new InvalidOperationException(
                                "Authoritative opaque identity kind is unsupported.");
                    }

                    var canonical = new StringBuilder();
                    AppendCanonicalHashPart(
                        canonical,
                        "schema",
                        OpaqueIdentityBirthFingerprintSchema);
                    AppendCanonicalHashPart(canonical, "runtime_shape", runtimeShape);
                    AppendCanonicalHashPart(canonical, "kind", kind.ToString());
                    AppendCanonicalHashPart(
                        canonical,
                        "internal_id",
                        id.Value.ToString(System.Globalization.CultureInfo.InvariantCulture));
                    for (var index = 0; index < discriminators.Length; index++)
                    {
                        AppendCanonicalHashPart(
                            canonical,
                            "definition_" + index.ToString(
                                System.Globalization.CultureInfo.InvariantCulture),
                            discriminators[index]);
                    }
                    if (!result.TryAdd(id.Value, Sha256(canonical.ToString())))
                        throw new InvalidOperationException(
                            "Authoritative identity collection contains a duplicate identity.");
                }
                return result;
            }

            private static void ReconcileOpaqueKind(
                OpaqueBattleIdentityRegistry registry,
                OpaqueBattleIdentityKind kind,
                Dictionary<int, string> current)
            {
                foreach (var pair in current.OrderBy(pair => pair.Key))
                    registry.Bind(kind, pair.Key, pair.Value);
                foreach (var retiredId in registry.ActiveInternalIds(kind)
                             .Where(id => !current.ContainsKey(id))
                             .OrderBy(id => id))
                {
                    registry.Retire(kind, retiredId);
                }
            }

            private string OpaqueIdentityRuntimeShapeFingerprint()
            {
                var stateType = State?.GetType();
                var troopType = Troops?.GetType();
                var mapEntityType = MapEntities?.GetType();
                if (stateType == null || troopType == null || mapEntityType == null
                    || !string.Equals(stateType.Name, "BattleState", StringComparison.Ordinal)
                    || !string.Equals(
                        troopType.Name,
                        "ServerBattleTroopFacade",
                        StringComparison.Ordinal)
                    || !string.Equals(
                        mapEntityType.Name,
                        "ServerMapEntityManager",
                        StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Opaque identity runtime ownership types do not match the qualified shape.");
                }

                const BindingFlags flags = BindingFlags.Instance
                                           | BindingFlags.Public
                                           | BindingFlags.NonPublic;
                var highestId = stateType.GetField("_highestChildId", flags);
                var generateId = stateType.GetMethod(
                    "GenerateUniqueId",
                    flags,
                    null,
                    Type.EmptyTypes,
                    null);
                var beforeSerialize = stateType.GetMethod(
                    "OnBeforeSerialize",
                    flags,
                    null,
                    Type.EmptyTypes,
                    null);
                var troopCreates = troopType.GetMethods(flags)
                    .Where(method => string.Equals(
                        method.Name,
                        "Create",
                        StringComparison.Ordinal))
                    .ToArray();
                var mapCreates = mapEntityType.GetMethods(flags)
                    .Where(method => string.Equals(
                        method.Name,
                        "CreateState",
                        StringComparison.Ordinal))
                    .ToArray();
                if (highestId == null || highestId.FieldType != typeof(int)
                    || generateId == null || generateId.ReturnType != typeof(int)
                    || beforeSerialize == null || beforeSerialize.ReturnType != typeof(void)
                    || troopCreates.Length == 0 || mapCreates.Length == 0)
                {
                    throw new InvalidOperationException(
                        "Opaque identity ID-provider method shape does not match the qualified contract.");
                }

                var members = new List<MemberInfo>
                {
                    highestId,
                    generateId,
                    beforeSerialize
                };
                members.AddRange(troopCreates);
                members.AddRange(mapCreates);
                var canonical = new StringBuilder();
                AppendCanonicalHashPart(
                    canonical,
                    "schema",
                    OpaqueIdentityRuntimeShapeSchema);
                foreach (var type in new[] { stateType, troopType, mapEntityType }
                             .OrderBy(type => type.AssemblyQualifiedName, StringComparer.Ordinal))
                {
                    AppendCanonicalHashPart(
                        canonical,
                        "type",
                        type.AssemblyQualifiedName);
                    AppendCanonicalHashPart(
                        canonical,
                        "mvid",
                        type.Module.ModuleVersionId.ToString("D"));
                }
                foreach (var member in members
                             .OrderBy(
                                 member => member.DeclaringType?.AssemblyQualifiedName,
                                 StringComparer.Ordinal)
                             .ThenBy(member => member.Name, StringComparer.Ordinal)
                             .ThenBy(member => member.MetadataToken))
                {
                    AppendCanonicalHashPart(
                        canonical,
                        "member",
                        OpaqueIdentityMemberDescriptor(member));
                }
                return Sha256(canonical.ToString());
            }

            private static string OpaqueIdentityMemberDescriptor(MemberInfo member)
            {
                if (member is FieldInfo field)
                {
                    return (field.DeclaringType?.AssemblyQualifiedName ?? string.Empty)
                           + "::field::" + field.Name + "::"
                           + (field.FieldType.AssemblyQualifiedName ?? string.Empty)
                           + "::" + field.MetadataToken.ToString(
                               System.Globalization.CultureInfo.InvariantCulture);
                }
                if (member is MethodInfo method)
                {
                    return (method.DeclaringType?.AssemblyQualifiedName ?? string.Empty)
                           + "::method::" + method.Name + "::"
                           + (method.ReturnType.AssemblyQualifiedName ?? string.Empty)
                           + "::" + string.Join(
                               ",",
                               method.GetParameters().Select(parameter =>
                                   parameter.ParameterType.AssemblyQualifiedName
                                   ?? string.Empty))
                           + "::" + method.MetadataToken.ToString(
                               System.Globalization.CultureInfo.InvariantCulture);
                }
                throw new InvalidOperationException(
                    "Opaque identity runtime member kind is unsupported.");
            }

            private static string LowerHex(byte[] bytes)
            {
                if (bytes == null) throw new ArgumentNullException(nameof(bytes));
                var result = new StringBuilder(bytes.Length * 2);
                foreach (var value in bytes)
                    result.Append(value.ToString("x2"));
                return result.ToString();
            }
        }
    }
}
