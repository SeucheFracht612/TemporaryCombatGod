using System;
using System.Collections.Generic;
using System.Security.Cryptography;
using System.Text;

namespace SocRlBridge.Game
{
    /// <summary>
    /// One deliberately generic failure for every stale, malformed, foreign,
    /// consumed, cross-owner, cross-lineage, or otherwise unusable decision lease.
    /// Private mismatch details must never become a policy-visible oracle.
    /// </summary>
    internal sealed class DecisionLeaseRejectedException : InvalidOperationException
    {
        internal const string GenericMessage =
            "Decision lease request was rejected.";

        internal DecisionLeaseRejectedException()
            : base(GenericMessage)
        {
        }
    }

    /// <summary>
    /// A lease was valid and its action was consumed, but the exactly-once
    /// execution or sanitized-payload ownership transaction failed.  This is
    /// deliberately distinct from a stale/foreign lease rejection: the caller
    /// must never turn a possibly state-mutating execution failure into a
    /// policy-visible "stale_action" result and retry it as if nothing ran.
    /// </summary>
    internal sealed class DecisionLeaseExecutionFailedException
        : InvalidOperationException
    {
        internal const string GenericMessage =
            "Decision lease execution failed.";

        internal DecisionLeaseExecutionFailedException()
            : base(GenericMessage)
        {
        }
    }

    /// <summary>
    /// Opaque ownership contract for an already-sanitized terminal step result.
    ///
    /// The registry owns only the value returned by DeepCloneOwned.  The caller
    /// owns the original result and every replay clone and must dispose them.  The
    /// interface intentionally has no JSON, wire, reflection, or serialization
    /// surface; the later bridge integration supplies the concrete private owner.
    /// </summary>
    internal interface ISanitizedDecisionTerminalPayloadOwner : IDisposable
    {
        ISanitizedDecisionTerminalPayloadOwner DeepCloneOwned();
    }

    internal sealed class DecisionLeaseRegistryMetrics
    {
        internal int ActiveLeaseCount { get; set; }
        internal int ActiveLeaseCapacity { get; set; }
        internal int TerminalEntryCount { get; set; }
        internal int TerminalEntryCapacity { get; set; }
        internal int BoundMemberCount { get; set; }
        internal int BoundMemberCapacity { get; set; }
        internal int MaximumMembersPerLease { get; set; }
        internal int HighWaterActiveLeaseCount { get; set; }
        internal int HighWaterTerminalEntryCount { get; set; }
        internal int HighWaterBoundMemberCount { get; set; }
        internal long IssuedLeaseCount { get; set; }
        internal long BoundActionSetCount { get; set; }
        internal long ConsumedLeaseCount { get; set; }
        internal long CompletedExecutionCount { get; set; }
        internal long ReplayedResultCount { get; set; }
        internal long InvalidatedLeaseCount { get; set; }
        internal long TerminalEvictionCount { get; set; }
        internal long GenericRejectionCount { get; set; }
        internal long ResourceLimitRejectionCount { get; set; }
        internal long IdentifierCollisionRetryCount { get; set; }
        internal long ExecutionFailureCount { get; set; }
        internal long PayloadCloneFailureCount { get; set; }
        internal long PayloadCleanupFailureCount { get; set; }
    }

    /// <summary>
    /// Caller-owned, bridge-private inputs used to prove that three handshake
    /// calls refer to the same exact decision point.  It is neither a wire model
    /// nor part of EngineState.  Dispose releases its hash copies; immutable CLR
    /// strings remain caller responsibility and are never retained by the registry.
    /// </summary>
    internal sealed class DecisionLeasePrivateContext : IDisposable
    {
        private string _controllerOwner;
        private string _battleAuthority;
        private string _simulationLineage;
        private byte[] _completeEngineStateDigest;
        private long _activeTeamInternalId;
        private long _activeTroopInternalId;
        private long? _activeCommanderInternalId;
        private string _activeTeamRef;
        private string _activeTroopRef;
        private string _activeCommanderRef;
        private byte[] _canonicalPublicObservationDigest;
        private bool _disposed;

        internal DecisionLeasePrivateContext(
            string controllerOwner,
            string battleAuthority,
            string simulationLineage,
            byte[] completeEngineStateDigest,
            long activeTeamInternalId,
            long activeTroopInternalId,
            string activeTeamRef,
            string activeTroopRef,
            byte[] canonicalPublicObservationDigest,
            long? activeCommanderInternalId = null,
            string activeCommanderRef = null)
        {
            if (!DecisionLeaseRegistry.IsBoundedIdentifier(controllerOwner) ||
                !DecisionLeaseRegistry.IsBoundedIdentifier(battleAuthority) ||
                !DecisionLeaseRegistry.IsBoundedIdentifier(simulationLineage) ||
                activeTeamInternalId < 0L ||
                activeTroopInternalId < 0L ||
                !DecisionLeaseRegistry.HasCanonicalOpaqueReferenceSyntax(
                    activeTeamRef, DecisionLeaseRegistry.TeamReferencePrefix) ||
                !DecisionLeaseRegistry.HasCanonicalOpaqueReferenceSyntax(
                    activeTroopRef, DecisionLeaseRegistry.TroopReferencePrefix) ||
                (activeCommanderInternalId.HasValue !=
                    (activeCommanderRef != null)) ||
                (activeCommanderInternalId.HasValue &&
                    (activeCommanderInternalId.Value < 0L ||
                     !DecisionLeaseRegistry.HasCanonicalOpaqueReferenceSyntax(
                         activeCommanderRef,
                         DecisionLeaseRegistry.CommanderReferencePrefix))) ||
                !DecisionLeaseRegistry.IsExactDigest(
                    completeEngineStateDigest) ||
                !DecisionLeaseRegistry.IsExactDigest(
                    canonicalPublicObservationDigest))
            {
                throw new DecisionLeaseRejectedException();
            }

            try
            {
                _controllerOwner = controllerOwner;
                _battleAuthority = battleAuthority;
                _simulationLineage = simulationLineage;
                _completeEngineStateDigest =
                    CloneBytes(completeEngineStateDigest);
                _activeTeamInternalId = activeTeamInternalId;
                _activeTroopInternalId = activeTroopInternalId;
                _activeCommanderInternalId = activeCommanderInternalId;
                _activeTeamRef = activeTeamRef;
                _activeTroopRef = activeTroopRef;
                _activeCommanderRef = activeCommanderRef;
                _canonicalPublicObservationDigest =
                    CloneBytes(canonicalPublicObservationDigest);
            }
            catch
            {
                Dispose();
                throw;
            }
        }

        internal string ControllerOwner
        {
            get
            {
                ThrowIfDisposed();
                return _controllerOwner;
            }
        }

        internal string BattleAuthority
        {
            get
            {
                ThrowIfDisposed();
                return _battleAuthority;
            }
        }

        internal string SimulationLineage
        {
            get
            {
                ThrowIfDisposed();
                return _simulationLineage;
            }
        }

        internal long ActiveTeamInternalId
        {
            get
            {
                ThrowIfDisposed();
                return _activeTeamInternalId;
            }
        }

        internal long ActiveTroopInternalId
        {
            get
            {
                ThrowIfDisposed();
                return _activeTroopInternalId;
            }
        }

        internal long? ActiveCommanderInternalId
        {
            get
            {
                ThrowIfDisposed();
                return _activeCommanderInternalId;
            }
        }

        internal string ActiveTeamRef
        {
            get
            {
                ThrowIfDisposed();
                return _activeTeamRef;
            }
        }

        internal string ActiveTroopRef
        {
            get
            {
                ThrowIfDisposed();
                return _activeTroopRef;
            }
        }

        internal string ActiveCommanderRef
        {
            get
            {
                ThrowIfDisposed();
                return _activeCommanderRef;
            }
        }

        internal byte[] CopyCompleteEngineStateDigest()
        {
            ThrowIfDisposed();
            return CloneBytes(_completeEngineStateDigest);
        }

        internal byte[] CopyCanonicalPublicObservationDigest()
        {
            ThrowIfDisposed();
            return CloneBytes(_canonicalPublicObservationDigest);
        }

