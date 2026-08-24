using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;

namespace SocRlBridge.Game
{
    internal static class Program
    {
        private sealed class TestPayload : ISanitizedDecisionTerminalPayloadOwner
        {
            internal static readonly List<TestPayload> Instances =
                new List<TestPayload>();

            private byte[] _bytes;
            internal bool Disposed { get; private set; }

            internal TestPayload(string text)
            {
                _bytes = Encoding.UTF8.GetBytes(text);
                Instances.Add(this);
            }

            internal string Text
            {
                get
                {
                    if (Disposed) throw new ObjectDisposedException(nameof(TestPayload));
                    return Encoding.UTF8.GetString(_bytes);
                }
            }

            public ISanitizedDecisionTerminalPayloadOwner DeepCloneOwned()
            {
                if (Disposed) throw new ObjectDisposedException(nameof(TestPayload));
                return new TestPayload(Text);
            }

            public void Dispose()
            {
                if (Disposed) return;
                DecisionLeaseRegistry.Wipe(_bytes);
                _bytes = null;
                Disposed = true;
            }
        }

        private sealed class AliasingPayload : ISanitizedDecisionTerminalPayloadOwner
        {
            internal bool Disposed { get; private set; }

            public ISanitizedDecisionTerminalPayloadOwner DeepCloneOwned()
            {
                return this;
            }

            public void Dispose()
            {
                Disposed = true;
            }
        }

        private static int Main()
        {
            try
            {
                TokenSyntaxAndRandomness();
                StateMachineAndLostAcknowledgement();
                TerminalOutcomeReplayWithoutActorContext();
                EmptyMaskCanBeBoundAndRetried();
                PrivateBindingAndLifecycleInvalidation();
                HardBoundsAndAggregateMetrics();
                FailureIsConsumedWithoutReexecution();
                DisposalWipesOwnedMaterial();
                Console.WriteLine("DecisionLeaseRegistry runtime contract passed.");
                return 0;
            }
            catch (Exception exception)
            {
                Console.Error.WriteLine(exception.GetType().FullName);
                Console.Error.WriteLine(exception.Message);
                return 1;
            }
        }

        private static void TokenSyntaxAndRandomness()
        {
            using (var registry = new DecisionLeaseRegistry(
                1, 64, 2, 2))
            using (var context = Context("owner-a", "battle-a", "lineage-a"))
            {
                var tokens = new HashSet<string>(StringComparer.Ordinal);
                for (var index = 0; index < 48; index++)
                {
                    var token = registry.IssueObservationLease(context);
                    Check(
                        DecisionLeaseRegistry.HasCanonicalTokenSyntax(token),
                        "issued token syntax");
                    Check(token.Length == 26, "issued token width");
                    Check(tokens.Add(token), "issued token uniqueness");
                }
                Check(
                    !DecisionLeaseRegistry.HasCanonicalTokenSyntax(
                        "dec_AAAAAAAAAAAAAAAAAAAAAB"),
                    "noncanonical pad bits rejected");
                Check(
                    !DecisionLeaseRegistry.HasCanonicalTokenSyntax(
                        "dec_AAAAAAAAAAAAAAAAAAAAA="),
                    "padded token rejected");
                Check(
                    !DecisionLeaseRegistry.HasCanonicalTokenSyntax(
                        "tok_AAAAAAAAAAAAAAAAAAAAAA"),
                    "wrong token prefix rejected");
            }
        }

