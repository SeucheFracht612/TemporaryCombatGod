using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;

namespace SocRlBridge.Game
{
    internal enum OpaqueBattleIdentityKind
    {
        Team,
        Troop,
        Commander,
        MapEntity
    }

    /// <summary>
    /// Private battle-lineage mapping between SoC integer identities and opaque refs.
    ///
    /// Reference material comes only from this registry's OS-generated secret key,
    /// domain, monotonically consumed private coordinates, kind, generation, and an
    /// exact SHA-256 birth fingerprint.  It is independent from all game RNG streams.
    /// References and allocation ordinals are coordination data, never model features.
    /// </summary>
    internal sealed class OpaqueBattleIdentityRegistry : IDisposable
    {
        internal const string TeamPrefix = "tm_";
        internal const string TroopPrefix = "tr_";
        internal const string CommanderPrefix = "cmd_";
        internal const string MapEntityPrefix = "ent_";
        internal const int SecretKeyBytes = 32;
        internal const int DescendantContextBytes = 32;
        internal const int BirthFingerprintBytes = 32;
        internal const int ReferencePayloadBytes = 16;
        internal const int ReferencePayloadCharacters = 22;
        internal const int MaxCollisionAttempts = 32;
        internal const int MaxActiveBindingsPerKind = 65536;
        internal const int MaxRetiredBindingsPerKind = 262144;
        internal const int MaxTotalIssuedBindings = 524288;

        private const long EstimatedRegistryBaseBytes = 4096L;
        private const long EstimatedBytesPerIssuedBinding = 2048L;

        private const string RootDomain =
            "combatgod.opaque-battle-identity/root/v1";
        private const string ReferenceDomain =
            "combatgod.opaque-battle-identity/reference/v1";
        private const string DescendantDomain =
            "combatgod.opaque-battle-identity/descendant/v1";
        private const string StateContributionDomain =
            "combatgod.opaque-battle-identity/state-contribution/v1";

        internal sealed class ActiveBinding
        {
            internal OpaqueBattleIdentityKind Kind;
            internal int InternalId;
            internal string Reference;
            internal byte[] BirthFingerprint;
            internal byte[] BirthDomain;
            internal long Generation;
            internal long AllocationOrdinal;
            internal int CollisionAttempt;
            internal bool Active;

            internal ActiveBinding DeepClone()
            {
                return new ActiveBinding
                {
                    Kind = Kind,
                    InternalId = InternalId,
                    Reference = Reference,
                    BirthFingerprint = CloneBytes(BirthFingerprint),
                    BirthDomain = CloneBytes(BirthDomain),
                    Generation = Generation,
                    AllocationOrdinal = AllocationOrdinal,
                    CollisionAttempt = CollisionAttempt,
                    Active = Active
                };
            }

            internal void DisposeSecret()
            {
                Wipe(BirthFingerprint);
                Wipe(BirthDomain);
                BirthFingerprint = null;
                BirthDomain = null;
                Active = false;
            }
        }

        internal sealed class RetiredBinding
        {
            internal OpaqueBattleIdentityKind Kind;
            internal int InternalId;
            internal string Reference;
            internal byte[] BirthFingerprint;
            internal byte[] BirthDomain;
            internal long Generation;
            internal long AllocationOrdinal;
            internal int CollisionAttempt;

            internal RetiredBinding DeepClone()
            {
                return new RetiredBinding
                {
                    Kind = Kind,
                    InternalId = InternalId,
                    Reference = Reference,
                    BirthFingerprint = CloneBytes(BirthFingerprint),
                    BirthDomain = CloneBytes(BirthDomain),
                    Generation = Generation,
                    AllocationOrdinal = AllocationOrdinal,
                    CollisionAttempt = CollisionAttempt
                };
            }

            internal void DisposeSecret()
            {
                Wipe(BirthFingerprint);
                Wipe(BirthDomain);
                BirthFingerprint = null;
                BirthDomain = null;
            }
        }

        private sealed class AllocationResult
        {
            internal string Reference;
            internal int CollisionAttempt;
        }

        internal sealed class KindState
        {
            internal readonly OpaqueBattleIdentityKind Kind;
            internal readonly Dictionary<int, ActiveBinding> ActiveByInternalId;
            internal readonly Dictionary<string, ActiveBinding> ActiveByReference;
            internal readonly Dictionary<string, RetiredBinding> RetiredByReference;
            internal readonly Dictionary<int, long> LatestGenerationByInternalId;

            internal KindState(OpaqueBattleIdentityKind kind)
            {
                Kind = kind;
                ActiveByInternalId = new Dictionary<int, ActiveBinding>();
                ActiveByReference = new Dictionary<string, ActiveBinding>(
                    StringComparer.Ordinal);
                RetiredByReference = new Dictionary<string, RetiredBinding>(
                    StringComparer.Ordinal);
                LatestGenerationByInternalId = new Dictionary<int, long>();
            }

            internal KindState DeepClone()
            {
                var clone = new KindState(Kind);
                try
                {
                    foreach (var pair in ActiveByInternalId)
                    {
                        var binding = pair.Value.DeepClone();
                        AddUnique(clone.ActiveByInternalId, pair.Key, binding);
                        AddUnique(clone.ActiveByReference, binding.Reference, binding);
                    }
                    foreach (var pair in RetiredByReference)
                        AddUnique(
                            clone.RetiredByReference,
                            pair.Key,
                            pair.Value.DeepClone());
                    foreach (var pair in LatestGenerationByInternalId)
                        AddUnique(
                            clone.LatestGenerationByInternalId,
                            pair.Key,
                            pair.Value);
                    return clone;
                }
                catch
                {
                    clone.DisposeSecrets();
                    throw;
                }
            }

            internal void DisposeSecrets()
            {
                foreach (var binding in ActiveByInternalId.Values)
                    binding.DisposeSecret();
                foreach (var tombstone in RetiredByReference.Values)
                    tombstone.DisposeSecret();
                ActiveByInternalId.Clear();
                ActiveByReference.Clear();
                RetiredByReference.Clear();
                LatestGenerationByInternalId.Clear();
            }
        }

        internal sealed class RegistryState
        {
            internal byte[] SecretKey;
            internal byte[] AllocationDomain;
            internal long NextAllocationOrdinal;
            internal readonly KindState Teams;
            internal readonly KindState Troops;
            internal readonly KindState Commanders;
            internal readonly KindState MapEntities;

            internal RegistryState(byte[] secretKey, byte[] allocationDomain)
            {
                SecretKey = secretKey;
                AllocationDomain = allocationDomain;
                Teams = new KindState(OpaqueBattleIdentityKind.Team);
                Troops = new KindState(OpaqueBattleIdentityKind.Troop);
                Commanders = new KindState(OpaqueBattleIdentityKind.Commander);
                MapEntities = new KindState(OpaqueBattleIdentityKind.MapEntity);
            }

            internal static RegistryState CreateRoot()
            {
                byte[] key = null;
                byte[] domain = null;
                try
                {
                    key = new byte[SecretKeyBytes];
                    using (var generator = RandomNumberGenerator.Create())
                        generator.GetBytes(key);
                    domain = DeriveRootAllocationDomain(key);
                    var result = new RegistryState(key, domain);
                    key = null;
                    domain = null;
                    return result;
                }
                finally
                {
                    Wipe(key);
                    Wipe(domain);
                }
            }

