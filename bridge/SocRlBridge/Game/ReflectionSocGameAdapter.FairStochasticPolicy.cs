using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using Newtonsoft.Json.Linq;

namespace SocRlBridge.Game
{
    internal sealed partial class ReflectionSocGameAdapter
    {
        private const string FairAgentLegalActionsSchema =
            "soc-agent-legal-actions/1";

        /// <summary>
        /// Rebuild the policy observation exclusively from the closed positive
        /// whitelist shared with Python's policy_view().  Coordination metadata,
        /// completeness diagnostics, and casualty-completeness diagnostics are
        /// deliberately validated and then omitted rather than copied and filtered.
        /// </summary>
        private static JObject FairPositiveProjectObservation(object value)
        {
            var wire = JObject.FromObject(value ??
                throw new InvalidOperationException(
                    "fair stochastic observation is unavailable"));
            FairRuntimeRequireExactFields(
                wire,
                "fair stochastic observation",
                "schema",
                "control",
                "battle",
                "board",
                "turn",
                "teams",
                "troops",
                "commanders",
                "spell_catalog",
                "troop_ability_catalog",
                "initiative",
                "map_entities",
                "result",
                "completeness");
            FairRuntimeRequireExactString(
                wire["schema"],
                "soc-battle/1",
                "fair stochastic observation schema");

            // Control is required on the bridge wire so that a malformed producer
            // cannot masquerade as a semantic envelope.  It is never projected.
            FairProjectLeafObject(
                wire["control"],
                "fair stochastic observation.control",
                "battle_identifier",
                "state_hash",
                "decision_token");
            FairRequireCompleteObservationProfile(wire["completeness"]);

            return new JObject
            {
                ["schema"] = new JValue("soc-agent-observation/2"),
                ["battle"] = FairProjectLeafObject(
                    wire["battle"],
                    "fair stochastic observation.battle",
                    "active",
                    "finalized",
                    "quick_battle",
                    "attacking_team_ref",
                    "defending_team_ref"),
                ["board"] = FairProjectBoard(wire["board"]),
                ["turn"] = FairProjectLeafObject(
                    wire["turn"],
                    "fair stochastic observation.turn",
                    "round",
                    "turn_index",
                    "active_team_ref",
                    "active_troop_ref"),
                ["teams"] = FairProjectArray(
                    wire["teams"],
                    "fair stochastic observation.teams",
                    FairProjectTeam),
                ["troops"] = FairProjectArray(
                    wire["troops"],
                    "fair stochastic observation.troops",
                    FairProjectTroop),
                ["commanders"] = FairProjectArray(
                    wire["commanders"],
                    "fair stochastic observation.commanders",
                    FairProjectCommander),
                ["spell_catalog"] = FairProjectLeafObject(
                    wire["spell_catalog"],
                    "fair stochastic observation.spell_catalog",
                    "schema",
                    "catalog_id",
                    "spell_count"),
                ["troop_ability_catalog"] = FairProjectLeafObject(
                    wire["troop_ability_catalog"],
                    "fair stochastic observation.troop_ability_catalog",
                    "schema",
                    "catalog_id",
                    "ability_count"),
                ["initiative"] = FairProjectArray(
                    wire["initiative"],
                    "fair stochastic observation.initiative",
                    FairProjectInitiative),
                ["map_entities"] = FairProjectArray(
                    wire["map_entities"],
                    "fair stochastic observation.map_entities",
                    FairProjectMapEntity),
                ["result"] = FairProjectResult(wire["result"])
            };
        }