        private static void StateMachineAndLostAcknowledgement()
        {
            TestPayload.Instances.Clear();
            var executionCount = 0;
            using (var registry = new DecisionLeaseRegistry())
            using (var context = Context("owner-a", "battle-a", "lineage-a"))
            using (var foreignOwner = Context(
                "owner-b", "battle-a", "lineage-a"))
            using (var successorContext = Context(
                "owner-a",
                "battle-a",
                "lineage-a",
                stateLabel: "state-b",
                observationLabel: "obs-b",
                teamInternalId: 17L,
                troopInternalId: 19L,
                commanderInternalId: 23L,
                teamMarker: 4,
                troopMarker: 5,
                commanderMarker: 6))
            using (var foreignBattle = Context(
                "owner-a", "battle-b", "lineage-a"))
            using (var foreignLineage = Context(
                "owner-a", "battle-a", "lineage-b"))
            {
                var setDigest = Digest("set-a");
                var firstAction = Digest("action-a");
                var secondAction = Digest("action-b");
                var request = Digest("request-a");
                var members = new[] { firstAction, secondAction };
                var token = registry.IssueObservationLease(context);

                Check(
                    registry.BindAuthoritativeActionSet(
                        token, context, setDigest, members) ==
                    DecisionLeaseActionSetBindDisposition.NewlyBound,
                    "new action-set binding disposition");
                Check(
                    registry.BindAuthoritativeActionSet(
                        token, context, setDigest, members) ==
                    DecisionLeaseActionSetBindDisposition.AlreadyBound,
                    "lost-ack action-set binding disposition");
                ExpectRejected(() => registry.BindAuthoritativeActionSet(
                    token,
                    context,
                    setDigest,
                    new[] { secondAction, firstAction }));
                registry.AuthorizeBoundActionMember(
                    token, context, setDigest, firstAction);
                ExpectRejected(() => registry.AuthorizeBoundActionMember(
                    token, context, setDigest, Digest("not-a-member")));

                var original = (TestPayload)registry.ConsumeOrReplay(
                    token,
                    context,
                    firstAction,
                    request,
                    () =>
                    {
                        executionCount++;
                        ExpectRejected(() =>
                            registry.IssueObservationLease(successorContext));
                        return new TestPayload("sanitized-transition");
                    });
                Check(executionCount == 1, "first execution count");
                Check(original.Text == "sanitized-transition", "first payload");
                original.Dispose();

                var replay = (TestPayload)registry.ConsumeOrReplay(
                    token,
                    successorContext,
                    firstAction,
                    request,
                    () =>
                    {
                        executionCount++;
                        return new TestPayload("must-not-execute");
                    });
                Check(executionCount == 1, "lost-ack executes once");
                Check(replay.Text == "sanitized-transition", "cached replay");
                replay.Dispose();

                var successorToken =
                    registry.IssueObservationLease(successorContext);
                var replayAfterSuccessor = (TestPayload)registry.ConsumeOrReplay(
                    token,
                    successorContext,
                    firstAction,
                    request,
                    () =>
                    {
                        executionCount++;
                        return new TestPayload("must-not-execute");
                    });
                Check(
                    replayAfterSuccessor.Text == "sanitized-transition",
                    "old result replays after successor issuance");
                replayAfterSuccessor.Dispose();
                Check(
                    registry.BindAuthoritativeActionSet(
                        successorToken,
                        successorContext,
                        Digest("successor-set"),
                        new[] { Digest("successor-action") }) ==
                    DecisionLeaseActionSetBindDisposition.NewlyBound,
                    "old retry does not invalidate successor lease");

                ExpectRejected(() => registry.ConsumeOrReplay(
                    token,
                    context,
                    secondAction,
                    request,
                    () => new TestPayload("changed-action")));
                ExpectRejected(() => registry.ConsumeOrReplay(
                    token,
                    context,
                    firstAction,
                    Digest("changed-request"),
                    () => new TestPayload("changed-request")));
                ExpectRejected(() => registry.ConsumeOrReplay(
                    token,
                    foreignOwner,
                    firstAction,
                    request,
                    () => new TestPayload("changed-owner")));
                ExpectRejected(() => registry.ConsumeOrReplay(
                    token,
                    foreignBattle,
                    firstAction,
                    request,
                    () => new TestPayload("changed-battle")));
                ExpectRejected(() => registry.ConsumeOrReplay(
                    token,
                    foreignLineage,
                    firstAction,
                    request,
                    () => new TestPayload("changed-lineage")));
                Check(executionCount == 1, "changed retry never executes");

                var metrics = registry.Metrics();
                Check(metrics.ConsumedLeaseCount == 1, "one consumed lease");
                Check(metrics.CompletedExecutionCount == 1, "one completed execution");
                Check(metrics.ReplayedResultCount == 2, "two exact replays");
                Check(metrics.ActiveLeaseCount == 1, "successor lease remains active");
                Check(metrics.TerminalEntryCount == 1, "terminal result retained");
            }
            Check(
                TestPayload.Instances.All(item => item.Disposed),
                "every payload owner disposed");
        }