            internal KindState ForKind(OpaqueBattleIdentityKind kind)
            {
                switch (kind)
                {
                    case OpaqueBattleIdentityKind.Team:
                        return Teams;
                    case OpaqueBattleIdentityKind.Troop:
                        return Troops;
                    case OpaqueBattleIdentityKind.Commander:
                        return Commanders;
                    case OpaqueBattleIdentityKind.MapEntity:
                        return MapEntities;
                    default:
                        throw new ArgumentException(
                            "Opaque battle identity kind is unsupported.",
                            nameof(kind));
                }
            }

            internal RegistryState DeepClone()
            {
                byte[] key = null;
                byte[] domain = null;
                RegistryState clone = null;
                try
                {
                    key = CloneBytes(SecretKey);
                    domain = CloneBytes(AllocationDomain);
                    clone = new RegistryState(key, domain)
                    {
                        NextAllocationOrdinal = NextAllocationOrdinal
                    };
                    key = null;
                    domain = null;
                    CopyKindState(Teams, clone.Teams);
                    CopyKindState(Troops, clone.Troops);
                    CopyKindState(Commanders, clone.Commanders);
                    CopyKindState(MapEntities, clone.MapEntities);
                    var result = clone;
                    clone = null;
                    return result;
                }
                finally
                {
                    Wipe(key);
                    Wipe(domain);
                    if (clone != null) clone.DisposeSecrets();
                }
            }

            internal void DisposeSecrets()
            {
                Wipe(SecretKey);
                Wipe(AllocationDomain);
                SecretKey = null;
                AllocationDomain = null;
                Teams.DisposeSecrets();
                Troops.DisposeSecrets();
                Commanders.DisposeSecrets();
                MapEntities.DisposeSecrets();
                NextAllocationOrdinal = 0;
            }

            private static void CopyKindState(KindState source, KindState target)
            {
                var clone = source.DeepClone();
                try
                {
                    foreach (var pair in clone.ActiveByInternalId)
                    {
                        AddUnique(target.ActiveByInternalId, pair.Key, pair.Value);
                        AddUnique(
                            target.ActiveByReference,
                            pair.Value.Reference,
                            pair.Value);
                    }
                    clone.ActiveByInternalId.Clear();
                    clone.ActiveByReference.Clear();

                    foreach (var pair in clone.RetiredByReference)
                        AddUnique(
                            target.RetiredByReference,
                            pair.Key,
                            pair.Value);
                    clone.RetiredByReference.Clear();

                    foreach (var pair in clone.LatestGenerationByInternalId)
                        AddUnique(
                            target.LatestGenerationByInternalId,
                            pair.Key,
                            pair.Value);
                    clone.LatestGenerationByInternalId.Clear();
                }
                finally
                {
                    clone.DisposeSecrets();
                }
            }
        }

        /// <summary>
        /// Owned deep checkpoint.  Disposal wipes retained key and fingerprint copies.
        /// </summary>
        internal sealed class Snapshot : IDisposable
        {
            private readonly object _sync = new object();
            private RegistryState _state;
            private bool _disposed;

            internal Snapshot(RegistryState source)
            {
                if (source == null) throw new ArgumentNullException(nameof(source));
                _state = source.DeepClone();
                ValidateState(_state);
            }

            internal Snapshot DeepClone()
            {
                lock (_sync)
                {
                    ThrowIfDisposed();
                    return new Snapshot(_state);
                }
            }

            internal int ActiveBindingCount
            {
                get
                {
                    lock (_sync)
                    {
                        ThrowIfDisposed();
                        return CountActiveBindings(_state);
                    }
                }
            }

            internal int RetiredBindingCount
            {
                get
                {
                    lock (_sync)
                    {
                        ThrowIfDisposed();
                        return CountRetiredBindings(_state);
                    }
                }
            }

            internal int IssuedBindingCount
            {
                get
                {
                    lock (_sync)
                    {
                        ThrowIfDisposed();
                        return CountIssuedBindings(_state);
                    }
                }
            }

            internal long EstimatedOwnedBytes
            {
                get
                {
                    lock (_sync)
                    {
                        ThrowIfDisposed();
                        return EstimateOwnedBytes(_state);
                    }
                }
            }

            internal byte[] CanonicalStateContribution()
            {
                lock (_sync)
                {
                    ThrowIfDisposed();
                    ValidateState(_state);
                    return ComputeCanonicalStateContribution(_state);
                }
            }

            internal RegistryState CopyState()
            {
                lock (_sync)
                {
                    ThrowIfDisposed();
                    ValidateState(_state);
                    return _state.DeepClone();
                }
            }

            /// <summary>
            /// Create a descendant directly from this immutable owned checkpoint.
            /// The snapshot is not restored into, or otherwise shared with, a mutable
            /// registry first, so a destination fork cannot mutate its source handle.
            /// </summary>
            internal OpaqueBattleIdentityRegistry ForkDescendant(
                byte[] descendantContext)
            {
                if (descendantContext == null
                    || descendantContext.Length != DescendantContextBytes)
                {
                    throw new ArgumentException(
                        "Opaque battle descendant context must contain exactly 256 bits.",
                        nameof(descendantContext));
                }

                byte[] localContext = null;
                RegistryState sourceCopy = null;
                OpaqueBattleIdentityRegistry sourceRegistry = null;
                try
                {
                    localContext = CloneBytes(descendantContext);
                    lock (_sync)
                    {
                        ThrowIfDisposed();
                        ValidateState(_state);
                        sourceCopy = _state.DeepClone();
                    }
                    sourceRegistry = new OpaqueBattleIdentityRegistry(sourceCopy);
                    sourceCopy = null;
                    return sourceRegistry.ForkDescendant(localContext);
                }
                finally
                {
                    if (sourceRegistry != null) sourceRegistry.Dispose();
                    if (sourceCopy != null) sourceCopy.DisposeSecrets();
                    Wipe(localContext);
                }
            }

            public void Dispose()
            {
                lock (_sync)
                {
                    if (_disposed) return;
                    _state.DisposeSecrets();
                    _state = null;
                    _disposed = true;
                }
            }

            private void ThrowIfDisposed()
            {
                if (_disposed)
                    throw new ObjectDisposedException(GetType().FullName);
            }
        }

        private readonly object _sync = new object();
        private RegistryState _state;
        private bool _disposed;

        internal OpaqueBattleIdentityRegistry()
        {
            _state = RegistryState.CreateRoot();
            ValidateState(_state);
        }

        private OpaqueBattleIdentityRegistry(RegistryState ownedState)
        {
            if (ownedState == null)
                throw new ArgumentNullException(nameof(ownedState));
            ValidateState(ownedState);
            _state = ownedState;
        }

        internal int ActiveBindingCount
        {
            get
            {
                lock (_sync)
                {
                    ThrowIfDisposed();
                    return CountActiveBindings(_state);
                }
            }
        }

        internal int RetiredBindingCount
        {
            get
            {
                lock (_sync)
                {
                    ThrowIfDisposed();
                    return CountRetiredBindings(_state);
                }
            }
        }