        private static JObject FairPositiveProjectLegalActions(object value)
        {
            var wire = JObject.FromObject(value ??
                throw new InvalidOperationException(
                    "fair stochastic legal actions are unavailable"));
            FairRuntimeRequireExactFields(
                wire,
                "fair stochastic raw action set",
                "schema",
                "actor",
                "complete",
                "incomplete_reasons",
                "diagnostics",
                "concrete_count",
                "spell_action_count",
                "count",
                "actions",
                "spell_actions");
            FairRuntimeRequireExactString(
                wire["schema"],
                "soc-actions/1",
                "fair stochastic raw action-set schema");

            if (!(wire["actor"] is JObject actor))
                throw new InvalidOperationException(
                    "fair stochastic action-set actor must be an object");
            FairRuntimeRequireExactFields(
                actor,
                "fair stochastic action-set actor",
                "troop_ref",
                "team_ref",
                "commander_ref");
            var actorTroopRef = FairOptionalOpaqueReference(
                actor["troop_ref"], DecisionLeaseRegistry.TroopReferencePrefix,
                "fair stochastic action-set actor.troop_ref");
            var actorTeamRef = FairOptionalOpaqueReference(
                actor["team_ref"], DecisionLeaseRegistry.TeamReferencePrefix,
                "fair stochastic action-set actor.team_ref");
            var actorCommanderRef = FairOptionalOpaqueReference(
                actor["commander_ref"], DecisionLeaseRegistry.CommanderReferencePrefix,
                "fair stochastic action-set actor.commander_ref");
            if ((actorTroopRef == null) != (actorTeamRef == null))
                throw new InvalidOperationException(
                    "fair stochastic action-set actor refs disagree");

            var complete = FairRequireBoolean(
                wire["complete"],
                "fair stochastic action-set complete");
            var reasons = FairProjectIncompleteReasons(wire["incomplete_reasons"]);
            if (complete == (reasons.Count != 0))
                throw new InvalidOperationException(
                    "fair stochastic action-set completeness disagrees with reasons");

            if (!(wire["actions"] is JArray rawActions) ||
                !(wire["spell_actions"] is JArray rawSpellActions))
                throw new InvalidOperationException(
                    "fair stochastic action-set candidates must be arrays");
            var concreteCount = FairRequireInt32(
                wire["concrete_count"],
                "fair stochastic action-set concrete_count");
            var spellCount = FairRequireInt32(
                wire["spell_action_count"],
                "fair stochastic action-set spell_action_count");
            var totalCount = FairRequireInt32(
                wire["count"],
                "fair stochastic action-set count");
            if (concreteCount != rawActions.Count ||
                spellCount != rawSpellActions.Count ||
                totalCount != checked(rawActions.Count + rawSpellActions.Count))
                throw new InvalidOperationException(
                    "fair stochastic action-set counts disagree with candidates");

            // Incomplete enumeration is useful diagnostic control flow, but a
            // partial mask must never reach a policy.  Preserve only closed reason
            // codes and publish no candidates.
            if (!complete)
            {
                return new JObject
                {
                    ["schema"] = FairAgentLegalActionsSchema,
                    ["actions"] = new JArray(),
                    ["spell_actions"] = new JArray(),
                    ["complete"] = false,
                    ["incomplete_reasons"] = reasons
                };
            }

            var actions = new JArray();
            var spellActions = new JArray();
            var identities = new HashSet<string>(StringComparer.Ordinal);
            for (var index = 0; index < rawActions.Count; index++)
            {
                if (!(rawActions[index] is JObject rawAction))
                    throw new InvalidOperationException(
                        "fair stochastic legal actions must contain objects");
                var action = ValidateFairProbeAction(
                    rawAction,
                    "fair stochastic legal actions[" +
                    index.ToString(CultureInfo.InvariantCulture) + "]");
                FairRequireActionMatchesActor(
                    action, actorTroopRef, actorTeamRef, actorCommanderRef, complete);
                FairRequireUniquePolicyDecision(action, identities);
                actions.Add(action);
            }
            for (var index = 0; index < rawSpellActions.Count; index++)
            {
                var choice = FairProjectSpellChoice(
                    rawSpellActions[index],
                    "fair stochastic spell actions[" +
                    index.ToString(CultureInfo.InvariantCulture) + "]");
                if (actorTeamRef == null || actorCommanderRef == null ||
                    !string.Equals(
                        choice["team_ref"].Value<string>(),
                        actorTeamRef,
                        StringComparison.Ordinal) ||
                    !string.Equals(
                        choice["commander_ref"].Value<string>(),
                        actorCommanderRef,
                        StringComparison.Ordinal))
                    throw new InvalidOperationException(
                        "fair stochastic spell choice does not match the authoritative actor");
                FairRequireUniquePolicyDecision(choice, identities);
                spellActions.Add(choice);
            }
            if (actorTroopRef == null &&
                (actions.Count != 0 || spellActions.Count != 0))
                throw new InvalidOperationException(
                    "fair stochastic action set without an actor contains candidates");

            return new JObject
            {
                ["schema"] = FairAgentLegalActionsSchema,
                ["actions"] = actions,
                ["spell_actions"] = spellActions,
                ["complete"] = true,
                ["incomplete_reasons"] = reasons
            };
        }