        private static void EmptyMaskCanBeBoundAndRetried()
        {
            using (var registry = new DecisionLeaseRegistry())
            using (var context = Context("owner-a", "battle-a", "lineage-a"))
            {
                var token = registry.IssueObservationLease(context);
                var emptySetDigest = Digest("empty-set");
                Check(
                    registry.BindAuthoritativeActionSet(
                        token,
                        context,
                        emptySetDigest,
                        Array.Empty<byte[]>()) ==
                    DecisionLeaseActionSetBindDisposition.NewlyBound,
                    "empty authoritative mask binds");
                Check(
                    registry.BindAuthoritativeActionSet(
                        token,
                        context,
                        emptySetDigest,
                        Array.Empty<byte[]>()) ==
                    DecisionLeaseActionSetBindDisposition.AlreadyBound,
                    "empty authoritative mask retries");
                ExpectRejected(() => registry.AuthorizeBoundActionMember(
                    token,
                    context,
                    emptySetDigest,
                    Digest("not-a-member")));
                ExpectRejected(() => registry.ConsumeOrReplay(
                    token,
                    context,
                    Digest("not-a-member"),
                    Digest("request"),
                    () => new TestPayload("must-not-execute")));
                Check(
                    registry.Metrics().BoundMemberCount == 0,
                    "empty mask consumes no member capacity");
            }
        }

        private static void TerminalOutcomeReplayWithoutActorContext()
        {
            TestPayload.Instances.Clear();
            var executionCount = 0;
            using (var registry = new DecisionLeaseRegistry())
            using (var preStep = Context(
                "owner-a", "battle-terminal", "lineage-terminal"))
            using (var replayAuthority = new DecisionLeaseReplayAuthorityContext(
                "owner-a", "battle-terminal", "lineage-terminal"))
            using (var wrongOwner = new DecisionLeaseReplayAuthorityContext(
                "owner-b", "battle-terminal", "lineage-terminal"))
            using (var wrongBattle = new DecisionLeaseReplayAuthorityContext(
                "owner-a", "battle-other", "lineage-terminal"))
            using (var wrongLineage = new DecisionLeaseReplayAuthorityContext(
                "owner-a", "battle-terminal", "lineage-other"))
            using (var successor = Context(
                "owner-a",
                "battle-terminal",
                "lineage-successor",
                stateLabel: "new-root-state",
                observationLabel: "new-root-observation"))
            {
                var setDigest = Digest("terminal-set");
                var winningAction = Digest("winning-action");
                var otherAction = Digest("other-action");
                var request = Digest("winning-request");
                var token = registry.IssueObservationLease(preStep);
                registry.BindAuthoritativeActionSet(
                    token,
                    preStep,
                    setDigest,
                    new[] { winningAction, otherAction });
                var terminalResult = (TestPayload)registry.ConsumeOrReplay(
                    token,
                    preStep,
                    winningAction,
                    request,
                    () =>
                    {
                        executionCount++;
                        return new TestPayload("terminal-winning-transition");
                    });
                Check(
                    terminalResult.Text == "terminal-winning-transition",
                    "winning terminal result");
                terminalResult.Dispose();

                // A later root may already own the same battle authority.  The
                // terminal retry has no actor/state/observation object and must
                // neither invalidate nor replace this successor lease.
                var successorToken =
                    registry.IssueObservationLease(successor);
                var replay = (TestPayload)registry.ReplayConsumedTerminalResult(
                    token,
                    replayAuthority,
                    winningAction,
                    request);
                Check(
                    replay.Text == "terminal-winning-transition",
                    "terminal result replays without actor context");
                replay.Dispose();
                Check(executionCount == 1, "terminal replay cannot re-execute");

                ExpectRejected(() => registry.ReplayConsumedTerminalResult(
                    token, wrongOwner, winningAction, request));
                ExpectRejected(() => registry.ReplayConsumedTerminalResult(
                    token, wrongBattle, winningAction, request));
                ExpectRejected(() => registry.ReplayConsumedTerminalResult(
                    token, wrongLineage, winningAction, request));
                ExpectRejected(() => registry.ReplayConsumedTerminalResult(
                    token, replayAuthority, otherAction, request));
                ExpectRejected(() => registry.ReplayConsumedTerminalResult(
                    token,
                    replayAuthority,
                    winningAction,
                    Digest("changed-winning-request")));

                Check(
                    registry.BindAuthoritativeActionSet(
                        successorToken,
                        successor,
                        Digest("successor-terminal-set"),
                        new[] { Digest("successor-terminal-action") }) ==
                    DecisionLeaseActionSetBindDisposition.NewlyBound,
                    "terminal replay leaves successor lease untouched");
                var metrics = registry.Metrics();
                Check(metrics.ActiveLeaseCount == 1, "successor remains active");
                Check(metrics.ReplayedResultCount == 1, "one terminal replay");

                registry.InvalidateActiveBattleAuthority("battle-terminal");
                Check(
                    registry.Metrics().ActiveLeaseCount == 0,
                    "terminal retirement clears only the unresolved successor");
                var replayAfterTerminalRetirement =
                    (TestPayload)registry.ReplayConsumedTerminalResult(
                        token,
                        replayAuthority,
                        winningAction,
                        request);
                Check(
                    replayAfterTerminalRetirement.Text ==
                    "terminal-winning-transition",
                    "terminal retirement preserves completed lost-ack payload");
                replayAfterTerminalRetirement.Dispose();
                CheckMetricsAccounting(registry.Metrics());
            }
            Check(
                TestPayload.Instances.All(item => item.Disposed),
                "terminal outcome payload owners disposed");
        }

