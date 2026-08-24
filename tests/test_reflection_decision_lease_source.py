from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GAME = ROOT / "bridge/SocRlBridge/Game"
ADAPTER = GAME / "ReflectionSocGameAdapter.cs"
LEASES = GAME / "ReflectionSocGameAdapter.DecisionLeases.cs"
REGISTRY = GAME / "DecisionLeaseRegistry.cs"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(source: str, start: str, end: str) -> str:
    return source.split(start, 1)[1].split(end, 1)[0]


def test_dispatch_exposes_only_the_final_lease_bound_policy_routes() -> None:
    source = _read(ADAPTER)
    dispatch = _section(
        source,
        "public object HandleBattleRequest(string method, JObject parameters)",
        "private object SimulationProbe()",
    )
    for route in (
        "battle.observe",
        "battle.action_set",
        "battle.spell_target_options",
        "battle.step",
        "battle.sim.observe",
        "battle.sim.action_set",
        "battle.sim.spell_target_options",
        "battle.sim.step",
    ):
        assert f'case "{route}":' in dispatch
    for legacy in (
        "battle.legal_actions",
        "battle.resolve_spell_choice",
        "battle.sim.legal_actions",
        "battle.sim.resolve_spell_choice",
    ):
        assert f'case "{legacy}":' not in dispatch


def test_private_request_shapes_are_closed_and_session_bound() -> None:
    source = _read(LEASES)
    assert 'new[] { "controller_session" }' in source
    assert 'new[] { "simulation_id", "controller_session" }' in source
    for field in (
        '"controller_session"',
        '"battle_identifier"',
        '"decision_token"',
    ):
        assert source.count(field) >= 3
    for field in ('"team_ref"', '"commander_ref"', '"spell_id"', '"selected_targets"'):
        assert field in source
    assert "RequireExactDecisionFields(" in source
    assert "ReadControllerSession(" in source
    assert "RequireDecisionBattleIdentifier(" in source
    assert "ReadDecisionToken(" in source
    assert (
        "expected"
        not in _section(
            source,
            "private JObject StepWithDecisionLease(",
            "private DecisionLeasePrivateContext",
        ).split("var actionMember", 1)[0]
    )


def test_observe_issues_only_registry_tokens_and_terminal_uses_null() -> None:
    source = _read(LEASES)
    observe = _section(
        source,
        "private JObject ObserveWithDecisionLease(",
        "private JObject BoundActionSet(",
    )
    assert "_decisionLeases.IssueObservationLease(context)" in observe
    assert 'control["decision_token"] = JValue.CreateNull();' in observe
    assert "RetireActiveDecisionAuthority(battle);" in observe
    assert "dec_" not in observe
    assert "Guid" not in observe


def test_action_set_authorizes_before_soc_enumeration_and_owns_cache() -> None:
    source = _read(LEASES)
    action_set = _section(
        source,
        "private JObject BoundActionSet(",
        "private object LeaseSpellTargetOptions(",
    )
    assert action_set.index("AuthorizeActionSetEnumeration") < action_set.index(
        "BuildActionSetPayload"
    )
    assert action_set.index("BuildActionSetPayload") < action_set.index(
        "BindAuthoritativeActionSet", action_set.index("BuildActionSetPayload")
    )
    cache = _section(
        source,
        "private sealed class DecisionActionSetCache",
        "private sealed class SanitizedDecisionJsonOwner",
    )
    assert "Payload = (JObject)payload.DeepClone();" in cache
    assert "DecisionLeaseRegistry.Wipe(digest);" in cache
    assert "member?.RemoveAll();" in cache
    assert "Payload?.RemoveAll();" in cache


def test_targets_authorize_member_then_reverse_resolve_kind_before_soc_validator() -> (
    None
):
    source = _read(LEASES)
    targets = _section(
        source,
        "private object LeaseSpellTargetOptions(",
        "private JObject StepWithDecisionLease(",
    )
    authorize = targets.index("AuthorizeBoundActionMember")
    team_resolve = targets.index("battle.ResolveOpaqueTeamReference")
    commander_resolve = targets.index("battle.ResolveOpaqueCommanderReference")
    validator = targets.index("SpellTargetOptionsAuthorized")
    assert authorize < team_resolve < validator
    assert authorize < commander_resolve < validator
    assert '"decision_point_stale"' in targets
    assert '"battle_terminal"' in targets