        private static JObject FairSanitizeProductionTransition(
            object value,
            JObject expectedAction)
        {
            var result = BuildSanitizedPolicyTransition(value, expectedAction);
            if (result["accepted"]?.Value<bool>() != true ||
                result["stale_action"]?.Value<bool>() != false)
                throw new InvalidOperationException(
                    "fair stochastic production sample was not authoritatively accepted");
            return result;
        }

        private static JObject FairProjectBoard(JToken token)
        {
            if (!(token is JObject board))
                throw new InvalidOperationException(
                    "fair stochastic observation.board must be an object");
            FairRuntimeRequireExactFields(
                board,
                "fair stochastic observation.board",
                "width",
                "height",
                "map_type",
                "cells");
            return new JObject
            {
                ["width"] = FairPolicyLeaf(board["width"], "observation.board.width"),
                ["height"] = FairPolicyLeaf(board["height"], "observation.board.height"),
                ["map_type"] = FairPolicyLeaf(board["map_type"], "observation.board.map_type"),
                ["cells"] = FairProjectArray(
                    board["cells"],
                    "fair stochastic observation.board.cells",
                    FairProjectBoardCell)
            };
        }

        private static JToken FairProjectBoardCell(JToken token, string path)
        {
            if (!(token is JObject cell))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                cell,
                path,
                "position",
                "elevation",
                "walkable_static",
                "terrain",
                "occupant_troop_ref",
                "map_entity_refs",
                "blocking_map_entity_refs",
                "interaction_map_entity_refs");
            return new JObject
            {
                ["position"] = FairProjectPoint(cell["position"], path + ".position"),
                ["elevation"] = FairPolicyLeaf(cell["elevation"], path + ".elevation"),
                ["walkable_static"] = FairPolicyLeaf(cell["walkable_static"], path + ".walkable_static"),
                ["terrain"] = FairProjectLeafObject(
                    cell["terrain"],
                    path + ".terrain",
                    "theme_id",
                    "type_id",
                    "custom_type_id",
                    "decoration_id",
                    "effect_id",
                    "water_id",
                    "standalone_decoration_id",
                    "road_id",
                    "bridge_id"),
                ["occupant_troop_ref"] = FairPolicyLeaf(cell["occupant_troop_ref"], path + ".occupant_troop_ref"),
                ["map_entity_refs"] = FairProjectLeafArray(cell["map_entity_refs"], path + ".map_entity_refs"),
                ["blocking_map_entity_refs"] = FairProjectLeafArray(cell["blocking_map_entity_refs"], path + ".blocking_map_entity_refs"),
                ["interaction_map_entity_refs"] = FairProjectLeafArray(cell["interaction_map_entity_refs"], path + ".interaction_map_entity_refs")
            };
        }

        private static JToken FairProjectTeam(JToken token, string path)
        {
            return FairProjectLeafObject(
                token, path, "team_ref", "role", "name", "faction_index", "alive");
        }