        private static void PrivateBindingAndLifecycleInvalidation()
        {
            using (var registry = new DecisionLeaseRegistry())
            using (var context = Context("owner-a", "battle-a", "lineage-a"))
            using (var changedLineage = Context(
                "owner-a", "battle-a", "lineage-b"))
            using (var changedState = Context(
                "owner-a", "battle-a", "lineage-a", stateLabel: "state-b"))
            using (var changedObservation = Context(
                "owner-a", "battle-a", "lineage-a", observationLabel: "obs-b"))
            using (var newOwner = Context(
                "owner-b", "battle-a", "lineage-c"))
            {
                var setDigest = Digest("set-a");
                var action = Digest("action-a");
                var token = registry.IssueObservationLease(context);
                ExpectRejected(() => registry.BindAuthoritativeActionSet(
                    token, changedLineage, setDigest, new[] { action }));
                ExpectRejected(() => registry.BindAuthoritativeActionSet(
                    token, changedState, setDigest, new[] { action }));
                ExpectRejected(() => registry.BindAuthoritativeActionSet(
                    token, changedObservation, setDigest, new[] { action }));

                registry.InvalidateAuthority("owner-a", "battle-a");
                ExpectRejected(() => registry.BindAuthoritativeActionSet(
                    token, context, setDigest, new[] { action }));

                var postRestore = registry.IssueObservationLease(context);
                Check(postRestore != token, "invalidation never resurrects token");
                var replacement = registry.IssueObservationLease(newOwner);
                ExpectRejected(() => registry.BindAuthoritativeActionSet(
                    postRestore, context, setDigest, new[] { action }));
                Check(
                    registry.BindAuthoritativeActionSet(
                        replacement, newOwner, setDigest, new[] { action }) ==
                    DecisionLeaseActionSetBindDisposition.NewlyBound,
                    "authority replacement owns new lease");
                ExpectRejected(() => registry.InvalidateAuthority(
                    "owner-a", "battle-a"));
                registry.InvalidateAll();
                Check(registry.Metrics().ActiveLeaseCount == 0, "invalidate-all");
                ExpectRejected(() => registry.BindAuthoritativeActionSet(
                    replacement, newOwner, setDigest, new[] { action }));
            }
        }