        internal int IssuedBindingCount
        {
            get
            {
                lock (_sync)
                {
                    ThrowIfDisposed();
                    return CountIssuedBindings(_state);
                }
            }
        }

        internal long EstimatedOwnedBytes
        {
            get
            {
                lock (_sync)
                {
                    ThrowIfDisposed();
                    return EstimateOwnedBytes(_state);
                }
            }
        }

        internal string BindTeam(int internalId, string birthFingerprint)
        {
            return Bind(
                OpaqueBattleIdentityKind.Team,
                internalId,
                birthFingerprint);
        }

        internal string BindTroop(int internalId, string birthFingerprint)
        {
            return Bind(
                OpaqueBattleIdentityKind.Troop,
                internalId,
                birthFingerprint);
        }

        internal string BindCommander(int internalId, string birthFingerprint)
        {
            return Bind(
                OpaqueBattleIdentityKind.Commander,
                internalId,
                birthFingerprint);
        }

        internal string BindMapEntity(int internalId, string birthFingerprint)
        {
            return Bind(
                OpaqueBattleIdentityKind.MapEntity,
                internalId,
                birthFingerprint);
        }

        internal int ResolveTeam(string reference)
        {
            return ResolveActive(OpaqueBattleIdentityKind.Team, reference);
        }

        internal int ResolveTroop(string reference)
        {
            return ResolveActive(OpaqueBattleIdentityKind.Troop, reference);
        }

        internal int ResolveCommander(string reference)
        {
            return ResolveActive(OpaqueBattleIdentityKind.Commander, reference);
        }

        internal int ResolveMapEntity(string reference)
        {
            return ResolveActive(OpaqueBattleIdentityKind.MapEntity, reference);
        }

        internal bool RetireTeam(int internalId)
        {
            return Retire(OpaqueBattleIdentityKind.Team, internalId);
        }

        internal bool RetireTroop(int internalId)
        {
            return Retire(OpaqueBattleIdentityKind.Troop, internalId);
        }

        internal bool RetireCommander(int internalId)
        {
            return Retire(OpaqueBattleIdentityKind.Commander, internalId);
        }

        internal bool RetireMapEntity(int internalId)
        {
            return Retire(OpaqueBattleIdentityKind.MapEntity, internalId);
        }

        internal string Bind(
            OpaqueBattleIdentityKind kind,
            int internalId,
            string birthFingerprint)
        {
            byte[] fingerprint = null;
            try
            {
                RequireInternalId(internalId);
                fingerprint = ParseBirthFingerprint(birthFingerprint);
                lock (_sync)
                {
                    ThrowIfDisposed();
                    var kindState = _state.ForKind(kind);
                    if (kindState.ActiveByInternalId.TryGetValue(
                            internalId,
                            out var existing))
                    {
                        if (existing.Active && FixedTimeEquals(
                                existing.BirthFingerprint,
                                fingerprint))
                        {
                            return existing.Reference;
                        }
                        throw new InvalidOperationException(
                            "Opaque battle identity is already active.");
                    }

                    if (_state.NextAllocationOrdinal == long.MaxValue)
                        throw new InvalidOperationException(
                            "Opaque battle identity allocation space is exhausted.");
                    if (kindState.ActiveByInternalId.Count
                            >= MaxActiveBindingsPerKind
                        || TotalIssuedBindings(_state)
                            >= MaxTotalIssuedBindings)
                    {
                        throw new InvalidOperationException(
                            "Opaque battle identity registry capacity is exhausted.");
                    }
                    var generation = NextGeneration(kindState, internalId);
                    var ordinal = _state.NextAllocationOrdinal;
                    var allocation = AllocateReference(
                        _state,
                        kind,
                        internalId,
                        fingerprint,
                        generation,
                        ordinal);
                    var binding = new ActiveBinding
                    {
                        Kind = kind,
                        InternalId = internalId,
                        Reference = allocation.Reference,
                        BirthFingerprint = CloneBytes(fingerprint),
                        BirthDomain = CloneBytes(_state.AllocationDomain),
                        Generation = generation,
                        AllocationOrdinal = ordinal,
                        CollisionAttempt = allocation.CollisionAttempt,
                        Active = true
                    };
                    var hadLatestGeneration =
                        kindState.LatestGenerationByInternalId.TryGetValue(
                            internalId,
                            out var previousLatestGeneration);

                    if (!kindState.ActiveByInternalId.TryAdd(internalId, binding))
                    {
                        binding.DisposeSecret();
                        throw InvalidRegistryState();
                    }
                    try
                    {
                        if (!kindState.ActiveByReference.TryAdd(
                                allocation.Reference,
                                binding))
                        {
                            throw InvalidRegistryState();
                        }
                        kindState.LatestGenerationByInternalId[internalId] =
                            generation;
                        _state.NextAllocationOrdinal = checked(ordinal + 1L);
                        return allocation.Reference;
                    }
                    catch
                    {
                        kindState.ActiveByReference.Remove(allocation.Reference);
                        kindState.ActiveByInternalId.Remove(internalId);
                        if (hadLatestGeneration)
                        {
                            kindState.LatestGenerationByInternalId[internalId] =
                                previousLatestGeneration;
                        }
                        else
                        {
                            kindState.LatestGenerationByInternalId.Remove(internalId);
                        }
                        binding.DisposeSecret();
                        throw;
                    }
                }
            }
            finally
            {
                Wipe(fingerprint);
            }
        }

        internal int ResolveActive(
            OpaqueBattleIdentityKind expectedKind,
            string reference)
        {
            lock (_sync)
            {
                ThrowIfDisposed();
                RequireCanonicalReference(reference, expectedKind);
                var kindState = _state.ForKind(expectedKind);
                if (!kindState.ActiveByReference.TryGetValue(
                        reference,
                        out var binding)
                    || !binding.Active
                    || binding.Kind != expectedKind
                    || !kindState.ActiveByInternalId.TryGetValue(
                        binding.InternalId,
                        out var forward)
                    || !ReferenceEquals(binding, forward))
                {
                    throw new InvalidOperationException(
                        "Opaque battle identity is unavailable.");
                }
                return binding.InternalId;
            }
        }

        /// <summary>
        /// Return the opaque reference for one currently active private engine ID.
        /// The caller receives only the immutable ref, never either backing index.
        /// </summary>
        internal string ReferenceForActiveInternalId(
            OpaqueBattleIdentityKind expectedKind,
            int internalId)
        {
            RequireInternalId(internalId);
            lock (_sync)
            {
                ThrowIfDisposed();
                var kindState = _state.ForKind(expectedKind);
                if (!kindState.ActiveByInternalId.TryGetValue(
                        internalId,
                        out var binding)
                    || !binding.Active
                    || binding.Kind != expectedKind
                    || !kindState.ActiveByReference.TryGetValue(
                        binding.Reference,
                        out var reverse)
                    || !ReferenceEquals(binding, reverse))
                {
                    throw new InvalidOperationException(
                        "Opaque battle identity is unavailable.");
                }
                RequireCanonicalReference(binding.Reference, expectedKind);
                return binding.Reference;
            }
        }