        public void Dispose()
        {
            if (_disposed) return;
            DecisionLeaseRegistry.Wipe(_completeEngineStateDigest);
            DecisionLeaseRegistry.Wipe(_canonicalPublicObservationDigest);
            _completeEngineStateDigest = null;
            _canonicalPublicObservationDigest = null;
            _controllerOwner = null;
            _battleAuthority = null;
            _simulationLineage = null;
            _activeTeamRef = null;
            _activeTroopRef = null;
            _activeCommanderRef = null;
            _activeTeamInternalId = 0L;
            _activeTroopInternalId = 0L;
            _activeCommanderInternalId = null;
            _disposed = true;
        }

        private static byte[] CloneBytes(byte[] value)
        {
            var clone = new byte[value.Length];
            Buffer.BlockCopy(value, 0, clone, 0, value.Length);
            return clone;
        }

        private void ThrowIfDisposed()
        {
            if (_disposed)
                throw new ObjectDisposedException(GetType().FullName);
        }
    }

    /// <summary>
    /// Minimal caller-owned authority proof for replaying an already consumed
    /// terminal result.  A winning step may leave no active actor or policy
    /// observation to rebuild, so this type deliberately cannot carry either.
    /// It cannot authorize first execution.
    /// </summary>
    internal sealed class DecisionLeaseReplayAuthorityContext : IDisposable
    {
        private string _controllerOwner;
        private string _battleAuthority;
        private string _simulationLineage;
        private bool _disposed;

        internal DecisionLeaseReplayAuthorityContext(
            string controllerOwner,
            string battleAuthority,
            string simulationLineage)
        {
            if (!DecisionLeaseRegistry.IsBoundedIdentifier(controllerOwner) ||
                !DecisionLeaseRegistry.IsBoundedIdentifier(battleAuthority) ||
                !DecisionLeaseRegistry.IsBoundedIdentifier(simulationLineage))
            {
                throw new DecisionLeaseRejectedException();
            }
            _controllerOwner = controllerOwner;
            _battleAuthority = battleAuthority;
            _simulationLineage = simulationLineage;
        }

        internal string ControllerOwner
        {
            get
            {
                ThrowIfDisposed();
                return _controllerOwner;
            }
        }

        internal string BattleAuthority
        {
            get
            {
                ThrowIfDisposed();
                return _battleAuthority;
            }
        }

        internal string SimulationLineage
        {
            get
            {
                ThrowIfDisposed();
                return _simulationLineage;
            }
        }

        public void Dispose()
        {
            if (_disposed) return;
            _controllerOwner = null;
            _battleAuthority = null;
            _simulationLineage = null;
            _disposed = true;
        }

        private void ThrowIfDisposed()
        {
            if (_disposed)
                throw new ObjectDisposedException(GetType().FullName);
        }
    }

    internal enum DecisionLeasePhase
    {
        ObservationIssued,
        AuthoritativeActionSetBound
    }

    internal enum DecisionLeaseActionSetBindDisposition
    {
        NewlyBound,
        AlreadyBound
    }

    internal enum DecisionLeaseTerminalState
    {
        Invalidated,
        Executing,
        Completed,
        Failed
    }

    /// <summary>
    /// Private, process-local decision handshake registry.
    ///
    /// Tokens are 128 random bits from the operating-system CSPRNG.  The registry
    /// never retains token strings or payloads: lookup uses a keyed 256-bit digest.
    /// Every other private input is independently domain-bound under a separate
    /// OS-generated key before retention.  No game/Unity RNG or type is involved.
    /// </summary>
    internal sealed class DecisionLeaseRegistry : IDisposable
    {
        internal const string TokenPrefix = "dec_";
        internal const string TeamReferencePrefix = "tm_";
        internal const string TroopReferencePrefix = "tr_";
        internal const string CommanderReferencePrefix = "cmd_";
        internal const int TokenPayloadBytes = 16;
        internal const int TokenPayloadCharacters = 22;
        internal const int DigestBytes = 32;
        internal const int BindingKeyBytes = 32;
        internal const int MaximumIdentifierCharacters = 512;
        internal const int MaximumTokenCollisionAttempts = 32;
        internal const int DefaultActiveLeaseCapacity = 1024;
        internal const int DefaultTerminalEntryCapacity = 4096;
        internal const int DefaultMaximumMembersPerLease = 16384;
        internal const int DefaultBoundMemberFingerprintCapacity = 65536;

        private const string BindingDomainPrefix =
            "combatgod.decision-lease/private-binding/v1";
        private const string OwnerBindingDomain = "controller-owner";
        private const string BattleAuthorityBindingDomain = "battle-authority";
        private const string SimulationLineageBindingDomain = "simulation-lineage";
        private const string CompleteEngineStateBindingDomain =
            "complete-engine-state";
        private const string ActorBindingDomain = "authoritative-actor";
        private const string ObservationBindingDomain =
            "canonical-public-agent-observation";
        private const string TokenBindingDomain = "decision-token";
        private const string ActionSetBindingDomain =
            "canonical-ordered-legal-action-set";
        private const string OrderedMembersBindingDomain =
            "ordered-action-member-fingerprints";
        private const string ActionMemberBindingDomain =
            "exact-action-member-fingerprint";
        private const string RequestBindingDomain = "exact-step-request-fingerprint";

        private static readonly char[] Base64UrlAlphabet =
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
                .ToCharArray();

        private class ComputedReplayAuthority : IDisposable
        {
            internal byte[] OwnerBinding;
            internal byte[] BattleAuthorityBinding;
            internal byte[] SimulationLineageBinding;

            public virtual void Dispose()
            {
                Wipe(OwnerBinding);
                Wipe(BattleAuthorityBinding);
                Wipe(SimulationLineageBinding);
                OwnerBinding = null;
                BattleAuthorityBinding = null;
                SimulationLineageBinding = null;
            }
        }

        private sealed class ComputedContext : ComputedReplayAuthority
        {
            internal byte[] CompleteEngineStateBinding;
            internal byte[] ActorBinding;
            internal byte[] ObservationBinding;

            public override void Dispose()
            {
                base.Dispose();
                Wipe(CompleteEngineStateBinding);
                Wipe(ActorBinding);
                Wipe(ObservationBinding);
                CompleteEngineStateBinding = null;
                ActorBinding = null;
                ObservationBinding = null;
            }
        }

        private sealed class ComputedActionSet : IDisposable
        {
            internal byte[] CanonicalActionSetBinding;
            internal byte[] OrderedMembersBinding;
            internal List<byte[]> MemberBindings;

            internal void TransferTo(ActiveLease lease)
            {
                lease.CanonicalActionSetBinding = CanonicalActionSetBinding;
                lease.OrderedMembersBinding = OrderedMembersBinding;
                lease.MemberBindings = MemberBindings;
                CanonicalActionSetBinding = null;
                OrderedMembersBinding = null;
                MemberBindings = null;
            }

            public void Dispose()
            {
                Wipe(CanonicalActionSetBinding);
                Wipe(OrderedMembersBinding);
                WipeAll(MemberBindings);
                CanonicalActionSetBinding = null;
                OrderedMembersBinding = null;
                MemberBindings = null;
            }
        }

        private sealed class ActiveLease : IDisposable
        {
            internal byte[] TokenBinding;
            internal byte[] OwnerBinding;
            internal byte[] BattleAuthorityBinding;
            internal byte[] SimulationLineageBinding;
            internal byte[] CompleteEngineStateBinding;
            internal byte[] ActorBinding;
            internal byte[] ObservationBinding;
            internal DecisionLeasePhase Phase;
            internal byte[] CanonicalActionSetBinding;
            internal byte[] OrderedMembersBinding;
            internal List<byte[]> MemberBindings;