        private static void HardBoundsAndAggregateMetrics()
        {
            using (var registry = new DecisionLeaseRegistry(2, 1, 2, 2))
            using (var first = Context("owner-a", "battle-a", "lineage-a"))
            using (var second = Context("owner-a", "battle-b", "lineage-a"))
            using (var third = Context("owner-a", "battle-c", "lineage-a"))
            {
                var setDigest = Digest("set-a");
                var firstToken = registry.IssueObservationLease(first);
                var secondToken = registry.IssueObservationLease(second);
                ExpectRejected(() => registry.IssueObservationLease(third));

                registry.BindAuthoritativeActionSet(
                    firstToken,
                    first,
                    setDigest,
                    new[] { Digest("action-a"), Digest("action-b") });
                ExpectRejected(() => registry.BindAuthoritativeActionSet(
                    secondToken,
                    second,
                    setDigest,
                    new[] { Digest("action-c") }));
                ExpectRejected(() => registry.BindAuthoritativeActionSet(
                    secondToken,
                    second,
                    setDigest,
                    new[]
                    {
                        Digest("action-c"),
                        Digest("action-d"),
                        Digest("action-e")
                    }));

                registry.InvalidateAuthority("owner-a", "battle-a");
                registry.BindAuthoritativeActionSet(
                    secondToken,
                    second,
                    setDigest,
                    new[] { Digest("action-c") });
                registry.InvalidateAuthority("owner-a", "battle-b");
                var metrics = registry.Metrics();
                Check(metrics.ActiveLeaseCount == 0, "bounded active count");
                Check(metrics.TerminalEntryCount == 1, "bounded terminal count");
                Check(metrics.TerminalEntryCapacity == 1, "terminal capacity receipt");
                Check(metrics.TerminalEvictionCount >= 1, "terminal eviction");
                Check(metrics.BoundMemberCount == 0, "member cleanup");
                Check(metrics.BoundMemberCapacity == 2, "member capacity");
                Check(metrics.ResourceLimitRejectionCount >= 3, "resource rejects");
                Check(
                    metrics.HighWaterActiveLeaseCount <= 2 &&
                    metrics.HighWaterTerminalEntryCount <= 1 &&
                    metrics.HighWaterBoundMemberCount <= 2,
                    "high-water marks honor hard caps");
            }
        }

        private static void FailureIsConsumedWithoutReexecution()
        {
            var callbackCount = 0;
            using (var registry = new DecisionLeaseRegistry())
            using (var context = Context("owner-a", "battle-a", "lineage-a"))
            {
                var token = registry.IssueObservationLease(context);
                var setDigest = Digest("set-a");
                var action = Digest("action-a");
                var request = Digest("request-a");
                registry.BindAuthoritativeActionSet(
                    token, context, setDigest, new[] { action });
                ExpectExecutionFailed(() => registry.ConsumeOrReplay(
                    token,
                    context,
                    action,
                    request,
                    () =>
                    {
                        callbackCount++;
                        throw new InvalidOperationException("private failure detail");
                    }));
                ExpectRejected(() => registry.ConsumeOrReplay(
                    token,
                    context,
                    action,
                    request,
                    () =>
                    {
                        callbackCount++;
                        return new TestPayload("must-not-execute");
                    }));
                Check(callbackCount == 1, "failed callback consumed once");
                var failedMetrics = registry.Metrics();
                Check(failedMetrics.ConsumedLeaseCount == 1, "failed execution consumed");
                Check(
                    failedMetrics.CompletedExecutionCount == 0 &&
                    failedMetrics.ExecutionFailureCount == 1,
                    "failed execution is not reported as completed");
                CheckMetricsAccounting(failedMetrics);
            }

            using (var registry = new DecisionLeaseRegistry())
            using (var context = Context("owner-a", "battle-a", "lineage-a"))
            {
                var token = registry.IssueObservationLease(context);
                var setDigest = Digest("set-a");
                var action = Digest("action-a");
                var request = Digest("request-a");
                registry.BindAuthoritativeActionSet(
                    token, context, setDigest, new[] { action });
                var aliasing = new AliasingPayload();
                ExpectExecutionFailed(() => registry.ConsumeOrReplay(
                    token,
                    context,
                    action,
                    request,
                    () => aliasing));
                Check(aliasing.Disposed, "unsafe aliasing payload disposed");
                Check(
                    registry.Metrics().ExecutionFailureCount == 1,
                    "unsafe clone fails closed");
                Check(
                    registry.Metrics().PayloadCloneFailureCount == 1,
                    "initial clone failure counted");
                CheckMetricsAccounting(registry.Metrics());
            }
        }