        internal bool Retire(OpaqueBattleIdentityKind kind, int internalId)
        {
            RequireInternalId(internalId);
            lock (_sync)
            {
                ThrowIfDisposed();
                var kindState = _state.ForKind(kind);
                if (!kindState.ActiveByInternalId.TryGetValue(
                        internalId,
                        out var binding))
                {
                    return false;
                }
                if (!binding.Active
                    || binding.Kind != kind
                    || !kindState.ActiveByReference.TryGetValue(
                        binding.Reference,
                        out var reverse)
                    || !ReferenceEquals(binding, reverse))
                {
                    throw InvalidRegistryState();
                }
                if (kindState.RetiredByReference.Count
                    >= MaxRetiredBindingsPerKind)
                {
                    throw new InvalidOperationException(
                        "Opaque battle identity registry capacity is exhausted.");
                }

                var tombstone = new RetiredBinding
                {
                    Kind = binding.Kind,
                    InternalId = binding.InternalId,
                    Reference = binding.Reference,
                    BirthFingerprint = CloneBytes(binding.BirthFingerprint),
                    BirthDomain = CloneBytes(binding.BirthDomain),
                    Generation = binding.Generation,
                    AllocationOrdinal = binding.AllocationOrdinal,
                    CollisionAttempt = binding.CollisionAttempt
                };
                if (!kindState.RetiredByReference.TryAdd(
                        tombstone.Reference,
                        tombstone))
                {
                    tombstone.DisposeSecret();
                    throw InvalidRegistryState();
                }
                kindState.ActiveByInternalId.Remove(internalId);
                kindState.ActiveByReference.Remove(binding.Reference);
                binding.DisposeSecret();
                return true;
            }
        }

        /// <summary>
        /// Return the stable private ordering coordinate for an active object.
        /// This value must only order policy-visible collections internally; it must
        /// never be serialized, tensorized, exposed as a feature, or compared by refs.
        /// </summary>
        internal long StablePublicOrderOrdinal(
            OpaqueBattleIdentityKind expectedKind,
            string reference)
        {
            lock (_sync)
            {
                ThrowIfDisposed();
                RequireCanonicalReference(reference, expectedKind);
                var kindState = _state.ForKind(expectedKind);
                if (!kindState.ActiveByReference.TryGetValue(
                        reference,
                        out var binding)
                    || !binding.Active
                    || binding.Kind != expectedKind
                    || !kindState.ActiveByInternalId.TryGetValue(
                        binding.InternalId,
                        out var forward)
                    || !ReferenceEquals(binding, forward))
                {
                    throw new InvalidOperationException(
                        "Opaque battle identity is unavailable.");
                }
                return binding.AllocationOrdinal;
            }
        }

        /// <summary>
        /// Private reconciliation support. Internal IDs never leave the bridge and
        /// callers receive a detached value array rather than a live registry view.
        /// </summary>
        internal int[] ActiveInternalIds(OpaqueBattleIdentityKind kind)
        {
            lock (_sync)
            {
                ThrowIfDisposed();
                return _state.ForKind(kind).ActiveByInternalId.Keys.ToArray();
            }
        }

        internal Snapshot CaptureSnapshot()
        {
            lock (_sync)
            {
                ThrowIfDisposed();
                ValidateState(_state);
                return new Snapshot(_state);
            }
        }

        /// <summary>
        /// Clone the exact current registry, including its future allocation stream.
        /// </summary>
        internal OpaqueBattleIdentityRegistry DeepClone()
        {
            lock (_sync)
            {
                ThrowIfDisposed();
                ValidateState(_state);
                return new OpaqueBattleIdentityRegistry(_state.DeepClone());
            }
        }

        internal void Restore(Snapshot snapshot)
        {
            if (snapshot == null) throw new ArgumentNullException(nameof(snapshot));
            var replacement = snapshot.CopyState();
            try
            {
                ValidateState(replacement);
                lock (_sync)
                {
                    ThrowIfDisposed();
                    var previous = _state;
                    _state = replacement;
                    replacement = null;
                    previous.DisposeSecrets();
                }
            }
            finally
            {
                if (replacement != null) replacement.DisposeSecrets();
            }
        }

        /// <summary>
        /// Fork with inherited refs but a controller-separated allocation domain.
        /// The exact 256-bit context is private creation/claim metadata owned by the
        /// later controller integration.  This operation never mutates the source.
        /// </summary>
        internal OpaqueBattleIdentityRegistry ForkDescendant(
            byte[] descendantContext)
        {
            if (descendantContext == null
                || descendantContext.Length != DescendantContextBytes)
            {
                throw new ArgumentException(
                    "Opaque battle descendant context must contain exactly 256 bits.",
                    nameof(descendantContext));
            }

            byte[] localContext = null;
            try
            {
                localContext = CloneBytes(descendantContext);
                lock (_sync)
                {
                    ThrowIfDisposed();
                    ValidateState(_state);
                    byte[] descendantDomain = null;
                    RegistryState childState = null;
                    try
                    {
                        descendantDomain = DeriveDescendantAllocationDomain(
                            _state.SecretKey,
                            _state.AllocationDomain,
                            localContext);
                        childState = _state.DeepClone();
                        Wipe(childState.AllocationDomain);
                        childState.AllocationDomain = descendantDomain;
                        descendantDomain = null;
                        ValidateState(childState);
                        var child = new OpaqueBattleIdentityRegistry(childState);
                        childState = null;
                        return child;
                    }
                    finally
                    {
                        Wipe(descendantDomain);
                        if (childState != null) childState.DisposeSecrets();
                    }
                }
            }
            finally
            {
                Wipe(localContext);
            }
        }

        /// <summary>
        /// Prove that every issued identity and private ordering coordinate inherited
        /// from an immutable ancestor is unchanged. The descendant allocation domain
        /// is deliberately excluded; it is required to differ for future births.
        /// </summary>
        internal bool InheritedBindingsMatch(Snapshot ancestor)
        {
            if (ancestor == null) throw new ArgumentNullException(nameof(ancestor));
            RegistryState ancestorState = null;
            try
            {
                ancestorState = ancestor.CopyState();
                lock (_sync)
                {
                    ThrowIfDisposed();
                    ValidateState(_state);
                    ValidateState(ancestorState);
                    return FixedTimeEquals(_state.SecretKey, ancestorState.SecretKey)
                        && _state.NextAllocationOrdinal
                            == ancestorState.NextAllocationOrdinal
                        && KindBindingsMatch(_state.Teams, ancestorState.Teams)
                        && KindBindingsMatch(_state.Troops, ancestorState.Troops)
                        && KindBindingsMatch(
                            _state.Commanders,
                            ancestorState.Commanders)
                        && KindBindingsMatch(
                            _state.MapEntities,
                            ancestorState.MapEntities);
                }
            }
            finally
            {
                if (ancestorState != null) ancestorState.DisposeSecrets();
            }
        }

        /// <summary>
        /// SHA-256 of a canonical encoding of every future-affecting registry field.
        /// The result is bridge-private input to the complete EngineState identity.
        /// </summary>
        internal byte[] CanonicalStateContribution()
        {
            lock (_sync)
            {
                ThrowIfDisposed();
                ValidateState(_state);
                return ComputeCanonicalStateContribution(_state);
            }
        }

