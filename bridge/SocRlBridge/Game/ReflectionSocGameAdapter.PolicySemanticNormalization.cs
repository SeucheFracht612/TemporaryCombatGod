using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using Newtonsoft.Json.Linq;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string FairPolicySemanticNormalizationSchema =
            "soc-policy-semantic-normalization/1";

        private enum FairPolicyReferenceKind
        {
            Team,
            Troop,
            Commander,
            MapEntity
        }

        /// <summary>
        /// A qualification-local/public-semantic reference index.  Opaque values
        /// are dictionary keys only: they are never decoded, sorted, hashed to
        /// determine order, or converted into model features.  Aliases are
        /// allocated from the canonical public definition-array occurrence order
        /// and retained across the related observation/action/transition bundle.
        /// </summary>
        private sealed class FairPolicySemanticReferenceIndex
        {
            private sealed class KindIndex
            {
                internal readonly FairPolicyReferenceKind Kind;
                internal readonly Dictionary<string, string> AliasByReference =
                    new Dictionary<string, string>(StringComparer.Ordinal);
                internal readonly Dictionary<string, string> ReferenceByAlias =
                    new Dictionary<string, string>(StringComparer.Ordinal);
                internal readonly List<string> ReferencesInOccurrenceOrder =
                    new List<string>();

                internal KindIndex(FairPolicyReferenceKind kind)
                {
                    Kind = kind;
                }
            }

            private readonly Dictionary<FairPolicyReferenceKind, KindIndex>
                _byKind;

            internal FairPolicySemanticReferenceIndex()
            {
                _byKind = Enum.GetValues(typeof(FairPolicyReferenceKind))
                    .Cast<FairPolicyReferenceKind>()
                    .ToDictionary(kind => kind, kind => new KindIndex(kind));
            }

            internal void RegisterObservation(JObject observation, string path)
            {
                if (observation == null)
                    throw new ArgumentNullException(nameof(observation));
                FairRuntimeRequireExactString(
                    observation["schema"],
                    AgentObservationSchema,
                    path + ".schema");
                RegisterDefinitionArray(
                    observation["teams"], "team_ref",
                    FairPolicyReferenceKind.Team, path + ".teams");
                RegisterDefinitionArray(
                    observation["troops"], "troop_ref",
                    FairPolicyReferenceKind.Troop, path + ".troops");
                RegisterDefinitionArray(
                    observation["commanders"], "commander_ref",
                    FairPolicyReferenceKind.Commander, path + ".commanders");
                RegisterDefinitionArray(
                    observation["map_entities"], "map_entity_ref",
                    FairPolicyReferenceKind.MapEntity,
                    path + ".map_entities");
            }

            internal JObject NormalizeObject(JObject value, string path)
            {
                if (value == null) throw new ArgumentNullException(nameof(value));
                return (JObject)NormalizeToken(value, null, path);
            }

            internal JArray NormalizeArray(JArray value, string path)
            {
                if (value == null) throw new ArgumentNullException(nameof(value));
                return (JArray)NormalizeToken(value, null, path);
            }

            internal JObject RebindObjectFrom(
                FairPolicySemanticReferenceIndex source,
                JObject value,
                string path)
            {
                if (source == null) throw new ArgumentNullException(nameof(source));
                if (value == null) throw new ArgumentNullException(nameof(value));
                return (JObject)RebindTokenFrom(source, value, null, path);
            }

            internal string ReferenceSetSha256()
            {
                // Fixed kind order and first semantic occurrence order are part of
                // the closed normalization contract.  Opaque values never
                // participate in ordering.
                var rows = new JArray();
                foreach (var kind in new[]
                         {
                             FairPolicyReferenceKind.Team,
                             FairPolicyReferenceKind.Troop,
                             FairPolicyReferenceKind.Commander,
                             FairPolicyReferenceKind.MapEntity
                         })
                {
                    foreach (var reference in
                             _byKind[kind].ReferencesInOccurrenceOrder)
                    {
                        rows.Add(new JObject
                        {
                            ["kind"] = KindLabel(kind),
                            ["reference"] = reference
                        });
                    }
                }
                return Sha256(FairCanonicalJson(rows));
            }

            private void RegisterDefinitionArray(
                JToken token,
                string referenceField,
                FairPolicyReferenceKind kind,
                string path)
            {
                if (!(token is JArray values))
                    throw new InvalidOperationException(
                        path + " must be a canonical public array");
                for (var index = 0; index < values.Count; index++)
                {
                    if (!(values[index] is JObject definition))
                        throw new InvalidOperationException(
                            path + "[" + index.ToString(
                                CultureInfo.InvariantCulture) +
                            "] must be an object");
                    Register(
                        kind,
                        definition[referenceField],
                        path + "[" + index.ToString(
                            CultureInfo.InvariantCulture) + "]." +
                        referenceField);
                }
            }

            private void Register(
                FairPolicyReferenceKind kind,
                JToken token,
                string path)
            {
                if (token == null || token.Type != JTokenType.String ||
                    string.IsNullOrEmpty(token.Value<string>()))
                    throw new InvalidOperationException(
                        path + " must contain an opaque reference");
                var reference = FairRequireOpaqueReference(
                    token, ReferencePrefix(kind), path);
                var index = _byKind[kind];
                if (index.AliasByReference.ContainsKey(reference)) return;
                var alias = KindLabel(kind) + ":" +
                    index.ReferencesInOccurrenceOrder.Count.ToString(
                        CultureInfo.InvariantCulture);
                if (index.ReferenceByAlias.ContainsKey(alias))
                    throw new InvalidOperationException(
                        "semantic reference alias collision");
                index.AliasByReference.Add(reference, alias);
                index.ReferenceByAlias.Add(alias, reference);
                index.ReferencesInOccurrenceOrder.Add(reference);
            }

            private JToken NormalizeToken(
                JToken value,
                string field,
                string path)
            {
                if (value == null)
                    throw new InvalidOperationException(path + " is missing");
                var kind = ReferenceKindForField(field);
                if (kind.HasValue)
                    return NormalizeReferenceToken(value, kind.Value, path);
                if (value is JObject objectValue)
                {
                    var result = new JObject();
                    foreach (var property in objectValue.Properties())
                    {
                        result[property.Name] = NormalizeToken(
                            property.Value,
                            property.Name,
                            path + "." + property.Name);
                    }
                    return result;
                }
                if (value is JArray arrayValue)
                {
                    var result = new JArray();
                    for (var index = 0; index < arrayValue.Count; index++)
                    {
                        result.Add(NormalizeToken(
                            arrayValue[index],
                            null,
                            path + "[" + index.ToString(
                                CultureInfo.InvariantCulture) + "]"));
                    }
                    return result;
                }
                return value.DeepClone();
            }

            private JToken RebindTokenFrom(
                FairPolicySemanticReferenceIndex source,
                JToken value,
                string field,
                string path)
            {
                if (value == null)
                    throw new InvalidOperationException(path + " is missing");
                var kind = ReferenceKindForField(field);
                if (kind.HasValue)
                {
                    if (value.Type == JTokenType.Null) return JValue.CreateNull();
                    if (value is JArray references)
                    {
                        var result = new JArray();
                        for (var index = 0; index < references.Count; index++)
                        {
                            result.Add(RebindOne(
                                source,
                                kind.Value,
                                references[index],
                                path + "[" + index.ToString(
                                    CultureInfo.InvariantCulture) + "]"));
                        }
                        return result;
                    }
                    return RebindOne(source, kind.Value, value, path);
                }
                if (value is JObject objectValue)
                {
                    var result = new JObject();
                    foreach (var property in objectValue.Properties())
                    {
                        result[property.Name] = RebindTokenFrom(
                            source,
                            property.Value,
                            property.Name,
                            path + "." + property.Name);
                    }
                    return result;
                }
                if (value is JArray arrayValue)
                {
                    var result = new JArray();
                    for (var index = 0; index < arrayValue.Count; index++)
                    {
                        result.Add(RebindTokenFrom(
                            source,
                            arrayValue[index],
                            null,
                            path + "[" + index.ToString(
                                CultureInfo.InvariantCulture) + "]"));
                    }
                    return result;
                }
                return value.DeepClone();
            }

            private JToken NormalizeReferenceToken(
                JToken value,
                FairPolicyReferenceKind kind,
                string path)
            {
                if (value.Type == JTokenType.Null) return JValue.CreateNull();
                if (value is JArray references)
                {
                    var result = new JArray();
                    for (var index = 0; index < references.Count; index++)
                    {
                        result.Add(NormalizeOne(
                            kind,
                            references[index],
                            path + "[" + index.ToString(
                                CultureInfo.InvariantCulture) + "]"));
                    }
                    return result;
                }
                return NormalizeOne(kind, value, path);
            }

            private JToken NormalizeOne(
                FairPolicyReferenceKind kind,
                JToken token,
                string path)
            {
                if (token == null || token.Type != JTokenType.String)
                    throw new InvalidOperationException(
                        path + " must be an indexed opaque reference");
                var reference = token.Value<string>();
                if (!_byKind[kind].AliasByReference.TryGetValue(
                        reference, out var alias))
                    throw new InvalidOperationException(
                        path + " is absent from canonical public definition arrays");
                return new JValue(alias);
            }

            private JToken RebindOne(
                FairPolicySemanticReferenceIndex source,
                FairPolicyReferenceKind kind,
                JToken token,
                string path)
            {
                if (token == null || token.Type != JTokenType.String)
                    throw new InvalidOperationException(
                        path + " must be an indexed opaque reference");
                var sourceReference = token.Value<string>();
                if (!source._byKind[kind].AliasByReference.TryGetValue(
                        sourceReference, out var alias) ||
                    !_byKind[kind].ReferenceByAlias.TryGetValue(
                        alias, out var destinationReference))
                    throw new InvalidOperationException(
                        path + " cannot be rebound by public semantic occurrence");
                return new JValue(destinationReference);
            }

            private static FairPolicyReferenceKind? ReferenceKindForField(
                string field)
            {
                if (string.IsNullOrEmpty(field)) return null;
                switch (field)
                {
                    case "team_ref":
                    case "attacking_team_ref":
                    case "defending_team_ref":
                    case "active_team_ref":
                    case "owner_team_ref":
                    case "winner_team_ref":
                    case "loser_team_ref":
                    case "reward_perspective_team_ref":
                        return FairPolicyReferenceKind.Team;
                    case "troop_ref":
                    case "active_troop_ref":
                    case "occupant_troop_ref":
                        return FairPolicyReferenceKind.Troop;
                    case "commander_ref":
                        return FairPolicyReferenceKind.Commander;
                    case "map_entity_ref":
                    case "map_entity_refs":
                    case "blocking_map_entity_refs":
                    case "interaction_map_entity_refs":
                        return FairPolicyReferenceKind.MapEntity;
                    default:
                        return null;
                }
            }

            private static string KindLabel(FairPolicyReferenceKind kind)
            {
                switch (kind)
                {
                    case FairPolicyReferenceKind.Team: return "team";
                    case FairPolicyReferenceKind.Troop: return "troop";
                    case FairPolicyReferenceKind.Commander: return "commander";
                    case FairPolicyReferenceKind.MapEntity: return "map_entity";
                    default:
                        throw new ArgumentOutOfRangeException(nameof(kind));
                }
            }

            private static string ReferencePrefix(FairPolicyReferenceKind kind)
            {
                switch (kind)
                {
                    case FairPolicyReferenceKind.Team:
                        return DecisionLeaseRegistry.TeamReferencePrefix;
                    case FairPolicyReferenceKind.Troop:
                        return DecisionLeaseRegistry.TroopReferencePrefix;
                    case FairPolicyReferenceKind.Commander:
                        return DecisionLeaseRegistry.CommanderReferencePrefix;
                    case FairPolicyReferenceKind.MapEntity:
                        return OpaqueBattleIdentityRegistry.MapEntityPrefix;
                    default:
                        throw new ArgumentOutOfRangeException(nameof(kind));
                }
            }
        }

        /// <summary>
        /// Build PRF action coordinates from player-visible semantic occurrence,
        /// never from randomized opaque bytes or hidden integer engine ids.
        /// Observation capture is proven not to change the complete parent state.
        /// </summary>
        private List<JObject> FairBuildStochasticActionCoordinates(
            IsolatedSimulationRecord record,
            SnapshotRecord parentState,
            IReadOnlyList<JObject> actions)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            if (parentState == null)
                throw new ArgumentNullException(nameof(parentState));
            if (actions == null || actions.Count == 0)
                throw new ArgumentException(
                    "stochastic action coordinates require actions",
                    nameof(actions));

            RestoreSimulationSnapshotCore(record, parentState);
            UnityEngine.Random.state = parentState.UnityRandomState;
            var observation = FairPositiveProjectObservation(
                ObserveInternal(record.Battle));
            var index = new FairPolicySemanticReferenceIndex();
            index.RegisterObservation(
                observation, "stochastic_action_coordinate.observation");
            var coordinates = actions.Select((action, actionIndex) =>
                index.NormalizeObject(
                    action,
                    "stochastic_action_coordinate.actions[" +
                    actionIndex.ToString(CultureInfo.InvariantCulture) + "]"))
                .ToList();
            var unique = new HashSet<string>(StringComparer.Ordinal);
            foreach (var coordinate in coordinates)
            {
                if (!unique.Add(FairCanonicalJson(coordinate)))
                    throw new InvalidOperationException(
                        "semantic stochastic action coordinates are not unique");
            }

            using (var proof = CaptureSimulationCheckpoint(
                       record, parentState.UnityRandomState))
            {
                RequireExactEngineStateEquality(
                    parentState,
                    proof,
                    "Semantic action-coordinate projection changed its parent state.");
            }
            UnityEngine.Random.state = parentState.UnityRandomState;
            return coordinates;
        }
    }
}