        private static JToken FairProjectTroop(JToken token, string path)
        {
            if (!(token is JObject troop))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                troop,
                path,
                "troop_ref",
                "team_ref",
                "commander_ref",
                "troop_definition",
                "faction_index",
                "unit_index",
                "upgrade_type",
                "formation_index",
                "position",
                "alive",
                "stack_size",
                "health",
                "action_economy",
                "stats",
                "essence_generation",
                "statuses",
                "restrictions",
                "troop_ability");
            return new JObject
            {
                ["troop_ref"] = FairPolicyLeaf(troop["troop_ref"], path + ".troop_ref"),
                ["team_ref"] = FairPolicyLeaf(troop["team_ref"], path + ".team_ref"),
                ["commander_ref"] = FairPolicyLeaf(troop["commander_ref"], path + ".commander_ref"),
                ["troop_definition"] = FairPolicyLeaf(troop["troop_definition"], path + ".troop_definition"),
                ["faction_index"] = FairPolicyLeaf(troop["faction_index"], path + ".faction_index"),
                ["unit_index"] = FairPolicyLeaf(troop["unit_index"], path + ".unit_index"),
                ["upgrade_type"] = FairPolicyLeaf(troop["upgrade_type"], path + ".upgrade_type"),
                ["formation_index"] = FairPolicyLeaf(troop["formation_index"], path + ".formation_index"),
                ["position"] = FairProjectOptionalPoint(troop["position"], path + ".position"),
                ["alive"] = FairPolicyLeaf(troop["alive"], path + ".alive"),
                ["stack_size"] = FairPolicyLeaf(troop["stack_size"], path + ".stack_size"),
                ["health"] = FairProjectLeafObject(
                    troop["health"], path + ".health", "current_unit", "stack_total", "max_per_unit"),
                ["action_economy"] = FairProjectLeafObject(
                    troop["action_economy"], path + ".action_economy",
                    "moves_left", "moves_taken", "attacks_left", "attacks_made",
                    "retaliations_left", "retaliations_made"),
                ["stats"] = FairProjectLeafObject(
                    troop["stats"], path + ".stats",
                    "initiative", "movement", "defense", "melee_offense", "ranged_offense"),
                ["essence_generation"] = FairProjectEssence(troop["essence_generation"], path + ".essence_generation"),
                ["statuses"] = FairProjectLeafArray(troop["statuses"], path + ".statuses"),
                ["restrictions"] = FairProjectLeafArray(troop["restrictions"], path + ".restrictions"),
                ["troop_ability"] = FairProjectLeafObject(
                    troop["troop_ability"], path + ".troop_ability",
                    "ability_id", "ability", "activated")
            };
        }

        private static JToken FairProjectCommander(JToken token, string path)
        {
            if (!(token is JObject commander))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                commander,
                path,
                "commander_ref",
                "team_ref",
                "commander_definition",
                "faction_index",
                "level",
                "alive",
                "position",
                "essence_income",
                "essence_wallet",
                "skills",
                "battle_stats",
                "spellcasting");
            return new JObject
            {
                ["commander_ref"] = FairPolicyLeaf(commander["commander_ref"], path + ".commander_ref"),
                ["team_ref"] = FairPolicyLeaf(commander["team_ref"], path + ".team_ref"),
                ["commander_definition"] = FairPolicyLeaf(commander["commander_definition"], path + ".commander_definition"),
                ["faction_index"] = FairPolicyLeaf(commander["faction_index"], path + ".faction_index"),
                ["level"] = FairPolicyLeaf(commander["level"], path + ".level"),
                ["alive"] = FairPolicyLeaf(commander["alive"], path + ".alive"),
                ["position"] = FairProjectOptionalPoint(commander["position"], path + ".position"),
                ["essence_income"] = FairProjectEssence(commander["essence_income"], path + ".essence_income"),
                ["essence_wallet"] = FairProjectEssence(commander["essence_wallet"], path + ".essence_wallet"),
                ["skills"] = FairProjectArray(
                    commander["skills"], path + ".skills",
                    (entry, entryPath) => FairProjectLeafObject(entry, entryPath, "id", "skill", "level")),
                ["battle_stats"] = FairProjectCommanderBattleStats(commander["battle_stats"], path + ".battle_stats"),
                ["spellcasting"] = FairProjectCommanderSpellcasting(commander["spellcasting"], path + ".spellcasting")
            };
        }

        private static JObject FairProjectCommanderBattleStats(JToken token, string path)
        {
            if (!(token is JObject stats))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                stats,
                path,
                "offense",
                "defense",
                "spell_damage_power_percent",
                "essence_leech",
                "statuses");
            return new JObject
            {
                ["offense"] = FairPolicyLeaf(stats["offense"], path + ".offense"),
                ["defense"] = FairPolicyLeaf(stats["defense"], path + ".defense"),
                ["spell_damage_power_percent"] = FairPolicyLeaf(stats["spell_damage_power_percent"], path + ".spell_damage_power_percent"),
                ["essence_leech"] = FairPolicyLeaf(stats["essence_leech"], path + ".essence_leech"),
                ["statuses"] = FairProjectLeafArray(stats["statuses"], path + ".statuses")
            };
        }

        private static JObject FairProjectCommanderSpellcasting(JToken token, string path)
        {
            if (!(token is JObject spellcasting))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                spellcasting,
                path,
                "spells_cast_during_current_troop",
                "spells_cast_during_current_battle_round",
                "spells");
            return new JObject
            {
                ["spells_cast_during_current_troop"] = FairPolicyLeaf(spellcasting["spells_cast_during_current_troop"], path + ".spells_cast_during_current_troop"),
                ["spells_cast_during_current_battle_round"] = FairPolicyLeaf(spellcasting["spells_cast_during_current_battle_round"], path + ".spells_cast_during_current_battle_round"),
                ["spells"] = FairProjectArray(
                    spellcasting["spells"], path + ".spells",
                    (entry, entryPath) => FairProjectLeafObject(
                        entry, entryPath, "spell_id", "current_tier", "affordable"))
            };
        }

        private static JToken FairProjectInitiative(JToken token, string path)
        {
            if (!(token is JObject entry))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                entry, path, "index", "troop_ref", "round", "has_waited", "starting_position");
            return new JObject
            {
                ["index"] = FairPolicyLeaf(entry["index"], path + ".index"),
                ["troop_ref"] = FairPolicyLeaf(entry["troop_ref"], path + ".troop_ref"),
                ["round"] = FairPolicyLeaf(entry["round"], path + ".round"),
                ["has_waited"] = FairPolicyLeaf(entry["has_waited"], path + ".has_waited"),
                ["starting_position"] = FairProjectPoint(entry["starting_position"], path + ".starting_position")
            };
        }

        private static JToken FairProjectMapEntity(JToken token, string path)
        {
            if (!(token is JObject entity))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                entity,
                path,
                "map_entity_ref",
                "blueprint_id",
                "name_key",
                "category",
                "position",
                "enabled",
                "visible",
                "owner_team_ref",
                "blocking",
                "interaction_points",
                "health");
            if (!(entity["blocking"] is JObject blocking))
                throw new InvalidOperationException(path + ".blocking must be an object");
            FairRuntimeRequireExactFields(blocking, path + ".blocking", "mode", "points");
            return new JObject
            {
                ["map_entity_ref"] = FairPolicyLeaf(entity["map_entity_ref"], path + ".map_entity_ref"),
                ["blueprint_id"] = FairPolicyLeaf(entity["blueprint_id"], path + ".blueprint_id"),
                ["name_key"] = FairPolicyLeaf(entity["name_key"], path + ".name_key"),
                ["category"] = FairPolicyLeaf(entity["category"], path + ".category"),
                ["position"] = FairProjectPoint(entity["position"], path + ".position"),
                ["enabled"] = FairPolicyLeaf(entity["enabled"], path + ".enabled"),
                ["visible"] = FairPolicyLeaf(entity["visible"], path + ".visible"),
                ["owner_team_ref"] = FairPolicyLeaf(entity["owner_team_ref"], path + ".owner_team_ref"),
                ["blocking"] = new JObject
                {
                    ["mode"] = FairPolicyLeaf(blocking["mode"], path + ".blocking.mode"),
                    ["points"] = FairProjectArray(blocking["points"], path + ".blocking.points", FairProjectPointToken)
                },
                ["interaction_points"] = FairProjectArray(entity["interaction_points"], path + ".interaction_points", FairProjectPointToken),
                ["health"] = FairProjectOptionalLeafObject(entity["health"], path + ".health", "current", "max", "lost")
            };
        }

        private static JObject FairProjectResult(JToken token)
        {
            const string path = "fair stochastic observation.result";
            if (!(token is JObject result))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                result,
                path,
                "terminal",
                "finalized",
                "winner_team_ref",
                "winner_role",
                "loser_team_ref",
                "loser_role",
                "draw",
                "outcomes",
                "casualties");
            if (!(result["casualties"] is JObject casualties))
                throw new InvalidOperationException(path + ".casualties must be an object");
            FairRuntimeRequireExactFields(casualties, path + ".casualties", "complete", "teams");
            if (!FairRequireBoolean(casualties["complete"], path + ".casualties.complete"))
                throw new InvalidOperationException(
                    "fair stochastic policy observation requires complete casualties");
            var casualtyTeams = FairProjectArray(
                casualties["teams"],
                path + ".casualties.teams",
                FairProjectCasualtyTeam);
            return new JObject
            {
                ["terminal"] = FairPolicyLeaf(result["terminal"], path + ".terminal"),
                ["finalized"] = FairPolicyLeaf(result["finalized"], path + ".finalized"),
                ["winner_team_ref"] = FairPolicyLeaf(result["winner_team_ref"], path + ".winner_team_ref"),
                ["winner_role"] = FairPolicyLeaf(result["winner_role"], path + ".winner_role"),
                ["loser_team_ref"] = FairPolicyLeaf(result["loser_team_ref"], path + ".loser_team_ref"),
                ["loser_role"] = FairPolicyLeaf(result["loser_role"], path + ".loser_role"),
                ["draw"] = FairPolicyLeaf(result["draw"], path + ".draw"),
                ["outcomes"] = FairProjectArray(result["outcomes"], path + ".outcomes", FairProjectOutcome),
                ["casualties"] = new JObject { ["teams"] = casualtyTeams }
            };
        }

        private static JToken FairProjectOutcome(JToken token, string path)
        {
            return FairProjectLeafObject(
                token, path, "team_ref", "role", "outcome", "alive_stacks", "units_remaining");
        }

        private static JToken FairProjectCasualtyTeam(JToken token, string path)
        {
            if (!(token is JObject team))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                team,
                path,
                "team_ref",
                "role",
                "complete",
                "tracked_stacks",
                "units_before_fight",
                "units_remaining_tracked",
                "units_lost");
            if (!FairRequireBoolean(team["complete"], path + ".complete"))
                throw new InvalidOperationException(
                    "fair stochastic policy observation requires complete casualty teams");
            return new JObject
            {
                ["team_ref"] = FairPolicyLeaf(team["team_ref"], path + ".team_ref"),
                ["role"] = FairPolicyLeaf(team["role"], path + ".role"),
                ["tracked_stacks"] = FairPolicyLeaf(team["tracked_stacks"], path + ".tracked_stacks"),
                ["units_before_fight"] = FairPolicyLeaf(team["units_before_fight"], path + ".units_before_fight"),
                ["units_remaining_tracked"] = FairPolicyLeaf(team["units_remaining_tracked"], path + ".units_remaining_tracked"),
                ["units_lost"] = FairPolicyLeaf(team["units_lost"], path + ".units_lost")
            };
        }

        private static void FairRequireCompleteObservationProfile(JToken token)
        {
            if (!(token is JObject completeness))
                throw new InvalidOperationException(
                    "fair stochastic observation.completeness must be an object");
            FairRuntimeRequireExactFields(
                completeness,
                "fair stochastic observation.completeness",
                "terrain",
                "map_entities",
                "troops",
                "commanders",
                "spells",
                "troop_abilities",
                "battle_result",
                "missing");
            FairRuntimeRequireExactString(completeness["terrain"], "layers_and_static_walkability", "observation completeness terrain");
            FairRuntimeRequireExactString(completeness["map_entities"], "visible_geometry_identity_health", "observation completeness map_entities");
            FairRuntimeRequireExactString(completeness["troops"], "core", "observation completeness troops");
            FairRuntimeRequireExactString(completeness["commanders"], "identity_essence_income_wallet_skills_and_battle_stats", "observation completeness commanders");
            FairRuntimeRequireExactString(completeness["spells"], "catalog_reference_plus_commander_spell_state", "observation completeness spells");
            FairRuntimeRequireExactString(completeness["troop_abilities"], "catalog_reference_plus_troop_state", "observation completeness troop_abilities");
            FairRuntimeRequireExactString(completeness["battle_result"], "outcome_and_casualties", "observation completeness battle_result");
            if (!(completeness["missing"] is JArray missing) || missing.Count != 0)
                throw new InvalidOperationException(
                    "fair stochastic policy observation requires a complete semantic profile");
        }

        private static JObject FairProjectEssence(JToken token, string path)
        {
            return FairProjectLeafObject(
                token, path, "Order", "Creation", "Chaos", "Arcana", "Destruction");
        }

        private static JObject FairProjectPoint(JToken token, string path)
        {
            if (!(token is JObject point))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(point, path, "x", "y");
            FairRequireInt32(point["x"], path + ".x");
            FairRequireInt32(point["y"], path + ".y");
            return new JObject
            {
                ["x"] = point["x"].DeepClone(),
                ["y"] = point["y"].DeepClone()
            };
        }

        private static JToken FairProjectPointToken(JToken token, string path)
        {
            return FairProjectPoint(token, path);
        }

        private static JToken FairProjectOptionalPoint(JToken token, string path)
        {
            return token == null || token.Type == JTokenType.Null
                ? JValue.CreateNull()
                : FairProjectPoint(token, path);
        }

        private static JObject FairProjectLeafObject(
            JToken token,
            string path,
            params string[] fields)
        {
            if (!(token is JObject value))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(value, path, fields);
            var result = new JObject();
            foreach (var field in fields)
                result[field] = FairPolicyLeaf(value[field], path + "." + field);
            return result;
        }

        private static JToken FairProjectOptionalLeafObject(
            JToken token,
            string path,
            params string[] fields)
        {
            return token == null || token.Type == JTokenType.Null
                ? JValue.CreateNull()
                : FairProjectLeafObject(token, path, fields);
        }

        private static JArray FairProjectArray(
            JToken token,
            string path,
            Func<JToken, string, JToken> projector)
        {
            if (!(token is JArray values))
                throw new InvalidOperationException(path + " must be an array");
            var result = new JArray();
            for (var index = 0; index < values.Count; index++)
            {
                result.Add(projector(
                    values[index],
                    path + "[" + index.ToString(CultureInfo.InvariantCulture) + "]"));
            }
            return result;
        }

        private static JArray FairProjectLeafArray(JToken token, string path)
        {
            return FairProjectArray(token, path, FairPolicyLeaf);
        }

        private static JToken FairPolicyLeaf(JToken token, string path)
        {
            if (token == null)
                throw new InvalidOperationException(path + " is missing");
            switch (token.Type)
            {
                case JTokenType.Null:
                case JTokenType.Boolean:
                case JTokenType.Integer:
                case JTokenType.String:
                    return token.DeepClone();
                case JTokenType.Float:
                    var value = token.Value<double>();
                    if (double.IsNaN(value) || double.IsInfinity(value))
                        throw new InvalidOperationException(path + " must be finite");
                    return token.DeepClone();
                default:
                    throw new InvalidOperationException(
                        path + " must be a JSON scalar in the closed policy schema");
            }
        }

        private static JArray FairProjectIncompleteReasons(JToken token)
        {
            if (!(token is JArray values))
                throw new InvalidOperationException(
                    "fair stochastic incomplete reasons must be an array");
            var result = new List<string>(values.Count);
            foreach (var value in values)
            {
                if (value.Type != JTokenType.String ||
                    string.IsNullOrWhiteSpace(value.Value<string>()) ||
                    !SafeActionIncompleteReasons.Contains(value.Value<string>()))
                    throw new InvalidOperationException(
                        "fair stochastic action set contains an unsupported incomplete reason");
                result.Add(value.Value<string>());
            }
            var ordered = result
                .Distinct(StringComparer.Ordinal)
                .OrderBy(reason => reason, StringComparer.Ordinal)
                .ToArray();
            if (!result.SequenceEqual(ordered, StringComparer.Ordinal))
                throw new InvalidOperationException(
                    "fair stochastic incomplete reasons must be sorted and unique");
            return new JArray(ordered);
        }

        private static JObject FairProjectSpellChoice(JToken token, string path)
        {
            if (!(token is JObject choice))
                throw new InvalidOperationException(path + " must be an object");
            FairRuntimeRequireExactFields(
                choice, path, "type", "team_ref", "commander_ref", "spell_id", "spell", "targeting");
            FairRuntimeRequireExactString(choice["type"], "cast_spell_choice", path + ".type");
            FairRequireOpaqueReference(
                choice["team_ref"], DecisionLeaseRegistry.TeamReferencePrefix,
                path + ".team_ref");
            FairRequireOpaqueReference(
                choice["commander_ref"], DecisionLeaseRegistry.CommanderReferencePrefix,
                path + ".commander_ref");
            FairRequireInt32(choice["spell_id"], path + ".spell_id");
            ValidateFairProbeOptionalDisplayIdentifier(choice["spell"], path + ".spell");
            if (!(choice["targeting"] is JObject targeting))
                throw new InvalidOperationException(path + ".targeting must be an object");
            FairRuntimeRequireExactFields(
                targeting,
                path + ".targeting",
                "mode",
                "target_count",
                "target_type",
                "effect_type",
                "initial_option_count");
            FairRuntimeRequireExactString(targeting["mode"], "factorized", path + ".targeting.mode");
            if (FairRequireInt32(targeting["target_count"], path + ".targeting.target_count") <= 0 ||
                FairRequireInt32(targeting["initial_option_count"], path + ".targeting.initial_option_count") <= 0)
                throw new InvalidOperationException(
                    "fair stochastic spell targeting counts must be positive");
            FairRequireStableMetadata(targeting["target_type"], path + ".targeting.target_type");
            FairRequireStableMetadata(targeting["effect_type"], path + ".targeting.effect_type");
            return (JObject)choice.DeepClone();
        }

        private static void FairRequireActionMatchesActor(
            JObject action,
            string actorTroopRef,
            string actorTeamRef,
            string actorCommanderRef,
            bool complete)
        {
            if (actorTeamRef == null ||
                !string.Equals(
                    FairRequireOpaqueReference(
                        action["team_ref"], DecisionLeaseRegistry.TeamReferencePrefix,
                        "legal action team_ref"),
                    actorTeamRef,
                    StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "fair stochastic legal action does not match the authoritative team");
            var type = action["type"].Value<string>();
            if (string.Equals(type, "cast_spell", StringComparison.Ordinal))
            {
                if (actorCommanderRef == null ||
                    !string.Equals(
                        FairRequireOpaqueReference(
                            action["commander_ref"],
                            DecisionLeaseRegistry.CommanderReferencePrefix,
                            "legal action commander_ref"),
                        actorCommanderRef,
                        StringComparison.Ordinal))
                    throw new InvalidOperationException(
                        "fair stochastic spell action does not match the authoritative commander");
            }
            else if (actorTroopRef == null ||
                     !string.Equals(
                         FairRequireOpaqueReference(
                             action["troop_ref"],
                             DecisionLeaseRegistry.TroopReferencePrefix,
                             "legal action troop_ref"),
                         actorTroopRef,
                         StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "fair stochastic legal action does not match the authoritative troop");
            }
            if (complete && string.Equals(type, "use_troop_ability", StringComparison.Ordinal) &&
                (action["ability_id"] == null || action["ability_id"].Type == JTokenType.Null))
                throw new InvalidOperationException(
                    "complete fair stochastic ability action requires ability_id");
        }

        private static void FairRequireUniquePolicyDecision(
            JObject decision,
            ISet<string> identities)
        {
            var identity = FairCanonicalJson(decision);
            if (!identities.Add(identity))
                throw new InvalidOperationException(
                    "fair stochastic legal action set contains a duplicate decision");
        }

        private static int? FairOptionalInt32(JToken token, string path)
        {
            return token == null || token.Type == JTokenType.Null
                ? (int?)null
                : FairRequireInt32(token, path);
        }

        private static string FairRequireOpaqueReference(
            JToken token,
            string prefix,
            string path)
        {
            if (token == null || token.Type != JTokenType.String ||
                !DecisionLeaseRegistry.HasCanonicalOpaqueReferenceSyntax(
                    token.Value<string>(), prefix))
                throw new InvalidOperationException(path + " must be a canonical opaque reference");
            return token.Value<string>();
        }

        private static string FairOptionalOpaqueReference(
            JToken token,
            string prefix,
            string path)
        {
            return token == null || token.Type == JTokenType.Null
                ? null
                : FairRequireOpaqueReference(token, prefix, path);
        }

        private static bool FairRequireBoolean(JToken token, string path)
        {
            if (token == null || token.Type != JTokenType.Boolean)
                throw new InvalidOperationException(path + " must be a JSON boolean");
            return token.Value<bool>();
        }

        private static void FairRequireNonemptyString(JToken token, string path)
        {
            if (token == null || token.Type != JTokenType.String ||
                string.IsNullOrWhiteSpace(token.Value<string>()))
                throw new InvalidOperationException(path + " must be a non-empty string");
        }

        private static void FairRequireStableMetadata(JToken token, string path)
        {
            FairRequireNonemptyString(token, path);
            if (string.Equals(token.Value<string>(), "Unknown", StringComparison.Ordinal))
                throw new InvalidOperationException(path + " must contain stable metadata");
        }
    }
}