        public void Dispose()
        {
            lock (_sync)
            {
                if (_disposed) return;
                _state.DisposeSecrets();
                _state = null;
                _disposed = true;
            }
        }

        /// <summary>
        /// Let the owning adapter wipe short-lived derivation material with the same
        /// volatile-write primitive without widening any registry-state access.
        /// </summary>
        internal static void WipeForOwner(byte[] value)
        {
            Wipe(value);
        }

        private static long NextGeneration(KindState state, int internalId)
        {
            if (!state.LatestGenerationByInternalId.TryGetValue(
                    internalId,
                    out var latest))
            {
                return 0;
            }
            if (latest == long.MaxValue)
                throw new InvalidOperationException(
                    "Opaque battle identity generation space is exhausted.");
            return checked(latest + 1L);
        }

        private static bool KindBindingsMatch(KindState left, KindState right)
        {
            if (left == null || right == null || left.Kind != right.Kind
                || left.ActiveByInternalId.Count != right.ActiveByInternalId.Count
                || left.ActiveByReference.Count != right.ActiveByReference.Count
                || left.RetiredByReference.Count != right.RetiredByReference.Count
                || left.LatestGenerationByInternalId.Count
                    != right.LatestGenerationByInternalId.Count)
            {
                return false;
            }
            foreach (var pair in left.ActiveByInternalId)
            {
                if (!right.ActiveByInternalId.TryGetValue(
                        pair.Key,
                        out var other)
                    || !ActiveBindingsMatch(pair.Value, other))
                    return false;
            }
            foreach (var pair in left.ActiveByReference)
            {
                if (!right.ActiveByReference.TryGetValue(
                        pair.Key,
                        out var other)
                    || !ActiveBindingsMatch(pair.Value, other))
                    return false;
            }
            foreach (var pair in left.RetiredByReference)
            {
                if (!right.RetiredByReference.TryGetValue(
                        pair.Key,
                        out var other)
                    || !RetiredBindingsMatch(pair.Value, other))
                    return false;
            }
            foreach (var pair in left.LatestGenerationByInternalId)
            {
                if (!right.LatestGenerationByInternalId.TryGetValue(
                        pair.Key,
                        out var generation)
                    || generation != pair.Value)
                    return false;
            }
            return true;
        }

        private static bool ActiveBindingsMatch(
            ActiveBinding left,
            ActiveBinding right)
        {
            return left != null && right != null
                && left.Kind == right.Kind
                && left.InternalId == right.InternalId
                && FixedTimeAsciiEquals(left.Reference, right.Reference)
                && FixedTimeEquals(left.BirthFingerprint, right.BirthFingerprint)
                && FixedTimeEquals(left.BirthDomain, right.BirthDomain)
                && left.Generation == right.Generation
                && left.AllocationOrdinal == right.AllocationOrdinal
                && left.CollisionAttempt == right.CollisionAttempt
                && left.Active == right.Active;
        }

        private static bool RetiredBindingsMatch(
            RetiredBinding left,
            RetiredBinding right)
        {
            return left != null && right != null
                && left.Kind == right.Kind
                && left.InternalId == right.InternalId
                && FixedTimeAsciiEquals(left.Reference, right.Reference)
                && FixedTimeEquals(left.BirthFingerprint, right.BirthFingerprint)
                && FixedTimeEquals(left.BirthDomain, right.BirthDomain)
                && left.Generation == right.Generation
                && left.AllocationOrdinal == right.AllocationOrdinal
                && left.CollisionAttempt == right.CollisionAttempt;
        }

        private static AllocationResult AllocateReference(
            RegistryState state,
            OpaqueBattleIdentityKind kind,
            int internalId,
            byte[] fingerprint,
            long generation,
            long allocationOrdinal)
        {
            for (var retry = 0; retry < MaxCollisionAttempts; retry++)
            {
                var candidate = DeriveReference(
                    state.SecretKey,
                    state.AllocationDomain,
                    kind,
                    internalId,
                    fingerprint,
                    generation,
                    allocationOrdinal,
                    retry);
                if (!ReferenceWasIssued(state, candidate))
                {
                    return new AllocationResult
                    {
                        Reference = candidate,
                        CollisionAttempt = retry
                    };
                }
            }
            throw new CryptographicException(
                "Opaque battle identity collision retry limit was reached.");
        }

        private static bool ReferenceWasIssued(
            RegistryState state,
            string reference)
        {
            return ReferenceWasIssued(state.Teams, reference)
                || ReferenceWasIssued(state.Troops, reference)
                || ReferenceWasIssued(state.Commanders, reference)
                || ReferenceWasIssued(state.MapEntities, reference);
        }

        private static bool ReferenceWasIssued(
            KindState state,
            string reference)
        {
            return state.ActiveByReference.ContainsKey(reference)
                || state.RetiredByReference.ContainsKey(reference);
        }

        private static long TotalIssuedBindings(RegistryState state)
        {
            return checked(
                IssuedBindings(state.Teams)
                + IssuedBindings(state.Troops)
                + IssuedBindings(state.Commanders)
                + IssuedBindings(state.MapEntities));
        }

        private static int CountActiveBindings(RegistryState state)
        {
            return checked(
                state.Teams.ActiveByInternalId.Count
                + state.Troops.ActiveByInternalId.Count
                + state.Commanders.ActiveByInternalId.Count
                + state.MapEntities.ActiveByInternalId.Count);
        }

        private static int CountRetiredBindings(RegistryState state)
        {
            return checked(
                state.Teams.RetiredByReference.Count
                + state.Troops.RetiredByReference.Count
                + state.Commanders.RetiredByReference.Count
                + state.MapEntities.RetiredByReference.Count);
        }

        private static int CountIssuedBindings(RegistryState state)
        {
            return checked(
                CountActiveBindings(state) + CountRetiredBindings(state));
        }

        private static long EstimateOwnedBytes(RegistryState state)
        {
            // Tombstones are never evicted, so issued count also bounds retained
            // high-water dictionary capacity after active entries are retired.
            return checked(
                EstimatedRegistryBaseBytes
                + EstimatedBytesPerIssuedBinding
                    * CountIssuedBindings(state));
        }

        private static long IssuedBindings(KindState state)
        {
            return checked(
                (long)state.ActiveByInternalId.Count
                + state.RetiredByReference.Count);
        }