            internal ActiveLease(byte[] tokenBinding, ComputedContext context)
            {
                try
                {
                    TokenBinding = CloneBytes(tokenBinding);
                    OwnerBinding = CloneBytes(context.OwnerBinding);
                    BattleAuthorityBinding =
                        CloneBytes(context.BattleAuthorityBinding);
                    SimulationLineageBinding =
                        CloneBytes(context.SimulationLineageBinding);
                    CompleteEngineStateBinding =
                        CloneBytes(context.CompleteEngineStateBinding);
                    ActorBinding = CloneBytes(context.ActorBinding);
                    ObservationBinding = CloneBytes(context.ObservationBinding);
                    Phase = DecisionLeasePhase.ObservationIssued;
                }
                catch
                {
                    Dispose();
                    throw;
                }
            }

            internal int MemberCount => MemberBindings == null
                ? 0
                : MemberBindings.Count;

            public void Dispose()
            {
                Wipe(TokenBinding);
                Wipe(OwnerBinding);
                Wipe(BattleAuthorityBinding);
                Wipe(SimulationLineageBinding);
                Wipe(CompleteEngineStateBinding);
                Wipe(ActorBinding);
                Wipe(ObservationBinding);
                Wipe(CanonicalActionSetBinding);
                Wipe(OrderedMembersBinding);
                WipeAll(MemberBindings);
                TokenBinding = null;
                OwnerBinding = null;
                BattleAuthorityBinding = null;
                SimulationLineageBinding = null;
                CompleteEngineStateBinding = null;
                ActorBinding = null;
                ObservationBinding = null;
                CanonicalActionSetBinding = null;
                OrderedMembersBinding = null;
                MemberBindings = null;
            }
        }

        private sealed class TerminalLease : IDisposable
        {
            internal byte[] TokenBinding;
            internal byte[] OwnerBinding;
            internal byte[] BattleAuthorityBinding;
            internal byte[] SimulationLineageBinding;
            internal byte[] ActionMemberBinding;
            internal byte[] RequestBinding;
            internal DecisionLeaseTerminalState State;
            internal ISanitizedDecisionTerminalPayloadOwner Payload;
            internal LinkedListNode<TerminalLease> RecencyNode;

            internal TerminalLease(
                ActiveLease active,
                DecisionLeaseTerminalState state,
                byte[] actionMemberBinding = null,
                byte[] requestBinding = null)
            {
                try
                {
                    TokenBinding = CloneBytes(active.TokenBinding);
                    OwnerBinding = CloneBytes(active.OwnerBinding);
                    BattleAuthorityBinding =
                        CloneBytes(active.BattleAuthorityBinding);
                    SimulationLineageBinding =
                        CloneBytes(active.SimulationLineageBinding);
                    ActionMemberBinding =
                        CloneBytesOrNull(actionMemberBinding);
                    RequestBinding = CloneBytesOrNull(requestBinding);
                    State = state;
                }
                catch
                {
                    Dispose();
                    throw;
                }
            }

            public void Dispose()
            {
                Wipe(TokenBinding);
                Wipe(OwnerBinding);
                Wipe(BattleAuthorityBinding);
                Wipe(SimulationLineageBinding);
                Wipe(ActionMemberBinding);
                Wipe(RequestBinding);
                TokenBinding = null;
                OwnerBinding = null;
                BattleAuthorityBinding = null;
                SimulationLineageBinding = null;
                ActionMemberBinding = null;
                RequestBinding = null;
                RecencyNode = null;
            }
        }

        private readonly object _gate = new object();
        private readonly int _activeLeaseCapacity;
        private readonly int _terminalEntryCapacity;
        private readonly int _maximumMembersPerLease;
        private readonly int _boundMemberFingerprintCapacity;
        private readonly List<ActiveLease> _activeLeases;
        private readonly LinkedList<TerminalLease> _terminalEntries;
        private RandomNumberGenerator _entropy;
        private byte[] _bindingKey;
        private int _boundMemberFingerprintCount;
        private int _highWaterActiveLeaseCount;
        private int _highWaterTerminalEntryCount;
        private int _highWaterBoundMemberFingerprintCount;
        private long _issuedLeaseCount;
        private long _boundActionSetCount;
        private long _consumedLeaseCount;
        private long _completedExecutionCount;
        private long _replayedResultCount;
        private long _invalidatedLeaseCount;
        private long _terminalEvictionCount;
        private long _genericRejectionCount;
        private long _resourceLimitRejectionCount;
        private long _tokenCollisionRetryCount;
        private long _executionFailureCount;
        private long _payloadCloneFailureCount;
        private long _payloadCleanupFailureCount;
        private bool _executionInProgress;
        private bool _disposed;

        internal DecisionLeaseRegistry()
            : this(
                DefaultActiveLeaseCapacity,
                DefaultTerminalEntryCapacity,
                DefaultMaximumMembersPerLease,
                DefaultBoundMemberFingerprintCapacity)
        {
        }

        internal DecisionLeaseRegistry(
            int activeLeaseCapacity,
            int terminalEntryCapacity,
            int maximumMembersPerLease,
            int boundMemberFingerprintCapacity)
        {
            if (activeLeaseCapacity <= 0 ||
                terminalEntryCapacity <= 0 ||
                maximumMembersPerLease <= 0 ||
                boundMemberFingerprintCapacity <= 0 ||
                maximumMembersPerLease > boundMemberFingerprintCapacity)
            {
                throw new DecisionLeaseRejectedException();
            }

            _activeLeaseCapacity = activeLeaseCapacity;
            _terminalEntryCapacity = terminalEntryCapacity;
            _maximumMembersPerLease = maximumMembersPerLease;
            _boundMemberFingerprintCapacity =
                boundMemberFingerprintCapacity;
            _activeLeases = new List<ActiveLease>(
                Math.Min(activeLeaseCapacity, 256));
            _terminalEntries = new LinkedList<TerminalLease>();
            _bindingKey = new byte[BindingKeyBytes];
            try
            {
                _entropy = RandomNumberGenerator.Create();
                _entropy.GetBytes(_bindingKey);
            }
            catch
            {
                _entropy?.Dispose();
                _entropy = null;
                Wipe(_bindingKey);
                _bindingKey = null;
                throw;
            }
        }

        /// <summary>
        /// Issues a new observation-phase lease.  Successful issuance retires the
        /// previous unresolved lease for the same battle authority, including an
        /// authority transfer to another controller owner.
        /// </summary>
        internal string IssueObservationLease(
            DecisionLeasePrivateContext context)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                if (context == null) throw Reject();