        private static void DisposalWipesOwnedMaterial()
        {
            TestPayload.Instances.Clear();
            var registry = new DecisionLeaseRegistry();
            var context = Context("owner-a", "battle-a", "lineage-a");
            var token = registry.IssueObservationLease(context);
            var setDigest = Digest("set-a");
            var action = Digest("action-a");
            registry.BindAuthoritativeActionSet(
                token, context, setDigest, new[] { action });
            var result = (TestPayload)registry.ConsumeOrReplay(
                token,
                context,
                action,
                Digest("request-a"),
                () => new TestPayload("sanitized-transition"));
            result.Dispose();

            var keyField = typeof(DecisionLeaseRegistry).GetField(
                "_bindingKey", BindingFlags.Instance | BindingFlags.NonPublic);
            Check(keyField != null, "binding-key field exists");
            var retainedKeyReference = (byte[])keyField.GetValue(registry);
            var stateDigestField = typeof(DecisionLeasePrivateContext).GetField(
                "_completeEngineStateDigest",
                BindingFlags.Instance | BindingFlags.NonPublic);
            Check(stateDigestField != null, "context digest field exists");
            var retainedDigestReference = (byte[])stateDigestField.GetValue(context);

            context.Dispose();
            registry.Dispose();
            Check(retainedKeyReference.All(value => value == 0), "registry key wipe");
            Check(retainedDigestReference.All(value => value == 0), "context digest wipe");
            Check(
                TestPayload.Instances.All(item => item.Disposed),
                "cached result disposal");
            ExpectDisposed(() => registry.Metrics());
            registry.Dispose();
        }

        private static DecisionLeasePrivateContext Context(
            string owner,
            string battle,
            string lineage,
            string stateLabel = "state-a",
            string observationLabel = "obs-a",
            long teamInternalId = 7L,
            long troopInternalId = 11L,
            long commanderInternalId = 13L,
            byte teamMarker = 1,
            byte troopMarker = 2,
            byte commanderMarker = 3)
        {
            return new DecisionLeasePrivateContext(
                owner,
                battle,
                lineage,
                Digest(stateLabel),
                teamInternalId,
                troopInternalId,
                Reference("tm_", teamMarker),
                Reference("tr_", troopMarker),
                Digest(observationLabel),
                commanderInternalId,
                Reference("cmd_", commanderMarker));
        }

        private static byte[] Digest(string value)
        {
            return SHA256.HashData(Encoding.UTF8.GetBytes(value));
        }

        private static string Reference(string prefix, byte marker)
        {
            var payload = new byte[16];
            payload[payload.Length - 1] = marker;
            return prefix + Convert.ToBase64String(payload)
                .TrimEnd('=')
                .Replace('+', '-')
                .Replace('/', '_');
        }

        private static void ExpectRejected(Action action)
        {
            try
            {
                action();
            }
            catch (DecisionLeaseRejectedException exception)
            {
                Check(
                    exception.Message == DecisionLeaseRejectedException.GenericMessage,
                    "generic rejection message");
                Check(exception.InnerException == null, "generic rejection has no inner detail");
                return;
            }
            throw new InvalidOperationException("expected generic decision rejection");
        }

        private static void ExpectExecutionFailed(Action action)
        {
            try
            {
                action();
            }
            catch (DecisionLeaseExecutionFailedException exception)
            {
                Check(
                    exception.Message ==
                    DecisionLeaseExecutionFailedException.GenericMessage,
                    "generic execution-failure message");
                Check(
                    exception.InnerException == null,
                    "generic execution failure has no inner detail");
                return;
            }
            throw new InvalidOperationException(
                "expected generic decision execution failure");
        }

        private static void ExpectDisposed(Action action)
        {
            try
            {
                action();
            }
            catch (ObjectDisposedException)
            {
                return;
            }
            throw new InvalidOperationException("expected disposed rejection");
        }

        private static void Check(bool condition, string description)
        {
            if (!condition) throw new InvalidOperationException(description);
        }

        private static void CheckMetricsAccounting(
            DecisionLeaseRegistryMetrics metrics)
        {
            Check(
                metrics.IssuedLeaseCount ==
                metrics.ActiveLeaseCount + metrics.ConsumedLeaseCount +
                metrics.InvalidatedLeaseCount,
                "issued lease accounting identity");
            Check(
                metrics.TerminalEntryCount + metrics.TerminalEvictionCount ==
                metrics.ConsumedLeaseCount + metrics.InvalidatedLeaseCount,
                "terminal lease accounting identity");
            Check(
                metrics.CompletedExecutionCount + metrics.ExecutionFailureCount ==
                metrics.ConsumedLeaseCount,
                "execution accounting identity");
        }
    }
}