        private static string DeriveReference(
            byte[] secretKey,
            byte[] allocationDomain,
            OpaqueBattleIdentityKind kind,
            int internalId,
            byte[] fingerprint,
            long generation,
            long allocationOrdinal,
            int retry)
        {
            byte[] domainLabel = null;
            byte[] kindLabel = null;
            byte[] internalIdBytes = null;
            byte[] generationBytes = null;
            byte[] ordinalBytes = null;
            byte[] retryBytes = null;
            byte[] input = null;
            byte[] digest = null;
            byte[] payload = null;
            try
            {
                domainLabel = Utf8(ReferenceDomain);
                kindLabel = Utf8(KindLabel(kind));
                internalIdBytes = Int32BigEndian(internalId);
                generationBytes = Int64BigEndian(generation);
                ordinalBytes = Int64BigEndian(allocationOrdinal);
                retryBytes = Int32BigEndian(retry);
                input = Frames(
                    domainLabel,
                    allocationDomain,
                    kindLabel,
                    internalIdBytes,
                    fingerprint,
                    generationBytes,
                    ordinalBytes,
                    retryBytes);
                digest = HmacSha256(secretKey, input);
                payload = new byte[ReferencePayloadBytes];
                Buffer.BlockCopy(digest, 0, payload, 0, payload.Length);
                var encoded = Convert.ToBase64String(payload)
                    .TrimEnd('=')
                    .Replace('+', '-')
                    .Replace('/', '_');
                if (encoded.Length != ReferencePayloadCharacters)
                    throw new CryptographicException(
                        "Opaque battle identity encoding failed.");
                return Prefix(kind) + encoded;
            }
            finally
            {
                Wipe(domainLabel);
                Wipe(kindLabel);
                Wipe(internalIdBytes);
                Wipe(generationBytes);
                Wipe(ordinalBytes);
                Wipe(retryBytes);
                Wipe(input);
                Wipe(digest);
                Wipe(payload);
            }
        }

        private static byte[] DeriveRootAllocationDomain(byte[] secretKey)
        {
            byte[] label = null;
            byte[] input = null;
            try
            {
                label = Utf8(RootDomain);
                input = Frames(label);
                return HmacSha256(secretKey, input);
            }
            finally
            {
                Wipe(label);
                Wipe(input);
            }
        }

        private static byte[] DeriveDescendantAllocationDomain(
            byte[] secretKey,
            byte[] parentDomain,
            byte[] descendantContext)
        {
            byte[] label = null;
            byte[] input = null;
            try
            {
                label = Utf8(DescendantDomain);
                input = Frames(label, parentDomain, descendantContext);
                return HmacSha256(secretKey, input);
            }
            finally
            {
                Wipe(label);
                Wipe(input);
            }
        }

        private static bool ReferenceMatchesDerivation(
            byte[] secretKey,
            OpaqueBattleIdentityKind kind,
            int internalId,
            string reference,
            byte[] birthFingerprint,
            byte[] birthDomain,
            long generation,
            long allocationOrdinal,
            int collisionAttempt)
        {
            var expected = DeriveReference(
                secretKey,
                birthDomain,
                kind,
                internalId,
                birthFingerprint,
                generation,
                allocationOrdinal,
                collisionAttempt);
            return FixedTimeAsciiEquals(reference, expected);
        }

        private static byte[] ComputeCanonicalStateContribution(RegistryState state)
        {
            byte[] canonical = null;
            MemoryStream stream = null;
            try
            {
                stream = new MemoryStream();
                WriteStringFrame(stream, StateContributionDomain);
                WriteBytesFrame(stream, state.SecretKey);
                WriteBytesFrame(stream, state.AllocationDomain);
                WriteInt64BigEndian(stream, state.NextAllocationOrdinal);
                WriteCanonicalKindState(stream, state.Teams);
                WriteCanonicalKindState(stream, state.Troops);
                WriteCanonicalKindState(stream, state.Commanders);
                WriteCanonicalKindState(stream, state.MapEntities);
                canonical = stream.ToArray();
                using (var sha = SHA256.Create())
                    return sha.ComputeHash(canonical);
            }
            finally
            {
                Wipe(canonical);
                if (stream != null)
                {
                    Wipe(stream.GetBuffer());
                    stream.Dispose();
                }
            }
        }

        private static void WriteCanonicalKindState(
            Stream stream,
            KindState state)
        {
            WriteStringFrame(stream, KindLabel(state.Kind));

            var forward = state.ActiveByInternalId
                .OrderBy(pair => pair.Key)
                .ToArray();
            WriteInt32BigEndian(stream, forward.Length);
            foreach (var pair in forward)
            {
                WriteInt32BigEndian(stream, pair.Key);
                WriteActiveBinding(stream, pair.Value);
            }

            var reverse = state.ActiveByReference
                .OrderBy(pair => pair.Key, StringComparer.Ordinal)
                .ToArray();
            WriteInt32BigEndian(stream, reverse.Length);
            foreach (var pair in reverse)
            {
                WriteStringFrame(stream, pair.Key);
                WriteInt32BigEndian(stream, pair.Value.InternalId);
            }

            var tombstones = state.RetiredByReference
                .OrderBy(pair => pair.Value.AllocationOrdinal)
                .ThenBy(pair => pair.Key, StringComparer.Ordinal)
                .ToArray();
            WriteInt32BigEndian(stream, tombstones.Length);
            foreach (var pair in tombstones)
            {
                WriteStringFrame(stream, pair.Key);
                WriteRetiredBinding(stream, pair.Value);
            }

            var generations = state.LatestGenerationByInternalId
                .OrderBy(pair => pair.Key)
                .ToArray();
            WriteInt32BigEndian(stream, generations.Length);
            foreach (var pair in generations)
            {
                WriteInt32BigEndian(stream, pair.Key);
                WriteInt64BigEndian(stream, pair.Value);
            }
        }

        private static void WriteActiveBinding(Stream stream, ActiveBinding binding)
        {
            WriteStringFrame(stream, KindLabel(binding.Kind));
            WriteInt32BigEndian(stream, binding.InternalId);
            WriteStringFrame(stream, binding.Reference);
            WriteBytesFrame(stream, binding.BirthFingerprint);
            WriteBytesFrame(stream, binding.BirthDomain);
            WriteInt64BigEndian(stream, binding.Generation);
            WriteInt64BigEndian(stream, binding.AllocationOrdinal);
            WriteInt32BigEndian(stream, binding.CollisionAttempt);
            stream.WriteByte(binding.Active ? (byte)1 : (byte)0);
        }

        private static void WriteRetiredBinding(
            Stream stream,
            RetiredBinding binding)
        {
            WriteStringFrame(stream, KindLabel(binding.Kind));
            WriteInt32BigEndian(stream, binding.InternalId);
            WriteStringFrame(stream, binding.Reference);
            WriteBytesFrame(stream, binding.BirthFingerprint);
            WriteBytesFrame(stream, binding.BirthDomain);
            WriteInt64BigEndian(stream, binding.Generation);
            WriteInt64BigEndian(stream, binding.AllocationOrdinal);
            WriteInt32BigEndian(stream, binding.CollisionAttempt);
        }

        private static void ValidateState(RegistryState state)
        {
            if (state == null
                || state.SecretKey == null
                || state.SecretKey.Length != SecretKeyBytes
                || state.AllocationDomain == null
                || state.AllocationDomain.Length != SecretKeyBytes
                || state.NextAllocationOrdinal < 0
                || TotalIssuedBindings(state) > MaxTotalIssuedBindings
                || state.NextAllocationOrdinal != TotalIssuedBindings(state))
            {
                throw InvalidRegistryState();
            }

            var references = new HashSet<string>(StringComparer.Ordinal);
            var ordinals = new HashSet<long>();
            ValidateKindState(
                state.Teams,
                OpaqueBattleIdentityKind.Team,
                state.SecretKey,
                state.NextAllocationOrdinal,
                references,
                ordinals);
            ValidateKindState(
                state.Troops,
                OpaqueBattleIdentityKind.Troop,
                state.SecretKey,
                state.NextAllocationOrdinal,
                references,
                ordinals);
            ValidateKindState(
                state.Commanders,
                OpaqueBattleIdentityKind.Commander,
                state.SecretKey,
                state.NextAllocationOrdinal,
                references,
                ordinals);
            ValidateKindState(
                state.MapEntities,
                OpaqueBattleIdentityKind.MapEntity,
                state.SecretKey,
                state.NextAllocationOrdinal,
                references,
                ordinals);
        }