                ComputedContext computed = null;
                ActiveLease replacement = null;
                byte[] tokenPayload = null;
                byte[] tokenBinding = null;
                try
                {
                    computed = ComputeContext(context);
                    var existing = FindActiveByBattleAuthority(
                        computed.BattleAuthorityBinding);
                    if (existing == null &&
                        _activeLeases.Count >= _activeLeaseCapacity)
                    {
                        throw RejectResourceLimit();
                    }

                    tokenPayload = new byte[TokenPayloadBytes];
                    string token = null;
                    for (var attempt = 0;
                         attempt < MaximumTokenCollisionAttempts;
                         attempt++)
                    {
                        _entropy.GetBytes(tokenPayload);
                        tokenBinding = ComputeBinding(
                            TokenBindingDomain, tokenPayload);
                        if (!ContainsTokenBinding(tokenBinding))
                        {
                            token = TokenPrefix + EncodeBase64Url128(tokenPayload);
                            break;
                        }
                        SaturatingIncrement(ref _tokenCollisionRetryCount);
                        Wipe(tokenBinding);
                        tokenBinding = null;
                    }
                    if (token == null) throw RejectResourceLimit();

                    replacement = new ActiveLease(tokenBinding, computed);
                    if (existing != null)
                        RetireActiveAsInvalidated(existing);
                    _activeLeases.Add(replacement);
                    replacement = null;
                    SaturatingIncrement(ref _issuedLeaseCount);
                    UpdateHighWaterMarks();
                    return token;
                }
                finally
                {
                    replacement?.Dispose();
                    computed?.Dispose();
                    Wipe(tokenPayload);
                    Wipe(tokenBinding);
                }
            }
        }

        /// <summary>
        /// Advances observation_issued to authoritative_action_set_bound.  An
        /// exact retry of the same canonical set is idempotent; every changed set,
        /// ordering, member, context, owner, lineage, or token fails generically.
        /// </summary>
        internal DecisionLeaseActionSetBindDisposition BindAuthoritativeActionSet(
            string token,
            DecisionLeasePrivateContext context,
            byte[] canonicalOrderedLegalActionSetDigest,
            IReadOnlyList<byte[]> exactOrderedMemberFingerprints)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                if (context == null) throw Reject();

                ComputedContext computed = null;
                ComputedActionSet actionSet = null;
                byte[] tokenBinding = null;
                try
                {
                    computed = ComputeContext(context);
                    tokenBinding = ComputeTokenBinding(token);
                    var active = FindActiveByToken(tokenBinding);
                    if (active == null || !ContextMatches(active, computed))
                        throw Reject();

                    actionSet = ComputeActionSet(
                        canonicalOrderedLegalActionSetDigest,
                        exactOrderedMemberFingerprints);

                    if (active.Phase ==
                        DecisionLeasePhase.AuthoritativeActionSetBound)
                    {
                        if (!ActionSetMatches(active, actionSet))
                            throw Reject();
                        return DecisionLeaseActionSetBindDisposition.AlreadyBound;
                    }
                    if (active.Phase != DecisionLeasePhase.ObservationIssued)
                        throw Reject();
                    if (actionSet.MemberBindings.Count >
                        _boundMemberFingerprintCapacity -
                            _boundMemberFingerprintCount)
                    {
                        throw RejectResourceLimit();
                    }

                    var count = actionSet.MemberBindings.Count;
                    actionSet.TransferTo(active);
                    active.Phase =
                        DecisionLeasePhase.AuthoritativeActionSetBound;
                    _boundMemberFingerprintCount += count;
                    SaturatingIncrement(ref _boundActionSetCount);
                    UpdateHighWaterMarks();
                    return DecisionLeaseActionSetBindDisposition.NewlyBound;
                }
                finally
                {
                    computed?.Dispose();
                    actionSet?.Dispose();
                    Wipe(tokenBinding);
                }
            }
        }

        /// <summary>
        /// Proves that an action-set request owns the current observation-phase
        /// lease before the adapter performs any potentially expensive SoC legality
        /// enumeration. BindAuthoritativeActionSet remains the atomic phase change.
        /// </summary>
        internal void AuthorizeActionSetEnumeration(
            string token,
            DecisionLeasePrivateContext context)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                if (context == null) throw Reject();

                ComputedContext computed = null;
                byte[] tokenBinding = null;
                try
                {
                    computed = ComputeContext(context);
                    tokenBinding = ComputeTokenBinding(token);
                    var active = FindActiveByToken(tokenBinding);
                    if (active == null ||
                        active.Phase != DecisionLeasePhase.ObservationIssued ||
                        !ContextMatches(active, computed))
                    {
                        throw Reject();
                    }
                }
                finally
                {
                    computed?.Dispose();
                    Wipe(tokenBinding);
                }
            }
        }

        /// <summary>
        /// Private factorized-target guard.  It proves that a refinement starts
        /// from one exact member of the already bound authoritative action set.
        /// No membership/status value is returned.
        /// </summary>
        internal void AuthorizeBoundActionMember(
            string token,
            DecisionLeasePrivateContext context,
            byte[] canonicalOrderedLegalActionSetDigest,
            byte[] exactMemberFingerprint)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                if (context == null) throw Reject();

                ComputedContext computed = null;
                byte[] tokenBinding = null;
                byte[] actionSetBinding = null;
                byte[] memberBinding = null;
                try
                {
                    if (!IsExactDigest(canonicalOrderedLegalActionSetDigest) ||
                        !IsExactDigest(exactMemberFingerprint))
                    {
                        throw Reject();
                    }
                    computed = ComputeContext(context);
                    tokenBinding = ComputeTokenBinding(token);
                    actionSetBinding = ComputeBinding(
                        ActionSetBindingDomain,
                        canonicalOrderedLegalActionSetDigest);
                    memberBinding = ComputeBinding(
                        ActionMemberBindingDomain, exactMemberFingerprint);
                    var active = FindActiveByToken(tokenBinding);
                    if (active == null ||
                        active.Phase !=
                            DecisionLeasePhase.AuthoritativeActionSetBound ||
                        !ContextMatches(active, computed) ||
                        !FixedTimeEquals(
                            active.CanonicalActionSetBinding,
                            actionSetBinding) ||
                        !ContainsMember(active.MemberBindings, memberBinding))
                    {
                        throw Reject();
                    }
                }
                finally
                {
                    computed?.Dispose();
                    Wipe(tokenBinding);
                    Wipe(actionSetBinding);
                    Wipe(memberBinding);
                }
            }
        }

        /// <summary>
        /// Atomically consumes a bound lease before invoking executeExactlyOnce.
        /// A same-token, same-owner/context, same-action, same-request retry returns
        /// a new caller-owned clone of the cached sanitized payload.  It can never
        /// invoke executeExactlyOnce twice for the same retained terminal lease.
        /// </summary>
        internal ISanitizedDecisionTerminalPayloadOwner ConsumeOrReplay(
            string token,
            DecisionLeasePrivateContext context,
            byte[] exactActionMemberFingerprint,
            byte[] exactStepRequestFingerprint,
            Func<ISanitizedDecisionTerminalPayloadOwner> executeExactlyOnce)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                if (context == null ||
                    executeExactlyOnce == null ||
                    !IsExactDigest(exactActionMemberFingerprint) ||
                    !IsExactDigest(exactStepRequestFingerprint))
                {
                    throw Reject();
                }

                ComputedContext computed = null;
                byte[] tokenBinding = null;
                byte[] actionBinding = null;
                byte[] requestBinding = null;
                try
                {
                    computed = ComputeContext(context);
                    tokenBinding = ComputeTokenBinding(token);
                    actionBinding = ComputeBinding(
                        ActionMemberBindingDomain,
                        exactActionMemberFingerprint);
                    requestBinding = ComputeBinding(
                        RequestBindingDomain,
                        exactStepRequestFingerprint);

                    var active = FindActiveByToken(tokenBinding);
                    if (active == null)
                    {
                        return ReplayTerminalOrReject(
                            tokenBinding,
                            computed,
                            actionBinding,
                            requestBinding);
                    }
                    if (active.Phase !=
                            DecisionLeasePhase.AuthoritativeActionSetBound ||
                        !ContextMatches(active, computed) ||
                        !ContainsMember(active.MemberBindings, actionBinding))
                    {
                        throw Reject();
                    }

                    var terminal = new TerminalLease(
                        active,
                        DecisionLeaseTerminalState.Executing,
                        actionBinding,
                        requestBinding);
                    try
                    {
                        AddTerminal(terminal);
                    }
                    catch
                    {
                        terminal.Dispose();
                        throw;
                    }

                    RemoveActive(active);
                    SaturatingIncrement(ref _consumedLeaseCount);
                    _executionInProgress = true;
                    ISanitizedDecisionTerminalPayloadOwner original = null;
                    ISanitizedDecisionTerminalPayloadOwner cached = null;
                    try
                    {
                        original = executeExactlyOnce();
                        if (original == null)
                            throw new DecisionLeaseRejectedException();
                        try
                        {
                            cached = original.DeepCloneOwned();
                        }
                        catch
                        {
                            SaturatingIncrement(
                                ref _payloadCloneFailureCount);
                            throw;
                        }
                        if (cached == null || ReferenceEquals(cached, original))
                        {
                            SaturatingIncrement(
                                ref _payloadCloneFailureCount);
                            throw new DecisionLeaseRejectedException();
                        }
                        terminal.Payload = cached;
                        cached = null;
                        terminal.State = DecisionLeaseTerminalState.Completed;
                        SaturatingIncrement(ref _completedExecutionCount);
                        return original;
                    }
                    catch
                    {
                        terminal.State = DecisionLeaseTerminalState.Failed;
                        SafeDisposePayload(cached);
                        SafeDisposePayload(original);
                        SaturatingIncrement(ref _executionFailureCount);
                        throw new DecisionLeaseExecutionFailedException();
                    }
                    finally
                    {
                        _executionInProgress = false;
                    }
                }
                finally
                {
                    computed?.Dispose();
                    Wipe(tokenBinding);
                    Wipe(actionBinding);
                    Wipe(requestBinding);
                }
            }
        }

        /// <summary>
        /// Replays only an already completed terminal result.  It accepts no
        /// callback and no actor/state/observation material, so it cannot execute
        /// or consume an active lease.  This is the lost-ACK path after a winning
        /// step has removed the active team/troop/commander.
        /// </summary>
        internal ISanitizedDecisionTerminalPayloadOwner
            ReplayConsumedTerminalResult(
                string token,
                DecisionLeaseReplayAuthorityContext authority,
                byte[] exactActionMemberFingerprint,
                byte[] exactStepRequestFingerprint)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                if (authority == null ||
                    !IsExactDigest(exactActionMemberFingerprint) ||
                    !IsExactDigest(exactStepRequestFingerprint))
                {
                    throw Reject();
                }

                ComputedReplayAuthority computed = null;
                byte[] tokenBinding = null;
                byte[] actionBinding = null;
                byte[] requestBinding = null;
                try
                {
                    computed = ComputeReplayAuthority(authority);
                    tokenBinding = ComputeTokenBinding(token);
                    actionBinding = ComputeBinding(
                        ActionMemberBindingDomain,
                        exactActionMemberFingerprint);
                    requestBinding = ComputeBinding(
                        RequestBindingDomain,
                        exactStepRequestFingerprint);
                    return ReplayTerminalOrReject(
                        tokenBinding,
                        computed,
                        actionBinding,
                        requestBinding);
                }
                finally
                {
                    computed?.Dispose();
                    Wipe(tokenBinding);
                    Wipe(actionBinding);
                    Wipe(requestBinding);
                }
            }
        }

        /// <summary>
        /// Adapter-only lost-ack probe.  Absence of a terminal entry is the sole
        /// non-exceptional negative result; a retained token with a wrong owner,
        /// authority, lineage, action, request, state, or payload still fails through
        /// the one generic rejection.  This lets the adapter try the post-step replay
        /// ledger before reconstructing a now-obsolete pre-step private context.
        /// </summary>
        internal bool TryReplayConsumedTerminalResult(
            string token,
            DecisionLeaseReplayAuthorityContext authority,
            byte[] exactActionMemberFingerprint,
            byte[] exactStepRequestFingerprint,
            out ISanitizedDecisionTerminalPayloadOwner payload)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                payload = null;
                if (authority == null ||
                    !IsExactDigest(exactActionMemberFingerprint) ||
                    !IsExactDigest(exactStepRequestFingerprint))
                {
                    throw Reject();
                }

                ComputedReplayAuthority computed = null;
                byte[] tokenBinding = null;
                byte[] actionBinding = null;
                byte[] requestBinding = null;
                try
                {
                    computed = ComputeReplayAuthority(authority);
                    tokenBinding = ComputeTokenBinding(token);
                    if (FindTerminalByToken(tokenBinding) == null)
                        return false;
                    actionBinding = ComputeBinding(
                        ActionMemberBindingDomain,
                        exactActionMemberFingerprint);
                    requestBinding = ComputeBinding(
                        RequestBindingDomain,
                        exactStepRequestFingerprint);
                    payload = ReplayTerminalOrReject(
                        tokenBinding,
                        computed,
                        actionBinding,
                        requestBinding);
                    return true;
                }
                finally
                {
                    computed?.Dispose();
                    Wipe(tokenBinding);
                    Wipe(actionBinding);
                    Wipe(requestBinding);
                }
            }
        }

        /// <summary>
        /// Idempotent lifecycle invalidation for one owner/battle authority.  A
        /// wrong owner cannot invalidate another owner's active lease.
        /// </summary>
        internal void InvalidateAuthority(
            string controllerOwner,
            string battleAuthority)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                if (!IsBoundedIdentifier(controllerOwner) ||
                    !IsBoundedIdentifier(battleAuthority))
                {
                    throw Reject();
                }

                byte[] ownerBytes = null;
                byte[] battleBytes = null;
                byte[] ownerBinding = null;
                byte[] battleBinding = null;
                try
                {
                    ownerBytes = Encoding.UTF8.GetBytes(controllerOwner);
                    battleBytes = Encoding.UTF8.GetBytes(battleAuthority);
                    ownerBinding = ComputeBinding(
                        OwnerBindingDomain, ownerBytes);
                    battleBinding = ComputeBinding(
                        BattleAuthorityBindingDomain, battleBytes);
                    var active = FindActiveByBattleAuthority(battleBinding);
                    if (active == null) return;
                    if (!FixedTimeEquals(active.OwnerBinding, ownerBinding))
                        throw Reject();
                    RetireActiveAsInvalidated(active);
                }
                finally
                {
                    Wipe(ownerBytes);
                    Wipe(battleBytes);
                    Wipe(ownerBinding);
                    Wipe(battleBinding);
                }
            }
        }

        /// <summary>
        /// Privileged lifecycle invalidation after the engine-controller credential
        /// has already been validated by the adapter.  It deliberately accepts no
        /// controller owner: restore/fork/destroy/authority replacement must retire
        /// whichever private controller currently owns the battle authority.  Active
        /// leases become non-replayable tombstones and completed cached payloads are
        /// released while their token bindings remain bounded against ABA reuse.
        /// </summary>
        internal void InvalidateBattleAuthority(string battleAuthority)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                if (!IsBoundedIdentifier(battleAuthority)) throw Reject();

                byte[] battleBytes = null;
                byte[] battleBinding = null;
                try
                {
                    battleBytes = Encoding.UTF8.GetBytes(battleAuthority);
                    battleBinding = ComputeBinding(
                        BattleAuthorityBindingDomain, battleBytes);
                    var active = FindActiveByBattleAuthority(battleBinding);
                    if (active != null)
                        RetireActiveAsInvalidated(active);

                    foreach (var terminal in _terminalEntries)
                    {
                        if (!FixedTimeEquals(
                                terminal.BattleAuthorityBinding,
                                battleBinding))
                            continue;
                        SafeDisposePayload(terminal.Payload);
                        terminal.Payload = null;
                        terminal.State = DecisionLeaseTerminalState.Invalidated;
                    }
                }
                finally
                {
                    Wipe(battleBytes);
                    Wipe(battleBinding);
                }
            }
        }

        /// <summary>
        /// Retires only an unresolved lease after the authoritative battle becomes
        /// terminal. Completed step payloads remain replayable for lost-ACK retry;
        /// engine-controller lifecycle changes use InvalidateBattleAuthority instead.
        /// </summary>
        internal void InvalidateActiveBattleAuthority(string battleAuthority)
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                if (!IsBoundedIdentifier(battleAuthority)) throw Reject();

                byte[] battleBytes = null;
                byte[] battleBinding = null;
                try
                {
                    battleBytes = Encoding.UTF8.GetBytes(battleAuthority);
                    battleBinding = ComputeBinding(
                        BattleAuthorityBindingDomain, battleBytes);
                    var active = FindActiveByBattleAuthority(battleBinding);
                    if (active != null)
                        RetireActiveAsInvalidated(active);
                }
                finally
                {
                    Wipe(battleBytes);
                    Wipe(battleBinding);
                }
            }
        }

        /// <summary>
        /// Invalidates every unresolved lease.  Reset/shutdown integration uses
        /// this rather than snapshotting or reconstructing lease state.
        /// </summary>
        internal void InvalidateAll()
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                while (_activeLeases.Count != 0)
                    RetireActiveAsInvalidated(
                        _activeLeases[_activeLeases.Count - 1]);
            }
        }

        internal DecisionLeaseRegistryMetrics Metrics()
        {
            lock (_gate)
            {
                EnsureAvailableForRequest();
                return new DecisionLeaseRegistryMetrics
                {
                    ActiveLeaseCount = _activeLeases.Count,
                    ActiveLeaseCapacity = _activeLeaseCapacity,
                    TerminalEntryCount = _terminalEntries.Count,
                    TerminalEntryCapacity = _terminalEntryCapacity,
                    BoundMemberCount =
                        _boundMemberFingerprintCount,
                    BoundMemberCapacity =
                        _boundMemberFingerprintCapacity,
                    MaximumMembersPerLease = _maximumMembersPerLease,
                    HighWaterActiveLeaseCount = _highWaterActiveLeaseCount,
                    HighWaterTerminalEntryCount = _highWaterTerminalEntryCount,
                    HighWaterBoundMemberCount =
                        _highWaterBoundMemberFingerprintCount,
                    IssuedLeaseCount = _issuedLeaseCount,
                    BoundActionSetCount = _boundActionSetCount,
                    ConsumedLeaseCount = _consumedLeaseCount,
                    CompletedExecutionCount = _completedExecutionCount,
                    ReplayedResultCount = _replayedResultCount,
                    InvalidatedLeaseCount = _invalidatedLeaseCount,
                    TerminalEvictionCount = _terminalEvictionCount,
                    GenericRejectionCount = _genericRejectionCount,
                    ResourceLimitRejectionCount =
                        _resourceLimitRejectionCount,
                    IdentifierCollisionRetryCount =
                        _tokenCollisionRetryCount,
                    ExecutionFailureCount = _executionFailureCount,
                    PayloadCloneFailureCount = _payloadCloneFailureCount,
                    PayloadCleanupFailureCount = _payloadCleanupFailureCount
                };
            }
        }

        public void Dispose()
        {
            lock (_gate)
            {
                if (_disposed) return;
                if (_executionInProgress)
                    throw new DecisionLeaseRejectedException();

                foreach (var active in _activeLeases)
                    active.Dispose();
                _activeLeases.Clear();
                _boundMemberFingerprintCount = 0;

                while (_terminalEntries.First != null)
                {
                    var terminal = _terminalEntries.First.Value;
                    _terminalEntries.RemoveFirst();
                    SafeDisposePayload(terminal.Payload);
                    terminal.Payload = null;
                    terminal.Dispose();
                }

                Wipe(_bindingKey);
                _bindingKey = null;
                _entropy.Dispose();
                _entropy = null;
                _disposed = true;
            }
        }

        internal static bool HasCanonicalTokenSyntax(string token)
        {
            if (token == null ||
                token.Length != TokenPrefix.Length + TokenPayloadCharacters ||
                !token.StartsWith(TokenPrefix, StringComparison.Ordinal))
            {
                return false;
            }
            byte[] decoded = null;
            try
            {
                return TryDecodeCanonicalBase64Url128(
                    token, TokenPrefix.Length, out decoded);
            }
            finally
            {
                Wipe(decoded);
            }
        }

        internal static bool HasCanonicalOpaqueReferenceSyntax(
            string value,
            string prefix)
        {
            if (value == null || prefix == null ||
                value.Length != prefix.Length + TokenPayloadCharacters ||
                !value.StartsWith(prefix, StringComparison.Ordinal))
            {
                return false;
            }
            byte[] decoded = null;
            try
            {
                return TryDecodeCanonicalBase64Url128(
                    value, prefix.Length, out decoded);
            }
            finally
            {
                Wipe(decoded);
            }
        }

        internal static bool IsBoundedIdentifier(string value)
        {
            return !string.IsNullOrWhiteSpace(value) &&
                   value.Length <= MaximumIdentifierCharacters;
        }

        internal static bool IsExactDigest(byte[] value)
        {
            return value != null && value.Length == DigestBytes;
        }

        internal static void Wipe(byte[] value)
        {
            if (value == null) return;
            for (var index = 0; index < value.Length; index++)
                System.Threading.Volatile.Write(ref value[index], (byte)0);
        }

        private ISanitizedDecisionTerminalPayloadOwner ReplayTerminalOrReject(
            byte[] tokenBinding,
            ComputedReplayAuthority context,
            byte[] actionBinding,
            byte[] requestBinding)
        {
            var terminal = FindTerminalByToken(tokenBinding);
            if (terminal == null ||
                terminal.State != DecisionLeaseTerminalState.Completed ||
                terminal.Payload == null ||
                !TerminalReplayAuthorityMatches(terminal, context) ||
                !FixedTimeEquals(
                    terminal.ActionMemberBinding, actionBinding) ||
                !FixedTimeEquals(terminal.RequestBinding, requestBinding))
            {
                throw Reject();
            }

            ISanitizedDecisionTerminalPayloadOwner clone = null;
            _executionInProgress = true;
            try
            {
                clone = terminal.Payload.DeepCloneOwned();
                if (clone == null || ReferenceEquals(clone, terminal.Payload))
                {
                    clone = null;
                    SaturatingIncrement(ref _payloadCloneFailureCount);
                    throw Reject();
                }
                TouchTerminal(terminal);
                SaturatingIncrement(ref _replayedResultCount);
                return clone;
            }
            catch (DecisionLeaseRejectedException)
            {
                throw;
            }
            catch
            {
                SafeDisposePayload(clone);
                SaturatingIncrement(ref _payloadCloneFailureCount);
                throw Reject();
            }
            finally
            {
                _executionInProgress = false;
            }
        }

        private void RetireActiveAsInvalidated(ActiveLease active)
        {
            var terminal = new TerminalLease(
                active, DecisionLeaseTerminalState.Invalidated);
            try
            {
                AddTerminal(terminal);
            }
            catch
            {
                terminal.Dispose();
                throw;
            }
            RemoveActive(active);
            SaturatingIncrement(ref _invalidatedLeaseCount);
        }

        private void RemoveActive(ActiveLease active)
        {
            if (!_activeLeases.Remove(active))
                throw new InvalidOperationException(
                    "Decision lease registry invariant failed.");
            _boundMemberFingerprintCount -= active.MemberCount;
            if (_boundMemberFingerprintCount < 0)
                throw new InvalidOperationException(
                    "Decision lease registry invariant failed.");
            active.Dispose();
        }

        private void AddTerminal(TerminalLease terminal)
        {
            if (terminal == null ||
                FindTerminalByToken(terminal.TokenBinding) != null)
            {
                throw new InvalidOperationException(
                    "Decision lease registry invariant failed.");
            }
            if (_terminalEntries.Count == _terminalEntryCapacity)
            {
                var oldest = _terminalEntries.First.Value;
                _terminalEntries.RemoveFirst();
                oldest.RecencyNode = null;
                SafeDisposePayload(oldest.Payload);
                oldest.Payload = null;
                oldest.Dispose();
                SaturatingIncrement(ref _terminalEvictionCount);
            }
            terminal.RecencyNode = _terminalEntries.AddLast(terminal);
            if (_terminalEntries.Count > _highWaterTerminalEntryCount)
                _highWaterTerminalEntryCount = _terminalEntries.Count;
        }

        private void TouchTerminal(TerminalLease terminal)
        {
            if (terminal.RecencyNode == null)
                throw new InvalidOperationException(
                    "Decision lease registry invariant failed.");
            _terminalEntries.Remove(terminal.RecencyNode);
            _terminalEntries.AddLast(terminal.RecencyNode);
        }

        private ActiveLease FindActiveByBattleAuthority(
            byte[] battleAuthorityBinding)
        {
            foreach (var active in _activeLeases)
            {
                if (FixedTimeEquals(
                    active.BattleAuthorityBinding,
                    battleAuthorityBinding))
                {
                    return active;
                }
            }
            return null;
        }

        private ActiveLease FindActiveByToken(byte[] tokenBinding)
        {
            foreach (var active in _activeLeases)
            {
                if (FixedTimeEquals(active.TokenBinding, tokenBinding))
                    return active;
            }
            return null;
        }

        private TerminalLease FindTerminalByToken(byte[] tokenBinding)
        {
            foreach (var terminal in _terminalEntries)
            {
                if (FixedTimeEquals(terminal.TokenBinding, tokenBinding))
                    return terminal;
            }
            return null;
        }

        private bool ContainsTokenBinding(byte[] tokenBinding)
        {
            return FindActiveByToken(tokenBinding) != null ||
                   FindTerminalByToken(tokenBinding) != null;
        }

        private static bool ContextMatches(
            ActiveLease active,
            ComputedContext context)
        {
            return FixedTimeEquals(active.OwnerBinding, context.OwnerBinding) &&
                   FixedTimeEquals(
                       active.BattleAuthorityBinding,
                       context.BattleAuthorityBinding) &&
                   FixedTimeEquals(
                       active.SimulationLineageBinding,
                       context.SimulationLineageBinding) &&
                   FixedTimeEquals(
                       active.CompleteEngineStateBinding,
                       context.CompleteEngineStateBinding) &&
                   FixedTimeEquals(active.ActorBinding, context.ActorBinding) &&
                   FixedTimeEquals(
                       active.ObservationBinding,
                       context.ObservationBinding);
        }

        private static bool TerminalReplayAuthorityMatches(
            TerminalLease terminal,
            ComputedReplayAuthority context)
        {
            return FixedTimeEquals(
                       terminal.OwnerBinding, context.OwnerBinding) &&
                   FixedTimeEquals(
                       terminal.BattleAuthorityBinding,
                       context.BattleAuthorityBinding) &&
                   FixedTimeEquals(
                       terminal.SimulationLineageBinding,
                       context.SimulationLineageBinding);
        }

        private static bool ActionSetMatches(
            ActiveLease active,
            ComputedActionSet computed)
        {
            if (!FixedTimeEquals(
                    active.CanonicalActionSetBinding,
                    computed.CanonicalActionSetBinding) ||
                !FixedTimeEquals(
                    active.OrderedMembersBinding,
                    computed.OrderedMembersBinding) ||
                active.MemberCount != computed.MemberBindings.Count)
            {
                return false;
            }
            for (var index = 0; index < active.MemberCount; index++)
            {
                if (!FixedTimeEquals(
                    active.MemberBindings[index],
                    computed.MemberBindings[index]))
                {
                    return false;
                }
            }
            return true;
        }

        private static bool ContainsMember(
            IReadOnlyList<byte[]> members,
            byte[] candidate)
        {
            if (members == null || candidate == null) return false;
            var found = 0;
            for (var index = 0; index < members.Count; index++)
                found |= FixedTimeEquals(members[index], candidate) ? 1 : 0;
            return found != 0;
        }

        private ComputedContext ComputeContext(
            DecisionLeasePrivateContext context)
        {
            byte[] owner = null;
            byte[] battle = null;
            byte[] lineage = null;
            byte[] completeState = null;
            byte[] teamId = null;
            byte[] troopId = null;
            byte[] commanderPresence = null;
            byte[] commanderId = null;
            byte[] teamRef = null;
            byte[] troopRef = null;
            byte[] commanderRef = null;
            byte[] observation = null;
            var computed = new ComputedContext();
            try
            {
                owner = Encoding.UTF8.GetBytes(context.ControllerOwner);
                battle = Encoding.UTF8.GetBytes(context.BattleAuthority);
                lineage = Encoding.UTF8.GetBytes(context.SimulationLineage);
                completeState = context.CopyCompleteEngineStateDigest();
                teamId = EncodeInt64(context.ActiveTeamInternalId);
                troopId = EncodeInt64(context.ActiveTroopInternalId);
                commanderPresence = new[]
                {
                    context.ActiveCommanderInternalId.HasValue
                        ? (byte)1
                        : (byte)0
                };
                commanderId = context.ActiveCommanderInternalId.HasValue
                    ? EncodeInt64(context.ActiveCommanderInternalId.Value)
                    : Array.Empty<byte>();
                teamRef = Encoding.UTF8.GetBytes(context.ActiveTeamRef);
                troopRef = Encoding.UTF8.GetBytes(context.ActiveTroopRef);
                commanderRef = context.ActiveCommanderRef == null
                    ? Array.Empty<byte>()
                    : Encoding.UTF8.GetBytes(context.ActiveCommanderRef);
                observation = context.CopyCanonicalPublicObservationDigest();

                computed.OwnerBinding = ComputeBinding(
                    OwnerBindingDomain, owner);
                computed.BattleAuthorityBinding = ComputeBinding(
                    BattleAuthorityBindingDomain, battle);
                computed.SimulationLineageBinding = ComputeBinding(
                    SimulationLineageBindingDomain,
                    owner,
                    battle,
                    lineage);
                computed.CompleteEngineStateBinding = ComputeBinding(
                    CompleteEngineStateBindingDomain, completeState);
                computed.ActorBinding = ComputeBinding(
                    ActorBindingDomain,
                    teamId,
                    teamRef,
                    troopId,
                    troopRef,
                    commanderPresence,
                    commanderId,
                    commanderRef);
                computed.ObservationBinding = ComputeBinding(
                    ObservationBindingDomain, observation);
                return computed;
            }
            catch
            {
                computed.Dispose();
                throw;
            }
            finally
            {
                Wipe(owner);
                Wipe(battle);
                Wipe(lineage);
                Wipe(completeState);
                Wipe(teamId);
                Wipe(troopId);
                Wipe(commanderPresence);
                Wipe(commanderId);
                Wipe(teamRef);
                Wipe(troopRef);
                Wipe(commanderRef);
                Wipe(observation);
            }
        }

        private ComputedReplayAuthority ComputeReplayAuthority(
            DecisionLeaseReplayAuthorityContext context)
        {
            byte[] owner = null;
            byte[] battle = null;
            byte[] lineage = null;
            var computed = new ComputedReplayAuthority();
            try
            {
                owner = Encoding.UTF8.GetBytes(context.ControllerOwner);
                battle = Encoding.UTF8.GetBytes(context.BattleAuthority);
                lineage = Encoding.UTF8.GetBytes(context.SimulationLineage);
                computed.OwnerBinding = ComputeBinding(
                    OwnerBindingDomain, owner);
                computed.BattleAuthorityBinding = ComputeBinding(
                    BattleAuthorityBindingDomain, battle);
                computed.SimulationLineageBinding = ComputeBinding(
                    SimulationLineageBindingDomain,
                    owner,
                    battle,
                    lineage);
                return computed;
            }
            catch
            {
                computed.Dispose();
                throw;
            }
            finally
            {
                Wipe(owner);
                Wipe(battle);
                Wipe(lineage);
            }
        }

        private ComputedActionSet ComputeActionSet(
            byte[] canonicalOrderedLegalActionSetDigest,
            IReadOnlyList<byte[]> exactOrderedMemberFingerprints)
        {
            if (!IsExactDigest(canonicalOrderedLegalActionSetDigest) ||
                exactOrderedMemberFingerprints == null ||
                exactOrderedMemberFingerprints.Count >
                    _maximumMembersPerLease)
            {
                if (exactOrderedMemberFingerprints != null &&
                    exactOrderedMemberFingerprints.Count >
                        _maximumMembersPerLease)
                {
                    throw RejectResourceLimit();
                }
                throw Reject();
            }
            for (var index = 0;
                 index < exactOrderedMemberFingerprints.Count;
                 index++)
            {
                if (!IsExactDigest(exactOrderedMemberFingerprints[index]))
                    throw Reject();
            }

            var computed = new ComputedActionSet
            {
                MemberBindings = new List<byte[]>(
                    exactOrderedMemberFingerprints.Count)
            };
            try
            {
                computed.CanonicalActionSetBinding = ComputeBinding(
                    ActionSetBindingDomain,
                    canonicalOrderedLegalActionSetDigest);
                computed.OrderedMembersBinding = ComputeOrderedMembersBinding(
                    exactOrderedMemberFingerprints);
                for (var index = 0;
                     index < exactOrderedMemberFingerprints.Count;
                     index++)
                {
                    computed.MemberBindings.Add(ComputeBinding(
                        ActionMemberBindingDomain,
                        exactOrderedMemberFingerprints[index]));
                }
                return computed;
            }
            catch
            {
                computed.Dispose();
                throw;
            }
        }

        private byte[] ComputeOrderedMembersBinding(
            IReadOnlyList<byte[]> exactOrderedMemberFingerprints)
        {
            var components = new byte[
                exactOrderedMemberFingerprints.Count * 2 + 1][];
            components[0] = EncodeInt32(
                exactOrderedMemberFingerprints.Count);
            try
            {
                for (var index = 0;
                     index < exactOrderedMemberFingerprints.Count;
                     index++)
                {
                    components[1 + index * 2] = EncodeInt32(index);
                    components[2 + index * 2] =
                        exactOrderedMemberFingerprints[index];
                }
                return ComputeBinding(
                    OrderedMembersBindingDomain, components);
            }
            finally
            {
                Wipe(components[0]);
                for (var index = 1; index < components.Length; index += 2)
                    Wipe(components[index]);
            }
        }

        private byte[] ComputeTokenBinding(string token)
        {
            if (!HasCanonicalTokenSyntax(token)) throw Reject();
            byte[] tokenPayload = null;
            try
            {
                if (!TryDecodeCanonicalBase64Url128(
                    token, TokenPrefix.Length, out tokenPayload))
                {
                    throw Reject();
                }
                return ComputeBinding(TokenBindingDomain, tokenPayload);
            }
            finally
            {
                Wipe(tokenPayload);
            }
        }

        private byte[] ComputeBinding(string domain, params byte[][] components)
        {
            var domainBytes = Encoding.UTF8.GetBytes(
                BindingDomainPrefix + "\n" + domain);
            byte[] framed = null;
            try
            {
                var total = checked(4 + domainBytes.Length);
                for (var index = 0; index < components.Length; index++)
                {
                    if (components[index] == null)
                        throw new DecisionLeaseRejectedException();
                    total = checked(total + 4 + components[index].Length);
                }
                framed = new byte[total];
                var offset = 0;
                WriteInt32BigEndian(
                    framed, ref offset, domainBytes.Length);
                Buffer.BlockCopy(
                    domainBytes, 0, framed, offset, domainBytes.Length);
                offset += domainBytes.Length;
                for (var index = 0; index < components.Length; index++)
                {
                    WriteInt32BigEndian(
                        framed, ref offset, components[index].Length);
                    Buffer.BlockCopy(
                        components[index],
                        0,
                        framed,
                        offset,
                        components[index].Length);
                    offset += components[index].Length;
                }
                using (var hmac = new HMACSHA256(_bindingKey))
                    return hmac.ComputeHash(framed);
            }
            finally
            {
                Wipe(domainBytes);
                Wipe(framed);
            }
        }

        private void SafeDisposePayload(
            ISanitizedDecisionTerminalPayloadOwner payload)
        {
            if (payload == null) return;
            var previousExecutionState = _executionInProgress;
            _executionInProgress = true;
            try
            {
                payload.Dispose();
            }
            catch
            {
                SaturatingIncrement(ref _payloadCleanupFailureCount);
            }
            finally
            {
                _executionInProgress = previousExecutionState;
            }
        }

        private void EnsureAvailableForRequest()
        {
            ThrowIfDisposed();
            if (_executionInProgress) throw Reject();
        }

        private void ThrowIfDisposed()
        {
            if (_disposed)
                throw new ObjectDisposedException(GetType().FullName);
        }

        private DecisionLeaseRejectedException Reject()
        {
            SaturatingIncrement(ref _genericRejectionCount);
            return new DecisionLeaseRejectedException();
        }

        private DecisionLeaseRejectedException RejectResourceLimit()
        {
            SaturatingIncrement(ref _resourceLimitRejectionCount);
            return Reject();
        }

        private void UpdateHighWaterMarks()
        {
            _highWaterActiveLeaseCount = Math.Max(
                _highWaterActiveLeaseCount, _activeLeases.Count);
            _highWaterTerminalEntryCount = Math.Max(
                _highWaterTerminalEntryCount, _terminalEntries.Count);
            _highWaterBoundMemberFingerprintCount = Math.Max(
                _highWaterBoundMemberFingerprintCount,
                _boundMemberFingerprintCount);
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

        private static bool TryDecodeCanonicalBase64Url128(
            string value,
            int offset,
            out byte[] decoded)
        {
            decoded = null;
            if (value == null ||
                offset < 0 ||
                value.Length - offset != TokenPayloadCharacters)
            {
                return false;
            }

            var output = new byte[TokenPayloadBytes];
            var outputIndex = 0;
            uint accumulator = 0U;
            var bitCount = 0;
            for (var index = offset; index < value.Length; index++)
            {
                var symbol = Base64UrlValue(value[index]);
                if (symbol < 0)
                {
                    Wipe(output);
                    return false;
                }
                accumulator = (accumulator << 6) | (uint)symbol;
                bitCount += 6;
                while (bitCount >= 8)
                {
                    bitCount -= 8;
                    if (outputIndex >= output.Length)
                    {
                        Wipe(output);
                        return false;
                    }
                    output[outputIndex++] =
                        (byte)(accumulator >> bitCount);
                    accumulator = bitCount == 0
                        ? 0U
                        : accumulator & ((1U << bitCount) - 1U);
                }
            }
            if (outputIndex != TokenPayloadBytes ||
                bitCount != 4 ||
                accumulator != 0U)
            {
                Wipe(output);
                return false;
            }
            decoded = output;
            return true;
        }

        private static string EncodeBase64Url128(byte[] value)
        {
            if (value == null || value.Length != TokenPayloadBytes)
                throw new DecisionLeaseRejectedException();
            var encoded = new char[TokenPayloadCharacters];
            uint accumulator = 0U;
            var bitCount = 0;
            var outputIndex = 0;
            try
            {
                for (var index = 0; index < value.Length; index++)
                {
                    accumulator = (accumulator << 8) | value[index];
                    bitCount += 8;
                    while (bitCount >= 6)
                    {
                        bitCount -= 6;
                        encoded[outputIndex++] = Base64UrlAlphabet[(int)(
                            (accumulator >> bitCount) & 0x3FU)];
                        accumulator = bitCount == 0
                            ? 0U
                            : accumulator & ((1U << bitCount) - 1U);
                    }
                }
                if (bitCount != 0)
                {
                    encoded[outputIndex++] = Base64UrlAlphabet[(int)(
                        (accumulator << (6 - bitCount)) & 0x3FU)];
                }
                if (outputIndex != encoded.Length)
                    throw new DecisionLeaseRejectedException();
                return new string(encoded);
            }
            finally
            {
                for (var index = 0; index < encoded.Length; index++)
                    encoded[index] = '\0';
            }
        }

        private static int Base64UrlValue(char value)
        {
            if (value >= 'A' && value <= 'Z') return value - 'A';
            if (value >= 'a' && value <= 'z') return value - 'a' + 26;
            if (value >= '0' && value <= '9') return value - '0' + 52;
            if (value == '-') return 62;
            if (value == '_') return 63;
            return -1;
        }

        private static byte[] EncodeInt32(int value)
        {
            return new[]
            {
                (byte)((uint)value >> 24),
                (byte)((uint)value >> 16),
                (byte)((uint)value >> 8),
                (byte)value
            };
        }

        private static byte[] EncodeInt64(long value)
        {
            var unsigned = unchecked((ulong)value);
            return new[]
            {
                (byte)(unsigned >> 56),
                (byte)(unsigned >> 48),
                (byte)(unsigned >> 40),
                (byte)(unsigned >> 32),
                (byte)(unsigned >> 24),
                (byte)(unsigned >> 16),
                (byte)(unsigned >> 8),
                (byte)unsigned
            };
        }

        private static void WriteInt32BigEndian(
            byte[] destination,
            ref int offset,
            int value)
        {
            destination[offset++] = (byte)((uint)value >> 24);
            destination[offset++] = (byte)((uint)value >> 16);
            destination[offset++] = (byte)((uint)value >> 8);
            destination[offset++] = (byte)value;
        }

        private static byte[] CloneBytes(byte[] value)
        {
            var clone = new byte[value.Length];
            Buffer.BlockCopy(value, 0, clone, 0, value.Length);
            return clone;
        }

        private static byte[] CloneBytesOrNull(byte[] value)
        {
            return value == null ? null : CloneBytes(value);
        }

        private static void WipeAll(IReadOnlyList<byte[]> values)
        {
            if (values == null) return;
            for (var index = 0; index < values.Count; index++)
                Wipe(values[index]);
        }

        private static void SaturatingIncrement(ref long value)
        {
            if (value != long.MaxValue) value++;
        }
    }
}