def test_step_consumes_before_execution_replays_exact_payload_and_never_masks_execution_failure() -> (
    None
):
    source = _read(LEASES)
    step = _section(
        source,
        "private JObject StepWithDecisionLease(",
        "private DecisionLeasePrivateContext",
    )
    assert step.index("TryReplayConsumedTerminalResult") < step.index(
        "CaptureObservation(battle)"
    )
    assert step.index("ConsumeOrReplay") < step.index("var raw = Step(")
    assert "catch (DecisionLeaseRejectedException)" in step
    assert "DecisionLeaseExecutionFailedException" not in step
    assert "BuildStalePolicyTransition" in step
    assert "finally" in step
    assert "DecisionLeaseRegistry.Wipe(actionMember);" in step
    assert "DecisionLeaseRegistry.Wipe(requestDigest);" in step


def test_instant_spells_bind_concretely_and_targeted_spells_bind_factorized() -> None:
    source = _read(LEASES)
    helper = _section(
        source,
        "private static bool IsFactorizedStepAction(",
        "private static byte[] DecisionDigest(",
    )
    assert '"cast_spell"' in helper
    assert 'action["targets"] is JArray targets && targets.Count > 0' in helper
    assert "Zero-target/instant spells" in helper


def test_sanitized_transition_is_the_closed_token_free_v3_shape() -> None:
    source = _read(LEASES)
    sanitized = _section(
        source,
        "private static JObject BuildSanitizedPolicyTransition(",
        "private static SanitizedDecisionJsonOwner",
    )
    stale = _section(
        source,
        "private JObject BuildStalePolicyTransition(",
        "private static JObject BuildSanitizedPolicyTransition(",
    )
    sanitized_wire = sanitized.rsplit("return new JObject", 1)[1]
    stale_wire = stale.rsplit("return new JObject", 1)[1]
    required = {
        "schema",
        "observation",
        "reward",
        "reward_perspective_team_ref",
        "reward_perspective_role",
        "terminated",
        "truncated",
        "accepted",
        "stale_action",
        "stale_reason",
    }
    for field in required:
        assert f'["{field}"]' in sanitized_wire
        assert f'["{field}"]' in stale_wire
    for private in (
        "decision_token",
        "controller_session",
        "battle_identifier",
        "state_hash",
        "info",
    ):
        assert f'["{private}"]' not in sanitized_wire
        assert f'["{private}"]' not in stale_wire


def test_metrics_project_exactly_the_rich_23_key_registry_receipt() -> None:
    source = _read(ADAPTER)
    projection = _section(
        source,
        "decision_lease_registry = new",
        "handle_tombstones = new",
    )
    keys = set(re.findall(r"^\s*([a-z][a-z0-9_]*)\s*=", projection, re.MULTILINE))
    assert keys == {
        "active_lease_count",
        "active_lease_capacity",
        "terminal_entry_count",
        "terminal_entry_capacity",
        "bound_member_count",
        "bound_member_capacity",
        "maximum_members_per_lease",
        "high_water_active_lease_count",
        "high_water_terminal_entry_count",
        "high_water_bound_member_count",
        "issued_lease_count",
        "bound_action_set_count",
        "consumed_lease_count",
        "completed_execution_count",
        "replayed_result_count",
        "invalidated_lease_count",
        "terminal_eviction_count",
        "generic_rejection_count",
        "resource_limit_rejection_count",
        "identifier_collision_retry_count",
        "execution_failure_count",
        "payload_clone_failure_count",
        "payload_cleanup_failure_count",
    }


def test_policy_observation_producers_use_kind_correct_refs_and_roles() -> None:
    source = _read(ADAPTER)
    observation = _section(
        source,
        "private ObservationCapture CaptureObservation(",
        "private object ObservationProfile(",
    )
    for field in (
        "attacking_team_ref",
        "defending_team_ref",
        "active_troop_ref",
        "active_team_ref",
    ):
        assert f"{field} =" in observation
    for legacy in (
        "attacking_team_id =",
        "defending_team_id =",
        "active_troop_id =",
        "active_team_id =",
    ):
        assert legacy not in observation

    team = _section(
        source,
        "public List<object> TeamSnapshot()",
        "public List<object> TroopSnapshot()",
    )
    assert "team_ref = OpaqueTeamReferenceForInternalId" in team
    assert "role," in team
    assert "byId[AttackingTeamId]" in team
    assert "byId[DefendingTeamId]" in team

    troop = _section(
        source,
        "public List<object> TroopSnapshot()",
        "private Dictionary<int, int> InitialFormationIndexes()",
    )
    for field in ("troop_ref", "team_ref", "commander_ref", "troop_definition"):
        assert f"{field} =" in troop
    assert "PrivateOrderOrdinal = OpaqueTroopStableOrderOrdinal" in troop

    result = _section(
        source,
        "public BattleResultCapture BattleResultSnapshot()",
        "public BattleStartUnitsSnapshot CaptureBattleStartUnits()",
    )
    for field in (
        "winner_team_ref",
        "winner_role",
        "loser_team_ref",
        "loser_role",
        "team_ref",
        "role",
    ):
        assert field in result
    assert "new object[] { attackerCasualties, defenderCasualties }" in result