        private static void ValidateKindState(
            KindState state,
            OpaqueBattleIdentityKind expectedKind,
            byte[] secretKey,
            long nextAllocationOrdinal,
            HashSet<string> references,
            HashSet<long> ordinals)
        {
            if (state == null
                || state.Kind != expectedKind
                || state.ActiveByInternalId.Count != state.ActiveByReference.Count
                || state.ActiveByInternalId.Count > MaxActiveBindingsPerKind
                || state.RetiredByReference.Count > MaxRetiredBindingsPerKind)
            {
                throw InvalidRegistryState();
            }

            var observedGenerationByInternalId = new Dictionary<int, long>();
            foreach (var pair in state.ActiveByInternalId)
            {
                var binding = pair.Value;
                if (binding == null
                    || pair.Key != binding.InternalId
                    || binding.InternalId < 0
                    || binding.Kind != expectedKind
                    || !binding.Active
                    || binding.BirthFingerprint == null
                    || binding.BirthFingerprint.Length != BirthFingerprintBytes
                    || binding.BirthDomain == null
                    || binding.BirthDomain.Length != SecretKeyBytes
                    || binding.Generation < 0
                    || binding.AllocationOrdinal < 0
                    || binding.AllocationOrdinal >= nextAllocationOrdinal
                    || binding.CollisionAttempt < 0
                    || binding.CollisionAttempt >= MaxCollisionAttempts
                    || !IsCanonicalReference(binding.Reference, expectedKind)
                    || !ReferenceMatchesDerivation(
                        secretKey,
                        binding.Kind,
                        binding.InternalId,
                        binding.Reference,
                        binding.BirthFingerprint,
                        binding.BirthDomain,
                        binding.Generation,
                        binding.AllocationOrdinal,
                        binding.CollisionAttempt)
                    || !state.ActiveByReference.TryGetValue(
                        binding.Reference,
                        out var reverse)
                    || !ReferenceEquals(binding, reverse)
                    || !references.Add(binding.Reference)
                    || !ordinals.Add(binding.AllocationOrdinal))
                {
                    throw InvalidRegistryState();
                }
                ObserveGeneration(
                    observedGenerationByInternalId,
                    binding.InternalId,
                    binding.Generation);
            }

            foreach (var pair in state.ActiveByReference)
            {
                var binding = pair.Value;
                if (binding == null
                    || !string.Equals(
                        pair.Key,
                        binding.Reference,
                        StringComparison.Ordinal)
                    || !state.ActiveByInternalId.TryGetValue(
                        binding.InternalId,
                        out var forward)
                    || !ReferenceEquals(binding, forward))
                {
                    throw InvalidRegistryState();
                }
            }

            foreach (var pair in state.RetiredByReference)
            {
                var tombstone = pair.Value;
                if (tombstone == null
                    || !string.Equals(
                        pair.Key,
                        tombstone.Reference,
                        StringComparison.Ordinal)
                    || tombstone.InternalId < 0
                    || tombstone.Kind != expectedKind
                    || tombstone.BirthFingerprint == null
                    || tombstone.BirthFingerprint.Length != BirthFingerprintBytes
                    || tombstone.BirthDomain == null
                    || tombstone.BirthDomain.Length != SecretKeyBytes
                    || tombstone.Generation < 0
                    || tombstone.AllocationOrdinal < 0
                    || tombstone.AllocationOrdinal >= nextAllocationOrdinal
                    || tombstone.CollisionAttempt < 0
                    || tombstone.CollisionAttempt >= MaxCollisionAttempts
                    || !IsCanonicalReference(tombstone.Reference, expectedKind)
                    || !ReferenceMatchesDerivation(
                        secretKey,
                        tombstone.Kind,
                        tombstone.InternalId,
                        tombstone.Reference,
                        tombstone.BirthFingerprint,
                        tombstone.BirthDomain,
                        tombstone.Generation,
                        tombstone.AllocationOrdinal,
                        tombstone.CollisionAttempt)
                    || state.ActiveByReference.ContainsKey(tombstone.Reference)
                    || !references.Add(tombstone.Reference)
                    || !ordinals.Add(tombstone.AllocationOrdinal))
                {
                    throw InvalidRegistryState();
                }
                ObserveGeneration(
                    observedGenerationByInternalId,
                    tombstone.InternalId,
                    tombstone.Generation);
            }

            if (observedGenerationByInternalId.Count
                != state.LatestGenerationByInternalId.Count)
            {
                throw InvalidRegistryState();
            }
            foreach (var pair in state.LatestGenerationByInternalId)
            {
                if (pair.Key < 0
                    || pair.Value < 0
                    || !observedGenerationByInternalId.TryGetValue(
                        pair.Key,
                        out var observed)
                    || observed != pair.Value)
                {
                    throw InvalidRegistryState();
                }
            }
        }

        private static void ObserveGeneration(
            Dictionary<int, long> observed,
            int internalId,
            long generation)
        {
            if (!observed.TryGetValue(internalId, out var current)
                || generation > current)
            {
                observed[internalId] = generation;
            }
        }

        private static InvalidOperationException InvalidRegistryState()
        {
            return new InvalidOperationException(
                "Opaque battle identity registry state is invalid.");
        }

        private static void RequireInternalId(int internalId)
        {
            if (internalId < 0)
                throw new ArgumentOutOfRangeException(
                    nameof(internalId),
                    "Opaque battle internal identity must be non-negative.");
        }

        private static byte[] ParseBirthFingerprint(string value)
        {
            if (value == null || value.Length != BirthFingerprintBytes * 2)
                throw InvalidBirthFingerprint();
            var result = new byte[BirthFingerprintBytes];
            try
            {
                for (var index = 0; index < result.Length; index++)
                {
                    var high = LowerHexNibble(value[index * 2]);
                    var low = LowerHexNibble(value[index * 2 + 1]);
                    if (high < 0 || low < 0) throw InvalidBirthFingerprint();
                    result[index] = checked((byte)((high << 4) | low));
                }
                return result;
            }
            catch
            {
                Wipe(result);
                throw;
            }
        }

        private static int LowerHexNibble(char value)
        {
            if (value >= '0' && value <= '9') return value - '0';
            if (value >= 'a' && value <= 'f') return value - 'a' + 10;
            return -1;
        }

        private static ArgumentException InvalidBirthFingerprint()
        {
            return new ArgumentException(
                "Birth fingerprint must be exact lowercase SHA-256.",
                "birthFingerprint");
        }

        private static void RequireCanonicalReference(
            string value,
            OpaqueBattleIdentityKind expectedKind)
        {
            if (!IsCanonicalReference(value, expectedKind))
                throw new ArgumentException(
                    "Opaque battle reference has invalid canonical syntax.",
                    nameof(value));
        }

