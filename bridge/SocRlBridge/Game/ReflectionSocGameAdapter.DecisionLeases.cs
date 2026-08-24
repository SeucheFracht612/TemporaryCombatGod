using System;
using System.Collections.Generic;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using Newtonsoft.Json.Linq;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string ControllerSessionPrefix = "ctl_";
        private const int ControllerSessionPayloadBytes = 32;
        private const int ControllerSessionPayloadCharacters = 43;

        private readonly DecisionLeaseRegistry _decisionLeases =
            new DecisionLeaseRegistry();
        private readonly object _decisionActionSetGate = new object();
        private readonly Dictionary<string, DecisionActionSetCache>
            _decisionActionSets =
                new Dictionary<string, DecisionActionSetCache>(
                    StringComparer.Ordinal);

        private sealed class DecisionActionSetCache : IDisposable
        {
            private bool _disposed;
            internal JObject Payload;
            internal byte[] SetDigest;
            internal List<byte[]> MemberDigests;
            internal List<JObject> Members;

            internal DecisionActionSetCache(JObject payload)
            {
                if (payload == null) throw new ArgumentNullException(nameof(payload));
                Payload = (JObject)payload.DeepClone();
                SetDigest = DecisionDigest(Payload);
                MemberDigests = new List<byte[]>();
                Members = new List<JObject>();
                try
                {
                    AddMembers(Payload["actions"] as JArray, factorized: false);
                    AddMembers(Payload["spell_actions"] as JArray, factorized: true);
                    if (MemberDigests.Count != Members.Count)
                        throw new InvalidOperationException(
                            "Decision action-set cache member ownership is inconsistent.");
                    for (var index = 0; index < MemberDigests.Count; index++)
                    {
                        for (var previous = 0; previous < index; previous++)
                        {
                            if (FixedDigestEquals(
                                    MemberDigests[index],
                                    MemberDigests[previous]))
                                throw new InvalidOperationException(
                                    "Decision action set contains duplicate member identities.");
                        }
                    }
                }
                catch
                {
                    Dispose();
                    throw;
                }
            }

            internal JObject ClonePayload()
            {
                ThrowIfDisposed();
                return (JObject)Payload.DeepClone();
            }

            internal JObject FindSpellChoice(
                string teamRef,
                string commanderRef,
                int spellId)
            {
                ThrowIfDisposed();
                var matches = Members.Where(member =>
                        string.Equals(
                            member["type"]?.Value<string>(),
                            "cast_spell_choice",
                            StringComparison.Ordinal) &&
                        string.Equals(
                            member["team_ref"]?.Value<string>(),
                            teamRef,
                            StringComparison.Ordinal) &&
                        string.Equals(
                            member["commander_ref"]?.Value<string>(),
                            commanderRef,
                            StringComparison.Ordinal) &&
                        member["spell_id"]?.Type == JTokenType.Integer &&
                        member["spell_id"].Value<long>() == spellId)
                    .ToArray();
                return matches.Length == 1
                    ? (JObject)matches[0].DeepClone()
                    : null;
            }

            private void AddMembers(JArray values, bool factorized)
            {
                if (values == null)
                    throw new InvalidOperationException(
                        "Decision action-set candidates must be arrays.");
                foreach (var token in values)
                {
                    if (!(token is JObject member))
                        throw new InvalidOperationException(
                            "Decision action-set candidates must be objects.");
                    var owned = (JObject)member.DeepClone();
                    Members.Add(owned);
                    MemberDigests.Add(DecisionActionMemberDigest(
                        owned, factorized));
                }
            }

            public void Dispose()
            {
                if (_disposed) return;
                if (MemberDigests != null)
                {
                    foreach (var digest in MemberDigests)
                        DecisionLeaseRegistry.Wipe(digest);
                    MemberDigests.Clear();
                }
                if (Members != null)
                {
                    foreach (var member in Members) member?.RemoveAll();
                    Members.Clear();
                }
                DecisionLeaseRegistry.Wipe(SetDigest);
                SetDigest = null;
                Payload?.RemoveAll();
                Payload = null;
                MemberDigests = null;
                Members = null;
                _disposed = true;
            }

            private void ThrowIfDisposed()
            {
                if (_disposed)
                    throw new ObjectDisposedException(GetType().FullName);
            }
        }

        private sealed class SanitizedDecisionJsonOwner :
            ISanitizedDecisionTerminalPayloadOwner
        {
            private JObject _payload;

            internal SanitizedDecisionJsonOwner(JObject payload)
            {
                _payload = payload == null
                    ? throw new ArgumentNullException(nameof(payload))
                    : (JObject)payload.DeepClone();
            }

            internal JObject ClonePayload()
            {
                if (_payload == null)
                    throw new ObjectDisposedException(GetType().FullName);
                return (JObject)_payload.DeepClone();
            }

            public ISanitizedDecisionTerminalPayloadOwner DeepCloneOwned()
            {
                return new SanitizedDecisionJsonOwner(ClonePayload());
            }

            public void Dispose()
            {
                _payload?.RemoveAll();
                _payload = null;
            }
        }

        private JObject ObserveWithDecisionLease(
            BattleFacadeHandle battle,
            JObject parameters,
            IsolatedSimulationRecord simulation,
            out ObservationCapture capture)
        {
            if (battle == null) throw new ArgumentNullException(nameof(battle));
            RequireExactDecisionFields(
                parameters,
                simulation == null ? "battle.observe" : "battle.sim.observe",
                simulation == null
                    ? new[] { "controller_session" }
                    : new[] { "simulation_id", "controller_session" });
            var controller = ReadControllerSession(parameters?["controller_session"]);
            capture = CaptureObservation(battle);
            var wire = JObject.FromObject(capture.Observation);
            var control = wire["control"] as JObject
                ?? throw new InvalidOperationException(
                    "Controller observation control envelope is unavailable.");
            ClearDecisionActionSet(battle.DecisionBattleAuthority);
            if (capture.Terminal)
            {
                RetireActiveDecisionAuthority(battle);
                control["decision_token"] = JValue.CreateNull();
                return wire;
            }

            using (var context = BuildDecisionContext(
                       battle, controller, capture, simulation))
            {
                control["decision_token"] =
                    _decisionLeases.IssueObservationLease(context);
            }
            return wire;
        }

        private JObject BoundActionSet(
            BattleFacadeHandle battle,
            JObject parameters,
            IsolatedSimulationRecord simulation)
        {
            if (battle == null) throw new ArgumentNullException(nameof(battle));
            RequireExactDecisionFields(
                parameters,
                simulation == null ? "battle.action_set" : "battle.sim.action_set",
                simulation == null
                    ? new[]
                    {
                        "controller_session", "battle_identifier", "decision_token"
                    }
                    : new[]
                    {
                        "simulation_id", "controller_session", "battle_identifier",
                        "decision_token"
                    });
            var controller = ReadControllerSession(parameters?["controller_session"]);
            RequireDecisionBattleIdentifier(battle, parameters?["battle_identifier"]);
            var token = ReadDecisionToken(parameters?["decision_token"]);

            var capture = CaptureObservation(battle);
            if (capture.Terminal)
            {
                RetireActiveDecisionAuthority(battle);
                throw new DecisionLeaseRejectedException();
            }
            using (var context = BuildDecisionContext(
                       battle, controller, capture, simulation))
            {
                var authority = battle.DecisionBattleAuthority;
                var cached = TryGetDecisionActionSet(authority);
                if (cached != null)
                {
                    var disposition = _decisionLeases.BindAuthoritativeActionSet(
                        token, context, cached.SetDigest, cached.MemberDigests);
                    if (disposition !=
                        DecisionLeaseActionSetBindDisposition.AlreadyBound)
                        throw new DecisionLeaseRejectedException();
                    return cached.ClonePayload();
                }

                _decisionLeases.AuthorizeActionSetEnumeration(token, context);
                var payload = JObject.FromObject(BuildActionSetPayload(battle));
                var created = new DecisionActionSetCache(payload);
                try
                {
                    var disposition = _decisionLeases.BindAuthoritativeActionSet(
                        token, context, created.SetDigest, created.MemberDigests);
                    if (disposition !=
                        DecisionLeaseActionSetBindDisposition.NewlyBound)
                        throw new DecisionLeaseRejectedException();
                    PublishDecisionActionSet(authority, created);
                    created = null;
                    return payload;
                }
                finally
                {
                    created?.Dispose();
                }
            }
        }

        private object LeaseSpellTargetOptions(
            BattleFacadeHandle battle,
            JObject parameters,
            IsolatedSimulationRecord simulation)
        {
            if (battle == null) throw new ArgumentNullException(nameof(battle));
            RequireExactDecisionFields(
                parameters,
                simulation == null
                    ? "battle.spell_target_options"
                    : "battle.sim.spell_target_options",
                simulation == null
                    ? new[]
                    {
                        "controller_session", "battle_identifier", "decision_token",
                        "team_ref", "commander_ref", "spell_id", "selected_targets"
                    }
                    : new[]
                    {
                        "simulation_id", "controller_session", "battle_identifier",
                        "decision_token", "team_ref", "commander_ref", "spell_id",
                        "selected_targets"
                    });
            var spellId = ReadOptionalInt(parameters?["spell_id"], "spell_id")
                ?? throw new ArgumentException(
                    "battle.spell_target_options requires spell_id");
            var selected = ReadPoints(
                parameters?["selected_targets"], "selected_targets");

            try
            {
                var controller = ReadControllerSession(
                    parameters?["controller_session"]);
                RequireDecisionBattleIdentifier(
                    battle, parameters?["battle_identifier"]);
                var token = ReadDecisionToken(parameters?["decision_token"]);
                var teamRef = ReadRequiredOpaqueReference(
                    parameters?["team_ref"], "team_ref");
                var commanderRef = ReadRequiredOpaqueReference(
                    parameters?["commander_ref"], "commander_ref");
                var cache = TryGetDecisionActionSet(
                    battle.DecisionBattleAuthority)
                    ?? throw new DecisionLeaseRejectedException();
                var choice = cache.FindSpellChoice(
                    teamRef, commanderRef, spellId)
                    ?? throw new DecisionLeaseRejectedException();
                var memberDigest = DecisionActionMemberDigest(
                    choice, factorized: true);
                try
                {
                    var capture = CaptureObservation(battle);
                    if (capture.Terminal)
                    {
                        RetireActiveDecisionAuthority(battle);
                        return StaleSpellTargetOptions(
                            battle, spellId, selected, "battle_terminal",
                            null, null);
                    }
                    using (var context = BuildDecisionContext(
                               battle, controller, capture, simulation))
                    {
                        _decisionLeases.AuthorizeBoundActionMember(
                            token, context, cache.SetDigest, memberDigest);
                    }
                }
                finally
                {
                    DecisionLeaseRegistry.Wipe(memberDigest);
                    choice.RemoveAll();
                }

                // Strict kind-aware reverse resolution completes before the first SoC
                // target/cast validator sees a selected value.
                ResolveRequiredOpaqueReference(
                    teamRef, battle.ResolveOpaqueTeamReference, "team_ref");
                ResolveRequiredOpaqueReference(
                    commanderRef,
                    battle.ResolveOpaqueCommanderReference,
                    "commander_ref");
                return SpellTargetOptionsAuthorized(
                    battle, spellId, teamRef, commanderRef, selected);
            }
            catch (DecisionLeaseRejectedException)
            {
                var capture = CaptureObservation(battle);
                if (capture.Terminal ||
                    !battle.TryGetCurrentTroop(out var troopId, out var teamId))
                {
                    if (capture.Terminal)
                        RetireActiveDecisionAuthority(battle);
                    return StaleSpellTargetOptions(
                        battle, spellId, selected, "battle_terminal", null, null);
                }
                return StaleSpellTargetOptions(
                    battle, spellId, selected, "decision_point_stale",
                    troopId, teamId);
            }
        }

        private JObject StepWithDecisionLease(
            BattleFacadeHandle battle,
            JObject parameters,
            IsolatedSimulationRecord simulation,
            Action afterAction,
            Action<ObservationCapture> onObservationCaptured = null,
            SimulationStepTiming timing = null)
        {
            if (battle == null) throw new ArgumentNullException(nameof(battle));
            RequireExactDecisionFields(
                parameters,
                simulation == null ? "battle.step" : "battle.sim.step",
                simulation == null
                    ? new[]
                    {
                        "controller_session", "battle_identifier", "decision_token",
                        "action"
                    }
                    : new[]
                    {
                        "simulation_id", "controller_session", "battle_identifier",
                        "decision_token", "action"
                    });
            var action = parameters?["action"] as JObject
                ?? throw new ArgumentException("battle.step requires an object action");
            RequireClosedPolicyAction(action);
            var controller = ReadControllerSession(parameters?["controller_session"]);
            RequireDecisionBattleIdentifier(battle, parameters?["battle_identifier"]);
            var token = ReadDecisionToken(parameters?["decision_token"]);
            var actionMember = DecisionActionMemberDigest(
                action,
                factorized: IsFactorizedStepAction(action));
            var requestDigest = DecisionDigest(action);
            try
            {
                using (var replayAuthority = new DecisionLeaseReplayAuthorityContext(
                           controller,
                           battle.DecisionBattleAuthority,
                           battle.DecisionSimulationLineage))
                {
                    if (_decisionLeases.TryReplayConsumedTerminalResult(
                            token,
                            replayAuthority,
                            actionMember,
                            requestDigest,
                            out var replayed))
                    {
                        using (replayed)
                        {
                            var capture = CaptureObservation(battle);
                            onObservationCaptured?.Invoke(capture);
                            return RequireSanitizedDecisionOwner(replayed)
                                .ClonePayload();
                        }
                    }
                }

                var decisionCapture = CaptureObservation(battle);
                if (decisionCapture.Terminal)
                    throw new DecisionLeaseRejectedException();
                using (var context = BuildDecisionContext(
                           battle, controller, decisionCapture, simulation))
                using (var owned = _decisionLeases.ConsumeOrReplay(
                           token,
                           context,
                           actionMember,
                           requestDigest,
                           () =>
                           {
                               var raw = Step(
                                   battle,
                                   new JObject
                                   {
                                       ["action"] = action.DeepClone()
                                   },
                                   afterAction,
                                   onObservationCaptured,
                                   timing);
                               var sanitized = BuildSanitizedPolicyTransition(
                                   raw, action);
                               return new SanitizedDecisionJsonOwner(sanitized);
                           }))
                {
                    return RequireSanitizedDecisionOwner(owned).ClonePayload();
                }
            }
            catch (DecisionLeaseRejectedException)
            {
                var capture = CaptureObservation(battle);
                if (capture.Terminal)
                    RetireActiveDecisionAuthority(battle);
                onObservationCaptured?.Invoke(capture);
                return BuildStalePolicyTransition(battle, capture);
            }
            finally
            {
                DecisionLeaseRegistry.Wipe(actionMember);
                DecisionLeaseRegistry.Wipe(requestDigest);
            }
        }

        private DecisionLeasePrivateContext BuildDecisionContext(
            BattleFacadeHandle battle,
            string controller,
            ObservationCapture capture,
            IsolatedSimulationRecord simulation)
        {
            if (battle == null || capture == null || capture.Terminal)
                throw new DecisionLeaseRejectedException();
            if (!battle.TryGetCurrentTroop(out var troopId, out var teamId))
                throw new DecisionLeaseRejectedException();
            var troopRef = battle.OpaqueTroopReferenceForInternalId(troopId);
            var teamRef = battle.OpaqueTeamReferenceForInternalId(teamId);
            var commanderRef = battle.CurrentCommanderReferenceForTeam(teamId);
            var commanderId = commanderRef == null
                ? (int?)null
                : ResolveRequiredOpaqueReference(
                    commanderRef,
                    battle.ResolveOpaqueCommanderReference,
                    "commander_ref");

            SnapshotRecord complete = null;
            byte[] completeDigest = null;
            byte[] observationDigest = null;
            try
            {
                complete = simulation == null
                    ? CaptureAttachedSnapshot(
                        battle,
                        ResourceHandleDomain.InternalCheckpoint,
                        "decision-context")
                    : CaptureSimulationCheckpoint(
                        simulation, simulation.UnityRandomState);
                if (!string.Equals(
                        complete.StateHash,
                        capture.StateHash,
                        StringComparison.Ordinal) ||
                    !string.Equals(
                        complete.BattleIdentifier,
                        battle.BattleIdentifier,
                        StringComparison.Ordinal))
                    throw new DecisionLeaseRejectedException();
                completeDigest = DecodeLowerHexSha256(complete.EngineStateHash);
                var nominal = FairPositiveProjectObservation(capture.Observation);
                try
                {
                    observationDigest = DecisionDigest(nominal);
                }
                finally
                {
                    nominal.RemoveAll();
                }
                return new DecisionLeasePrivateContext(
                    controller,
                    battle.DecisionBattleAuthority,
                    battle.DecisionSimulationLineage,
                    completeDigest,
                    teamId,
                    troopId,
                    teamRef,
                    troopRef,
                    observationDigest,
                    commanderId,
                    commanderRef);
            }
            finally
            {
                complete?.Dispose();
                DecisionLeaseRegistry.Wipe(completeDigest);
                DecisionLeaseRegistry.Wipe(observationDigest);
            }
        }

        private object BuildActionSetPayload(BattleFacadeHandle battle)
        {
            var actionSetTimer = System.Diagnostics.Stopwatch.StartNew();
            var enumeration = EnumerateLegalActions(battle);
            actionSetTimer.Stop();
            var incompleteReasons = enumeration.IncompleteReasons
                .Where(reason => !string.IsNullOrWhiteSpace(reason))
                .Distinct(StringComparer.Ordinal)
                .OrderBy(reason => reason, StringComparer.Ordinal)
                .ToList();
            if (incompleteReasons.Any(
                    reason => !SafeActionIncompleteReasons.Contains(reason)))
                throw new InvalidOperationException(
                    "Action enumeration produced an unregistered incomplete-reason code.");
            var hasActor = battle.TryGetCurrentTroop(
                out var troopId, out var teamId);
            return new
            {
                schema = ActionWireSchema,
                actor = new
                {
                    troop_ref = hasActor
                        ? battle.OpaqueTroopReferenceForInternalId(troopId)
                        : null,
                    team_ref = hasActor
                        ? battle.OpaqueTeamReferenceForInternalId(teamId)
                        : null,
                    commander_ref = hasActor
                        ? battle.CurrentCommanderReferenceForTeam(teamId)
                        : null
                },
                complete = incompleteReasons.Count == 0,
                incomplete_reasons = incompleteReasons,
                diagnostics = new
                {
                    spell_definitions_seen = enumeration.SpellDefinitionsSeen,
                    spell_validation_calls = enumeration.SpellValidationCalls,
                    spell_target_candidate_checks =
                        enumeration.SpellTargetCandidateChecks,
                    troop_ability_validation_calls =
                        enumeration.AbilityValidationCalls,
                    action_set_ms = actionSetTimer.Elapsed.TotalMilliseconds
                },
                concrete_count = enumeration.Actions.Count,
                spell_action_count = enumeration.SpellActions.Count,
                count = enumeration.Actions.Count + enumeration.SpellActions.Count,
                actions = enumeration.Actions,
                spell_actions = enumeration.SpellActions
            };
        }

        private object SpellTargetOptionsAuthorized(
            BattleFacadeHandle battle,
            int spellId,
            string requestedTeamRef,
            string requestedCommanderRef,
            List<UnityEngine.Vector2Int> selectedTargets)
        {
            if (!battle.IsBattleActive || battle.IsBattleFinalized)
                return StaleSpellTargetOptions(
                    battle, spellId, selectedTargets, "battle_terminal",
                    null, null);
            if (!battle.TryGetCurrentTroop(out var troopId, out var teamId))
                throw new InvalidOperationException(
                    "Active battle actor is unavailable for spell targeting.");
            var currentTeamRef = battle.OpaqueTeamReferenceForInternalId(teamId);
            var currentCommanderRef = battle.CurrentCommanderReferenceForTeam(teamId);
            if (!string.Equals(
                    currentTeamRef, requestedTeamRef, StringComparison.Ordinal) ||
                !string.Equals(
                    currentCommanderRef,
                    requestedCommanderRef,
                    StringComparison.Ordinal))
                return StaleSpellTargetOptions(
                    battle, spellId, selectedTargets, "decision_point_stale",
                    troopId, teamId);
            return battle.BuildSpellTargetOptions(
                teamId, spellId, selectedTargets);
        }

        private JObject BuildStalePolicyTransition(
            BattleFacadeHandle battle,
            ObservationCapture capture)
        {
            var nominal = FairPositiveProjectObservation(capture.Observation);
            var perspectiveTeamId = battle.TryGetCurrentTroop(
                out _, out var currentTeamId)
                ? currentTeamId
                : battle.AttackingTeamId;
            return new JObject
            {
                ["schema"] = SanitizedTransitionSchema,
                ["observation"] = nominal,
                ["reward"] = 0.0,
                ["reward_perspective_team_ref"] =
                    battle.OpaqueTeamReferenceForInternalId(perspectiveTeamId),
                ["reward_perspective_role"] =
                    battle.TeamRoleForInternalId(perspectiveTeamId),
                ["terminated"] = capture.Terminal,
                ["truncated"] = false,
                ["accepted"] = false,
                ["stale_action"] = true,
                ["stale_reason"] = capture.Terminal
                    ? "battle_terminal"
                    : "decision_point_stale"
            };
        }

        private static JObject BuildSanitizedPolicyTransition(
            object value,
            JObject expectedAction)
        {
            if (expectedAction == null)
                throw new ArgumentNullException(nameof(expectedAction));
            var wire = JObject.FromObject(value ??
                throw new InvalidOperationException(
                    "Battle step result is unavailable."));
            if (!(wire["info"] is JObject info))
                throw new InvalidOperationException(
                    "Battle step result has no internal status envelope.");
            var observation = FairPositiveProjectObservation(wire["observation"]);
            var rewardToken = wire["reward"];
            if (rewardToken == null ||
                (rewardToken.Type != JTokenType.Integer &&
                 rewardToken.Type != JTokenType.Float))
                throw new InvalidOperationException(
                    "Battle step reward is not numeric.");
            var reward = rewardToken.Value<double>();
            if (double.IsNaN(reward) || double.IsInfinity(reward))
                throw new InvalidOperationException(
                    "Battle step reward is not finite.");
            var accepted = info["accepted"]?.Type == JTokenType.Boolean &&
                           info["accepted"].Value<bool>();
            var stale = info["stale_action"]?.Type == JTokenType.Boolean &&
                        info["stale_action"].Value<bool>();
            if (accepted == stale)
                throw new InvalidOperationException(
                    "Battle step accepted/stale flags disagree.");
            var staleReason = info["stale_reason"];
            if (stale)
            {
                var reason = staleReason?.Value<string>();
                if (reason == null || !SafeStepStaleReasons.Contains(reason))
                    throw new InvalidOperationException(
                        "Battle step has an unsupported stale reason.");
            }
            else if (staleReason != null && staleReason.Type != JTokenType.Null)
            {
                throw new InvalidOperationException(
                    "Accepted battle step carries a stale reason.");
            }

            var perspectiveRef = FairRequireOpaqueReference(
                info["reward_perspective_team_ref"],
                DecisionLeaseRegistry.TeamReferencePrefix,
                "battle step reward_perspective_team_ref");
            var perspectiveRole = info["reward_perspective_role"]?.Value<string>();
            if (!string.Equals(perspectiveRole, "attacker", StringComparison.Ordinal) &&
                !string.Equals(perspectiveRole, "defender", StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "Battle step reward perspective role is unavailable.");
            var expectedPerspective = FairRequireOpaqueReference(
                expectedAction["team_ref"],
                DecisionLeaseRegistry.TeamReferencePrefix,
                "submitted action team_ref");
            if (accepted && !string.Equals(
                    perspectiveRef, expectedPerspective, StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "Battle step reward perspective does not match its submitted action.");

            var terminated = wire["terminated"]?.Type == JTokenType.Boolean &&
                             wire["terminated"].Value<bool>();
            var truncated = wire["truncated"]?.Type == JTokenType.Boolean &&
                            wire["truncated"].Value<bool>();
            if (truncated)
                throw new InvalidOperationException(
                    "Battle step cannot truncate inside the bridge.");
            return new JObject
            {
                ["schema"] = SanitizedTransitionSchema,
                ["observation"] = observation,
                ["reward"] = reward,
                ["reward_perspective_team_ref"] = perspectiveRef,
                ["reward_perspective_role"] = perspectiveRole,
                ["terminated"] = terminated,
                ["truncated"] = false,
                ["accepted"] = accepted,
                ["stale_action"] = stale,
                ["stale_reason"] = stale
                    ? staleReason.DeepClone()
                    : JValue.CreateNull()
            };
        }

        private static SanitizedDecisionJsonOwner RequireSanitizedDecisionOwner(
            ISanitizedDecisionTerminalPayloadOwner owner)
        {
            return owner as SanitizedDecisionJsonOwner
                ?? throw new DecisionLeaseRejectedException();
        }

        private static void RequireExactDecisionFields(
            JObject parameters,
            string operation,
            IReadOnlyCollection<string> expected)
        {
            if (parameters == null || expected == null)
                throw new DecisionLeaseRejectedException();
            var actual = new HashSet<string>(
                parameters.Properties().Select(property => property.Name),
                StringComparer.Ordinal);
            if (!actual.SetEquals(expected))
                throw new DecisionLeaseRejectedException();
        }

        private static string ReadControllerSession(JToken token)
        {
            if (token == null || token.Type != JTokenType.String)
                throw new DecisionLeaseRejectedException();
            var value = token.Value<string>();
            if (value == null ||
                value.Length != ControllerSessionPrefix.Length +
                    ControllerSessionPayloadCharacters ||
                !value.StartsWith(
                    ControllerSessionPrefix, StringComparison.Ordinal))
                throw new DecisionLeaseRejectedException();
            byte[] decoded = null;
            try
            {
                var payload = value.Substring(ControllerSessionPrefix.Length);
                var padded = payload.Replace('-', '+').Replace('_', '/') + "=";
                decoded = Convert.FromBase64String(padded);
                if (decoded.Length != ControllerSessionPayloadBytes)
                    throw new DecisionLeaseRejectedException();
                var canonical = Convert.ToBase64String(decoded)
                    .TrimEnd('=').Replace('+', '-').Replace('/', '_');
                if (!string.Equals(payload, canonical, StringComparison.Ordinal))
                    throw new DecisionLeaseRejectedException();
                return value;
            }
            catch (DecisionLeaseRejectedException)
            {
                throw;
            }
            catch
            {
                throw new DecisionLeaseRejectedException();
            }
            finally
            {
                DecisionLeaseRegistry.Wipe(decoded);
            }
        }

        private static string ReadDecisionToken(JToken token)
        {
            if (token == null || token.Type != JTokenType.String ||
                !DecisionLeaseRegistry.HasCanonicalTokenSyntax(
                    token.Value<string>()))
                throw new DecisionLeaseRejectedException();
            return token.Value<string>();
        }

        private static void RequireDecisionBattleIdentifier(
            BattleFacadeHandle battle,
            JToken token)
        {
            if (battle == null || token == null ||
                token.Type != JTokenType.String ||
                !string.Equals(
                    token.Value<string>(),
                    battle.BattleIdentifier,
                    StringComparison.Ordinal))
                throw new DecisionLeaseRejectedException();
        }

        private static void RequireClosedPolicyAction(JObject action)
        {
            if (action == null) throw new DecisionLeaseRejectedException();
            var type = action["type"]?.Value<string>();
            string[] expected;
            switch (type)
            {
                case "move":
                    expected = new[] { "type", "troop_ref", "team_ref", "to" };
                    break;
                case "attack":
                    expected = new[] { "type", "troop_ref", "team_ref", "target" };
                    break;
                case "wait":
                case "end_turn":
                    expected = new[] { "type", "troop_ref", "team_ref" };
                    break;
                case "cast_spell":
                    expected = new[]
                    {
                        "type", "team_ref", "commander_ref", "spell_id", "spell",
                        "targets"
                    };
                    break;
                case "use_troop_ability":
                    expected = new[]
                    {
                        "type", "troop_ref", "team_ref", "ability_id", "ability",
                        "target"
                    };
                    break;
                default:
                    throw new DecisionLeaseRejectedException();
            }
            var fields = new HashSet<string>(
                action.Properties().Select(property => property.Name),
                StringComparer.Ordinal);
            if (!fields.SetEquals(expected))
                throw new DecisionLeaseRejectedException();
        }

        private static byte[] DecisionActionMemberDigest(
            JObject member,
            bool factorized)
        {
            if (member == null) throw new DecisionLeaseRejectedException();
            var type = member["type"]?.Value<string>();
            if (!factorized || !string.Equals(
                    type, "cast_spell_choice", StringComparison.Ordinal) &&
                !string.Equals(type, "cast_spell", StringComparison.Ordinal))
                return DecisionDigest(member);

            var targetCount = string.Equals(
                type, "cast_spell_choice", StringComparison.Ordinal)
                ? member["targeting"]?["target_count"]?.Value<int?>()
                : (member["targets"] as JArray)?.Count;
            if (!targetCount.HasValue || targetCount.Value <= 0)
                throw new DecisionLeaseRejectedException();
            var identity = new JObject
            {
                ["type"] = "cast_spell_choice",
                ["team_ref"] = member["team_ref"]?.DeepClone(),
                ["commander_ref"] = member["commander_ref"]?.DeepClone(),
                ["spell_id"] = member["spell_id"]?.DeepClone(),
                ["spell"] = member["spell"]?.DeepClone(),
                ["target_count"] = targetCount.Value
            };
            try
            {
                return DecisionDigest(identity);
            }
            finally
            {
                identity.RemoveAll();
            }
        }

        private static bool IsFactorizedStepAction(JObject action)
        {
            if (action == null || !string.Equals(
                    action["type"]?.Value<string>(),
                    "cast_spell",
                    StringComparison.Ordinal))
                return false;

            // Zero-target/instant spells are emitted as concrete actions and
            // therefore bind to their complete canonical action object.  Only a
            // selected non-empty target tuple is authorized through the matching
            // cast_spell_choice member from the factorized spell surface.
            return action["targets"] is JArray targets && targets.Count > 0;
        }

        private static byte[] DecisionDigest(JToken value)
        {
            if (value == null) throw new DecisionLeaseRejectedException();
            byte[] encoded = null;
            try
            {
                encoded = Encoding.UTF8.GetBytes(FairCanonicalJson(value));
                using (var sha = SHA256.Create())
                    return sha.ComputeHash(encoded);
            }
            finally
            {
                DecisionLeaseRegistry.Wipe(encoded);
            }
        }

        private static byte[] DecodeLowerHexSha256(string value)
        {
            if (value == null || value.Length != 64)
                throw new DecisionLeaseRejectedException();
            var bytes = new byte[32];
            try
            {
                for (var index = 0; index < bytes.Length; index++)
                {
                    var high = LowerHexNibble(value[index * 2]);
                    var low = LowerHexNibble(value[index * 2 + 1]);
                    if (high < 0 || low < 0)
                        throw new DecisionLeaseRejectedException();
                    bytes[index] = (byte)((high << 4) | low);
                }
                return bytes;
            }
            catch
            {
                DecisionLeaseRegistry.Wipe(bytes);
                throw;
            }
        }

        private static int LowerHexNibble(char value)
        {
            if (value >= '0' && value <= '9') return value - '0';
            if (value >= 'a' && value <= 'f') return value - 'a' + 10;
            return -1;
        }

        private static bool FixedDigestEquals(byte[] left, byte[] right)
        {
            if (left == null || right == null || left.Length != right.Length)
                return false;
            var difference = 0;
            for (var index = 0; index < left.Length; index++)
                difference |= left[index] ^ right[index];
            return difference == 0;
        }

        private DecisionActionSetCache TryGetDecisionActionSet(string authority)
        {
            lock (_decisionActionSetGate)
            {
                _decisionActionSets.TryGetValue(authority, out var cache);
                return cache;
            }
        }

        private void PublishDecisionActionSet(
            string authority,
            DecisionActionSetCache cache)
        {
            if (cache == null) throw new ArgumentNullException(nameof(cache));
            lock (_decisionActionSetGate)
            {
                if (_decisionActionSets.ContainsKey(authority))
                    throw new DecisionLeaseRejectedException();
                _decisionActionSets.Add(authority, cache);
            }
        }

        private void ClearDecisionActionSet(string authority)
        {
            if (string.IsNullOrWhiteSpace(authority)) return;
            lock (_decisionActionSetGate)
            {
                if (!_decisionActionSets.TryGetValue(authority, out var cache))
                    return;
                _decisionActionSets.Remove(authority);
                cache.Dispose();
            }
        }

        private void InvalidateDecisionAuthority(BattleFacadeHandle battle)
        {
            if (battle == null || !battle.HasOpaqueIdentityAuthority) return;
            InvalidateDecisionAuthority(battle.DecisionBattleAuthority);
        }

        private void RetireActiveDecisionAuthority(BattleFacadeHandle battle)
        {
            if (battle == null || !battle.HasOpaqueIdentityAuthority) return;
            var authority = battle.DecisionBattleAuthority;
            _decisionLeases.InvalidateActiveBattleAuthority(authority);
            ClearDecisionActionSet(authority);
        }

        private void InvalidateDecisionAuthority(
            AuthoritativeOpaqueIdentityOwner owner)
        {
            if (owner == null || owner.IsDisposed) return;
            InvalidateDecisionAuthority(owner.DecisionBattleAuthority);
        }

        private void InvalidateDecisionAuthority(string authority)
        {
            if (string.IsNullOrWhiteSpace(authority)) return;
            _decisionLeases.InvalidateBattleAuthority(authority);
            ClearDecisionActionSet(authority);
        }

        private void RetireAndDisposeOpaqueIdentityAuthority(
            BattleFacadeHandle battle)
        {
            if (battle == null) return;
            Exception invalidationError = null;
            Exception disposalError = null;
            try { InvalidateDecisionAuthority(battle); }
            catch (Exception ex) { invalidationError = ex; }
            try { battle.DisposeOpaqueIdentityAuthority(); }
            catch (Exception ex) { disposalError = ex; }
            ThrowDecisionAuthorityCleanupErrors(
                invalidationError,
                disposalError,
                "Battle authority retirement completed with cleanup errors.");
        }

        private void RetireAndDisposeOpaqueIdentityAuthority(
            AuthoritativeOpaqueIdentityOwner owner)
        {
            if (owner == null) return;
            Exception invalidationError = null;
            Exception disposalError = null;
            try { InvalidateDecisionAuthority(owner); }
            catch (Exception ex) { invalidationError = ex; }
            try { owner.Dispose(); }
            catch (Exception ex) { disposalError = ex; }
            ThrowDecisionAuthorityCleanupErrors(
                invalidationError,
                disposalError,
                "Opaque identity authority retirement completed with cleanup errors.");
        }

        private static void ThrowDecisionAuthorityCleanupErrors(
            Exception invalidationError,
            Exception disposalError,
            string message)
        {
            if (invalidationError != null && disposalError != null)
                throw new AggregateException(
                    message, invalidationError, disposalError);
            if (invalidationError != null)
                throw new InvalidOperationException(message, invalidationError);
            if (disposalError != null)
                throw new InvalidOperationException(message, disposalError);
        }

        internal void DisposeDecisionLeaseIntegration()
        {
            lock (_decisionActionSetGate)
            {
                foreach (var cache in _decisionActionSets.Values)
                    cache.Dispose();
                _decisionActionSets.Clear();
            }
            _decisionLeases.Dispose();
        }
    }
}