def test_map_identity_and_public_order_never_sort_opaque_ref_text() -> None:
    source = _read(ADAPTER)
    map_capture = _section(
        source,
        "public BattleMapCapture MapSnapshot()",
        "private List<MapEntityCapture> CaptureMapEntities(",
    )
    for field in (
        "occupant_troop_ref",
        "map_entity_refs",
        "blocking_map_entity_refs",
        "interaction_map_entity_refs",
    ):
        assert field in map_capture
    entities = _section(
        source,
        "private List<MapEntityCapture> CaptureMapEntities(",
        "private static object FindComponentData(",
    )
    assert "map_entity_ref = mapEntityRef" in entities
    assert "owner_team_ref = ownerTeamRef" in entities
    ordering = _section(
        source,
        "private static string[] PointEntityReferences(",
        "private enum MapEntityCategoryExposure",
    )
    assert ".OrderBy(entity => entity.PrivateOrderOrdinal)" in ordering
    assert ".OrderBy(entity => entity.Reference)" not in ordering


def test_static_catalogs_are_canonical_definition_only_v1_values() -> None:
    source = _read(ADAPTER)
    endpoints = _section(
        source, "private object SpellCatalog(", "private object ObserveRaw("
    )
    assert 'schema = "soc-spell-catalog/1"' in endpoints
    assert 'schema = "soc-troop-ability-catalog/1"' in endpoints
    assert "catalog_id = catalog.CatalogId" in endpoints
    assert "control" not in endpoints
    assert "decision_token" not in endpoints

    spell_catalog = _section(
        source,
        "public SpellSemanticsCapture SpellCatalogSnapshot()",
        "private static bool CanAffordSpellFromWallet(",
    )
    assert 'GetMember(definition, "Tiers")' in spell_catalog
    assert 'Invoke(definition, "GetHighestAvailableTier"' not in spell_catalog
    assert ".OrderBy(pair => pair.Key)" in spell_catalog
    assert "FairCanonicalJson(JToken.FromObject(capture.Entries))" in spell_catalog
    for forbidden in ("commander_ref", "current_tier", "affordable"):
        assert forbidden not in spell_catalog

    commander = _section(
        source,
        "public List<object> CommanderSnapshot()",
        "public SpellSemanticsCapture SpellCatalogSnapshot()",
    )
    for field in ("commander_ref", "team_ref", "commander_definition"):
        assert f"{field} =" in commander
    assert "spells = dynamicSpells" in commander
    assert "current_tier = currentTier.Value" in commander
    assert "affordable =" in commander
    spellbook = _section(
        source,
        "private List<CommanderSpellStaticCapture> CommanderSpellbookStatic(",
        "private string SpellName(",
    )
    assert 'Enumerate(TryInvoke(Spell, "GetAll"))' in spellbook
    assert "foreach (var definition in definitions)" in spellbook
    assert "SpellbookQuickbar" in spellbook
    assert ".OrderBy(" not in spellbook

    ability = _section(
        source,
        "private TroopAbilityStaticCapture EnsureTroopAbilityDefinition(",
        "private static bool IsSupportedTroopAbilityCategory(",
    )
    assert "blueprint_id = entityId.Value" in ability
    assert "blueprint = entityName" in ability
    assert "map_entity_id" not in ability
    assert "map_entity = entityName" not in ability


def test_execution_failure_is_generic_distinct_and_has_no_private_inner_detail() -> (
    None
):
    source = _read(REGISTRY)
    execution_error = _section(
        source,
        "internal sealed class DecisionLeaseExecutionFailedException",
        "internal interface ISanitizedDecisionTerminalPayloadOwner",
    )
    assert '"Decision lease execution failed."' in execution_error
    assert "InnerException" not in execution_error
    consume = _section(
        source,
        "internal ISanitizedDecisionTerminalPayloadOwner ConsumeOrReplay(",
        "internal ISanitizedDecisionTerminalPayloadOwner\n            ReplayConsumedTerminalResult",
    )
    assert "terminal.State = DecisionLeaseTerminalState.Failed;" in consume
    assert "throw new DecisionLeaseExecutionFailedException();" in consume
    assert "private failure" not in source