        private static bool IsCanonicalReference(
            string value,
            OpaqueBattleIdentityKind expectedKind)
        {
            var prefix = Prefix(expectedKind);
            if (value == null
                || !value.StartsWith(prefix, StringComparison.Ordinal)
                || value.Length != prefix.Length + ReferencePayloadCharacters)
            {
                return false;
            }

            var payload = value.Substring(prefix.Length);
            foreach (var character in payload)
            {
                var valid = character >= 'A' && character <= 'Z'
                    || character >= 'a' && character <= 'z'
                    || character >= '0' && character <= '9'
                    || character == '-'
                    || character == '_';
                if (!valid) return false;
            }

            byte[] decoded = null;
            try
            {
                decoded = Convert.FromBase64String(
                    payload.Replace('-', '+').Replace('_', '/') + "==");
                if (decoded.Length != ReferencePayloadBytes) return false;
                var canonical = Convert.ToBase64String(decoded)
                    .TrimEnd('=')
                    .Replace('+', '-')
                    .Replace('/', '_');
                return string.Equals(payload, canonical, StringComparison.Ordinal);
            }
            catch (FormatException)
            {
                return false;
            }
            finally
            {
                Wipe(decoded);
            }
        }

        private static string Prefix(OpaqueBattleIdentityKind kind)
        {
            switch (kind)
            {
                case OpaqueBattleIdentityKind.Team:
                    return TeamPrefix;
                case OpaqueBattleIdentityKind.Troop:
                    return TroopPrefix;
                case OpaqueBattleIdentityKind.Commander:
                    return CommanderPrefix;
                case OpaqueBattleIdentityKind.MapEntity:
                    return MapEntityPrefix;
                default:
                    throw new ArgumentException(
                        "Opaque battle identity kind is unsupported.",
                        nameof(kind));
            }
        }

        private static string KindLabel(OpaqueBattleIdentityKind kind)
        {
            switch (kind)
            {
                case OpaqueBattleIdentityKind.Team:
                    return "team_ref";
                case OpaqueBattleIdentityKind.Troop:
                    return "troop_ref";
                case OpaqueBattleIdentityKind.Commander:
                    return "commander_ref";
                case OpaqueBattleIdentityKind.MapEntity:
                    return "map_entity_ref";
                default:
                    throw new ArgumentException(
                        "Opaque battle identity kind is unsupported.",
                        nameof(kind));
            }
        }

        private static byte[] HmacSha256(byte[] key, byte[] input)
        {
            if (key == null || key.Length != SecretKeyBytes)
                throw new CryptographicException(
                    "Opaque battle identity key is invalid.");
            if (input == null)
                throw new ArgumentNullException(nameof(input));
            using (var hmac = new HMACSHA256(key))
                return hmac.ComputeHash(input);
        }

        private static bool FixedTimeEquals(byte[] left, byte[] right)
        {
            if (left == null || right == null) return false;
            var difference = left.Length ^ right.Length;
            var maximum = Math.Max(left.Length, right.Length);
            for (var index = 0; index < maximum; index++)
            {
                var leftValue = index < left.Length ? left[index] : (byte)0;
                var rightValue = index < right.Length ? right[index] : (byte)0;
                difference |= leftValue ^ rightValue;
            }
            return difference == 0;
        }

        private static bool FixedTimeAsciiEquals(string left, string right)
        {
            if (left == null || right == null) return false;
            var difference = left.Length ^ right.Length;
            var maximum = Math.Max(left.Length, right.Length);
            for (var index = 0; index < maximum; index++)
            {
                var leftValue = index < left.Length ? left[index] : '\0';
                var rightValue = index < right.Length ? right[index] : '\0';
                difference |= leftValue ^ rightValue;
            }
            return difference == 0;
        }

        private static byte[] Frames(params byte[][] values)
        {
            if (values == null) throw new ArgumentNullException(nameof(values));
            var total = 0L;
            foreach (var value in values)
            {
                if (value == null)
                    throw new CryptographicException(
                        "Opaque battle identity derivation input is invalid.");
                total = checked(total + 4L + value.Length);
            }
            if (total > int.MaxValue)
                throw new CryptographicException(
                    "Opaque battle identity derivation input is too large.");

            var result = new byte[(int)total];
            var offset = 0;
            foreach (var value in values)
            {
                WriteInt32BigEndian(result, ref offset, value.Length);
                Buffer.BlockCopy(value, 0, result, offset, value.Length);
                offset += value.Length;
            }
            return result;
        }

        private static byte[] Utf8(string value)
        {
            if (value == null) throw new ArgumentNullException(nameof(value));
            return Encoding.UTF8.GetBytes(value);
        }

        private static byte[] Int32BigEndian(int value)
        {
            var result = new byte[4];
            var offset = 0;
            WriteInt32BigEndian(result, ref offset, value);
            return result;
        }

        private static byte[] Int64BigEndian(long value)
        {
            var result = new byte[8];
            for (var index = 0; index < result.Length; index++)
                result[index] = unchecked((byte)(value >> (56 - index * 8)));
            return result;
        }

        private static void WriteStringFrame(Stream stream, string value)
        {
            var bytes = Utf8(value);
            try
            {
                WriteBytesFrame(stream, bytes);
            }
            finally
            {
                Wipe(bytes);
            }
        }

        private static void WriteBytesFrame(Stream stream, byte[] value)
        {
            if (stream == null) throw new ArgumentNullException(nameof(stream));
            if (value == null) throw InvalidRegistryState();
            WriteInt32BigEndian(stream, value.Length);
            stream.Write(value, 0, value.Length);
        }

        private static void WriteInt32BigEndian(Stream stream, int value)
        {
            var bytes = Int32BigEndian(value);
            try
            {
                stream.Write(bytes, 0, bytes.Length);
            }
            finally
            {
                Wipe(bytes);
            }
        }

        private static void WriteInt64BigEndian(Stream stream, long value)
        {
            var bytes = Int64BigEndian(value);
            try
            {
                stream.Write(bytes, 0, bytes.Length);
            }
            finally
            {
                Wipe(bytes);
            }
        }

        private static void WriteInt32BigEndian(
            byte[] destination,
            ref int offset,
            int value)
        {
            destination[offset++] = unchecked((byte)(value >> 24));
            destination[offset++] = unchecked((byte)(value >> 16));
            destination[offset++] = unchecked((byte)(value >> 8));
            destination[offset++] = unchecked((byte)value);
        }

        private static byte[] CloneBytes(byte[] source)
        {
            if (source == null) throw InvalidRegistryState();
            var clone = new byte[source.Length];
            Buffer.BlockCopy(source, 0, clone, 0, source.Length);
            return clone;
        }

        private static void AddUnique<TKey, TValue>(
            Dictionary<TKey, TValue> destination,
            TKey key,
            TValue value)
        {
            if (destination == null) throw InvalidRegistryState();
            if (!destination.TryAdd(key, value)) throw InvalidRegistryState();
        }

        private static void Wipe(byte[] value)
        {
            if (value == null) return;
            for (var index = 0; index < value.Length; index++)
                System.Threading.Volatile.Write(ref value[index], (byte)0);
        }

        private void ThrowIfDisposed()
        {
            if (_disposed) throw new ObjectDisposedException(GetType().FullName);
        }
    }
}
