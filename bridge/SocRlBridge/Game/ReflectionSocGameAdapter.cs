using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.ExceptionServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using Newtonsoft.Json.Linq;
using UnityEngine;

namespace SocRlBridge.Game
{
    /// <summary>
    /// Soft-binds to Songs of Conquest internals discovered in the managed assemblies.
    ///
    /// v0.4.2 exposes a semantic action surface:
    /// - move/attack/wait/end-turn through SoC's own validators
    /// - troop abilities by exhaustive no-target/tile-target validation
    /// - spells through a factorized targeting contract instead of enumerating Cartesian products
    ///
    /// Concrete actions are authoritative game-validated actions. Targeted spells are represented
    /// as top-level spell choices plus a race-safe battle.spell_target_options RPC. The final
    /// complete target list is still validated by SoC's CanCastSpell path before execution.
    /// </summary>
    internal sealed partial class ReflectionSocGameAdapter : IGameAdapter
    {
        private const string BattleManagerTypeName = "SongsOfConquest.Common.Battle.IBattleManager";
        private const string GameTypeName = "Lavapotion.Networking.IGame";
        private const string ProjectContextTypeName = "Zenject.ProjectContext";
        private const string SceneContextTypeName = "Zenject.SceneContext";
        private const string CapabilitySchema = "soc-capabilities/4";
        private const string ReflectionNoBattleCapabilityProfile =
            "reflection_no_battle";
        private const string ReflectionLiveCapabilityProfile = "reflection_live";
        private const string EngineStateHandleSchema = "soc-engine-state-handle/1";
        private const string EngineStateRestoreSchema = "soc-engine-state-restore/1";
        private const string EngineStateReleaseSchema = "soc-engine-state-release/1";
        private const string EngineStateHashSchema = "soc-engine-state-hash/2";
        private const string EngineStateForkSchema = "soc-engine-state-fork/1";
        private const string EngineStateStepSchema = "soc-engine-state-step/1";
        private const string SimulationMetricsSchema = "soc-sim-metrics/1";
        private const string LegacySimulationBranchStepSchema = "soc-sim-branch-step/1";
        private const string FixtureDescriptorSchema = "soc-battle-fixture/1";
        private const string FixtureProbeSchema = "soc-battle-fixture-probe/1";
        private const string FixtureExecutionSchema = "soc-battle-fixture-execution/1";
        private const string ExactReplayTransitionSchema = "soc-exact-replay-transition/1";
        private const string ControllerObservationSchema = "soc-battle/1";
        private const string RawObservationSchema = "soc-battle-raw/2";
        private const string ActionWireSchema = "soc-actions/1";
        private const string SpellTargetWireSchema = "soc-spell-targets/1";
        private const string SanitizedTransitionSchema = "soc-sanitized-transition-outcome/3";
        private const string OpaqueBattleIdentitySchema =
            "soc-opaque-battle-identity/1";
        private const string DecisionBindingSchema = "soc-decision-binding/1";
        private const string ControllerSessionSchema = "soc-controller-session/1";
        private const string AgentObservationSchema = "soc-agent-observation/2";
        private const string LegalActionSetSchema = "soc-agent-legal-actions/1";
        private const string SpellCatalogSchema = "soc-spell-catalog/1";
        private const string TroopAbilityCatalogSchema =
            "soc-troop-ability-catalog/1";
        private const string ActionIncompleteReasonSchema = "soc-action-incomplete-reasons/1";
        private const string StaleReasonSchema = "soc-stale-reasons/1";
        private const string FairStochasticBranchSchema = "soc-fair-stochastic-branch/1";
        private const string FixedHiddenRngExactReplay = "fixed_hidden_rng_exact_replay";
        private static readonly HashSet<string> SafeActionIncompleteReasons =
            new HashSet<string>(StringComparer.Ordinal)
            {
                "active_actor_unavailable",
                "spell_commander_unavailable",
                "spell_definitions_unavailable",
                "spell_identity_unavailable",
                "spell_metadata_unavailable",
                "spell_target_count_invalid",
                "spell_target_search_exhausted",
                "spell_validation_unavailable",
                "troop_ability_identity_unavailable",
                "troop_ability_metadata_unavailable",
                "troop_ability_validation_unavailable"
            };
        private static readonly HashSet<string> SafeStepStaleReasons =
            new HashSet<string>(StringComparer.Ordinal)
            {
                "battle_terminal",
                "decision_point_stale"
            };
        private static readonly HashSet<string> SafeSpellStaleReasons =
            new HashSet<string>(StringComparer.Ordinal)
            {
                "battle_terminal",
                "decision_point_stale"
            };

        // Reflection metadata itself is immutable for the lifetime of a loaded game
        // assembly. Cache lookup results, but never reflected battle values. This keeps
        // all observation fields live while avoiding repeated Type.GetProperty/GetField/
        // GetMethods scans on the per-step hot path.
        private readonly struct ReflectionMemberKey : IEquatable<ReflectionMemberKey>
        {
            public readonly Type Type;
            public readonly string Name;
            public readonly bool IsStatic;

            public ReflectionMemberKey(Type type, string name, bool isStatic)
            {
                Type = type;
                Name = name;
                IsStatic = isStatic;
            }

            public bool Equals(ReflectionMemberKey other)
            {
                return Type == other.Type && IsStatic == other.IsStatic &&
                       string.Equals(Name, other.Name, StringComparison.Ordinal);
            }

            public override bool Equals(object obj)
            {
                return obj is ReflectionMemberKey other && Equals(other);
            }

            public override int GetHashCode()
            {
                unchecked
                {
                    var hash = Type == null ? 0 : Type.GetHashCode();
                    hash = (hash * 397) ^ (Name == null ? 0 : StringComparer.Ordinal.GetHashCode(Name));
                    hash = (hash * 397) ^ IsStatic.GetHashCode();
                    return hash;
                }
            }
        }

        private readonly struct ReflectionMethodKey : IEquatable<ReflectionMethodKey>
        {
            public readonly Type Type;
            public readonly string Name;
            public readonly int ParameterCount;

            public ReflectionMethodKey(Type type, string name, int parameterCount)
            {
                Type = type;
                Name = name;
                ParameterCount = parameterCount;
            }

            public bool Equals(ReflectionMethodKey other)
            {
                return Type == other.Type && ParameterCount == other.ParameterCount &&
                       string.Equals(Name, other.Name, StringComparison.Ordinal);
            }

            public override bool Equals(object obj)
            {
                return obj is ReflectionMethodKey other && Equals(other);
            }

            public override int GetHashCode()
            {
                unchecked
                {
                    var hash = Type == null ? 0 : Type.GetHashCode();
                    hash = (hash * 397) ^ (Name == null ? 0 : StringComparer.Ordinal.GetHashCode(Name));
                    hash = (hash * 397) ^ ParameterCount;
                    return hash;
                }
            }
        }

        private static readonly object ReflectionMetadataCacheLock = new object();
        private static readonly Dictionary<ReflectionMemberKey, MemberInfo> ReflectionMemberCache =
            new Dictionary<ReflectionMemberKey, MemberInfo>();
        private static readonly Dictionary<ReflectionMethodKey, MethodInfo[]> ReflectionMethodCache =
            new Dictionary<ReflectionMethodKey, MethodInfo[]>();
        private static readonly Dictionary<Type, Array> ReflectionEnumValuesCache =
            new Dictionary<Type, Array>();

        private readonly Dictionary<string, SnapshotRecord> _snapshots = new Dictionary<string, SnapshotRecord>();
        private readonly Dictionary<string, IsolatedSimulationRecord> _simulations =
            new Dictionary<string, IsolatedSimulationRecord>();
        private const int MaxSimulationBatchBranches = 32;
        private const string SdkSimulationIdPrefix = "socrl-client-sim-";
        private const string SdkEngineStateIdPrefix = "socrl-client-state-";
        private const string SdkSnapshotIdPrefix = "socrl-client-snapshot-";
        private const string SdkSimulationCreationTokenPrefix = "socrl-client-claim-";
        private const string BridgeGeneratedSimulationIdPrefix = "socrl-sim-";
        private const string ReservedSdkIdPrefix = "socrl-client-";
        private const int SdkIdentifierHexLength = 32;
        private const int SdkSimulationCreationTokenHexLength = 64;
        private const int SdkSimulationTombstoneCapacity = 4096;
        private const int SdkEngineStateTombstoneCapacity = 8192;
        private const int SdkSnapshotTombstoneCapacity = 4096;
        private readonly BoundedOwnerTombstoneCache _sdkSimulationTombstones =
            new BoundedOwnerTombstoneCache(SdkSimulationTombstoneCapacity);
        private readonly BoundedOwnerTombstoneCache _sdkEngineStateTombstones =
            new BoundedOwnerTombstoneCache(SdkEngineStateTombstoneCapacity);
        private readonly BoundedOwnerTombstoneCache _sdkSnapshotTombstones =
            new BoundedOwnerTombstoneCache(SdkSnapshotTombstoneCapacity);

        // Arbitrary raw-RPC simulation identifiers cannot rely on the SDK's 128-bit
        // CSPRNG non-reuse guarantee. Keep those in a separate process-lifetime ABA
        // budget. Normal SDK training never consumes this set or its 65k limit.
        private const int MaxCustomSimulationIdTombstones = 65536;
        private readonly HashSet<string> _issuedCustomSimulationIds =
            new HashSet<string>(StringComparer.Ordinal);
        private object _faultedSimulationBattleManager;
        private string _simulationBackendFault;

        private sealed class BacteriaRuntimeSnapshot
        {
            public int HighestChildId;
            public List<object> ModifierSets = new List<object>();
            public Dictionary<int, BacteriaInstanceRuntimeSnapshot> Instances =
                new Dictionary<int, BacteriaInstanceRuntimeSnapshot>();
            public string ImmutableFingerprint;
        }

        private sealed class BacteriaInstanceRuntimeSnapshot
        {
            public string RuntimeTypeName;
            public Dictionary<string, object> ScalarFields = new Dictionary<string, object>();
            public Dictionary<string, object[]> ModifierLists = new Dictionary<string, object[]>();
            public object DurationType;
            public int DurationValue;
            public bool DurationHasExpired;
            public bool DurationIsDirty;
        }

        private sealed class BacteriaSettleProbe
        {
            public bool Pending;
            public bool ChangeSetDirty;
            public bool FlaggedToRebuild;
            public int PendingDestroyCount;
            public BacteriaRuntimeSnapshot Snapshot;

            public string Diagnostic => Pending
                ? "pending:dirty=" + ChangeSetDirty +
                  ",rebuild=" + FlaggedToRebuild +
                  ",destroy=" + PendingDestroyCount
                : Snapshot?.ImmutableFingerprint;
        }

        private sealed class FixtureDescriptorRuntime
        {
            public JObject Descriptor;
            public string Digest;
            public string FixtureId;
            public JObject Runtime;
            public JObject Map;
            public JObject Execution;
            public JObject Setup;
            public JObject Mode;
            public JObject[] Teams;
            public int BattleRandomSeed;
            public int UnityRandomSeed;
            public Vector2Int BattleLocation;
        }

        private sealed class FixtureResolvedMap
        {
            public object Map;
            public string Source;
            public string LevelType;
            public string RelativePath;
            public string RawContentSha256;
            public int AttackerSpawnpoints;
            public int DefenderSpawnpoints;

            public object Receipt => new
            {
                source = Source,
                level_type = LevelType,
                relative_path = RelativePath,
                raw_content_sha256 = RawContentSha256,
                digest_domain = "raw_source_payload_before_compatibility",
                attacker_spawnpoints = AttackerSpawnpoints,
                defender_spawnpoints = DefenderSpawnpoints
            };
        }

        private sealed class FixtureResolvedTeam
        {
            public string Side;
            public string Name;
            public int FactionIndex;
            public string CommanderName;
            public int[] SpawnpointIds;
            public int[] TroopFactionIndices;
            public int[] TroopUnitIndices;
            public int[] TroopSizes;
            public string[] TroopUpgradeTypes;
            public object ArmyReference;
            public bool ArmyValid;

            public object ProbeReceipt => new
            {
                side = Side,
                name = Name,
                faction_index = FactionIndex,
                commander_name = CommanderName,
                troop_count = SpawnpointIds?.Length ?? 0,
                troop_faction_indices = TroopFactionIndices ?? Array.Empty<int>(),
                spawnpoint_ids = SpawnpointIds ?? Array.Empty<int>(),
                army_valid = ArmyValid
            };
        }

        private sealed class FixtureProbeEvidence
        {
            public FixtureDescriptorRuntime Descriptor;
            public readonly Dictionary<string, bool> Checks = new Dictionary<string, bool>
            {
                ["runtime_identity"] = false,
                ["content_profile"] = false,
                ["server_battle_manager_anchor"] = false,
                ["map_source"] = false,
                ["map_digest"] = false,
                ["definitions"] = false,
                ["armies"] = false,
                ["spawnpoints"] = false,
                ["debug_cheats"] = false,
                ["isolated_capacity"] = false
            };
            public readonly List<string> Reasons = new List<string>();
            public FixtureResolvedMap ResolvedMap;
            public FixtureResolvedTeam[] ResolvedTeams = Array.Empty<FixtureResolvedTeam>();
            public string ActualContentProfile = "unavailable";
            public object BattleManager;
            public BattleFacadeHandle LiveSource;
            public object ClientSettings;
            public object ServerContext;
            public object FactionLookup;
            public object CommanderLookup;
            public object AdventureStateFactory;
            public object BacteriaLookup;
            public object CommandProcessor;
            public object AddonManager;
            public object ObjectSerializer;
            public object MapEntityManifestRetriever;

            public bool Compatible => Checks.Values.All(value => value) && Reasons.Count == 0;

            public object RuntimeReceipt => new
            {
                game_version = Application.version,
                unity_version = Application.unityVersion,
                runtime_platform = Application.platform.ToString(),
                content_profile = ActualContentProfile
            };

            public object BackendReceipt => new
            {
                bridge_name = "SocRlBridge",
                bridge_version = SocRlBridge.BridgeMetadata.Version,
                adapter = "reflection-v" + SocRlBridge.BridgeMetadata.Version,
                simulation_backend = "claimed-server-battle-container"
            };

            public object Response => new
            {
                schema = FixtureProbeSchema,
                fixture_id = Descriptor.FixtureId,
                fixture_descriptor_sha256 = Descriptor.Digest,
                compatible = Compatible,
                status = Compatible
                    ? "implementation_available_runtime_qualification_required"
                    : "unavailable",
                reasons = Reasons.ToArray(),
                runtime = RuntimeReceipt,
                backend = BackendReceipt,
                checks = new
                {
                    runtime_identity = Checks["runtime_identity"],
                    content_profile = Checks["content_profile"],
                    server_battle_manager_anchor = Checks["server_battle_manager_anchor"],
                    map_source = Checks["map_source"],
                    map_digest = Checks["map_digest"],
                    definitions = Checks["definitions"],
                    armies = Checks["armies"],
                    spawnpoints = Checks["spawnpoints"],
                    debug_cheats = Checks["debug_cheats"],
                    isolated_capacity = Checks["isolated_capacity"]
                },
                map = ResolvedMap?.Receipt,
                teams = ResolvedTeams.Select(team => team.ProbeReceipt).ToArray(),
                qualification_required = true
            };
        }

        private sealed class FixtureAppliedRuntime
        {
            public int[] TeamIds;
            public string[] TeamNames;
            public int[] TeamFactions;
            public string[] CommanderNames;
            public int[][] TroopFactionIndices;
            public int[][] FormationSpawnpoints;
        }

        private sealed class FixtureRuntimeException : Exception
        {
            public readonly string Reason;

            public FixtureRuntimeException(string reason, string message, Exception inner = null)
                : base(message, inner)
            {
                Reason = reason;
            }
        }

        private sealed class BattleStartUnitsSnapshot
        {
            public bool Complete;
            public Dictionary<int, int> UnitsByTroopId = new Dictionary<int, int>();
            public Dictionary<int, int> TeamByTroopId = new Dictionary<int, int>();
        }

        private sealed partial class SnapshotRecord
        {
            public ResourceHandleDomain HandleDomain;
            public string OwnerKey;
            // Security provenance is controller-private metadata. It is deliberately
            // not serialized to policy data, but it must follow every owned state
            // clone so a fixed-seed qualification fixture can never be laundered
            // into a productive fair-stochastic root.
            public SimulationRootProvenance RootProvenance;
            public string BattleIdentifier;
            public string SimulationId;
            public object OwningServerBattleManager;
            public string StateHash;
            public string EngineStateHash;
            public string Serialized;
            public UnityEngine.Random.State UnityRandomState;
            public BacteriaRuntimeSnapshot SimulationBacteriaRuntime;
        }

        private enum SimulationRootProvenance
        {
            // The default must fail closed. Never infer "real game" from absence of
            // a fixture flag: that made newly added copy paths security-sensitive.
            Unknown = 0,
            LiveBattle = 1,
            QualificationFixture = 2
        }

        private sealed class IsolatedSimulationRecord
        {
            public string SimulationId;
            public string CreationToken;
            public string SourceBattleIdentifier;
            public string SourceStateHash;
            public object OwningServerBattleManager;
            public object ServerCommandDispatchQueue;
            public BattleFacadeHandle Battle;
            public UnityEngine.Random.State UnityRandomState;
            public DateTime CreatedUtc;
            public string LifecycleState;
            public string OwnershipState;
            public string LastLifecycleError;
            public bool BattlefieldClaimed;
            public bool ClaimAttempted;
            public bool ClaimReturnedAndOwnershipConfirmed;
            public bool TopologyMutationStarted;
            public bool TopologyWasNormalized;
            public bool UnclaimAttempted;
            public bool CleanReleaseProven;
            public bool NoTouch;
            public bool Ready;
            public object SimulationContext;
            public object ParentServerContext;
            public bool ContextDetachedFromParentTicks;
            public object SimulationTickableManager;
            public bool ContextRemovedFromTickableManager;
            public bool ContextRemovedFromLateTickableManager;
            public bool Faulted;
            public string FaultReason;
            public long SuppressedClientDispatchMessages;
            public int LastSuppressedClientDispatchMessages;
            public string LastStepImmediateSerialized;
            public string LastStepImmediateStateHash;
            public DateTime LastStepUtc;
            public string LastCommittedSerialized;
            public string LastCommittedStateHash;
            public DateTime LastCommittedUtc;
            public string LastCommittedOperation;
            // Deterministic qualification fixtures are useful evidence but are
            // not real-game roots for production fair-stochastic authorization.
            // Unknown is intentionally fail-closed.
            public SimulationRootProvenance RootProvenance;
        }

        private sealed class ActiveSimulationIsolationCheckpoint
        {
            public IsolatedSimulationRecord Record;
            public SnapshotRecord State;
            public UnityEngine.Random.State RandomState;
        }

        private sealed class ObservationCapture
        {
            public object Observation;
            public string Serialized;
            public string StateHash;
            public bool Terminal;
            public int? WinnerTeamId;
            public int? LoserTeamId;
            public bool Draw;
            public int MaterializationPasses;
            public bool StateChangedDuringMaterialization;
            public string[] StateHashes;
            public ObservationTiming Timing;

            public double RewardForTeam(int teamId)
            {
                if (!Terminal || Draw) return 0.0;
                if (WinnerTeamId == teamId) return 1.0;
                if (LoserTeamId == teamId) return -1.0;
                throw new InvalidOperationException(
                    "Terminal non-draw result does not identify the acting team as winner or loser.");
            }
        }

        private sealed class BattleResultCapture
        {
            public bool Terminal;
            public int? WinnerTeamId;
            public int? LoserTeamId;
            public bool Draw;
            public bool CasualtiesComplete;
            public object Payload;
        }

        private sealed class ObservationTiming
        {
            public double InitialSerializeMs;
            public double InitialHashMs;
            public double TotalMs;
            public double ObservationJsonSerializeMs;
            public int ObservationJsonChars;
            public readonly List<ObservationPassTiming> Passes = new List<ObservationPassTiming>();
        }

        private sealed class ObservationPassTiming
        {
            public int Pass;
            public double IdentityAndBattleMs;
            public double MapMs;
            public double TurnMs;
            public double TeamsMs;
            public double TroopsMs;
            public double CommandersMs;
            public double SpellCatalogMs;
            public double InitiativeMs;
            public double ResultMs;
            public double FinalSerializeMs;
            public double FinalHashMs;
            public double AssembleObservationMs;
            public double TotalMs;
            public bool StateChanged;
            public string StateHashBefore;
            public string StateHashAfter;
        }

        private sealed class SimulationSettlePassTiming
        {
            public int Pass;
            public double PumpMs;
            public double SerializeMs;
            public double HashMs;
            public bool Pumped;
            public bool StateChanged;
            public string StateHash;
            public string EngineStateHash;
            public string UnityRngFingerprint;
            public string RuntimeFingerprint;
        }

        private sealed class SimulationStepTiming
        {
            public double ResolveActorMs;
            public double BeforeSerializeMs;
            public double BeforeHashMs;
            public double ExpectedValidationMs;
            public double LegalityMs;
            public double ExecuteActionMs;
            public double SettleInitialSerializeMs;
            public double SettleInitialHashMs;
            public double SettleMs;
            public int SettlingPasses;
            public double TerminalRewardMs;
            public double ObservationMs;
            public double CoreTotalMs;
            public double NetworkBaselineMs;
            public double NetworkCallbackMs;
            public double NetworkCleanupMs;
            public double WrappedTotalMs;
            public double ResultJsonSerializeMs;
            public int ResultJsonChars;
            public readonly List<SimulationSettlePassTiming> SettlePasses =
                new List<SimulationSettlePassTiming>();
        }

        private object _game;
        private object _serverBattleManager;
        private object _clientBattleManager;
        private object _cachedLiveServerFacade;
        private object _cachedLiveBattleManager;
        private string _cachedLiveBattleIdentifier;
        private BattleFacadeHandle _cachedLiveBattle;
        private Type _battleManagerType;
        private string _lastBindingError;

        public object Capabilities()
        {
            var binding = TryGetBattle(out var battle, out var error);
            if (!binding)
            {
                return new
                {
                    schema = CapabilitySchema,
                    adapter_profile = ReflectionNoBattleCapabilityProfile,
                    opaque_battle_identity_schema = OpaqueBattleIdentitySchema,
                    decision_binding_schema = DecisionBindingSchema,
                    controller_session_schema = ControllerSessionSchema,
                    spell_catalog_schema = SpellCatalogSchema,
                    troop_ability_catalog_schema = TroopAbilityCatalogSchema,
                    opaque_identity_registry_implemented = true,
                    decision_lease_registry_implemented = true,
                    decision_binding_required_for_policy_actions = true,
                    opaque_dynamic_identity_only = true,
                    policy_facade_engine_controller_separated = true,
                    decision_binding_policy_exposed = false,
                    controller_session_policy_exposed = false,
                    exact_replay_policy_exposed = false,
                    game_bound = false,
                    live_battle = false,
                    battle_reset = false,
                    battle_status = false,
                    battle_observe = false,
                    battle_observe_raw = false,
                    battle_observation_profile = false,
                    battle_spell_catalog = false,
                    battle_troop_ability_catalog = false,
                    battle_content_probe = true,
                    battle_content_list = true,
                    battle_content_describe = true,
                    battle_content_status = "runtime_probe_required_fail_closed",
                    battle_content_probe_request_schema = ContentProbeRequestSchema,
                    battle_content_probe_schema = ContentProbeSchema,
                    battle_content_list_request_schema = ContentListRequestSchema,
                    battle_content_list_schema = ContentListSchema,
                    battle_content_describe_request_schema = ContentDescribeRequestSchema,
                    battle_content_describe_schema = ContentDescribeSchema,
                    battle_content_controller_only = true,
                    battle_content_policy_exposed = false,
                    battle_action_set = false,
                    battle_spell_target_options = false,
                    battle_resolve_spell_choice = false,
                    battle_legal_actions = false,
                    battle_step = false,
                    battle_state_restore = false,
                    battle_state_release = false,
                    atomic_branch_step = false,
                    branch_determinism_test = false,
                    rng_state_restore = false,
                    bacteria_runtime_rebuild_on_restore = false,
                    branch_state_diff_diagnostics = false,
                    attached_branching_safe = false,
                    isolated_simulation_probe = true,
                    isolated_simulation = false,
                    isolated_simulation_available = false,
                    isolated_simulation_status = "game_not_bound",
                    isolated_simulation_client_dispatch_suppression = false,
                    isolated_simulation_drift_diagnostics = false,
                    battle_sim_create = false,
                    battle_sim_destroy = false,
                    battle_sim_step = false,
                    battle_sim_step_profile = false,
                    battle_sim_observation_profile = false,
                    battle_sim_spell_catalog = false,
                    battle_sim_troop_ability_catalog = false,
                    battle_sim_branch_step = false,
                    battle_sim_batch_branch_step = false,
                    battle_sim_batch_branch_step_max = 0,
                    battle_sim_metrics = false,
                    battle_sim_metrics_schema = SimulationMetricsSchema,
                    simulation_qualification = false,
                    search_ready = false,
                    deterministic_replay = false,
                    engine_state_access = "bridge_internal_only",
                    engine_state_policy_exposed = false,
                    engine_state_schema = EngineStateHandleSchema,
                    engine_state_hash_schema = EngineStateHashSchema,
                    engine_state_status = "game_not_bound",
                    battle_sim_snapshot = false,
                    battle_sim_restore_state = false,
                    battle_sim_clone_state = false,
                    battle_sim_fork = false,
                    battle_sim_fork_status = "game_not_bound",
                    battle_sim_fork_schema = EngineStateForkSchema,
                    battle_fixture_probe = true,
                    battle_fixture_create = true,
                    battle_fixture_status = "no_server_battle_manager_anchor",
                    battle_fixture_probe_schema = FixtureProbeSchema,
                    battle_fixture_execution_schema = FixtureExecutionSchema,
                    battle_sim_release_engine_state = false,
                    battle_sim_engine_state_hash = false,
                    battle_sim_engine_state_step = false,
                    battle_sim_engine_state_step_schema = EngineStateStepSchema,
                    exact_replay_transition_schema = ExactReplayTransitionSchema,
                    sanitized_transition_schema = SanitizedTransitionSchema,
                    agent_observation_schema = AgentObservationSchema,
                    agent_observation_hidden_rng = false,
                    legal_action_set_schema = LegalActionSetSchema,
                    action_set_wire_schema = ActionWireSchema,
                    action_incomplete_reason_schema = ActionIncompleteReasonSchema,
                    stale_reason_schema = StaleReasonSchema,
                    legal_action_set_authority = "soc_runtime_validators",
                    exact_replay_rng_mode = "fixed_hidden_rng_exact_replay",
                    stochastic_branch_sampling = false,
                    chance_outcome_model = false,
                    fair_stochastic_branch_schema = FairStochasticBranchSchema,
                    fair_stochastic_branch_commit_request_schema = FairBranchCommitRequestSchema,
                    fair_stochastic_branch_commit_schema = FairBranchCommitSchema,
                    battle_sim_fair_stochastic_branch = false,
                    battle_sim_fair_stochastic_branch_implemented = true,
                    battle_sim_fair_stochastic_branch_commit_implemented = true,
                    battle_sim_fair_stochastic_branch_rollback_implemented = true,
                    fair_stochastic_branch_status = "operator_authorized_exact_runtime_session_required",
                    fair_stochastic_runtime_preflight_request_schema = FairRuntimePreflightRequestSchema,
                    fair_stochastic_runtime_preflight_schema = FairRuntimePreflightSchema,
                    battle_sim_fair_stochastic_runtime_preflight = false,
                    battle_sim_fair_stochastic_runtime_preflight_implemented = true,
                    fair_stochastic_runtime_preflight_status = "per_simulation_structural_preflight_required",
                    fair_stochastic_session_open_request_schema = FairSessionOpenRequestSchema,
                    fair_stochastic_session_open_schema = FairSessionOpenSchema,
                    battle_sim_fair_stochastic_session_open = false,
                    battle_sim_fair_stochastic_session_open_implemented = true,
                    battle_sim_fair_stochastic_session_release_implemented = true,
                    fair_stochastic_session_open_status = "structural_battle_rng_control_then_external_registry_and_operator_allowlist_required",
                    fair_stochastic_continuation_schema = FairContinuationSchema,
                    fair_stochastic_continuation_reference_request_schema = FairContinuationReferenceRequestSchema,
                    battle_sim_fair_stochastic_continuations = false,
                    battle_sim_fair_stochastic_continuations_implemented = true,
                    battle_sim_fair_stochastic_metrics_implemented = true,
                    battle_sim_fair_stochastic_runtime_cache_metrics_implemented = true,
                    fair_stochastic_lifecycle_metrics_schema = FairLifecycleMetricsSchema,
                    fair_stochastic_agent_observation_schema = AgentObservationSchema,
                    fair_stochastic_legal_action_schema = LegalActionSetSchema,
                    fair_stochastic_qualification_frame_begin_request_schema = FairFrameQualificationBeginRequestSchema,
                    fair_stochastic_qualification_frame_begin_response_schema = FairFrameQualificationBeginSchema,
                    fair_stochastic_qualification_frame_check_request_schema = FairFrameQualificationCheckRequestSchema,
                    fair_stochastic_qualification_frame_check_response_schema = FairFrameQualificationCheckSchema,
                    fair_stochastic_qualification_frame_finalize_request_schema = FairFrameQualificationFinalizeRequestSchema,
                    fair_stochastic_qualification_frame_finalize_response_schema = FairFrameQualificationFinalizeSchema,
                    fair_stochastic_qualification_frame_abort_request_schema = FairFrameQualificationAbortRequestSchema,
                    fair_stochastic_qualification_frame_abort_response_schema = FairFrameQualificationAbortSchema,
                    battle_sim_fair_stochastic_qualification_frame_begin_implemented = true,
                    battle_sim_fair_stochastic_qualification_frame_check_implemented = true,
                    battle_sim_fair_stochastic_qualification_frame_finalize_implemented = true,
                    battle_sim_fair_stochastic_qualification_frame_abort_implemented = true,
                    fair_stochastic_qualification_run_request_schema = FairQualificationRunRequestSchema,
                    fair_stochastic_qualification_core_report_schema = "soc-fair-stochastic-qualification-core-report/4",
                    battle_sim_fair_stochastic_qualification_run = false,
                    battle_sim_fair_stochastic_qualification_run_implemented = true,
                    fair_stochastic_qualification_run_status = "game_not_bound",
                    fair_stochastic_probe_request_schema = FairProbeRequestSchema,
                    fair_stochastic_probe_schema = FairProbeResponseSchema,
                    battle_sim_fair_stochastic_probe = false,
                    battle_sim_fair_stochastic_probe_implemented = true,
                    fair_stochastic_probe_qualified = false,
                    competitive_search_ready = false,
                    competitive_search_status = "structural_battle_rng_control_and_external_qualification_required",
                    live_restore_renderer_safe = false,
                    observation_schema = ControllerObservationSchema,
                    raw_observation_schema = RawObservationSchema,
                    action_schema = ActionWireSchema,
                    action_surface_complete = false,
                    spell_action_encoding = "factorized",
                    supported_action_types = Array.Empty<string>(),
                    adapter = "reflection-v" + SocRlBridge.BridgeMetadata.Version,
                    binding_error = error ?? _lastBindingError
                };
            }

            return new
            {
                schema = CapabilitySchema,
                adapter_profile = ReflectionLiveCapabilityProfile,
                opaque_battle_identity_schema = OpaqueBattleIdentitySchema,
                decision_binding_schema = DecisionBindingSchema,
                controller_session_schema = ControllerSessionSchema,
                spell_catalog_schema = SpellCatalogSchema,
                troop_ability_catalog_schema = TroopAbilityCatalogSchema,
                opaque_identity_registry_implemented = true,
                decision_lease_registry_implemented = true,
                decision_binding_required_for_policy_actions = true,
                opaque_dynamic_identity_only = true,
                policy_facade_engine_controller_separated = true,
                decision_binding_policy_exposed = false,
                controller_session_policy_exposed = false,
                exact_replay_policy_exposed = false,
                game_bound = true,
                live_battle = true,
                battle_reset = false,
                battle_status = true,
                battle_observe = true,
                battle_observe_raw = true,
                battle_observation_profile = true,
                battle_spell_catalog = true,
                battle_troop_ability_catalog = true,
                battle_content_probe = true,
                battle_content_list = true,
                battle_content_describe = true,
                battle_content_status = "implementation_available_runtime_probe_required",
                battle_content_probe_request_schema = ContentProbeRequestSchema,
                battle_content_probe_schema = ContentProbeSchema,
                battle_content_list_request_schema = ContentListRequestSchema,
                battle_content_list_schema = ContentListSchema,
                battle_content_describe_request_schema = ContentDescribeRequestSchema,
                battle_content_describe_schema = ContentDescribeSchema,
                battle_content_controller_only = true,
                battle_content_policy_exposed = false,
                battle_action_set = true,
                battle_spell_target_options = true,
                battle_resolve_spell_choice = false,
                battle_legal_actions = false,
                battle_step = true,
                battle_state_restore = true,
                battle_state_release = true,
                atomic_branch_step = true,
                branch_determinism_test = true,
                rng_state_restore = true,
                deterministic_replay = false,
                deterministic_replay_status = "isolated_backend_runtime_qualification_required",
                engine_state_access = "bridge_internal_only",
                engine_state_policy_exposed = false,
                engine_state_schema = EngineStateHandleSchema,
                engine_state_hash_schema = EngineStateHashSchema,
                engine_state_status = "implementation_available_runtime_qualification_required",
                battle_sim_snapshot = true,
                battle_sim_restore_state = true,
                battle_sim_clone_state = true,
                battle_sim_fork = true,
                battle_sim_fork_status = "implementation_available_runtime_qualification_required",
                battle_sim_fork_schema = EngineStateForkSchema,
                battle_fixture_probe = true,
                battle_fixture_create = true,
                battle_fixture_status = "implementation_available_runtime_qualification_required",
                battle_fixture_probe_schema = FixtureProbeSchema,
                battle_fixture_execution_schema = FixtureExecutionSchema,
                battle_sim_release_engine_state = true,
                battle_sim_engine_state_hash = true,
                battle_sim_engine_state_step = true,
                battle_sim_engine_state_step_schema = EngineStateStepSchema,
                exact_replay_transition_schema = ExactReplayTransitionSchema,
                sanitized_transition_schema = SanitizedTransitionSchema,
                agent_observation_schema = AgentObservationSchema,
                agent_observation_hidden_rng = false,
                legal_action_set_schema = LegalActionSetSchema,
                action_set_wire_schema = ActionWireSchema,
                action_incomplete_reason_schema = ActionIncompleteReasonSchema,
                stale_reason_schema = StaleReasonSchema,
                legal_action_set_authority = "soc_runtime_validators",
                exact_replay_rng_mode = "fixed_hidden_rng_exact_replay",
                stochastic_branch_sampling = false,
                chance_outcome_model = false,
                fair_stochastic_branch_schema = FairStochasticBranchSchema,
                fair_stochastic_branch_commit_request_schema = FairBranchCommitRequestSchema,
                fair_stochastic_branch_commit_schema = FairBranchCommitSchema,
                battle_sim_fair_stochastic_branch = false,
                battle_sim_fair_stochastic_branch_implemented = true,
                battle_sim_fair_stochastic_branch_commit_implemented = true,
                battle_sim_fair_stochastic_branch_rollback_implemented = true,
                fair_stochastic_branch_status = "operator_authorized_exact_runtime_session_required",
                fair_stochastic_runtime_preflight_request_schema = FairRuntimePreflightRequestSchema,
                fair_stochastic_runtime_preflight_schema = FairRuntimePreflightSchema,
                battle_sim_fair_stochastic_runtime_preflight = false,
                battle_sim_fair_stochastic_runtime_preflight_implemented = true,
                fair_stochastic_runtime_preflight_status = "per_simulation_structural_preflight_required",
                fair_stochastic_session_open_request_schema = FairSessionOpenRequestSchema,
                fair_stochastic_session_open_schema = FairSessionOpenSchema,
                battle_sim_fair_stochastic_session_open = false,
                battle_sim_fair_stochastic_session_open_implemented = true,
                battle_sim_fair_stochastic_session_release_implemented = true,
                fair_stochastic_session_open_status = "structural_battle_rng_control_then_external_registry_and_operator_allowlist_required",
                fair_stochastic_continuation_schema = FairContinuationSchema,
                fair_stochastic_continuation_reference_request_schema = FairContinuationReferenceRequestSchema,
                battle_sim_fair_stochastic_continuations = false,
                battle_sim_fair_stochastic_continuations_implemented = true,
                battle_sim_fair_stochastic_metrics_implemented = true,
                battle_sim_fair_stochastic_runtime_cache_metrics_implemented = true,
                fair_stochastic_lifecycle_metrics_schema = FairLifecycleMetricsSchema,
                fair_stochastic_agent_observation_schema = AgentObservationSchema,
                fair_stochastic_legal_action_schema = LegalActionSetSchema,
                fair_stochastic_qualification_frame_begin_request_schema = FairFrameQualificationBeginRequestSchema,
                fair_stochastic_qualification_frame_begin_response_schema = FairFrameQualificationBeginSchema,
                fair_stochastic_qualification_frame_check_request_schema = FairFrameQualificationCheckRequestSchema,
                fair_stochastic_qualification_frame_check_response_schema = FairFrameQualificationCheckSchema,
                fair_stochastic_qualification_frame_finalize_request_schema = FairFrameQualificationFinalizeRequestSchema,
                fair_stochastic_qualification_frame_finalize_response_schema = FairFrameQualificationFinalizeSchema,
                fair_stochastic_qualification_frame_abort_request_schema = FairFrameQualificationAbortRequestSchema,
                fair_stochastic_qualification_frame_abort_response_schema = FairFrameQualificationAbortSchema,
                battle_sim_fair_stochastic_qualification_frame_begin_implemented = true,
                battle_sim_fair_stochastic_qualification_frame_check_implemented = true,
                battle_sim_fair_stochastic_qualification_frame_finalize_implemented = true,
                battle_sim_fair_stochastic_qualification_frame_abort_implemented = true,
                fair_stochastic_qualification_run_request_schema = FairQualificationRunRequestSchema,
                fair_stochastic_qualification_core_report_schema = "soc-fair-stochastic-qualification-core-report/4",
                battle_sim_fair_stochastic_qualification_run = false,
                battle_sim_fair_stochastic_qualification_run_implemented = true,
                fair_stochastic_qualification_run_status = "qualification_only_raw_measurements_implemented_runtime_evidence_required",
                fair_stochastic_probe_request_schema = FairProbeRequestSchema,
                fair_stochastic_probe_schema = FairProbeResponseSchema,
                battle_sim_fair_stochastic_probe = true,
                battle_sim_fair_stochastic_probe_implemented = true,
                fair_stochastic_probe_qualified = false,
                competitive_search_ready = false,
                competitive_search_status = "structural_battle_rng_control_and_external_qualification_required",
                attached_branch_presentation_suppression = "client-command-events+silent-client-resync",
                bacteria_runtime_rebuild_on_restore = true,
                branch_state_diff_diagnostics = true,
                attached_branching_safe = false,
                attached_branching_scope = "single-action diagnostic only; queued/reactive work can escape after the RPC",
                isolated_simulation_probe = true,
                isolated_simulation = true,
                isolated_simulation_available = CanClaimIsolatedSimulation(),
                isolated_simulation_status = "qualification_harness_available",
                battle_sim_create = true,
                battle_sim_destroy = true,
                battle_sim_step = true,
                battle_sim_step_profile = true,
                battle_sim_observation_profile = true,
                battle_sim_spell_catalog = true,
                battle_sim_troop_ability_catalog = true,
                battle_sim_branch_step = true,
                battle_sim_batch_branch_step = true,
                battle_sim_batch_branch_step_max = MaxSimulationBatchBranches,
                battle_sim_metrics = true,
                battle_sim_metrics_schema = SimulationMetricsSchema,
                simulation_qualification = true,
                simulation_qualification_command = "soc-rl sim-qualify",
                isolated_simulation_context_freezing = true,
                isolated_simulation_context_freezing_scope = "parent-subcontext+zenject-tickable-manager",
                isolated_simulation_step_settling = true,
                isolated_simulation_step_settling_scope =
                    "reactive-system-manager-tick+late-tick-until-complete-engine-state-stable",
                isolated_simulation_client_dispatch_suppression = true,
                isolated_simulation_client_dispatch_suppression_scope = "force-restore-both-server-dispatch-queues-to-pre-rpc-baseline",
                isolated_simulation_drift_diagnostics = true,
                search_ready = false,
                search_ready_status = "runtime_qualification_required",
                live_restore_renderer_safe = false,
                simulation_backend = "claimed-server-battle-container",
                observation_schema = ControllerObservationSchema,
                raw_observation_schema = RawObservationSchema,
                action_schema = ActionWireSchema,
                action_surface_complete = (bool?)null,
                action_surface_completeness = "reported_per_state_and_runtime-qualified",
                spell_action_encoding = "factorized",
                supported_action_types = new[] { "move", "attack", "wait", "end_turn", "cast_spell", "use_troop_ability" },
                adapter = "reflection-v" + SocRlBridge.BridgeMetadata.Version,
                battle_identifier = battle.BattleIdentifier
            };
        }

        public object HandleBattleRequest(string method, JObject parameters)
        {
            FairRequireFrameQualificationRpcAccess(method, parameters);
            switch (method)
            {
                case "battle.status":
                    return Status();
                case "battle.observe":
                    return Observe(parameters);
                case "battle.observe_raw":
                    return ObserveRaw();
                case "battle.observation_profile":
                    return ObservationProfile(RequireBattle(), parameters);
                case "battle.spell_catalog":
                    return SpellCatalog();
                case "battle.troop_ability_catalog":
                    return TroopAbilityCatalog();
                case "battle.content.probe":
                    return ContentProbe(parameters);
                case "battle.content.list":
                    return ContentList(parameters);
                case "battle.content.describe":
                    return ContentDescribe(parameters);
                case "battle.action_set":
                    return ActionSet(parameters);
                case "battle.spell_target_options":
                    return SpellTargetOptions(parameters);
                case "battle.save_state":
                    return SaveState(parameters);
                case "battle.load_state":
                    return LoadState(parameters);
                case "battle.release_state":
                    return ReleaseState(parameters);
                case "battle.step":
                    return Step(parameters);
                case "battle.branch_step":
                    return BranchStep(parameters);
                case "battle.sim_probe":
                    return SimulationProbe();
                case "battle.fixture.probe":
                    return FixtureProbe(parameters);
                case "battle.fixture.create":
                    return CreateFixture(parameters);
                case "battle.sim.create":
                    return CreateIsolatedSimulation(parameters);
                case "battle.sim.destroy":
                    return DestroyIsolatedSimulation(parameters);
                case "battle.sim.list":
                    return ListIsolatedSimulations();
                case "battle.sim.metrics":
                    return SimulationMetrics();
                case "battle.sim.status":
                    return SimulationStatus(parameters);
                case "battle.sim.observe":
                    return SimulationObserve(parameters);
                case "battle.sim.observe_raw":
                    return SimulationObserveRaw(parameters);
                case "battle.sim.observation_profile":
                    return SimulationObservationProfile(parameters);
                case "battle.sim.spell_catalog":
                    return SimulationSpellCatalog(parameters);
                case "battle.sim.troop_ability_catalog":
                    return SimulationTroopAbilityCatalog(parameters);
                case "battle.sim.drift_diagnostics":
                    return SimulationDriftDiagnostics(parameters);
                case "battle.sim.action_set":
                    return SimulationActionSet(parameters);
                case "battle.sim.spell_target_options":
                    return SimulationSpellTargetOptions(parameters);
                case "battle.sim.step":
                    return SimulationStep(parameters);
                case "battle.sim.step_profile":
                    return SimulationStepProfile(parameters);
                case "battle.sim.save_state":
                    return SimulationSaveState(parameters);
                case "battle.sim.snapshot":
                    return SimulationSnapshot(parameters);
                case "battle.sim.clone_state":
                    return SimulationCloneState(parameters);
                case "battle.sim.fork":
                    return SimulationForkEngineState(parameters);
                case "battle.sim.restore_state":
                    return SimulationRestoreEngineState(parameters);
                case "battle.sim.release_engine_state":
                    return SimulationReleaseEngineState(parameters);
                case "battle.sim.engine_state_hash":
                    return SimulationEngineStateHash(parameters);
                case "battle.sim.engine_state_step":
                    return SimulationEngineStateStep(parameters);
                case "battle.sim.fair_stochastic_probe":
                    return FairStochasticProbe(parameters);
                case "battle.sim.fair_stochastic_runtime_preflight":
                    return FairStochasticRuntimePreflight(parameters);
                case "battle.sim.fair_stochastic_session_open":
                    return FairStochasticSessionOpen(parameters);
                case "battle.sim.fair_stochastic_session_release":
                    return FairStochasticSessionRelease(parameters);
                case "battle.sim.fair_stochastic_branch":
                    return FairStochasticBranch(parameters);
                case "battle.sim.fair_stochastic_branch_commit":
                    return FairStochasticBranchCommit(parameters);
                case "battle.sim.fair_stochastic_branch_rollback":
                    return FairStochasticBranchRollback(parameters);
                case "battle.sim.fair_stochastic_continuation_observe":
                    return FairStochasticContinuationObserve(parameters);
                case "battle.sim.fair_stochastic_continuation_legal_actions":
                    return FairStochasticContinuationLegalActions(parameters);
                case "battle.sim.fair_stochastic_continuation_release":
                    return FairStochasticContinuationRelease(parameters);
                case "battle.sim.fair_stochastic_metrics":
                    return FairStochasticLifecycleMetrics(parameters);
                case "battle.sim.fair_stochastic_runtime_cache_metrics":
                    return FairStochasticRuntimeCacheMetrics(parameters);
                case "battle.sim.fair_stochastic_qualification_run":
                    return FairStochasticQualificationRun(parameters);
                case "battle.sim.fair_stochastic_qualification_frame_begin":
                    return FairStochasticFrameQualificationBegin(parameters);
                case "battle.sim.fair_stochastic_qualification_frame_check":
                    return FairStochasticFrameQualificationCheck(parameters);
                case "battle.sim.fair_stochastic_qualification_frame_finalize":
                    return FairStochasticFrameQualificationFinalize(parameters);
                case "battle.sim.fair_stochastic_qualification_frame_abort":
                    return FairStochasticFrameQualificationAbort(parameters);
                case "battle.sim.load_state":
                    return SimulationLoadState(parameters);
                case "battle.sim.release_state":
                    return SimulationReleaseState(parameters);
                case "battle.sim.branch_step":
                    return SimulationBranchStep(parameters);
                case "battle.sim.batch_branch_step":
                    return SimulationBatchBranchStep(parameters);
                case "battle.reset":
                    throw new NotSupportedException(
                        "battle.reset is not bound yet. v0.4 attaches to an already-open real battle.");
                default:
                    throw new NotSupportedException("Unknown battle RPC method: " + method);
            }
        }

        private object SimulationProbe()
        {
            // Discovery-only endpoint for the isolated simulator work.  Do not mutate
            // the battle manager here: this intentionally reports the concrete runtime
            // surface so the next adapter can bind to SoC's own battle-container
            // lifecycle instead of guessing private type names.
            ResolveGameAndBattleManagers();
            var battle = RequireBattle();
            var localContainer = TryGetLocalContainer(_serverBattleManager);
            var context = localContainer == null ? null : ProbeTryMember(localContainer, "Context");
            var stateFactory = localContainer == null ? null : ProbeTryMember(localContainer, "BattleStateFactory");
            var bacteriaSystem = localContainer == null ? null : ProbeTryMember(localContainer, "BacteriaSystem");
            var triggerSystem = localContainer == null ? null : ProbeTryMember(localContainer, "TriggerSystem");
            var server = ProbeTryMember(_game, "server");
            var serverContext = ProbeTryMember(server, "Context");

            var activeBattles = new List<object>();
            foreach (var container in ProbeEnumerate(ProbeTryMember(_serverBattleManager, "AllActiveBattles")))
            {
                try
                {
                    var facade = ProbeTryMember(container, "BattleFacade");
                    activeBattles.Add(new
                    {
                        container_type = TypeName(container),
                        battle_identifier = facade == null ? null : Convert.ToString(ProbeTryMember(facade, "BattleIdentifier")),
                        context_type = TypeName(ProbeTryMember(container, "Context"))
                    });
                }
                catch { }
            }

            return new
            {
                schema = "soc-isolated-sim-probe/0.4.3.4",
                warning = "discovery only; attached branch execution is not search-safe",
                live_battle_identifier = battle.BattleIdentifier,
                server_battle_manager = DescribeRuntimeObject(_serverBattleManager),
                local_battle_container = DescribeRuntimeObject(localContainer),
                local_battle_context = DescribeRuntimeObject(context),
                battle_state_factory = DescribeRuntimeObject(stateFactory),
                bacteria_system = DescribeRuntimeObject(bacteriaSystem),
                trigger_system = DescribeRuntimeObject(triggerSystem),
                server_context = DescribeRuntimeObject(serverContext),
                active_battles = activeBattles
            };
        }


        private object FixtureProbe(JObject parameters)
        {
            var descriptor = ParseFixtureRequest(
                parameters, allowSimulationId: false, out _, out _);
            return ProbeFixtureRuntime(descriptor).Response;
        }

        private static FixtureDescriptorRuntime ParseFixtureRequest(
            JObject parameters,
            bool allowSimulationId,
            out string simulationId,
            out string creationToken)
        {
            RequireOnlyFields(
                parameters,
                allowSimulationId ? "battle.fixture.create" : "battle.fixture.probe",
                allowSimulationId
                    ? new[]
                    {
                        "fixture",
                        "fixture_descriptor_sha256",
                        "simulation_id",
                        "creation_token"
                    }
                    : new[] { "fixture", "fixture_descriptor_sha256" });
            if (!(parameters?["fixture"] is JObject fixture))
                throw new ArgumentException("fixture RPC requires an object fixture");
            var suppliedDigest = RequireFixtureString(
                parameters["fixture_descriptor_sha256"],
                "fixture_descriptor_sha256");
            if (suppliedDigest.Length != 64 || suppliedDigest.Any(character =>
                    !(character >= '0' && character <= '9') &&
                    !(character >= 'a' && character <= 'f')))
                throw new ArgumentException(
                    "fixture_descriptor_sha256 must be a lowercase SHA-256 digest");

            if (allowSimulationId)
            {
                simulationId = RequireCallerSelectedSimulationIdentifier(
                    parameters,
                    "simulation_id",
                    "battle.fixture.create");
                creationToken = RequireSimulationCreationToken(
                    parameters["creation_token"],
                    "battle.fixture.create creation_token");
            }
            else
            {
                simulationId = null;
                creationToken = null;
            }

            ValidateFixtureDescriptorJson(fixture);
            var canonical = CanonicalizeJson(fixture).ToString(
                Newtonsoft.Json.Formatting.None);
            var actualDigest = Sha256(canonical);
            if (!string.Equals(suppliedDigest, actualDigest, StringComparison.Ordinal))
                throw new ArgumentException(
                    "fixture_descriptor_sha256 does not match the canonical fixture descriptor");

            var execution = (JObject)fixture["execution"];
            var location = (JObject)execution["battle_location"];
            return new FixtureDescriptorRuntime
            {
                Descriptor = (JObject)fixture.DeepClone(),
                Digest = actualDigest,
                FixtureId = fixture["fixture_id"].Value<string>(),
                Runtime = (JObject)fixture["runtime"],
                Map = (JObject)fixture["map"],
                Execution = execution,
                Setup = (JObject)execution["setup"],
                Mode = (JObject)execution["mode"],
                Teams = ((JArray)fixture["teams"]).Cast<JObject>().ToArray(),
                BattleRandomSeed = execution["battle_rng_seed"].Value<int>(),
                UnityRandomSeed = execution["unity_rng_seed"].Value<int>(),
                BattleLocation = new Vector2Int(
                    location["x"].Value<int>(), location["y"].Value<int>())
            };
        }

        private static void ValidateFixtureDescriptorJson(JObject fixture)
        {
            RequireFixtureFields(
                fixture,
                "fixture",
                "schema", "fixture_id", "runtime", "map", "execution", "teams");
            RequireFixtureEqual(fixture["schema"], FixtureDescriptorSchema, "fixture.schema");
            var fixtureId = RequireFixtureString(fixture["fixture_id"], "fixture.fixture_id");
            if (fixtureId.Length > 128 || fixtureId.Any(character =>
                    char.IsWhiteSpace(character) || char.IsControl(character)))
                throw new ArgumentException(
                    "fixture.fixture_id must contain no whitespace/control characters and be at most 128 characters");

            var runtime = RequireFixtureObject(fixture["runtime"], "fixture.runtime");
            RequireFixtureFields(
                runtime, "fixture.runtime", "game_version", "unity_version", "content_profile");
            RequireFixtureString(runtime["game_version"], "fixture.runtime.game_version");
            RequireFixtureString(runtime["unity_version"], "fixture.runtime.unity_version");
            RequireFixtureOneOf(
                runtime["content_profile"],
                "fixture.runtime.content_profile",
                "Demo", "Releasable", "Unfinished", "Experimental");

            var map = RequireFixtureObject(fixture["map"], "fixture.map");
            RequireFixtureFields(
                map, "fixture.map", "source", "level_type", "relative_path", "content_sha256");
            var mapSource = RequireFixtureOneOf(
                map["source"], "fixture.map.source", "local_editor", "internal");
            var levelType = RequireFixtureOneOf(
                map["level_type"],
                "fixture.map.level_type",
                "Battle", "BattleTownSiege", "BattleTownSiege_Walls",
                "BattleSmallSettlementSiege", "BattleLargeSettlementSiege",
                "BattleCampaign", "Battle_Plains", "Battle_Woods", "Battle_Hills",
                "Battle_Water", "Battle_Walls");
            if (mapSource == "local_editor" && levelType != "Battle")
                throw new ArgumentException(
                    "fixture.map.level_type must be Battle for local_editor maps");
            RequireFixtureMapRelativePath(
                map["relative_path"], mapSource, "fixture.map.relative_path");
            var mapDigest = RequireFixtureString(
                map["content_sha256"], "fixture.map.content_sha256");
            if (mapDigest.Length != 64 || mapDigest.Any(character =>
                    !(character >= '0' && character <= '9') &&
                    !(character >= 'a' && character <= 'f')))
                throw new ArgumentException("fixture.map.content_sha256 must be lowercase SHA-256");

            var execution = RequireFixtureObject(fixture["execution"], "fixture.execution");
            RequireFixtureFields(
                execution,
                "fixture.execution",
                "backend", "rng_semantics", "battle_rng_seed", "unity_rng_seed",
                "battle_location", "setup", "mode");
            RequireFixtureEqual(
                execution["backend"], "isolated_server_only", "fixture.execution.backend");
            RequireFixtureEqual(
                execution["rng_semantics"], FixedHiddenRngExactReplay,
                "fixture.execution.rng_semantics");
            RequireFixtureInt32(execution["battle_rng_seed"], "fixture.execution.battle_rng_seed");
            RequireFixtureInt32(execution["unity_rng_seed"], "fixture.execution.unity_rng_seed");
            var location = RequireFixtureObject(
                execution["battle_location"], "fixture.execution.battle_location");
            RequireFixtureFields(location, "fixture.execution.battle_location", "x", "y");
            RequireFixtureInt32(location["x"], "fixture.execution.battle_location.x");
            RequireFixtureInt32(location["y"], "fixture.execution.battle_location.y");
            var setup = RequireFixtureObject(execution["setup"], "fixture.execution.setup");
            RequireFixtureFields(
                setup, "fixture.execution.setup",
                "ready_state", "initial_essence", "built_in_ai", "debug_cheats");
            RequireFixtureEqual(setup["ready_state"], "first_decision", "fixture.execution.setup.ready_state");
            RequireFixtureEqual(setup["initial_essence"], "normal_battle_generation", "fixture.execution.setup.initial_essence");
            RequireFixtureEqual(setup["built_in_ai"], "disabled", "fixture.execution.setup.built_in_ai");
            RequireFixtureEqual(setup["debug_cheats"], "forbidden", "fixture.execution.setup.debug_cheats");
            var mode = RequireFixtureObject(execution["mode"], "fixture.execution.mode");
            RequireFixtureFields(
                mode, "fixture.execution.mode",
                "game_mode", "battle_mode", "quick_battle", "replay", "campaign");
            RequireFixtureEqual(mode["game_mode"], "Battle", "fixture.execution.mode.game_mode");
            RequireFixtureOneOf(
                mode["battle_mode"], "fixture.execution.mode.battle_mode",
                "Battle_vs_Online", "Battle_vs_AI", "Battle_vs_Friend",
                "Battle_vs_Hotseat", "Battle_Legacy");
            RequireFixtureBoolean(mode["quick_battle"], false, "fixture.execution.mode.quick_battle");
            RequireFixtureBoolean(mode["replay"], false, "fixture.execution.mode.replay");
            RequireFixtureBoolean(mode["campaign"], false, "fixture.execution.mode.campaign");

            if (!(fixture["teams"] is JArray teams) || teams.Count != 2)
                throw new ArgumentException("fixture.teams must contain exactly attacker and defender");
            for (var index = 0; index < 2; index++)
                ValidateFixtureTeamJson(
                    RequireFixtureObject(teams[index], "fixture.teams[" + index + "]"),
                    index,
                    index == 0 ? "attacker" : "defender");
        }

        private static void ValidateFixtureTeamJson(JObject team, int index, string expectedSide)
        {
            var path = "fixture.teams[" + index + "]";
            RequireFixtureFields(
                team, path, "side", "name", "faction_index", "commander", "troops");
            RequireFixtureEqual(team["side"], expectedSide, path + ".side");
            var name = RequireFixtureString(team["name"], path + ".name");
            if (name.Any(char.IsControl))
                throw new ArgumentException(path + ".name must not contain control characters");
            RequireFixtureNonnegativeInt32(team["faction_index"], path + ".faction_index");
            var commander = RequireFixtureObject(team["commander"], path + ".commander");
            RequireFixtureFields(commander, path + ".commander", "name");
            var commanderName = RequireFixtureString(
                commander["name"], path + ".commander.name");
            if (commanderName.Any(char.IsControl))
                throw new ArgumentException(path + ".commander.name contains control characters");
            if (!(team["troops"] is JArray troops) || troops.Count == 0)
                throw new ArgumentException(path + ".troops must not be empty");
            var spawnpoints = new HashSet<int>();
            int? troopFaction = null;
            for (var troopIndex = 0; troopIndex < troops.Count; troopIndex++)
            {
                var troopPath = path + ".troops[" + troopIndex + "]";
                var troop = RequireFixtureObject(troops[troopIndex], troopPath);
                RequireFixtureFields(
                    troop, troopPath,
                    "faction_index", "unit_index", "size", "upgrade_type", "spawnpoint_id");
                var faction = RequireFixtureNonnegativeInt32(
                    troop["faction_index"], troopPath + ".faction_index");
                if (troopFaction.HasValue && troopFaction.Value != faction)
                    throw new ArgumentException(
                        path + ".troops must all use one faction_index; " +
                        "team faction may differ and authoritative legality is " +
                        "decided by BattlegroundsArmyValidator");
                troopFaction = faction;
                RequireFixtureNonnegativeInt32(troop["unit_index"], troopPath + ".unit_index");
                if (RequireFixtureNonnegativeInt32(troop["size"], troopPath + ".size") == 0)
                    throw new ArgumentException(troopPath + ".size must be greater than zero");
                RequireFixtureOneOf(
                    troop["upgrade_type"], troopPath + ".upgrade_type",
                    "vanilla", "upgraded", "super_upgraded", "arcana_upgraded",
                    "creation_upgraded", "order_upgraded");
                var spawnpoint = RequireFixtureNonnegativeInt32(
                    troop["spawnpoint_id"], troopPath + ".spawnpoint_id");
                if (!spawnpoints.Add(spawnpoint))
                    throw new ArgumentException(path + " contains a duplicate spawnpoint_id");
            }
        }

        private static JObject RequireFixtureObject(JToken token, string path)
        {
            if (!(token is JObject result)) throw new ArgumentException(path + " must be an object");
            return result;
        }

        private static void RequireFixtureFields(JObject value, string path, params string[] expected)
        {
            var required = new HashSet<string>(expected, StringComparer.Ordinal);
            var actual = new HashSet<string>(value.Properties().Select(property => property.Name), StringComparer.Ordinal);
            var missing = required.Where(field => !actual.Contains(field)).OrderBy(field => field).ToArray();
            var unknown = actual.Where(field => !required.Contains(field)).OrderBy(field => field).ToArray();
            if (missing.Length != 0 || unknown.Length != 0)
                throw new ArgumentException(
                    path + " fields are invalid; missing=[" + string.Join(",", missing) +
                    "]; unsupported=[" + string.Join(",", unknown) + "]");
        }

        private static string RequireFixtureString(JToken token, string path)
        {
            if (token?.Type != JTokenType.String)
                throw new ArgumentException(path + " must be a string");
            var value = token.Value<string>();
            if (string.IsNullOrWhiteSpace(value) || value != value.Trim())
                throw new ArgumentException(path + " must be a non-empty trimmed string");
            return value;
        }

        private static string RequireFixtureMapRelativePath(
            JToken token,
            string source,
            string path)
        {
            var value = RequireFixtureString(token, path);
            if (!value.IsNormalized(NormalizationForm.FormC))
                throw new ArgumentException(path + " must use canonical Unicode NFC");
            if (Encoding.UTF8.GetByteCount(value) > 2048)
                throw new ArgumentException(path + " must be at most 2048 UTF-8 bytes");
            if (value.Contains("\\") || value.StartsWith("/", StringComparison.Ordinal) ||
                value.EndsWith("/", StringComparison.Ordinal) || value.Any(char.IsControl))
            {
                throw new ArgumentException(
                    path + " must be a canonical forward-slash relative path");
            }
            var segments = value.Split('/');
            if (segments.Any(segment =>
                    string.IsNullOrEmpty(segment) || segment == "." || segment == ".." ||
                    !string.Equals(segment, segment.Trim(), StringComparison.Ordinal)))
            {
                throw new ArgumentException(
                    path + " contains an empty, dot, or untrimmed segment");
            }
            if (string.Equals(source, "local_editor", StringComparison.Ordinal) &&
                !value.EndsWith(".bytes", StringComparison.Ordinal))
            {
                throw new ArgumentException(
                    path + " must retain the exact lowercase .bytes extension for local_editor maps");
            }
            return value;
        }

        private static string RequireFixtureOneOf(JToken token, string path, params string[] allowed)
        {
            var value = RequireFixtureString(token, path);
            if (!allowed.Contains(value, StringComparer.Ordinal))
                throw new ArgumentException(path + " has an unsupported value: " + value);
            return value;
        }

        private static void RequireFixtureEqual(JToken token, string expected, string path)
        {
            var value = RequireFixtureString(token, path);
            if (!string.Equals(value, expected, StringComparison.Ordinal))
                throw new ArgumentException(path + " must equal " + expected);
        }

        private static int RequireFixtureInt32(JToken token, string path)
        {
            if (token?.Type != JTokenType.Integer)
                throw new ArgumentException(path + " must be an integer");
            var value = token.Value<long>();
            if (value < int.MinValue || value > int.MaxValue)
                throw new ArgumentException(path + " must fit a signed 32-bit integer");
            return (int)value;
        }

        private static int RequireFixtureNonnegativeInt32(JToken token, string path)
        {
            var value = RequireFixtureInt32(token, path);
            if (value < 0) throw new ArgumentException(path + " must be non-negative");
            return value;
        }

        private static void RequireFixtureBoolean(JToken token, bool expected, string path)
        {
            if (token?.Type != JTokenType.Boolean || token.Value<bool>() != expected)
                throw new ArgumentException(path + " must equal " + expected.ToString().ToLowerInvariant());
        }

        private static JToken CanonicalizeJson(JToken token)
        {
            if (token is JObject obj)
            {
                var result = new JObject();
                foreach (var property in obj.Properties().OrderBy(property => property.Name, StringComparer.Ordinal))
                    result[property.Name] = CanonicalizeJson(property.Value);
                return result;
            }
            if (token is JArray array)
                return new JArray(array.Select(CanonicalizeJson));
            return token.DeepClone();
        }

        private FixtureProbeEvidence ProbeFixtureRuntime(FixtureDescriptorRuntime descriptor)
        {
            var evidence = new FixtureProbeEvidence { Descriptor = descriptor };
            evidence.Checks["runtime_identity"] =
                string.Equals(
                    descriptor.Runtime["game_version"].Value<string>(),
                    Application.version,
                    StringComparison.Ordinal) &&
                string.Equals(
                    descriptor.Runtime["unity_version"].Value<string>(),
                    Application.unityVersion,
                    StringComparison.Ordinal);
            if (!evidence.Checks["runtime_identity"])
                AddFixtureReason(evidence, "runtime_identity_mismatch");

            BattleFacadeHandle source = null;
            DispatchQueueBaseline queueBaseline = null;
            LiveSourceIsolationCheckpoint sourceCheckpoint = null;
            var processRandom = UnityEngine.Random.state;
            Exception proofError = null;
            try
            {
                if (!TryGetBattle(out source, out _))
                {
                    AddFixtureReason(evidence, "no_server_battle_manager_anchor");
                    return evidence;
                }
                evidence.LiveSource = source;
                evidence.BattleManager = _serverBattleManager;
                evidence.Checks["server_battle_manager_anchor"] =
                    _serverBattleManager != null && TryIsDisposed(_serverBattleManager) == false;
                if (!evidence.Checks["server_battle_manager_anchor"])
                {
                    AddFixtureReason(evidence, "no_server_battle_manager_anchor");
                    return evidence;
                }

                var dispatchQueue = source.GetServerCommandDispatchQueue();
                if (dispatchQueue == null)
                    throw new FixtureRuntimeException(
                        "runtime_binding_unavailable",
                        "The live server anchor did not expose its shared dispatch queue.");
                queueBaseline = CaptureDispatchQueueBaseline(dispatchQueue);
                sourceCheckpoint = CaptureLiveSourceIsolationCheckpoint(source);
                UnityEngine.Random.state = sourceCheckpoint.ProcessRandomState;

                var server = ProbeTryMember(_game, "server");
                evidence.ServerContext = ProbeTryMember(server, "Context")
                    ?? throw new FixtureRuntimeException(
                        "runtime_binding_unavailable", "Server Context is unavailable.");
                evidence.CommandProcessor = ProbeTryMember(server, "Commands")
                    ?? throw new FixtureRuntimeException(
                        "runtime_binding_unavailable", "Server command processor is unavailable.");
                evidence.ClientSettings = ResolveContextService(
                    evidence.ServerContext, "SongsOfConquest.Client.Settings.IClientSettings");
                evidence.FactionLookup = ResolveContextService(
                    evidence.ServerContext, "SongsOfConquest.Common.IFactionLookup");
                evidence.CommanderLookup = ResolveContextService(
                    evidence.ServerContext,
                    "SongsOfConquest.Common.BattleOnly.IBattleOnlyCommanderLookup");
                evidence.AdventureStateFactory = ResolveContextService(
                    evidence.ServerContext,
                    "SongsOfConquest.Common.Gamestate.Global.IAdventureStateFactory");
                evidence.BacteriaLookup = ResolveContextService(
                    evidence.ServerContext, "SongsOfConquest.Common.Bacterias.IBacteriaLookup");
                evidence.AddonManager = ResolveContextService(
                    evidence.ServerContext, "SongsOfConquest.Addons.IAddonManager");
                evidence.ObjectSerializer = ResolveContextService(
                    evidence.ServerContext, "Lavapotion.Utilities.IObjectSerializer");
                evidence.MapEntityManifestRetriever = ResolveContextService(
                    evidence.ServerContext,
                    "SongsOfConquest.Common.Details.IMapEntityManifestRetriever");

                var debug = GetMember(evidence.ClientSettings, "Debug");
                evidence.ActualContentProfile = Convert.ToString(GetMember(debug, "ContentProfile"));
                evidence.Checks["content_profile"] = string.Equals(
                    evidence.ActualContentProfile,
                    descriptor.Runtime["content_profile"].Value<string>(),
                    StringComparison.Ordinal);
                if (!evidence.Checks["content_profile"])
                    AddFixtureReason(evidence, "content_profile_mismatch");

                evidence.Checks["debug_cheats"] = FixtureDebugCheatsClear(evidence.ClientSettings);
                if (!evidence.Checks["debug_cheats"])
                    AddFixtureReason(evidence, "setup_affecting_debug_cheat_enabled");

                evidence.ResolvedMap = ResolveFixtureMap(evidence);
                evidence.Checks["map_source"] = true;
                evidence.Checks["map_digest"] = string.Equals(
                    evidence.ResolvedMap.RawContentSha256,
                    descriptor.Map["content_sha256"].Value<string>(),
                    StringComparison.Ordinal);
                if (!evidence.Checks["map_digest"])
                    AddFixtureReason(evidence, "map_digest_mismatch");

                evidence.ResolvedTeams = ResolveFixtureTeams(evidence);
                evidence.Checks["definitions"] = evidence.ResolvedTeams.Length == 2;
                evidence.Checks["armies"] = evidence.ResolvedTeams.Length == 2 &&
                                             evidence.ResolvedTeams.All(team => team.ArmyValid);
                if (!evidence.Checks["armies"])
                    AddFixtureReason(evidence, "army_validation_failed");
                evidence.Checks["spawnpoints"] = ValidateFixtureSpawnpoints(
                    evidence.ResolvedTeams, evidence.ResolvedMap);
                if (!evidence.Checks["spawnpoints"])
                    AddFixtureReason(evidence, "spawnpoint_validation_failed");

                var capacityId = "socrl-fixture-cap-" + Guid.NewGuid().ToString("N");
                evidence.Checks["isolated_capacity"] = Convert.ToBoolean(
                    Invoke(evidence.BattleManager, "CanClaimBattlefield", capacityId));
                if (!evidence.Checks["isolated_capacity"])
                    AddFixtureReason(evidence, "no_spare_battlefield");
            }
            catch (FixtureRuntimeException ex)
            {
                AddFixtureReason(evidence, ex.Reason);
            }
            catch (Exception)
            {
                AddFixtureReason(evidence, "runtime_binding_unavailable");
            }
            finally
            {
                if (sourceCheckpoint != null)
                {
                    try
                    {
                        UnityEngine.Random.state = sourceCheckpoint.ProcessRandomState;
                        var sourceAfter = CaptureLiveSourceIsolationCheckpoint(source);
                        var difference = LiveSourceIsolationDifference(sourceCheckpoint, sourceAfter);
                        if (difference != null) throw new InvalidOperationException(difference);
                    }
                    catch (Exception ex)
                    {
                        proofError = new InvalidOperationException(
                            "Fixture probe changed or could not prove the complete live source state.", ex);
                    }
                }
                if (queueBaseline != null)
                {
                    try { RestoreDispatchQueueBaseline(queueBaseline); }
                    catch (Exception ex)
                    {
                        proofError = proofError == null
                            ? ex
                            : new AggregateException(proofError, ex);
                    }
                }
                UnityEngine.Random.state = processRandom;
            }
            if (proofError != null) throw proofError;
            return evidence;
        }

        private static void AddFixtureReason(FixtureProbeEvidence evidence, string reason)
        {
            if (!evidence.Reasons.Contains(reason, StringComparer.Ordinal))
                evidence.Reasons.Add(reason);
        }

        private static object ResolveContextService(object context, string typeName)
        {
            var type = FindLoadedType(typeName)
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Loaded runtime type not found: " + typeName);
            try
            {
                var instance = GetContextInstance(context, type);
                if (instance != null) return instance;
            }
            catch { }
            var container = ProbeTryMember(context, "Container");
            if (container == null)
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Context Container is unavailable for " + typeName);
            try
            {
                var instance = ResolveFromZenject(container, type);
                if (instance != null) return instance;
            }
            catch (Exception ex)
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Could not resolve " + typeName, Unwrap(ex));
            }
            throw new FixtureRuntimeException(
                "runtime_binding_unavailable", "Resolved a null service for " + typeName);
        }

        private static bool FixtureDebugCheatsClear(object clientSettings)
        {
            var cheats = GetMember(clientSettings, "Cheats");
            var debug = GetMember(clientSettings, "Debug");
            return ReadRequiredBoolean(cheats, "HasAnyCheatEnabled") == false &&
                   ReadRequiredBoolean(debug, "DisableBattleAI") == false &&
                   ReadRequiredBoolean(debug, "DisableBattleStackSizes") == false &&
                   ReadRequiredBoolean(debug, "CriticalHits") == false;
        }

        private static bool ReadRequiredBoolean(object target, string member)
        {
            var value = GetMember(target, member);
            if (!(value is bool result))
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", member + " was not a runtime boolean.");
            return result;
        }

        private static FixtureResolvedMap ResolveFixtureMap(FixtureProbeEvidence evidence)
        {
            var descriptor = evidence.Descriptor;
            var source = descriptor.Map["source"].Value<string>();
            var levelName = descriptor.Map["level_type"].Value<string>();
            var relativePath = descriptor.Map["relative_path"].Value<string>();
            var levelType = ParseRuntimeEnum(
                "SongsOfConquest.Server.Adventure.Map.Provider.LevelType", levelName);
            object map;
            byte[] rawBytes;
            if (source == "internal")
            {
                var serializer = ResolveContextService(
                    evidence.ServerContext,
                    "SongsOfConquest.Server.Adventure.Map.Provider.IInternalLevelSerializer");
                var contentProfile = GetMember(GetMember(evidence.ClientSettings, "Debug"), "ContentProfile");
                var definitions = ProbeEnumerate(Invoke(serializer, "GetAll", levelType, contentProfile, false))
                    .Where(definition => string.Equals(
                        Convert.ToString(GetMember(definition, "Path")),
                        relativePath,
                        StringComparison.Ordinal))
                    .ToArray();
                if (definitions.Length == 0)
                    throw new FixtureRuntimeException("map_not_found", "Internal fixture map was not found.");
                if (definitions.Length != 1)
                    throw new FixtureRuntimeException(
                        "map_not_uniquely_available", "Internal fixture map was not unique.");
                var pathTuple = Invoke(
                    serializer, "GetInternalEditorSavePath", levelType, relativePath);
                var resourcePath = Convert.ToString(GetMember(pathTuple, "Item1"));
                if (string.IsNullOrWhiteSpace(resourcePath))
                    throw new FixtureRuntimeException(
                        "runtime_binding_unavailable", "Internal map resource path was unavailable.");
                var asset = LoadFixtureInternalTextAsset(serializer, resourcePath);
                if (asset == null)
                    throw new FixtureRuntimeException("map_not_found", "Internal map TextAsset was unavailable.");
                byte[] before;
                try { before = asset.bytes; }
                catch
                {
                    throw new FixtureRuntimeException(
                        "map_not_found", "Internal map content could not be read.");
                }
                rawBytes = before;
                map = LoadFixtureMapFromCapturedBytes(
                    serializer,
                    rawBytes,
                    relativePath,
                    allowUncompressedJson: false);
            }
            else if (source == "local_editor")
            {
                var serializer = ResolveContextService(
                    evidence.ServerContext,
                    "SongsOfConquest.Server.Adventure.Map.Provider.ILocalLevelSerializer");
                var fileSystemPath = ResolveListedFixtureLocalMapPath(
                    serializer, levelType, levelName, relativePath);
                var fileSystemManager = GetMember(serializer, "_fileSystemManager");
                var localFileSystemManagerType = FindLoadedType(
                        "Bitwave.Platform.LocalFileSystemManager")
                    ?? throw new FixtureRuntimeException(
                        "runtime_binding_unavailable",
                        "LocalFileSystemManager runtime type is unavailable.");
                if (fileSystemManager == null ||
                    !localFileSystemManagerType.IsInstanceOfType(fileSystemManager))
                {
                    throw new FixtureRuntimeException(
                        "runtime_binding_unavailable",
                        "LocalLevelSerializer is not bound to a LocalFileSystemManager.");
                }
                var task = Invoke(
                    fileSystemManager, "ResolvePath", fileSystemPath, default(CancellationToken));
                var resolvedPath = Convert.ToString(AwaitTaskLike(task));
                if (string.IsNullOrWhiteSpace(resolvedPath) || !File.Exists(resolvedPath))
                    throw new FixtureRuntimeException("map_not_found", "Local fixture map was not found.");
                string absoluteResolvedPath;
                try { absoluteResolvedPath = Path.GetFullPath(resolvedPath); }
                catch
                {
                    throw new FixtureRuntimeException(
                        "map_not_found", "Local fixture map target could not be resolved.");
                }
                byte[] before;
                try { before = File.ReadAllBytes(absoluteResolvedPath); }
                catch
                {
                    throw new FixtureRuntimeException(
                        "map_not_found", "Local fixture map content could not be read.");
                }
                rawBytes = before;
                map = LoadFixtureMapFromCapturedBytes(
                    serializer,
                    rawBytes,
                    relativePath,
                    allowUncompressedJson: true);
            }
            else
            {
                throw new FixtureRuntimeException(
                    "map_source_unavailable", "Unsupported fixture map source: " + source);
            }
            if (rawBytes == null || rawBytes.Length == 0 || map == null)
                throw new FixtureRuntimeException(
                    "map_not_found", "Fixture map source produced no authoritative content.");

            var spawnpointCounts = ResolveFixtureSpawnpointCounts(evidence, map);
            return new FixtureResolvedMap
            {
                Map = map,
                Source = source,
                LevelType = levelName,
                RelativePath = relativePath,
                RawContentSha256 = Sha256(rawBytes),
                AttackerSpawnpoints = spawnpointCounts.Item1,
                DefenderSpawnpoints = spawnpointCounts.Item2
            };
        }

        private static object ResolveListedFixtureLocalMapPath(
            object serializer,
            object levelType,
            string levelName,
            string expectedRelativePath)
        {
            try
            {
                var fileSystemPathType = FindLoadedType("Bitwave.Platform.FileSystemPath")
                    ?? throw new FixtureRuntimeException(
                        "runtime_binding_unavailable",
                        "FileSystemPath runtime type is unavailable.");
                var listType = typeof(List<>).MakeGenericType(fileSystemPathType);
                var listed = Activator.CreateInstance(listType) as IList
                    ?? throw new FixtureRuntimeException(
                        "runtime_binding_unavailable",
                        "Could not allocate the authoritative local-map listing.");
                var listTask = Invoke(
                    serializer,
                    "List",
                    levelType,
                    listed,
                    default(CancellationToken));
                AwaitTaskLike(listTask);
                if (listed.Count > 32768)
                {
                    throw new FixtureRuntimeException(
                        "runtime_binding_unavailable",
                        "Local-map listing exceeds the bounded fixture contract.");
                }

                var prefix = "Levels/" + levelName + "/";
                var matches = new List<object>();
                var seen = new HashSet<string>(StringComparer.Ordinal);
                foreach (var item in listed)
                {
                    if (item == null || !fileSystemPathType.IsInstanceOfType(item))
                    {
                        throw new FixtureRuntimeException(
                            "runtime_binding_unavailable",
                            "Local-map listing contained an invalid FileSystemPath.");
                    }
                    var logicalPath = Convert.ToString(GetMember(item, "Path"));
                    if (string.IsNullOrWhiteSpace(logicalPath))
                    {
                        throw new FixtureRuntimeException(
                            "runtime_binding_unavailable",
                            "Local-map listing contained an empty logical path.");
                    }
                    logicalPath = logicalPath.Replace('\\', '/');
                    if (!logicalPath.StartsWith(prefix, StringComparison.Ordinal))
                    {
                        throw new FixtureRuntimeException(
                            "runtime_binding_unavailable",
                            "Local-map listing escaped its authoritative level root.");
                    }
                    var relativePath = logicalPath.Substring(prefix.Length);
                    RequireFixtureMapRelativePath(
                        new JValue(relativePath),
                        "local_editor",
                        "listed local map relative path");
                    if (!seen.Add(relativePath))
                    {
                        throw new FixtureRuntimeException(
                            "map_not_uniquely_available",
                            "Local fixture map listing contained an identity alias.");
                    }
                    if (string.Equals(
                            relativePath,
                            expectedRelativePath,
                            StringComparison.Ordinal))
                    {
                        matches.Add(item);
                    }
                }

                if (matches.Count == 0)
                    throw new FixtureRuntimeException(
                        "map_not_found", "Local fixture map was not found.");
                if (matches.Count != 1)
                    throw new FixtureRuntimeException(
                        "map_not_uniquely_available",
                        "Local fixture map was not unique.");
                return matches[0];
            }
            catch (FixtureRuntimeException)
            {
                throw;
            }
            catch (Exception ex)
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Could not enumerate the authoritative local-map source.",
                    Unwrap(ex));
            }
        }

        private static TextAsset LoadFixtureInternalTextAsset(
            object serializer,
            string resourcePath)
        {
            try
            {
                var dataLoader = GetMember(serializer, "_dataLoader");
                var dataLoaderType = FindLoadedType("Lavapotion.Utilities.IDataLoader")
                    ?? throw new FixtureRuntimeException(
                        "runtime_binding_unavailable", "IDataLoader runtime type is unavailable.");
                if (dataLoader == null || !dataLoaderType.IsInstanceOfType(dataLoader))
                {
                    throw new FixtureRuntimeException(
                        "runtime_binding_unavailable",
                        "InternalLevelSerializer has no authoritative IDataLoader binding.");
                }
                var methods = dataLoaderType
                    .GetMethods(BindingFlags.Instance | BindingFlags.Public)
                    .Where(method =>
                    {
                        if (method.Name != "Load" ||
                            !method.IsGenericMethodDefinition ||
                            method.GetGenericArguments().Length != 1)
                            return false;
                        var parameters = method.GetParameters();
                        return parameters.Length == 1 &&
                               parameters[0].ParameterType == typeof(string);
                    })
                    .ToArray();
                if (methods.Length != 1)
                {
                    throw new FixtureRuntimeException(
                        "runtime_binding_unavailable",
                        "Expected exactly one IDataLoader.Load<T>(string) binding.");
                }
                return methods[0].MakeGenericMethod(typeof(TextAsset)).Invoke(
                    dataLoader, new object[] { resourcePath }) as TextAsset;
            }
            catch (FixtureRuntimeException)
            {
                throw;
            }
            catch (Exception ex)
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Could not read internal map bytes through the serializer's IDataLoader.",
                    Unwrap(ex));
            }
        }

        private static object LoadFixtureMapFromCapturedBytes(
            object serializer,
            byte[] rawBytes,
            string mapName,
            bool allowUncompressedJson)
        {
            if (serializer == null || rawBytes == null || rawBytes.Length == 0)
            {
                throw new FixtureRuntimeException(
                    "map_not_found", "Fixture map source produced no authoritative content.");
            }

            try
            {
                var mapType = FindLoadedType("SongsOfConquest.Common.Map.MapFormat")
                    ?? throw new FixtureRuntimeException(
                        "runtime_binding_unavailable", "MapFormat runtime type is unavailable.");
                var compressionUtility = GetMember(serializer, "_compressionUtility");
                var jsonSerializer = GetMember(serializer, "_jsonSerializer");
                var compatibilityManager = GetMember(serializer, "_mapCompatibilityManager");
                object map = null;

                // LocalLevelSerializer accepts legacy uncompressed JSON before trying
                // its compressed format. Mirror that heuristic against the captured
                // byte array so the parsed map and content digest have one identity.
                if (allowUncompressedJson)
                {
                    try
                    {
                        var platformConstants = FindLoadedType("Bitwave.Platform.PlatformConstants")
                            ?? throw new MissingMemberException(
                                "Bitwave.Platform.PlatformConstants");
                        var encoding = GetStaticMember(platformConstants, "DEFAULT_ENCODING")
                            as Encoding ?? throw new InvalidCastException(
                                "PlatformConstants.DEFAULT_ENCODING is not a text Encoding.");
                        var uncompressedJson = encoding.GetString(rawBytes);
                        if (uncompressedJson.Contains("Name") &&
                            uncompressedJson.Contains("Size"))
                        {
                            map = DeserializeFixtureMap(
                                jsonSerializer, mapType, uncompressedJson);
                        }
                    }
                    catch
                    {
                        // SoC deliberately falls back to compressed map loading when
                        // its legacy raw-JSON probe cannot parse the bytes.
                        map = null;
                    }
                }

                if (map == null)
                {
                    var compressedJson = DecompressFixtureMap(
                        compressionUtility, rawBytes);
                    if (string.IsNullOrEmpty(compressedJson))
                    {
                        throw new FixtureRuntimeException(
                            "map_not_found", "Fixture map decompression produced no content.");
                    }
                    map = DeserializeFixtureMap(
                        jsonSerializer, mapType, compressedJson);
                }

                if (map == null || !mapType.IsInstanceOfType(map))
                {
                    throw new FixtureRuntimeException(
                        "map_not_found", "Fixture map deserialization produced no MapFormat.");
                }
                var metadata = GetMember(map, "Metadata");
                if (metadata == null)
                {
                    throw new FixtureRuntimeException(
                        "map_not_found", "Fixture map has no metadata.");
                }
                SetMember(metadata, "PathName", Path.GetFileNameWithoutExtension(mapName));
                EnsureFixtureMapCompatibility(
                    compatibilityManager, mapType, map);
                return map;
            }
            catch (FixtureRuntimeException)
            {
                throw;
            }
            catch (Exception ex)
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Could not bind SoC's captured-byte map loader semantics.",
                    Unwrap(ex));
            }
        }

        private static object DeserializeFixtureMap(
            object jsonSerializer,
            Type mapType,
            string json)
        {
            if (jsonSerializer == null || mapType == null || json == null)
                throw new ArgumentNullException("Captured-byte map deserialization input");
            var serializerType = FindLoadedType("Lavapotion.Utilities.IJsonSerializer")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "IJsonSerializer runtime type is unavailable.");
            if (!serializerType.IsInstanceOfType(jsonSerializer))
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Map serializer does not implement IJsonSerializer.");
            }
            var methods = serializerType
                .GetMethods(BindingFlags.Instance | BindingFlags.Public)
                .Where(method =>
                {
                    if (method.Name != "FromJson" ||
                        !method.IsGenericMethodDefinition ||
                        method.GetGenericArguments().Length != 1)
                        return false;
                    var parameters = method.GetParameters();
                    return parameters.Length == 1 &&
                           parameters[0].ParameterType == typeof(string);
                })
                .ToArray();
            if (methods.Length != 1)
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Expected exactly one IJsonSerializer.FromJson<T>(string) binding.");
            }
            return methods[0].MakeGenericMethod(mapType).Invoke(
                jsonSerializer, new object[] { json });
        }

        private static string DecompressFixtureMap(
            object compressionUtility,
            byte[] rawBytes)
        {
            var compressionType = FindLoadedType("Lavapotion.Utilities.ICompressionUtility")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "ICompressionUtility runtime type is unavailable.");
            if (compressionUtility == null ||
                !compressionType.IsInstanceOfType(compressionUtility))
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Map serializer does not expose its ICompressionUtility.");
            }
            var methods = compressionType
                .GetMethods(BindingFlags.Instance | BindingFlags.Public)
                .Where(method =>
                {
                    if (method.Name != "Decompress" || method.IsGenericMethod)
                        return false;
                    var parameters = method.GetParameters();
                    return parameters.Length == 1 &&
                           parameters[0].ParameterType == typeof(byte[]) &&
                           method.ReturnType == typeof(string);
                })
                .ToArray();
            if (methods.Length != 1)
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Expected exactly one ICompressionUtility.Decompress(byte[]) binding.");
            }
            return (string)methods[0].Invoke(
                compressionUtility, new object[] { rawBytes });
        }

        private static void EnsureFixtureMapCompatibility(
            object compatibilityManager,
            Type mapType,
            object map)
        {
            var compatibilityType = FindLoadedType(
                    "SongsOfConquest.Common.Map.IMapCompatibilityManager")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "IMapCompatibilityManager runtime type is unavailable.");
            if (compatibilityManager == null ||
                !compatibilityType.IsInstanceOfType(compatibilityManager))
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Map serializer does not expose its IMapCompatibilityManager.");
            }
            var methods = compatibilityType
                .GetMethods(BindingFlags.Instance | BindingFlags.Public)
                .Where(method =>
                {
                    if (method.Name != "EnsureCompatibility" || method.IsGenericMethod)
                        return false;
                    var parameters = method.GetParameters();
                    return parameters.Length == 2 &&
                           parameters[0].ParameterType == mapType &&
                           parameters[1].ParameterType == typeof(bool);
                })
                .ToArray();
            if (methods.Length != 1)
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Expected exactly one IMapCompatibilityManager.EnsureCompatibility(MapFormat,bool) binding.");
            }
            methods[0].Invoke(
                compatibilityManager, new[] { map, (object)false });
        }

        private static Tuple<int, int> ResolveFixtureSpawnpointCounts(
            FixtureProbeEvidence evidence,
            object map)
        {
            var extensionType = FindLoadedType("SongsOfConquest.Server.Map.BattleMapFormatExtensions")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Battle map spawnpoint extension is unavailable.");
            var entityType = FindLoadedType("SongsOfConquest.BattleMapEntities")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "BattleMapEntities enum is unavailable.");
            var spawnType = FindLoadedType(
                    "SongsOfConquest.Common.Entities.Adventure.TroopSpawnPointType")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "TroopSpawnPointType enum is unavailable.");
            var any = Enum.Parse(spawnType, "Any", false);
            int Count(string entityName)
            {
                var entity = Enum.Parse(entityType, entityName, false);
                var blueprint = Invoke(
                    evidence.MapEntityManifestRetriever, "GetBattleBlueprint", entity);
                if (blueprint == null)
                    throw new FixtureRuntimeException(
                        "definition_unavailable", entityName + " blueprint was unavailable.");
                var result = InvokeStaticCompatible(
                    extensionType,
                    "GetEntitySpawnPoints",
                    map,
                    evidence.ObjectSerializer,
                    blueprint,
                    any);
                return ProbeEnumerate(result).Count();
            }
            return Tuple.Create(
                Count("UtilityAttackerSpawnpoint"),
                Count("UtilityDefenderSpawnpoint"));
        }

        private static object AwaitTaskLike(object task)
        {
            if (task == null)
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Runtime task was null.");
            var awaiter = Invoke(task, "GetAwaiter");
            return Invoke(awaiter, "GetResult");
        }

        private static object ParseRuntimeEnum(string typeName, string value)
        {
            var type = FindLoadedType(typeName)
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Loaded enum type not found: " + typeName);
            if (!type.IsEnum || !Enum.IsDefined(type, value))
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Runtime enum value is unavailable: " + value);
            return Enum.Parse(type, value, false);
        }

        private static FixtureResolvedTeam[] ResolveFixtureTeams(FixtureProbeEvidence evidence)
        {
            var commanderReferenceType = FindLoadedType("SongsOfConquest.Common.CommanderReference")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "CommanderReference type is unavailable.");
            var troopReferenceType = FindLoadedType("SongsOfConquest.Common.TroopReference")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "TroopReference type is unavailable.");
            var armyReferenceType = FindLoadedType("SongsOfConquest.Common.ArmyReference")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "ArmyReference type is unavailable.");
            var armyDefinitionType = FindLoadedType(
                    "SongsOfConquest.Common.BattleOnly.BattleOnlyArmyDefinition")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "BattleOnlyArmyDefinition type is unavailable.");
            var validatorType = FindLoadedType(
                    "SongsOfConquest.Common.BattleOnly.BattlegroundsArmyValidator")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "BattlegroundsArmyValidator is unavailable.");
            var selectedProfile = GetMember(GetMember(evidence.ClientSettings, "Debug"), "ContentProfile");
            var factionTypes = FindLoadedType("SongsOfConquest.FactionTypes")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "FactionTypes enum is unavailable.");
            var result = new List<FixtureResolvedTeam>();

            foreach (var teamJson in evidence.Descriptor.Teams)
            {
                var factionIndex = teamJson["faction_index"].Value<int>();
                var faction = Invoke(evidence.FactionLookup, "GetFaction", factionIndex);
                if (faction == null || Convert.ToInt32(GetMember(faction, "FactionIndex")) != factionIndex)
                    throw new FixtureRuntimeException(
                        "faction_unavailable", "Fixture faction was unavailable.");
                var factionAvailability = Invoke(
                    evidence.FactionLookup,
                    "GetFactionAvailability",
                    Enum.ToObject(factionTypes, factionIndex));
                if (!string.Equals(Convert.ToString(factionAvailability), "Available", StringComparison.Ordinal) ||
                    !DefinitionAvailable(faction, selectedProfile, evidence.AddonManager))
                    throw new FixtureRuntimeException(
                        "faction_unavailable", "Fixture faction is not available in the active profile.");

                var commanderName = teamJson["commander"]["name"].Value<string>();
                var commanderReference = CreateCompatible(
                    commanderReferenceType, commanderName);
                var matchingCommanders = ProbeEnumerate(Invoke(evidence.CommanderLookup, "GetAll"))
                    .Where(definition => string.Equals(
                        Convert.ToString(GetMember(GetMember(definition, "Reference"), "Name")),
                        commanderName,
                        StringComparison.Ordinal))
                    .ToArray();
                if (matchingCommanders.Length == 0)
                    throw new FixtureRuntimeException(
                        "definition_unavailable", "Fixture commander was unavailable.");
                if (matchingCommanders.Length != 1)
                    throw new FixtureRuntimeException(
                        "definition_ambiguous", "Fixture commander lookup was ambiguous.");
                var lookedUpCommander = Invoke(evidence.CommanderLookup, "Get", commanderReference);
                if (lookedUpCommander == null ||
                    !string.Equals(
                        Convert.ToString(GetMember(GetMember(lookedUpCommander, "Reference"), "Name")),
                        commanderName,
                        StringComparison.Ordinal) ||
                    !DefinitionAvailable(lookedUpCommander, selectedProfile, evidence.AddonManager))
                    throw new FixtureRuntimeException(
                        "definition_unavailable", "Fixture commander failed authoritative availability readback.");

                var troopsJson = (JArray)teamJson["troops"];
                var troopReferences = Array.CreateInstance(troopReferenceType, troopsJson.Count);
                var troopListType = typeof(List<>).MakeGenericType(troopReferenceType);
                var troopList = (IList)Activator.CreateInstance(troopListType);
                var spawnpoints = new int[troopsJson.Count];
                var troopFactionIndices = new int[troopsJson.Count];
                var troopUnitIndices = new int[troopsJson.Count];
                var troopSizes = new int[troopsJson.Count];
                var troopUpgradeTypes = new string[troopsJson.Count];
                for (var index = 0; index < troopsJson.Count; index++)
                {
                    var troopJson = (JObject)troopsJson[index];
                    var troopFactionIndex = troopJson["faction_index"].Value<int>();
                    var troopUnitIndex = troopJson["unit_index"].Value<int>();
                    var troopSize = troopJson["size"].Value<int>();
                    var troopUpgradeType = FixtureUpgradeRuntimeName(
                        troopJson["upgrade_type"].Value<string>());
                    var upgrade = ParseRuntimeEnum(
                        "SongsOfConquest.Common.TroopUpgradeType",
                        troopUpgradeType);
                    var troopReference = CreateCompatible(
                        troopReferenceType,
                        troopFactionIndex,
                        troopUnitIndex,
                        troopSize,
                        upgrade);
                    var unitArgs = new[] { troopReference, (object)false };
                    var unit = InvokeOutBooleanMethod(
                        evidence.FactionLookup, "GetUnit", troopReferenceType, unitArgs);
                    if (unit == null || Convert.ToBoolean(unitArgs[1]))
                        throw new FixtureRuntimeException(
                            "unit_fallback", "Fixture troop resolved through a missing/fallback unit.");
                    if (Convert.ToInt32(GetMember(unit, "FactionIndex")) !=
                            troopFactionIndex ||
                        Convert.ToInt32(GetMember(unit, "UnitIndex")) !=
                            troopUnitIndex ||
                        !DefinitionAvailable(unit, selectedProfile, evidence.AddonManager))
                        throw new FixtureRuntimeException(
                            "definition_unavailable", "Fixture troop failed authoritative definition readback.");
                    troopReferences.SetValue(troopReference, index);
                    troopList.Add(troopReference);
                    spawnpoints[index] = troopJson["spawnpoint_id"].Value<int>();
                    troopFactionIndices[index] = troopFactionIndex;
                    troopUnitIndices[index] = troopUnitIndex;
                    troopSizes[index] = troopSize;
                    troopUpgradeTypes[index] = troopUpgradeType;
                }

                var armyDefinition = Activator.CreateInstance(armyDefinitionType);
                SetMember(armyDefinition, "Commander", commanderReference);
                SetMember(armyDefinition, "Troops", troopList);
                var armyValid = Convert.ToBoolean(InvokeStaticCompatible(
                    validatorType, "IsValidArmy", armyDefinition, evidence.FactionLookup));
                if (!armyValid)
                    throw new FixtureRuntimeException(
                        "army_validation_failed", "BattlegroundsArmyValidator rejected the fixture army.");

                var armyReference = Activator.CreateInstance(armyReferenceType);
                SetMember(armyReference, "Faction", factionIndex);
                SetMember(armyReference, "Commander", commanderReference);
                SetMember(armyReference, "Troops", troopReferences);
                result.Add(new FixtureResolvedTeam
                {
                    Side = teamJson["side"].Value<string>(),
                    Name = teamJson["name"].Value<string>(),
                    FactionIndex = factionIndex,
                    CommanderName = commanderName,
                    SpawnpointIds = spawnpoints,
                    TroopFactionIndices = troopFactionIndices,
                    TroopUnitIndices = troopUnitIndices,
                    TroopSizes = troopSizes,
                    TroopUpgradeTypes = troopUpgradeTypes,
                    ArmyReference = armyReference,
                    ArmyValid = true
                });
            }
            return result.ToArray();
        }

        private static bool ValidateFixtureSpawnpoints(
            FixtureResolvedTeam[] teams,
            FixtureResolvedMap map)
        {
            if (teams == null || teams.Length != 2 || map == null) return false;
            return teams[0].SpawnpointIds.All(index => index >= 0 && index < map.AttackerSpawnpoints) &&
                   teams[1].SpawnpointIds.All(index => index >= 0 && index < map.DefenderSpawnpoints);
        }

        private static string FixtureUpgradeRuntimeName(string value)
        {
            switch (value)
            {
                case "vanilla": return "Vanilla";
                case "upgraded": return "Upgraded";
                case "super_upgraded": return "SuperUpgraded";
                case "arcana_upgraded": return "ArcanaUpgraded";
                case "creation_upgraded": return "CreationUpgraded";
                case "order_upgraded": return "OrderUpgraded";
                default: throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Unsupported troop upgrade type: " + value);
            }
        }

        private static bool DefinitionAvailable(
            object definition,
            object selectedContentProfile,
            object addonManager)
        {
            if (definition == null || selectedContentProfile == null || addonManager == null)
                return false;
            var contentProfile = ProbeTryMember(definition, "ContentProfile");
            var addonProfile = ProbeTryMember(definition, "AddonProfile");
            if (contentProfile == null || addonProfile == null) return false;

            var includedProfiles = InvokeStaticExtensionCompatible(
                "GetAllIncludedTypes", selectedContentProfile);
            if (includedProfiles == null ||
                !ProbeEnumerate(includedProfiles).Any(profile => Equals(profile, contentProfile)))
                return false;
            return Convert.ToBoolean(Invoke(addonProfile, "CanBeUsed", addonManager));
        }

        private static object InvokeStaticExtensionCompatible(string name, object argument)
        {
            foreach (var assembly in AppDomain.CurrentDomain.GetAssemblies())
            {
                Type[] types;
                try { types = assembly.GetTypes(); }
                catch (ReflectionTypeLoadException ex) { types = ex.Types.Where(type => type != null).ToArray(); }
                catch { continue; }
                foreach (var type in types)
                {
                    MethodInfo[] methods;
                    try
                    {
                        methods = type.GetMethods(
                            BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic);
                    }
                    catch { continue; }
                    foreach (var method in methods.Where(method =>
                                 method.Name == name && method.GetParameters().Length == 1))
                    {
                        var parameter = method.GetParameters()[0].ParameterType;
                        if (argument != null && !parameter.IsInstanceOfType(argument)) continue;
                        try { return method.Invoke(null, new[] { argument }); }
                        catch { }
                    }
                }
            }
            throw new FixtureRuntimeException(
                "runtime_binding_unavailable", "Runtime extension was unavailable: " + name);
        }

        private static object InvokeOutBooleanMethod(
            object target,
            string name,
            Type firstParameterType,
            object[] args)
        {
            var method = target.GetType().GetMethods(
                    BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                .SingleOrDefault(candidate =>
                {
                    if (candidate.Name != name) return false;
                    var parameters = candidate.GetParameters();
                    return parameters.Length == 2 &&
                           parameters[0].ParameterType == firstParameterType &&
                           parameters[1].ParameterType == typeof(bool).MakeByRefType();
                });
            if (method == null)
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Required out-bool method was unavailable: " + name);
            return method.Invoke(target, args);
        }

        private static object CreateCompatible(Type type, params object[] args)
        {
            foreach (var constructor in type.GetConstructors(
                         BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic))
            {
                var parameters = constructor.GetParameters();
                if (parameters.Length != args.Length) continue;
                if (!ParametersCompatible(parameters, args)) continue;
                return constructor.Invoke(args);
            }
            throw new FixtureRuntimeException(
                "runtime_binding_unavailable",
                "No compatible constructor was found for " + type.FullName);
        }

        private static object InvokeStaticCompatible(Type type, string name, params object[] args)
        {
            var methods = type.GetMethods(
                    BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic)
                .Where(method => method.Name == name && method.GetParameters().Length == args.Length)
                .ToArray();
            foreach (var method in methods)
            {
                if (ParametersCompatible(method.GetParameters(), args))
                    return method.Invoke(null, args);
            }
            throw new FixtureRuntimeException(
                "runtime_binding_unavailable",
                "No compatible static method was found: " + type.FullName + "." + name);
        }

        private static bool ParametersCompatible(ParameterInfo[] parameters, object[] args)
        {
            for (var index = 0; index < parameters.Length; index++)
            {
                if (args[index] == null)
                {
                    if (parameters[index].ParameterType.IsValueType &&
                        Nullable.GetUnderlyingType(parameters[index].ParameterType) == null)
                        return false;
                    continue;
                }
                var type = parameters[index].ParameterType;
                if (type.IsByRef) type = type.GetElementType();
                if (!type.IsInstanceOfType(args[index])) return false;
            }
            return true;
        }

        private FixtureAppliedRuntime ApplyFixtureState(
            IsolatedSimulationRecord record,
            FixtureProbeEvidence evidence)
        {
            if (record == null || evidence == null || evidence.ResolvedMap?.Map == null ||
                evidence.ResolvedTeams.Length != 2)
                throw new InvalidOperationException("Fixture setup is missing verified probe evidence.");
            if (!IsSimulationContextFrozen(record))
                throw new InvalidOperationException(
                    "Fixture destination lost its frozen server-only topology before setup.");

            var descriptor = evidence.Descriptor;
            var requestType = FindLoadedType(
                    "SongsOfConquest.Common.Battle.InitiateBattleCommand+Request")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "InitiateBattleCommand.Request is unavailable.");
            var battleMode = ParseRuntimeEnum(
                "SongsOfConquest.Common.BattleMode",
                descriptor.Mode["battle_mode"].Value<string>());
            var request = CreateCompatible(
                requestType,
                record.SimulationId,
                evidence.AdventureStateFactory,
                evidence.ResolvedTeams[0].ArmyReference,
                evidence.ResolvedTeams[1].ArmyReference,
                false,
                evidence.ResolvedMap.Map,
                battleMode);
            SetMember(request, "BattleLocation", descriptor.BattleLocation);
            SetMember(request, "IsQuickBattle", false);
            SetMember(request, "IsReplay", false);
            SetMember(request, "GameMode", ParseRuntimeEnum(
                "SongsOfConquest.Common.Game.GameMode", "Battle"));
            SetMember(request, "IsCampaign", false);
            SetMember(request, "BattleMode", battleMode);
            SetMember(request, "Map", evidence.ResolvedMap.Map);

            SetMember(GetMember(request, "AttackingTeam"), "_name", evidence.ResolvedTeams[0].Name);
            SetMember(GetMember(request, "DefendingTeam"), "_name", evidence.ResolvedTeams[1].Name);
            ApplyFixturePlacements(
                GetMember(request, "AttackingTroops"),
                GetMember(request, "AttackingPlacements"),
                evidence.ResolvedTeams[0].SpawnpointIds,
                "attacker");
            ApplyFixturePlacements(
                GetMember(request, "DefendingTroops"),
                GetMember(request, "DefendingPlacements"),
                evidence.ResolvedTeams[1].SpawnpointIds,
                "defender");

            var stateFactory = Invoke(
                evidence.BattleManager, "GetBattleStateFactory", record.SimulationId)
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Destination BattleStateFactory is unavailable.");
            var state = Invoke(
                stateFactory,
                "Create",
                GetMember(request, "BattleIdentifier"),
                0,
                GetMember(request, "AttackingTeam"),
                GetMember(request, "AttackingCommander"),
                GetMember(request, "AttackingTroops"),
                GetMember(request, "AttackingArtifacts"),
                GetMember(request, "AttackingResearch"),
                GetMember(request, "AttackingPlacements"),
                GetMember(request, "AttackingMapEntities"),
                GetMember(request, "AttackerPostBattleActions"),
                GetMember(request, "DefendingTeam"),
                GetMember(request, "DefendingCommander"),
                GetMember(request, "DefendingTroops"),
                GetMember(request, "DefendingArtifacts"),
                GetMember(request, "DefendingResearch"),
                GetMember(request, "DefendingPlacements"),
                GetMember(request, "DefendingMapEntities"),
                false,
                false,
                GetMember(request, "GameMode"),
                false,
                battleMode,
                evidence.ResolvedMap.Map);
            if (state == null)
                throw new FixtureRuntimeException(
                    "fixture_setup_failed", "BattleStateFactory returned null.");
            SetMember(state, "BattleIdentifier", record.SimulationId);
            SetMember(state, "InstanceRandomSeed", descriptor.BattleRandomSeed);
            SetMember(state, "Location", descriptor.BattleLocation);
            SetMember(state, "Surroundings", ResolveFixtureSurroundings(record, request));

            record.Battle.ReplaceStateObject(state, silent: false);
            record.Battle.SetBattleIdentifier(record.SimulationId);
            record.Battle.DisableBattleAi();
            record.Battle.RequireBattleAiOff();
            record.Battle.SetupFixtureQueue(evidence.BacteriaLookup);
            record.Battle.InvokeOnSetup();

            ProcessFixtureServerResponse(
                evidence.CommandProcessor,
                CreateCompatible(
                    FindLoadedType("SongsOfConquest.Common.Battle.InitiateBattleCommand+Response"),
                    record.SimulationId));
            foreach (var troopId in record.Battle.TroopIds())
            {
                ProcessFixtureServerRequest(
                    evidence.CommandProcessor,
                    CreateCompatible(
                        FindLoadedType(
                            "SongsOfConquest.Common.Battle.UpdateBattlePositionBacteriasCommand+Request"),
                        record.SimulationId,
                        troopId));
            }
            record.Battle.SortFixtureQueue(evidence.BacteriaLookup);
            foreach (var commanderId in record.Battle.CommanderIds())
            {
                ProcessFixtureServerRequest(
                    evidence.CommandProcessor,
                    CreateCompatible(
                        FindLoadedType(
                            "SongsOfConquest.Common.Battle.CommanderGenerateEssenceCommand+Request"),
                        record.SimulationId,
                        commanderId));
            }
            ProcessFixtureServerRequest(
                evidence.CommandProcessor,
                CreateCompatible(
                    FindLoadedType("SongsOfConquest.Common.Battle.TroopGenerateEssenceCommand+Request"),
                    record.SimulationId,
                    -1,
                    -1,
                    false));
            ProcessFixtureServerResponse(
                evidence.CommandProcessor,
                CreateCompatible(
                    FindLoadedType("SongsOfConquest.Common.Battle.StartBattleCommand+Response"),
                    record.SimulationId));

            record.Battle.RequireFixtureStateReadback(
                descriptor,
                evidence.ResolvedTeams);
            return record.Battle.ReadFixtureAppliedRuntime(evidence.ResolvedTeams);
        }

        private static void ApplyFixturePlacements(
            object troopsValue,
            object placementsValue,
            int[] spawnpoints,
            string side)
        {
            var troops = ProbeEnumerate(troopsValue).ToArray();
            var placements = ProbeEnumerate(placementsValue).ToArray();
            if (troops.Length != spawnpoints.Length || placements.Length != spawnpoints.Length)
                throw new FixtureRuntimeException(
                    "fixture_setup_failed", side + " factory army size did not match the descriptor.");
            for (var index = 0; index < spawnpoints.Length; index++)
            {
                SetMember(troops[index], "FormationIndex", spawnpoints[index]);
                SetMember(placements[index], "SpawnpointId", spawnpoints[index]);
                if (Convert.ToInt32(GetMember(placements[index], "TroopId")) !=
                    Convert.ToInt32(GetMember(troops[index], "Id")))
                    throw new FixtureRuntimeException(
                        "fixture_setup_failed", side + " placement did not retain its troop identity.");
            }
        }

        private static object ResolveFixtureSurroundings(
            IsolatedSimulationRecord record,
            object request)
        {
            var builderType = FindLoadedType(
                    "SongsOfConquest.Common.Battle.InitiateBattleCommand+ResponseBuilder")
                ?? throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "InitiateBattle response builder is unavailable.");
            var container = GetMember(record.SimulationContext, "Container");
            object builder;
            try { builder = ResolveFromZenject(container, builderType); }
            catch (Exception ex)
            {
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable",
                    "Could not resolve SoC's authoritative battle-surroundings builder.",
                    Unwrap(ex));
            }
            var method = builderType.GetMethods(
                    BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public)
                .SingleOrDefault(candidate =>
                    candidate.Name == "GetSurrounding" && candidate.GetParameters().Length == 1 &&
                    candidate.GetParameters()[0].ParameterType.IsInstanceOfType(request));
            if (method == null)
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Authoritative GetSurrounding binding is unavailable.");
            return method.Invoke(builder, new[] { request });
        }

        private static void ProcessFixtureServerRequest(object processor, object request)
        {
            if (request == null)
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Fixture server request type is unavailable.");
            Invoke(processor, "ProcessServerRequest", request);
        }

        private static void ProcessFixtureServerResponse(object processor, object response)
        {
            if (response == null)
                throw new FixtureRuntimeException(
                    "runtime_binding_unavailable", "Fixture server response type is unavailable.");
            var processType = ParseRuntimeEnum(
                "Lavapotion.Networking.Commands.ResponseProcessType", "ExecuteOnServer");
            Invoke(processor, "ProcessServerResponse", response, processType);
        }

        private object CreateFixture(JObject parameters)
        {
            var descriptor = ParseFixtureRequest(
                parameters,
                allowSimulationId: true,
                out var requestedId,
                out var requestedCreationToken);
            var evidence = ProbeFixtureRuntime(descriptor);
            if (!evidence.Compatible)
                return FixtureCreateFailure(
                    descriptor,
                    requestedId,
                    evidence.Reasons.FirstOrDefault() ?? "runtime_binding_unavailable");

            var source = evidence.LiveSource
                ?? throw new InvalidOperationException(
                    "A compatible fixture probe did not retain its live server BattleManager anchor.");
            var dispatchQueue = source.GetServerCommandDispatchQueue()
                ?? throw new InvalidOperationException(
                    "Could not resolve the shared server dispatch queue before fixture creation.");
            var outerQueueBaseline = CaptureDispatchQueueBaseline(dispatchQueue);
            var sourceCheckpoint = CaptureLiveSourceIsolationCheckpoint(source);
            var processRandom = UnityEngine.Random.state;
            IsolatedSimulationRecord record = null;
            var simulationId = requestedId;
            object receipt = null;
            var errors = new List<Exception>();
            var destinationPublished = false;
            try
            {
                var createParameters = new JObject
                {
                    ["simulation_id"] = simulationId,
                    ["creation_token"] = requestedCreationToken
                };

                var createResult = CreateIsolatedSimulation(
                    createParameters,
                    isolatedSource: null,
                    explicitSourceState: null,
                    independentOpaqueIdentityRoot: true,
                    explicitRootProvenance:
                        SimulationRootProvenance.QualificationFixture);
                var created = Convert.ToBoolean(ProbeTryMember(createResult, "created"));
                if (!created)
                {
                    var reason = Convert.ToString(ProbeTryMember(createResult, "reason"));
                    if (!string.Equals(reason, "no_spare_battlefield", StringComparison.Ordinal))
                        throw new InvalidOperationException(
                            "Fixture container creation returned unsupported failure reason: " + reason);
                    receipt = FixtureCreateFailure(descriptor, simulationId, reason);
                }
                else
                {
                    if (!_simulations.TryGetValue(simulationId, out record) || record == null)
                        throw new InvalidOperationException(
                            "Fixture container was published without an owned simulation record.");
                    if (record.RootProvenance !=
                        SimulationRootProvenance.QualificationFixture)
                    {
                        throw new InvalidOperationException(
                            "Fixture container was published without qualification-fixture provenance.");
                    }
                    destinationPublished = true;
                    var applied = RunSimulationTransaction(
                        record,
                        SimulationTransactionMode.CommitStateWithStagedRandom,
                        "fixture_create",
                        transaction =>
                        {
                            UnityEngine.Random.InitState(descriptor.UnityRandomSeed);
                            var result = ApplyFixtureState(record, evidence);
                            SettleSimulationAfterAction(record);
                            var capture = CaptureObservation(record.Battle);
                            transaction.StageRandom(UnityEngine.Random.state);
                            transaction.StageAnchor(capture);
                            transaction.MarkStateMutation();
                            return result;
                        });
                    receipt = FixtureExecutionReceipt(evidence, record, applied);
                }
            }
            catch (Exception ex)
            {
                errors.Add(ex);
            }

            if (errors.Count != 0 && destinationPublished && record != null)
            {
                try
                {
                    DestroyIsolatedSimulation(
                        OwnedSimulationDestroyParameters(record));
                    destinationPublished = false;
                }
                catch (Exception cleanupError)
                {
                    errors.Add(cleanupError);
                }
            }

            try
            {
                UnityEngine.Random.state = sourceCheckpoint.ProcessRandomState;
                var sourceAfter = CaptureLiveSourceIsolationCheckpoint(source);
                var difference = LiveSourceIsolationDifference(sourceCheckpoint, sourceAfter);
                if (difference != null) throw new InvalidOperationException(difference);
            }
            catch (Exception sourceError)
            {
                errors.Add(new InvalidOperationException(
                    "Fixture creation changed or could not prove the complete live source state.",
                    sourceError));
            }

            try
            {
                RestoreDispatchQueueBaseline(outerQueueBaseline);
            }
            catch (Exception queueError)
            {
                errors.Add(new InvalidOperationException(
                    "Fixture creation could not restore the shared dispatch queues exactly.",
                    queueError));
            }

            // A proof discovered after successful publication invalidates the result.
            // Destroy it, then make queue restoration the final SoC-facing operation.
            if (errors.Count != 0 && destinationPublished && record != null)
            {
                try
                {
                    DestroyIsolatedSimulation(
                        OwnedSimulationDestroyParameters(record));
                    destinationPublished = false;
                }
                catch (Exception cleanupError)
                {
                    errors.Add(cleanupError);
                }
                try
                {
                    UnityEngine.Random.state = sourceCheckpoint.ProcessRandomState;
                    var sourceAfterCleanup = CaptureLiveSourceIsolationCheckpoint(source);
                    var difference = LiveSourceIsolationDifference(sourceCheckpoint, sourceAfterCleanup);
                    if (difference != null) throw new InvalidOperationException(difference);
                }
                catch (Exception sourceError)
                {
                    errors.Add(sourceError);
                }
                try { RestoreDispatchQueueBaseline(outerQueueBaseline); }
                catch (Exception queueError) { errors.Add(queueError); }
            }

            UnityEngine.Random.state = processRandom;
            if (errors.Count == 1)
            {
                ExceptionDispatchInfo.Capture(errors[0]).Throw();
                throw new InvalidOperationException("Unreachable fixture creation failure.");
            }
            if (errors.Count > 1)
                throw new AggregateException(
                    "Fixture creation failed one or more atomic lifecycle proofs.", errors);
            return receipt;
        }

        private object FixtureCreateFailure(
            FixtureDescriptorRuntime descriptor,
            string simulationId,
            string reason)
        {
            return new
            {
                schema = FixtureExecutionSchema,
                created = false,
                reason,
                fixture_id = descriptor.FixtureId,
                fixture_descriptor_sha256 = descriptor.Digest,
                simulation_id = simulationId,
                qualification_required = true
            };
        }

        private object FixtureExecutionReceipt(
            FixtureProbeEvidence evidence,
            IsolatedSimulationRecord record,
            FixtureAppliedRuntime applied)
        {
            var descriptor = evidence.Descriptor;
            return new
            {
                schema = FixtureExecutionSchema,
                created = true,
                simulation_id = record.SimulationId,
                battle_identifier = record.SimulationId,
                fixture_id = descriptor.FixtureId,
                fixture_descriptor_sha256 = descriptor.Digest,
                runtime = evidence.RuntimeReceipt,
                backend = evidence.BackendReceipt,
                execution_backend = "isolated_server_only",
                map = evidence.ResolvedMap.Receipt,
                rng = new
                {
                    semantics = FixedHiddenRngExactReplay,
                    battle_rng_seed = descriptor.BattleRandomSeed,
                    unity_rng_seed = descriptor.UnityRandomSeed,
                    seed_application = "battle_seed_before_replace;unity_seed_sandboxed_for_full_setup"
                },
                setup_applied = new
                {
                    ready_state = "first_decision",
                    initial_essence = "normal_battle_generation",
                    built_in_ai = "disabled",
                    debug_cheats = "forbidden"
                },
                teams = Enumerable.Range(0, 2).Select(index => new
                {
                    side = index == 0 ? "attacker" : "defender",
                    team_id = applied.TeamIds[index],
                    name = applied.TeamNames[index],
                    faction_index = applied.TeamFactions[index],
                    commander_name = applied.CommanderNames[index],
                    troop_faction_indices = applied.TroopFactionIndices[index],
                    formation_spawnpoint_ids = applied.FormationSpawnpoints[index]
                }).ToArray(),
                server_only = true,
                renderer_created = false,
                context_frozen = IsSimulationContextFrozen(record),
                parent_subcontext_detached = record.ContextDetachedFromParentTicks,
                zenject_tick_detached = record.ContextRemovedFromTickableManager,
                zenject_late_tick_detached = record.ContextRemovedFromLateTickableManager,
                dispatch_queues_unchanged = true,
                source_live_unchanged = true,
                qualification_required = true
            };
        }

        private bool CanClaimIsolatedSimulation()
        {
            try
            {
                ResolveGameAndBattleManagers();
                var probeId = "socrl-cap-" + Guid.NewGuid().ToString("N").Substring(0, 8);
                return Convert.ToBoolean(Invoke(_serverBattleManager, "CanClaimBattlefield", probeId));
            }
            catch
            {
                return false;
            }
        }

        private object CreateIsolatedSimulation(JObject parameters)
        {
            return CreateIsolatedSimulation(
                parameters,
                isolatedSource: null,
                explicitSourceState: null,
                explicitRootProvenance: SimulationRootProvenance.LiveBattle);
        }

        private object CreateIsolatedSimulation(
            JObject parameters,
            IsolatedSimulationRecord isolatedSource = null,
            SnapshotRecord explicitSourceState = null,
            bool independentOpaqueIdentityRoot = false,
            SimulationRootProvenance explicitRootProvenance =
                SimulationRootProvenance.Unknown)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.create",
                "simulation_id",
                "creation_token");
            var creationToken = RequireSimulationCreationToken(
                parameters?["creation_token"], "battle.sim.create creation_token");
            var simulationId = RequireCallerSelectedSimulationIdentifier(
                parameters,
                "simulation_id",
                "battle.sim.create");
            var usesIsolatedSource = isolatedSource != null;
            SimulationRootProvenance destinationRootProvenance;
            BattleFacadeHandle source;
            object owningBattleManager;
            object parentServerContext;
            BattleStartUnitsSnapshot sourceBattleStartUnits;
            if (usesIsolatedSource)
            {
                if (explicitRootProvenance != SimulationRootProvenance.Unknown)
                    throw new ArgumentException(
                        "An isolated source must inherit root provenance; it cannot override it.",
                        nameof(explicitRootProvenance));
                if (explicitSourceState == null)
                    throw new ArgumentNullException(nameof(explicitSourceState));
                if (!_simulations.TryGetValue(
                        isolatedSource.SimulationId, out var registeredSource) ||
                    !ReferenceEquals(registeredSource, isolatedSource) ||
                    !isolatedSource.Ready ||
                    isolatedSource.Faulted ||
                    isolatedSource.Battle == null ||
                    !isolatedSource.BattlefieldClaimed ||
                    TryIsDisposed(isolatedSource.OwningServerBattleManager) != false ||
                    TryIsBattlefieldClaimed(
                        isolatedSource.OwningServerBattleManager,
                        isolatedSource.SimulationId) != true ||
                    !TryVerifySimulationContextFrozen(isolatedSource, out _))
                {
                    throw new InvalidOperationException(
                        "The isolated creation source is not an active, owned, frozen container.");
                }
                RequireCompleteSnapshotIntegrity(
                    explicitSourceState, "isolated simulation creation source");
                if (isolatedSource.RootProvenance ==
                        SimulationRootProvenance.Unknown ||
                    explicitSourceState.RootProvenance !=
                        isolatedSource.RootProvenance)
                {
                    throw new InvalidOperationException(
                        "The isolated creation source has missing or mismatched root provenance.");
                }
                destinationRootProvenance = isolatedSource.RootProvenance;
                if (explicitSourceState.HandleDomain != ResourceHandleDomain.EngineState ||
                    !string.Equals(
                        explicitSourceState.SimulationId,
                        isolatedSource.SimulationId,
                        StringComparison.Ordinal) ||
                    !ReferenceEquals(
                        explicitSourceState.OwningServerBattleManager,
                        isolatedSource.OwningServerBattleManager))
                {
                    throw new InvalidOperationException(
                        "The isolated creation source state has another owner or resource domain.");
                }
                source = isolatedSource.Battle;
                owningBattleManager = isolatedSource.OwningServerBattleManager;
                parentServerContext = isolatedSource.ParentServerContext
                    ?? throw new InvalidOperationException(
                        "The isolated creation source has no owning parent server Context.");
                sourceBattleStartUnits = source.CaptureEffectiveBattleStartUnits();
            }
            else
            {
                if (explicitSourceState != null)
                    throw new ArgumentException(
                        "An explicit source state requires an isolated source owner.",
                        nameof(explicitSourceState));
                if (explicitRootProvenance !=
                        SimulationRootProvenance.LiveBattle &&
                    explicitRootProvenance !=
                        SimulationRootProvenance.QualificationFixture)
                {
                    throw new InvalidOperationException(
                        "A live-source simulation requires explicit, known root provenance.");
                }
                destinationRootProvenance = explicitRootProvenance;
                ResolveGameAndBattleManagers();
                source = RequireBattle();
                owningBattleManager = _serverBattleManager
                    ?? throw new InvalidOperationException(
                        "No server BattleManager is bound for simulation creation.");
                var server = ProbeTryMember(_game, "server");
                parentServerContext = ProbeTryMember(server, "Context")
                    ?? throw new InvalidOperationException(
                        "Could not resolve the parent server Context before claiming an isolated simulation.");
                sourceBattleStartUnits = source.CaptureBattleStartUnits();
            }
            if (_simulationBackendFault != null)
            {
                if (ReferenceEquals(_faultedSimulationBattleManager, owningBattleManager))
                    throw new InvalidOperationException(
                        "Isolated-simulation backend is faulted for the current BattleManager and requires a scene/process reset: " +
                        _simulationBackendFault);
                if (!usesIsolatedSource)
                {
                    _faultedSimulationBattleManager = null;
                    _simulationBackendFault = null;
                }
            }
            var ownerDisposed = TryIsDisposed(owningBattleManager);
            if (ownerDisposed != false)
                throw new InvalidOperationException(
                    "Cannot create an isolated simulation from a disposed or unverifiable BattleManager.");

            var requestedIdIsSdk = IsExactSdkIdentifier(
                simulationId,
                ResourceHandleDomain.Simulation);
            var requestedCustomIdNeedsTombstone = !requestedIdIsSdk;
            var requestedSdkIdNeedsTombstone = requestedIdIsSdk;

            // Active ownership is authoritative even if an SDK tombstone was evicted.
            if (_simulations.ContainsKey(simulationId) ||
                (requestedSdkIdNeedsTombstone &&
                 _sdkSimulationTombstones.ContainsIdentifier(simulationId)) ||
                (requestedCustomIdNeedsTombstone &&
                 _issuedCustomSimulationIds.Contains(simulationId)))
                throw new InvalidOperationException(
                    "Simulation identifier has already been issued and cannot be reused.");
            if (requestedCustomIdNeedsTombstone &&
                _issuedCustomSimulationIds.Count >= MaxCustomSimulationIdTombstones)
                throw new InvalidOperationException(
                    "The process-lifetime custom simulation-id safety budget is exhausted; " +
                    "use the SDK CSPRNG simulation-id namespace instead.");
            if (requestedSdkIdNeedsTombstone)
            {
                _sdkSimulationTombstones.Touch(
                    simulationId,
                    SimulationHandleOwnerKey(simulationId),
                    ResourceHandleDomain.Simulation);
            }
            if (requestedCustomIdNeedsTombstone)
            {
                // Reserve before capacity probing. A delayed cleanup from a no-spare
                // attempt must never destroy a later resource created under the same ID.
                _issuedCustomSimulationIds.Add(simulationId);
            }

            // Claiming and initializing a server battlefield can enqueue responses on
            // the same process-wide dispatch queues used by the rendered battle. Take
            // the exact baseline before probing pool capacity and restore it on every
            // success/failure path.
            var dispatchQueue = source.GetServerCommandDispatchQueue();
            if (dispatchQueue == null)
                throw new InvalidOperationException(
                    "Could not resolve ServerCommandDispatchQueue before simulation creation.");
            var dispatchBaseline = CaptureDispatchQueueBaseline(dispatchQueue);

            var processRandomAtEntry = UnityEngine.Random.state;
            LiveSourceIsolationCheckpoint liveSourceCheckpoint = null;
            SnapshotRecord isolatedSourceCheckpoint = null;
            string sourceBattleIdentifier = null;
            string sourceSerialized = null;
            string sourceHash = null;
            BacteriaRuntimeSnapshot sourceBacteriaRuntime = null;
            var sourceRandomState = UnityEngine.Random.state;
            IsolatedSimulationRecord record = null;
            BattleFacadeHandle simulation = null;
            AuthoritativeOpaqueIdentityOwner pendingOpaqueIdentityAuthority = null;
            string clonedSerialized = null;
            string clonedHash = null;
            int disabledAiTeams = 0;
            var created = false;
            var noSpareBattlefield = false;
            var cleanupPerformed = false;
            var errors = new List<Exception>();
            try
            {
                if (usesIsolatedSource)
                {
                    isolatedSourceCheckpoint = CaptureSimulationCheckpoint(
                        isolatedSource, isolatedSource.UnityRandomState);
                    sourceBattleIdentifier = explicitSourceState.BattleIdentifier;
                    sourceSerialized = explicitSourceState.Serialized;
                    sourceHash = explicitSourceState.StateHash;
                    sourceBacteriaRuntime = explicitSourceState.SimulationBacteriaRuntime;
                    sourceRandomState = explicitSourceState.UnityRandomState;
                }
                else
                {
                    liveSourceCheckpoint = CaptureLiveSourceIsolationCheckpoint(source);
                    sourceBattleIdentifier = liveSourceCheckpoint.BattleIdentifier;
                    sourceSerialized = liveSourceCheckpoint.Serialized;
                    sourceHash = liveSourceCheckpoint.StateHash;
                    sourceBacteriaRuntime = liveSourceCheckpoint.BacteriaRuntime;
                    sourceRandomState = liveSourceCheckpoint.ProcessRandomState;
                }
                // Infrastructure/setup work may consume Unity's process-global RNG.
                // Sandbox it to the source cursor and restore that cursor before any
                // live-source proof or return.
                UnityEngine.Random.state = sourceRandomState;
                var canClaim = Convert.ToBoolean(
                    Invoke(owningBattleManager, "CanClaimBattlefield", simulationId));
                if (!canClaim)
                {
                    noSpareBattlefield = true;
                }
                else
                {
                    // Register ownership before ClaimBattlefield, the first operation
                    // that can consume a pooled container. Failed creations keep their
                    // tombstoned handle and diagnostics until release is proven.
                    record = new IsolatedSimulationRecord
                    {
                        SimulationId = simulationId,
                        CreationToken = creationToken,
                        RootProvenance = destinationRootProvenance,
                        SourceBattleIdentifier = sourceBattleIdentifier,
                        SourceStateHash = sourceHash,
                        OwningServerBattleManager = owningBattleManager,
                        ServerCommandDispatchQueue = dispatchQueue,
                        UnityRandomState = sourceRandomState,
                        CreatedUtc = DateTime.UtcNow,
                        LifecycleState = "creating",
                        OwnershipState = "not_attempted",
                        ParentServerContext = parentServerContext
                    };
                    _simulations.Add(simulationId, record);

                    record.ClaimAttempted = true;
                    record.OwnershipState = "ownership_unknown";
                    Invoke(owningBattleManager, "ClaimBattlefield", simulationId);
                    var claimedAfterCall = TryIsBattlefieldClaimed(owningBattleManager, simulationId);
                    if (claimedAfterCall != true)
                        throw new InvalidOperationException(
                            "BattleManager returned from ClaimBattlefield without positively confirming ownership of " +
                            simulationId + ".");
                    record.ClaimReturnedAndOwnershipConfirmed = true;
                    record.BattlefieldClaimed = true;
                    record.OwnershipState = "claimed";

                    var simulationContainer = Invoke(owningBattleManager, "GetContainer", simulationId);
                    record.SimulationContext = ProbeTryMember(simulationContainer, "Context");
                    if (record.SimulationContext == null)
                        throw new InvalidOperationException(
                            "Claimed isolated simulation did not expose its Context.");

                    record.TopologyMutationStarted = true;
                    EnsureParentSubContextDetached(record);

                    // Context.Initialize() directly registers with both Zenject tick
                    // lists in addition to the parent Context. Remove all three paths.
                    record.SimulationTickableManager = GetContextTickableManager(record.SimulationContext);
                    if (record.SimulationTickableManager == null)
                        throw new InvalidOperationException(
                            "Could not resolve the isolated simulation Context TickableManager.");
                    EnsureContextTickRegistrationDetached(record, late: false);
                    EnsureContextTickRegistrationDetached(record, late: true);

                    var serverFacade = Invoke(owningBattleManager, "GetServerFacade", simulationId);
                    if (serverFacade == null)
                        throw new InvalidOperationException(
                            "BattleManager claimed " + simulationId + " but returned no server facade.");

                    byte[] descendantContext = null;
                    OpaqueBattleIdentityRegistry destinationIdentityRegistry = null;
                    try
                    {
                        if (independentOpaqueIdentityRoot)
                        {
                            destinationIdentityRegistry =
                                new OpaqueBattleIdentityRegistry();
                        }
                        else
                        {
                            descendantContext =
                                CreateOpaqueIdentityDestinationContext(
                                    simulationId,
                                    creationToken);
                            destinationIdentityRegistry = usesIsolatedSource
                                ? explicitSourceState.OpaqueIdentityRegistrySnapshot
                                    ?.ForkDescendant(descendantContext)
                                : source.ForkOpaqueIdentityRegistry(
                                    descendantContext);
                            if (destinationIdentityRegistry == null)
                                throw new InvalidOperationException(
                                    "The source EngineState has no opaque identity registry.");
                        }
                        pendingOpaqueIdentityAuthority =
                            CreateIsolatedOpaqueIdentityAuthority(
                                owningBattleManager,
                                serverFacade,
                                simulationId,
                                destinationIdentityRegistry);
                        destinationIdentityRegistry = null;
                    }
                    finally
                    {
                        OpaqueBattleIdentityRegistry.WipeForOwner(
                            descendantContext);
                        if (destinationIdentityRegistry != null)
                            destinationIdentityRegistry.Dispose();
                    }

                    simulation = new BattleFacadeHandle(
                        serverFacade,
                        owningBattleManager,
                        sourceBattleStartUnits,
                        simulationId,
                        pendingOpaqueIdentityAuthority);
                    record.Battle = simulation;
                    pendingOpaqueIdentityAuthority = null;
                    var simulationDispatchQueue = simulation.GetServerCommandDispatchQueue();
                    if (!ReferenceEquals(dispatchQueue, simulationDispatchQueue))
                        throw new InvalidOperationException(
                            "The isolated facade did not use the live server's shared command dispatch queue.");

                    simulation.Deserialize(sourceSerialized);

                    // Deserialize copies the source battle identifier as part of JSON;
                    // restore the claimed manager key before issuing any command.
                    simulation.SetBattleIdentifier(simulationId);
                    disabledAiTeams = simulation.DisableBattleAi();
                    simulation.RestoreBacteriaRuntimeSnapshot(sourceBacteriaRuntime);

                    clonedSerialized = simulation.Serialize();
                    clonedHash = Sha256(clonedSerialized);

                    if (!TryVerifySimulationContextFrozen(record, out var topologyError))
                    {
                        PoisonSimulationBackend(
                            record,
                            "Simulation creation did not establish the complete freeze topology: " +
                            (topologyError ?? "unknown topology mismatch"));
                        throw new InvalidOperationException(
                            "Claimed simulation Context is not fully detached from Unity tick paths: " +
                            (topologyError ?? "unknown topology mismatch"));
                    }

                    record.LifecycleState = "prepared";
                    record.LastStepImmediateSerialized = clonedSerialized;
                    record.LastStepImmediateStateHash = clonedHash;
                    record.LastStepUtc = DateTime.UtcNow;
                    record.LastCommittedSerialized = clonedSerialized;
                    record.LastCommittedStateHash = clonedHash;
                    record.LastCommittedUtc = record.LastStepUtc;
                    record.LastCommittedOperation = "create";
                    created = true;
                }
            }
            catch (Exception ex)
            {
                if (liveSourceCheckpoint == null && isolatedSourceCheckpoint == null)
                    PoisonSimulationBackendForManager(
                        owningBattleManager,
                        "Simulation creation could not capture its initial complete source checkpoint: " +
                        Unwrap(ex).Message);
                errors.Add(ex);
            }

            if (errors.Count != 0 && record != null)
            {
                cleanupPerformed = true;
                record.Ready = false;
                record.LifecycleState = "cleanup_pending";
                record.LastLifecycleError = Unwrap(errors[0]).Message;
                try
                {
                    ReleaseIsolatedSimulationRecord(record, clearBacteriaRuntime: record.Battle != null);
                }
                catch (Exception cleanupError)
                {
                    record.LastLifecycleError =
                        "create=" + Unwrap(errors[0]).Message +
                        "; cleanup=" + Unwrap(cleanupError).Message;
                    errors.Add(cleanupError);
                }
            }

            if (liveSourceCheckpoint != null || isolatedSourceCheckpoint != null)
            {
                try
                {
                    UnityEngine.Random.state = sourceRandomState;
                    VerifySimulationCreationSourceUnchanged(
                        source,
                        liveSourceCheckpoint,
                        isolatedSource,
                        isolatedSourceCheckpoint);
                }
                catch (Exception sourceError)
                {
                    PoisonSimulationBackendForManager(
                        owningBattleManager,
                        "Simulation creation could not prove complete source isolation: " +
                        Unwrap(sourceError).Message);
                    errors.Add(new InvalidOperationException(
                        "Isolated simulation creation changed or could not verify its complete source state.",
                        sourceError));
                }
            }

            // A creation that reached a prepared claimed container but failed one of
            // the source/topology proofs must still be released before the final queue
            // restoration. Source materialization is deliberately before that restore:
            // the queue baseline must be the last SoC-facing operation in the RPC.
            if (errors.Count != 0 && record != null && !cleanupPerformed)
            {
                cleanupPerformed = true;
                record.Ready = false;
                record.LifecycleState = "cleanup_pending";
                record.LastLifecycleError = Unwrap(errors[0]).Message;
                try
                {
                    ReleaseIsolatedSimulationRecord(record, clearBacteriaRuntime: record.Battle != null);
                }
                catch (Exception cleanupError)
                {
                    record.LastLifecycleError =
                        "create=" + Unwrap(errors[0]).Message +
                        "; cleanup=" + Unwrap(cleanupError).Message;
                    errors.Add(cleanupError);
                }

                if (liveSourceCheckpoint != null || isolatedSourceCheckpoint != null)
                {
                    try
                    {
                        UnityEngine.Random.state = sourceRandomState;
                        VerifySimulationCreationSourceUnchanged(
                            source,
                            liveSourceCheckpoint,
                            isolatedSource,
                            isolatedSourceCheckpoint);
                    }
                    catch (Exception cleanupIsolationError)
                    {
                        PoisonSimulationBackendForManager(
                            owningBattleManager,
                            "Failed-creation cleanup could not prove complete source isolation: " +
                            Unwrap(cleanupIsolationError).Message);
                        errors.Add(cleanupIsolationError);
                    }
                }
            }

            // Suppress every response appended by source checkpointing, capacity
            // probing, claiming, initialization, source verification, and cleanup.
            var queueRestoreFailed = false;
            try
            {
                var suppressed = RestoreDispatchQueueBaseline(dispatchBaseline);
                if (record != null)
                {
                    record.LastSuppressedClientDispatchMessages = suppressed;
                    record.SuppressedClientDispatchMessages += suppressed;
                }
            }
            catch (Exception queueError)
            {
                queueRestoreFailed = true;
                PoisonSimulationBackendForManager(
                    owningBattleManager,
                    "Simulation creation could not restore the shared server dispatch queues: " +
                    Unwrap(queueError).Message);
                errors.Add(queueError);
            }

            // A queue failure discovered after an otherwise successful setup turns the
            // operation into a failed creation. Release it, re-prove source isolation,
            // then force one final exact queue restoration after every SoC-facing call.
            if (queueRestoreFailed)
            {
                if (record != null && !cleanupPerformed)
                {
                    cleanupPerformed = true;
                    record.Ready = false;
                    record.LifecycleState = "cleanup_pending";
                    record.LastLifecycleError = Unwrap(errors[0]).Message;
                    try
                    {
                        ReleaseIsolatedSimulationRecord(
                            record, clearBacteriaRuntime: record.Battle != null);
                    }
                    catch (Exception cleanupError)
                    {
                        errors.Add(cleanupError);
                    }

                    if (liveSourceCheckpoint != null || isolatedSourceCheckpoint != null)
                    {
                        try
                        {
                            UnityEngine.Random.state = sourceRandomState;
                            VerifySimulationCreationSourceUnchanged(
                                source,
                                liveSourceCheckpoint,
                                isolatedSource,
                                isolatedSourceCheckpoint);
                        }
                        catch (Exception cleanupIsolationError)
                        {
                            PoisonSimulationBackendForManager(
                                owningBattleManager,
                                "Queue-failure cleanup could not prove complete source isolation: " +
                                Unwrap(cleanupIsolationError).Message);
                            errors.Add(cleanupIsolationError);
                        }
                    }
                }

                try
                {
                    RestoreDispatchQueueBaseline(dispatchBaseline);
                }
                catch (Exception finalQueueError)
                {
                    PoisonSimulationBackendForManager(
                        owningBattleManager,
                        "Final failed-creation dispatch restoration did not match its baseline: " +
                        Unwrap(finalQueueError).Message);
                    errors.Add(finalQueueError);
                }
            }

            if (record != null &&
                string.Equals(record.OwnershipState, "released", StringComparison.Ordinal))
            {
                RemoveSimulationSnapshots(record.SimulationId);
                _simulations.Remove(record.SimulationId);
            }

            // Covers failures between registry-owner construction and publication to
            // the claimed record. Published owners are released with that authority.
            pendingOpaqueIdentityAuthority?.Dispose();

            isolatedSourceCheckpoint?.Dispose();

            UnityEngine.Random.state = processRandomAtEntry;
            if (errors.Count == 1)
            {
                ExceptionDispatchInfo.Capture(errors[0]).Throw();
                throw new InvalidOperationException("Unreachable simulation creation error path.");
            }
            if (errors.Count > 1)
                throw new AggregateException(
                    "Isolated simulation creation failed one or more atomic lifecycle proofs.",
                    errors);

            if (noSpareBattlefield)
            {
                return new
                {
                    schema = "soc-isolated-sim-create/0.4.4",
                    created = false,
                    simulation_id = simulationId,
                    reason = "no_spare_battlefield",
                    source_battle_identifier = sourceBattleIdentifier,
                    source_state_hash = sourceHash,
                    active_simulations = _simulations.Count
                };
            }

            if (!created || record == null || simulation == null)
                throw new InvalidOperationException(
                    "Simulation creation completed without a prepared claimed container.");

            record.Ready = true;
            record.LifecycleState = "active";
            record.LastLifecycleError = null;
            return new
            {
                schema = "soc-isolated-sim-create/0.4.4",
                created = true,
                simulation_id = simulationId,
                simulation_battle_identifier = simulationId,
                source_battle_identifier = sourceBattleIdentifier,
                source_state_hash = sourceHash,
                simulation_state_hash = clonedHash,
                source_unchanged = true,
                ai_disabled_teams = disabledAiTeams,
                server_only = true,
                renderer_attached = false,
                context_frozen = true,
                parent_subcontext_detached = record.ContextDetachedFromParentTicks,
                zenject_tick_detached = record.ContextRemovedFromTickableManager,
                zenject_late_tick_detached = record.ContextRemovedFromLateTickableManager,
                simulation_backend = "claimed-server-battle-container"
            };
        }

        private void VerifySimulationCreationSourceUnchanged(
            BattleFacadeHandle source,
            LiveSourceIsolationCheckpoint liveBefore,
            IsolatedSimulationRecord isolatedSource,
            SnapshotRecord isolatedBefore)
        {
            if (isolatedSource == null)
            {
                var liveAfter = CaptureLiveSourceIsolationCheckpoint(source);
                var difference = LiveSourceIsolationDifference(liveBefore, liveAfter);
                if (difference != null)
                    throw new InvalidOperationException(difference);
                return;
            }

            if (isolatedBefore == null ||
                !_simulations.TryGetValue(
                    isolatedSource.SimulationId, out var registeredSource) ||
                !ReferenceEquals(registeredSource, isolatedSource) ||
                !isolatedSource.Ready ||
                isolatedSource.Faulted ||
                isolatedSource.Battle == null ||
                !isolatedSource.BattlefieldClaimed ||
                TryIsDisposed(isolatedSource.OwningServerBattleManager) != false ||
                TryIsBattlefieldClaimed(
                    isolatedSource.OwningServerBattleManager,
                    isolatedSource.SimulationId) != true ||
                !TryVerifySimulationContextFrozen(isolatedSource, out _))
            {
                throw new InvalidOperationException(
                    "The isolated simulation creation source lost active ownership or freeze topology.");
            }

            using (var isolatedAfter = CaptureSimulationCheckpoint(
                       isolatedSource,
                       isolatedBefore.UnityRandomState))
            {
                RequireExactEngineStateEquality(
                    isolatedBefore,
                    isolatedAfter,
                    "Isolated simulation creation changed its source simulation.");
            }
            if (!isolatedSource.UnityRandomState.Equals(isolatedBefore.UnityRandomState))
                throw new InvalidOperationException(
                    "Isolated simulation creation changed its source RNG cursor.");
        }

        private object DestroyIsolatedSimulation(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.destroy",
                "simulation_id",
                "expected_creation_token");
            var simulationId = RequireSimulationId(parameters);
            var expectedCreationToken = RequireSimulationCreationToken(
                parameters?["expected_creation_token"],
                "battle.sim.destroy expected_creation_token");
            if (!_simulations.TryGetValue(simulationId, out var record))
            {
                var sdkAlreadyAbsent = IsExactSdkIdentifier(
                                           simulationId,
                                           ResourceHandleDomain.Simulation) &&
                                       _sdkSimulationTombstones.TryAcknowledgeAbsent(
                                           simulationId,
                                           SimulationHandleOwnerKey(simulationId),
                                           ResourceHandleDomain.Simulation);
                var reason = sdkAlreadyAbsent ||
                             _issuedCustomSimulationIds.Contains(simulationId)
                    ? "already_absent"
                    : "not_found";
                return new
                {
                    schema = "soc-isolated-sim-destroy/0.4.4",
                    simulation_id = simulationId,
                    destroyed = false,
                    reason
                };
            }
            if (!SimulationCreationTokensEqual(
                    record.CreationToken, expectedCreationToken))
            {
                // A simulation identifier is only an address, not proof that this
                // caller created the active resource.  Fail before inspecting or
                // touching the foreign container so collision rollback is safe.
                return new
                {
                    schema = "soc-isolated-sim-destroy/0.4.4",
                    simulation_id = simulationId,
                    destroyed = false,
                    reason = "ownership_mismatch"
                };
            }
            // Lifecycle ownership is proven at this point. Decision ownership is a
            // separate, private authority and must be retired without trusting a
            // caller-supplied controller session.
            InvalidateDecisionAuthority(record.Battle);

            var dispatchQueue = record.ServerCommandDispatchQueue ??
                                record.Battle?.GetServerCommandDispatchQueue();
            if (dispatchQueue == null)
                throw new InvalidOperationException(
                    "Could not resolve ServerCommandDispatchQueue before simulation destruction; " +
                    "the claimed resource was not touched.");
            var dispatchBaseline = CaptureDispatchQueueBaseline(dispatchQueue);

            var processRandom = UnityEngine.Random.state;
            BattleFacadeHandle source = null;
            LiveSourceIsolationCheckpoint sourceBefore = null;
            var sourceCheckpointCaptured = false;
            var errors = new List<Exception>();
            try
            {
                source = TryGetBattle(out var live, out _) ? live : null;
                sourceBefore = CaptureLiveSourceIsolationCheckpoint(source);
                sourceCheckpointCaptured = true;
                if (sourceBefore != null)
                    processRandom = sourceBefore.ProcessRandomState;
            }
            catch (Exception sourceCaptureError)
            {
                record.Ready = false;
                PoisonSimulationBackend(
                    record,
                    "Simulation destroy could not capture its initial complete live-source checkpoint: " +
                    Unwrap(sourceCaptureError).Message);
                errors.Add(new InvalidOperationException(
                    "Could not capture the live-source checkpoint before simulation destruction; " +
                    "the claimed resource was not touched.",
                    sourceCaptureError));
            }

            var ownedSnapshots = _snapshots
                .Where(kv => string.Equals(kv.Value.SimulationId, simulationId, StringComparison.Ordinal))
                .Select(kv => kv.Key)
                .ToArray();

            if (errors.Count == 0 &&
                !FairAbortActiveFrameQualificationLeaseForSimulationDestroy(record))
            {
                errors.Add(new InvalidOperationException(
                    "Simulation destroy could not atomically clean its active frame qualification lease; " +
                    "the claimed container remains owned for a cleanup retry."));
            }

            if (errors.Count == 0)
            {
                try
                {
                    UnityEngine.Random.state = processRandom;
                    record.Ready = false;
                    record.LifecycleState = "cleanup_pending";
                    ReleaseIsolatedSimulationRecord(record, clearBacteriaRuntime: record.Battle != null);
                }
                catch (Exception ex)
                {
                    record.LastLifecycleError = Unwrap(ex).Message;
                    errors.Add(ex);
                }
            }

            if (sourceCheckpointCaptured)
            {
                try
                {
                    UnityEngine.Random.state = processRandom;
                    var sourceAfter = CaptureLiveSourceIsolationCheckpoint(source);
                    var difference = LiveSourceIsolationDifference(sourceBefore, sourceAfter);
                    if (difference != null)
                        throw new InvalidOperationException(difference);
                }
                catch (Exception ex)
                {
                    PoisonSimulationBackend(
                        record,
                        "Simulation destroy could not prove complete live-source isolation: " +
                        Unwrap(ex).Message);
                    errors.Add(new InvalidOperationException(
                        "Simulation destroy changed or could not verify the complete live source state.",
                        ex));
                }
            }

            // Queue restoration is deliberately the final SoC-facing operation.
            try
            {
                var suppressed = RestoreDispatchQueueBaseline(dispatchBaseline);
                record.LastSuppressedClientDispatchMessages = suppressed;
                record.SuppressedClientDispatchMessages += suppressed;
            }
            catch (Exception queueError)
            {
                PoisonSimulationBackend(
                    record,
                    "Simulation destroy could not restore the shared server dispatch queues: " +
                    Unwrap(queueError).Message);
                errors.Add(queueError);
            }

            UnityEngine.Random.state = processRandom;
            if (errors.Count == 1)
            {
                ExceptionDispatchInfo.Capture(errors[0]).Throw();
                throw new InvalidOperationException("Unreachable simulation destroy error path.");
            }
            if (errors.Count > 1)
                throw new AggregateException(
                    "Simulation destruction failed one or more atomic lifecycle proofs.",
                    errors);

            ReleaseFairStochasticSimulationResources(simulationId);
            RemoveSimulationSnapshots(simulationId);
            _simulations.Remove(simulationId);
            if (IsExactSdkIdentifier(simulationId, ResourceHandleDomain.Simulation))
            {
                _sdkSimulationTombstones.Touch(
                    simulationId,
                    SimulationHandleOwnerKey(simulationId),
                    ResourceHandleDomain.Simulation);
            }

            return new
            {
                schema = "soc-isolated-sim-destroy/0.4.4",
                simulation_id = simulationId,
                destroyed = true,
                released_snapshots = ownedSnapshots.Length,
                source_unchanged = true,
                source_json_unchanged = true,
                source_bacteria_unchanged = true,
                source_rng_unchanged = true
            };
        }

        private void ReleaseIsolatedSimulationRecord(
            IsolatedSimulationRecord record,
            bool clearBacteriaRuntime)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));

            // A destroy can fail after UnclaimBattlefield has already returned the
            // container cleanly (for example while re-proving source isolation or
            // restoring the shared response queues).  Retrying that destroy must be
            // idempotent: the historical topology/unclaim flags describe work that
            // already succeeded and are not evidence of an unclean external release.
            if (record.CleanReleaseProven)
            {
                RetireAndDisposeOpaqueIdentityAuthority(record.Battle);
                record.Ready = false;
                record.BattlefieldClaimed = false;
                record.OwnershipState = "released";
                record.LifecycleState = "released";
                record.NoTouch = true;
                return;
            }

            record.Ready = false;
            record.LifecycleState = "cleanup_pending";
            if (record.OwningServerBattleManager == null)
            {
                PoisonSimulationBackend(
                    record,
                    "Simulation " + record.SimulationId +
                    " lost its owning BattleManager reference before cleanup.");
                throw new InvalidOperationException(
                    "Simulation " + record.SimulationId + " has no owning BattleManager for cleanup.");
            }

            // Reconcile the exact owning manager before touching a facade or Context.
            // Cached booleans are not authority: the scene may have disposed/rebound the
            // global manager since the simulation was created.
            var ownerDisposed = TryIsDisposed(record.OwningServerBattleManager);
            if (ownerDisposed == true)
            {
                RetireAndDisposeOpaqueIdentityAuthority(record.Battle);
                record.BattlefieldClaimed = false;
                record.OwnershipState = "owner_disposed";
                record.LifecycleState = "released";
                record.CleanReleaseProven = true;
                record.NoTouch = true;
                return;
            }
            if (ownerDisposed == null)
            {
                record.BattlefieldClaimed = false;
                record.OwnershipState = "ownership_unknown";
                record.LifecycleState = "ownership_unknown";
                record.NoTouch = true;
                PoisonSimulationBackend(
                    record,
                    "Simulation cleanup could not determine whether its owning BattleManager is disposed.");
                throw new InvalidOperationException(
                    "Could not establish whether the owning BattleManager is disposed; cleanup is no-touch and retryable.");
            }

            var claimedBeforeCleanup = TryIsBattlefieldClaimed(
                record.OwningServerBattleManager, record.SimulationId);
            if (claimedBeforeCleanup == null)
            {
                record.BattlefieldClaimed = false;
                record.OwnershipState = "ownership_unknown";
                record.LifecycleState = "ownership_unknown";
                record.NoTouch = true;
                PoisonSimulationBackend(
                    record,
                    "Simulation cleanup could not determine whether its battlefield remains claimed.");
                throw new InvalidOperationException(
                    "Could not establish simulation ownership before cleanup; no Context was touched.");
            }
            if (claimedBeforeCleanup == false)
            {
                record.BattlefieldClaimed = false;
                record.NoTouch = true;
                if (record.ClaimAttempted &&
                    !record.ClaimReturnedAndOwnershipConfirmed &&
                    !record.UnclaimAttempted)
                {
                    // Server BattleManager.Spawn may create/dequeue a pooled container
                    // before ClaimBattlefield adds its active-registry key. An exception
                    // in that interval leaves IsClaimed=false without proving that the
                    // container was returned or its Context topology remained tracked.
                    record.OwnershipState = "ownership_unknown";
                    record.LifecycleState = "ownership_unknown";
                    PoisonSimulationBackend(
                        record,
                        "ClaimBattlefield started but never returned with positively confirmed ownership; " +
                        "IsClaimed=false cannot prove clean pool or Context ownership.");
                    throw new InvalidOperationException(
                        "Simulation claim failed before ownership could be confirmed. The possibly consumed " +
                        "container is no-touch and the current manager is faulted until reset.");
                }
                if (record.UnclaimAttempted || record.TopologyMutationStarted)
                {
                    RetireAndDisposeOpaqueIdentityAuthority(record.Battle);
                    record.OwnershipState = "released_unclean";
                    record.LifecycleState = "released_unclean";
                    PoisonSimulationBackend(
                        record,
                        "The simulation container disappeared from its owner before clean release could be proven.");
                    throw new InvalidOperationException(
                        "Simulation container is no longer claimed, but clean pool return was not proven. " +
                        "The current simulation backend is faulted until reset.");
                }

                RetireAndDisposeOpaqueIdentityAuthority(record.Battle);
                record.OwnershipState = "released";
                record.LifecycleState = "released";
                record.CleanReleaseProven = true;
                return;
            }

            record.BattlefieldClaimed = true;
            record.OwnershipState = "claimed";
            record.NoTouch = false;

            if (record.TopologyMutationStarted)
            {
                try
                {
                    HydrateClaimedSimulationLifecycle(record);
                }
                catch (Exception hydrationError)
                {
                    record.NoTouch = true;
                    PoisonSimulationBackend(
                        record,
                        "Claimed simulation lifecycle topology could not be resolved for cleanup: " +
                        Unwrap(hydrationError).Message);
                    throw new InvalidOperationException(
                        "Claimed simulation lifecycle topology is unavailable; cleanup is no-touch and the " +
                        "current manager is faulted until reset.",
                        hydrationError);
                }
                if (TryIsDisposed(record.SimulationContext) != false)
                {
                    record.OwnershipState = "ownership_unknown";
                    record.LifecycleState = "ownership_unknown";
                    record.NoTouch = true;
                    PoisonSimulationBackend(
                        record,
                        "Claimed simulation Context was disposed or could not be verified before cleanup.");
                    throw new InvalidOperationException(
                        "Claimed simulation Context is disposed or unverifiable; refusing to mutate it.");
                }

                // Normalize the Context back to a fully frozen state before clearing
                // runtime-only systems. No automatic frame route may execute between
                // cleanup and the atomic registration+Unclaim sequence.
                try
                {
                    EnsureParentSubContextDetached(record);
                    EnsureContextTickRegistrationDetached(record, late: false);
                    EnsureContextTickRegistrationDetached(record, late: true);
                    if (clearBacteriaRuntime && record.Battle != null)
                        record.Battle.ClearBacteriaRuntimeForPool(record.SimulationId);
                }
                catch (Exception normalizationError)
                {
                    var refreezeError = TryRefreezeSimulationContext(record);
                    if (refreezeError != null)
                    {
                        PoisonSimulationBackend(
                            record,
                            "Simulation cleanup normalization failed and the claimed Context could not be refrozen: " +
                            Unwrap(refreezeError).Message);
                        throw new AggregateException(
                            "Failed to normalize a claimed simulation before pool return and failed to refreeze it.",
                            normalizationError, refreezeError);
                    }
                    PoisonSimulationBackend(
                        record,
                        "Simulation cleanup normalization failed; the still-claimed Context was refrozen " +
                        "for explicit cleanup retry, but new claims are disabled to prevent pool exhaustion: " +
                        Unwrap(normalizationError).Message);
                    throw new InvalidOperationException(
                        "Failed to normalize the claimed simulation before pool return; its Context was refrozen " +
                        "for retry and the current manager is faulted until reset.",
                        normalizationError);
                }

                try
                {
                    EnsureContextTickRegistrationRegistered(record, late: false);
                    EnsureContextTickRegistrationRegistered(record, late: true);
                    EnsureParentSubContextRegistered(record);
                }
                catch (Exception restoreError)
                {
                    var refreezeError = TryRefreezeSimulationContext(record);
                    if (refreezeError != null)
                    {
                        PoisonSimulationBackend(
                            record,
                            "Pool-return topology restoration failed and the claimed Context could not be refrozen: " +
                            Unwrap(refreezeError).Message);
                        throw new AggregateException(
                            "Failed to restore a simulation Context for pool return and failed to refreeze it.",
                            restoreError, refreezeError);
                    }
                    PoisonSimulationBackend(
                        record,
                        "Pool-return topology restoration failed; the still-claimed Context was refrozen " +
                        "for explicit cleanup retry, but new claims are disabled to prevent pool exhaustion: " +
                        Unwrap(restoreError).Message);
                    throw new InvalidOperationException(
                        "Failed to restore simulation Context registrations before pool return; the Context was " +
                        "refrozen for retry and the current manager is faulted until reset.",
                        restoreError);
                }
            }

            Exception unclaimError = null;
            record.UnclaimAttempted = true;
            try
            {
                Invoke(record.OwningServerBattleManager, "UnclaimBattlefield", record.SimulationId);
            }
            catch (Exception ex)
            {
                unclaimError = ex;
            }

            var claimedAfterCleanup = TryIsBattlefieldClaimed(
                record.OwningServerBattleManager, record.SimulationId);
            if (unclaimError == null && claimedAfterCleanup == false)
            {
                RetireAndDisposeOpaqueIdentityAuthority(record.Battle);
                record.BattlefieldClaimed = false;
                record.OwnershipState = "released";
                record.LifecycleState = "released";
                record.CleanReleaseProven = true;
                record.NoTouch = true;
                record.LastLifecycleError = null;
                return;
            }

            if (claimedAfterCleanup == true)
            {
                record.BattlefieldClaimed = true;
                record.OwnershipState = "claimed";
                record.NoTouch = false;
                var refreezeError = record.TopologyMutationStarted
                    ? TryRefreezeSimulationContext(record)
                    : null;
                var retainedError = unclaimError ?? new InvalidOperationException(
                    "BattleManager still reports the simulation as claimed after UnclaimBattlefield returned.");
                if (refreezeError != null)
                {
                    PoisonSimulationBackend(
                        record,
                        "Unclaim failed while ownership was retained and the claimed Context could not be refrozen: " +
                        Unwrap(refreezeError).Message);
                    throw new AggregateException(
                        "Failed to unclaim an isolated simulation and failed to refreeze its still-owned Context.",
                        retainedError, refreezeError);
                }
                PoisonSimulationBackend(
                    record,
                    "Unclaim failed while ownership was retained; the Context was refrozen for explicit cleanup " +
                    "retry, but new claims are disabled to prevent claimed-container accumulation: " +
                    Unwrap(retainedError).Message);
                throw new InvalidOperationException(
                    "Failed to unclaim isolated simulation battlefield " + record.SimulationId +
                    "; ownership was retained, the Context was refrozen for retry, and the current manager is " +
                    "faulted until reset.",
                    retainedError);
            }

            // SoC removes the active key and enqueues the container *before*
            // BattleFacade.Clear(). If Unclaim throws and IsClaimed is false, that
            // container may already be dirty in the shared pool. Never certify or touch
            // it again; poison this manager's simulation backend and retain diagnostics.
            record.BattlefieldClaimed = false;
            record.NoTouch = true;
            if (claimedAfterCleanup == false)
            {
                RetireAndDisposeOpaqueIdentityAuthority(record.Battle);
                record.OwnershipState = "released_unclean";
                record.LifecycleState = "released_unclean";
                PoisonSimulationBackend(
                    record,
                    "UnclaimBattlefield failed after the container left the active registry: " +
                    Unwrap(unclaimError).Message);
                throw new InvalidOperationException(
                    "UnclaimBattlefield failed after pooling the simulation container; clean pool state is unproven.",
                    unclaimError);
            }

            record.OwnershipState = "ownership_unknown";
            record.LifecycleState = "ownership_unknown";
            PoisonSimulationBackend(
                record,
                "Ownership became unknowable after UnclaimBattlefield: " +
                (unclaimError == null ? "post-call ownership probe failed" : Unwrap(unclaimError).Message));
            throw new InvalidOperationException(
                "Simulation ownership is unknown after UnclaimBattlefield; the Context was not touched again.",
                unclaimError);
        }

        private void HydrateClaimedSimulationLifecycle(IsolatedSimulationRecord record)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            if (record.SimulationContext == null)
            {
                var container = Invoke(
                    record.OwningServerBattleManager, "GetContainer", record.SimulationId);
                record.SimulationContext = ProbeTryMember(container, "Context")
                    ?? throw new InvalidOperationException(
                        "Claimed simulation container did not expose its Context during cleanup.");
            }
            if (record.SimulationTickableManager == null)
            {
                record.SimulationTickableManager = GetContextTickableManager(record.SimulationContext)
                    ?? throw new InvalidOperationException(
                        "Claimed simulation Context did not expose its TickableManager during cleanup.");
            }
        }

        private void PoisonSimulationBackend(IsolatedSimulationRecord record, string reason)
        {
            PoisonSimulationBackendForManager(record?.OwningServerBattleManager, reason, record);
        }

        private void PoisonSimulationBackendForManager(
            object owningManager,
            string reason,
            IsolatedSimulationRecord fallbackRecord = null)
        {
            _faultedSimulationBattleManager = owningManager;
            _simulationBackendFault = string.IsNullOrWhiteSpace(reason)
                ? "unknown simulation backend fault"
                : reason;
            var affectedRecords = owningManager == null
                ? (fallbackRecord == null
                    ? Array.Empty<IsolatedSimulationRecord>()
                    : new[] { fallbackRecord })
                : _simulations.Values
                    .Where(candidate => ReferenceEquals(candidate.OwningServerBattleManager, owningManager))
                    .ToArray();
            foreach (var affected in affectedRecords)
            {
                affected.Ready = false;
                affected.Faulted = true;
                affected.FaultReason = _simulationBackendFault;
                affected.LastLifecycleError = _simulationBackendFault;
                if (string.Equals(affected.LifecycleState, "active", StringComparison.Ordinal))
                    affected.LifecycleState = "backend_faulted";
            }
        }

        internal void PrepareForBattleManagerDisposal(object battleManager)
        {
            if (battleManager == null) return;
            var ownedRecords = _simulations.Values
                .Where(record => ReferenceEquals(record.OwningServerBattleManager, battleManager))
                .ToArray();
            foreach (var record in ownedRecords)
            {
                record.Ready = false;
                record.LifecycleState = "owner_disposing";

                // Context.Dispose removes itself from TickableManager. A CombatGod
                // simulation normally holds a removed tombstone (or no TaskInfo after a
                // frame), which would make Zenject assert during scene teardown. Restore
                // every known, still-live Context owned by this manager before disposal
                // begins. At this exact hook the manager is synchronously destroying its
                // active *and* inactive pools, so even an ownership-unknown pooled Context
                // may be thawed safely to make Context.Dispose's Remove/RemoveLate valid.
                var preparationErrors = new List<Exception>();
                if (record.TopologyMutationStarted)
                {
                    if (record.SimulationContext == null)
                    {
                        try { HydrateClaimedSimulationLifecycle(record); }
                        catch (Exception ex) { preparationErrors.Add(ex); }
                    }

                    if (record.SimulationContext != null && TryIsDisposed(record.SimulationContext) != true)
                    {
                        if (record.SimulationTickableManager == null)
                            record.SimulationTickableManager = GetContextTickableManager(record.SimulationContext);
                        try { EnsureContextTickRegistrationRegistered(record, late: false); }
                        catch (Exception ex) { preparationErrors.Add(ex); }
                        try { EnsureContextTickRegistrationRegistered(record, late: true); }
                        catch (Exception ex) { preparationErrors.Add(ex); }
                        try { EnsureParentSubContextRegistered(record); }
                        catch (Exception ex) { preparationErrors.Add(ex); }
                    }
                }

                record.NoTouch = true;
                record.OwnershipState = "owner_disposing";
                if (preparationErrors.Count != 0)
                {
                    var error = preparationErrors.Count == 1
                        ? preparationErrors[0]
                        : new AggregateException(
                            "Multiple simulation Context routes could not be restored before owner disposal.",
                            preparationErrors);
                    record.Faulted = true;
                    record.FaultReason = "Owner-disposal preparation failed: " + Unwrap(error).Message;
                    record.LastLifecycleError = record.FaultReason;
                }
            }
        }

        internal void CompleteBattleManagerDisposal(object battleManager, Exception disposalError)
        {
            if (battleManager == null) return;
            var ownedRecords = _simulations.Values
                .Where(record => ReferenceEquals(record.OwningServerBattleManager, battleManager))
                .ToArray();
            var ownedSnapshots = _snapshots
                .Where(kv => ReferenceEquals(kv.Value.OwningServerBattleManager, battleManager))
                .ToArray();

            var disposed = TryIsDisposed(battleManager);
            if (disposalError == null && disposed == true)
            {
                var cleanupErrors = new List<Exception>();
                foreach (var record in ownedRecords)
                {
                    record.BattlefieldClaimed = false;
                    record.OwnershipState = "owner_disposed";
                    record.LifecycleState = "released";
                    try
                    {
                        ReleaseFairStochasticSimulationResources(record.SimulationId);
                    }
                    catch (Exception ex) { cleanupErrors.Add(ex); }
                    try { RemoveSimulationSnapshots(record.SimulationId); }
                    catch (Exception ex) { cleanupErrors.Add(ex); }
                    try { RetireAndDisposeOpaqueIdentityAuthority(record.Battle); }
                    catch (Exception ex) { cleanupErrors.Add(ex); }
                    _simulations.Remove(record.SimulationId);
                    try
                    {
                        if (IsExactSdkIdentifier(
                                record.SimulationId,
                                ResourceHandleDomain.Simulation))
                        {
                            _sdkSimulationTombstones.Touch(
                                record.SimulationId,
                                SimulationHandleOwnerKey(record.SimulationId),
                                ResourceHandleDomain.Simulation);
                        }
                    }
                    catch (Exception ex) { cleanupErrors.Add(ex); }
                }
                foreach (var ownedSnapshot in ownedSnapshots)
                {
                    // Simulation-owned handles were removed above. Any remaining
                    // record is a live legacy handle whose final release ack may have
                    // been lost during scene teardown.
                    if (!_snapshots.TryGetValue(ownedSnapshot.Key, out var remaining))
                        continue;
                    try
                    {
                        if (remaining.HandleDomain == ResourceHandleDomain.LegacySnapshot &&
                            string.IsNullOrWhiteSpace(remaining.SimulationId) &&
                            IsExactSdkIdentifier(
                                ownedSnapshot.Key,
                                ResourceHandleDomain.LegacySnapshot))
                        {
                            _sdkSnapshotTombstones.Touch(
                                ownedSnapshot.Key,
                                remaining.OwnerKey,
                                ResourceHandleDomain.LegacySnapshot);
                        }
                    }
                    catch (Exception ex)
                    {
                        cleanupErrors.Add(ex);
                    }
                    finally
                    {
                        _snapshots.Remove(ownedSnapshot.Key);
                        try { remaining.Dispose(); }
                        catch (Exception ex) { cleanupErrors.Add(ex); }
                    }
                }
                try { ReleaseLiveOpaqueIdentityAuthoritiesForManager(battleManager); }
                catch (Exception ex) { cleanupErrors.Add(ex); }
                if (ReferenceEquals(_serverBattleManager, battleManager) ||
                    ReferenceEquals(_cachedLiveBattleManager, battleManager))
                    InvalidateBindings();
                if (cleanupErrors.Count != 0)
                    throw new AggregateException(
                        "BattleManager disposal completed, but bridge-owned resource cleanup reported errors.",
                        cleanupErrors);
                return;
            }

            if (ownedRecords.Length == 0) return;

            var reason = "BattleManager disposal did not complete safely" +
                         (disposalError == null ? "." : ": " + Unwrap(disposalError).Message);
            _faultedSimulationBattleManager = battleManager;
            _simulationBackendFault = reason;
            foreach (var record in ownedRecords)
            {
                record.Ready = false;
                var stillClaimed = TryIsBattlefieldClaimed(battleManager, record.SimulationId);
                Exception refreezeError = null;
                if (stillClaimed == true && record.SimulationContext != null &&
                    TryIsDisposed(record.SimulationContext) == false)
                {
                    refreezeError = TryRefreezeSimulationContext(record);
                }
                record.BattlefieldClaimed = stillClaimed == true;
                record.NoTouch = true;
                record.OwnershipState = stillClaimed == true
                    ? "owner_disposal_failed_claimed"
                    : "owner_disposal_failed";
                record.LifecycleState = "owner_disposal_failed";
                record.Faulted = true;
                record.FaultReason = refreezeError == null
                    ? reason
                    : reason + "; refreeze failed: " + Unwrap(refreezeError).Message;
                record.LastLifecycleError = record.FaultReason;
            }
        }

        private void RemoveSimulationSnapshots(string simulationId)
        {
            var owned = _snapshots
                .Where(kv => string.Equals(kv.Value.SimulationId, simulationId, StringComparison.Ordinal))
                .ToArray();
            var cleanupErrors = new List<Exception>();
            foreach (var item in owned)
            {
                try
                {
                    if (item.Value.HandleDomain == ResourceHandleDomain.EngineState &&
                        IsExactSdkIdentifier(item.Key, ResourceHandleDomain.EngineState))
                    {
                        _sdkEngineStateTombstones.Touch(
                            item.Key,
                            item.Value.OwnerKey,
                            ResourceHandleDomain.EngineState);
                    }
                    else if (item.Value.HandleDomain == ResourceHandleDomain.LegacySnapshot &&
                             IsExactSdkIdentifier(
                                 item.Key,
                                 ResourceHandleDomain.LegacySnapshot))
                    {
                        _sdkSnapshotTombstones.Touch(
                            item.Key,
                            item.Value.OwnerKey,
                            ResourceHandleDomain.LegacySnapshot);
                    }
                    else
                    {
                        throw new InvalidOperationException(
                            "A public simulation snapshot had an invalid resource domain or SDK namespace.");
                    }
                }
                catch (Exception ex) { cleanupErrors.Add(ex); }
            }
            foreach (var item in owned)
            {
                if (_snapshots.TryGetValue(item.Key, out var snapshot))
                {
                    _snapshots.Remove(item.Key);
                    try { snapshot.Dispose(); }
                    catch (Exception ex) { cleanupErrors.Add(ex); }
                }
            }
            if (cleanupErrors.Count != 0)
                throw new AggregateException(
                    "Simulation snapshot release completed with invalid owned-resource metadata.",
                    cleanupErrors);
        }

        private object ListIsolatedSimulations()
        {
            return new
            {
                schema = "soc-isolated-sim-list/0.4.4",
                count = _simulations.Count,
                backend_fault = _simulationBackendFault,
                simulations = _simulations.Values
                    .OrderBy(x => x.CreatedUtc)
                    .Select(DescribeSimulationRecord)
                    .ToArray()
            };
        }

        private object DescribeSimulationRecord(IsolatedSimulationRecord record)
        {
            var safeToInspect = CanSafelyInspectSimulation(record);
            var topologyError = default(string);
            var structurallyFrozen = safeToInspect &&
                                     TryVerifySimulationContextFrozen(record, out topologyError);
            bool? active = null;
            bool? finalized = null;

            return new
            {
                simulation_id = record.SimulationId,
                lifecycle_state = record.LifecycleState,
                ownership_state = record.OwnershipState,
                ready = record.Ready,
                battlefield_claimed = record.BattlefieldClaimed,
                no_touch = record.NoTouch,
                faulted = record.Faulted,
                fault_reason = record.FaultReason,
                last_lifecycle_error = record.LastLifecycleError,
                source_battle_identifier = record.SourceBattleIdentifier,
                source_state_hash = record.SourceStateHash,
                state_hash = record.LastCommittedStateHash ?? record.LastStepImmediateStateHash,
                state_inspected = false,
                active,
                finalized,
                context_frozen = structurallyFrozen,
                context_topology_error = topologyError,
                topology_was_normalized = record.TopologyWasNormalized,
                claim_attempted = record.ClaimAttempted,
                claim_returned_and_ownership_confirmed =
                    record.ClaimReturnedAndOwnershipConfirmed,
                clean_release_proven = record.CleanReleaseProven,
                parent_subcontext_detached = record.ContextDetachedFromParentTicks,
                zenject_tick_detached = record.ContextRemovedFromTickableManager,
                zenject_late_tick_detached = record.ContextRemovedFromLateTickableManager,
                suppressed_client_dispatch_messages = record.SuppressedClientDispatchMessages,
                last_suppressed_client_dispatch_messages = record.LastSuppressedClientDispatchMessages,
                created_utc = record.CreatedUtc.ToString("O")
            };
        }

        private static bool CanSafelyInspectSimulation(IsolatedSimulationRecord record)
        {
            if (record?.Battle == null || record.NoTouch || !record.BattlefieldClaimed) return false;
            if (TryIsDisposed(record.OwningServerBattleManager) != false) return false;
            return TryIsBattlefieldClaimed(record.OwningServerBattleManager, record.SimulationId) == true;
        }

        private object SimulationMetrics()
        {
            ResolveGameAndBattleManagers();
            var process = System.Diagnostics.Process.GetCurrentProcess();
            try { process.Refresh(); } catch { }
            var simulationTombstones = _sdkSimulationTombstones.Metrics();
            var engineStateTombstones = _sdkEngineStateTombstones.Metrics();
            var snapshotTombstones = _sdkSnapshotTombstones.Metrics();
            var decisionLeaseMetrics = _decisionLeases.Metrics();

            var identitySnapshots = _snapshots.Values.ToArray();
            if (identitySnapshots.Any(snapshot =>
                    snapshot?.OpaqueIdentityRegistrySnapshot == null))
            {
                throw new InvalidOperationException(
                    "An owned complete-state handle is missing opaque identity registry ownership; structural metrics are unavailable.");
            }
            var simulationSnapshotCount = identitySnapshots.Count(
                snapshot => !string.IsNullOrWhiteSpace(snapshot.SimulationId));
            var liveSnapshotCount = _snapshots.Count - simulationSnapshotCount;
            var liveIdentityAuthorities = _liveOpaqueIdentityAuthorities
                .Where(owner => owner != null && !owner.IsDisposed)
                .ToArray();
            if (_simulations.Values.Any(record =>
                    record == null
                    || (record.BattlefieldClaimed && record.Battle == null)
                    || (record.Battle != null
                        && !record.Battle.HasOpaqueIdentityAuthority)))
            {
                throw new InvalidOperationException(
                    "An owned simulation is missing opaque identity registry authority; structural metrics are unavailable.");
            }
            var simulationIdentityAuthorities = _simulations.Values
                .Where(record => record.Battle != null)
                .Select(record => record.Battle)
                .Distinct()
                .ToArray();

            var liveIdentityActive = liveIdentityAuthorities.Sum(
                owner => (long)owner.ActiveBindingCount);
            var liveIdentityRetired = liveIdentityAuthorities.Sum(
                owner => (long)owner.RetiredBindingCount);
            var liveIdentityIssued = liveIdentityAuthorities.Sum(
                owner => (long)owner.IssuedBindingCount);
            var liveIdentityBytes = liveIdentityAuthorities.Sum(
                owner => owner.EstimatedOwnedBytes);
            var simulationIdentityActive = simulationIdentityAuthorities.Sum(
                battle => (long)battle.OpaqueIdentityActiveBindingCount);
            var simulationIdentityRetired = simulationIdentityAuthorities.Sum(
                battle => (long)battle.OpaqueIdentityRetiredBindingCount);
            var simulationIdentityIssued = simulationIdentityAuthorities.Sum(
                battle => (long)battle.OpaqueIdentityIssuedBindingCount);
            var simulationIdentityBytes = simulationIdentityAuthorities.Sum(
                battle => battle.OpaqueIdentityEstimatedOwnedBytes);
            var snapshotIdentityActive = identitySnapshots.Sum(
                snapshot => (long)snapshot.OpaqueIdentityActiveBindingCount);
            var snapshotIdentityRetired = identitySnapshots.Sum(
                snapshot => (long)snapshot.OpaqueIdentityRetiredBindingCount);
            var snapshotIdentityIssued = identitySnapshots.Sum(
                snapshot => (long)snapshot.OpaqueIdentityIssuedBindingCount);
            var snapshotIdentityBytes = identitySnapshots.Sum(
                snapshot => snapshot.OpaqueIdentityEstimatedOwnedBytes);
            var allActiveBattles = GetMember(_serverBattleManager, "AllActiveBattles");
            if (!(allActiveBattles is IEnumerable activeBattlesEnumerable))
                throw new InvalidOperationException(
                    "BattleManager.AllActiveBattles is unavailable; structural leak metrics cannot be certified.");
            var activeBattleCount = 0;
            foreach (var activeBattle in activeBattlesEnumerable)
            {
                if (activeBattle == null)
                    throw new InvalidOperationException(
                        "BattleManager.AllActiveBattles contained a null container; structural leak metrics are invalid.");
                activeBattleCount++;
            }

            return new
            {
                schema = SimulationMetricsSchema,
                simulation_count = _simulations.Count,
                active_simulation_count = _simulations.Values.Count(x => x.Ready && !x.Faulted),
                cleanup_pending_simulation_count = _simulations.Values.Count(x => !x.Ready),
                faulted_simulation_count = _simulations.Values.Count(x => x.Faulted),
                frozen_simulation_count = _simulations.Values.Count(x =>
                    CanSafelyInspectSimulation(x) && TryVerifySimulationContextFrozen(x, out _)),
                simulation_backend_fault = _simulationBackendFault,
                snapshot_count = _snapshots.Count,
                simulation_snapshot_count = simulationSnapshotCount,
                live_snapshot_count = liveSnapshotCount,
                active_battle_count = activeBattleCount,
                suppressed_client_dispatch_messages_total = _simulations.Values.Sum(x => x.SuppressedClientDispatchMessages),
                opaque_identity_registry = new
                {
                    accounting = "conservative_owned_bytes_v1",
                    authority_count = checked(
                        liveIdentityAuthorities.Length
                        + simulationIdentityAuthorities.Length),
                    snapshot_count = identitySnapshots.Length,
                    active_binding_count = checked(
                        liveIdentityActive
                        + simulationIdentityActive
                        + snapshotIdentityActive),
                    retired_binding_count = checked(
                        liveIdentityRetired
                        + simulationIdentityRetired
                        + snapshotIdentityRetired),
                    issued_binding_count = checked(
                        liveIdentityIssued
                        + simulationIdentityIssued
                        + snapshotIdentityIssued),
                    estimated_owned_bytes = checked(
                        liveIdentityBytes
                        + simulationIdentityBytes
                        + snapshotIdentityBytes),
                    live_authorities = new
                    {
                        count = liveIdentityAuthorities.Length,
                        active_binding_count = liveIdentityActive,
                        retired_binding_count = liveIdentityRetired,
                        issued_binding_count = liveIdentityIssued,
                        estimated_owned_bytes = liveIdentityBytes
                    },
                    simulation_authorities = new
                    {
                        count = simulationIdentityAuthorities.Length,
                        active_binding_count = simulationIdentityActive,
                        retired_binding_count = simulationIdentityRetired,
                        issued_binding_count = simulationIdentityIssued,
                        estimated_owned_bytes = simulationIdentityBytes
                    },
                    snapshots = new
                    {
                        count = identitySnapshots.Length,
                        active_binding_count = snapshotIdentityActive,
                        retired_binding_count = snapshotIdentityRetired,
                        issued_binding_count = snapshotIdentityIssued,
                        estimated_owned_bytes = snapshotIdentityBytes
                    }
                },
                decision_lease_registry = new
                {
                    active_lease_count = decisionLeaseMetrics.ActiveLeaseCount,
                    active_lease_capacity = decisionLeaseMetrics.ActiveLeaseCapacity,
                    terminal_entry_count = decisionLeaseMetrics.TerminalEntryCount,
                    terminal_entry_capacity = decisionLeaseMetrics.TerminalEntryCapacity,
                    bound_member_count = decisionLeaseMetrics.BoundMemberCount,
                    bound_member_capacity = decisionLeaseMetrics.BoundMemberCapacity,
                    maximum_members_per_lease = decisionLeaseMetrics.MaximumMembersPerLease,
                    high_water_active_lease_count =
                        decisionLeaseMetrics.HighWaterActiveLeaseCount,
                    high_water_terminal_entry_count =
                        decisionLeaseMetrics.HighWaterTerminalEntryCount,
                    high_water_bound_member_count =
                        decisionLeaseMetrics.HighWaterBoundMemberCount,
                    issued_lease_count = decisionLeaseMetrics.IssuedLeaseCount,
                    bound_action_set_count = decisionLeaseMetrics.BoundActionSetCount,
                    consumed_lease_count = decisionLeaseMetrics.ConsumedLeaseCount,
                    completed_execution_count =
                        decisionLeaseMetrics.CompletedExecutionCount,
                    replayed_result_count = decisionLeaseMetrics.ReplayedResultCount,
                    invalidated_lease_count =
                        decisionLeaseMetrics.InvalidatedLeaseCount,
                    terminal_eviction_count = decisionLeaseMetrics.TerminalEvictionCount,
                    generic_rejection_count = decisionLeaseMetrics.GenericRejectionCount,
                    resource_limit_rejection_count =
                        decisionLeaseMetrics.ResourceLimitRejectionCount,
                    identifier_collision_retry_count =
                        decisionLeaseMetrics.IdentifierCollisionRetryCount,
                    execution_failure_count = decisionLeaseMetrics.ExecutionFailureCount,
                    payload_clone_failure_count =
                        decisionLeaseMetrics.PayloadCloneFailureCount,
                    payload_cleanup_failure_count =
                        decisionLeaseMetrics.PayloadCleanupFailureCount
                },
                handle_tombstones = new
                {
                    sdk_simulation = TombstoneMetricsReceipt(simulationTombstones),
                    sdk_engine_state = TombstoneMetricsReceipt(engineStateTombstones),
                    sdk_legacy_snapshot = TombstoneMetricsReceipt(snapshotTombstones),
                    custom_simulation_process_lifetime_count = _issuedCustomSimulationIds.Count,
                    custom_simulation_process_lifetime_capacity =
                        MaxCustomSimulationIdTombstones
                },
                managed_heap_bytes = GC.GetTotalMemory(false),
                working_set_bytes = SafeProcessMetric(() => process.WorkingSet64),
                private_memory_bytes = SafeProcessMetric(() => process.PrivateMemorySize64),
                gc_collections = new
                {
                    gen0 = GC.CollectionCount(0),
                    gen1 = GC.CollectionCount(1),
                    gen2 = GC.CollectionCount(2)
                },
                timestamp_utc = DateTime.UtcNow.ToString("O")
            };
        }

        private static object TombstoneMetricsReceipt(OwnerTombstoneMetrics metrics)
        {
            if (metrics == null) throw new ArgumentNullException(nameof(metrics));
            return new
            {
                count = metrics.Count,
                capacity = metrics.Capacity,
                insertions = metrics.Insertions,
                evictions = metrics.Evictions,
                already_absent_hits = metrics.AlreadyAbsentHits,
                authority_mismatch_rejects = metrics.AuthorityMismatchRejects
            };
        }

        private static long SafeProcessMetric(Func<long> getter)
        {
            try { return getter(); }
            catch { return -1L; }
        }

        private object SimulationStatus(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "status",
                transaction => Status(record.Battle));
        }

        private object SimulationObserve(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "observe",
                transaction =>
                {
                    var result = ObserveWithDecisionLease(
                        record.Battle,
                        parameters,
                        record,
                        out var capture);
                    transaction.StageAnchor(capture);
                    return result;
                });
        }

        private object SimulationObserveRaw(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "observe_raw",
                transaction => ObserveRaw(record.Battle));
        }

        private object SimulationObservationProfile(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "observation_profile",
                transaction => ObservationProfile(record.Battle, parameters));
        }

        private object SimulationSpellCatalog(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "spell_catalog",
                transaction => SpellCatalog(record.Battle));
        }

        private object SimulationTroopAbilityCatalog(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "troop_ability_catalog",
                transaction => TroopAbilityCatalog(record.Battle));
        }

        private object SimulationActionSet(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "action_set",
                transaction => BoundActionSet(record.Battle, parameters, record));
        }

        private object SimulationSpellTargetOptions(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "spell_target_options",
                transaction => LeaseSpellTargetOptions(
                    record.Battle, parameters, record));
        }

        private object SimulationStep(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStateWithStagedRandom,
                "step",
                transaction =>
                {
                    ObservationCapture returnedCapture = null;
                    var result = StepWithDecisionLease(
                        record.Battle,
                        parameters,
                        record,
                        () =>
                        {
                            SettleSimulationAfterAction(record);
                            transaction.StageRandom(UnityEngine.Random.state);
                            transaction.MarkStateMutation();
                        },
                        capture => returnedCapture = capture);
                    if (returnedCapture == null)
                        throw new InvalidOperationException("Simulation step returned without an observation capture.");

                    transaction.StageAnchor(returnedCapture);
                    return result;
                });
        }

        private object SimulationStepProfile(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            var samples = parameters?["samples"]?.Value<int?>() ?? 8;
            if (samples < 1 || samples > 32)
                throw new ArgumentOutOfRangeException(nameof(samples), "samples must be between 1 and 32");
            if (!(parameters?["action"] is JObject))
                throw new ArgumentException("battle.sim.step_profile requires an object action");

            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.RestoreEntryAlways,
                "step_profile",
                transaction =>
                {
                    var rootSnapshot = transaction.Entry;
                    var rows = new List<object>();
                    var timingRows = new List<SimulationStepTiming>();
                    for (var sample = 0; sample < samples; sample++)
                    {
                        var timing = new SimulationStepTiming();
                        var restoreMs = 0.0;
                        var wrappedWatch = System.Diagnostics.Stopwatch.StartNew();
                        var result = RunSimulationQueueIsolation(
                            record,
                            () =>
                            {
                                var restoreWatch = System.Diagnostics.Stopwatch.StartNew();
                                RestoreSimulationSnapshotCore(record, rootSnapshot);
                                UnityEngine.Random.state = rootSnapshot.UnityRandomState;
                                restoreWatch.Stop();
                                restoreMs = restoreWatch.Elapsed.TotalMilliseconds;

                                ObservationCapture returnedCapture = null;
                                var stepResult = Step(
                                    record.Battle,
                                    parameters,
                                    () => SettleSimulationAfterAction(record, timing),
                                    capture => returnedCapture = capture,
                                    timing);
                                if (returnedCapture == null)
                                    throw new InvalidOperationException(
                                        "Simulation step profile returned without an observation capture.");
                                return stepResult;
                            },
                            timing,
                            transaction.AddSuppressedMessages);
                        wrappedWatch.Stop();
                        timing.WrappedTotalMs = wrappedWatch.Elapsed.TotalMilliseconds;

                        var resultJsonWatch = System.Diagnostics.Stopwatch.StartNew();
                        var resultJson = Newtonsoft.Json.JsonConvert.SerializeObject(
                            result, Newtonsoft.Json.Formatting.None);
                        resultJsonWatch.Stop();
                        timing.ResultJsonSerializeMs = resultJsonWatch.Elapsed.TotalMilliseconds;
                        timing.ResultJsonChars = resultJson.Length;

                        rows.Add(new
                        {
                            sample,
                            restore_ms = restoreMs,
                            timing = StepTimingPayload(timing)
                        });
                        timingRows.Add(timing);
                    }

                    Func<IEnumerable<double>, object> summarize = values =>
                    {
                        var sorted = values.OrderBy(x => x).ToArray();
                        if (sorted.Length == 0)
                            return new { count = 0, mean_ms = 0.0, p50_ms = 0.0, min_ms = 0.0, max_ms = 0.0 };
                        var middle = sorted.Length / 2;
                        var p50 = sorted.Length % 2 == 0
                            ? (sorted[middle - 1] + sorted[middle]) / 2.0
                            : sorted[middle];
                        return new
                        {
                            count = sorted.Length,
                            mean_ms = sorted.Average(),
                            p50_ms = p50,
                            min_ms = sorted.First(),
                            max_ms = sorted.Last()
                        };
                    };

                    return new
                    {
                        schema = "soc-simulation-step-profile/0.5.3.2",
                        simulation_id = record.SimulationId,
                        battle_identifier = record.Battle.BattleIdentifier,
                        samples,
                        action = parameters["action"],
                        root_state_hash = rootSnapshot.StateHash,
                        captures = rows.ToArray(),
                        summary = new
                        {
                            wrapped_total = summarize(timingRows.Select(x => x.WrappedTotalMs)),
                            core_total = summarize(timingRows.Select(x => x.CoreTotalMs)),
                            execute_action = summarize(timingRows.Select(x => x.ExecuteActionMs)),
                            settle = summarize(timingRows.Select(x => x.SettleMs)),
                            observation = summarize(timingRows.Select(x => x.ObservationMs)),
                            network_baseline = summarize(timingRows.Select(x => x.NetworkBaselineMs)),
                            network_cleanup = summarize(timingRows.Select(x => x.NetworkCleanupMs)),
                            result_json_serialize = summarize(timingRows.Select(x => x.ResultJsonSerializeMs))
                        }
                    };
                });
        }

        private static object StepTimingPayload(SimulationStepTiming timing)
        {
            return new
            {
                resolve_actor_ms = timing.ResolveActorMs,
                before_serialize_ms = timing.BeforeSerializeMs,
                before_hash_ms = timing.BeforeHashMs,
                expected_validation_ms = timing.ExpectedValidationMs,
                legality_ms = timing.LegalityMs,
                execute_action_ms = timing.ExecuteActionMs,
                settle_initial_serialize_ms = timing.SettleInitialSerializeMs,
                settle_initial_hash_ms = timing.SettleInitialHashMs,
                settle_ms = timing.SettleMs,
                settling_passes = timing.SettlingPasses,
                settle_passes = timing.SettlePasses.Select(pass => new
                {
                    pass = pass.Pass,
                    pump_ms = pass.PumpMs,
                    serialize_ms = pass.SerializeMs,
                    hash_ms = pass.HashMs,
                    pumped = pass.Pumped,
                    state_changed = pass.StateChanged,
                    state_hash = pass.StateHash,
                    engine_state_hash = pass.EngineStateHash,
                    unity_rng_fingerprint = pass.UnityRngFingerprint,
                    runtime_fingerprint = pass.RuntimeFingerprint
                }).ToArray(),
                terminal_reward_ms = timing.TerminalRewardMs,
                observation_ms = timing.ObservationMs,
                core_total_ms = timing.CoreTotalMs,
                network_baseline_ms = timing.NetworkBaselineMs,
                network_callback_ms = timing.NetworkCallbackMs,
                network_cleanup_ms = timing.NetworkCleanupMs,
                wrapped_total_ms = timing.WrappedTotalMs,
                result_json_serialize_ms = timing.ResultJsonSerializeMs,
                result_json_chars = timing.ResultJsonChars
            };
        }

        private object SimulationDriftDiagnostics(JObject parameters)
        {
            var record = RequireSimulationRecord(parameters);
            if (record.Faulted || !CanSafelyInspectSimulation(record))
            {
                return new
                {
                    schema = "soc-sim-drift-diagnostics/0.5.3.2",
                    simulation_id = record.SimulationId,
                    comparable = false,
                    simulation_faulted = record.Faulted,
                    fault_reason = record.FaultReason ?? record.LastLifecycleError,
                    immediate_state_hash = record.LastStepImmediateStateHash,
                    current_state_hash = (string)null,
                    drifted = (bool?)null,
                    immediate_state = string.IsNullOrWhiteSpace(record.LastStepImmediateSerialized)
                        ? null
                        : ParseJsonOrString(record.LastStepImmediateSerialized),
                    current_state = (JToken)null,
                    runtime = (object)null,
                    last_committed_state_hash = record.LastCommittedStateHash,
                    last_committed_operation = record.LastCommittedOperation,
                    last_committed_utc = record.LastCommittedUtc == default(DateTime)
                        ? null
                        : record.LastCommittedUtc.ToString("O"),
                    last_step_utc = record.LastStepUtc == default(DateTime)
                        ? null
                        : record.LastStepUtc.ToString("O")
                };
            }

            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "drift_diagnostics",
                transaction => BuildSimulationDriftDiagnostics(record));
        }

        private object BuildSimulationDriftDiagnostics(IsolatedSimulationRecord record)
        {
            var currentSerialized = record.Battle.Serialize();
            var currentHash = Sha256(currentSerialized);
            var immediateSerialized = record.LastStepImmediateSerialized;
            var immediateHash = record.LastStepImmediateStateHash;

            return new
            {
                schema = "soc-sim-drift-diagnostics/0.5.3.2",
                simulation_id = record.SimulationId,
                comparable = true,
                simulation_faulted = false,
                fault_reason = (string)null,
                immediate_state_hash = immediateHash,
                current_state_hash = currentHash,
                drifted = !string.IsNullOrWhiteSpace(immediateHash) &&
                          !string.Equals(immediateHash, currentHash, StringComparison.Ordinal),
                immediate_state = string.IsNullOrWhiteSpace(immediateSerialized)
                    ? null
                    : ParseJsonOrString(immediateSerialized),
                current_state = ParseJsonOrString(currentSerialized),
                runtime = SimulationRuntimeDiagnostics(record),
                last_committed_state_hash = record.LastCommittedStateHash,
                last_committed_operation = record.LastCommittedOperation,
                last_committed_utc = record.LastCommittedUtc == default(DateTime)
                    ? null
                    : record.LastCommittedUtc.ToString("O"),
                last_step_utc = record.LastStepUtc == default(DateTime)
                    ? null
                    : record.LastStepUtc.ToString("O")
            };
        }

        private object SimulationRuntimeDiagnostics(IsolatedSimulationRecord record)
        {
            var tickables = ProbeEnumerate(ProbeTryMember(record.SimulationContext, "_tickables"))
                .Where(x => x != null)
                .Select(x => x.GetType().FullName ?? x.GetType().Name)
                .OrderBy(x => x)
                .ToArray();
            var lateTickables = ProbeEnumerate(ProbeTryMember(record.SimulationContext, "_lateTickables"))
                .Where(x => x != null)
                .Select(x => x.GetType().FullName ?? x.GetType().Name)
                .OrderBy(x => x)
                .ToArray();

            var processor = record.Battle.GetServerCommandProcessor();
            var subscribers = new List<object>();
            var responseDelegate = processor == null ? null : ProbeTryMember(processor, "OnResponseExecuted") as Delegate;
            if (responseDelegate != null)
            {
                foreach (var callback in responseDelegate.GetInvocationList())
                {
                    var target = callback.Target;
                    subscribers.Add(new
                    {
                        target_type = target?.GetType().FullName,
                        method = callback.Method?.Name,
                        target_hash = target == null ? 0 : System.Runtime.CompilerServices.RuntimeHelpers.GetHashCode(target)
                    });
                }
            }

            return new
            {
                context_type = record.SimulationContext?.GetType().FullName,
                context_detached_from_parent = record.ContextDetachedFromParentTicks,
                context_removed_from_tickable_manager = record.ContextRemovedFromTickableManager,
                context_removed_from_late_tickable_manager = record.ContextRemovedFromLateTickableManager,
                local_tickables = tickables,
                local_late_tickables = lateTickables,
                server_response_subscribers = subscribers.ToArray(),
                bacteria_change_set_dirty = record.Battle.IsBacteriaChangeSetDirty(),
                bacteria_modifier_sets = record.Battle.GetBacteriaModifierSnapshot().Count,
                suppressed_client_dispatch_messages = record.SuppressedClientDispatchMessages,
                last_suppressed_client_dispatch_messages = record.LastSuppressedClientDispatchMessages
            };
        }

        private object SimulationSaveState(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.save_state",
                "simulation_id",
                "include_payload",
                "requested_snapshot_id");
            var record = RequireSimulation(parameters);
            var includePayload = RequireBooleanField(
                parameters, "include_payload", "battle.sim.save_state");
            var snapshotId = ReserveRequestedSnapshotId(
                SimulationSnapshotOwnerKey(record),
                parameters,
                "battle.sim.save_state");
            SnapshotRecord pendingSnapshot = null;
            var published = false;
            try
            {
                var response = RunSimulationTransaction(
                    record,
                    SimulationTransactionMode.CommitStatePreserveRandom,
                    "save_state",
                    transaction =>
                    {
                        var checkpoint = transaction.Entry;
                        pendingSnapshot = CloneSnapshotRecord(
                            checkpoint,
                            ResourceHandleDomain.LegacySnapshot,
                            SimulationSnapshotOwnerKey(record));
                        return new
                        {
                            snapshot_id = snapshotId,
                            simulation_id = record.SimulationId,
                            state_hash = checkpoint.StateHash,
                            payload = includePayload
                                ? ParseJsonOrString(checkpoint.Serialized)
                                : null,
                            battle_identifier = record.Battle.BattleIdentifier,
                            instance_random_seed = record.Battle.InstanceRandomSeed
                        };
                    });

                // Bridge-owned storage is committed only after the battle/RNG/network
                // transaction has succeeded. A queue-cleanup failure must not publish a
                // snapshot for a transaction the caller was told had failed.
                _snapshots[snapshotId] = pendingSnapshot;
                published = true;
                return response;
            }
            finally
            {
                if (!published) pendingSnapshot?.Dispose();
            }
        }

        private object SimulationSnapshot(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.snapshot",
                "simulation_id",
                "requested_state_id");
            var record = RequireSimulation(parameters);
            var stateId = ReserveRequestedEngineStateId(
                record, parameters, "battle.sim.snapshot");
            SnapshotRecord pendingState = null;
            var published = false;
            try
            {
                var response = RunSimulationTransaction(
                    record,
                    SimulationTransactionMode.CommitStatePreserveRandom,
                    "engine_state_snapshot",
                    transaction =>
                    {
                        var checkpoint = transaction.Entry;
                        pendingState = CloneSnapshotRecord(
                            checkpoint,
                            ResourceHandleDomain.EngineState,
                            SimulationSnapshotOwnerKey(record));
                        using (var captureProof = CaptureSimulationCheckpoint(
                                   record,
                                   checkpoint.UnityRandomState))
                        {
                            if (!string.Equals(
                                    captureProof.EngineStateHash,
                                    checkpoint.EngineStateHash,
                                    StringComparison.Ordinal))
                            {
                                throw new InvalidOperationException(
                                    "EngineState snapshot capture changed the complete simulation state.");
                            }
                        }
                        return EngineStateHandleResponse(
                            record, stateId, pendingState, "snapshot", null);
                    });

                // Publish ownership only after every state/RNG/queue transaction proof
                // has succeeded.  The Python handle never receives the underlying data.
                _snapshots.Add(stateId, pendingState);
                published = true;
                return response;
            }
            finally
            {
                if (!published) pendingState?.Dispose();
            }
        }

        private object SimulationCloneState(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.clone_state",
                "simulation_id",
                "state_id",
                "requested_state_id");
            var record = RequireSimulation(parameters);
            var sourceStateId = RequireHandleIdentifier(
                parameters, "state_id", "battle.sim.clone_state");
            var source = RequireOwnedEngineStateSnapshot(
                record, sourceStateId, "battle.sim.clone_state");
            var cloneStateId = ReserveRequestedEngineStateId(
                record, parameters, "battle.sim.clone_state");

            // SnapshotRecord and its nested bacteria snapshot are immutable after
            // capture.  Logical cloning duplicates the record/handle while sharing
            // only that immutable payload; releasing either dictionary entry cannot
            // invalidate or mutate the other.
            var clone = CloneSnapshotRecord(
                source,
                ResourceHandleDomain.EngineState,
                SimulationSnapshotOwnerKey(record));
            var published = false;
            try
            {
                _snapshots.Add(cloneStateId, clone);
                published = true;
                return EngineStateHandleResponse(
                    record, cloneStateId, clone, "clone", sourceStateId);
            }
            finally
            {
                if (!published) clone.Dispose();
            }
        }

        private object SimulationForkEngineState(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.fork",
                "simulation_id",
                "state_id",
                "fork_simulation_id",
                "creation_token");
            var sourceRecord = RequireSimulation(parameters);
            var sourceStateId = RequireHandleIdentifier(
                parameters, "state_id", "battle.sim.fork");
            var sourceState = RequireOwnedEngineStateSnapshot(
                sourceRecord, sourceStateId, "battle.sim.fork");
            var creationToken = RequireSimulationCreationToken(
                parameters?["creation_token"], "battle.sim.fork creation_token");
            var forkId = RequireCallerSelectedSimulationIdentifier(
                parameters,
                "fork_simulation_id",
                "battle.sim.fork");
            if (string.Equals(
                    forkId, sourceRecord.SimulationId, StringComparison.Ordinal))
            {
                throw new ArgumentException(
                    "battle.sim.fork destination must differ from its source simulation.");
            }
            if (_simulations.ContainsKey(forkId))
            {
                // An ID collision is not destination ownership.  In particular,
                // fork rollback must never destroy an older simulation merely
                // because the caller selected its identifier.
                throw new InvalidOperationException(
                    "EngineState fork destination identifier is already active.");
            }
            // A fork is an authority-changing controller operation. Invalidate the
            // source policy lease before any capacity probe or destination work; the
            // child owns a fresh authority and is first claimed by a later observe.
            InvalidateDecisionAuthority(sourceRecord.Battle);

            IsolatedSimulationRecord destinationRecord = null;
            return RunSimulationTransaction(
                sourceRecord,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "engine_state_fork",
                transaction =>
                {
                    var live = TryGetBattle(out var liveBattle, out _) ? liveBattle : null;
                    var liveBefore = CaptureLiveSourceIsolationCheckpoint(live);
                    var activeSimulationsBefore =
                        CaptureActiveSimulationIsolationCheckpoints(forkId);
                    var sourceHandleHashBefore = CompleteEngineStateHash(sourceState);
                    var destinationPublished = false;
                    SnapshotRecord destinationCheckpoint = null;
                    SnapshotRecord destinationProof = null;
                    try
                    {
                        var createParameters = new JObject
                        {
                            ["simulation_id"] = forkId,
                            ["creation_token"] = creationToken
                        };
                        var createResponse = JObject.FromObject(
                            CreateIsolatedSimulation(
                                createParameters,
                                isolatedSource: sourceRecord,
                                explicitSourceState: sourceState));
                        var createdToken = createResponse["created"];
                        if (createdToken == null || createdToken.Type != JTokenType.Boolean)
                            throw new InvalidOperationException(
                                "Internal isolated-simulation creation returned no closed created flag.");
                        if (!createdToken.Value<bool>())
                        {
                            var reason = createResponse["reason"]?.Value<string>();
                            if (!string.Equals(
                                    reason, "no_spare_battlefield", StringComparison.Ordinal))
                            {
                                throw new InvalidOperationException(
                                    "Internal isolated-simulation creation failed with an unsupported reason.");
                            }
                            VerifyForkSourceUnchanged(
                                sourceRecord,
                                transaction.Entry,
                                sourceState,
                                sourceHandleHashBefore,
                                live,
                                liveBefore);
                            VerifyActiveSimulationIsolationCheckpoints(
                                activeSimulationsBefore, forkId);
                            if (!UnityEngine.Random.state.Equals(
                                    transaction.Entry.UnityRandomState))
                            {
                                throw new InvalidOperationException(
                                    "EngineState fork capacity probing changed the transaction RNG cursor.");
                            }
                            return (object)new
                            {
                                schema = EngineStateForkSchema,
                                forked = false,
                                reason,
                                source_simulation_id = sourceRecord.SimulationId,
                                source_state_id = sourceStateId,
                                fork_simulation_id = forkId,
                                runtime_qualification_required = true
                            };
                        }

                        if (!_simulations.TryGetValue(forkId, out destinationRecord) ||
                            destinationRecord == null ||
                            !destinationRecord.Ready ||
                            destinationRecord.Battle == null)
                        {
                            throw new InvalidOperationException(
                                "Internal isolated-simulation creation did not publish its claimed destination.");
                        }
                        if (ReferenceEquals(destinationRecord, sourceRecord) ||
                            ReferenceEquals(destinationRecord.Battle, sourceRecord.Battle))
                        {
                            throw new InvalidOperationException(
                                "EngineState fork did not allocate an independent destination container.");
                        }
                        if (!ReferenceEquals(
                                destinationRecord.OwningServerBattleManager,
                                sourceRecord.OwningServerBattleManager))
                        {
                            throw new InvalidOperationException(
                                "EngineState fork destination used another BattleManager owner.");
                        }

                        destinationRecord.Ready = false;
                        destinationRecord.LifecycleState = "fork_loading";
                        var destinationFacade = Invoke(
                            destinationRecord.OwningServerBattleManager,
                            "GetServerFacade",
                            destinationRecord.SimulationId);
                        if (destinationFacade == null)
                            throw new InvalidOperationException(
                                "Claimed fork destination returned no server facade.");
                        // CreateIsolatedSimulation already constructed the authoritative
                        // destination handle with its one-time descendant registry and
                        // the source's effective formation baseline. Re-wrapping the
                        // facade here would orphan that authority-owned registry.
                        if (!destinationRecord.Battle.HasAuthorityBinding(
                                destinationFacade,
                                destinationRecord.OwningServerBattleManager))
                        {
                            throw new InvalidOperationException(
                                "Fork destination authority binding changed during publication.");
                        }
                        if (!ReferenceEquals(
                                destinationRecord.ServerCommandDispatchQueue,
                                destinationRecord.Battle.GetServerCommandDispatchQueue()))
                        {
                            throw new InvalidOperationException(
                                "Fork destination did not retain the shared server dispatch queue.");
                        }

                        destinationCheckpoint = RestoreEngineStateIntoFork(
                            destinationRecord, sourceState);
                        destinationProof = CaptureSimulationCheckpoint(
                            destinationRecord, sourceState.UnityRandomState);
                        RequireExactEngineStateEquality(
                            destinationCheckpoint,
                            destinationProof,
                            "Fork destination drifted before it could be published.");
                        if (!destinationRecord.Battle
                                .OpaqueIdentityInheritedBindingsMatch(
                                    sourceState.OpaqueIdentityRegistrySnapshot))
                        {
                            throw new InvalidOperationException(
                                "Fork destination changed an inherited opaque identity binding.");
                        }
                        if (string.Equals(
                                OpaqueIdentitySnapshotContribution(
                                    destinationCheckpoint
                                        .OpaqueIdentityRegistrySnapshot),
                                OpaqueIdentitySnapshotContribution(
                                    sourceState.OpaqueIdentityRegistrySnapshot),
                                StringComparison.Ordinal))
                        {
                            throw new InvalidOperationException(
                                "Fork destination did not separate its future opaque identity allocation domain.");
                        }

                        if (!TryVerifySimulationContextFrozen(
                                destinationRecord, out var topologyError))
                        {
                            throw new InvalidOperationException(
                                "Fork destination lost its complete Unity freeze topology: " +
                                (topologyError ?? "unknown topology mismatch"));
                        }

                        destinationRecord.SourceBattleIdentifier = sourceState.BattleIdentifier;
                        destinationRecord.SourceStateHash = sourceState.StateHash;
                        destinationRecord.UnityRandomState = sourceState.UnityRandomState;
                        destinationRecord.LastStepImmediateSerialized = destinationCheckpoint.Serialized;
                        destinationRecord.LastStepImmediateStateHash = destinationCheckpoint.StateHash;
                        destinationRecord.LastStepUtc = DateTime.UtcNow;
                        destinationRecord.LastCommittedSerialized = destinationCheckpoint.Serialized;
                        destinationRecord.LastCommittedStateHash = destinationCheckpoint.StateHash;
                        destinationRecord.LastCommittedUtc = destinationRecord.LastStepUtc;
                        destinationRecord.LastCommittedOperation = "engine_state_fork";

                        VerifyForkSourceUnchanged(
                            sourceRecord,
                            transaction.Entry,
                            sourceState,
                            sourceHandleHashBefore,
                            live,
                            liveBefore);
                        VerifyActiveSimulationIsolationCheckpoints(
                            activeSimulationsBefore, forkId);
                        if (!UnityEngine.Random.state.Equals(
                                transaction.Entry.UnityRandomState))
                        {
                            throw new InvalidOperationException(
                                "EngineState fork changed the source transaction RNG cursor.");
                        }

                        destinationRecord.Ready = true;
                        destinationRecord.LifecycleState = "active";
                        destinationRecord.LastLifecycleError = null;
                        destinationPublished = true;
                        return (object)new
                        {
                            schema = EngineStateForkSchema,
                            forked = true,
                            source_simulation_id = sourceRecord.SimulationId,
                            source_state_id = sourceStateId,
                            source_state_hash = sourceState.EngineStateHash,
                            fork_simulation_id = destinationRecord.SimulationId,
                            fork_battle_identifier = destinationRecord.Battle.BattleIdentifier,
                            fork_state_hash = destinationCheckpoint.EngineStateHash,
                            source_state_unchanged = true,
                            source_simulation_unchanged = true,
                            source_live_unchanged = true,
                            source_live_json_unchanged = true,
                            source_live_bacteria_unchanged = true,
                            source_live_rng_unchanged = true,
                            serializer_equivalent_except_battle_identifier = true,
                            rng_equal = true,
                            bacteria_equal = true,
                            server_only = true,
                            renderer_attached = false,
                            context_frozen = true,
                            parent_subcontext_detached =
                                destinationRecord.ContextDetachedFromParentTicks,
                            zenject_tick_detached =
                                destinationRecord.ContextRemovedFromTickableManager,
                            zenject_late_tick_detached =
                                destinationRecord.ContextRemovedFromLateTickableManager,
                            simulation_backend = "claimed-server-battle-container",
                            rng_semantics = FixedHiddenRngExactReplay,
                            runtime_qualification_required = true
                        };
                    }
                    catch (Exception forkError)
                    {
                        var errors = new List<Exception> { forkError };
                        if (!destinationPublished &&
                            destinationRecord != null &&
                            _simulations.TryGetValue(forkId, out var ownedDestination) &&
                            ReferenceEquals(ownedDestination, destinationRecord) &&
                            !ReferenceEquals(ownedDestination, sourceRecord))
                        {
                            try
                            {
                                DestroyIsolatedSimulation(
                                    OwnedSimulationDestroyParameters(destinationRecord));
                            }
                            catch (Exception cleanupError)
                            {
                                errors.Add(new InvalidOperationException(
                                    "Failed to destroy/unclaim the incomplete EngineState fork destination.",
                                    cleanupError));
                            }
                        }

                        try
                        {
                            VerifyForkSourceUnchanged(
                                sourceRecord,
                                transaction.Entry,
                                sourceState,
                                sourceHandleHashBefore,
                                live,
                                liveBefore);
                            VerifyActiveSimulationIsolationCheckpoints(
                                activeSimulationsBefore, forkId);
                            if (!UnityEngine.Random.state.Equals(
                                    transaction.Entry.UnityRandomState))
                            {
                                throw new InvalidOperationException(
                                    "Failed EngineState fork changed the source transaction RNG cursor.");
                            }
                        }
                        catch (Exception isolationError)
                        {
                            errors.Add(new InvalidOperationException(
                                "Failed EngineState fork could not prove source/live isolation.",
                                isolationError));
                        }

                        if (errors.Count == 1)
                        {
                            ExceptionDispatchInfo.Capture(forkError).Throw();
                            throw new InvalidOperationException(
                                "Unreachable EngineState fork error path.");
                        }
                        throw new AggregateException(
                            "EngineState fork failed one or more atomic lifecycle proofs.",
                            errors);
                    }
                    finally
                    {
                        destinationProof?.Dispose();
                        destinationCheckpoint?.Dispose();
                        DisposeActiveSimulationIsolationCheckpoints(
                            activeSimulationsBefore);
                    }
                },
                rollbackExternalResources: () =>
                {
                    if (destinationRecord != null &&
                        _simulations.TryGetValue(forkId, out var destination) &&
                        ReferenceEquals(destination, destinationRecord) &&
                        !ReferenceEquals(destination, sourceRecord))
                    {
                        DestroyIsolatedSimulation(
                            OwnedSimulationDestroyParameters(destinationRecord));
                    }
                });
        }

        private SnapshotRecord RestoreEngineStateIntoFork(
            IsolatedSimulationRecord destination,
            SnapshotRecord source)
        {
            if (destination?.Battle == null)
                throw new ArgumentNullException(nameof(destination));
            if (source == null) throw new ArgumentNullException(nameof(source));
            if (source.SimulationBacteriaRuntime == null)
                throw new InvalidOperationException(
                    "Cannot fork an EngineState without its nonserialized Bacteria runtime.");
            if (string.Equals(
                    source.BattleIdentifier,
                    destination.SimulationId,
                    StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Fork destination must have a new battle identifier.");
            }

            var processRandom = UnityEngine.Random.state;
            SnapshotRecord checkpoint = null;
            try
            {
                UnityEngine.Random.state = source.UnityRandomState;
                destination.Battle.Deserialize(source.Serialized);
                destination.Battle.SetBattleIdentifier(destination.SimulationId);
                destination.Battle.DisableBattleAi();
                destination.Battle.RestoreBacteriaRuntimeSnapshot(
                    source.SimulationBacteriaRuntime);

                checkpoint = CaptureSimulationCheckpoint(
                    destination, source.UnityRandomState);
                if (!string.Equals(
                        checkpoint.BattleIdentifier,
                        destination.SimulationId,
                        StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Fork destination serializer did not retain its claimed battle identifier.");
                }
                VerifyForkSerializerIdentifierRewrite(
                    source.Serialized,
                    checkpoint.Serialized,
                    source.BattleIdentifier,
                    destination.SimulationId);
                if (!source.UnityRandomState.Equals(checkpoint.UnityRandomState))
                    throw new InvalidOperationException(
                        "Fork destination did not preserve the source EngineState RNG cursor.");
                if (!BacteriaRuntimeSnapshotsEqual(
                        source.SimulationBacteriaRuntime,
                        checkpoint.SimulationBacteriaRuntime))
                {
                    throw new InvalidOperationException(
                        "Fork destination did not preserve the source EngineState Bacteria runtime.");
                }
                var result = checkpoint;
                checkpoint = null;
                return result;
            }
            finally
            {
                checkpoint?.Dispose();
                UnityEngine.Random.state = processRandom;
            }
        }

        private void VerifyForkSourceUnchanged(
            IsolatedSimulationRecord sourceRecord,
            SnapshotRecord transactionEntry,
            SnapshotRecord sourceHandle,
            string sourceHandleHashBefore,
            BattleFacadeHandle live,
            LiveSourceIsolationCheckpoint liveBefore)
        {
            using (var sourceAfter = CaptureSimulationCheckpoint(
                       sourceRecord,
                       transactionEntry.UnityRandomState))
            {
                RequireExactEngineStateEquality(
                    transactionEntry,
                    sourceAfter,
                    "EngineState fork changed its source simulation.");
            }
            var sourceHandleHashAfter = CompleteEngineStateHash(sourceHandle);
            if (!string.Equals(
                    sourceHandleHashBefore,
                    sourceHandleHashAfter,
                    StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "EngineState fork changed its source opaque state record.");
            }
            var liveAfter = CaptureLiveSourceIsolationCheckpoint(live);
            var liveDifference = LiveSourceIsolationDifference(liveBefore, liveAfter);
            if (liveDifference != null)
                throw new InvalidOperationException(
                    "EngineState fork changed the complete live source: " + liveDifference + ".");
        }

        private Dictionary<string, ActiveSimulationIsolationCheckpoint>
            CaptureActiveSimulationIsolationCheckpoints(string excludedSimulationId)
        {
            var processRandom = UnityEngine.Random.state;
            var checkpoints = new Dictionary<string, ActiveSimulationIsolationCheckpoint>(
                StringComparer.Ordinal);
            try
            {
                foreach (var record in _simulations.Values
                             .Where(candidate =>
                                 !string.Equals(
                                     candidate.SimulationId,
                                     excludedSimulationId,
                                     StringComparison.Ordinal) &&
                                 candidate.Ready &&
                                 !candidate.Faulted))
                {
                    if (record.Battle == null ||
                        !record.BattlefieldClaimed ||
                        TryIsDisposed(record.OwningServerBattleManager) != false ||
                        TryIsBattlefieldClaimed(
                            record.OwningServerBattleManager,
                            record.SimulationId) != true ||
                        !TryVerifySimulationContextFrozen(record, out _))
                    {
                        throw new InvalidOperationException(
                            "An active simulation lacked provable ownership or freeze topology before fork.");
                    }
                    UnityEngine.Random.state = record.UnityRandomState;
                    checkpoints.Add(record.SimulationId, new ActiveSimulationIsolationCheckpoint
                    {
                        Record = record,
                        State = CaptureSimulationCheckpoint(record, record.UnityRandomState),
                        RandomState = record.UnityRandomState
                    });
                }
                return checkpoints;
            }
            catch
            {
                DisposeActiveSimulationIsolationCheckpoints(checkpoints);
                throw;
            }
            finally
            {
                UnityEngine.Random.state = processRandom;
            }
        }

        private static void DisposeActiveSimulationIsolationCheckpoints(
            Dictionary<string, ActiveSimulationIsolationCheckpoint> checkpoints)
        {
            if (checkpoints == null) return;
            foreach (var checkpoint in checkpoints.Values)
            {
                checkpoint?.State?.Dispose();
                if (checkpoint != null) checkpoint.State = null;
            }
            checkpoints.Clear();
        }

        private void VerifyActiveSimulationIsolationCheckpoints(
            Dictionary<string, ActiveSimulationIsolationCheckpoint> before,
            string excludedSimulationId)
        {
            if (before == null) throw new ArgumentNullException(nameof(before));
            var processRandom = UnityEngine.Random.state;
            try
            {
                var current = _simulations.Values
                    .Where(candidate =>
                        !string.Equals(
                            candidate.SimulationId,
                            excludedSimulationId,
                            StringComparison.Ordinal) &&
                        candidate.Ready &&
                        !candidate.Faulted)
                    .ToArray();
                if (current.Length != before.Count ||
                    current.Any(candidate => !before.ContainsKey(candidate.SimulationId)))
                {
                    throw new InvalidOperationException(
                        "EngineState fork changed the set of pre-existing active simulations.");
                }

                foreach (var pair in before)
                {
                    if (!_simulations.TryGetValue(pair.Key, out var record) ||
                        !ReferenceEquals(record, pair.Value.Record) ||
                        !record.Ready ||
                        record.Faulted ||
                        record.Battle == null ||
                        !record.BattlefieldClaimed ||
                        TryIsDisposed(record.OwningServerBattleManager) != false ||
                        TryIsBattlefieldClaimed(
                            record.OwningServerBattleManager,
                            record.SimulationId) != true ||
                        !TryVerifySimulationContextFrozen(record, out _) ||
                        !record.UnityRandomState.Equals(pair.Value.RandomState))
                    {
                        throw new InvalidOperationException(
                            "EngineState fork changed a pre-existing simulation's ownership, topology, or RNG.");
                    }
                    UnityEngine.Random.state = pair.Value.RandomState;
                    using (var after = CaptureSimulationCheckpoint(
                               record,
                               pair.Value.RandomState))
                    {
                        RequireExactEngineStateEquality(
                            pair.Value.State,
                            after,
                            "EngineState fork changed a pre-existing active simulation.");
                    }
                }
            }
            finally
            {
                UnityEngine.Random.state = processRandom;
            }
        }

        private static void RequireExactEngineStateEquality(
            SnapshotRecord expected,
            SnapshotRecord actual,
            string message)
        {
            if (expected == null || actual == null ||
                !string.Equals(expected.Serialized, actual.Serialized, StringComparison.Ordinal) ||
                !string.Equals(expected.StateHash, actual.StateHash, StringComparison.Ordinal) ||
                !string.Equals(
                    expected.EngineStateHash, actual.EngineStateHash, StringComparison.Ordinal) ||
                !expected.UnityRandomState.Equals(actual.UnityRandomState) ||
                !BacteriaRuntimeSnapshotsEqual(
                    expected.SimulationBacteriaRuntime,
                    actual.SimulationBacteriaRuntime))
            {
                throw new InvalidOperationException(message);
            }
        }

        private static void VerifyForkSerializerIdentifierRewrite(
            string sourceSerialized,
            string destinationSerialized,
            string sourceBattleIdentifier,
            string destinationBattleIdentifier)
        {
            if (string.IsNullOrWhiteSpace(sourceBattleIdentifier) ||
                string.IsNullOrWhiteSpace(destinationBattleIdentifier) ||
                string.Equals(
                    sourceBattleIdentifier,
                    destinationBattleIdentifier,
                    StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Fork serializer comparison requires two distinct battle identifiers.");
            }

            JToken source;
            JToken destination;
            try
            {
                source = JToken.Parse(sourceSerialized);
                destination = JToken.Parse(destinationSerialized);
            }
            catch (Exception ex)
            {
                throw new InvalidOperationException(
                    "Fork serializer payloads could not be structurally compared as JSON.", ex);
            }

            var rewrittenIdentifiers = 0;
            VerifyForkSerializerToken(
                source,
                destination,
                "$",
                false,
                sourceBattleIdentifier,
                destinationBattleIdentifier,
                ref rewrittenIdentifiers);
            if (rewrittenIdentifiers < 1)
                throw new InvalidOperationException(
                    "Fork serializer comparison found no BattleIdentifier rewrite.");
        }

        private static void VerifyForkSerializerToken(
            JToken source,
            JToken destination,
            string path,
            bool battleIdentifierValue,
            string sourceBattleIdentifier,
            string destinationBattleIdentifier,
            ref int rewrittenIdentifiers)
        {
            if (source == null || destination == null)
            {
                if (!ReferenceEquals(source, destination))
                    throw new InvalidOperationException(
                        "Fork serializer structure differs at " + path + ".");
                return;
            }
            if (source.Type != destination.Type)
                throw new InvalidOperationException(
                    "Fork serializer token type differs at " + path + ".");

            if (source is JObject sourceObject && destination is JObject destinationObject)
            {
                var sourceProperties = sourceObject.Properties().ToDictionary(
                    property => property.Name,
                    property => property.Value,
                    StringComparer.Ordinal);
                var destinationProperties = destinationObject.Properties().ToDictionary(
                    property => property.Name,
                    property => property.Value,
                    StringComparer.Ordinal);
                if (sourceProperties.Count != destinationProperties.Count ||
                    sourceProperties.Keys.Any(key => !destinationProperties.ContainsKey(key)))
                {
                    throw new InvalidOperationException(
                        "Fork serializer object fields differ at " + path + ".");
                }
                foreach (var property in sourceProperties.OrderBy(
                             item => item.Key, StringComparer.Ordinal))
                {
                    VerifyForkSerializerToken(
                        property.Value,
                        destinationProperties[property.Key],
                        path + "." + property.Key,
                        IsSerializedBattleIdentifierProperty(property.Key),
                        sourceBattleIdentifier,
                        destinationBattleIdentifier,
                        ref rewrittenIdentifiers);
                }
                return;
            }

            if (source is JArray sourceArray && destination is JArray destinationArray)
            {
                if (sourceArray.Count != destinationArray.Count)
                    throw new InvalidOperationException(
                        "Fork serializer array length differs at " + path + ".");
                for (var index = 0; index < sourceArray.Count; index++)
                {
                    VerifyForkSerializerToken(
                        sourceArray[index],
                        destinationArray[index],
                        path + "[" + index + "]",
                        false,
                        sourceBattleIdentifier,
                        destinationBattleIdentifier,
                        ref rewrittenIdentifiers);
                }
                return;
            }

            if (battleIdentifierValue &&
                source.Type == JTokenType.String &&
                string.Equals(
                    source.Value<string>(),
                    sourceBattleIdentifier,
                    StringComparison.Ordinal))
            {
                if (destination.Type != JTokenType.String ||
                    !string.Equals(
                        destination.Value<string>(),
                        destinationBattleIdentifier,
                        StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Fork serializer retained a source BattleIdentifier at " + path + ".");
                }
                rewrittenIdentifiers++;
                return;
            }
            if (JToken.DeepEquals(source, destination)) return;
            throw new InvalidOperationException(
                "Fork serializer value differs outside BattleIdentifier at " + path + ".");
        }

        private static bool IsSerializedBattleIdentifierProperty(string propertyName)
        {
            // SoC's current Unity serializer writes the backing field while other
            // supported serializers can expose the public property. Keep this exact:
            // no fuzzy suffix/case match may authorize another identifier rewrite.
            return string.Equals(
                       propertyName, "_battleIdentifier", StringComparison.Ordinal) ||
                   string.Equals(
                       propertyName, "BattleIdentifier", StringComparison.Ordinal);
        }

        private object SimulationRestoreEngineState(JObject parameters)
        {
            RequireOnlyFields(
                parameters, "battle.sim.restore_state", "simulation_id", "state_id");
            var record = RequireSimulation(parameters);
            var stateId = RequireHandleIdentifier(
                parameters, "state_id", "battle.sim.restore_state");
            var state = RequireOwnedEngineStateSnapshot(
                record, stateId, "battle.sim.restore_state");

            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStateWithStagedRandom,
                "engine_state_restore",
                transaction =>
                {
                    RestoreSimulationSnapshotCore(record, state);
                    UnityEngine.Random.state = state.UnityRandomState;
                    var capture = CaptureObservation(record.Battle);
                    transaction.StageRandom(state.UnityRandomState);
                    transaction.StageAnchor(capture);
                    using (var restoredProof = CaptureSimulationCheckpoint(
                               record,
                               state.UnityRandomState))
                    {
                        if (!string.Equals(
                                restoredProof.EngineStateHash,
                                state.EngineStateHash,
                                StringComparison.Ordinal))
                        {
                            throw new InvalidOperationException(
                                "AgentObservation materialization changed the restored complete EngineState.");
                        }
                    }
                    return new
                    {
                        schema = EngineStateRestoreSchema,
                        simulation_id = record.SimulationId,
                        state_id = stateId,
                        state_hash = state.EngineStateHash,
                        restored = true,
                        observation = capture.Observation
                    };
                });
        }

        private object SimulationReleaseEngineState(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.release_engine_state",
                "simulation_id",
                "state_id");
            var record = RequireSimulation(parameters);
            var stateId = RequireHandleIdentifier(
                parameters, "state_id", "battle.sim.release_engine_state");
            RequireExactSdkIdentifier(
                stateId,
                ResourceHandleDomain.EngineState,
                "battle.sim.release_engine_state state_id");
            if (!_snapshots.TryGetValue(stateId, out var existing))
            {
                var reason = _sdkEngineStateTombstones.TryAcknowledgeAbsent(
                                 stateId,
                                 SimulationSnapshotOwnerKey(record),
                                 ResourceHandleDomain.EngineState)
                    ? "already_absent"
                    : "not_found";
                return new
                {
                    schema = EngineStateReleaseSchema,
                    simulation_id = record.SimulationId,
                    state_id = stateId,
                    released = false,
                    reason
                };
            }
            RequireOwnedEngineStateSnapshot(
                record, stateId, "battle.sim.release_engine_state", existing);
            var released = _snapshots.Remove(stateId);
            if (released)
            {
                Exception tombstoneError = null;
                Exception disposeError = null;
                try
                {
                    try
                    {
                        _sdkEngineStateTombstones.Touch(
                            stateId,
                            SimulationSnapshotOwnerKey(record),
                            ResourceHandleDomain.EngineState);
                    }
                    catch (Exception ex) { tombstoneError = ex; }
                }
                finally
                {
                    try { existing.Dispose(); }
                    catch (Exception ex) { disposeError = ex; }
                }
                ThrowSnapshotReleaseErrors(
                    tombstoneError,
                    disposeError,
                    "EngineState release completed with cleanup errors.");
            }
            return new
            {
                schema = EngineStateReleaseSchema,
                simulation_id = record.SimulationId,
                state_id = stateId,
                released
            };
        }

        private object SimulationEngineStateHash(JObject parameters)
        {
            RequireOnlyFields(
                parameters, "battle.sim.engine_state_hash", "simulation_id");
            var record = RequireSimulation(parameters);
            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStatePreserveRandom,
                "engine_state_hash",
                transaction =>
                {
                    using (var proof = CaptureSimulationCheckpoint(
                               record,
                               transaction.Entry.UnityRandomState))
                    {
                        if (!string.Equals(
                                proof.EngineStateHash,
                                transaction.Entry.EngineStateHash,
                                StringComparison.Ordinal))
                        {
                            throw new InvalidOperationException(
                                "EngineState hash materialization changed the complete simulation state.");
                        }
                        return new
                        {
                            schema = EngineStateHashSchema,
                            simulation_id = record.SimulationId,
                            state_hash = transaction.Entry.EngineStateHash,
                            policy_visible = false
                        };
                    }
                });
        }

        private string ReserveRequestedEngineStateId(
            IsolatedSimulationRecord record,
            JObject parameters,
            string operation)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            var stateId = RequireHandleIdentifier(
                parameters, "requested_state_id", operation);
            RequireExactSdkIdentifier(
                stateId,
                ResourceHandleDomain.EngineState,
                operation + " requested_state_id");
            if (_snapshots.ContainsKey(stateId) ||
                _sdkEngineStateTombstones.ContainsIdentifier(stateId) ||
                _sdkSnapshotTombstones.ContainsIdentifier(stateId))
            {
                throw new InvalidOperationException(
                    "EngineState identifier has already been issued and cannot be reused.");
            }
            _sdkEngineStateTombstones.Touch(
                stateId,
                SimulationSnapshotOwnerKey(record),
                ResourceHandleDomain.EngineState);
            return stateId;
        }

        private string ReserveRequestedSnapshotId(
            string ownerKey,
            JObject parameters,
            string operation)
        {
            if (string.IsNullOrWhiteSpace(ownerKey))
                throw new ArgumentException("Snapshot owner key must be non-empty.", nameof(ownerKey));
            var snapshotId = RequireHandleIdentifier(
                parameters, "requested_snapshot_id", operation);
            RequireExactSdkIdentifier(
                snapshotId,
                ResourceHandleDomain.LegacySnapshot,
                operation + " requested_snapshot_id");
            if (_snapshots.ContainsKey(snapshotId) ||
                _sdkSnapshotTombstones.ContainsIdentifier(snapshotId) ||
                _sdkEngineStateTombstones.ContainsIdentifier(snapshotId))
            {
                throw new InvalidOperationException(
                    "Snapshot identifier has already been issued and cannot be reused.");
            }
            _sdkSnapshotTombstones.Touch(
                snapshotId,
                ownerKey,
                ResourceHandleDomain.LegacySnapshot);
            return snapshotId;
        }

        private static string LiveSnapshotOwnerKey(BattleFacadeHandle battle)
        {
            if (battle == null) throw new ArgumentNullException(nameof(battle));
            return "live:" + battle.BattleIdentifier;
        }

        private static string SimulationSnapshotOwnerKey(IsolatedSimulationRecord record)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            return "simulation:" + record.SimulationId;
        }

        private bool IsRequestedSnapshotTombstone(string snapshotId, string ownerKey)
        {
            return _sdkSnapshotTombstones.TryAcknowledgeAbsent(
                snapshotId,
                ownerKey,
                ResourceHandleDomain.LegacySnapshot);
        }

        private static object EngineStateHandleResponse(
            IsolatedSimulationRecord record,
            string stateId,
            SnapshotRecord state,
            string operation,
            string sourceStateId)
        {
            return new
            {
                schema = EngineStateHandleSchema,
                operation,
                simulation_id = record.SimulationId,
                state_id = stateId,
                state_hash = state.EngineStateHash,
                source_state_id = sourceStateId,
                opaque = true,
                complete = true,
                policy_visible = false,
                rng_semantics = FixedHiddenRngExactReplay
            };
        }

        private SnapshotRecord RequireOwnedEngineStateSnapshot(
            IsolatedSimulationRecord record,
            string stateId,
            string operation,
            SnapshotRecord knownState = null)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            RequireExactSdkIdentifier(
                stateId,
                ResourceHandleDomain.EngineState,
                operation + " state_id");
            var state = knownState;
            if (state == null && !_snapshots.TryGetValue(stateId, out state))
                throw new KeyNotFoundException(
                    operation + ": requested handle is unavailable for this authority domain.");
            if (state.HandleDomain != ResourceHandleDomain.EngineState ||
                !string.Equals(
                    state.OwnerKey,
                    SimulationSnapshotOwnerKey(record),
                    StringComparison.Ordinal) ||
                !string.Equals(state.SimulationId, record.SimulationId, StringComparison.Ordinal) ||
                !ReferenceEquals(state.OwningServerBattleManager, record.OwningServerBattleManager))
            {
                throw new InvalidOperationException(
                    operation + ": requested handle is unavailable for this authority domain.");
            }
            if (record.RootProvenance == SimulationRootProvenance.Unknown ||
                state.RootProvenance != record.RootProvenance)
            {
                throw new InvalidOperationException(
                    operation + ": requested handle has missing or mismatched root provenance.");
            }
            var verifiedHash = CompleteEngineStateHash(state);
            if (!string.Equals(
                    verifiedHash, state.EngineStateHash, StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    operation + ": requested complete state failed its integrity proof.");
            }
            return state;
        }

        private SnapshotRecord RequireOwnedSimulationLegacySnapshot(
            IsolatedSimulationRecord record,
            string snapshotId,
            string operation,
            SnapshotRecord knownSnapshot = null)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            RequireExactSdkIdentifier(
                snapshotId,
                ResourceHandleDomain.LegacySnapshot,
                operation + " snapshot_id");
            var snapshot = knownSnapshot;
            if (snapshot == null && !_snapshots.TryGetValue(snapshotId, out snapshot))
                throw new KeyNotFoundException(
                    operation + ": requested handle is unavailable for this authority domain.");
            if (snapshot.HandleDomain != ResourceHandleDomain.LegacySnapshot ||
                !string.Equals(
                    snapshot.OwnerKey,
                    SimulationSnapshotOwnerKey(record),
                    StringComparison.Ordinal) ||
                !string.Equals(
                    snapshot.SimulationId,
                    record.SimulationId,
                    StringComparison.Ordinal) ||
                !ReferenceEquals(
                    snapshot.OwningServerBattleManager,
                    record.OwningServerBattleManager))
            {
                throw new InvalidOperationException(
                    operation + ": requested handle is unavailable for this authority domain.");
            }
            if (record.RootProvenance == SimulationRootProvenance.Unknown ||
                snapshot.RootProvenance != record.RootProvenance)
            {
                throw new InvalidOperationException(
                    operation + ": requested handle has missing or mismatched root provenance.");
            }
            RequireCompleteSnapshotIntegrity(snapshot, operation);
            return snapshot;
        }

        private SnapshotRecord RequireOwnedLiveLegacySnapshot(
            BattleFacadeHandle battle,
            string snapshotId,
            string operation,
            SnapshotRecord knownSnapshot = null)
        {
            if (battle == null) throw new ArgumentNullException(nameof(battle));
            RequireExactSdkIdentifier(
                snapshotId,
                ResourceHandleDomain.LegacySnapshot,
                operation + " snapshot_id");
            var snapshot = knownSnapshot;
            if (snapshot == null && !_snapshots.TryGetValue(snapshotId, out snapshot))
                throw new KeyNotFoundException(
                    operation + ": requested handle is unavailable for this authority domain.");
            if (snapshot.HandleDomain != ResourceHandleDomain.LegacySnapshot ||
                !string.Equals(
                    snapshot.OwnerKey,
                    LiveSnapshotOwnerKey(battle),
                    StringComparison.Ordinal) ||
                !string.IsNullOrWhiteSpace(snapshot.SimulationId) ||
                !ReferenceEquals(snapshot.OwningServerBattleManager, _serverBattleManager) ||
                !string.Equals(
                    snapshot.BattleIdentifier,
                    battle.BattleIdentifier,
                    StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    operation + ": requested handle is unavailable for this authority domain.");
            }
            RequireCompleteSnapshotIntegrity(snapshot, operation);
            return snapshot;
        }

        private static void RequireCompleteSnapshotIntegrity(
            SnapshotRecord snapshot,
            string operation)
        {
            var verifiedHash = CompleteEngineStateHash(snapshot);
            if (!string.Equals(
                    verifiedHash,
                    snapshot.EngineStateHash,
                    StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    operation + ": requested complete state failed its integrity proof.");
            }
        }

        private object SimulationLoadState(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            var snapshotId = RequireSnapshotId(parameters, "battle.sim.load_state");
            var snapshot = RequireOwnedSimulationLegacySnapshot(
                record, snapshotId, "battle.sim.load_state");

            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.CommitStateWithStagedRandom,
                "load_state",
                transaction =>
                {
                    RestoreSimulationSnapshotCore(record, snapshot);
                    UnityEngine.Random.state = snapshot.UnityRandomState;
                    var capture = CaptureObservation(record.Battle);
                    transaction.StageRandom(snapshot.UnityRandomState);
                    transaction.StageAnchor(capture);
                    return capture.Observation;
                });
        }

        private object SimulationReleaseState(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.release_state",
                "simulation_id",
                "snapshot_id");
            var record = RequireSimulation(parameters);
            var snapshotId = RequireSnapshotId(parameters, "battle.sim.release_state");
            if (!_snapshots.TryGetValue(snapshotId, out var snapshot))
            {
                var reason = IsRequestedSnapshotTombstone(
                    snapshotId, SimulationSnapshotOwnerKey(record))
                    ? "already_absent"
                    : "not_found";
                return new
                {
                    snapshot_id = snapshotId,
                    simulation_id = record.SimulationId,
                    released = false,
                    reason
                };
            }
            RequireOwnedSimulationLegacySnapshot(
                record, snapshotId, "battle.sim.release_state", snapshot);

            var released = _snapshots.Remove(snapshotId);
            if (released)
            {
                Exception tombstoneError = null;
                Exception disposeError = null;
                try
                {
                    try
                    {
                        _sdkSnapshotTombstones.Touch(
                            snapshotId,
                            SimulationSnapshotOwnerKey(record),
                            ResourceHandleDomain.LegacySnapshot);
                    }
                    catch (Exception ex) { tombstoneError = ex; }
                }
                finally
                {
                    try { snapshot.Dispose(); }
                    catch (Exception ex) { disposeError = ex; }
                }
                ThrowSnapshotReleaseErrors(
                    tombstoneError,
                    disposeError,
                    "Simulation snapshot release completed with cleanup errors.");
            }
            return new
            {
                snapshot_id = snapshotId,
                simulation_id = record.SimulationId,
                released
            };
        }

        private object SimulationBranchStep(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.branch_step",
                "simulation_id",
                "snapshot_id",
                "action",
                "expected",
                "include_debug_state");
            var record = RequireSimulation(parameters);
            var snapshotId = RequireSnapshotId(parameters, "battle.sim.branch_step");
            var snapshot = RequireOwnedSimulationLegacySnapshot(
                record, snapshotId, "battle.sim.branch_step");
            return SimulationOwnedStateStep(
                record,
                snapshot,
                parameters,
                "battle.sim.branch_step",
                LegacySimulationBranchStepSchema);
        }

        private object SimulationEngineStateStep(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.sim.engine_state_step",
                "simulation_id",
                "state_id",
                "action",
                "expected",
                "include_debug_state");
            var record = RequireSimulation(parameters);
            var stateId = RequireHandleIdentifier(
                parameters, "state_id", "battle.sim.engine_state_step");
            var state = RequireOwnedEngineStateSnapshot(
                record, stateId, "battle.sim.engine_state_step");
            return SimulationOwnedStateStep(
                record,
                state,
                parameters,
                "battle.sim.engine_state_step",
                EngineStateStepSchema);
        }

        private object SimulationOwnedStateStep(
            IsolatedSimulationRecord record,
            SnapshotRecord snapshot,
            JObject parameters,
            string operation,
            string responseSchema)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            if (snapshot == null) throw new ArgumentNullException(nameof(snapshot));
            if (string.IsNullOrWhiteSpace(operation))
                throw new ArgumentException("Branch operation must be non-empty.", nameof(operation));
            if (string.IsNullOrWhiteSpace(responseSchema))
                throw new ArgumentException("Branch response schema must be non-empty.", nameof(responseSchema));

            var action = parameters?["action"] as JObject
                ?? throw new ArgumentException(operation + " requires an object action");
            JObject expected;
            var expectedToken = parameters?["expected"];
            if (expectedToken == null)
                expected = new JObject();
            else if (expectedToken is JObject expectedObject)
                expected = (JObject)expectedObject.DeepClone();
            else
                throw new ArgumentException(operation + " expected must be an object when provided");
            expected["state_hash"] = snapshot.StateHash;
            var includeDebugToken = parameters?["include_debug_state"];
            if (includeDebugToken != null && includeDebugToken.Type != JTokenType.Boolean)
                throw new ArgumentException(
                    operation + " include_debug_state must be a JSON boolean when provided");
            var includeDebugState = includeDebugToken?.Value<bool>() ?? false;

            return RunSimulationQueueIsolation(
                record,
                () =>
                {
                    var source = TryGetBattle(out var live, out _) ? live : null;
                    var sourceBefore = CaptureLiveSourceIsolationCheckpoint(source);
                    SimulationBranchTransactionResult branchResponse = null;
                    Exception branchError = null;
                    try
                    {
                        branchResponse = RunSimulationTransaction(
                    record,
                    SimulationTransactionMode.RestoreEntryAlways,
                    operation,
                    transaction =>
                    {
                        RestoreSimulationSnapshotCore(record, snapshot);
                        UnityEngine.Random.state = snapshot.UnityRandomState;
                        var stepResult = Step(record.Battle, new JObject
                        {
                            ["action"] = action.DeepClone(),
                            ["expected"] = expected.DeepClone()
                        }, () => SettleSimulationAfterAction(record));

                        JToken debugState = null;
                        object debugRuntime = null;
                        if (includeDebugState)
                        {
                            var successorSerialized = record.Battle.Serialize();
                            debugState = ParseJsonOrString(successorSerialized);
                            debugRuntime = new
                            {
                                successor_state_hash = Sha256(successorSerialized),
                                bacteria_modifier_sets = record.Battle.GetBacteriaModifierSnapshot().Count,
                                bacteria_change_set_dirty = record.Battle.IsBacteriaChangeSetDirty()
                            };
                        }

                        return new SimulationBranchTransactionResult
                        {
                            EntryStateHash = transaction.Entry.StateHash,
                            Step = stepResult,
                            DebugState = debugState,
                            DebugRuntime = debugRuntime
                        };
                            });
                    }
                    catch (Exception ex)
                    {
                        branchError = ex;
                    }

                    Exception sourceIsolationError = null;
                    try
                    {
                        var sourceAfter = CaptureLiveSourceIsolationCheckpoint(source);
                        var difference = LiveSourceIsolationDifference(sourceBefore, sourceAfter);
                        if (difference != null)
                            throw new InvalidOperationException(difference);
                    }
                    catch (Exception ex)
                    {
                        sourceIsolationError = ex;
                        PoisonSimulationBackend(
                            record,
                            "Isolated branch could not prove complete live-source isolation: " +
                            Unwrap(ex).Message);
                    }

                    if (branchError != null && sourceIsolationError != null)
                    {
                        throw new AggregateException(
                            "Isolated branch failed and complete live-source isolation could not be proven.",
                            branchError, sourceIsolationError);
                    }
                    if (sourceIsolationError != null)
                    {
                        throw new InvalidOperationException(
                            "Isolated simulation branch did not preserve the complete live source state.",
                            sourceIsolationError);
                    }
                    if (branchError != null)
                    {
                        ExceptionDispatchInfo.Capture(branchError).Throw();
                        throw new InvalidOperationException("Unreachable isolated branch error path.");
                    }

                    return new
                    {
                        schema = responseSchema,
                        step = branchResponse.Step,
                        simulation_id = record.SimulationId,
                        base_restored = true,
                        entry_state_hash = branchResponse.EntryStateHash,
                        branch_base_state_hash = snapshot.StateHash,
                        rng_state_restored = true,
                        rng_semantics = "fixed_hidden_rng_exact_replay",
                        presentation_suppressed = true,
                        source_live_unchanged = true,
                        source_live_json_unchanged = true,
                        source_live_bacteria_unchanged = true,
                        source_live_rng_unchanged = true,
                        debug_state = branchResponse.DebugState,
                        debug_runtime = branchResponse.DebugRuntime
                    };
                },
                onSuppressed: suppressed =>
                {
                    record.LastSuppressedClientDispatchMessages = suppressed;
                    record.SuppressedClientDispatchMessages += suppressed;
                });
        }

        private object SimulationBatchBranchStep(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            var snapshotId = RequireSnapshotId(parameters, "battle.sim.batch_branch_step");
            var snapshot = RequireOwnedSimulationLegacySnapshot(
                record, snapshotId, "battle.sim.batch_branch_step");

            if (!(parameters?["actions"] is JArray actionTokens))
                throw new ArgumentException("battle.sim.batch_branch_step requires an actions array");
            if (actionTokens.Count < 1 || actionTokens.Count > MaxSimulationBatchBranches)
                throw new ArgumentOutOfRangeException(
                    "actions",
                    "battle.sim.batch_branch_step actions must contain between 1 and " +
                    MaxSimulationBatchBranches + " entries");

            var actions = new List<JObject>(actionTokens.Count);
            for (var index = 0; index < actionTokens.Count; index++)
            {
                if (!(actionTokens[index] is JObject action))
                    throw new ArgumentException(
                        "battle.sim.batch_branch_step actions[" + index + "] must be an object");
                var actionTypeToken = action["type"];
                if (actionTypeToken == null || actionTypeToken.Type != JTokenType.String ||
                    string.IsNullOrWhiteSpace(actionTypeToken.Value<string>()))
                {
                    throw new ArgumentException(
                        "battle.sim.batch_branch_step actions[" + index + "].type must be a non-empty string");
                }
                actions.Add((JObject)action.DeepClone());
            }

            JObject expected;
            var expectedToken = parameters?["expected"];
            if (expectedToken == null || expectedToken.Type == JTokenType.Null)
            {
                expected = new JObject();
            }
            else if (expectedToken is JObject expectedObject)
            {
                expected = (JObject)expectedObject.DeepClone();
            }
            else
            {
                throw new ArgumentException(
                    "battle.sim.batch_branch_step expected must be an object or null");
            }
            var unexpectedExpectedFields = expected.Properties()
                .Select(property => property.Name)
                .Where(name => name != "troop_id" && name != "team_id")
                .OrderBy(name => name, StringComparer.Ordinal)
                .ToArray();
            if (unexpectedExpectedFields.Length != 0)
            {
                throw new ArgumentException(
                    "battle.sim.batch_branch_step expected has unsupported fields: " +
                    string.Join(",", unexpectedExpectedFields));
            }
            ReadOptionalInt(expected["troop_id"], "expected.troop_id");
            ReadOptionalInt(expected["team_id"], "expected.team_id");

            var includeDebugState = false;
            var includeDebugToken = parameters?["include_debug_state"];
            if (includeDebugToken != null && includeDebugToken.Type != JTokenType.Null)
            {
                if (includeDebugToken.Type != JTokenType.Boolean)
                    throw new ArgumentException(
                        "battle.sim.batch_branch_step include_debug_state must be a boolean");
                includeDebugState = includeDebugToken.Value<bool>();
            }

            return RunSimulationTransaction(
                record,
                SimulationTransactionMode.RestoreEntryAlways,
                "batch_branch_step",
                transaction =>
                {
                    var source = TryGetBattle(out var live, out _) ? live : null;
                    var sourceBefore = CaptureLiveSourceIsolationCheckpoint(source);
                    var branches = new List<object>(actions.Count);
                    var batchWatch = System.Diagnostics.Stopwatch.StartNew();
                    Exception batchError = null;
                    try
                    {
                        foreach (var action in actions)
                        {
                            branches.Add(SimulationBranchStep(new JObject
                            {
                                ["simulation_id"] = record.SimulationId,
                                ["snapshot_id"] = snapshotId,
                                ["action"] = action.DeepClone(),
                                ["expected"] = expected.DeepClone(),
                                ["include_debug_state"] = includeDebugState
                            }));
                        }
                    }
                    catch (Exception ex)
                    {
                        batchError = ex;
                    }
                    finally
                    {
                        batchWatch.Stop();
                    }

                    Exception sourceIsolationError = null;
                    try
                    {
                        var sourceAfter = CaptureLiveSourceIsolationCheckpoint(source);
                        var difference = LiveSourceIsolationDifference(sourceBefore, sourceAfter);
                        if (difference != null)
                            throw new InvalidOperationException(difference);
                    }
                    catch (Exception ex)
                    {
                        sourceIsolationError = ex;
                        PoisonSimulationBackend(
                            record,
                            "Isolated batch branch could not prove complete live-source isolation: " +
                            Unwrap(ex).Message);
                    }

                    if (batchError != null && sourceIsolationError != null)
                    {
                        throw new AggregateException(
                            "Isolated batch branch failed and complete live-source isolation could not be proven.",
                            batchError, sourceIsolationError);
                    }
                    if (sourceIsolationError != null)
                    {
                        throw new InvalidOperationException(
                            "Isolated batch branch did not preserve the complete live source state.",
                            sourceIsolationError);
                    }
                    if (batchError != null)
                    {
                        ExceptionDispatchInfo.Capture(batchError).Throw();
                        throw new InvalidOperationException("Unreachable isolated batch-branch error path.");
                    }

                    return new
                    {
                        schema = "soc-sim-batch-branch/0.6",
                        simulation_id = record.SimulationId,
                        snapshot_id = snapshotId,
                        count = branches.Count,
                        entry_state_hash = transaction.Entry.StateHash,
                        branch_base_state_hash = snapshot.StateHash,
                        base_restored = true,
                        rng_state_restored = true,
                        rng_semantics = "fixed_hidden_rng_exact_replay",
                        presentation_suppressed = true,
                        source_live_unchanged = true,
                        source_live_json_unchanged = true,
                        source_live_bacteria_unchanged = true,
                        source_live_rng_unchanged = true,
                        batch_elapsed_ms = batchWatch.Elapsed.TotalMilliseconds,
                        branches = branches.ToArray()
                    };
                });
        }

        private enum SimulationTransactionMode
        {
            CommitStatePreserveRandom,
            CommitStateWithStagedRandom,
            RestoreEntryAlways
        }

        private sealed class SimulationTransactionContext
        {
            public readonly SnapshotRecord Entry;
            public readonly string Operation;
            public bool HasRandomToCommit;
            public UnityEngine.Random.State RandomToCommit;
            public ObservationCapture Anchor;
            public int SuppressedMessages;
            public bool StateMutationCommitted;

            public SimulationTransactionContext(SnapshotRecord entry, string operation)
            {
                Entry = entry ?? throw new ArgumentNullException(nameof(entry));
                Operation = operation;
            }

            public void StageRandom(UnityEngine.Random.State state)
            {
                HasRandomToCommit = true;
                RandomToCommit = state;
            }

            public void StageAnchor(ObservationCapture capture)
            {
                Anchor = capture ?? throw new ArgumentNullException(nameof(capture));
            }

            public void MarkStateMutation()
            {
                StateMutationCommitted = true;
            }

            public void AddSuppressedMessages(int count)
            {
                if (count > 0) SuppressedMessages += count;
            }
        }

        private sealed class SimulationBranchTransactionResult
        {
            public string EntryStateHash;
            public object Step;
            public JToken DebugState;
            public object DebugRuntime;
        }

        private sealed class LiveSourceIsolationCheckpoint
        {
            public BattleFacadeHandle Battle;
            public string BattleIdentifier;
            public string Serialized;
            public string StateHash;
            public BacteriaRuntimeSnapshot BacteriaRuntime;
            public string BacteriaFingerprint;
            public string OpaqueIdentityRegistryFingerprint;
            public UnityEngine.Random.State ProcessRandomState;
        }

        private static SnapshotRecord CloneSnapshotRecord(
            SnapshotRecord snapshot,
            ResourceHandleDomain targetDomain,
            string targetOwnerKey)
        {
            if (snapshot == null) throw new ArgumentNullException(nameof(snapshot));
            if (targetDomain == ResourceHandleDomain.InternalCheckpoint)
                throw new ArgumentException(
                    "Published snapshot cloning requires a public resource domain.",
                    nameof(targetDomain));
            if (string.IsNullOrWhiteSpace(targetOwnerKey))
                throw new ArgumentException(
                    "Published snapshot cloning requires an owner key.",
                    nameof(targetOwnerKey));
            SnapshotRecord clone = null;
            try
            {
                clone = new SnapshotRecord
                {
                    HandleDomain = targetDomain,
                    OwnerKey = targetOwnerKey,
                    RootProvenance = snapshot.RootProvenance,
                    BattleIdentifier = snapshot.BattleIdentifier,
                    SimulationId = snapshot.SimulationId,
                    OwningServerBattleManager = snapshot.OwningServerBattleManager,
                    StateHash = snapshot.StateHash,
                    EngineStateHash = snapshot.EngineStateHash,
                    Serialized = snapshot.Serialized,
                    UnityRandomState = snapshot.UnityRandomState,
                    SimulationBacteriaRuntime = CloneBacteriaRuntimeSnapshot(
                        snapshot.SimulationBacteriaRuntime),
                    OpaqueIdentityRegistrySnapshot =
                        snapshot.OpaqueIdentityRegistrySnapshot?.DeepClone()
                };
                var verified = CompleteEngineStateHash(clone);
                if (!string.Equals(
                        verified,
                        clone.EngineStateHash,
                        StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Cloned complete snapshot did not preserve its complete-state hash.");
                }
                var result = clone;
                clone = null;
                return result;
            }
            finally
            {
                clone?.Dispose();
            }
        }

        private static BacteriaRuntimeSnapshot CloneBacteriaRuntimeSnapshot(
            BacteriaRuntimeSnapshot snapshot)
        {
            if (snapshot == null) return null;
            var clone = new BacteriaRuntimeSnapshot
            {
                HighestChildId = snapshot.HighestChildId,
                // Modifier/change objects are treated as immutable engine values by
                // snapshot restore.  Every mutable collection that owns/reorders those
                // values is duplicated so logical handles cannot affect each other.
                ModifierSets = new List<object>(
                    snapshot.ModifierSets ?? new List<object>()),
                ImmutableFingerprint = snapshot.ImmutableFingerprint
            };
            foreach (var pair in snapshot.Instances)
            {
                var source = pair.Value
                    ?? throw new InvalidOperationException(
                        "Cannot clone a Bacteria snapshot containing a null instance.");
                clone.Instances[pair.Key] = new BacteriaInstanceRuntimeSnapshot
                {
                    RuntimeTypeName = source.RuntimeTypeName,
                    ScalarFields = new Dictionary<string, object>(
                        source.ScalarFields, StringComparer.Ordinal),
                    ModifierLists = source.ModifierLists.ToDictionary(
                        item => item.Key,
                        item => (item.Value ?? Array.Empty<object>()).ToArray(),
                        StringComparer.Ordinal),
                    DurationType = source.DurationType,
                    DurationValue = source.DurationValue,
                    DurationHasExpired = source.DurationHasExpired,
                    DurationIsDirty = source.DurationIsDirty
                };
            }
            var cloneFingerprint = BacteriaRuntimeFingerprint(clone);
            if (!string.Equals(
                    cloneFingerprint, snapshot.ImmutableFingerprint, StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Cloned Bacteria runtime did not preserve its canonical fingerprint.");
            }
            return clone;
        }

        private SnapshotRecord CaptureSimulationCheckpoint(
            IsolatedSimulationRecord record,
            UnityEngine.Random.State randomState)
        {
            if (record?.Battle == null)
                throw new InvalidOperationException("Cannot checkpoint a simulation without a battle facade.");

            SnapshotRecord checkpoint = null;
            OpaqueBattleIdentityRegistry.Snapshot opaqueIdentity = null;
            try
            {
                var serializedBefore = record.Battle.Serialize();
                var hashBefore = Sha256(serializedBefore);
                var bacteriaRuntime = record.Battle.CaptureBacteriaRuntimeSnapshot();
                opaqueIdentity =
                    record.Battle.CaptureOpaqueIdentityRegistrySnapshot();
                var serializedAfter = record.Battle.Serialize();
                var hashAfter = Sha256(serializedAfter);
                if (!string.Equals(
                        serializedBefore,
                        serializedAfter,
                        StringComparison.Ordinal)
                    || !string.Equals(hashBefore, hashAfter, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Simulation state changed while its atomic checkpoint was being captured.");
                }

                checkpoint = new SnapshotRecord
                {
                    HandleDomain = ResourceHandleDomain.InternalCheckpoint,
                    OwnerKey = SimulationSnapshotOwnerKey(record),
                    RootProvenance = record.RootProvenance,
                    BattleIdentifier = record.Battle.BattleIdentifier,
                    SimulationId = record.SimulationId,
                    OwningServerBattleManager = record.OwningServerBattleManager,
                    StateHash = hashBefore,
                    Serialized = serializedBefore,
                    UnityRandomState = randomState,
                    SimulationBacteriaRuntime = bacteriaRuntime,
                    OpaqueIdentityRegistrySnapshot = opaqueIdentity
                };
                opaqueIdentity = null;
                checkpoint.EngineStateHash = CompleteEngineStateHash(checkpoint);
                var result = checkpoint;
                checkpoint = null;
                return result;
            }
            finally
            {
                opaqueIdentity?.Dispose();
                checkpoint?.Dispose();
            }
        }

        private static LiveSourceIsolationCheckpoint CaptureLiveSourceIsolationCheckpoint(
            BattleFacadeHandle source)
        {
            if (source == null) return null;
            return WithPreservedUnityRandom(() =>
            {
                var processRandom = UnityEngine.Random.state;
                var battleIdentifier = source.BattleIdentifier;
                var serializedBefore = source.Serialize();
                var hashBefore = Sha256(serializedBefore);
                var bacteria = source.CaptureBacteriaRuntimeSnapshot();
                var opaqueIdentity =
                    source.OpaqueIdentityRegistryStateContribution();
                var serializedAfter = source.Serialize();
                var hashAfter = Sha256(serializedAfter);
                if (!string.Equals(serializedBefore, serializedAfter, StringComparison.Ordinal) ||
                    !string.Equals(hashBefore, hashAfter, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Live source changed while its isolation checkpoint was captured: before=" +
                        hashBefore + ", after=" + hashAfter + ".");
                }
                if (string.IsNullOrWhiteSpace(bacteria.ImmutableFingerprint))
                    throw new InvalidOperationException(
                        "Live source bacteria checkpoint has no immutable fingerprint.");
                return new LiveSourceIsolationCheckpoint
                {
                    Battle = source,
                    BattleIdentifier = battleIdentifier,
                    Serialized = serializedBefore,
                    StateHash = hashBefore,
                    BacteriaRuntime = bacteria,
                    BacteriaFingerprint = bacteria.ImmutableFingerprint,
                    OpaqueIdentityRegistryFingerprint = opaqueIdentity,
                    ProcessRandomState = processRandom
                };
            });
        }

        private LiveSourceIsolationCheckpoint CaptureCurrentLiveSourceIsolationCheckpoint()
        {
            // Resolve from the currently loaded SceneContext on every isolation
            // boundary. ResolveGameAndBattleManagers intentionally caches a still-
            // usable manager, which is correct for ordinary RPC throughput but would
            // miss an A->B scene rebind while A still exposes a local container.
            InvalidateBindings();
            if (TryGetBattle(
                    out var current,
                    out var error,
                    out var absenceProven))
                return CaptureLiveSourceIsolationCheckpoint(current);
            if (absenceProven) return null;
            throw new InvalidOperationException(
                "Could not prove the current live-source binding: " +
                (error ?? "unknown binding error"));
        }

        private SnapshotRecord CaptureAttachedSnapshot(
            BattleFacadeHandle battle,
            ResourceHandleDomain domain,
            string ownerKey)
        {
            if (battle == null) throw new ArgumentNullException(nameof(battle));
            if (domain != ResourceHandleDomain.LegacySnapshot &&
                domain != ResourceHandleDomain.InternalCheckpoint)
            {
                throw new ArgumentException(
                    "Attached capture is restricted to legacy handles and private checkpoints.",
                    nameof(domain));
            }
            if (string.IsNullOrWhiteSpace(ownerKey))
                throw new ArgumentException("Attached snapshot owner must be non-empty.", nameof(ownerKey));

            var checkpoint = CaptureLiveSourceIsolationCheckpoint(battle)
                ?? throw new InvalidOperationException(
                    "Could not capture a complete attached battle checkpoint.");
            SnapshotRecord snapshot = null;
            OpaqueBattleIdentityRegistry.Snapshot opaqueIdentity = null;
            try
            {
                opaqueIdentity = battle.CaptureOpaqueIdentityRegistrySnapshot();
                var capturedContribution =
                    OpaqueIdentitySnapshotContribution(opaqueIdentity);
                if (!string.Equals(
                        capturedContribution,
                        checkpoint.OpaqueIdentityRegistryFingerprint,
                        StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Attached opaque identity state changed during checkpoint capture.");
                }
                snapshot = new SnapshotRecord
                {
                    HandleDomain = domain,
                    OwnerKey = ownerKey,
                    RootProvenance = SimulationRootProvenance.LiveBattle,
                    BattleIdentifier = checkpoint.BattleIdentifier,
                    SimulationId = null,
                    OwningServerBattleManager = _serverBattleManager,
                    StateHash = checkpoint.StateHash,
                    Serialized = checkpoint.Serialized,
                    UnityRandomState = checkpoint.ProcessRandomState,
                    SimulationBacteriaRuntime = CloneBacteriaRuntimeSnapshot(
                        checkpoint.BacteriaRuntime),
                    OpaqueIdentityRegistrySnapshot = opaqueIdentity
                };
                opaqueIdentity = null;
                snapshot.EngineStateHash = CompleteEngineStateHash(snapshot);
                var result = snapshot;
                snapshot = null;
                return result;
            }
            finally
            {
                opaqueIdentity?.Dispose();
                snapshot?.Dispose();
            }
        }

        private void RestoreAttachedSnapshotCore(
            BattleFacadeHandle battle,
            SnapshotRecord snapshot)
        {
            if (battle == null) throw new ArgumentNullException(nameof(battle));
            if (snapshot == null) throw new ArgumentNullException(nameof(snapshot));
            if (snapshot.HandleDomain != ResourceHandleDomain.LegacySnapshot &&
                snapshot.HandleDomain != ResourceHandleDomain.InternalCheckpoint)
            {
                throw new InvalidOperationException(
                    "Attached restore rejected a handle from another authority domain.");
            }
            if (!string.Equals(
                    snapshot.BattleIdentifier,
                    battle.BattleIdentifier,
                    StringComparison.Ordinal) ||
                !ReferenceEquals(snapshot.OwningServerBattleManager, _serverBattleManager))
            {
                throw new InvalidOperationException(
                    "Attached restore rejected a handle from another battle authority.");
            }
            RequireCompleteSnapshotIntegrity(snapshot, "attached restore");
            InvalidateDecisionAuthority(battle);

            var randomBeforeRestore = UnityEngine.Random.state;
            try
            {
                UnityEngine.Random.state = snapshot.UnityRandomState;
                battle.RestoreOpaqueIdentityRegistry(
                    snapshot.OpaqueIdentityRegistrySnapshot);
                battle.Deserialize(snapshot.Serialized);
                battle.RestoreBacteriaRuntimeSnapshot(
                    snapshot.SimulationBacteriaRuntime);
                UnityEngine.Random.state = snapshot.UnityRandomState;
                using (var proof = CaptureAttachedSnapshot(
                           battle,
                           ResourceHandleDomain.InternalCheckpoint,
                           snapshot.OwnerKey))
                {
                    RequireExactEngineStateEquality(
                        snapshot,
                        proof,
                        "Attached restore did not reproduce the complete snapshot.");
                }
                UnityEngine.Random.state = snapshot.UnityRandomState;
            }
            catch
            {
                UnityEngine.Random.state = randomBeforeRestore;
                throw;
            }
        }

        private static void MirrorAttachedServerStateToClient(
            BattleFacadeHandle server,
            BattleFacadeHandle client)
        {
            if (server == null) throw new ArgumentNullException(nameof(server));
            if (client == null) return;
            client.ReplaceStateFrom(server, silent: true);
            // The rendered client has a separate runtime graph. This mirror remains
            // diagnostic-only; authoritative exactness is proven on the server facade.
            try { client.RebuildBacteriaRuntime(); } catch { }
            client.ApplyBacteriaModifierSnapshot(server.GetBacteriaModifierSnapshot());
        }

        private static string LiveSourceIsolationDifference(
            LiveSourceIsolationCheckpoint before,
            LiveSourceIsolationCheckpoint after)
        {
            if (before == null || after == null)
                return before == after ? null : "live source presence changed";
            if (!before.Battle.HasSameRuntimeBinding(after.Battle))
                return "live source facade or battle-manager binding changed";
            if (!string.Equals(before.BattleIdentifier, after.BattleIdentifier, StringComparison.Ordinal))
                return "live source battle identifier changed";
            if (!string.Equals(before.Serialized, after.Serialized, StringComparison.Ordinal) ||
                !string.Equals(before.StateHash, after.StateHash, StringComparison.Ordinal))
                return "authoritative JSON changed from " + before.StateHash + " to " + after.StateHash;
            if (!string.Equals(
                    before.BacteriaFingerprint, after.BacteriaFingerprint, StringComparison.Ordinal))
                return "nonserialized bacteria/modifier runtime changed";
            if (!string.Equals(
                    before.OpaqueIdentityRegistryFingerprint,
                    after.OpaqueIdentityRegistryFingerprint,
                    StringComparison.Ordinal))
                return "opaque identity registry changed";
            if (!before.ProcessRandomState.Equals(after.ProcessRandomState))
                return "process Unity RNG cursor changed";
            return null;
        }

        private void RestoreSimulationSnapshotCore(
            IsolatedSimulationRecord record,
            SnapshotRecord snapshot)
        {
            if (record?.Battle == null) throw new ArgumentNullException(nameof(record));
            if (snapshot == null) throw new ArgumentNullException(nameof(snapshot));
            if (snapshot.SimulationBacteriaRuntime == null)
                throw new InvalidOperationException(
                    "Simulation snapshot is missing bacteria runtime state: " + snapshot.StateHash + ".");
            if (!string.IsNullOrWhiteSpace(snapshot.SimulationId) &&
                !string.Equals(snapshot.SimulationId, record.SimulationId, StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Simulation snapshot belongs to " + snapshot.SimulationId +
                    ", not " + record.SimulationId + ".");
            }
            InvalidateDecisionAuthority(record.Battle);

            var randomBeforeRestore = UnityEngine.Random.state;
            try
            {
                // Reconstruction is infrastructure, not simulated progression. Run it
                // from the snapshot cursor, but never let incidental reconstruction RNG
                // consumption select the caller-visible cursor.
                UnityEngine.Random.state = snapshot.UnityRandomState;
                record.Battle.RestoreOpaqueIdentityRegistry(
                    snapshot.OpaqueIdentityRegistrySnapshot);
                record.Battle.Deserialize(snapshot.Serialized);
                record.Battle.SetBattleIdentifier(record.SimulationId);
                record.Battle.DisableBattleAi();
                record.Battle.RestoreBacteriaRuntimeSnapshot(snapshot.SimulationBacteriaRuntime);
                VerifySimulationCheckpoint(record, snapshot);
            }
            finally
            {
                UnityEngine.Random.state = randomBeforeRestore;
            }
        }

        private void VerifySimulationCheckpoint(
            IsolatedSimulationRecord record,
            SnapshotRecord expected)
        {
            using (var actual = CaptureSimulationCheckpoint(
                       record,
                       expected.UnityRandomState))
            {
                RequireExactEngineStateEquality(
                    expected,
                    actual,
                    "Simulation restore did not reproduce the complete EngineState.");
                if (!string.Equals(
                        record.Battle.BattleIdentifier,
                        record.SimulationId,
                        StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Restored simulation battle identifier is not its claimed container key.");
                }
            }
        }

        private static bool BacteriaRuntimeSnapshotsEqual(
            BacteriaRuntimeSnapshot expected,
            BacteriaRuntimeSnapshot actual)
        {
            if (ReferenceEquals(expected, actual)) return true;
            if (expected == null || actual == null || expected.HighestChildId != actual.HighestChildId)
                return false;
            if (string.IsNullOrWhiteSpace(expected.ImmutableFingerprint) ||
                string.IsNullOrWhiteSpace(actual.ImmutableFingerprint) ||
                !string.Equals(
                    expected.ImmutableFingerprint, actual.ImmutableFingerprint, StringComparison.Ordinal))
                return false;
            if (!ModifierChangeSetsEqual(expected.ModifierSets, actual.ModifierSets)) return false;
            if (expected.Instances.Count != actual.Instances.Count) return false;

            foreach (var pair in expected.Instances)
            {
                if (!actual.Instances.TryGetValue(pair.Key, out var other)) return false;
                var saved = pair.Value;
                if (saved == null || other == null)
                {
                    if (saved != other) return false;
                    continue;
                }
                if (!string.Equals(saved.RuntimeTypeName, other.RuntimeTypeName, StringComparison.Ordinal) ||
                    saved.DurationValue != other.DurationValue ||
                    saved.DurationHasExpired != other.DurationHasExpired ||
                    saved.DurationIsDirty != other.DurationIsDirty ||
                    !RuntimeObjectsEqual(saved.DurationType, other.DurationType) ||
                    saved.ScalarFields.Count != other.ScalarFields.Count ||
                    saved.ModifierLists.Count != other.ModifierLists.Count)
                    return false;

                foreach (var scalar in saved.ScalarFields)
                {
                    if (!other.ScalarFields.TryGetValue(scalar.Key, out var otherValue) ||
                        !RuntimeObjectsEqual(scalar.Value, otherValue))
                        return false;
                }
                foreach (var modifiers in saved.ModifierLists)
                {
                    if (!other.ModifierLists.TryGetValue(modifiers.Key, out var otherValues) ||
                        !RuntimeObjectListsEqual(modifiers.Value, otherValues))
                        return false;
                }
            }
            return true;
        }

        private static bool RuntimeObjectListsEqual(
            IEnumerable<object> expected,
            IEnumerable<object> actual)
        {
            var left = expected?.ToArray() ?? Array.Empty<object>();
            var right = actual?.ToArray() ?? Array.Empty<object>();
            if (left.Length != right.Length) return false;
            for (var i = 0; i < left.Length; i++)
            {
                if (!RuntimeObjectsEqual(left[i], right[i])) return false;
            }
            return true;
        }

        private static bool ModifierChangeSetsEqual(
            IEnumerable<object> expected,
            IEnumerable<object> actual)
        {
            var left = expected?.Select(ModifierChangeSetFingerprint).ToArray() ?? Array.Empty<JToken>();
            var right = actual?.Select(ModifierChangeSetFingerprint).ToArray() ?? Array.Empty<JToken>();
            if (left.Length != right.Length) return false;
            for (var i = 0; i < left.Length; i++)
            {
                if (!JToken.DeepEquals(left[i], right[i])) return false;
            }
            return true;
        }

        private static JToken ModifierChangeSetFingerprint(object changeSet)
        {
            if (changeSet == null) return JValue.CreateNull();
            var changes = new JArray();
            foreach (var change in RequireEnumerableMember(changeSet, "Changes"))
            {
                if (change == null)
                    throw new InvalidOperationException("ModifierChangeSet contained a null Change.");
                var modifier = GetMember(change, "Modifier")
                    ?? throw new InvalidOperationException("ModifierChangeSet Change contained a null Modifier.");
                changes.Add(new JObject
                {
                    ["change_type"] = ScalarFingerprint(GetMember(change, "ChangeType")),
                    ["modifier"] = BacteriaModifierFingerprint(modifier)
                });
            }

            return new JObject
            {
                ["target_id"] = ScalarFingerprint(GetMember(changeSet, "TargetId")),
                ["target_type_name"] = ScalarFingerprint(GetMember(changeSet, "TargetTypeName")),
                ["changes"] = changes
            };
        }

        private static JObject BacteriaModifierFingerprint(object modifier)
        {
            if (modifier == null)
                throw new InvalidOperationException("Cannot fingerprint a null BacteriaModifier.");
            var filters = new JArray();
            foreach (var filter in RequireEnumerableMember(modifier, "Filters"))
            {
                if (filter == null)
                    throw new InvalidOperationException("BacteriaModifier contained a null propagation filter.");
                var troop = GetMember(filter, "Troop");
                filters.Add(new JObject
                {
                    ["filter_type"] = ScalarFingerprint(GetMember(filter, "FilterType")),
                    ["status"] = ScalarFingerprint(GetMember(filter, "Status")),
                    ["troop"] = troop == null
                        ? JValue.CreateNull()
                        : new JObject
                        {
                            ["faction_index"] = ScalarFingerprint(GetMember(troop, "FactionIndex")),
                            ["unit_index"] = ScalarFingerprint(GetMember(troop, "UnitIndex")),
                            ["size"] = ScalarFingerprint(GetMember(troop, "Size")),
                            ["upgrade_type"] = ScalarFingerprint(GetMember(troop, "UpgradeType"))
                        }
                });
            }

            return new JObject
            {
                ["runtime_type"] = modifier.GetType().AssemblyQualifiedName,
                ["unique_id"] = ScalarFingerprint(GetMember(modifier, "UniqueId")),
                ["bacteria_reference_id"] = ScalarFingerprint(GetMember(modifier, "BacteriaReferenceId")),
                ["bacteria_reference_owner_id"] = ScalarFingerprint(
                    GetMember(modifier, "BacteriaReferenceOwnerId")),
                ["bacteria_reference_owner_type"] = ScalarFingerprint(
                    GetMember(modifier, "BacteriaReferenceOwnerType")),
                ["propagation"] = ScalarFingerprint(GetMember(modifier, "Propagation")),
                ["type"] = ScalarFingerprint(GetMember(modifier, "Type")),
                ["amount_to_add"] = ScalarFingerprint(GetMember(modifier, "AmountToAdd")),
                ["application_type"] = ScalarFingerprint(GetMember(modifier, "ApplicationType")),
                ["filter_evaluation"] = ScalarFingerprint(GetMember(modifier, "FilterEvaluation")),
                ["filters"] = filters
            };
        }

        private static string BacteriaRuntimeFingerprint(BacteriaRuntimeSnapshot snapshot)
        {
            if (snapshot == null) throw new ArgumentNullException(nameof(snapshot));
            var modifierSets = new JArray(
                snapshot.ModifierSets.Select(ModifierChangeSetFingerprint));
            var instances = new JArray();
            foreach (var pair in snapshot.Instances.OrderBy(item => item.Key))
            {
                var instance = pair.Value
                    ?? throw new InvalidOperationException("Bacteria runtime snapshot contains a null instance.");
                var scalars = new JObject();
                foreach (var scalar in instance.ScalarFields.OrderBy(item => item.Key, StringComparer.Ordinal))
                    scalars[scalar.Key] = ScalarFingerprint(scalar.Value);
                var modifierLists = new JObject();
                foreach (var list in instance.ModifierLists.OrderBy(item => item.Key, StringComparer.Ordinal))
                {
                    modifierLists[list.Key] = new JArray(
                        (list.Value ?? Array.Empty<object>()).Select(BacteriaModifierFingerprint));
                }
                instances.Add(new JObject
                {
                    ["id"] = pair.Key,
                    ["runtime_type"] = instance.RuntimeTypeName,
                    ["duration_type"] = ScalarFingerprint(instance.DurationType),
                    ["duration_value"] = instance.DurationValue,
                    ["duration_expired"] = instance.DurationHasExpired,
                    ["duration_dirty"] = instance.DurationIsDirty,
                    ["scalars"] = scalars,
                    ["modifier_lists"] = modifierLists
                });
            }

            return new JObject
            {
                ["highest_child_id"] = snapshot.HighestChildId,
                ["modifier_sets"] = modifierSets,
                ["instances"] = instances
            }.ToString(Newtonsoft.Json.Formatting.None);
        }

        private static string CompleteEngineStateHash(SnapshotRecord state)
        {
            if (state == null) throw new ArgumentNullException(nameof(state));
            if (state.Serialized == null)
                throw new InvalidOperationException(
                    "Complete EngineState is missing the SoC serializer payload.");
            var serializerHash = Sha256(state.Serialized);
            if (!string.Equals(serializerHash, state.StateHash, StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "Complete EngineState serializer hash does not match its payload.");
            if (state.SimulationBacteriaRuntime == null)
                throw new InvalidOperationException(
                    "Complete EngineState is missing nonserialized Bacteria runtime.");
            if (state.OpaqueIdentityRegistrySnapshot == null)
                throw new InvalidOperationException(
                    "Complete EngineState is missing opaque identity registry state.");

            var bacteria = BacteriaRuntimeFingerprint(state.SimulationBacteriaRuntime);
            if (string.IsNullOrWhiteSpace(state.SimulationBacteriaRuntime.ImmutableFingerprint) ||
                !string.Equals(
                    bacteria,
                    state.SimulationBacteriaRuntime.ImmutableFingerprint,
                    StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Complete EngineState Bacteria fingerprint is missing or noncanonical.");
            }
            var unityRandom = UnityRandomStateFingerprint(state.UnityRandomState);
            var opaqueIdentity = OpaqueIdentitySnapshotContribution(
                state.OpaqueIdentityRegistrySnapshot);

            // Length framing avoids delimiter ambiguity.  Every component is an
            // explicit canonical string; no runtime-randomized GetHashCode or opaque
            // object ToString output participates in this digest.
            var canonical = new StringBuilder();
            AppendCanonicalHashPart(canonical, "schema", "soc-engine-state-hash-input/2");
            AppendCanonicalHashPart(canonical, "soc_serializer", state.Serialized);
            AppendCanonicalHashPart(canonical, "unity_rng", unityRandom);
            AppendCanonicalHashPart(canonical, "bacteria_runtime", bacteria);
            AppendCanonicalHashPart(
                canonical,
                "opaque_identity_registry",
                opaqueIdentity);
            return Sha256(canonical.ToString());
        }

        private static string OpaqueIdentitySnapshotContribution(
            OpaqueBattleIdentityRegistry.Snapshot snapshot)
        {
            if (snapshot == null)
                throw new InvalidOperationException(
                    "Complete EngineState has no opaque identity registry snapshot.");
            var contribution = snapshot.CanonicalStateContribution();
            try
            {
                var builder = new StringBuilder(contribution.Length * 2);
                foreach (var value in contribution)
                    builder.Append(value.ToString("x2"));
                return builder.ToString();
            }
            finally
            {
                OpaqueBattleIdentityRegistry.WipeForOwner(contribution);
            }
        }

        private static string UnityRandomStateFingerprint(UnityEngine.Random.State state)
        {
            var fields = typeof(UnityEngine.Random.State)
                .GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                .Where(field => !field.IsStatic)
                .OrderBy(
                    field => field.DeclaringType?.AssemblyQualifiedName ?? string.Empty,
                    StringComparer.Ordinal)
                .ThenBy(field => field.Name, StringComparer.Ordinal)
                .ToArray();
            if (fields.Length == 0)
                throw new InvalidOperationException(
                    "UnityEngine.Random.State exposes no explicit instance fields; " +
                    "refusing a heuristic RNG fingerprint.");

            var canonical = new JObject();
            foreach (var field in fields)
            {
                var key = (field.DeclaringType?.AssemblyQualifiedName ?? "<unknown>") +
                          "::" + field.Name;
                if (canonical.Property(key) != null)
                    throw new InvalidOperationException(
                        "UnityEngine.Random.State has duplicate canonical field " + key + ".");
                canonical[key] = StrictCanonicalScalar(field.GetValue(state), key);
            }
            return canonical.ToString(Newtonsoft.Json.Formatting.None);
        }

        private static JToken StrictCanonicalScalar(object value, string path)
        {
            if (value == null) return JValue.CreateNull();
            if (value is Type type)
                return new JValue(type.AssemblyQualifiedName ?? type.FullName);
            var runtimeType = value.GetType();
            if (runtimeType.IsEnum)
            {
                var underlying = Convert.ChangeType(
                    value, Enum.GetUnderlyingType(runtimeType), CultureInfo.InvariantCulture);
                return new JObject
                {
                    ["type"] = runtimeType.AssemblyQualifiedName,
                    ["value"] = JToken.FromObject(underlying)
                };
            }
            if (value is string || value is bool || value is byte || value is sbyte ||
                value is short || value is ushort || value is int || value is uint ||
                value is long || value is ulong || value is float || value is double ||
                value is decimal || value is char)
                return JToken.FromObject(value);
            throw new InvalidOperationException(
                "Cannot canonically fingerprint unsupported runtime scalar at " + path +
                ": " + runtimeType.AssemblyQualifiedName + ".");
        }

        private static void AppendCanonicalHashPart(
            StringBuilder target, string label, string value)
        {
            if (target == null) throw new ArgumentNullException(nameof(target));
            if (label == null) throw new ArgumentNullException(nameof(label));
            if (value == null) throw new ArgumentNullException(nameof(value));
            target.Append(label.Length.ToString(CultureInfo.InvariantCulture));
            target.Append(':');
            target.Append(label);
            target.Append(value.Length.ToString(CultureInfo.InvariantCulture));
            target.Append(':');
            target.Append(value);
        }

        private static IEnumerable<object> RequireEnumerableMember(object target, string name)
        {
            var value = GetMember(target, name);
            if (!(value is IEnumerable enumerable))
                throw new InvalidOperationException(
                    target.GetType().FullName + "." + name + " is not an enumerable runtime contract.");
            foreach (var item in enumerable) yield return item;
        }

        private static JToken ScalarFingerprint(object value)
        {
            if (value == null) return JValue.CreateNull();
            if (value is Type type) return new JValue(type.AssemblyQualifiedName ?? type.FullName);
            var runtimeType = value.GetType();
            if (runtimeType.IsEnum) return new JValue(runtimeType.FullName + ":" + Convert.ToString(value));
            if (value is string || value is bool || value is byte || value is sbyte ||
                value is short || value is ushort || value is int || value is uint ||
                value is long || value is ulong || value is float || value is double ||
                value is decimal || value is char)
                return JToken.FromObject(value);
            throw new InvalidOperationException(
                "Cannot canonically fingerprint unsupported Bacteria runtime scalar: " +
                runtimeType.AssemblyQualifiedName + ".");
        }

        private static bool RuntimeObjectsEqual(object left, object right)
        {
            return ReferenceEquals(left, right) || Equals(left, right);
        }

        private T RunSimulationTransaction<T>(
            IsolatedSimulationRecord record,
            SimulationTransactionMode mode,
            string operation,
            Func<SimulationTransactionContext, T> callback,
            SimulationStepTiming timing = null,
            Action rollbackExternalResources = null)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            if (callback == null) throw new ArgumentNullException(nameof(callback));
            if (record.Faulted)
                throw new InvalidOperationException(
                    "Simulation " + record.SimulationId + " is faulted and must be destroyed: " +
                    (record.FaultReason ?? "unknown fault"));
            if (!IsSimulationContextFrozen(record))
            {
                PoisonSimulationBackend(
                    record,
                    operation + ": simulation Context lost its complete Unity freeze topology");
                throw new InvalidOperationException(
                    "Simulation " + record.SimulationId + " is not fully detached from Unity tick paths.");
            }

            var processRandom = UnityEngine.Random.state;
            DispatchQueueBaseline baseline = null;
            SnapshotRecord entry = null;
            SnapshotRecord committed = null;
            try
            {
                var dispatchQueue = RequireCurrentSimulationDispatchQueue(
                    record, null, operation + ":entry");

                var baselineWatch = timing == null ? null : System.Diagnostics.Stopwatch.StartNew();
                try
                {
                    baseline = CaptureDispatchQueueBaseline(dispatchQueue);
                }
                catch (Exception ex)
                {
                    PoisonSimulationBackend(
                        record,
                        operation + ": dispatch baseline capture failed: " + Unwrap(ex).Message);
                    throw;
                }
                finally
                {
                    if (timing != null)
                    {
                        baselineWatch.Stop();
                        timing.NetworkBaselineMs += baselineWatch.Elapsed.TotalMilliseconds;
                    }
                }

                try
                {
                    // Entry materialization belongs to the simulation RNG sandbox,
                    // never to the live process cursor saved above.
                    UnityEngine.Random.state = record.UnityRandomState;
                    entry = CaptureSimulationCheckpoint(record, record.UnityRandomState);
                }
                catch (Exception checkpointError)
                {
                    Exception cleanupError = null;
                    try
                    {
                        RestoreSimulationDispatchQueueBaseline(
                            record, baseline, operation + ":entry-checkpoint-cleanup");
                    }
                    catch (Exception ex) { cleanupError = ex; }
                    if (cleanupError != null)
                    {
                        PoisonSimulationBackend(
                            record,
                            operation + ": entry checkpoint and dispatch cleanup failed: " +
                            Unwrap(cleanupError).Message);
                        throw new AggregateException(
                            "Simulation entry checkpoint failed and its dispatch queues could not be restored.",
                            checkpointError, cleanupError);
                    }
                    MarkSimulationFaulted(
                        record,
                        operation + ": no trustworthy atomic entry checkpoint could be captured: " +
                        Unwrap(checkpointError).Message);
                    throw;
                }

                var transaction = new SimulationTransactionContext(entry, operation);
                UnityEngine.Random.state = entry.UnityRandomState;
                T result = default(T);
                Exception primaryError = null;

                var callbackWatch = timing == null ? null : System.Diagnostics.Stopwatch.StartNew();
                try
                {
                    result = callback(transaction);
                    if (mode == SimulationTransactionMode.RestoreEntryAlways)
                        RestoreSimulationSnapshotCore(record, entry);

                    // Re-registration of the detached Context or replacement of
                    // either shared dispatch queue invalidates the whole operation.
                    // Check before materializing anything that could be committed.
                    RequireSimulationTransactionExitTopology(
                        record, baseline, operation + ":pre-commit");

                    var randomToCommit = entry.UnityRandomState;
                    if (mode == SimulationTransactionMode.CommitStateWithStagedRandom &&
                        transaction.HasRandomToCommit)
                        randomToCommit = transaction.RandomToCommit;
                    UnityEngine.Random.state = randomToCommit;
                    committed = CaptureSimulationCheckpoint(record, randomToCommit);
                    UnityEngine.Random.state = randomToCommit;

                    if (transaction.Anchor != null &&
                        (!string.Equals(transaction.Anchor.StateHash, committed.StateHash, StringComparison.Ordinal) ||
                         !string.Equals(transaction.Anchor.Serialized, committed.Serialized, StringComparison.Ordinal)))
                    {
                        throw new InvalidOperationException(
                            "Simulation RPC returned an observation that did not match its commit checkpoint: observation=" +
                            transaction.Anchor.StateHash + ", commit=" + committed.StateHash + ".");
                    }
                }
                catch (Exception ex)
                {
                    primaryError = ex;
                }
                finally
                {
                    if (timing != null)
                    {
                        callbackWatch.Stop();
                        timing.NetworkCallbackMs += callbackWatch.Elapsed.TotalMilliseconds;
                    }
                }

                var cleanupWatch = timing == null ? null : System.Diagnostics.Stopwatch.StartNew();
                try
                {
                    var suppressed = RestoreSimulationDispatchQueueBaseline(
                        record, baseline, operation + ":dispatch-cleanup");
                    transaction.AddSuppressedMessages(suppressed);
                }
                catch (Exception ex)
                {
                    PoisonSimulationBackend(
                        record,
                        operation + ": shared dispatch cleanup failed: " + Unwrap(ex).Message);
                    primaryError = primaryError == null
                        ? ex
                        : new AggregateException(
                            "Simulation callback and client-dispatch cleanup both failed.",
                            primaryError, ex);
                }
                finally
                {
                    if (timing != null)
                    {
                        cleanupWatch.Stop();
                        timing.NetworkCleanupMs += cleanupWatch.Elapsed.TotalMilliseconds;
                    }
                }

                if (primaryError == null)
                {
                    try
                    {
                        // This is the last fail-closed boundary before ownership and
                        // state metadata are published to the record/caller.
                        RequireSimulationTransactionExitTopology(
                            record, baseline, operation + ":publication");
                    }
                    catch (Exception ex)
                    {
                        primaryError = ex;
                    }
                }

                if (primaryError == null)
                {
                    record.UnityRandomState = committed.UnityRandomState;
                    record.LastSuppressedClientDispatchMessages = transaction.SuppressedMessages;
                    record.SuppressedClientDispatchMessages += transaction.SuppressedMessages;
                    record.LastCommittedSerialized = committed.Serialized;
                    record.LastCommittedStateHash = committed.StateHash;
                    record.LastCommittedUtc = DateTime.UtcNow;
                    record.LastCommittedOperation = operation;
                    var committedMutation = transaction.StateMutationCommitted ||
                                            string.Equals(operation, "load_state", StringComparison.Ordinal) ||
                                            string.Equals(
                                                operation,
                                                "engine_state_restore",
                                                StringComparison.Ordinal);
                    if (committedMutation)
                    {
                        record.LastStepImmediateSerialized = transaction.Anchor?.Serialized ?? committed.Serialized;
                        record.LastStepImmediateStateHash = transaction.Anchor?.StateHash ?? committed.StateHash;
                        record.LastStepUtc = record.LastCommittedUtc;
                    }
                    return result;
                }

                Exception externalRollbackError = null;
                try
                {
                    rollbackExternalResources?.Invoke();
                }
                catch (Exception ex)
                {
                    externalRollbackError = ex;
                }

                Exception stateRollbackError = null;
                Exception dispatchRollbackError = null;
                try
                {
                    RestoreSimulationSnapshotCore(record, entry);
                    UnityEngine.Random.state = entry.UnityRandomState;
                    record.UnityRandomState = entry.UnityRandomState;
                }
                catch (Exception ex)
                {
                    stateRollbackError = ex;
                }
                try
                {
                    RestoreSimulationDispatchQueueBaseline(
                        record, baseline, operation + ":rollback");
                }
                catch (Exception ex)
                {
                    dispatchRollbackError = ex;
                }

                if (stateRollbackError != null || dispatchRollbackError != null)
                {
                    var rollbackErrors = new[]
                        {
                            externalRollbackError,
                            stateRollbackError,
                            dispatchRollbackError
                        }
                        .Where(error => error != null)
                        .ToArray();
                    var rollbackError = rollbackErrors.Length == 1
                        ? rollbackErrors[0]
                        : new AggregateException("Simulation rollback had multiple failures.", rollbackErrors);
                    if (dispatchRollbackError != null)
                    {
                        PoisonSimulationBackend(
                            record,
                            operation + ": shared dispatch rollback failed: " +
                            Unwrap(dispatchRollbackError).Message);
                    }
                    else
                    {
                        MarkSimulationFaulted(
                            record,
                            operation + ": state rollback failed: " +
                            Unwrap(stateRollbackError).Message);
                    }
                    throw new AggregateException(
                        "Simulation RPC failed and its atomic rollback was incomplete; the simulation is faulted.",
                        primaryError, rollbackError);
                }

                if (externalRollbackError != null)
                {
                    throw new AggregateException(
                        "Simulation RPC failed and its external resource cleanup also failed.",
                        primaryError,
                        externalRollbackError);
                }

                ExceptionDispatchInfo.Capture(primaryError).Throw();
                throw new InvalidOperationException("Unreachable simulation transaction error path.");
            }
            finally
            {
                committed?.Dispose();
                entry?.Dispose();
                UnityEngine.Random.state = processRandom;
            }
        }

        private static void MarkSimulationFaulted(IsolatedSimulationRecord record, string reason)
        {
            if (record == null) return;
            // A faulted container is never dispatchable again. Keep the public
            // lifecycle and aggregate metrics aligned with RequireSimulation,
            // which already rejects the record, so diagnostics remain usable on
            // the exact failure path they are meant to explain.
            record.Ready = false;
            record.Faulted = true;
            record.FaultReason = string.IsNullOrWhiteSpace(reason) ? "unknown simulation fault" : reason;
            record.LastLifecycleError = record.FaultReason;
        }

        private sealed class DispatchQueueBaseline
        {
            public object DispatchQueue;
            public object MessageQueue;
            public object ServerClientQueue;
            public List<object> MessageItems;
            public List<object> ServerClientItems;
        }

        private T RunSimulationQueueIsolation<T>(
            IsolatedSimulationRecord record,
            Func<T> callback,
            SimulationStepTiming timing = null,
            Action<int> onSuppressed = null)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            if (callback == null) throw new ArgumentNullException(nameof(callback));

            var dispatchQueue = RequireCurrentSimulationDispatchQueue(
                record, null, "nested-queue-isolation:entry");

            var isolationWatch = timing == null ? null : System.Diagnostics.Stopwatch.StartNew();
            DispatchQueueBaseline baseline;
            try
            {
                baseline = CaptureDispatchQueueBaseline(dispatchQueue);
            }
            catch (Exception ex)
            {
                PoisonSimulationBackend(
                    record,
                    "nested dispatch baseline capture failed: " + Unwrap(ex).Message);
                throw;
            }
            if (timing != null)
            {
                isolationWatch.Stop();
                timing.NetworkBaselineMs = isolationWatch.Elapsed.TotalMilliseconds;
                isolationWatch.Restart();
            }
            T result = default(T);
            Exception callbackError = null;
            Exception isolationError = null;
            var suppressed = 0;

            try
            {
                result = callback();
                if (timing != null)
                {
                    isolationWatch.Stop();
                    timing.NetworkCallbackMs = isolationWatch.Elapsed.TotalMilliseconds;
                    isolationWatch.Restart();
                }
            }
            catch (Exception ex)
            {
                callbackError = ex;
                if (timing != null)
                {
                    isolationWatch.Stop();
                    timing.NetworkCallbackMs = isolationWatch.Elapsed.TotalMilliseconds;
                    isolationWatch.Restart();
                }
            }

            try
            {
                suppressed = RestoreSimulationDispatchQueueBaseline(
                    record, baseline, "nested-queue-isolation:exit");
                if (timing != null)
                {
                    isolationWatch.Stop();
                    timing.NetworkCleanupMs = isolationWatch.Elapsed.TotalMilliseconds;
                }
                onSuppressed?.Invoke(suppressed);
            }
            catch (Exception ex)
            {
                isolationError = ex;
                PoisonSimulationBackend(
                    record,
                    "nested shared dispatch cleanup failed: " + Unwrap(ex).Message);
            }

            if (callbackError != null && isolationError != null)
                throw new AggregateException(
                    "Simulation action failed and client-dispatch cleanup also failed.",
                    callbackError, isolationError);
            if (callbackError != null)
            {
                ExceptionDispatchInfo.Capture(callbackError).Throw();
                throw new InvalidOperationException("Unreachable nested simulation callback error path.");
            }
            if (isolationError != null)
                throw new InvalidOperationException(
                    "Failed to suppress isolated-simulation client dispatch. " +
                    "The simulation result is unsafe because responses may leak into the rendered client.",
                    isolationError);

            return result;
        }

        private static DispatchQueueBaseline CaptureDispatchQueueBaseline(object dispatchQueue)
        {
            var messageQueue = ProbeTryMember(dispatchQueue, "_messageQueue");
            var serverClientQueue = ProbeTryMember(dispatchQueue, "_serverClientQueue");
            if (messageQueue == null || serverClientQueue == null)
                throw new InvalidOperationException(
                    "ServerCommandDispatchQueue did not expose the expected message queues.");

            return new DispatchQueueBaseline
            {
                DispatchQueue = dispatchQueue,
                MessageQueue = messageQueue,
                ServerClientQueue = serverClientQueue,
                MessageItems = SnapshotQueue(messageQueue),
                ServerClientItems = SnapshotQueue(serverClientQueue)
            };
        }

        private object RequireCurrentSimulationDispatchQueue(
            IsolatedSimulationRecord record,
            DispatchQueueBaseline baseline,
            string operation)
        {
            if (record?.Battle == null)
                throw new InvalidOperationException(
                    operation + ": isolated simulation has no battle facade");

            object current;
            try
            {
                // Always re-resolve through the current command processor.  The
                // record's cached queue is an identity anchor, never a fallback:
                // absent->present and A->B replacement must fail closed.
                current = record.Battle.GetServerCommandDispatchQueue();
            }
            catch (Exception ex)
            {
                PoisonSimulationBackend(
                    record,
                    operation + ": current ServerCommandDispatchQueue resolution failed");
                throw new InvalidOperationException(
                    operation + ": could not re-resolve the isolated simulation dispatch queue.",
                    ex);
            }

            var mismatch = current == null ||
                           record.ServerCommandDispatchQueue == null ||
                           !ReferenceEquals(current, record.ServerCommandDispatchQueue) ||
                           (baseline != null &&
                            !ReferenceEquals(current, baseline.DispatchQueue));
            if (!mismatch && baseline != null)
            {
                var messageQueue = ProbeTryMember(current, "_messageQueue");
                var serverClientQueue = ProbeTryMember(current, "_serverClientQueue");
                mismatch = messageQueue == null || serverClientQueue == null ||
                           !ReferenceEquals(messageQueue, baseline.MessageQueue) ||
                           !ReferenceEquals(
                               serverClientQueue, baseline.ServerClientQueue);
            }
            if (mismatch)
            {
                PoisonSimulationBackend(
                    record,
                    operation + ": server dispatch queue topology changed during the RPC");
                throw new InvalidOperationException(
                    operation +
                    ": ServerCommandDispatchQueue or one of its shared queues was replaced, removed, or rebound.");
            }
            return current;
        }

        private void RequireSimulationTransactionExitTopology(
            IsolatedSimulationRecord record,
            DispatchQueueBaseline baseline,
            string operation)
        {
            if (!TryVerifySimulationContextFrozen(record, out var freezeError))
            {
                PoisonSimulationBackend(
                    record,
                    operation + ": simulation Context was re-registered during the RPC");
                throw new InvalidOperationException(
                    operation +
                    ": simulation Context lost its complete freeze topology: " +
                    (freezeError ?? "unknown topology error"));
            }
            RequireCurrentSimulationDispatchQueue(record, baseline, operation);
        }

        private int RestoreSimulationDispatchQueueBaseline(
            IsolatedSimulationRecord record,
            DispatchQueueBaseline baseline,
            string operation)
        {
            // Even a freeze-topology failure must not skip suppression of messages
            // already appended to the still-owned queues.  Queue replacement is
            // different: there is no trustworthy baseline for the replacement, so
            // it fails before touching either object.
            RequireCurrentSimulationDispatchQueue(record, baseline, operation);
            var suppressed = RestoreDispatchQueueBaseline(baseline);
            // Restoration itself must not race a command-processor/queue rebind or
            // a Unity tick-path re-registration.
            RequireSimulationTransactionExitTopology(record, baseline, operation);
            return suppressed;
        }

        private static int RestoreDispatchQueueBaseline(DispatchQueueBaseline baseline)
        {
            if (baseline == null) throw new ArgumentNullException(nameof(baseline));
            var errors = new List<Exception>();
            var suppressed = 0;
            RestoreQueueBaselineExact(
                baseline.MessageQueue, baseline.MessageItems, "_messageQueue", errors, ref suppressed);
            RestoreQueueBaselineExact(
                baseline.ServerClientQueue, baseline.ServerClientItems, "_serverClientQueue", errors, ref suppressed);
            if (errors.Count == 1) throw errors[0];
            if (errors.Count > 1)
                throw new AggregateException(
                    "One or more server dispatch queues could not be restored exactly.", errors);
            return suppressed;
        }

        private static List<object> SnapshotQueue(object queue)
        {
            var result = new List<object>();
            if (!(queue is IEnumerable enumerable))
                throw new InvalidOperationException("Expected a queue implementing IEnumerable, got " +
                                                    (queue == null ? "<null>" : queue.GetType().FullName) + ".");
            foreach (var item in enumerable) result.Add(item);
            return result;
        }

        private static void RestoreQueueBaselineExact(
            object queue,
            IList<object> baselineItems,
            string queueName,
            ICollection<Exception> errors,
            ref int suppressed)
        {
            if (queue == null)
            {
                errors.Add(new ArgumentNullException(queueName));
                return;
            }
            baselineItems = baselineItems ?? Array.Empty<object>();
            List<object> current = null;
            try
            {
                current = SnapshotQueue(queue);
            }
            catch (Exception ex)
            {
                errors.Add(new InvalidOperationException(
                    "Could not inspect server dispatch queue " + queueName + " before forced restoration.", ex));
            }

            if (current != null)
            {
                suppressed += Math.Max(0, current.Count - baselineItems.Count);
                if (current.Count < baselineItems.Count)
                {
                    errors.Add(new InvalidOperationException(
                        "Server dispatch queue " + queueName +
                        " was drained while an isolated simulation RPC was executing: baseline=" +
                        baselineItems.Count + ", current=" + current.Count + "."));
                }
                else
                {
                    for (var i = 0; i < baselineItems.Count; i++)
                    {
                        if (RuntimeObjectsEqual(current[i], baselineItems[i])) continue;
                        errors.Add(new InvalidOperationException(
                            "Server dispatch queue " + queueName +
                            " changed its pre-RPC prefix during isolated simulation execution."));
                        break;
                    }
                }
            }

            var cleared = false;
            try
            {
                Invoke(queue, "Clear");
                cleared = true;
            }
            catch (Exception ex)
            {
                errors.Add(new InvalidOperationException(
                    "Could not clear server dispatch queue " + queueName + " during forced restoration.", ex));
            }

            if (cleared)
            {
                try
                {
                    foreach (var item in baselineItems)
                        Invoke(queue, "Enqueue", item);
                }
                catch (Exception ex)
                {
                    errors.Add(new InvalidOperationException(
                        "Could not repopulate server dispatch queue " + queueName +
                        " during forced restoration.", ex));
                }
            }

            try
            {
                var restored = SnapshotQueue(queue);
                if (restored.Count != baselineItems.Count ||
                    restored.Where((item, index) => !RuntimeObjectsEqual(item, baselineItems[index])).Any())
                {
                    errors.Add(new InvalidOperationException(
                        "Server dispatch queue " + queueName +
                        " did not exactly match its pre-RPC baseline after forced restoration."));
                }
            }
            catch (Exception ex)
            {
                errors.Add(new InvalidOperationException(
                    "Could not verify server dispatch queue " + queueName + " after forced restoration.", ex));
            }
        }

        private object SettleSimulationAfterAction(
            IsolatedSimulationRecord record,
            SimulationStepTiming timing = null,
            int maxPasses = 16)
        {
            if (record?.SimulationContext == null)
                throw new InvalidOperationException("Isolated simulation has no Context to settle.");
            if (maxPasses < 1 || maxPasses > 100000)
                throw new ArgumentOutOfRangeException(
                    nameof(maxPasses),
                    "Simulation settling pass limit must be between 1 and 100000.");
            var settleWatch = timing == null ? null : System.Diagnostics.Stopwatch.StartNew();
            var stageWatch = timing == null ? null : System.Diagnostics.Stopwatch.StartNew();
            var passHashes = new List<string>();
            var passEngineStateHashes = new List<string>();
            var unityRngFingerprints = new List<string>();
            var pumpedTickables = new HashSet<string>(StringComparer.Ordinal);
            var initialRandomBeforeCapture = UnityEngine.Random.state;
            var initialSerialized = record.Battle.Serialize();
            var initialRandomAfterCapture = UnityEngine.Random.state;
            if (!initialRandomBeforeCapture.Equals(initialRandomAfterCapture))
                throw new InvalidOperationException(
                    "Simulation Unity RNG changed while the initial settling JSON was captured.");
            if (timing != null)
            {
                stageWatch.Stop();
                timing.SettleInitialSerializeMs = stageWatch.Elapsed.TotalMilliseconds;
                stageWatch.Restart();
            }
            var initialHash = Sha256(initialSerialized);
            if (timing != null)
            {
                stageWatch.Stop();
                timing.SettleInitialHashMs = stageWatch.Elapsed.TotalMilliseconds;
            }
            passHashes.Add(initialHash);
            passEngineStateHashes.Add("<not-probed-before-first-pump>");
            unityRngFingerprints.Add(
                UnityRandomStateFingerprint(initialRandomAfterCapture));
            var runtimeFingerprints = new List<string> { "not_probed_before_first_pump" };
            string previousCleanEngineStateHash = null;
            var consecutiveCleanMatchingPasses = 0;

            for (var pass = 0; pass < maxPasses; pass++)
            {
                var passTiming = timing == null ? null : new SimulationSettlePassTiming { Pass = pass + 1 };
                if (timing != null) stageWatch.Restart();
                var pumped = PumpSimulationReactiveSystems(record.SimulationContext, pumpedTickables);
                if (timing != null)
                {
                    stageWatch.Stop();
                    passTiming.PumpMs = stageWatch.Elapsed.TotalMilliseconds;
                    passTiming.Pumped = pumped;
                    stageWatch.Restart();
                }
                var randomBeforeCapture = UnityEngine.Random.state;
                var currentSerialized = record.Battle.Serialize();
                if (timing != null)
                {
                    stageWatch.Stop();
                    passTiming.SerializeMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var currentHash = Sha256(currentSerialized);
                var runtimeProbe = record.Battle.ProbeBacteriaRuntimeForSettling();
                var currentRuntimeFingerprint = runtimeProbe.Diagnostic;
                string currentEngineStateHash = null;
                var matchesPreviousCleanEngineState = false;
                if (!runtimeProbe.Pending)
                {
                    if (runtimeProbe.Snapshot == null ||
                        string.IsNullOrWhiteSpace(runtimeProbe.Snapshot.ImmutableFingerprint))
                        throw new InvalidOperationException(
                            "A clean bacteria settling probe did not provide an immutable runtime fingerprint.");
                    currentRuntimeFingerprint = runtimeProbe.Snapshot.ImmutableFingerprint;
                    var verifiedSerialized = record.Battle.Serialize();
                    if (!string.Equals(currentSerialized, verifiedSerialized, StringComparison.Ordinal))
                        throw new InvalidOperationException(
                            "Simulation JSON changed while capturing a clean settling runtime fingerprint.");
                }
                var randomAfterCapture = UnityEngine.Random.state;
                if (!randomBeforeCapture.Equals(randomAfterCapture))
                    throw new InvalidOperationException(
                        "Simulation Unity RNG changed while an atomic settling fingerprint was captured.");
                var currentUnityRngFingerprint =
                    UnityRandomStateFingerprint(randomAfterCapture);
                if (!runtimeProbe.Pending)
                {
                    using (var completeState = new SnapshotRecord
                    {
                        RootProvenance = record.RootProvenance,
                        StateHash = currentHash,
                        Serialized = currentSerialized,
                        UnityRandomState = randomAfterCapture,
                        SimulationBacteriaRuntime = runtimeProbe.Snapshot,
                        OpaqueIdentityRegistrySnapshot =
                            record.Battle.CaptureOpaqueIdentityRegistrySnapshot()
                    })
                    {
                        currentEngineStateHash =
                            CompleteEngineStateHash(completeState);
                    }
                    matchesPreviousCleanEngineState =
                        previousCleanEngineStateHash != null &&
                        string.Equals(
                            currentEngineStateHash,
                            previousCleanEngineStateHash,
                            StringComparison.Ordinal);
                }
                if (timing != null)
                {
                    stageWatch.Stop();
                    passTiming.HashMs = stageWatch.Elapsed.TotalMilliseconds;
                    passTiming.StateHash = currentHash;
                    passTiming.EngineStateHash = currentEngineStateHash;
                    passTiming.UnityRngFingerprint = currentUnityRngFingerprint;
                    passTiming.RuntimeFingerprint = currentRuntimeFingerprint;
                    passTiming.StateChanged = runtimeProbe.Pending ||
                                              !matchesPreviousCleanEngineState;
                    timing.SettlePasses.Add(passTiming);
                }
                passHashes.Add(currentHash);
                passEngineStateHashes.Add(
                    currentEngineStateHash ?? "<bacteria-runtime-pending>");
                unityRngFingerprints.Add(currentUnityRngFingerprint);
                runtimeFingerprints.Add(currentRuntimeFingerprint ?? "<missing>");

                if (runtimeProbe.Pending)
                {
                    consecutiveCleanMatchingPasses = 0;
                    previousCleanEngineStateHash = null;
                }
                else if (matchesPreviousCleanEngineState)
                {
                    consecutiveCleanMatchingPasses++;
                }
                else
                {
                    consecutiveCleanMatchingPasses = 1;
                    previousCleanEngineStateHash = currentEngineStateHash;
                }

                // Require two consecutive clean, identical complete EngineStates.
                // Pending bacteria flags are normal in the first passes after an action;
                // they reset the proof instead of being mistaken for snapshot failure.
                if (consecutiveCleanMatchingPasses >= 2)
                {
                    if (timing != null)
                    {
                        settleWatch.Stop();
                        timing.SettleMs = settleWatch.Elapsed.TotalMilliseconds;
                        timing.SettlingPasses = pass + 1;
                    }
                    return new
                    {
                        settled = true,
                        passes = pass + 1,
                        pumped_reactive_systems = pumpedTickables.OrderBy(x => x).ToArray(),
                        state_hashes = passHashes.ToArray(),
                        engine_state_hashes = passEngineStateHashes.ToArray(),
                        unity_rng_fingerprints = unityRngFingerprints.ToArray(),
                        runtime_fingerprints = runtimeFingerprints.ToArray()
                    };
                }

                if (!pumped)
                {
                    // No simulation-local reactive manager exists to advance pending
                    // work. Returning an unsettled state would recreate inter-RPC drift.
                    throw new InvalidOperationException(
                        "Simulation action could not prove quiescence because no local " +
                        "ReactiveSystemManager could be pumped. Runtime=" +
                        (currentRuntimeFingerprint ?? "<missing>") + ".");
                }
            }

            if (timing != null)
            {
                settleWatch.Stop();
                timing.SettleMs = settleWatch.Elapsed.TotalMilliseconds;
                timing.SettlingPasses = maxPasses;
            }

            throw new InvalidOperationException(
                "Isolated simulation did not settle after " + maxPasses + " reactive-system passes. " +
                "JSON hashes: " + string.Join(" -> ", passHashes) +
                "; complete EngineState hashes: " +
                string.Join(" -> ", passEngineStateHashes) +
                "; Unity RNG fingerprints: " +
                string.Join(" -> ", unityRngFingerprints) +
                "; runtime fingerprints: " + string.Join(" -> ", runtimeFingerprints));
        }

        private static bool PumpSimulationReactiveSystems(object simulationContext, ISet<string> pumpedTypes)
        {
            var pumped = false;
            var tickables = ProbeTryMember(simulationContext, "_tickables") as IEnumerable;
            if (tickables == null) return false;

            foreach (var tickable in tickables)
            {
                if (tickable == null) continue;
                var type = tickable.GetType();
                var fullName = type.FullName ?? type.Name;
                if (!fullName.EndsWith(".ReactiveSystemManager", StringComparison.Ordinal) &&
                    !string.Equals(type.Name, "ReactiveSystemManager", StringComparison.Ordinal))
                    continue;

                Invoke(tickable, "Tick");
                // ReactiveSystemManager implements ILateTickable itself. Calling the
                // same instance's LateTick directly avoids advancing unrelated local
                // tickables such as AI or timers.
                try { Invoke(tickable, "LateTick"); } catch (MissingMethodException) { }
                pumpedTypes?.Add(fullName);
                pumped = true;
            }
            return pumped;
        }

        private IsolatedSimulationRecord RequireSimulation(JObject parameters)
        {
            var record = RequireSimulationRecord(parameters);
            var simulationId = record.SimulationId;
            if (_simulationBackendFault != null &&
                ReferenceEquals(_faultedSimulationBattleManager, record.OwningServerBattleManager))
            {
                record.Ready = false;
                record.Faulted = true;
                record.FaultReason = _simulationBackendFault;
            }
            if (record.Faulted)
                throw new InvalidOperationException(
                    "Simulation " + simulationId + " is faulted and must be destroyed: " +
                    (record.FaultReason ?? "unknown fault"));
            if (!record.Ready || !record.BattlefieldClaimed || record.Battle == null)
                throw new InvalidOperationException(
                    "Simulation " + simulationId + " is not active; lifecycle_state=" +
                    (record.LifecycleState ?? "unknown") + ". Only destroy/list/metrics are allowed.");
            if (TryIsDisposed(record.OwningServerBattleManager) != false ||
                TryIsBattlefieldClaimed(record.OwningServerBattleManager, simulationId) != true)
            {
                record.Ready = false;
                record.BattlefieldClaimed = false;
                record.OwnershipState = "ownership_unknown";
                record.LifecycleState = "ownership_unknown";
                record.NoTouch = true;
                throw new InvalidOperationException(
                    "Simulation " + simulationId +
                    " is no longer positively owned by its original BattleManager; no facade was touched.");
            }
            if (!TryVerifySimulationContextFrozen(record, out var topologyError))
            {
                PoisonSimulationBackend(
                    record,
                    "Simulation " + simulationId + " lost its complete Context freeze topology: " + topologyError);
                throw new InvalidOperationException(
                    "Simulation " + simulationId + " lost its complete Context freeze topology: " +
                    topologyError);
            }
            return record;
        }

        private IsolatedSimulationRecord RequireSimulationRecord(JObject parameters)
        {
            var simulationId = RequireSimulationId(parameters);
            if (!_simulations.TryGetValue(simulationId, out var record))
                throw new KeyNotFoundException("Unknown simulation_id: " + simulationId);
            return record;
        }

        private static string RequireSimulationId(JObject parameters)
        {
            var simulationId = RequireHandleIdentifier(
                parameters, "simulation_id", "isolated simulation RPC");
            RequireAllowedSimulationIdentifier(simulationId, "simulation_id");
            return simulationId;
        }

        private static string RequireSimulationCreationToken(
            JToken value, string fieldName)
        {
            if (value == null || value.Type != JTokenType.String)
                throw new ArgumentException(fieldName + " must be a JSON string");
            var token = value.Value<string>();
            if (token == null ||
                !token.StartsWith(
                    SdkSimulationCreationTokenPrefix, StringComparison.Ordinal))
            {
                throw new ArgumentException(
                    fieldName + " uses an unsupported capability namespace");
            }
            var suffix = token.Substring(SdkSimulationCreationTokenPrefix.Length);
            if (suffix.Length != SdkSimulationCreationTokenHexLength ||
                suffix.Any(character =>
                    !(character >= '0' && character <= '9') &&
                    !(character >= 'a' && character <= 'f')))
            {
                throw new ArgumentException(
                    fieldName + " must contain exactly 256 bits of lowercase hex");
            }
            return token;
        }

        private static bool SimulationCreationTokensEqual(string left, string right)
        {
            if (left == null || right == null) return false;
            if (left.Length != right.Length) return false;
            var difference = 0;
            for (var index = 0; index < left.Length; index++)
                difference |= left[index] ^ right[index];
            return difference == 0;
        }

        private static JObject OwnedSimulationDestroyParameters(
            IsolatedSimulationRecord record)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            if (record.CreationToken == null)
                throw new InvalidOperationException(
                    "An owned active simulation record has no creation capability token.");
            return new JObject
            {
                ["simulation_id"] = record.SimulationId,
                ["expected_creation_token"] = record.CreationToken
            };
        }

        private static void RequireOnlyFields(
            JObject parameters, string operation, params string[] allowedFields)
        {
            if (parameters == null)
                throw new ArgumentException(operation + " requires a params object");
            var allowed = new HashSet<string>(
                allowedFields ?? Array.Empty<string>(), StringComparer.Ordinal);
            var unexpected = parameters.Properties()
                .Select(property => property.Name)
                .Where(name => !allowed.Contains(name))
                .OrderBy(name => name, StringComparer.Ordinal)
                .ToArray();
            if (unexpected.Length != 0)
                throw new ArgumentException(
                    operation + " has unsupported fields: " +
                    string.Join(",", unexpected));
        }

        private static string RequireSnapshotId(JObject parameters, string operation)
        {
            var snapshotId = RequireHandleIdentifier(parameters, "snapshot_id", operation);
            RequireExactSdkIdentifier(
                snapshotId,
                ResourceHandleDomain.LegacySnapshot,
                operation + " snapshot_id");
            return snapshotId;
        }

        private static string SimulationHandleOwnerKey(string simulationId)
        {
            if (string.IsNullOrWhiteSpace(simulationId))
                throw new ArgumentException("simulation identifier must be non-empty", nameof(simulationId));
            return "simulation-handle:" + simulationId;
        }

        private static void RequireAllowedSimulationIdentifier(
            string identifier,
            string fieldName)
        {
            if (IsExactSdkIdentifier(identifier, ResourceHandleDomain.Simulation)) return;
            if (identifier.StartsWith(
                    BridgeGeneratedSimulationIdPrefix, StringComparison.Ordinal))
            {
                throw new ArgumentException(
                    fieldName +
                    " uses the bridge-reserved generated-handle namespace.");
            }
            if (identifier.StartsWith(ReservedSdkIdPrefix, StringComparison.Ordinal))
            {
                throw new ArgumentException(
                    fieldName +
                    " uses a malformed or cross-domain reserved SDK handle namespace.");
            }
            // Non-reserved raw-RPC simulation IDs remain supported under the separate,
            // process-lifetime custom-ID ABA budget.
        }

        private static string RequireCallerSelectedSimulationIdentifier(
            JObject parameters,
            string fieldName,
            string operation)
        {
            var identifier = RequireHandleIdentifier(parameters, fieldName, operation);
            RequireAllowedSimulationIdentifier(identifier, fieldName);
            return identifier;
        }

        private static void RequireExactSdkIdentifier(
            string identifier,
            ResourceHandleDomain expectedDomain,
            string fieldName)
        {
            if (IsExactSdkIdentifier(identifier, expectedDomain)) return;
            throw new ArgumentException(
                fieldName +
                " must use its exact SDK CSPRNG namespace and 32 lowercase hexadecimal suffix.");
        }

        private static bool IsExactSdkIdentifier(
            string identifier,
            ResourceHandleDomain domain)
        {
            if (identifier == null) return false;
            string prefix;
            switch (domain)
            {
                case ResourceHandleDomain.Simulation:
                    prefix = SdkSimulationIdPrefix;
                    break;
                case ResourceHandleDomain.EngineState:
                    prefix = SdkEngineStateIdPrefix;
                    break;
                case ResourceHandleDomain.LegacySnapshot:
                    prefix = SdkSnapshotIdPrefix;
                    break;
                default:
                    return false;
            }
            if (!identifier.StartsWith(prefix, StringComparison.Ordinal) ||
                identifier.Length != prefix.Length + SdkIdentifierHexLength)
                return false;
            for (var index = prefix.Length; index < identifier.Length; index++)
            {
                var character = identifier[index];
                if ((character < '0' || character > '9') &&
                    (character < 'a' || character > 'f'))
                    return false;
            }
            return true;
        }

        private static string RequireHandleIdentifier(
            JObject parameters,
            string fieldName,
            string operation)
        {
            var token = parameters?[fieldName];
            if (token == null || token.Type != JTokenType.String)
                throw new ArgumentException(
                    operation + " requires " + fieldName + " as a JSON string");
            var identifier = token.Value<string>();
            if (string.IsNullOrWhiteSpace(identifier) ||
                identifier.Any(char.IsWhiteSpace))
                throw new ArgumentException(
                    fieldName + " must be non-empty and must not contain whitespace");
            return identifier;
        }

        private static bool RequireBooleanField(
            JObject parameters,
            string fieldName,
            string operation)
        {
            var token = parameters?[fieldName];
            if (token == null || token.Type != JTokenType.Boolean)
                throw new ArgumentException(
                    operation + " requires " + fieldName + " as a JSON boolean");
            return token.Value<bool>();
        }

        private static bool IsBattlefieldClaimed(object battleManager, string battleIdentifier)
        {
            if (battleManager == null)
                throw new ArgumentNullException(nameof(battleManager));
            return Convert.ToBoolean(Invoke(battleManager, "IsClaimed", battleIdentifier));
        }

        private static bool? TryIsBattlefieldClaimed(object battleManager, string battleIdentifier)
        {
            if (battleManager == null || string.IsNullOrWhiteSpace(battleIdentifier)) return null;
            try { return IsBattlefieldClaimed(battleManager, battleIdentifier); }
            catch { return null; }
        }

        private static bool? TryIsDisposed(object target)
        {
            if (target == null) return null;
            try { return Convert.ToBoolean(GetMember(target, "IsDisposed")); }
            catch { return null; }
        }

        private static IList RequireParentSubContexts(IsolatedSimulationRecord record)
        {
            if (record?.ParentServerContext == null || record.SimulationContext == null)
                throw new InvalidOperationException(
                    "Simulation lifecycle is missing a parent or child Context.");
            return ProbeTryMember(record.ParentServerContext, "_subContexts") as IList
                ?? throw new InvalidOperationException(
                    "Parent server Context did not expose its _subContexts list.");
        }

        private static int CountParentSubContextReferences(IsolatedSimulationRecord record)
        {
            var subContexts = RequireParentSubContexts(record);
            var count = 0;
            for (var i = 0; i < subContexts.Count; i++)
            {
                if (ReferenceEquals(subContexts[i], record.SimulationContext)) count++;
            }
            return count;
        }

        private static void EnsureParentSubContextDetached(IsolatedSimulationRecord record)
        {
            var subContexts = RequireParentSubContexts(record);
            var count = CountParentSubContextReferences(record);
            if (count > 1) record.TopologyWasNormalized = true;
            for (var i = subContexts.Count - 1; i >= 0; i--)
            {
                if (ReferenceEquals(subContexts[i], record.SimulationContext))
                    subContexts.RemoveAt(i);
            }
            if (CountParentSubContextReferences(record) != 0)
                throw new InvalidOperationException(
                    "Could not detach simulation Context from its parent Context.");
            record.ContextDetachedFromParentTicks = true;
        }

        private static void EnsureParentSubContextRegistered(IsolatedSimulationRecord record)
        {
            var subContexts = RequireParentSubContexts(record);
            var count = CountParentSubContextReferences(record);
            if (count > 1)
            {
                record.TopologyWasNormalized = true;
                for (var i = subContexts.Count - 1; i >= 0; i--)
                {
                    if (ReferenceEquals(subContexts[i], record.SimulationContext))
                        subContexts.RemoveAt(i);
                }
                count = 0;
            }
            if (count == 0)
                subContexts.Add(record.SimulationContext);
            if (CountParentSubContextReferences(record) != 1)
                throw new InvalidOperationException(
                    "Could not restore exactly one parent registration for simulation Context.");
            record.ContextDetachedFromParentTicks = false;
        }

        private static object GetContextTickableManager(object context)
        {
            if (context == null) return null;
            var managers = ProbeTryMember(context, "_managers");
            return managers == null ? null : ProbeTryMember(managers, "TickableManager");
        }

        private sealed class TickRegistrationMatch
        {
            public object Entry;
            public object Collection;
            public bool Removed;
        }

        private static List<TickRegistrationMatch> InspectContextTickRegistrations(
            object tickableManager,
            object context,
            bool late)
        {
            if (tickableManager == null || context == null)
                throw new InvalidOperationException("Cannot inspect a null simulation tick registration.");
            var updater = ProbeTryMember(tickableManager, late ? "_lateUpdater" : "_updater")
                ?? throw new InvalidOperationException(
                    "Zenject TickableManager did not expose the expected task updater.");
            var matches = new List<TickRegistrationMatch>();
            foreach (var collectionName in new[] { "_tasks", "_queuedTasks" })
            {
                var collection = ProbeTryMember(updater, collectionName)
                    ?? throw new InvalidOperationException(
                        "Zenject task updater did not expose " + collectionName + ".");
                foreach (var entry in ProbeEnumerate(collection))
                {
                    if (entry == null) continue;
                    var task = ProbeTryMember(entry, "Task");
                    if (!ReferenceEquals(task, context)) continue;
                    matches.Add(new TickRegistrationMatch
                    {
                        Entry = entry,
                        Collection = collection,
                        Removed = Convert.ToBoolean(GetMember(entry, "IsRemoved"))
                    });
                }
            }
            return matches;
        }

        private static void EnsureContextTickRegistrationDetached(
            IsolatedSimulationRecord record,
            bool late)
        {
            if (record?.SimulationTickableManager == null || record.SimulationContext == null)
                throw new InvalidOperationException(
                    "Simulation lifecycle is missing its Context TickableManager.");
            var matches = InspectContextTickRegistrations(
                record.SimulationTickableManager, record.SimulationContext, late);
            if (matches.Count > 1)
            {
                // Zenject's RemoveTask uses Single() and cannot heal duplicates.
                // Mark every duplicate TaskInfo removed directly so cleanup can later
                // normalize one route without leaving an automatically ticking Context.
                record.TopologyWasNormalized = true;
                foreach (var match in matches)
                {
                    if (!match.Removed) SetMember(match.Entry, "IsRemoved", true);
                }
                var retained = matches[0];
                foreach (var extra in matches.Skip(1))
                    Invoke(extra.Collection, "Remove", extra.Entry);
            }
            else if (matches.Count == 1 && !matches[0].Removed)
                Invoke(
                    record.SimulationTickableManager,
                    late ? "RemoveLate" : "Remove",
                    record.SimulationContext);

            matches = InspectContextTickRegistrations(
                record.SimulationTickableManager, record.SimulationContext, late);
            if (matches.Any(match => !match.Removed))
                throw new InvalidOperationException(
                    "Could not detach simulation Context from Zenject " +
                    (late ? "LateTick" : "Tick") + ".");
            if (late)
                record.ContextRemovedFromLateTickableManager = true;
            else
                record.ContextRemovedFromTickableManager = true;
        }

        private static void EnsureContextTickRegistrationRegistered(
            IsolatedSimulationRecord record,
            bool late)
        {
            if (record?.SimulationTickableManager == null || record.SimulationContext == null)
                throw new InvalidOperationException(
                    "Simulation lifecycle is missing its Context TickableManager.");
            var matches = InspectContextTickRegistrations(
                record.SimulationTickableManager, record.SimulationContext, late);
            if (matches.Count > 1) record.TopologyWasNormalized = true;

            if (matches.Count != 0)
            {
                // TaskUpdater.RemoveTask leaves a tombstone until its next manager
                // frame. Re-activate that exact TaskInfo instead of Add/AddLate, whose
                // duplicate guard still sees the removed entry.
                var retained = matches.FirstOrDefault(match => !match.Removed) ?? matches[0];
                foreach (var extra in matches.Where(match => !ReferenceEquals(match.Entry, retained.Entry)))
                {
                    SetMember(extra.Entry, "IsRemoved", true);
                    Invoke(extra.Collection, "Remove", extra.Entry);
                }
                SetMember(retained.Entry, "IsRemoved", false);
            }
            else
            {
                Invoke(
                    record.SimulationTickableManager,
                    late ? "AddLate" : "Add",
                    record.SimulationContext);
            }

            matches = InspectContextTickRegistrations(
                record.SimulationTickableManager, record.SimulationContext, late);
            if (matches.Count != 1 || matches[0].Removed)
                throw new InvalidOperationException(
                    "Could not restore exactly one active Zenject " +
                    (late ? "LateTick" : "Tick") + " registration for simulation Context.");
            if (late)
                record.ContextRemovedFromLateTickableManager = false;
            else
                record.ContextRemovedFromTickableManager = false;
        }

        private static Exception TryRefreezeSimulationContext(IsolatedSimulationRecord record)
        {
            var errors = new List<Exception>();
            try { EnsureParentSubContextDetached(record); } catch (Exception ex) { errors.Add(ex); }
            try { EnsureContextTickRegistrationDetached(record, late: false); } catch (Exception ex) { errors.Add(ex); }
            try { EnsureContextTickRegistrationDetached(record, late: true); } catch (Exception ex) { errors.Add(ex); }
            if (!TryVerifySimulationContextFrozen(record, out var verificationError))
                errors.Add(new InvalidOperationException(
                    "Simulation Context is not fully frozen after refreeze: " +
                    (verificationError ?? "unknown topology mismatch")));
            if (errors.Count == 0) return null;
            return errors.Count == 1
                ? errors[0]
                : new AggregateException("Simulation Context could not be fully refrozen.", errors);
        }

        private static bool TryVerifySimulationContextFrozen(
            IsolatedSimulationRecord record,
            out string error)
        {
            error = null;
            try
            {
                if (record == null || record.SimulationContext == null ||
                    record.ParentServerContext == null || record.SimulationTickableManager == null)
                {
                    error = "missing Context/parent/TickableManager";
                    return false;
                }
                var currentTickableManager = GetContextTickableManager(
                    record.SimulationContext);
                if (currentTickableManager == null ||
                    !ReferenceEquals(
                        currentTickableManager,
                        record.SimulationTickableManager))
                {
                    error = "simulation Context TickableManager binding changed";
                    return false;
                }
                var parentReferences = CountParentSubContextReferences(record);
                var tickActive = InspectContextTickRegistrations(
                    record.SimulationTickableManager, record.SimulationContext, late: false)
                    .Count(match => !match.Removed);
                var lateActive = InspectContextTickRegistrations(
                    record.SimulationTickableManager, record.SimulationContext, late: true)
                    .Count(match => !match.Removed);
                if (parentReferences == 0 && tickActive == 0 && lateActive == 0)
                    return true;
                error = "parent_refs=" + parentReferences +
                        ", tick_active=" + tickActive +
                        ", late_tick_active=" + lateActive;
                return false;
            }
            catch (Exception ex)
            {
                error = Unwrap(ex).Message;
                return false;
            }
        }

        private static bool IsSimulationContextFrozen(IsolatedSimulationRecord record)
        {
            return TryVerifySimulationContextFrozen(record, out _);
        }

        private static object ProbeTryMember(object target, string name)
        {
            if (target == null) return null;
            try { return GetMember(target, name); }
            catch { return null; }
        }

        private static IEnumerable<object> ProbeEnumerate(object value)
        {
            if (!(value is IEnumerable enumerable)) yield break;
            foreach (var item in enumerable) yield return item;
        }

        private static object DescribeRuntimeObject(object value)
        {
            if (value == null) return null;
            var type = value.GetType();
            var flags = BindingFlags.Instance | BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;
            bool Relevant(string name)
            {
                if (string.IsNullOrEmpty(name)) return false;
                var n = name.ToLowerInvariant();
                return n.Contains("battle") || n.Contains("container") || n.Contains("context") ||
                       n.Contains("create") || n.Contains("add") || n.Contains("register") ||
                       n.Contains("remove") || n.Contains("destroy") || n.Contains("dispose") ||
                       n.Contains("clone") || n.Contains("copy") || n.Contains("instantiate") ||
                       n.Contains("resolve") || n.Contains("subcontainer") || n.Contains("inject") ||
                       n.Contains("state") || n.Contains("facade") || n.Contains("bacteria") ||
                       n.Contains("trigger") || n.Contains("command") || n.Contains("setup") ||
                       n.Contains("initialize") || n.Contains("install");
            }

            var methods = type.GetMethods(flags)
                .Where(m => !m.IsSpecialName && Relevant(m.Name))
                .OrderBy(m => m.Name)
                .ThenBy(m => m.GetParameters().Length)
                .Take(160)
                .Select(DescribeMethod)
                .ToArray();
            var properties = type.GetProperties(flags)
                .Where(p => Relevant(p.Name) || Relevant(p.PropertyType?.Name))
                .OrderBy(p => p.Name)
                .Take(100)
                .Select(p => new
                {
                    name = p.Name,
                    type = FriendlyTypeName(p.PropertyType),
                    can_read = p.CanRead,
                    can_write = p.CanWrite
                }).ToArray();
            var fields = type.GetFields(flags)
                .Where(f => Relevant(f.Name) || Relevant(f.FieldType?.Name))
                .OrderBy(f => f.Name)
                .Take(100)
                .Select(f => new
                {
                    name = f.Name,
                    type = FriendlyTypeName(f.FieldType),
                    is_static = f.IsStatic,
                    is_readonly = f.IsInitOnly
                }).ToArray();
            var constructors = type.GetConstructors(flags)
                .OrderBy(c => c.GetParameters().Length)
                .Take(40)
                .Select(c => new
                {
                    parameters = c.GetParameters().Select(DescribeParameter).ToArray()
                }).ToArray();

            return new
            {
                type = type.FullName,
                assembly = type.Assembly.GetName().Name,
                base_type = type.BaseType?.FullName,
                interfaces = type.GetInterfaces().Select(t => t.FullName).OrderBy(x => x).ToArray(),
                constructors,
                methods,
                properties,
                fields
            };
        }

        private static object DescribeMethod(MethodInfo method)
        {
            return new
            {
                name = method.Name,
                return_type = FriendlyTypeName(method.ReturnType),
                is_static = method.IsStatic,
                visibility = method.IsPublic ? "public" : method.IsFamily ? "protected" : "nonpublic",
                generic_arguments = method.IsGenericMethodDefinition ? method.GetGenericArguments().Length : 0,
                parameters = method.GetParameters().Select(DescribeParameter).ToArray()
            };
        }

        private static object DescribeParameter(ParameterInfo parameter)
        {
            return new
            {
                name = parameter.Name,
                type = FriendlyTypeName(parameter.ParameterType),
                optional = parameter.IsOptional
            };
        }

        private static string TypeName(object value) => value?.GetType().FullName;

        private static string FriendlyTypeName(Type type)
        {
            if (type == null) return null;
            if (!type.IsGenericType) return type.FullName ?? type.Name;
            var root = type.GetGenericTypeDefinition().FullName;
            var tick = root?.IndexOf('`') ?? -1;
            if (tick >= 0) root = root.Substring(0, tick);
            return (root ?? type.Name) + "<" + string.Join(",", type.GetGenericArguments().Select(FriendlyTypeName)) + ">";
        }

        private object Status()
        {
            return Status(RequireBattle());
        }

        private object Status(BattleFacadeHandle battle, string serialized = null)
        {
            // Materialize every field before taking the coordination hash. Some SoC
            // facade reads lazily update serializer-visible runtime bookkeeping. A
            // hash captured before those reads describes neither the returned status
            // nor the authoritative state at RPC return.
            var hasActor = battle.TryGetCurrentTroop(out var troopId, out var teamId);
            var actorTroopRef = hasActor
                ? battle.OpaqueTroopReferenceForInternalId(troopId)
                : null;
            var actorTeamRef = hasActor
                ? battle.OpaqueTeamReferenceForInternalId(teamId)
                : null;
            var actorCommanderRef = hasActor
                ? battle.CurrentCommanderReferenceForTeam(teamId)
                : null;
            var size = battle.Size;
            var battleIdentifier = battle.BattleIdentifier;
            var isActive = battle.IsBattleActive;
            var isFinalized = battle.IsBattleFinalized;
            var round = battle.CurrentRound;
            var turn = battle.CurrentTurn;
            serialized = serialized ?? battle.Serialize();
            return new
            {
                schema = "soc-battle-status/1",
                battle_identifier = battleIdentifier,
                state_hash = Sha256(serialized),
                is_active = isActive,
                is_finalized = isFinalized,
                round,
                turn,
                actor = new
                {
                    troop_ref = actorTroopRef,
                    team_ref = actorTeamRef,
                    commander_ref = actorCommanderRef
                },
                board = new { width = size.x, height = size.y }
            };
        }

        private object Observe(JObject parameters)
        {
            var capture = (ObservationCapture)null;
            return ObserveWithDecisionLease(
                RequireBattle(), parameters, null, out capture);
        }

        private object ObserveInternal(BattleFacadeHandle battle)
        {
            return CaptureObservation(battle).Observation;
        }

        private ObservationCapture CaptureObservation(BattleFacadeHandle battle, bool collectTiming = false)
        {
            const int maxPasses = 8;
            var timing = collectTiming ? new ObservationTiming() : null;
            var totalWatch = collectTiming ? System.Diagnostics.Stopwatch.StartNew() : null;
            var stateHashes = new List<string>();

            var stageWatch = collectTiming ? System.Diagnostics.Stopwatch.StartNew() : null;
            var initialSerialized = battle.Serialize();
            if (collectTiming)
            {
                stageWatch.Stop();
                timing.InitialSerializeMs = stageWatch.Elapsed.TotalMilliseconds;
                stageWatch.Restart();
            }
            var stateHash = Sha256(initialSerialized);
            if (collectTiming)
            {
                stageWatch.Stop();
                timing.InitialHashMs = stageWatch.Elapsed.TotalMilliseconds;
            }
            stateHashes.Add(stateHash);
            var changedDuringMaterialization = false;

            for (var pass = 1; pass <= maxPasses; pass++)
            {
                var passTiming = collectTiming ? new ObservationPassTiming
                {
                    Pass = pass,
                    StateHashBefore = stateHash
                } : null;
                var passWatch = collectTiming ? System.Diagnostics.Stopwatch.StartNew() : null;

                // All SoC-facing reads happen before the final Serialize call. This
                // is intentional: snapshot helpers can lazily materialize caches or
                // modifier bookkeeping that is serializer-visible even though the
                // player-semantic observation itself is unchanged.
                if (collectTiming) stageWatch.Restart();
                var battleIdentifier = battle.BattleIdentifier;
                var hasActor = battle.TryGetCurrentTroop(out var troopId, out var teamId);
                var actorTroopRef = hasActor
                    ? battle.OpaqueTroopReferenceForInternalId(troopId)
                    : null;
                var actorTeamRef = hasActor
                    ? battle.OpaqueTeamReferenceForInternalId(teamId)
                    : null;
                var active = battle.IsBattleActive;
                var finalized = battle.IsBattleFinalized;
                var quickBattle = battle.IsQuickBattle;
                var attackingTeamId = battle.AttackingTeamId;
                var defendingTeamId = battle.DefendingTeamId;
                var attackingTeamRef = battle.OpaqueTeamReferenceForInternalId(attackingTeamId);
                var defendingTeamRef = battle.OpaqueTeamReferenceForInternalId(defendingTeamId);
                var size = battle.Size;
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.IdentityAndBattleMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var map = battle.MapSnapshot();
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.MapMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var round = battle.CurrentRound;
                var turn = battle.CurrentTurn;
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.TurnMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var teams = battle.TeamSnapshot();
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.TeamsMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var troops = battle.TroopSnapshot();
                var troopAbilityCatalog = battle.TroopAbilityCatalogSnapshot(ensureCurrentTroops: false);
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.TroopsMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var commanders = battle.CommanderSnapshot();
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.CommandersMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var spellCatalog = battle.SpellCatalogSnapshot();
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.SpellCatalogMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var initiative = battle.QueueSnapshot();
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.InitiativeMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var result = battle.BattleResultSnapshot();
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.ResultMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }

                var materializedSerialized = battle.Serialize();
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.FinalSerializeMs = stageWatch.Elapsed.TotalMilliseconds;
                    stageWatch.Restart();
                }
                var materializedHash = Sha256(materializedSerialized);
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.FinalHashMs = stageWatch.Elapsed.TotalMilliseconds;
                }
                stateHashes.Add(materializedHash);

                if (!string.Equals(stateHash, materializedHash, StringComparison.Ordinal))
                {
                    // Discard the mixed pre/post-materialization payload and rebuild
                    // it from the now-authoritative state. The loop is bounded so a
                    // genuinely mutating read path cannot be mistaken for quiescence.
                    changedDuringMaterialization = true;
                    if (collectTiming)
                    {
                        passWatch.Stop();
                        passTiming.TotalMs = passWatch.Elapsed.TotalMilliseconds;
                        passTiming.StateHashAfter = materializedHash;
                        passTiming.StateChanged = true;
                        timing.Passes.Add(passTiming);
                    }
                    stateHash = materializedHash;
                    continue;
                }

                if (collectTiming) stageWatch.Restart();
                var missingSemantics = new List<string>();
                if (!map.TerrainComplete) missingSemantics.Add("terrain_layers");
                if (!map.MapEntitiesComplete) missingSemantics.Add("map_entity_geometry");
                if (!battle.TroopCoreSemanticsComplete) missingSemantics.Add("troops");
                if (!battle.CommanderSemanticsComplete) missingSemantics.Add("commander_semantics");
                if (!spellCatalog.Complete) missingSemantics.Add("spells");
                if (!troopAbilityCatalog.Complete) missingSemantics.Add("troop_abilities");
                if (!result.CasualtiesComplete) missingSemantics.Add("battle_result");

                var observation = new
                {
                    schema = ControllerObservationSchema,
                    // `control` is RPC coordination metadata, deliberately separated
                    // from the semantic payload so policy encoders can drop it wholesale.
                    control = new
                    {
                        battle_identifier = battleIdentifier,
                        state_hash = materializedHash,
                        // CaptureObservation is also used by private simulation and
                        // settling paths.  The controller endpoint replaces this null
                        // atomically with a fresh registry-issued lease before returning
                        // a nonterminal observation; nominal projections always drop it.
                        decision_token = (string)null
                    },
                    battle = new
                    {
                        active,
                        finalized,
                        quick_battle = quickBattle,
                        attacking_team_ref = attackingTeamRef,
                        defending_team_ref = defendingTeamRef
                    },
                    board = new
                    {
                        width = size.x,
                        height = size.y,
                        map_type = map.MapType,
                        cells = map.Cells
                    },
                    turn = new
                    {
                        round,
                        turn_index = turn,
                        active_troop_ref = actorTroopRef,
                        active_team_ref = actorTeamRef
                    },
                    teams,
                    troops,
                    commanders,
                    spell_catalog = new
                    {
                        schema = "soc-spell-catalog/1",
                        catalog_id = spellCatalog.CatalogId,
                        spell_count = spellCatalog.Entries.Count
                    },
                    troop_ability_catalog = new
                    {
                        schema = "soc-troop-ability-catalog/1",
                        catalog_id = troopAbilityCatalog.CatalogId,
                        ability_count = troopAbilityCatalog.Entries.Count
                    },
                    initiative,
                    map_entities = map.Entities,
                    result = result.Payload,
                    completeness = new
                    {
                        terrain = map.TerrainComplete ? "layers_and_static_walkability" : "partial",
                        map_entities = map.MapEntitiesComplete ? "visible_geometry_identity_health" : "partial",
                        troops = battle.TroopCoreSemanticsComplete ? "core" : "partial",
                        commanders = battle.CommanderSemanticsComplete
                            ? "identity_essence_income_wallet_skills_and_battle_stats"
                            : "partial",
                        spells = spellCatalog.Complete
                            ? "catalog_reference_plus_commander_spell_state"
                            : "partial",
                        troop_abilities = troopAbilityCatalog.Complete
                            ? "catalog_reference_plus_troop_state"
                            : "partial",
                        battle_result = result.CasualtiesComplete
                            ? "outcome_and_casualties"
                            : "partial",
                        missing = missingSemantics
                            .Distinct(StringComparer.Ordinal)
                            .OrderBy(x => x, StringComparer.Ordinal)
                            .ToArray()
                    }
                };
                if (collectTiming)
                {
                    stageWatch.Stop();
                    passTiming.AssembleObservationMs = stageWatch.Elapsed.TotalMilliseconds;
                    passWatch.Stop();
                    passTiming.TotalMs = passWatch.Elapsed.TotalMilliseconds;
                    passTiming.StateHashAfter = materializedHash;
                    passTiming.StateChanged = false;
                    timing.Passes.Add(passTiming);
                    totalWatch.Stop();
                    timing.TotalMs = totalWatch.Elapsed.TotalMilliseconds;
                }

                return new ObservationCapture
                {
                    Observation = observation,
                    Serialized = materializedSerialized,
                    StateHash = materializedHash,
                    Terminal = result.Terminal,
                    WinnerTeamId = result.WinnerTeamId,
                    LoserTeamId = result.LoserTeamId,
                    Draw = result.Draw,
                    MaterializationPasses = pass,
                    StateChangedDuringMaterialization = changedDuringMaterialization,
                    StateHashes = stateHashes.ToArray(),
                    Timing = timing
                };
            }

            if (collectTiming)
            {
                totalWatch.Stop();
                timing.TotalMs = totalWatch.Elapsed.TotalMilliseconds;
            }
            throw new InvalidOperationException(
                "Normalized battle observation did not become hash-stable after " + maxPasses +
                " materialization passes. Hashes: " + string.Join(" -> ", stateHashes));
        }

        private object ObservationProfile(BattleFacadeHandle battle, JObject parameters)
        {
            var samples = parameters?["samples"]?.Value<int?>() ?? 8;
            if (samples < 1 || samples > 32)
                throw new ArgumentOutOfRangeException(nameof(samples), "samples must be between 1 and 32");

            var captures = new List<ObservationCapture>();
            for (var i = 0; i < samples; i++)
            {
                var capture = CaptureObservation(battle, collectTiming: true);
                var jsonWatch = System.Diagnostics.Stopwatch.StartNew();
                var observationJson = Newtonsoft.Json.JsonConvert.SerializeObject(
                    capture.Observation, Newtonsoft.Json.Formatting.None);
                jsonWatch.Stop();
                capture.Timing.ObservationJsonSerializeMs = jsonWatch.Elapsed.TotalMilliseconds;
                capture.Timing.ObservationJsonChars = observationJson.Length;
                captures.Add(capture);
            }

            var timings = captures.Select(x => x.Timing).Where(x => x != null).ToArray();
            var stablePasses = timings.Select(x => x.Passes.Last()).ToArray();
            Func<IEnumerable<double>, object> summarize = values =>
            {
                var sorted = values.OrderBy(x => x).ToArray();
                if (sorted.Length == 0) return new { count = 0, mean_ms = 0.0, p50_ms = 0.0, min_ms = 0.0, max_ms = 0.0 };
                var middle = sorted.Length / 2;
                var p50 = sorted.Length % 2 == 0
                    ? (sorted[middle - 1] + sorted[middle]) / 2.0
                    : sorted[middle];
                return new
                {
                    count = sorted.Length,
                    mean_ms = sorted.Average(),
                    p50_ms = p50,
                    min_ms = sorted.First(),
                    max_ms = sorted.Last()
                };
            };

            return new
            {
                schema = "soc-observation-profile/0.5.2.5",
                samples,
                observation_schema = ControllerObservationSchema,
                battle_identifier = battle.BattleIdentifier,
                summary = new
                {
                    capture_total = summarize(timings.Select(x => x.TotalMs)),
                    initial_serialize = summarize(timings.Select(x => x.InitialSerializeMs)),
                    initial_hash = summarize(timings.Select(x => x.InitialHashMs)),
                    observation_json_serialize = summarize(timings.Select(x => x.ObservationJsonSerializeMs)),
                    observation_json_chars = summarize(timings.Select(x => (double)x.ObservationJsonChars)),
                    stable_pass = new
                    {
                        total = summarize(stablePasses.Select(x => x.TotalMs)),
                        identity_and_battle = summarize(stablePasses.Select(x => x.IdentityAndBattleMs)),
                        map = summarize(stablePasses.Select(x => x.MapMs)),
                        turn = summarize(stablePasses.Select(x => x.TurnMs)),
                        teams = summarize(stablePasses.Select(x => x.TeamsMs)),
                        troops = summarize(stablePasses.Select(x => x.TroopsMs)),
                        commanders = summarize(stablePasses.Select(x => x.CommandersMs)),
                        spell_catalog = summarize(stablePasses.Select(x => x.SpellCatalogMs)),
                        initiative = summarize(stablePasses.Select(x => x.InitiativeMs)),
                        result = summarize(stablePasses.Select(x => x.ResultMs)),
                        final_serialize = summarize(stablePasses.Select(x => x.FinalSerializeMs)),
                        final_hash = summarize(stablePasses.Select(x => x.FinalHashMs)),
                        assemble_observation = summarize(stablePasses.Select(x => x.AssembleObservationMs))
                    }
                },
                captures = timings.Select((x, index) => new
                {
                    sample = index,
                    total_ms = x.TotalMs,
                    initial_serialize_ms = x.InitialSerializeMs,
                    initial_hash_ms = x.InitialHashMs,
                    observation_json_serialize_ms = x.ObservationJsonSerializeMs,
                    observation_json_chars = x.ObservationJsonChars,
                    materialization_passes = x.Passes.Count,
                    state_changed_during_materialization = x.Passes.Any(p => p.StateChanged),
                    passes = x.Passes.Select(p => new
                    {
                        pass = p.Pass,
                        total_ms = p.TotalMs,
                        state_changed = p.StateChanged,
                        state_hash_before = p.StateHashBefore,
                        state_hash_after = p.StateHashAfter,
                        identity_and_battle_ms = p.IdentityAndBattleMs,
                        map_ms = p.MapMs,
                        turn_ms = p.TurnMs,
                        teams_ms = p.TeamsMs,
                        troops_ms = p.TroopsMs,
                        commanders_ms = p.CommandersMs,
                        spell_catalog_ms = p.SpellCatalogMs,
                        initiative_ms = p.InitiativeMs,
                        result_ms = p.ResultMs,
                        final_serialize_ms = p.FinalSerializeMs,
                        final_hash_ms = p.FinalHashMs,
                        assemble_observation_ms = p.AssembleObservationMs
                    }).ToArray()
                }).ToArray()
            };
        }

        private object ObserveRaw()
        {
            return ObserveRaw(RequireBattle());
        }

        private object SpellCatalog()
        {
            return SpellCatalog(RequireBattle());
        }

        private object SpellCatalog(BattleFacadeHandle battle)
        {
            var catalog = battle.SpellCatalogSnapshot();
            return new
            {
                schema = "soc-spell-catalog/1",
                catalog_id = catalog.CatalogId,
                complete = catalog.Complete,
                spells = catalog.Entries
            };
        }

        private object TroopAbilityCatalog()
        {
            return TroopAbilityCatalog(RequireBattle());
        }

        private object TroopAbilityCatalog(BattleFacadeHandle battle)
        {
            var catalog = battle.TroopAbilityCatalogSnapshot();
            return new
            {
                schema = "soc-troop-ability-catalog/1",
                catalog_id = catalog.CatalogId,
                complete = catalog.Complete,
                abilities = catalog.Entries
            };
        }

        private object ObserveRaw(BattleFacadeHandle battle)
        {
            var battleIdentifier = battle.BattleIdentifier;
            var instanceRandomSeed = battle.InstanceRandomSeed;
            var isActive = battle.IsBattleActive;
            var isFinalized = battle.IsBattleFinalized;
            var isQuickBattle = battle.IsQuickBattle;
            var serialized = battle.Serialize();
            JToken state;
            try
            {
                state = JToken.Parse(serialized);
            }
            catch
            {
                state = new JValue(serialized);
            }

            return new
            {
                schema = RawObservationSchema,
                battle_identifier = battleIdentifier,
                instance_random_seed = instanceRandomSeed,
                is_active = isActive,
                is_finalized = isFinalized,
                is_quick_battle = isQuickBattle,
                state_hash = Sha256(serialized),
                state
            };
        }

        private object ActionSet(JObject parameters)
        {
            return WithPreservedUnityRandom(() =>
                BoundActionSet(RequireBattle(), parameters, null));
        }

        private object SpellTargetOptions(JObject parameters)
        {
            return WithPreservedUnityRandom(() =>
                LeaseSpellTargetOptions(RequireBattle(), parameters, null));
        }

        private static object StaleSpellTargetOptions(
            BattleFacadeHandle battle,
            int spellId,
            List<Vector2Int> selectedTargets,
            string reason,
            int? currentTroopId,
            int? currentTeamId)
        {
            if (!SafeSpellStaleReasons.Contains(reason))
                throw new ArgumentOutOfRangeException(
                    nameof(reason), "Unregistered spell stale-reason code.");
            string troopRef = null;
            string teamRef = null;
            string commanderRef = null;
            if (currentTroopId.HasValue && currentTeamId.HasValue)
            {
                troopRef = battle.OpaqueTroopReferenceForInternalId(currentTroopId.Value);
                teamRef = battle.OpaqueTeamReferenceForInternalId(currentTeamId.Value);
                commanderRef = battle.CurrentCommanderReferenceForTeam(currentTeamId.Value);
                if (commanderRef == null)
                {
                    troopRef = null;
                    teamRef = null;
                }
            }
            return new
            {
                schema = SpellTargetWireSchema,
                actor = new
                {
                    troop_ref = troopRef,
                    team_ref = teamRef,
                    commander_ref = commanderRef
                },
                spell_id = spellId,
                stale = true,
                stale_reason = reason,
                complete = false,
                can_cast = false,
                options_complete = false,
                selected_targets = selectedTargets.Select(Point).ToList(),
                options = Array.Empty<object>()
            };
        }

        private ActionEnumeration EnumerateLegalActions(BattleFacadeHandle battle)
        {
            var result = new ActionEnumeration();
            if (!battle.IsBattleActive || battle.IsBattleFinalized)
                return result;
            if (!battle.TryGetCurrentTroop(out var troopId, out var teamId))
            {
                result.IncompleteReasons.Add("active_actor_unavailable");
                return result;
            }
            var troopRef = battle.OpaqueTroopReferenceForInternalId(troopId);
            var teamRef = battle.OpaqueTeamReferenceForInternalId(teamId);

            var size = battle.Size;
            for (var y = 0; y < size.y; y++)
            {
                for (var x = 0; x < size.x; x++)
                {
                    var point = new Vector2Int(x, y);
                    if (battle.CanMove(troopId, point))
                    {
                        result.Actions.Add(new
                        {
                            type = "move",
                            troop_ref = troopRef,
                            team_ref = teamRef,
                            to = Point(point)
                        });
                    }

                    // CommonBattleCommandsFacade.CanAttack/Attack handles both troops
                    // and attackable battle map entities at this position.
                    if (battle.CanAttack(troopId, point))
                    {
                        result.Actions.Add(new
                        {
                            type = "attack",
                            troop_ref = troopRef,
                            team_ref = teamRef,
                            target = Point(point)
                        });
                    }
                }
            }

            if (battle.CanWait())
            {
                result.Actions.Add(new
                {
                    type = "wait",
                    troop_ref = troopRef,
                    team_ref = teamRef
                });
            }

            if (battle.CanEndTurn())
            {
                result.Actions.Add(new
                {
                    type = "end_turn",
                    troop_ref = troopRef,
                    team_ref = teamRef
                });
            }

            battle.AppendTroopAbilityActions(
                result, troopId, troopRef, teamId, teamRef);
            battle.AppendSpellActions(result, teamId, teamRef);
            return result;
        }

        private sealed class ActionEnumeration
        {
            public readonly List<object> Actions = new List<object>();
            public readonly List<object> SpellActions = new List<object>();
            public readonly List<string> IncompleteReasons = new List<string>();
            public int SpellDefinitionsSeen;
            public int SpellValidationCalls;
            public int SpellTargetCandidateChecks;
            public int AbilityValidationCalls;
        }

        private object Step(JObject parameters)
        {
            return StepWithDecisionLease(
                RequireBattle(), parameters, null, null);
        }

        private object Step(BattleFacadeHandle battle, JObject parameters)
        {
            return Step(battle, parameters, null);
        }

        private object Step(
            BattleFacadeHandle battle,
            JObject parameters,
            Action afterAction,
            Action<ObservationCapture> onObservationCaptured = null,
            SimulationStepTiming timing = null)
        {
            var coreWatch = timing == null ? null : System.Diagnostics.Stopwatch.StartNew();
            var stageWatch = timing == null ? null : System.Diagnostics.Stopwatch.StartNew();
            var action = parameters?["action"] as JObject
                ?? throw new ArgumentException("battle.step requires an object action");
            var actionType = action["type"]?.Value<string>();
            if (string.IsNullOrWhiteSpace(actionType))
                throw new ArgumentException("battle.step action requires type");
            RequireClosedPolicyAction(action);

            var terminalAtEntry = !battle.IsBattleActive || battle.IsBattleFinalized ||
                                  battle.BattleResultSnapshot().Terminal;
            if (terminalAtEntry)
            {
                return RejectStaleStep(
                    battle,
                    "battle_terminal",
                    perspectiveTeamId: null,
                    onObservationCaptured,
                    timing,
                    coreWatch,
                    stageWatch);
            }

            if (!battle.TryGetCurrentTroop(out var currentTroopId, out var actingTeamId))
                throw new InvalidOperationException(
                    "Battle is active but its current troop could not be resolved; action surface is incomplete.");
            if (timing != null)
            {
                stageWatch.Stop();
                timing.ResolveActorMs = stageWatch.Elapsed.TotalMilliseconds;
                stageWatch.Restart();
            }

            var beforeSerialized = battle.Serialize();
            if (timing != null)
            {
                stageWatch.Stop();
                timing.BeforeSerializeMs = stageWatch.Elapsed.TotalMilliseconds;
                stageWatch.Restart();
            }
            var beforeHash = Sha256(beforeSerialized);
            if (timing != null)
            {
                stageWatch.Stop();
                timing.BeforeHashMs = stageWatch.Elapsed.TotalMilliseconds;
                stageWatch.Restart();
            }
            var expected = parameters?["expected"] as JObject;
            var expectedHash = expected?["state_hash"]?.Value<string>();
            var staleReason = !string.IsNullOrWhiteSpace(expectedHash) &&
                              !string.Equals(
                                  expectedHash, beforeHash, StringComparison.Ordinal)
                ? "decision_point_stale"
                : null;
            if (timing != null)
            {
                stageWatch.Stop();
                timing.ExpectedValidationMs = stageWatch.Elapsed.TotalMilliseconds;
                stageWatch.Restart();
            }
            if (staleReason != null)
            {
                return RejectStaleStep(
                    battle,
                    staleReason,
                    actingTeamId,
                    onObservationCaptured,
                    timing,
                    coreWatch,
                    stageWatch);
            }

            var requestedTeamRef = ReadRequiredOpaqueReference(
                action["team_ref"], "action.team_ref");
            var requestedTeamId = ResolveRequiredOpaqueReference(
                requestedTeamRef,
                battle.ResolveOpaqueTeamReference,
                "action.team_ref");
            var requestedTroopId = currentTroopId;
            if (string.Equals(actionType, "cast_spell", StringComparison.Ordinal))
            {
                var requestedCommanderRef = ReadRequiredOpaqueReference(
                    action["commander_ref"], "action.commander_ref");
                var requestedCommanderId = ResolveRequiredOpaqueReference(
                    requestedCommanderRef,
                    battle.ResolveOpaqueCommanderReference,
                    "action.commander_ref");
                var currentCommanderRef =
                    battle.CurrentCommanderReferenceForTeam(actingTeamId);
                var currentCommanderId = currentCommanderRef == null
                    ? (int?)null
                    : battle.ResolveOpaqueCommanderReference(currentCommanderRef);
                if (requestedTeamId != actingTeamId ||
                    !currentCommanderId.HasValue ||
                    requestedCommanderId != currentCommanderId.Value)
                    return RejectStaleStep(
                        battle, "decision_point_stale", actingTeamId,
                        onObservationCaptured, timing, coreWatch, stageWatch);
            }
            else
            {
                var requestedTroopRef = ReadRequiredOpaqueReference(
                    action["troop_ref"], "action.troop_ref");
                requestedTroopId = ResolveRequiredOpaqueReference(
                    requestedTroopRef,
                    battle.ResolveOpaqueTroopReference,
                    "action.troop_ref");
                if (requestedTeamId != actingTeamId ||
                    requestedTroopId != currentTroopId)
                    return RejectStaleStep(
                        battle, "decision_point_stale", actingTeamId,
                        onObservationCaptured, timing, coreWatch, stageWatch);
            }

            if (string.Equals(actionType, "use_troop_ability", StringComparison.Ordinal))
            {
                var currentAbilityId = battle.GetCurrentTroopAbilityId(currentTroopId);
                var requestedAbilityId = ReadOptionalInt(action["ability_id"], "action.ability_id");
                if (!currentAbilityId.HasValue)
                {
                    return RejectStaleStep(
                        battle, "decision_point_stale", actingTeamId,
                        onObservationCaptured, timing, coreWatch, stageWatch);
                }
                if (requestedAbilityId.HasValue && requestedAbilityId.Value != currentAbilityId.Value)
                {
                    return RejectStaleStep(
                        battle, "decision_point_stale", actingTeamId,
                        onObservationCaptured, timing, coreWatch, stageWatch);
                }
            }

            switch (actionType)
            {
                case "move":
                {
                    var destination = ReadPoint(action["to"], "to");
                    if (timing != null) stageWatch.Restart();
                    var legal = battle.CanMove(currentTroopId, destination);
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.LegalityMs += stageWatch.Elapsed.TotalMilliseconds;
                        stageWatch.Restart();
                    }
                    if (!legal)
                        throw new InvalidOperationException("Move is not legal in the current battle state.");
                    battle.Move(currentTroopId, destination);
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.ExecuteActionMs += stageWatch.Elapsed.TotalMilliseconds;
                    }
                    break;
                }
                case "attack":
                {
                    var target = ReadPoint(action["target"], "target");
                    if (timing != null) stageWatch.Restart();
                    var legal = battle.CanAttack(currentTroopId, target);
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.LegalityMs += stageWatch.Elapsed.TotalMilliseconds;
                        stageWatch.Restart();
                    }
                    if (!legal)
                        throw new InvalidOperationException("Attack is not legal in the current battle state.");
                    battle.Attack(currentTroopId, target);
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.ExecuteActionMs += stageWatch.Elapsed.TotalMilliseconds;
                    }
                    break;
                }
                case "wait":
                {
                    if (timing != null) stageWatch.Restart();
                    var legal = battle.CanWait();
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.LegalityMs += stageWatch.Elapsed.TotalMilliseconds;
                        stageWatch.Restart();
                    }
                    if (!legal)
                        throw new InvalidOperationException("Wait is not legal in the current battle state.");
                    battle.Wait();
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.ExecuteActionMs += stageWatch.Elapsed.TotalMilliseconds;
                    }
                    break;
                }
                case "end_turn":
                {
                    if (timing != null) stageWatch.Restart();
                    var legal = battle.CanEndTurn();
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.LegalityMs += stageWatch.Elapsed.TotalMilliseconds;
                        stageWatch.Restart();
                    }
                    if (!legal)
                        throw new InvalidOperationException("End turn is not legal in the current battle state.");
                    battle.EndTurn();
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.ExecuteActionMs += stageWatch.Elapsed.TotalMilliseconds;
                    }
                    break;
                }
                case "use_troop_ability":
                {
                    Vector2Int? target = null;
                    if (action["target"] != null && action["target"].Type != JTokenType.Null)
                        target = ReadPoint(action["target"], "target");
                    if (timing != null) stageWatch.Restart();
                    var legal = battle.CanUseTroopAbility(currentTroopId, target);
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.LegalityMs += stageWatch.Elapsed.TotalMilliseconds;
                        stageWatch.Restart();
                    }
                    if (!legal)
                        throw new InvalidOperationException("Troop ability is not legal in the current battle state.");
                    battle.UseTroopAbility(currentTroopId, target);
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.ExecuteActionMs += stageWatch.Elapsed.TotalMilliseconds;
                    }
                    break;
                }
                case "cast_spell":
                {
                    var spellId = ReadOptionalInt(action["spell_id"], "action.spell_id")
                        ?? throw new ArgumentException("cast_spell requires spell_id");
                    var targets = ReadPoints(action["targets"], "targets");
                    if (timing != null) stageWatch.Restart();
                    var legal = battle.CanCastSpell(actingTeamId, spellId, targets);
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.LegalityMs += stageWatch.Elapsed.TotalMilliseconds;
                        stageWatch.Restart();
                    }
                    if (!legal)
                        throw new InvalidOperationException("Spell is not legal in the current battle state.");
                    battle.CastSpell(actingTeamId, spellId, targets);
                    if (timing != null)
                    {
                        stageWatch.Stop();
                        timing.ExecuteActionMs += stageWatch.Elapsed.TotalMilliseconds;
                    }
                    break;
                }
                default:
                    throw new NotSupportedException("Unsupported v0.4.2 battle action type: " + actionType);
            }

            if (timing != null) stageWatch.Restart();
            afterAction?.Invoke();
            if (timing != null && timing.SettleMs <= 0.0)
            {
                stageWatch.Stop();
                timing.SettleMs = stageWatch.Elapsed.TotalMilliseconds;
            }

            if (timing != null) stageWatch.Restart();
            var capture = CaptureObservation(battle);
            if (timing != null)
            {
                stageWatch.Stop();
                timing.ObservationMs = stageWatch.Elapsed.TotalMilliseconds;
                stageWatch.Restart();
            }
            var lifecycleTerminated = !battle.IsBattleActive || battle.IsBattleFinalized;
            if (lifecycleTerminated && !capture.Terminal)
                throw new InvalidOperationException(
                    "Battle lifecycle ended without a conclusive authoritative battle result.");
            var terminated = capture.Terminal;
            var reward = capture.RewardForTeam(actingTeamId);
            if (timing != null)
            {
                stageWatch.Stop();
                timing.TerminalRewardMs = stageWatch.Elapsed.TotalMilliseconds;
                coreWatch.Stop();
                timing.CoreTotalMs = coreWatch.Elapsed.TotalMilliseconds;
            }
            onObservationCaptured?.Invoke(capture);

            return new
            {
                observation = capture.Observation,
                reward,
                terminated,
                truncated = false,
                info = new
                {
                    accepted = true,
                    stale_action = false,
                    stale_reason = (string)null,
                    reward_perspective_team_ref =
                        battle.OpaqueTeamReferenceForInternalId(actingTeamId),
                    reward_perspective_role =
                        battle.TeamRoleForInternalId(actingTeamId),
                    action_surface = ActionWireSchema,
                    action_legality_authority = "soc-validator",
                    state_hash_before = beforeHash,
                    state_hash_after = capture.StateHash,
                    observation_materialization_passes = capture.MaterializationPasses,
                    observation_state_changed_during_materialization = capture.StateChangedDuringMaterialization,
                    observation_materialization_state_hashes = capture.StateHashes
                }
            };
        }

        private object RejectStaleStep(
            BattleFacadeHandle battle,
            string reason,
            int? perspectiveTeamId,
            Action<ObservationCapture> onObservationCaptured,
            SimulationStepTiming timing,
            System.Diagnostics.Stopwatch coreWatch,
            System.Diagnostics.Stopwatch stageWatch)
        {
            if (!SafeStepStaleReasons.Contains(reason))
                throw new ArgumentOutOfRangeException(
                    nameof(reason), "Unregistered battle-step stale-reason code.");
            var capture = CaptureObservation(battle);
            if (string.Equals(reason, "battle_terminal", StringComparison.Ordinal) &&
                !capture.Terminal)
                throw new InvalidOperationException(
                    "Battle lifecycle ended without a conclusive authoritative battle result.");
            if (timing != null)
            {
                stageWatch.Stop();
                timing.ObservationMs += stageWatch.Elapsed.TotalMilliseconds;
                coreWatch.Stop();
                timing.CoreTotalMs = coreWatch.Elapsed.TotalMilliseconds;
            }
            onObservationCaptured?.Invoke(capture);
            var resolvedPerspectiveTeamId = perspectiveTeamId ??
                (battle.TryGetCurrentTroop(out _, out var currentTeamId)
                    ? currentTeamId
                    : battle.AttackingTeamId);
            return new
            {
                observation = capture.Observation,
                reward = 0.0,
                terminated = capture.Terminal,
                truncated = false,
                info = new
                {
                    accepted = false,
                    stale_action = true,
                    stale_reason = reason,
                    reward_perspective_team_ref =
                        battle.OpaqueTeamReferenceForInternalId(
                            resolvedPerspectiveTeamId),
                    reward_perspective_role =
                        battle.TeamRoleForInternalId(resolvedPerspectiveTeamId),
                    state_hash = capture.StateHash,
                    observation_materialization_passes = capture.MaterializationPasses,
                    observation_state_changed_during_materialization = capture.StateChangedDuringMaterialization,
                    observation_materialization_state_hashes = capture.StateHashes
                }
            };
        }

        private static object Point(Vector2Int point)
        {
            return new { x = point.x, y = point.y };
        }

        private static Vector2Int ReadPoint(JToken token, string name)
        {
            if (!(token is JObject obj))
                throw new ArgumentException($"battle.step action.{name} must be an object with x/y");
            var x = ReadOptionalInt(obj["x"], name + ".x");
            var y = ReadOptionalInt(obj["y"], name + ".y");
            if (!x.HasValue || !y.HasValue)
                throw new ArgumentException($"battle.step action.{name} requires integer x/y");
            return new Vector2Int(x.Value, y.Value);
        }

        private static int? ReadOptionalInt(JToken token, string name)
        {
            if (token == null || token.Type == JTokenType.Null) return null;
            if (token.Type != JTokenType.Integer)
                throw new ArgumentException(name + " must be an integer and must not be boolean or coercible text");
            var value = token.Value<long>();
            if (value < int.MinValue || value > int.MaxValue)
                throw new ArgumentOutOfRangeException(name, value, name + " is outside Int32 range");
            return (int)value;
        }

        private static string ReadRequiredOpaqueReference(JToken token, string name)
        {
            if (token == null || token.Type != JTokenType.String ||
                string.IsNullOrWhiteSpace(token.Value<string>()))
                throw new ArgumentException(name + " must be a non-empty opaque reference");
            var reference = token.Value<string>();
            if (!string.Equals(reference, reference.Trim(), StringComparison.Ordinal))
                throw new ArgumentException(name + " must be a canonical opaque reference");
            return reference;
        }

        private static int ResolveRequiredOpaqueReference(
            string reference,
            Func<string, int> resolver,
            string name)
        {
            if (resolver == null) throw new ArgumentNullException(nameof(resolver));
            try
            {
                return resolver(reference);
            }
            catch
            {
                // Foreign-lineage, retired, wrong-kind and malformed refs are
                // deliberately indistinguishable at the public controller boundary.
                throw new ArgumentException(
                    name + " is invalid or unavailable for this battle");
            }
        }

        private static double? ReadOptionalFiniteDouble(JToken token, string name)
        {
            if (token == null || token.Type == JTokenType.Null) return null;
            if (token.Type != JTokenType.Integer && token.Type != JTokenType.Float)
                throw new ArgumentException(name + " must be numeric and must not be boolean or coercible text");
            var value = token.Value<double>();
            if (double.IsNaN(value) || double.IsInfinity(value))
                throw new ArgumentOutOfRangeException(name, value, name + " must be finite");
            return value;
        }

        private static List<Vector2Int> ReadPoints(JToken token, string name)
        {
            if (!(token is JArray array))
                throw new ArgumentException($"battle.step action.{name} must be an array of x/y objects");
            var result = new List<Vector2Int>(array.Count);
            for (var i = 0; i < array.Count; i++)
                result.Add(ReadPoint(array[i], name + "[" + i + "]"));
            return result;
        }

        private object SaveState(JObject parameters)
        {
            RequireOnlyFields(
                parameters,
                "battle.save_state",
                "include_payload",
                "requested_snapshot_id");
            var includePayload = RequireBooleanField(
                parameters, "include_payload", "battle.save_state");
            var battle = RequireBattle();
            var snapshotId = ReserveRequestedSnapshotId(
                LiveSnapshotOwnerKey(battle), parameters, "battle.save_state");
            var snapshot = CaptureAttachedSnapshot(
                battle,
                ResourceHandleDomain.LegacySnapshot,
                LiveSnapshotOwnerKey(battle));
            var published = false;
            try
            {
                _snapshots.Add(snapshotId, snapshot);
                published = true;
                return new
                {
                    snapshot_id = snapshotId,
                    state_hash = snapshot.StateHash,
                    payload = includePayload
                        ? ParseJsonOrString(snapshot.Serialized)
                        : null,
                    battle_identifier = battle.BattleIdentifier,
                    instance_random_seed = battle.InstanceRandomSeed
                };
            }
            finally
            {
                if (!published) snapshot.Dispose();
            }
        }

        private object LoadState(JObject parameters)
        {
            var snapshotId = RequireSnapshotId(parameters, "battle.load_state");
            var battle = RequireBattle();
            var snapshot = RequireOwnedLiveLegacySnapshot(
                battle, snapshotId, "battle.load_state");
            using (var entry = CaptureAttachedSnapshot(
                battle,
                ResourceHandleDomain.InternalCheckpoint,
                LiveSnapshotOwnerKey(battle)))
            {
                var client = TryGetClientBattleFacade(battle.BattleIdentifier);
                try
                {
                    RestoreAttachedSnapshotCore(battle, snapshot);
                    MirrorAttachedServerStateToClient(battle, client);
                    var observation = ObserveInternal(battle);
                    UnityEngine.Random.state = snapshot.UnityRandomState;
                    using (var proof = CaptureAttachedSnapshot(
                               battle,
                               ResourceHandleDomain.InternalCheckpoint,
                               LiveSnapshotOwnerKey(battle)))
                    {
                        RequireExactEngineStateEquality(
                            snapshot,
                            proof,
                            "Attached load materialization changed the restored complete state.");
                    }
                    return observation;
                }
                catch (Exception loadError)
                {
                    try
                    {
                        RestoreAttachedSnapshotCore(battle, entry);
                        MirrorAttachedServerStateToClient(battle, client);
                        UnityEngine.Random.state = entry.UnityRandomState;
                    }
                    catch (Exception rollbackError)
                    {
                        throw new AggregateException(
                            "Attached load failed and its complete rollback also failed.",
                            loadError,
                            rollbackError);
                    }
                    ExceptionDispatchInfo.Capture(loadError).Throw();
                    throw new InvalidOperationException(
                        "Unreachable attached load error path.");
                }
            }
        }

        private object BranchStep(JObject parameters)
        {
            var snapshotId = RequireSnapshotId(parameters, "battle.branch_step");
            var action = parameters?["action"] as JObject
                ?? throw new ArgumentException("battle.branch_step requires an object action");
            var expected = parameters?["expected"] as JObject ?? new JObject();
            var includeDebugState = parameters?["include_debug_state"]?.Value<bool>() ?? false;

            var battle = RequireBattle();
            var snapshot = RequireOwnedLiveLegacySnapshot(
                battle, snapshotId, "battle.branch_step");
            expected["state_hash"] = snapshot.StateHash;
            using (var liveEntry = CaptureAttachedSnapshot(
                battle,
                ResourceHandleDomain.InternalCheckpoint,
                LiveSnapshotOwnerKey(battle)))
            {

            // Never rewind over a battle that advanced since the snapshot was taken.
            // Serializer equality alone is insufficient: nonserialized Bacteria state
            // is part of the authoritative branch base as well.
            if (!string.Equals(
                    liveEntry.Serialized, snapshot.Serialized, StringComparison.Ordinal) ||
                !string.Equals(
                    liveEntry.StateHash, snapshot.StateHash, StringComparison.Ordinal) ||
                !BacteriaRuntimeSnapshotsEqual(
                    liveEntry.SimulationBacteriaRuntime,
                    snapshot.SimulationBacteriaRuntime) ||
                !string.Equals(
                    liveEntry.EngineStateHash,
                    snapshot.EngineStateHash,
                    StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Attached branch base is stale in complete authoritative state.");
            }

            var client = TryGetClientBattleFacade(battle.BattleIdentifier);
            DelegateSuppression presentation = null;
            object stepResult = null;
            JToken debugState = null;
            object debugRuntime = null;
            var baseRestored = false;
            var rngStateRestored = false;
            var presentationSuppressed = client == null;

            try
            {
                if (client != null)
                {
                    presentation = client.SuppressCommandEvents();
                    if (presentation.Count == 0)
                        throw new InvalidOperationException(
                            "Refusing attached branch: no client command presentation delegates could be suppressed.");
                    presentationSuppressed = true;
                }

                // Atomic exact restore -> act. The target includes the nonserialized
                // bacteria/modifier graph; a rebuild from JSON is not equivalent.
                RestoreAttachedSnapshotCore(battle, snapshot);
                MirrorAttachedServerStateToClient(battle, client);
                UnityEngine.Random.state = snapshot.UnityRandomState;
                stepResult = Step(battle, new JObject
                {
                    ["action"] = action.DeepClone(),
                    ["expected"] = expected.DeepClone()
                });

                if (includeDebugState)
                {
                    var successorSerialized = battle.Serialize();
                    debugState = ParseJsonOrString(successorSerialized);
                    debugRuntime = new
                    {
                        successor_state_hash = Sha256(successorSerialized),
                        bacteria_modifier_sets = battle.GetBacteriaModifierSnapshot().Count,
                        bacteria_change_set_dirty = battle.IsBacteriaChangeSetDirty()
                    };
                }
            }
            finally
            {
                try
                {
                    // Restore the exact RPC-entry state, including nonserialized runtime
                    // and the process RNG cursor, while presentation remains suppressed.
                    RestoreAttachedSnapshotCore(battle, liveEntry);
                    MirrorAttachedServerStateToClient(battle, client);
                    UnityEngine.Random.state = liveEntry.UnityRandomState;
                    using (var restored = CaptureAttachedSnapshot(
                               battle,
                               ResourceHandleDomain.InternalCheckpoint,
                               LiveSnapshotOwnerKey(battle)))
                    {
                        RequireExactEngineStateEquality(
                            liveEntry,
                            restored,
                            "Attached branch failed to restore its complete RPC-entry state.");
                    }
                    baseRestored = true;
                }
                finally
                {
                    // A diagnostic/search branch must not perturb the live game's global
                    // RNG stream. Return exactly to the state observed on RPC entry.
                    UnityEngine.Random.state = liveEntry.UnityRandomState;
                    rngStateRestored = true;
                    presentation?.Dispose();
                }
            }

            if (!baseRestored)
                throw new InvalidOperationException("Atomic branch failed to restore its authoritative base state.");

            return new
            {
                step = stepResult,
                base_restored = baseRestored,
                rng_state_restored = rngStateRestored,
                presentation_suppressed = presentationSuppressed,
                snapshot_id = snapshotId,
                base_state_hash = snapshot.StateHash,
                debug_state = includeDebugState ? debugState : null,
                debug_runtime = includeDebugState ? debugRuntime : null
            };
            }
        }

        private object ReleaseState(JObject parameters)
        {
            RequireOnlyFields(parameters, "battle.release_state", "snapshot_id");
            var snapshotId = RequireSnapshotId(parameters, "battle.release_state");
            var battle = RequireBattle();
            if (!_snapshots.TryGetValue(snapshotId, out var snapshot))
            {
                var alreadyAbsent = IsRequestedSnapshotTombstone(
                    snapshotId,
                    LiveSnapshotOwnerKey(battle));
                return new
                {
                    snapshot_id = snapshotId,
                    released = false,
                    reason = alreadyAbsent ? "already_absent" : "not_found"
                };
            }
            RequireOwnedLiveLegacySnapshot(
                battle, snapshotId, "battle.release_state", snapshot);
            var released = _snapshots.Remove(snapshotId);
            if (released)
            {
                Exception tombstoneError = null;
                Exception disposeError = null;
                try
                {
                    try
                    {
                        _sdkSnapshotTombstones.Touch(
                            snapshotId,
                            LiveSnapshotOwnerKey(battle),
                            ResourceHandleDomain.LegacySnapshot);
                    }
                    catch (Exception ex) { tombstoneError = ex; }
                }
                finally
                {
                    try { snapshot.Dispose(); }
                    catch (Exception ex) { disposeError = ex; }
                }
                ThrowSnapshotReleaseErrors(
                    tombstoneError,
                    disposeError,
                    "Attached snapshot release completed with cleanup errors.");
            }
            return new
            {
                snapshot_id = snapshotId,
                released
            };
        }

        private static void ThrowSnapshotReleaseErrors(
            Exception tombstoneError,
            Exception disposeError,
            string message)
        {
            if (tombstoneError != null && disposeError != null)
                throw new AggregateException(message, tombstoneError, disposeError);
            var error = tombstoneError ?? disposeError;
            if (error == null) return;
            ExceptionDispatchInfo.Capture(error).Throw();
            throw new InvalidOperationException(
                "Unreachable snapshot release cleanup error path.");
        }

        private BattleFacadeHandle RequireBattle()
        {
            if (!TryGetBattle(out var battle, out var error))
                throw new InvalidOperationException(error ?? "No live Songs of Conquest battle is available.");
            return battle;
        }

        private bool TryGetBattle(out BattleFacadeHandle battle, out string error)
        {
            return TryGetBattle(out battle, out error, out _);
        }

        private bool TryGetBattle(
            out BattleFacadeHandle battle,
            out string error,
            out bool absenceProven)
        {
            battle = null;
            error = null;
            absenceProven = false;
            try
            {
                ResolveGameAndBattleManagers();
                if (_serverBattleManager == null)
                {
                    // Resolution completed, but the current server Context has no
                    // IBattleManager binding.  This is a positively observed absence,
                    // not a reflection exception.
                    absenceProven = true;
                    error = "Could not resolve the server IBattleManager from IGame.server.Context.";
                    _lastBindingError = error;
                    return false;
                }

                // This mirrors Songs of Conquest's own BattleStateDebugger:
                // _game.server.Context.GetInstance<IBattleManager>()
                //     .GetLocalContainer().BattleFacade
                //
                // Battle scenes replace their SceneContext / battle manager. A cached
                // manager from the previous battle remains a perfectly valid managed
                // object but permanently has no local container. Detect that stale
                // binding and re-resolve from the currently loaded SceneContext once.
                var localContainer = TryGetLocalContainer(_serverBattleManager);
                if (localContainer == null)
                {
                    InvalidateBindings();
                    ResolveGameAndBattleManagers();
                    localContainer = TryGetLocalContainer(_serverBattleManager);
                }

                if (localContainer == null)
                {
                    // Both the cached and freshly resolved current manager positively
                    // reported no local container.
                    absenceProven = true;
                    error = "SoC battle managers were rebound to the current scene, but no local BattleContainer exists yet. " +
                            "If a battle is visibly open, wait a moment and retry.";
                    _lastBindingError = error;
                    return false;
                }

                var serverFacade = GetMember(localContainer, "BattleFacade");
                if (serverFacade == null)
                {
                    error = "Local server BattleContainer exists, but BattleFacade is null.";
                    _lastBindingError = error;
                    return false;
                }

                var battleIdentifier = Convert.ToString(GetMember(serverFacade, "BattleIdentifier"));
                if (_cachedLiveBattle == null ||
                    !ReferenceEquals(_cachedLiveServerFacade, serverFacade) ||
                    !ReferenceEquals(_cachedLiveBattleManager, _serverBattleManager) ||
                    !string.Equals(
                        _cachedLiveBattleIdentifier, battleIdentifier, StringComparison.Ordinal))
                {
                    var opaqueIdentityAuthority =
                        GetOrCreateLiveOpaqueIdentityAuthority(
                            _serverBattleManager,
                            localContainer,
                            battleIdentifier);
                    _cachedLiveServerFacade = serverFacade;
                    _cachedLiveBattleManager = _serverBattleManager;
                    _cachedLiveBattleIdentifier = battleIdentifier;
                    _cachedLiveBattle = new BattleFacadeHandle(
                        serverFacade,
                        _serverBattleManager,
                        opaqueIdentityAuthority: opaqueIdentityAuthority);
                }
                battle = _cachedLiveBattle;
                _lastBindingError = null;
                return true;
            }
            catch (Exception ex)
            {
                error = "SoC reflection binding failed: " + Unwrap(ex).Message;
                _lastBindingError = error;
                InvalidateBindings();
                return false;
            }
        }

        private static object TryGetLocalContainer(object battleManager)
        {
            if (battleManager == null) return null;
            try
            {
                return Invoke(battleManager, "GetLocalContainer");
            }
            catch
            {
                // The manager legitimately has no local container outside battle,
                // and stale managers from a previous battle can behave the same way.
                return null;
            }
        }

        private void InvalidateBindings()
        {
            _game = null;
            _serverBattleManager = null;
            _clientBattleManager = null;
            _cachedLiveServerFacade = null;
            _cachedLiveBattleManager = null;
            _cachedLiveBattleIdentifier = null;
            _cachedLiveBattle = null;
        }

        private void ResolveGameAndBattleManagers()
        {
            if (_serverBattleManager != null) return;

            _battleManagerType = FindLoadedType(BattleManagerTypeName)
                ?? throw new TypeLoadException("Loaded game type not found: " + BattleManagerTypeName);
            var gameType = FindLoadedType(GameTypeName)
                ?? throw new TypeLoadException("Loaded game type not found: " + GameTypeName);
            var sceneContextType = FindLoadedType(SceneContextTypeName)
                ?? throw new TypeLoadException("Loaded Zenject type not found: " + SceneContextTypeName);
            var projectContextType = FindLoadedType(ProjectContextTypeName);

            // Songs of Conquest resolves IGame from the active scene DiContainer.
            // HotseatAdventureAutoplayer literally does `_sceneContainer.Resolve<IGame>()`,
            // and battle scene setup binds the existing IGame into that scene container.
            // ProjectContext is one scope too high and normally cannot resolve IGame.
            var attempts = new List<string>();
            _game = ResolveGameFromSceneContexts(sceneContextType, gameType, attempts);

            // Keep ProjectContext only as a defensive fallback for future game builds.
            if (_game == null && projectContextType != null)
            {
                try
                {
                    var instance = GetStaticMember(projectContextType, "Instance");
                    var container = instance == null ? null : GetMember(instance, "Container");
                    if (container != null)
                        _game = TryResolveFromZenject(container, gameType, "ProjectContext", attempts);
                }
                catch (Exception ex)
                {
                    attempts.Add("ProjectContext: " + Unwrap(ex).Message);
                }
            }

            if (_game == null)
            {
                var detail = attempts.Count == 0
                    ? "No loaded Zenject SceneContext objects were found."
                    : string.Join(" | ", attempts);
                throw new InvalidOperationException(
                    "Could not resolve Lavapotion.Networking.IGame from any active SceneContext. Attempts: " + detail);
            }

            var server = GetMember(_game, "server");
            var client = GetMember(_game, "client");
            var serverContext = GetMember(server, "Context");
            var clientContext = GetMember(client, "Context");
            _serverBattleManager = GetContextInstance(serverContext, _battleManagerType);
            _clientBattleManager = GetContextInstance(clientContext, _battleManagerType);
        }

        private BattleFacadeHandle TryGetClientBattleFacade(string battleIdentifier)
        {
            try
            {
                ResolveGameAndBattleManagers();
                if (_clientBattleManager == null) return null;
                object container = null;
                try { container = Invoke(_clientBattleManager, "GetLocalContainer"); } catch { }
                if (container != null)
                {
                    var facade = GetMember(container, "BattleFacade");
                    if (facade != null) return new BattleFacadeHandle(facade, _clientBattleManager);
                }
                var byId = Invoke(_clientBattleManager, "GetClientFacade", battleIdentifier);
                return byId == null ? null : new BattleFacadeHandle(byId, _clientBattleManager);
            }
            catch
            {
                return null;
            }
        }


        private static object ResolveGameFromSceneContexts(Type sceneContextType, Type gameType, List<string> attempts)
        {
            UnityEngine.Object[] contexts;
            try
            {
                contexts = Resources.FindObjectsOfTypeAll(sceneContextType);
            }
            catch (Exception ex)
            {
                attempts.Add("SceneContext discovery: " + Unwrap(ex).Message);
                return null;
            }

            // Prefer active/enabled scene contexts, but try every loaded context.
            var ordered = contexts
                .Where(x => x != null)
                .OrderByDescending(x =>
                {
                    try
                    {
                        var behaviour = x as Behaviour;
                        return behaviour != null && behaviour.isActiveAndEnabled;
                    }
                    catch { return false; }
                })
                .ToArray();

            for (var i = 0; i < ordered.Length; i++)
            {
                var context = ordered[i];
                var label = "SceneContext[" + i + "]";
                try
                {
                    var unityObject = context as Component;
                    if (unityObject != null && unityObject.gameObject != null)
                        label += "(" + unityObject.gameObject.scene.name + ":" + unityObject.gameObject.name + ")";

                    var container = GetMember(context, "Container");
                    if (container == null)
                    {
                        attempts.Add(label + ": Container is null");
                        continue;
                    }

                    var game = TryResolveFromZenject(container, gameType, label, attempts);
                    if (game != null) return game;
                }
                catch (Exception ex)
                {
                    attempts.Add(label + ": " + Unwrap(ex).Message);
                }
            }

            return null;
        }

        private static object TryResolveFromZenject(object container, Type contractType, string label, List<string> attempts)
        {
            try
            {
                var value = ResolveFromZenject(container, contractType);
                if (value == null)
                    attempts.Add(label + ": Resolve<IGame>() returned null");
                return value;
            }
            catch (Exception ex)
            {
                attempts.Add(label + ": " + Unwrap(ex).Message);
                return null;
            }
        }

        private static object ResolveFromZenject(object container, Type contractType)
        {
            var resolve = container.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public)
                .FirstOrDefault(m =>
                {
                    if (m.Name != "Resolve" || m.IsGenericMethod) return false;
                    var p = m.GetParameters();
                    return p.Length == 1 && p[0].ParameterType == typeof(Type);
                });
            if (resolve != null)
                return resolve.Invoke(container, new object[] { contractType });

            var generic = container.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                .FirstOrDefault(m => m.Name == "Resolve" && m.IsGenericMethodDefinition && m.GetGenericArguments().Length == 1 && m.GetParameters().Length == 0);
            if (generic != null)
                return generic.MakeGenericMethod(contractType).Invoke(container, null);

            throw new MissingMethodException(container.GetType().FullName, "Resolve(Type) / Resolve<T>()");
        }

        private static object GetContextInstance(object context, Type contractType)
        {
            if (context == null) return null;

            // Lavapotion's IContext normally exposes GetInstance<T>(). Invoke the
            // generic method reflectively so the bridge stays free of game DLL refs.
            var generic = context.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                .FirstOrDefault(m => m.Name == "GetInstance" && m.IsGenericMethodDefinition && m.GetGenericArguments().Length == 1 && m.GetParameters().Length == 0);
            if (generic != null)
                return generic.MakeGenericMethod(contractType).Invoke(context, null);

            // Fallback for a possible non-generic overload.
            var typed = context.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                .FirstOrDefault(m =>
                {
                    if (m.Name != "GetInstance" || m.IsGenericMethod) return false;
                    var p = m.GetParameters();
                    return p.Length == 1 && p[0].ParameterType == typeof(Type);
                });
            if (typed != null) return typed.Invoke(context, new object[] { contractType });

            throw new MissingMethodException(context.GetType().FullName, "GetInstance<T>()");
        }

        private static T WithPreservedUnityRandom<T>(Func<T> callback)
        {
            var state = UnityEngine.Random.state;
            try
            {
                return callback();
            }
            finally
            {
                UnityEngine.Random.state = state;
            }
        }

        private static Type FindLoadedType(string fullName)
        {
            foreach (var assembly in AppDomain.CurrentDomain.GetAssemblies())
            {
                try
                {
                    var type = assembly.GetType(fullName, false, false);
                    if (type != null) return type;
                }
                catch
                {
                    // A broken optional assembly should not prevent soft binding.
                }
            }
            return null;
        }

        private static MemberInfo GetCachedReflectionMember(Type type, string name, bool isStatic)
        {
            var key = new ReflectionMemberKey(type, name, isStatic);
            lock (ReflectionMetadataCacheLock)
            {
                if (ReflectionMemberCache.TryGetValue(key, out var cached))
                    return cached;

                var flags = (isStatic ? BindingFlags.Static : BindingFlags.Instance) |
                            BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly;
                MemberInfo member = null;
                // Private fields on Zenject's generic TaskUpdater<T> base are not
                // returned by GetField on TickablesTaskUpdater/LateTickablesTaskUpdater.
                // Walk the hierarchy explicitly so lifecycle topology inspection sees
                // the real _tasks/_queuedTasks collections instead of failing creation.
                for (var current = type; current != null && member == null; current = current.BaseType)
                {
                    member = current.GetProperty(name, flags);
                    if (member == null) member = current.GetField(name, flags);
                }
                ReflectionMemberCache[key] = member;
                return member;
            }
        }

        private static MethodInfo[] GetCachedReflectionMethods(Type type, string name, int parameterCount)
        {
            var key = new ReflectionMethodKey(type, name, parameterCount);
            lock (ReflectionMetadataCacheLock)
            {
                if (ReflectionMethodCache.TryGetValue(key, out var cached))
                    return cached;

                var methods = type
                    .GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                    .Where(m => m.Name == name && m.GetParameters().Length == parameterCount)
                    .ToArray();
                ReflectionMethodCache[key] = methods;
                return methods;
            }
        }

        private static Array GetCachedEnumValues(Type enumType)
        {
            lock (ReflectionMetadataCacheLock)
            {
                if (ReflectionEnumValuesCache.TryGetValue(enumType, out var cached))
                    return cached;
                var values = Enum.GetValues(enumType);
                ReflectionEnumValuesCache[enumType] = values;
                return values;
            }
        }

        private static object GetStaticMember(Type type, string name)
        {
            var member = GetCachedReflectionMember(type, name, isStatic: true);
            if (member is PropertyInfo property) return property.GetValue(null, null);
            if (member is FieldInfo field) return field.GetValue(null);
            throw new MissingMemberException(type.FullName, name);
        }

        private static object GetMember(object target, string name)
        {
            if (target == null) throw new ArgumentNullException(nameof(target));
            var type = target.GetType();
            var member = GetCachedReflectionMember(type, name, isStatic: false);
            if (member is PropertyInfo property) return property.GetValue(target, null);
            if (member is FieldInfo field) return field.GetValue(target);
            throw new MissingMemberException(type.FullName, name);
        }

        private static void SetMember(object target, string name, object value)
        {
            if (target == null) throw new ArgumentNullException(nameof(target));
            var type = target.GetType();
            var candidateNames = string.IsNullOrEmpty(name)
                ? new[] { name }
                : new[]
                {
                    name,
                    "_" + char.ToLowerInvariant(name[0]) + name.Substring(1),
                    "<" + name + ">k__BackingField"
                };
            foreach (var candidate in candidateNames)
            {
                var member = GetCachedReflectionMember(type, candidate, isStatic: false);
                if (member is PropertyInfo property && property.CanWrite)
                {
                    property.SetValue(target, value, null);
                    return;
                }
                if (member is FieldInfo field)
                {
                    field.SetValue(target, value);
                    return;
                }
            }

            throw new MissingMemberException(type.FullName, name);
        }

        private static object Invoke(object target, string name, params object[] args)
        {
            if (target == null) throw new ArgumentNullException(nameof(target));
            args = args ?? Array.Empty<object>();
            var methods = GetCachedReflectionMethods(target.GetType(), name, args.Length);
            if (methods.Length == 0)
                throw new MissingMethodException(target.GetType().FullName, name);

            // Current binding only uses unambiguous GetLocalContainer() and
            // GetServerFacade(string). Prefer a parameter-compatible overload.
            foreach (var method in methods)
            {
                var parameters = method.GetParameters();
                var compatible = true;
                for (var i = 0; i < parameters.Length; i++)
                {
                    if (args[i] != null && !parameters[i].ParameterType.IsInstanceOfType(args[i]))
                    {
                        var nullableUnderlying = Nullable.GetUnderlyingType(parameters[i].ParameterType);
                        if (nullableUnderlying == null || !nullableUnderlying.IsInstanceOfType(args[i]))
                        {
                            compatible = false;
                            break;
                        }
                    }
                }
                if (compatible)
                    return method.Invoke(target, args);
            }

            return methods[0].Invoke(target, args);
        }

        private static JToken ParseJsonOrString(string serialized)
        {
            try { return JToken.Parse(serialized); }
            catch { return new JValue(serialized); }
        }

        private static string Sha256(string value)
        {
            using (var sha = SHA256.Create())
            {
                var hash = sha.ComputeHash(Encoding.UTF8.GetBytes(value ?? string.Empty));
                var sb = new StringBuilder(hash.Length * 2);
                foreach (var b in hash) sb.Append(b.ToString("x2"));
                return sb.ToString();
            }
        }

        private static string Sha256(byte[] value)
        {
            if (value == null) throw new ArgumentNullException(nameof(value));
            using (var sha = SHA256.Create())
            {
                var hash = sha.ComputeHash(value);
                var sb = new StringBuilder(hash.Length * 2);
                foreach (var b in hash) sb.Append(b.ToString("x2"));
                return sb.ToString();
            }
        }

        private static Exception Unwrap(Exception ex)
        {
            while (ex is TargetInvocationException tie && tie.InnerException != null)
                ex = tie.InnerException;
            return ex;
        }

        private sealed class DelegateSuppression : IDisposable
        {
            private readonly object _target;
            private readonly List<(PropertyInfo property, object value)> _properties =
                new List<(PropertyInfo property, object value)>();
            private bool _disposed;

            public int Count => _properties.Count;

            public DelegateSuppression(object target)
            {
                _target = target ?? throw new ArgumentNullException(nameof(target));
                var flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
                foreach (var property in target.GetType().GetProperties(flags))
                {
                    if (!property.CanRead || !property.CanWrite) continue;
                    if (!typeof(Delegate).IsAssignableFrom(property.PropertyType)) continue;
                    try
                    {
                        var value = property.GetValue(target, null);
                        _properties.Add((property, value));
                        property.SetValue(target, null, null);
                    }
                    catch
                    {
                        // Do not count properties we could not actually suppress.
                        if (_properties.Count > 0 && _properties[_properties.Count - 1].property == property)
                            _properties.RemoveAt(_properties.Count - 1);
                    }
                }
            }

            public void Dispose()
            {
                if (_disposed) return;
                _disposed = true;
                for (var i = _properties.Count - 1; i >= 0; i--)
                {
                    try { _properties[i].property.SetValue(_target, _properties[i].value, null); }
                    catch { }
                }
            }
        }

        private sealed partial class BattleFacadeHandle
        {
            private const string WaitRequestTypeName = "SongsOfConquest.Common.Battle.WaitBattleTurnCommand+Request";
            private const int MaxSpellTargetSearchNodes = 20000;
            private const string BacteriaOwnerStatusTypeName =
                "SongsOfConquest.Common.Bacterias.BacteriaOwnerStatus";
            private const string BattleTroopRestrictionTypeName =
                "SongsOfConquest.Common.Battle.BattleTroopRestriction";
            private static readonly HashSet<string> PolicyVisibleBacteriaOwnerStatuses =
                new HashSet<string>(StringComparer.Ordinal)
                {
                    "Human", "Faey", "Undead", "Musician", "Rana", "Beast",
                    "Harima", "Garrison", "Ranged", "Vildra", "Roots"
                };
            private static readonly HashSet<string> PolicyVisibleBattleTroopRestrictions =
                new HashSet<string>(StringComparer.Ordinal)
                {
                    "Reloading", "CantRetaliate", "Invulnerable",
                    "CantBeRetaliatedOn", "MagicImmunity", "IgnoresZoneOfControl"
                };

            private readonly object _facade;
            private readonly object _battleManager;
            private readonly string _battleManagerKey;
            private readonly BattleStartUnitsSnapshot _battleStartUnitsOverride;
            private BattleStartUnitsSnapshot _cachedBattleStartUnits;
            private Type _spellTypesRuntimeType;
            private StaticBattleMapCapture _staticBattleMap;
            private SpellSemanticsCapture _spellCatalog;
            private TroopAbilitySemanticsCapture _troopAbilityCatalog;
            private object _troopAbilityUtility;
            private readonly Dictionary<int, List<CommanderSpellStaticCapture>> _commanderSpellbooks =
                new Dictionary<int, List<CommanderSpellStaticCapture>>();
            private readonly Dictionary<int, TroopAbilityStaticCapture> _troopAbilityDefinitions =
                new Dictionary<int, TroopAbilityStaticCapture>();
            private bool _commanderSemanticsComplete = true;
            private bool _troopCoreSemanticsComplete = true;
            private bool _troopAbilitySemanticsComplete = true;

            public BattleFacadeHandle(
                object facade,
                object battleManager = null,
                BattleStartUnitsSnapshot battleStartUnitsOverride = null,
                string battleManagerKey = null,
                AuthoritativeOpaqueIdentityOwner opaqueIdentityAuthority = null)
            {
                _facade = facade ?? throw new ArgumentNullException(nameof(facade));
                _battleManager = battleManager;
                _battleStartUnitsOverride = battleStartUnitsOverride;
                _opaqueIdentityAuthority = opaqueIdentityAuthority;
                if (_battleManager != null)
                {
                    var resolvedManagerKey = battleManagerKey ??
                        Convert.ToString(GetMember(GetMember(_facade, "State"), "BattleIdentifier"));
                    if (string.IsNullOrWhiteSpace(resolvedManagerKey) ||
                        !string.Equals(
                            resolvedManagerKey,
                            resolvedManagerKey.Trim(),
                            StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(
                            "A battle facade with runtime systems requires an exact non-empty BattleManager key.");
                    }
                    _battleManagerKey = resolvedManagerKey;
                }
                if ((_opaqueIdentityAuthority == null) != (_battleManager == null))
                {
                    // Client facades intentionally have a BattleManager but no opaque
                    // registry, so only reject a registry without a server manager.
                    if (_opaqueIdentityAuthority != null)
                        throw new InvalidOperationException(
                            "Opaque identity authority requires a server BattleManager.");
                }
            }

            public bool HasSameRuntimeBinding(BattleFacadeHandle other)
            {
                return other != null &&
                       ReferenceEquals(_facade, other._facade) &&
                       ReferenceEquals(_battleManager, other._battleManager);
            }

            public bool HasAuthorityBinding(object facade, object battleManager)
            {
                return facade != null && battleManager != null
                                      && ReferenceEquals(_facade, facade)
                                      && ReferenceEquals(_battleManager, battleManager);
            }

            private object Commands => GetMember(_facade, "Commands");
            private object Troops => GetMember(_facade, "Troops");
            private object Teams => GetMember(_facade, "Teams");
            private object Commanders => GetMember(_facade, "Commanders");
            private object Queue => GetMember(_facade, "Queue");
            private object Level => GetMember(_facade, "Level");
            private object MapEntities => GetMember(_facade, "MapEntities");
            private object Spell => GetMember(_facade, "Spell");
            private object State => GetMember(_facade, "State");

            public sealed class BattleMapCapture
            {
                public string MapType;
                public List<object> Cells = new List<object>();
                public List<object> Entities = new List<object>();
                public bool TerrainComplete = true;
                public bool MapEntitiesComplete = true;
            }

            private sealed class StaticBattleMapCapture
            {
                public Vector2Int Size;
                public string MapType;
                public bool TerrainComplete = true;
                public List<StaticBattleMapCellCapture> Cells = new List<StaticBattleMapCellCapture>();
            }

            private sealed class StaticBattleMapCellCapture
            {
                public Vector2Int Position;
                public object PositionPayload;
                public int? Elevation;
                public bool? WalkableStatic;
                public object TerrainPayload;
            }

            private sealed class MapEntityCapture
            {
                public int Id;
                public string Reference;
                public long PrivateOrderOrdinal;
                public int BlueprintId;
                public string Category;
                public string NameKey;
                public Vector2Int Position;
                public List<Vector2Int> BlockingPoints = new List<Vector2Int>();
                public List<Vector2Int> InteractionPoints = new List<Vector2Int>();
                public object Payload;
            }

            private sealed class PolicyTroopCapture
            {
                public int RoleOrder;
                public int? FormationIndex;
                public Vector2Int? Position;
                public string Definition;
                public int? FactionIndex;
                public int? UnitIndex;
                public string UpgradeType;
                public long PrivateOrderOrdinal;
                public object Payload;
            }

            private sealed class PolicyCommanderCapture
            {
                public int RoleOrder;
                public string Definition;
                public int? FactionIndex;
                public Vector2Int? Position;
                public long PrivateOrderOrdinal;
                public object Payload;
            }

            public sealed class SpellSemanticsCapture
            {
                public bool Complete = true;
                public string CatalogId;
                public List<object> Entries = new List<object>();
            }

            public sealed class TroopAbilitySemanticsCapture
            {
                public bool Complete = true;
                public string CatalogId;
                public List<object> Entries = new List<object>();
            }

            private sealed class TroopAbilityStaticCapture
            {
                public int AbilityId;
                public string Ability;
                public object Payload;
            }

            private sealed class CommanderSpellStaticCapture
            {
                public int SpellId;
                public string Spell;
                public string NameKey;
                public string DescriptionKey;
                public int ConvertedCost;
                public List<object> Cost = new List<object>();
                public object Tier;
            }

            public string BattleIdentifier => Convert.ToString(GetMember(_facade, "BattleIdentifier"));
            public int InstanceRandomSeed => Convert.ToInt32(GetMember(_facade, "InstanceRandomSeed"));
            public bool IsBattleActive => Convert.ToBoolean(GetMember(_facade, "IsBattleActive"));
            public bool IsBattleFinalized => Convert.ToBoolean(GetMember(_facade, "IsBattleFinalized"));
            public bool IsQuickBattle => Convert.ToBoolean(GetMember(_facade, "IsQuickBattle"));
            public Vector2Int Size => (Vector2Int)GetMember(State, "Size");
            public int AttackingTeamId => Convert.ToInt32(GetMember(State, "AttackingTeamId"));
            public int DefendingTeamId => Convert.ToInt32(GetMember(State, "DefendingTeamId"));
            public int CurrentRound => Convert.ToInt32(GetMember(Queue, "CurrentRound"));
            public int CurrentTurn => Convert.ToInt32(GetMember(Queue, "CurrentTurn"));

            public List<object> QueueSnapshot()
            {
                var result = new List<object>();
                object copy;
                try { copy = Invoke(Queue, "Copy"); }
                catch (Exception ex)
                {
                    if (!IsBattleActive) return new List<object>();
                    throw new InvalidOperationException(
                        "Active battle initiative queue could not be copied.", ex);
                }
                if (!(copy is IEnumerable enumerable))
                {
                    if (!IsBattleActive) return new List<object>();
                    throw new InvalidOperationException(
                        "Active battle initiative queue copy is not enumerable.");
                }
                var index = 0;
                foreach (var entry in enumerable)
                {
                    if (entry == null)
                    {
                        if (!IsBattleActive) return new List<object>();
                        throw new InvalidOperationException(
                            "Active battle initiative queue contains a null entry.");
                    }
                    try
                    {
                        var id = Convert.ToInt32(GetMember(entry, "Id"));
                        var round = Convert.ToInt32(GetMember(entry, "Round"));
                        var hasWaited = Convert.ToBoolean(GetMember(entry, "HasWaited"));
                        var start = (Vector2Int)GetMember(entry, "StartingPosition");
                        result.Add(new
                        {
                            index,
                            troop_ref = OpaqueTroopReferenceForInternalId(id),
                            round,
                            has_waited = hasWaited,
                            starting_position = Point(start)
                        });
                    }
                    catch (Exception ex)
                    {
                        if (!IsBattleActive) return new List<object>();
                        throw new InvalidOperationException(
                            "Active battle initiative queue entry shape is incomplete.", ex);
                    }
                    index++;
                }
                return result;
            }

            public BattleMapCapture MapSnapshot()
            {
                // Terrain layers and static walkability are immutable for the lifetime
                // of a battle in the supported SoC build. Capturing them through the
                // reflection facade costs ~10 method dispatches per tile, so doing that
                // on every observation dominates search-step latency. Cache only this
                // truly static layer; troop occupancy and map-entity state remain live.
                var staticMap = StaticBattleMapSnapshot();
                var capture = new BattleMapCapture
                {
                    MapType = staticMap.MapType,
                    TerrainComplete = staticMap.TerrainComplete
                };

                var entities = CaptureMapEntities(capture, staticMap.Size)
                    .OrderBy(entity => entity.Position.y)
                    .ThenBy(entity => entity.Position.x)
                    .ThenBy(entity => entity.Category, StringComparer.Ordinal)
                    .ThenBy(entity => entity.BlueprintId)
                    .ThenBy(entity => entity.NameKey, StringComparer.Ordinal)
                    .ThenBy(entity => entity.PrivateOrderOrdinal)
                    .ToList();
                capture.Entities.AddRange(entities.Select(entity => entity.Payload));

                var allEntityPoints = new Dictionary<Vector2Int, List<MapEntityCapture>>();
                var blockingEntityPoints = new Dictionary<Vector2Int, List<MapEntityCapture>>();
                var interactionEntityPoints = new Dictionary<Vector2Int, List<MapEntityCapture>>();
                foreach (var entity in entities)
                {
                    AddPointEntity(allEntityPoints, entity.Position, entity);
                    foreach (var point in entity.BlockingPoints)
                    {
                        AddPointEntity(allEntityPoints, point, entity);
                        AddPointEntity(blockingEntityPoints, point, entity);
                    }
                    foreach (var point in entity.InteractionPoints)
                    {
                        AddPointEntity(allEntityPoints, point, entity);
                        AddPointEntity(interactionEntityPoints, point, entity);
                    }
                }

                var occupants = new Dictionary<Vector2Int, string>();
                foreach (var troop in Enumerate(TryMember(Troops, "All")))
                {
                    if (troop == null) continue;
                    var id = NullableInt(TryMember(troop, "Id"));
                    var position = NullablePoint(TryMember(troop, "Position"));
                    var alive = ReadTroopAlive(troop);
                    if (id.HasValue && position.HasValue && alive)
                        occupants[position.Value] = OpaqueTroopReferenceForInternalId(id.Value);
                }

                foreach (var cell in staticMap.Cells)
                {
                    string occupant;
                    var hasOccupant = occupants.TryGetValue(cell.Position, out occupant);
                    capture.Cells.Add(new
                    {
                        position = cell.PositionPayload,
                        elevation = cell.Elevation,
                        walkable_static = cell.WalkableStatic,
                        terrain = cell.TerrainPayload,
                        occupant_troop_ref = hasOccupant ? occupant : null,
                        map_entity_refs = PointEntityReferences(allEntityPoints, cell.Position),
                        blocking_map_entity_refs = PointEntityReferences(blockingEntityPoints, cell.Position),
                        interaction_map_entity_refs = PointEntityReferences(interactionEntityPoints, cell.Position)
                    });
                }

                return capture;
            }

            private StaticBattleMapCapture StaticBattleMapSnapshot()
            {
                if (_staticBattleMap != null) return _staticBattleMap;

                var size = Size;
                var capture = new StaticBattleMapCapture
                {
                    Size = size,
                    MapType = StableIdentifier(TryMember(Level, "MapType"))
                };

                for (var y = 0; y < size.y; y++)
                {
                    for (var x = 0; x < size.x; x++)
                    {
                        var point = new Vector2Int(x, y);
                        var themeId = NullableInt(TryInvoke(Level, "GetTheme", point));
                        var typeId = NullableInt(TryInvoke(Level, "GetType", point));
                        var customTypeId = NullableInt(TryInvoke(Level, "GetCustomType", point));
                        var decorationId = NullableInt(TryInvoke(Level, "GetDecoration", point));
                        var effectId = NullableInt(TryInvoke(Level, "GetEffect", point));
                        var waterId = NullableInt(TryInvoke(Level, "GetWater", point));
                        var standaloneDecorationId = NullableInt(TryInvoke(Level, "GetStandaloneDecoration", point));
                        var roadId = NullableInt(TryInvoke(Level, "GetRoad", point));
                        var bridgeId = NullableInt(TryInvoke(Level, "GetBridge", point));
                        var elevation = NullableInt(TryInvoke(Level, "GetElevation", point));
                        var walkableStatic = NullableBool(TryInvoke(Level, "IsWalkableStatic", point));

                        if (!themeId.HasValue || !typeId.HasValue || !customTypeId.HasValue ||
                            !decorationId.HasValue || !effectId.HasValue || !waterId.HasValue ||
                            !standaloneDecorationId.HasValue || !roadId.HasValue || !bridgeId.HasValue ||
                            !elevation.HasValue || !walkableStatic.HasValue)
                        {
                            capture.TerrainComplete = false;
                        }

                        capture.Cells.Add(new StaticBattleMapCellCapture
                        {
                            Position = point,
                            PositionPayload = Point(point),
                            Elevation = elevation,
                            WalkableStatic = walkableStatic,
                            TerrainPayload = new
                            {
                                theme_id = themeId,
                                type_id = typeId,
                                custom_type_id = customTypeId,
                                decoration_id = decorationId,
                                effect_id = effectId,
                                water_id = waterId,
                                standalone_decoration_id = standaloneDecorationId,
                                road_id = roadId,
                                bridge_id = bridgeId
                            }
                        });
                    }
                }

                _staticBattleMap = capture;
                return capture;
            }

            private List<MapEntityCapture> CaptureMapEntities(BattleMapCapture mapCapture, Vector2Int size)
            {
                var result = new List<MapEntityCapture>();
                var allStates = TryMember(MapEntities, "AllStates");
                if (allStates == null)
                {
                    mapCapture.MapEntitiesComplete = false;
                    return result;
                }

                foreach (var state in Enumerate(allStates))
                {
                    if (state == null) continue;
                    var id = FirstInt(state, "Id");
                    var blueprintId = FirstInt(state, "BlueprintId");
                    var position = NullablePoint(TryMember(state, "Position"));
                    var enabled = FirstBool(state, "IsEnabled");
                    var visible = FirstBool(state, "IsVisibleInGame");
                    var rawCategory = StableIdentifier(TryMember(state, "Category"));

                    if (!id.HasValue || !blueprintId.HasValue || !position.HasValue ||
                        !enabled.HasValue || !visible.HasValue || string.IsNullOrWhiteSpace(rawCategory))
                    {
                        mapCapture.MapEntitiesComplete = false;
                        continue;
                    }
                    if (!enabled.Value || !visible.Value)
                        continue;
                    var categoryExposure = PolicyMapEntityCategoryExposure(rawCategory);
                    if (categoryExposure == MapEntityCategoryExposure.Unknown)
                    {
                        // A newly introduced category might be a renderer-only helper
                        // or other hidden engine object. Omit it and make the policy
                        // contract partial until its player visibility is reviewed.
                        mapCapture.MapEntitiesComplete = false;
                        continue;
                    }
                    if (categoryExposure == MapEntityCategoryExposure.Suppress)
                        continue;
                    if (!IsWithin(size, position.Value))
                    {
                        mapCapture.MapEntitiesComplete = false;
                        continue;
                    }

                    var category = SnakeCase(rawCategory);
                    var categoryBlocks = MapEntityCategoryBlocks(rawCategory);
                    var rawComponentData = TryMember(state, "_componentData");
                    if (rawComponentData == null)
                    {
                        // Without the overridable component data we cannot tell a
                        // genuinely non-blocking entity from a geometry read failure.
                        // Omit it and mark the map semantics partial rather than
                        // inventing an empty footprint.
                        mapCapture.MapEntitiesComplete = false;
                        continue;
                    }
                    var componentData = Enumerate(rawComponentData).ToList();

                    var location = FindComponentData(componentData, "LocationComponentOverridableData");
                    var interaction = FindComponentData(componentData, "BattleInteractableComponentOverridableData");
                    var healthData = FindComponentData(componentData, "HealthComponentOverridableData");
                    var claimable = FindComponentData(componentData, "BattleClaimableComponentOverridableData");

                    var rawBlockingStatus = StableIdentifier(TryMember(location, "Status"));
                    var blockingMode = EffectiveBlockingMode(categoryBlocks, rawBlockingStatus);
                    if (string.Equals(blockingMode, "unknown", StringComparison.Ordinal))
                        mapCapture.MapEntitiesComplete = false;

                    var blockingPoints = new List<Vector2Int>();
                    if (!string.Equals(blockingMode, "none", StringComparison.Ordinal))
                    {
                        foreach (var local in ReadPointList(TryMember(location, "LocalBlockingPoints")))
                        {
                            var global = position.Value + local;
                            if (IsWithin(size, global)) blockingPoints.Add(global);
                        }
                    }
                    blockingPoints = DistinctPoints(blockingPoints);

                    var interactionPoints = new List<Vector2Int>();
                    // BattleMapEntityCache exits early for Location BlocksNone and only
                    // registers interaction points for categories SoC considers blocking.
                    if (categoryBlocks && !string.Equals(rawBlockingStatus, "BlocksNone", StringComparison.Ordinal))
                    {
                        foreach (var local in ReadPointList(TryMember(interaction, "LocalInteractionPoints")))
                        {
                            var global = position.Value + local;
                            if (IsWithin(size, global)) interactionPoints.Add(global);
                        }
                    }
                    interactionPoints = DistinctPoints(interactionPoints);

                    int? ownerTeamId = null;
                    var claimedTeamId = FirstInt(claimable, "ClaimedTeamId");
                    if (claimedTeamId.HasValue && claimedTeamId.Value >= 0)
                        ownerTeamId = claimedTeamId.Value;
                    var ownerTeamRef = ownerTeamId.HasValue
                        ? OpaqueTeamReferenceForInternalId(ownerTeamId.Value)
                        : null;

                    object health = null;
                    if (healthData != null)
                    {
                        var maxHealth = FirstInt(healthData, "MaxHealth");
                        var healthLost = FirstInt(healthData, "HealthLost");
                        if (maxHealth.HasValue && healthLost.HasValue && maxHealth.Value >= 0 && healthLost.Value >= 0)
                        {
                            health = new
                            {
                                current = Math.Max(0, maxHealth.Value - healthLost.Value),
                                max = maxHealth.Value,
                                lost = healthLost.Value
                            };
                        }
                        else
                        {
                            mapCapture.MapEntitiesComplete = false;
                        }
                    }

                    string nameKey = null;
                    try
                    {
                        var details = TryInvoke(MapEntities, "GetDetailsFromId", id.Value);
                        var blueprint = TryMember(details, "Blueprint");
                        nameKey = FirstString(blueprint, "NameKey");
                    }
                    catch
                    {
                        // Blueprint identity remains available through blueprint_id even
                        // if a future compatible build changes the details facade.
                    }

                    var mapEntityRef = OpaqueMapEntityReferenceForInternalId(id.Value);
                    var entity = new MapEntityCapture
                    {
                        Id = id.Value,
                        Reference = mapEntityRef,
                        PrivateOrderOrdinal = OpaqueMapEntityStableOrderOrdinal(mapEntityRef),
                        BlueprintId = blueprintId.Value,
                        Category = category,
                        NameKey = nameKey,
                        Position = position.Value,
                        BlockingPoints = blockingPoints,
                        InteractionPoints = interactionPoints
                    };
                    entity.Payload = new
                    {
                        map_entity_ref = mapEntityRef,
                        blueprint_id = blueprintId.Value,
                        name_key = nameKey,
                        category,
                        position = Point(position.Value),
                        enabled = enabled.Value,
                        visible = visible.Value,
                        owner_team_ref = ownerTeamRef,
                        blocking = new
                        {
                            mode = blockingMode,
                            points = blockingPoints.Select(Point).ToArray()
                        },
                        interaction_points = interactionPoints.Select(Point).ToArray(),
                        health
                    };
                    result.Add(entity);
                }

                return result;
            }

            private static object FindComponentData(IEnumerable<object> components, string typeName)
            {
                return components.FirstOrDefault(component =>
                    component != null && string.Equals(component.GetType().Name, typeName, StringComparison.Ordinal));
            }

            private static List<Vector2Int> ReadPointList(object value)
            {
                var result = new List<Vector2Int>();
                foreach (var item in Enumerate(value))
                {
                    var point = NullablePoint(item);
                    if (point.HasValue) result.Add(point.Value);
                }
                return result;
            }

            private static List<Vector2Int> DistinctPoints(IEnumerable<Vector2Int> points)
            {
                return points.Distinct().OrderBy(point => point.y).ThenBy(point => point.x).ToList();
            }

            private static bool IsWithin(Vector2Int size, Vector2Int point)
            {
                return point.x >= 0 && point.y >= 0 && point.x < size.x && point.y < size.y;
            }

            private static void AddPointEntity(
                Dictionary<Vector2Int, List<MapEntityCapture>> index,
                Vector2Int point,
                MapEntityCapture entity)
            {
                if (!index.TryGetValue(point, out var entities))
                {
                    entities = new List<MapEntityCapture>();
                    index[point] = entities;
                }
                if (!entities.Any(value => value.Id == entity.Id)) entities.Add(entity);
            }

            private static string[] PointEntityReferences(
                Dictionary<Vector2Int, List<MapEntityCapture>> index,
                Vector2Int point)
            {
                if (!index.TryGetValue(point, out var entities)) return Array.Empty<string>();
                return entities
                    .OrderBy(entity => entity.PrivateOrderOrdinal)
                    .Select(entity => entity.Reference)
                    .ToArray();
            }

            private enum MapEntityCategoryExposure
            {
                Unknown,
                Suppress,
                Expose
            }

            private static MapEntityCategoryExposure PolicyMapEntityCategoryExposure(
                string category)
            {
                // This is a positive manifest for the inspected runtime. The
                // default is deliberately Unknown, never player-visible.
                switch (category)
                {
                    case "Utility":
                    case "AI":
                    case "Developer":
                    case "Hidden":
                    case "Trigger":
                        return MapEntityCategoryExposure.Suppress;
                    case "Pickup":
                    case "Effect":
                    case "Town":
                    case "Hostile":
                    case "Artifact":
                    case "ResourceGenerator":
                    case "Settlement":
                    case "Objective":
                    case "Obstacle":
                    case "TroopDwelling":
                    case "Artistic":
                    case "Merchant":
                    case "Story":
                    case "TownWallGate":
                    case "TownWallGarrison":
                    case "Experience":
                    case "Spell":
                    case "Building":
                    case "BuildSite":
                    case "Uncategorized":
                    case "Unlisted":
                        return MapEntityCategoryExposure.Expose;
                    default:
                        return MapEntityCategoryExposure.Unknown;
                }
            }

            private static bool MapEntityCategoryBlocks(string category)
            {
                switch (category)
                {
                    case "Utility":
                    case "Hidden":
                    case "Trigger":
                    case "Artistic":
                        return false;
                    default:
                        return true;
                }
            }

            private static string EffectiveBlockingMode(bool categoryBlocks, string status)
            {
                if (!categoryBlocks || string.IsNullOrWhiteSpace(status)) return "none";
                switch (status)
                {
                    case "BlocksAll": return "all";
                    case "BlocksNone": return "none";
                    case "BlocksNotPartners": return "non_partners";
                    default: return "unknown";
                }
            }

            private static string SnakeCase(string value)
            {
                if (string.IsNullOrWhiteSpace(value)) return null;
                var builder = new StringBuilder(value.Length + 8);
                for (var i = 0; i < value.Length; i++)
                {
                    var ch = value[i];
                    if (char.IsUpper(ch) && i > 0 &&
                        (char.IsLower(value[i - 1]) || char.IsDigit(value[i - 1])))
                    {
                        builder.Append('_');
                    }
                    builder.Append(char.ToLowerInvariant(ch));
                }
                return builder.ToString();
            }

            public List<object> TeamSnapshot()
            {
                var byId = new Dictionary<int, object>();
                foreach (var team in Enumerate(TryMember(Teams, "All")))
                {
                    if (team == null) continue;
                    var id = FirstInt(team, "Id", "TeamId", "TeamID");
                    if (!id.HasValue)
                        throw new InvalidOperationException(
                            "Battle team identity is unavailable; observation team semantics are incomplete.");
                    var role = TeamRoleForInternalId(id.Value);
                    if (byId.ContainsKey(id.Value))
                        throw new InvalidOperationException(
                            "Battle team collection contains a duplicate policy role identity.");
                    byId[id.Value] = new
                    {
                        team_ref = OpaqueTeamReferenceForInternalId(id.Value),
                        role,
                        name = FirstString(team, "Name", "StoredName"),
                        faction_index = FirstInt(team, "FactionIndex"),
                        alive = FirstBool(team, "IsAlive")
                    };
                }
                if (byId.Count != 2 || !byId.ContainsKey(AttackingTeamId) ||
                    !byId.ContainsKey(DefendingTeamId))
                    throw new InvalidOperationException(
                        "Battle teams do not form the closed attacker/defender role binding.");
                return new List<object>
                {
                    byId[AttackingTeamId],
                    byId[DefendingTeamId]
                };
            }

            public List<object> TroopSnapshot()
            {
                var result = new List<PolicyTroopCapture>();
                var initialFormationIndexes = InitialFormationIndexes();
                foreach (var troop in Enumerate(TryMember(Troops, "All")))
                {
                    if (troop == null) continue;
                    var id = FirstInt(troop, "Id");
                    var teamId = FirstInt(troop, "TeamId", "TeamID");
                    if (!id.HasValue || !teamId.HasValue)
                        throw new InvalidOperationException(
                            "Battle troop identity/team is unavailable; observation troop semantics are incomplete.");

                    var stats = TryMember(troop, "Stats");
                    var size = NullableInt(stats == null ? null : TryMember(stats, "Size"));
                    var currentHealth = NullableInt(TryMember(troop, "CurrentHealth"));
                    var totalHealth = NullableInt(TryInvoke(Troops, "GetHealthInStack", troop));
                    var position = NullablePoint(TryMember(troop, "Position"));
                    var troopReference = TryMember(troop, "Reference");
                    var definition = ExactTroopReferenceDisplay(troopReference);
                    var factionIndex = FirstInt(troopReference, "FactionIndex");
                    var unitIndex = FirstInt(troopReference, "UnitIndex");
                    var upgradeType = StableIdentifier(TryMember(troopReference, "UpgradeType"));
                    var formationIndex = initialFormationIndexes.TryGetValue(id.Value, out var initialFormation)
                        ? (int?)initialFormation
                        : null;
                    string[] statuses;
                    string[] restrictions;
                    if (!TryPolicyVisibleEnumList(
                            TryMember(troop, "Statuses"),
                            BacteriaOwnerStatusTypeName,
                            PolicyVisibleBacteriaOwnerStatuses,
                            out statuses))
                    {
                        statuses = Array.Empty<string>();
                        _troopCoreSemanticsComplete = false;
                    }
                    if (!TryPolicyVisibleEnumList(
                            TryMember(troop, "Restrictions"),
                            BattleTroopRestrictionTypeName,
                            PolicyVisibleBattleTroopRestrictions,
                            out restrictions))
                    {
                        restrictions = Array.Empty<string>();
                        _troopCoreSemanticsComplete = false;
                    }

                    if (string.IsNullOrWhiteSpace(definition) ||
                        !factionIndex.HasValue ||
                        !unitIndex.HasValue ||
                        string.IsNullOrWhiteSpace(upgradeType))
                    {
                        _troopCoreSemanticsComplete = false;
                    }

                    var troopRef = OpaqueTroopReferenceForInternalId(id.Value);
                    var teamRef = OpaqueTeamReferenceForInternalId(teamId.Value);
                    var commanderId = FirstInt(troop, "CommanderId", "CommanderID");
                    string commanderRef = null;
                    if (commanderId.HasValue && commanderId.Value >= 0)
                    {
                        var commander = Invoke(Commanders, "Get", commanderId.Value);
                        var commanderTeamId = FirstInt(commander, "TeamId", "TeamID");
                        if (commander == null || !commanderTeamId.HasValue ||
                            commanderTeamId.Value != teamId.Value)
                            throw new InvalidOperationException(
                                "A troop's commander relation is unavailable or crosses teams.");
                        commanderRef = OpaqueCommanderReferenceForInternalId(commanderId.Value);
                    }
                    var payload = new
                    {
                        troop_ref = troopRef,
                        team_ref = teamRef,
                        commander_ref = commanderRef,
                        troop_definition = definition,
                        faction_index = factionIndex,
                        unit_index = unitIndex,
                        upgrade_type = upgradeType,
                        // SoC does not store FormationIndex on the live troop state.
                        // SpawnpointId in the immutable initial placement is the
                        // authoritative formation slot. Summoned troops correctly
                        // remain null because they have no initial placement.
                        formation_index = formationIndex,
                        position = position.HasValue ? Point(position.Value) : null,
                        alive = size.HasValue ? size.Value > 0 : ReadTroopAlive(troop),
                        stack_size = size,
                        health = new
                        {
                            current_unit = currentHealth,
                            stack_total = totalHealth,
                            max_per_unit = StatNumber(stats, "MaxHealth")
                        },
                        action_economy = new
                        {
                            moves_left = FirstInt(troop, "MovesLeft"),
                            moves_taken = FirstInt(troop, "MovesTaken"),
                            attacks_left = FirstInt(troop, "AttacksLeft"),
                            attacks_made = FirstInt(troop, "AttacksMade"),
                            retaliations_left = FirstInt(troop, "RetaliationsLeft"),
                            retaliations_made = FirstInt(troop, "RetaliationsMade")
                        },
                        stats = new
                        {
                            initiative = StatNumber(stats, "Initiative"),
                            movement = StatNumber(stats, "Movement"),
                            defense = StatNumber(stats, "Defense"),
                            melee_offense = NestedStatNumber(stats, "MeleeAttack", "Offense"),
                            ranged_offense = NestedStatNumber(stats, "RangedAttack", "Offense")
                        },
                        essence_generation = ReadEssenceValues(stats == null ? null : TryMember(stats, "Essences")),
                        statuses,
                        restrictions,
                        troop_ability = TroopAbilityStateSnapshot(troop)
                    };
                    result.Add(new PolicyTroopCapture
                    {
                        RoleOrder = teamId.Value == AttackingTeamId ? 0 :
                            teamId.Value == DefendingTeamId ? 1 :
                            throw new InvalidOperationException(
                                "A policy-visible troop belongs to no battle role."),
                        FormationIndex = formationIndex,
                        Position = position,
                        Definition = definition,
                        FactionIndex = factionIndex,
                        UnitIndex = unitIndex,
                        UpgradeType = upgradeType,
                        PrivateOrderOrdinal = OpaqueTroopStableOrderOrdinal(troopRef),
                        Payload = payload
                    });
                }
                return result
                    .OrderBy(item => item.RoleOrder)
                    .ThenBy(item => item.FormationIndex.HasValue ? 0 : 1)
                    .ThenBy(item => item.FormationIndex)
                    .ThenBy(item => item.Position.HasValue ? 0 : 1)
                    .ThenBy(item => item.Position?.y)
                    .ThenBy(item => item.Position?.x)
                    .ThenBy(item => item.Definition, StringComparer.Ordinal)
                    .ThenBy(item => item.FactionIndex)
                    .ThenBy(item => item.UnitIndex)
                    .ThenBy(item => item.UpgradeType, StringComparer.Ordinal)
                    .ThenBy(item => item.PrivateOrderOrdinal)
                    .Select(item => item.Payload)
                    .ToList();
            }

            private Dictionary<int, int> InitialFormationIndexes()
            {
                var result = new Dictionary<int, int>();
                foreach (var memberName in new[]
                {
                    "AttackerTroopPlacements",
                    "DefenderTroopPlacements"
                })
                {
                    foreach (var rawPlacement in Enumerate(TryMember(State, memberName)))
                    {
                        if (rawPlacement == null) continue;
                        // Accommodate either the placement itself or a dictionary
                        // entry without weakening identity validation.
                        var placement = TryMember(rawPlacement, "Value") ?? rawPlacement;
                        var troopId = FirstInt(placement, "TroopId", "TroopID");
                        var spawnpointId = FirstInt(
                            placement,
                            "SpawnpointId",
                            "SpawnPointId",
                            "SpawnpointID",
                            "SpawnPointID");
                        if (!troopId.HasValue || !spawnpointId.HasValue) continue;

                        if (result.TryGetValue(troopId.Value, out var previous) &&
                            previous != spawnpointId.Value)
                        {
                            throw new InvalidOperationException(
                                "Battle troop " + troopId.Value +
                                " has conflicting initial formation placements.");
                        }
                        result[troopId.Value] = spawnpointId.Value;
                    }
                }
                return result;
            }

            public bool TroopCoreSemanticsComplete => _troopCoreSemanticsComplete;

            public bool TroopAbilitySemanticsComplete => _troopAbilitySemanticsComplete;

            public TroopAbilitySemanticsCapture TroopAbilityCatalogSnapshot(bool ensureCurrentTroops = true)
            {
                // Ensure every currently present troop has had its effective (research-gated)
                // ability inspected before producing a directly requested catalog. Observation
                // capture already does this while building TroopSnapshot and skips the second scan.
                if (ensureCurrentTroops)
                {
                    foreach (var troop in Enumerate(TryMember(Troops, "All")))
                    {
                        if (troop == null) continue;
                        TroopAbilityStateSnapshot(troop);
                    }
                }

                if (_troopAbilityCatalog != null) return _troopAbilityCatalog;

                var capture = new TroopAbilitySemanticsCapture
                {
                    Complete = _troopAbilitySemanticsComplete,
                    Entries = _troopAbilityDefinitions.Values
                        .OrderBy(x => x.AbilityId)
                        .Select(x => x.Payload)
                        .ToList()
                };
                capture.CatalogId = Sha256(
                    FairCanonicalJson(JToken.FromObject(capture.Entries)));
                _troopAbilityCatalog = capture;
                return capture;
            }

            private object TroopAbilityStateSnapshot(object troop)
            {
                var activated = FirstBool(troop, "HasActivatedAbility") ?? false;
                var utility = GetTroopAbilityUtility();
                if (utility == null)
                {
                    _troopAbilitySemanticsComplete = false;
                    _troopAbilityCatalog = null;
                    return new { ability_id = (int?)null, ability = (string)null, activated };
                }

                try
                {
                    var abilityType = Invoke(utility, "GetAbilityTypeForTroop", troop);
                    var abilityId = NullableInt(abilityType);
                    var abilityName = StableIdentifier(abilityType);
                    if (!abilityId.HasValue || string.IsNullOrWhiteSpace(abilityName))
                        throw new InvalidOperationException("Troop ability type metadata is incomplete.");

                    if (string.Equals(abilityName, "None", StringComparison.Ordinal))
                        return new { ability_id = (int?)null, ability = (string)null, activated = false };

                    var definition = Invoke(utility, "GetAbilityDefinition", troop);
                    if (definition == null)
                        throw new InvalidOperationException("Troop ability definition is unavailable.");
                    EnsureTroopAbilityDefinition(abilityId.Value, abilityName, definition);
                    return new { ability_id = (int?)abilityId.Value, ability = abilityName, activated };
                }
                catch
                {
                    _troopAbilitySemanticsComplete = false;
                    _troopAbilityCatalog = null;
                    return new { ability_id = (int?)null, ability = (string)null, activated };
                }
            }

            private object GetTroopAbilityUtility()
            {
                if (_troopAbilityUtility != null) return _troopAbilityUtility;
                if (_battleManager == null) return null;
                try
                {
                    _troopAbilityUtility = Invoke(_battleManager, "GetTroopAbilityUtility", BattleIdentifier);
                    return _troopAbilityUtility;
                }
                catch
                {
                    return null;
                }
            }

            private TroopAbilityStaticCapture EnsureTroopAbilityDefinition(
                int abilityId, string abilityName, object definition)
            {
                if (_troopAbilityDefinitions.TryGetValue(abilityId, out var cached))
                {
                    if (!string.Equals(cached.Ability, abilityName, StringComparison.Ordinal))
                        throw new InvalidOperationException("Troop ability id/name mapping changed during battle.");
                    return cached;
                }

                var definitionId = FirstInt(definition, "Id");
                var categoryValue = TryMember(definition, "Category");
                var targetingValue = TryMember(definition, "Targeting");
                var categoryId = NullableInt(categoryValue);
                var targetingId = NullableInt(targetingValue);
                var category = StableIdentifier(categoryValue);
                var targeting = StableIdentifier(targetingValue);
                var movementCost = FirstInt(definition, "MovementCost");
                var endsTurn = FirstBool(definition, "EndsTurn");
                var canBeAborted = FirstBool(definition, "CanBeAborted");
                var triggersReload = FirstBool(definition, "TriggersReload");
                if (!definitionId.HasValue || definitionId.Value != abilityId ||
                    !categoryId.HasValue || string.IsNullOrWhiteSpace(category) ||
                    !IsSupportedTroopAbilityCategory(category) ||
                    !targetingId.HasValue || string.IsNullOrWhiteSpace(targeting) ||
                    !IsSupportedTroopAbilityTargeting(targeting) ||
                    !movementCost.HasValue || movementCost.Value < 0 || !endsTurn.HasValue ||
                    !canBeAborted.HasValue || !triggersReload.HasValue)
                {
                    throw new InvalidOperationException("Troop ability definition metadata shape is incomplete.");
                }

                object summon = null;
                if (string.Equals(category, "SummonMapEntity", StringComparison.Ordinal))
                {
                    // UseTroopAbilityCommand scales map-entity summons by either the
                    // acting troop size or current commander level and derives max HP
                    // from SummonHpPerStackSize * acting troop size. Preserve those
                    // actual server-side semantics in the catalog rather than only
                    // exposing the summoned blueprint id.
                    var entityValue = TryMember(definition, "MapEntityToSummon");
                    var entityId = NullableInt(entityValue);
                    var entityName = StableIdentifier(entityValue);
                    var scalingValue = TryMember(definition, "SummonScalingType");
                    var scalingId = NullableInt(scalingValue);
                    var scaling = StableIdentifier(scalingValue);
                    var hpPerStackSize = FirstInt(definition, "SummonHpPerStackSize");
                    if (!entityId.HasValue || string.IsNullOrWhiteSpace(entityName) ||
                        !scalingId.HasValue || string.IsNullOrWhiteSpace(scaling) ||
                        !IsSupportedTroopAbilitySummonScaling(scaling) ||
                        !hpPerStackSize.HasValue || hpPerStackSize.Value < 0)
                    {
                        throw new InvalidOperationException("Troop ability map-entity summon metadata is incomplete.");
                    }
                    summon = new
                    {
                        kind = "map_entity",
                        blueprint_id = entityId.Value,
                        blueprint = entityName,
                        scaling_id = scalingId.Value,
                        scaling,
                        hp_per_stack_size = hpPerStackSize.Value
                    };
                }
                else if (string.Equals(category, "SummonTroop", StringComparison.Ordinal))
                {
                    // Troop summons do NOT use SummonScalingType in the server
                    // command. The complete TroopReference (including Size) is passed
                    // directly to CreateBattleTroopCommand.
                    var troopReference = TryMember(definition, "TroopToSummon");
                    var factionIndex = FirstInt(troopReference, "FactionIndex");
                    var unitIndex = FirstInt(troopReference, "UnitIndex");
                    var size = FirstInt(troopReference, "Size");
                    var upgradeType = StableIdentifier(TryMember(troopReference, "UpgradeType"));
                    if (!factionIndex.HasValue || !unitIndex.HasValue || !size.HasValue || size.Value < 0 ||
                        string.IsNullOrWhiteSpace(upgradeType))
                    {
                        throw new InvalidOperationException("Troop ability troop-summon metadata is incomplete.");
                    }
                    summon = new
                    {
                        kind = "troop",
                        troop = new
                        {
                            faction_index = factionIndex.Value,
                            unit_index = unitIndex.Value,
                            size = size.Value,
                            upgrade_type = upgradeType
                        }
                    };
                }

                var payload = new
                {
                    ability_id = abilityId,
                    ability = abilityName,
                    name_key = FirstString(definition, "NameKey"),
                    description_key = FirstString(definition, "DescriptionKey"),
                    category_id = categoryId.Value,
                    category,
                    targeting_id = targetingId.Value,
                    targeting,
                    movement_cost = movementCost.Value,
                    ends_turn = endsTurn.Value,
                    can_be_aborted = canBeAborted.Value,
                    triggers_reload = triggersReload.Value,
                    bacterias = TroopAbilityBacteriaSnapshot(definition),
                    summon
                };
                var capture = new TroopAbilityStaticCapture
                {
                    AbilityId = abilityId,
                    Ability = abilityName,
                    Payload = payload
                };
                _troopAbilityDefinitions[abilityId] = capture;
                // A newly encountered troop type (including one summoned mid-battle)
                // extends the catalog. Invalidate only the static catalog hash/list;
                // per-troop state remains live and is rebuilt every observation.
                _troopAbilityCatalog = null;
                return capture;
            }

            private static bool IsSupportedTroopAbilityCategory(string value)
            {
                switch (value)
                {
                    case "Default":
                    case "Song":
                    case "Bacteria":
                    case "SummonMapEntity":
                    case "SummonTroop":
                        return true;
                    default:
                        return false;
                }
            }

            private static bool IsSupportedTroopAbilityTargeting(string value)
            {
                switch (value)
                {
                    case "None":
                    case "AnyHex":
                    case "AnyHexAndAdjacentHexes":
                    case "AnyHexAndRadius2":
                    case "EmptyReachableHex":
                    case "EmptyAdjacentHex":
                    case "AnyAdjacentHexAndElevationNeighbours":
                    case "ConeRange3":
                    case "EnemyWithinRadius3":
                    case "WalkableHexWithinMovementRange":
                    case "EnemyWithinRootSpread":
                    case "AnyWalkableHexAndAdjacentHexes":
                    case "EnemyWithinRange":
                    case "EmptyHexWithinRange":
                        return true;
                    default:
                        return false;
                }
            }

            private static bool IsSupportedTroopAbilitySummonScaling(string value)
            {
                return string.Equals(value, "TroopSize", StringComparison.Ordinal) ||
                       string.Equals(value, "CommanderLevel", StringComparison.Ordinal);
            }

            private List<object> TroopAbilityBacteriaSnapshot(object definition)
            {
                var result = new List<object>();
                foreach (var bacteria in Enumerate(TryMember(definition, "Bacterias")))
                {
                    if (bacteria == null) continue;
                    var bacteriaType = TryMember(bacteria, "BacteriaType");
                    var bacteriaId = NullableInt(bacteriaType);
                    var bacteriaName = StableIdentifier(bacteriaType);
                    var duration = TryMember(bacteria, "Duration");
                    var durationType = duration == null ? null : TryMember(duration, "Type");
                    var durationTypeId = NullableInt(durationType);
                    var durationTypeName = StableIdentifier(durationType);
                    // TroopAbilityDefinition.Bacterias uses SerializableBacteriaDef, whose
                    // nested BacteriaDuration stores the numeric counter in a field named
                    // `Duration`. Spell-tier bacteria use a different serialized shape that
                    // exposes `Value`, so accept both while preferring the real troop shape.
                    var durationValue = duration == null ? null : FirstInt(duration, "Duration", "Value");
                    if (!bacteriaId.HasValue || string.IsNullOrWhiteSpace(bacteriaName) || duration == null ||
                        !durationTypeId.HasValue || string.IsNullOrWhiteSpace(durationTypeName) ||
                        !durationValue.HasValue)
                    {
                        throw new InvalidOperationException("Troop ability bacteria metadata shape is incomplete.");
                    }
                    result.Add(new
                    {
                        bacteria_id = bacteriaId.Value,
                        bacteria = bacteriaName,
                        duration = new
                        {
                            type_id = durationTypeId.Value,
                            type = durationTypeName,
                            value = durationValue.Value
                        }
                    });
                }
                return result.OrderBy(x => Convert.ToInt32(GetMember(x, "bacteria_id"))).ToList();
            }

            public BattleResultCapture BattleResultSnapshot()
            {
                var attackerTeamId = AttackingTeamId;
                var defenderTeamId = DefendingTeamId;
                var attackerTeamRef = OpaqueTeamReferenceForInternalId(attackerTeamId);
                var defenderTeamRef = OpaqueTeamReferenceForInternalId(defenderTeamId);
                var attackerAliveStacks = 0;
                var defenderAliveStacks = 0;
                var attackerUnitsRemaining = 0;
                var defenderUnitsRemaining = 0;

                var allTroops = TryMember(Troops, "All");
                if (!(allTroops is IEnumerable))
                    throw new InvalidOperationException(
                        "Battle outcome cannot be computed because Troops.All is not enumerable.");
                foreach (var troop in Enumerate(allTroops))
                {
                    if (troop == null)
                        throw new InvalidOperationException(
                            "Battle outcome enumeration contained a null troop entry.");
                    var teamId = FirstInt(troop, "TeamId", "TeamID");
                    var stats = TryMember(troop, "Stats");
                    var size = NullableInt(stats == null ? null : TryMember(stats, "Size"));
                    if (!teamId.HasValue || !size.HasValue || size.Value < 0)
                        throw new InvalidOperationException(
                            "Battle outcome cannot be computed because a troop's team/stack size is unavailable.");
                    if (size.Value == 0) continue;

                    if (teamId.Value == attackerTeamId)
                    {
                        attackerAliveStacks++;
                        attackerUnitsRemaining += size.Value;
                    }
                    else if (teamId.Value == defenderTeamId)
                    {
                        defenderAliveStacks++;
                        defenderUnitsRemaining += size.Value;
                    }
                }

                var attackerAlive = attackerAliveStacks > 0;
                var defenderAlive = defenderAliveStacks > 0;
                var attackerOutcome = BattleOutcomeName(attackerAlive, defenderAlive);
                var defenderOutcome = BattleOutcomeName(defenderAlive, attackerAlive);
                var terminal = !string.Equals(attackerOutcome, "inconclusive", StringComparison.Ordinal);
                var finalized = IsBattleFinalized;
                var active = IsBattleActive;
                if ((!active || finalized) && !terminal)
                    throw new InvalidOperationException(
                        "Battle lifecycle ended while SoC's living-troop outcome remained inconclusive.");

                int? winnerTeamId = null;
                int? loserTeamId = null;
                if (string.Equals(attackerOutcome, "victory", StringComparison.Ordinal))
                {
                    winnerTeamId = attackerTeamId;
                    loserTeamId = defenderTeamId;
                }
                else if (string.Equals(defenderOutcome, "victory", StringComparison.Ordinal))
                {
                    winnerTeamId = defenderTeamId;
                    loserTeamId = attackerTeamId;
                }

                var startUnits = _battleStartUnitsOverride;
                if (startUnits == null)
                {
                    // Complete battle-statistics baselines are immutable for the
                    // lifetime of this facade. Retry incomplete early captures, but
                    // cache the first complete one for stable casualty semantics.
                    if (_cachedBattleStartUnits == null || !_cachedBattleStartUnits.Complete)
                    {
                        var captured = CaptureBattleStartUnits();
                        if (_cachedBattleStartUnits == null || captured.Complete)
                            _cachedBattleStartUnits = captured;
                    }
                    startUnits = _cachedBattleStartUnits;
                }
                var attackerCasualties = CasualtySummary(startUnits, attackerTeamId);
                var defenderCasualties = CasualtySummary(startUnits, defenderTeamId);
                var casualtiesComplete = Convert.ToBoolean(attackerCasualties["complete"]) &&
                                          Convert.ToBoolean(defenderCasualties["complete"]);

                var draw = string.Equals(attackerOutcome, "draw", StringComparison.Ordinal);
                var winnerTeamRef = winnerTeamId.HasValue
                    ? OpaqueTeamReferenceForInternalId(winnerTeamId.Value)
                    : null;
                var loserTeamRef = loserTeamId.HasValue
                    ? OpaqueTeamReferenceForInternalId(loserTeamId.Value)
                    : null;
                var payload = new
                {
                    terminal,
                    finalized,
                    winner_team_ref = winnerTeamRef,
                    winner_role = winnerTeamId.HasValue
                        ? TeamRoleForInternalId(winnerTeamId.Value)
                        : null,
                    loser_team_ref = loserTeamRef,
                    loser_role = loserTeamId.HasValue
                        ? TeamRoleForInternalId(loserTeamId.Value)
                        : null,
                    draw,
                    outcomes = new object[]
                    {
                        new
                        {
                            team_ref = attackerTeamRef,
                            role = "attacker",
                            outcome = attackerOutcome,
                            alive_stacks = attackerAliveStacks,
                            units_remaining = attackerUnitsRemaining
                        },
                        new
                        {
                            team_ref = defenderTeamRef,
                            role = "defender",
                            outcome = defenderOutcome,
                            alive_stacks = defenderAliveStacks,
                            units_remaining = defenderUnitsRemaining
                        }
                    },
                    casualties = new
                    {
                        complete = casualtiesComplete,
                        teams = new object[] { attackerCasualties, defenderCasualties }
                    }
                };
                return new BattleResultCapture
                {
                    Terminal = terminal,
                    WinnerTeamId = winnerTeamId,
                    LoserTeamId = loserTeamId,
                    Draw = draw,
                    CasualtiesComplete = casualtiesComplete,
                    Payload = payload
                };
            }

            public BattleStartUnitsSnapshot CaptureBattleStartUnits()
            {
                var snapshot = new BattleStartUnitsSnapshot();
                try
                {
                    if (_battleManager == null) return snapshot;
                    var manager = TryInvoke(_battleManager, "GetBattleStatisticsManager", BattleIdentifier);
                    var statistics = manager == null ? null : TryInvoke(manager, "Get");
                    if (statistics == null) return snapshot;

                    var attacker = TryMember(statistics, "Attacker");
                    var defender = TryMember(statistics, "Defender");
                    var attackerComplete = CaptureTeamStartUnits(attacker, AttackingTeamId, snapshot);
                    var defenderComplete = CaptureTeamStartUnits(defender, DefendingTeamId, snapshot);
                    snapshot.Complete = attackerComplete && defenderComplete;
                }
                catch
                {
                    // Starting troop sizes are auxiliary player-visible history. A
                    // compatible game build that cannot expose them gets an explicit
                    // incomplete casualty payload rather than guessed values.
                }
                return snapshot;
            }

            public BattleStartUnitsSnapshot CaptureEffectiveBattleStartUnits()
            {
                var source = _battleStartUnitsOverride ?? _cachedBattleStartUnits;
                if (source == null || !source.Complete)
                {
                    var captured = CaptureBattleStartUnits();
                    if (source == null || captured.Complete)
                        source = captured;
                }
                if (source == null) return new BattleStartUnitsSnapshot();
                return new BattleStartUnitsSnapshot
                {
                    Complete = source.Complete,
                    UnitsByTroopId = new Dictionary<int, int>(source.UnitsByTroopId),
                    TeamByTroopId = new Dictionary<int, int>(source.TeamByTroopId)
                };
            }

            private static bool CaptureTeamStartUnits(
                object teamStatistics,
                int fallbackTeamId,
                BattleStartUnitsSnapshot snapshot)
            {
                if (teamStatistics == null) return false;
                var teamId = FirstInt(teamStatistics, "TeamId") ?? fallbackTeamId;
                var rawTroops = TryMember(teamStatistics, "Troops");
                if (!(rawTroops is IEnumerable)) return false;

                var complete = true;
                foreach (var troopStats in Enumerate(rawTroops))
                {
                    if (troopStats == null)
                    {
                        complete = false;
                        continue;
                    }
                    var id = FirstInt(troopStats, "Id");
                    var unitsBefore = FirstInt(troopStats, "UnitsBeforeFight");
                    if (!id.HasValue || !unitsBefore.HasValue || unitsBefore.Value < 0)
                    {
                        complete = false;
                        continue;
                    }
                    snapshot.UnitsByTroopId[id.Value] = unitsBefore.Value;
                    snapshot.TeamByTroopId[id.Value] = teamId;
                }
                return complete;
            }

            private Dictionary<string, object> CasualtySummary(BattleStartUnitsSnapshot startUnits, int teamId)
            {
                var trackedIds = startUnits.TeamByTroopId
                    .Where(x => x.Value == teamId && startUnits.UnitsByTroopId.ContainsKey(x.Key))
                    .Select(x => x.Key)
                    .OrderBy(x => x)
                    .ToArray();
                var before = 0;
                var remaining = 0;
                var lost = 0;
                var complete = startUnits.Complete;

                foreach (var troopId in trackedIds)
                {
                    var unitsBefore = startUnits.UnitsByTroopId[troopId];
                    before += unitsBefore;
                    var currentTroop = Invoke(Troops, "Get", troopId);
                    var currentSize = 0;
                    if (currentTroop != null)
                    {
                        var currentStats = TryMember(currentTroop, "Stats");
                        var size = NullableInt(currentStats == null ? null : TryMember(currentStats, "Size"));
                        if (!size.HasValue)
                        {
                            complete = false;
                            continue;
                        }
                        currentSize = Math.Max(0, size.Value);
                    }
                    remaining += currentSize;
                    lost += Math.Max(0, unitsBefore - currentSize);
                }

                return new Dictionary<string, object>
                {
                    ["team_ref"] = OpaqueTeamReferenceForInternalId(teamId),
                    ["role"] = TeamRoleForInternalId(teamId),
                    ["complete"] = complete,
                    ["tracked_stacks"] = trackedIds.Length,
                    ["units_before_fight"] = complete ? (object)before : null,
                    ["units_remaining_tracked"] = complete ? (object)remaining : null,
                    ["units_lost"] = complete ? (object)lost : null
                };
            }

            private static string BattleOutcomeName(bool ownTeamHasLivingTroops, bool otherTeamHasLivingTroops)
            {
                if (ownTeamHasLivingTroops)
                    return otherTeamHasLivingTroops ? "inconclusive" : "victory";
                return otherTeamHasLivingTroops ? "defeat" : "draw";
            }

            public bool CommanderSemanticsComplete => _commanderSemanticsComplete;

            public List<object> CommanderSnapshot()
            {
                var result = new List<PolicyCommanderCapture>();
                foreach (var commander in Enumerate(TryMember(Commanders, "All")))
                {
                    if (commander == null) continue;
                    var id = FirstInt(commander, "Id");
                    var teamId = FirstInt(commander, "TeamId", "TeamID");
                    if (!id.HasValue || !teamId.HasValue)
                    {
                        _commanderSemanticsComplete = false;
                        continue;
                    }

                    Dictionary<string, int> essenceIncome;
                    try { essenceIncome = DictionaryStringInt(Invoke(Commanders, "GetTotalEssenceAmounts", id.Value)); }
                    catch
                    {
                        essenceIncome = new Dictionary<string, int>();
                        _commanderSemanticsComplete = false;
                    }

                    Dictionary<string, int> essenceWallet;
                    var essenceWalletComplete = TryReadEssenceWalletValues(
                        TryMember(commander, "EssenceWallet"), out essenceWallet);
                    if (!essenceWalletComplete)
                    {
                        essenceWallet = new Dictionary<string, int>();
                        _commanderSemanticsComplete = false;
                    }

                    var position = NullablePoint(TryMember(commander, "Position"));
                    var commanderReference = ExactCommanderReferenceName(
                        TryMember(commander, "Reference"));
                    if (string.IsNullOrWhiteSpace(commanderReference))
                        _commanderSemanticsComplete = false;
                    var stats = TryMember(commander, "Stats");
                    var skills = CommanderSkillSnapshot(commander);
                    var spellbook = CommanderSpellbookStatic(commander, id.Value);
                    var dynamicSpells = new List<object>();
                    foreach (var spell in spellbook)
                    {
                        var currentTier = FirstInt(spell.Tier, "number");
                        if (!currentTier.HasValue || currentTier.Value <= 0)
                        {
                            _commanderSemanticsComplete = false;
                            continue;
                        }
                        dynamicSpells.Add(new
                        {
                            spell_id = spell.SpellId,
                            current_tier = currentTier.Value,
                            affordable = essenceWalletComplete &&
                                CanAffordSpellFromWallet(essenceWallet, spell.Cost)
                        });
                    }
                    var offense = StatNumber(stats, "Offense");
                    var defense = StatNumber(stats, "Defense");
                    var spellDamagePowerPercent = StatNumber(stats, "SpellDamagePowerPercent");
                    var essenceLeech = StatNumber(stats, "EssenceLeech");
                    string[] statuses;
                    if (!TryPolicyVisibleEnumList(
                            stats == null ? null : TryMember(stats, "Statuses"),
                            BacteriaOwnerStatusTypeName,
                            PolicyVisibleBacteriaOwnerStatuses,
                            out statuses))
                    {
                        statuses = Array.Empty<string>();
                        _commanderSemanticsComplete = false;
                    }
                    if (stats == null || !offense.HasValue || !defense.HasValue ||
                        !spellDamagePowerPercent.HasValue || !essenceLeech.HasValue)
                    {
                        _commanderSemanticsComplete = false;
                    }

                    var commanderRef = OpaqueCommanderReferenceForInternalId(id.Value);
                    var teamRef = OpaqueTeamReferenceForInternalId(teamId.Value);
                    var payload = new
                    {
                        commander_ref = commanderRef,
                        team_ref = teamRef,
                        commander_definition = commanderReference,
                        faction_index = FirstInt(commander, "TeamFactionIndex", "DefinitionFactionIndex"),
                        level = FirstInt(commander, "Level"),
                        alive = FirstBool(commander, "IsAlive"),
                        position = position.HasValue ? Point(position.Value) : null,
                        essence_income = essenceIncome,
                        essence_wallet = essenceWallet,
                        skills,
                        battle_stats = new
                        {
                            offense,
                            defense,
                            spell_damage_power_percent = spellDamagePowerPercent,
                            essence_leech = essenceLeech,
                            statuses
                        },
                        spellcasting = new
                        {
                            spells_cast_during_current_troop = FirstInt(commander, "SpellsCastDuringCurrentTroop") ?? 0,
                            spells_cast_during_current_battle_round = FirstInt(commander, "SpellsCastDuringCurrentBattleRound") ?? 0,
                            spells = dynamicSpells
                        }
                    };
                    result.Add(new PolicyCommanderCapture
                    {
                        RoleOrder = teamId.Value == AttackingTeamId ? 0 :
                            teamId.Value == DefendingTeamId ? 1 :
                            throw new InvalidOperationException(
                                "A policy-visible commander belongs to no battle role."),
                        Definition = commanderReference,
                        FactionIndex = FirstInt(
                            commander, "TeamFactionIndex", "DefinitionFactionIndex"),
                        Position = position,
                        PrivateOrderOrdinal = OpaqueCommanderStableOrderOrdinal(commanderRef),
                        Payload = payload
                    });
                }
                return result
                    .OrderBy(item => item.RoleOrder)
                    .ThenBy(item => item.Definition, StringComparer.Ordinal)
                    .ThenBy(item => item.FactionIndex)
                    .ThenBy(item => item.Position.HasValue ? 0 : 1)
                    .ThenBy(item => item.Position?.y)
                    .ThenBy(item => item.Position?.x)
                    .ThenBy(item => item.PrivateOrderOrdinal)
                    .Select(item => item.Payload)
                    .ToList();
            }

            public SpellSemanticsCapture SpellCatalogSnapshot()
            {
                if (_spellCatalog != null) return _spellCatalog;

                var capture = new SpellSemanticsCapture();
                var definitionsValue = Invoke(Spell, "GetAll");
                if (!(definitionsValue is IEnumerable))
                    throw new InvalidOperationException(
                        "The authoritative spell definition collection is unavailable.");
                var entries = new Dictionary<int, object>();
                foreach (var definition in Enumerate(definitionsValue))
                {
                    if (definition == null)
                        throw new InvalidOperationException(
                            "The authoritative spell definition collection contains null.");
                    var spellId = FirstInt(definition, "Id");
                    if (!spellId.HasValue || spellId.Value < 0 ||
                        entries.ContainsKey(spellId.Value))
                        throw new InvalidOperationException(
                            "Spell definitions do not have unique semantic identities.");
                    var cost = SpellCostSnapshot(definition);
                    var convertedCost = FirstInt(definition, "ConvertedCost")
                        ?? throw new InvalidOperationException(
                            "Spell definition converted cost is unavailable.");
                    if (cost.Sum(item => Convert.ToInt32(GetMember(item, "amount"))) !=
                        convertedCost)
                        throw new InvalidOperationException(
                            "Spell definition cost metadata is internally inconsistent.");

                    // Qualified runtime binding: SpellDefinition exposes the exact
                    // public Tiers collection backed by _tiers.  Never substitute
                    // GetHighestAvailableTier(currentCommander), which would make the
                    // supposedly static digest depend on dynamic commander state.
                    var tiersValue = GetMember(definition, "Tiers");
                    if (!(tiersValue is IEnumerable))
                        throw new InvalidOperationException(
                            "SpellDefinition.Tiers is unavailable or not enumerable.");
                    var tiersByNumber = new Dictionary<int, object>();
                    foreach (var tier in Enumerate(tiersValue))
                    {
                        if (tier == null)
                            throw new InvalidOperationException(
                                "SpellDefinition.Tiers contains a null tier.");
                        var tierPayload = SpellTierSnapshot(tier);
                        var tierNumber = FirstInt(tierPayload, "number");
                        if (!tierNumber.HasValue || tierNumber.Value <= 0 ||
                            !tiersByNumber.TryAdd(tierNumber.Value, tierPayload))
                            throw new InvalidOperationException(
                                "SpellDefinition.Tiers has an invalid or duplicate tier number.");
                    }
                    if (tiersByNumber.Count == 0)
                        throw new InvalidOperationException(
                            "SpellDefinition.Tiers must contain at least one static tier.");

                    entries.Add(spellId.Value, new
                    {
                        spell_id = spellId.Value,
                        spell = SpellName(spellId.Value, definition),
                        name_key = FirstString(definition, "NameKey"),
                        description_key = FirstString(definition, "DescriptionKey"),
                        converted_cost = convertedCost,
                        cost,
                        tiers = tiersByNumber.OrderBy(pair => pair.Key)
                            .Select(pair => pair.Value).ToArray()
                    });
                }

                if (entries.Count == 0)
                    throw new InvalidOperationException(
                        "The authoritative spell definition collection is empty.");
                capture.Entries = entries.OrderBy(pair => pair.Key)
                    .Select(pair => pair.Value).ToList();
                capture.CatalogId = Sha256(
                    FairCanonicalJson(JToken.FromObject(capture.Entries)));
                _spellCatalog = capture;
                return capture;
            }

            private static bool CanAffordSpellFromWallet(Dictionary<string, int> wallet, List<object> cost)
            {
                foreach (var entry in cost)
                {
                    var essence = Convert.ToString(GetMember(entry, "essence"));
                    var amount = Convert.ToInt32(GetMember(entry, "amount"));
                    if (string.IsNullOrWhiteSpace(essence) || amount < 0) return false;
                    if (!wallet.TryGetValue(essence, out var available) || available < amount) return false;
                }
                return true;
            }

            private List<object> CommanderSkillSnapshot(object commander)
            {
                var result = new List<object>();
                var rawSkills = TryMember(commander, "Skills");
                if (rawSkills == null)
                {
                    _commanderSemanticsComplete = false;
                    return result;
                }
                foreach (var skillReference in Enumerate(rawSkills))
                {
                    if (skillReference == null) continue;
                    var skill = TryMember(skillReference, "Skill");
                    var id = NullableInt(skill);
                    var level = FirstInt(skillReference, "Level");
                    if (!id.HasValue || !level.HasValue || level.Value <= 0)
                    {
                        _commanderSemanticsComplete = false;
                        continue;
                    }
                    result.Add(new
                    {
                        id = id.Value,
                        skill = StableIdentifier(skill),
                        level = level.Value
                    });
                }
                return result
                    .OrderBy(x => Convert.ToInt32(GetMember(x, "id")))
                    .ThenBy(x => Convert.ToInt32(GetMember(x, "level")))
                    .ToList();
            }

            private List<CommanderSpellStaticCapture> CommanderSpellbookStatic(
                object commander,
                int commanderId)
            {
                if (_commanderSpellbooks.TryGetValue(commanderId, out var cached)) return cached;

                var result = new List<CommanderSpellStaticCapture>();
                // The common battle spell facade's GetAll() forwards the manifest's
                // authored definition list.  Preserve that authoritative order while
                // filtering out definitions for which this commander has no available
                // tier.  SpellbookQuickbar is only a client UI preference and must not
                // reorder policy-visible tactical state.
                var definitions = Enumerate(TryInvoke(Spell, "GetAll")).Where(x => x != null).ToList();
                if (definitions.Count == 0)
                {
                    _commanderSemanticsComplete = false;
                    _commanderSpellbooks[commanderId] = result;
                    return result;
                }

                foreach (var definition in definitions)
                {
                    var spellId = FirstInt(definition, "Id");
                    if (!spellId.HasValue)
                    {
                        _commanderSemanticsComplete = false;
                        continue;
                    }

                    object tier;
                    try { tier = Invoke(definition, "GetHighestAvailableTier", commander); }
                    catch
                    {
                        _commanderSemanticsComplete = false;
                        continue;
                    }
                    if (tier == null) continue; // not unlocked by this commander's skills

                    try
                    {
                        var convertedCost = FirstInt(definition, "ConvertedCost")
                            ?? throw new InvalidOperationException("Spell converted cost is unavailable.");
                        var cost = SpellCostSnapshot(definition);
                        var costSum = cost.Sum(x => Convert.ToInt32(GetMember(x, "amount")));
                        if (costSum != convertedCost)
                            throw new InvalidOperationException("Spell converted cost disagrees with essence cost entries.");

                        result.Add(new CommanderSpellStaticCapture
                        {
                            SpellId = spellId.Value,
                            Spell = SpellName(spellId.Value, definition),
                            NameKey = FirstString(definition, "NameKey"),
                            DescriptionKey = FirstString(definition, "DescriptionKey"),
                            ConvertedCost = convertedCost,
                            Cost = cost,
                            Tier = SpellTierSnapshot(tier)
                        });
                    }
                    catch
                    {
                        _commanderSemanticsComplete = false;
                    }
                }

                _commanderSpellbooks[commanderId] = result;
                return result;
            }

            private string SpellName(int spellId, object definition)
            {
                try { return GetSpellTypeValue(spellId).ToString(); }
                catch { return StableIdentifier(definition) ?? spellId.ToString(); }
            }

            private List<object> SpellCostSnapshot(object definition)
            {
                var result = new List<object>();
                foreach (var entry in Enumerate(TryMember(definition, "Cost")))
                {
                    if (entry == null) continue;
                    var essence = TryMember(entry, "Type");
                    var essenceId = NullableInt(essence);
                    var amount = FirstInt(entry, "Amount");
                    if (!essenceId.HasValue || string.IsNullOrWhiteSpace(StableIdentifier(essence)) || !amount.HasValue)
                        throw new InvalidOperationException("Spell cost entry shape is incomplete.");
                    result.Add(new
                    {
                        essence_id = essenceId.Value,
                        essence = StableIdentifier(essence),
                        amount = amount.Value
                    });
                }
                return result.OrderBy(x => Convert.ToInt32(GetMember(x, "essence_id"))).ToList();
            }

            private object SpellTierSnapshot(object tier)
            {
                var tierNumber = FirstInt(tier, "Tier");
                var effect = TryMember(tier, "EffectType");
                var target = TryMember(tier, "Target");
                var effectName = StableIdentifier(effect);
                var targetName = StableIdentifier(target);
                var amountOfTargets = FirstInt(tier, "AmountOfTargets");
                var circleRadius = FirstInt(tier, "CircleRadius");
                var includeOccupied = FirstBool(tier, "IncludeTilesOccupiedByTroops");
                var chainTimes = FirstInt(tier, "ChainTimes");
                var chainDistance = FirstInt(tier, "ChainDistance");
                if (!tierNumber.HasValue || string.IsNullOrWhiteSpace(effectName) || string.IsNullOrWhiteSpace(targetName) ||
                    !amountOfTargets.HasValue || !circleRadius.HasValue || !includeOccupied.HasValue ||
                    !chainTimes.HasValue || !chainDistance.HasValue)
                {
                    throw new InvalidOperationException("Spell tier metadata shape is incomplete.");
                }
                if (effectName != "AddBacteria" && effectName != "Teleport" && effectName != "Summon")
                    throw new InvalidOperationException("Unsupported spell effect metadata: " + effectName);

                var relativeTargetTiles = new List<object>();
                foreach (var value in Enumerate(TryMember(tier, "RelativeTargetTiles")))
                {
                    var point = NullablePoint(value);
                    if (!point.HasValue)
                        throw new InvalidOperationException("Spell relative target tile was not a Vector2Int.");
                    relativeTargetTiles.Add(Point(point.Value));
                }

                var bacterias = new List<object>();
                foreach (var bacteria in Enumerate(TryMember(tier, "Bacterias")))
                {
                    if (bacteria == null) continue;
                    var bacteriaType = TryMember(bacteria, "BacteriaType");
                    var bacteriaId = NullableInt(bacteriaType);
                    var bacteriaName = StableIdentifier(bacteriaType);
                    var duration = TryMember(bacteria, "Duration");
                    var durationType = duration == null ? null : TryMember(duration, "Type");
                    var durationTypeId = NullableInt(durationType);
                    var durationTypeName = StableIdentifier(durationType);
                    var durationValue = duration == null ? null : FirstInt(duration, "Value");
                    if (!bacteriaId.HasValue || string.IsNullOrWhiteSpace(bacteriaName) || duration == null ||
                        !durationTypeId.HasValue || string.IsNullOrWhiteSpace(durationTypeName) || !durationValue.HasValue)
                    {
                        throw new InvalidOperationException("Spell bacteria metadata shape is incomplete.");
                    }
                    bacterias.Add(new
                    {
                        bacteria_id = bacteriaId.Value,
                        bacteria = bacteriaName,
                        duration = new
                        {
                            type_id = durationTypeId.Value,
                            type = durationTypeName,
                            value = durationValue.Value
                        }
                    });
                }

                object targetBacteria = null;
                if (string.Equals(targetName, "AllWithBacteriaType", StringComparison.Ordinal))
                {
                    var value = TryMember(tier, "TargetBacteriaType");
                    var id = NullableInt(value);
                    var name = StableIdentifier(value);
                    if (!id.HasValue || string.IsNullOrWhiteSpace(name))
                        throw new InvalidOperationException("Spell target bacteria metadata is incomplete.");
                    targetBacteria = new { id = id.Value, name };
                }

                object teleport = null;
                if (string.Equals(effectName, "Teleport", StringComparison.Ordinal))
                {
                    var maxRange = FirstInt(tier, "MaxTeleportRange");
                    var destination = StableIdentifier(TryMember(tier, "TeleportDestination"));
                    if (!maxRange.HasValue || string.IsNullOrWhiteSpace(destination))
                        throw new InvalidOperationException("Teleport spell metadata is incomplete.");
                    teleport = new { max_range = maxRange.Value, destination };
                }

                object summon = null;
                if (string.Equals(effectName, "Summon", StringComparison.Ordinal))
                {
                    var mapEntity = TryMember(tier, "MapEntityToSummon");
                    var blueprintId = NullableInt(mapEntity);
                    var blueprint = StableIdentifier(mapEntity);
                    if (!blueprintId.HasValue || string.IsNullOrWhiteSpace(blueprint))
                        throw new InvalidOperationException("Summon spell metadata is incomplete.");
                    summon = new { blueprint_id = blueprintId.Value, blueprint };
                }

                bool instant;
                try { instant = Convert.ToBoolean(Invoke(tier, "IsCastedInstantly")); }
                catch { throw new InvalidOperationException("Spell tier instant-cast metadata is unavailable."); }

                return new
                {
                    number = tierNumber.Value,
                    effect_type = effectName,
                    target_type = targetName,
                    instant,
                    amount_of_targets = amountOfTargets.Value,
                    circle_radius = circleRadius.Value,
                    include_tiles_occupied_by_troops = includeOccupied.Value,
                    chain_times = chainTimes.Value,
                    chain_distance = chainDistance.Value,
                    relative_target_tiles = relativeTargetTiles,
                    target_bacteria = targetBacteria,
                    teleport,
                    summon,
                    bacterias
                };
            }

            private static bool ReadTroopAlive(object troop)
            {
                var stats = TryMember(troop, "Stats");
                var size = NullableInt(stats == null ? null : TryMember(stats, "Size"));
                return size.HasValue && size.Value > 0;
            }

            private static object TryMember(object target, string name)
            {
                if (target == null) return null;
                try { return GetMember(target, name); }
                catch { return null; }
            }

            private static object TryInvoke(object target, string name, params object[] args)
            {
                if (target == null) return null;
                try { return Invoke(target, name, args); }
                catch { return null; }
            }

            private static IEnumerable<object> Enumerate(object value)
            {
                if (!(value is IEnumerable enumerable)) yield break;
                foreach (var item in enumerable) yield return item;
            }

            private static int? NullableInt(object value)
            {
                if (value == null) return null;
                try { return Convert.ToInt32(value); }
                catch { return null; }
            }

            private static bool? NullableBool(object value)
            {
                if (value == null) return null;
                try { return Convert.ToBoolean(value); }
                catch { return null; }
            }

            private static Vector2Int? NullablePoint(object value)
            {
                if (value is Vector2Int point) return point;
                return null;
            }

            private static int? FirstInt(object target, params string[] names)
            {
                foreach (var name in names)
                {
                    var value = NullableInt(TryMember(target, name));
                    if (value.HasValue) return value;
                }
                return null;
            }

            private static bool? FirstBool(object target, params string[] names)
            {
                foreach (var name in names)
                {
                    var value = NullableBool(TryMember(target, name));
                    if (value.HasValue) return value;
                }
                return null;
            }

            private static string FirstString(object target, params string[] names)
            {
                foreach (var name in names)
                {
                    var value = TryMember(target, name);
                    if (value == null) continue;
                    var text = Convert.ToString(value);
                    if (!string.IsNullOrWhiteSpace(text)) return text;
                }
                return null;
            }

            private static double? StatNumber(object stats, string name)
            {
                if (stats == null) return null;
                return NumericValue(TryMember(stats, name));
            }

            private static double? NestedStatNumber(object stats, string parent, string child)
            {
                if (stats == null) return null;
                var container = TryMember(stats, parent);
                return container == null ? null : NumericValue(TryMember(container, child));
            }

            private static double? NumericValue(object value)
            {
                if (value == null) return null;
                if (value is byte || value is sbyte || value is short || value is ushort || value is int || value is uint ||
                    value is long || value is ulong || value is float || value is double || value is decimal)
                {
                    try { return Convert.ToDouble(value); } catch { return null; }
                }

                foreach (var method in new[] { "GetValue" })
                {
                    var resolved = TryInvoke(value, method);
                    if (!ReferenceEquals(resolved, value))
                    {
                        var number = NumericValue(resolved);
                        if (number.HasValue) return number;
                    }
                }
                foreach (var member in new[] { "Value", "CurrentValue", "OriginalValue" })
                {
                    var resolved = TryMember(value, member);
                    if (!ReferenceEquals(resolved, value))
                    {
                        var number = NumericValue(resolved);
                        if (number.HasValue) return number;
                    }
                }
                return null;
            }

            private static string ExactTroopReferenceDisplay(object value)
            {
                if (value == null) return null;
                var expectedType = FindLoadedType("SongsOfConquest.Common.TroopReference");
                if (expectedType == null || value.GetType() != expectedType) return null;
                var toString = expectedType.GetMethod(
                    "ToString",
                    BindingFlags.Instance | BindingFlags.Public | BindingFlags.DeclaredOnly,
                    null,
                    Type.EmptyTypes,
                    null);
                if (toString == null || toString.DeclaringType != expectedType ||
                    toString.ReturnType != typeof(string))
                    return null;
                try
                {
                    var text = toString.Invoke(value, null) as string;
                    return string.IsNullOrWhiteSpace(text) ? null : text;
                }
                catch { return null; }
            }

            private static string ExactCommanderReferenceName(object value)
            {
                if (value == null) return null;
                var expectedType = FindLoadedType("SongsOfConquest.Common.CommanderReference");
                if (expectedType == null || value.GetType() != expectedType) return null;
                var name = TryMember(value, "Name") as string;
                return string.IsNullOrWhiteSpace(name) ? null : name;
            }

            private static string StableIdentifier(object value)
            {
                if (value == null) return null;
                if (value.GetType().IsEnum) return value.ToString();
                foreach (var member in new[] { "Name", "Id", "Key" })
                {
                    var nested = TryMember(value, member);
                    if (nested != null)
                    {
                        var text = Convert.ToString(nested);
                        if (!string.IsNullOrWhiteSpace(text)) return text;
                    }
                }
                var fallback = Convert.ToString(value);
                return string.IsNullOrWhiteSpace(fallback) ? null : fallback;
            }

            private static string RequireMetadataIdentifier(object target, string member, string label)
            {
                var value = GetMember(target, member);
                var identifier = StableIdentifier(value);
                if (string.IsNullOrWhiteSpace(identifier) ||
                    string.Equals(identifier, "Unknown", StringComparison.OrdinalIgnoreCase))
                {
                    throw new InvalidOperationException(label + " is unavailable or unknown");
                }
                return identifier;
            }

            private static List<string> StringList(object value)
            {
                var result = new List<string>();
                foreach (var item in Enumerate(value))
                {
                    if (item == null) continue;
                    var text = item.GetType().IsEnum ? item.ToString() : StableIdentifier(item);
                    if (!string.IsNullOrWhiteSpace(text)) result.Add(text);
                }
                return result;
            }

            private static bool TryPolicyVisibleEnumList(
                object value,
                string expectedTypeName,
                HashSet<string> allowedNames,
                out string[] result)
            {
                result = Array.Empty<string>();
                if (!(value is IEnumerable) || string.IsNullOrWhiteSpace(expectedTypeName)
                    || allowedNames == null)
                {
                    return false;
                }

                var names = new List<string>();
                foreach (var item in Enumerate(value))
                {
                    if (item == null)
                        return false;
                    var itemType = item.GetType();
                    if (!itemType.IsEnum ||
                        !string.Equals(itemType.FullName, expectedTypeName, StringComparison.Ordinal) ||
                        !Enum.IsDefined(itemType, item))
                    {
                        return false;
                    }
                    var name = Enum.GetName(itemType, item);
                    if (string.IsNullOrWhiteSpace(name) || !allowedNames.Contains(name))
                        return false;
                    names.Add(name);
                }
                result = names
                    .Distinct(StringComparer.Ordinal)
                    .OrderBy(name => name, StringComparer.Ordinal)
                    .ToArray();
                return true;
            }

            private static Dictionary<string, int> ReadEssenceValues(object wallet)
            {
                var result = new Dictionary<string, int>();
                if (wallet == null) return result;
                var method = GetCachedReflectionMethods(wallet.GetType(), "GetValue", 1)
                    .FirstOrDefault(m => m.GetParameters()[0].ParameterType.IsEnum);
                if (method == null) return result;
                var essenceType = method.GetParameters()[0].ParameterType;
                foreach (var enumValue in GetCachedEnumValues(essenceType))
                {
                    try
                    {
                        var amount = Convert.ToInt32(method.Invoke(wallet, new[] { enumValue }));
                        result[enumValue.ToString()] = amount;
                    }
                    catch { }
                }
                return result;
            }

            private static bool TryReadEssenceWalletValues(object wallet, out Dictionary<string, int> result)
            {
                result = new Dictionary<string, int>();
                if (wallet == null) return false;
                var method = GetCachedReflectionMethods(wallet.GetType(), "Amount", 1)
                    .FirstOrDefault(m => m.GetParameters()[0].ParameterType.IsEnum);
                if (method == null) return false;

                var essenceType = method.GetParameters()[0].ParameterType;
                foreach (var enumValue in GetCachedEnumValues(essenceType))
                {
                    try
                    {
                        var amount = Convert.ToInt32(method.Invoke(wallet, new[] { enumValue }));
                        if (amount < 0) return false;
                        result[enumValue.ToString()] = amount;
                    }
                    catch
                    {
                        result.Clear();
                        return false;
                    }
                }
                return result.Count > 0;
            }

            private static Dictionary<string, int> DictionaryStringInt(object value)
            {
                var result = new Dictionary<string, int>();
                if (!(value is IDictionary dictionary)) return result;
                foreach (DictionaryEntry entry in dictionary)
                {
                    if (entry.Key == null || entry.Value == null) continue;
                    try { result[entry.Key.ToString()] = Convert.ToInt32(entry.Value); }
                    catch { }
                }
                return result;
            }

            public object GetServerCommandProcessor()
            {
                var processor = TryMember(Commands, "CommandProcessor");
                if (processor == null) processor = TryMember(Commands, "_commandProcessor");
                return processor;
            }

            public object GetServerCommandDispatchQueue()
            {
                var processor = GetServerCommandProcessor();
                return processor == null ? null : TryMember(processor, "_commandDispatchQueue");
            }

            public DelegateSuppression SuppressCommandEvents()
            {
                return new DelegateSuppression(Commands);
            }

            public void ReplaceStateFrom(BattleFacadeHandle source, bool silent)
            {
                if (source == null) throw new ArgumentNullException(nameof(source));
                var sourceState = GetMember(source._facade, "State");
                Invoke(_facade, "ReplaceState", sourceState, silent);
            }

            public void ReplaceStateObject(object state, bool silent)
            {
                if (state == null) throw new ArgumentNullException(nameof(state));
                Invoke(_facade, "ReplaceState", state, silent);
            }

            public void SetBattleIdentifier(string battleIdentifier)
            {
                SetMember(State, "BattleIdentifier", battleIdentifier);
            }

            public int DisableBattleAi()
            {
                var changed = 0;
                foreach (var team in Enumerate(TryMember(Teams, "All")))
                {
                    if (team == null) continue;
                    var current = TryMember(team, "AiMode");
                    if (current == null || !current.GetType().IsEnum) continue;
                    object off;
                    try { off = Enum.Parse(current.GetType(), "Off", ignoreCase: true); }
                    catch { continue; }
                    if (Equals(current, off)) continue;
                    try
                    {
                        SetMember(team, "AiMode", off);
                        changed++;
                    }
                    catch { }
                }
                return changed;
            }

            public void RequireBattleAiOff()
            {
                var teams = Enumerate(TryMember(Teams, "All")).ToArray();
                if (teams.Length != 2 || teams.Any(team =>
                        !string.Equals(
                            Convert.ToString(GetMember(team, "AiMode")),
                            "Off",
                            StringComparison.Ordinal)))
                    throw new FixtureRuntimeException(
                        "fixture_setup_failed", "Fixture battle AI was not disabled for both teams.");
            }

            public void SetupFixtureQueue(object bacteriaLookup)
            {
                if (bacteriaLookup == null) throw new ArgumentNullException(nameof(bacteriaLookup));
                Invoke(Queue, "SetupInitialUnsortedQueue", _facade);
            }

            public void SortFixtureQueue(object bacteriaLookup)
            {
                if (bacteriaLookup == null) throw new ArgumentNullException(nameof(bacteriaLookup));
                Invoke(Queue, "SortOnInitiative", _facade, bacteriaLookup, 0, 0);
            }

            public void InvokeOnSetup()
            {
                object value;
                try { value = GetMember(_facade, "OnSetup"); }
                catch (Exception ex)
                {
                    throw new FixtureRuntimeException(
                        "runtime_binding_unavailable",
                        "Destination OnSetup delegate binding is unavailable.", ex);
                }
                if (value == null) return;
                if (!(value is Delegate callback))
                    throw new FixtureRuntimeException(
                        "runtime_binding_unavailable", "Destination OnSetup was not a delegate.");
                callback.DynamicInvoke();
            }

            public int[] TroopIds()
            {
                return Enumerate(TryMember(Troops, "All"))
                    .Select(troop => Convert.ToInt32(GetMember(troop, "Id")))
                    .ToArray();
            }

            public int[] CommanderIds()
            {
                return Enumerate(TryMember(Commanders, "All"))
                    .Select(commander => Convert.ToInt32(GetMember(commander, "Id")))
                    .ToArray();
            }

            public void RequireFixtureStateReadback(
                FixtureDescriptorRuntime descriptor,
                FixtureResolvedTeam[] expectedTeams)
            {
                if (!string.Equals(
                        Convert.ToString(GetMember(State, "BattleIdentifier")),
                        _battleManagerKey,
                        StringComparison.Ordinal) ||
                    Convert.ToInt32(GetMember(State, "InstanceRandomSeed")) !=
                        descriptor.BattleRandomSeed ||
                    !Equals(GetMember(State, "Location"), descriptor.BattleLocation) ||
                    Convert.ToBoolean(GetMember(State, "IsQuickBattle")) ||
                    Convert.ToBoolean(GetMember(State, "IsReplay")) ||
                    Convert.ToBoolean(GetMember(State, "IsCampaign")) ||
                    !string.Equals(Convert.ToString(GetMember(State, "GameMode")), "Battle", StringComparison.Ordinal) ||
                    !string.Equals(
                        Convert.ToString(GetMember(State, "BattleMode")),
                        descriptor.Mode["battle_mode"].Value<string>(),
                        StringComparison.Ordinal))
                    throw new FixtureRuntimeException(
                        "fixture_setup_failed", "Fixture battle/mode/seed/location readback failed.");

                RequireBattleAiOff();
                var actualTeams = new[]
                {
                    GetMember(Teams, "AttackingTeam"),
                    GetMember(Teams, "DefendingTeam")
                };
                var teamIds = new HashSet<int>();
                for (var index = 0; index < 2; index++)
                {
                    var teamId = Convert.ToInt32(GetMember(actualTeams[index], "Id"));
                    if (!teamIds.Add(teamId) ||
                        !string.Equals(
                            Convert.ToString(GetMember(actualTeams[index], "StoredName")),
                            expectedTeams[index].Name,
                            StringComparison.Ordinal) ||
                        Convert.ToInt32(GetMember(actualTeams[index], "FactionIndex")) !=
                            expectedTeams[index].FactionIndex)
                        throw new FixtureRuntimeException(
                            "fixture_setup_failed", "Fixture team identity/name/faction readback failed.");

                    var actualTroops = Enumerate(TryMember(Troops, "All"))
                        .Where(troop => Convert.ToInt32(GetMember(troop, "TeamId")) == teamId)
                        .OrderBy(troop => Convert.ToInt32(GetMember(troop, "Id")))
                        .ToArray();
                    var formations = actualTroops
                        .Select(troop => Convert.ToInt32(GetMember(troop, "FormationIndex")))
                        .ToArray();
                    if (!formations.SequenceEqual(expectedTeams[index].SpawnpointIds))
                        throw new FixtureRuntimeException(
                            "fixture_setup_failed", "Fixture formation readback failed.");
                    if (actualTroops.Length != expectedTeams[index].TroopFactionIndices.Length)
                        throw new FixtureRuntimeException(
                            "fixture_setup_failed", "Fixture troop-count readback failed.");
                    for (var troopIndex = 0; troopIndex < actualTroops.Length; troopIndex++)
                    {
                        var reference = GetMember(actualTroops[troopIndex], "Reference");
                        if (Convert.ToInt32(GetMember(reference, "FactionIndex")) !=
                                expectedTeams[index].TroopFactionIndices[troopIndex] ||
                            Convert.ToInt32(GetMember(reference, "UnitIndex")) !=
                                expectedTeams[index].TroopUnitIndices[troopIndex] ||
                            Convert.ToInt32(GetMember(reference, "Size")) !=
                                expectedTeams[index].TroopSizes[troopIndex] ||
                            !string.Equals(
                                Convert.ToString(GetMember(reference, "UpgradeType")),
                                expectedTeams[index].TroopUpgradeTypes[troopIndex],
                                StringComparison.Ordinal))
                        {
                            throw new FixtureRuntimeException(
                                "fixture_setup_failed",
                                "Fixture troop reference roundtrip readback failed.");
                        }
                    }
                }

                var actualCommanders = new[]
                {
                    GetMember(Commanders, "Attacker"),
                    GetMember(Commanders, "Defender")
                };
                for (var index = 0; index < 2; index++)
                {
                    var reference = GetMember(actualCommanders[index], "Reference");
                    if (!string.Equals(
                            Convert.ToString(GetMember(reference, "Name")),
                            expectedTeams[index].CommanderName,
                            StringComparison.Ordinal) ||
                        Convert.ToInt32(GetMember(actualCommanders[index], "TeamFactionIndex")) !=
                            expectedTeams[index].FactionIndex)
                        throw new FixtureRuntimeException(
                            "fixture_setup_failed", "Fixture commander readback failed.");
                }

                var currentTroopId = Convert.ToInt32(GetMember(Queue, "CurrentTroopId"));
                var currentTroop = Enumerate(TryMember(Troops, "All"))
                    .SingleOrDefault(troop => Convert.ToInt32(GetMember(troop, "Id")) == currentTroopId);
                if (currentTroop == null ||
                    !Convert.ToBoolean(GetMember(currentTroop, "HasGivenEssence")))
                    throw new FixtureRuntimeException(
                        "fixture_setup_failed", "Fixture did not reach normal first-decision essence state.");
                RequireNormalFixtureEssence(actualCommanders, currentTroop);
            }

            private static void RequireNormalFixtureEssence(
                object[] commanders,
                object currentTroop)
            {
                var currentCommanderId = Convert.ToInt32(GetMember(currentTroop, "CommanderId"));
                var troopIncome = ReadEssenceValues(GetMember(GetMember(currentTroop, "Stats"), "Essences"));
                foreach (var commander in commanders)
                {
                    var wallet = GetMember(commander, "EssenceWallet");
                    if (!TryReadEssenceWalletValues(wallet, out var actual))
                        throw new FixtureRuntimeException(
                            "fixture_setup_failed", "Fixture commander essence wallet was unreadable.");
                    var expected = ReadEssenceValues(
                        GetMember(GetMember(commander, "Stats"), "Essences"));
                    if (Convert.ToInt32(GetMember(commander, "Id")) == currentCommanderId)
                    {
                        foreach (var pair in troopIncome)
                            expected[pair.Key] = expected.TryGetValue(pair.Key, out var value)
                                ? value + pair.Value
                                : pair.Value;
                    }
                    foreach (var pair in actual)
                    {
                        var expectedValue = expected.TryGetValue(pair.Key, out var value) ? value : 0;
                        if (pair.Value != expectedValue)
                            throw new FixtureRuntimeException(
                                "fixture_setup_failed", "Fixture essence readback included non-normal values.");
                    }
                }
            }

            public FixtureAppliedRuntime ReadFixtureAppliedRuntime(
                FixtureResolvedTeam[] expectedTeams)
            {
                var teams = new[]
                {
                    GetMember(Teams, "AttackingTeam"),
                    GetMember(Teams, "DefendingTeam")
                };
                var teamIds = teams
                    .Select(team => Convert.ToInt32(GetMember(team, "Id")))
                    .ToArray();
                var teamTroops = teamIds.Select(teamId =>
                        Enumerate(TryMember(Troops, "All"))
                            .Where(troop =>
                                Convert.ToInt32(GetMember(troop, "TeamId")) == teamId)
                            .OrderBy(troop => Convert.ToInt32(GetMember(troop, "Id")))
                            .ToArray())
                    .ToArray();
                var commanders = new[]
                {
                    GetMember(Commanders, "Attacker"),
                    GetMember(Commanders, "Defender")
                };
                return new FixtureAppliedRuntime
                {
                    TeamIds = teamIds,
                    TeamNames = teams.Select(team => Convert.ToString(GetMember(team, "StoredName"))).ToArray(),
                    TeamFactions = teams.Select(team => Convert.ToInt32(GetMember(team, "FactionIndex"))).ToArray(),
                    CommanderNames = commanders.Select(commander => Convert.ToString(
                        GetMember(GetMember(commander, "Reference"), "Name"))).ToArray(),
                    TroopFactionIndices = teamTroops.Select(troops => troops.Select(troop =>
                        Convert.ToInt32(GetMember(GetMember(troop, "Reference"), "FactionIndex")))
                        .ToArray()).ToArray(),
                    FormationSpawnpoints = teamTroops.Select(troops => troops.Select(troop =>
                        Convert.ToInt32(GetMember(troop, "FormationIndex")))
                        .ToArray()).ToArray()
                };
            }

            public string Serialize() => Convert.ToString(Invoke(_facade, "Serialize"));
            public void Deserialize(string json) => Invoke(_facade, "Deserialize", json);

            public BacteriaSettleProbe ProbeBacteriaRuntimeForSettling()
            {
                if (_battleManager == null)
                    throw new InvalidOperationException(
                        "Cannot inspect bacteria settling state without a battle manager.");
                var system = Invoke(_battleManager, "GetBacteriaSystem", _battleManagerKey);
                if (system == null)
                    throw new InvalidOperationException(
                        "Could not resolve bacteria system for battle " + _battleManagerKey + ".");

                var changeSet = GetMember(system, "ChangeSet")
                    ?? throw new InvalidOperationException("Bacteria system ChangeSet is unavailable.");
                var dirty = NullableBool(GetMember(changeSet, "IsDirty"));
                var rebuild = NullableBool(GetMember(system, "IsFlaggedToRebuild"));
                if (!dirty.HasValue || !rebuild.HasValue)
                    throw new InvalidOperationException(
                        "Bacteria pending-state flags are not readable on this game build.");
                var pendingDestroyValue = GetMember(system, "_bacteriasToDestroy");
                if (pendingDestroyValue != null && !(pendingDestroyValue is ICollection))
                    throw new InvalidOperationException(
                        "Bacteria pending-destroy collection has an unsupported runtime shape.");
                var pendingDestroyCount = (pendingDestroyValue as ICollection)?.Count ?? 0;
                var pending = dirty.Value || rebuild.Value || pendingDestroyCount != 0;
                return new BacteriaSettleProbe
                {
                    Pending = pending,
                    ChangeSetDirty = dirty.Value,
                    FlaggedToRebuild = rebuild.Value,
                    PendingDestroyCount = pendingDestroyCount,
                    Snapshot = pending ? null : CaptureBacteriaRuntimeSnapshot()
                };
            }

            public BacteriaRuntimeSnapshot CaptureBacteriaRuntimeSnapshot()
            {
                if (_battleManager == null)
                    throw new InvalidOperationException("Cannot capture bacteria runtime without a battle manager.");

                var system = Invoke(_battleManager, "GetBacteriaSystem", _battleManagerKey);
                if (system == null)
                    throw new InvalidOperationException(
                        "Could not resolve bacteria system for battle " + _battleManagerKey + ".");

                var changeSet = GetMember(system, "ChangeSet")
                    ?? throw new InvalidOperationException("Bacteria system ChangeSet is unavailable.");
                var changeSetDirtyValue = NullableBool(GetMember(changeSet, "IsDirty"));
                var flaggedToRebuildValue = NullableBool(GetMember(system, "IsFlaggedToRebuild"));
                if (!changeSetDirtyValue.HasValue || !flaggedToRebuildValue.HasValue)
                    throw new InvalidOperationException(
                        "Bacteria pending-state flags are not readable on this game build.");
                var changeSetDirty = changeSetDirtyValue.Value;
                var flaggedToRebuild = flaggedToRebuildValue.Value;
                var pendingDestroyValue = GetMember(system, "_bacteriasToDestroy");
                if (pendingDestroyValue != null && !(pendingDestroyValue is ICollection))
                    throw new InvalidOperationException(
                        "Bacteria pending-destroy collection has an unsupported runtime shape.");
                var pendingDestroy = pendingDestroyValue as ICollection;
                if (changeSetDirty || flaggedToRebuild || (pendingDestroy != null && pendingDestroy.Count != 0))
                {
                    throw new InvalidOperationException(
                        "Refusing to snapshot unsettled bacteria runtime for " + _battleManagerKey +
                        ": change_set_dirty=" + changeSetDirty +
                        ", flagged_to_rebuild=" + flaggedToRebuild +
                        ", pending_destroy=" + (pendingDestroy?.Count ?? 0) + ".");
                }

                var highestChildIdField = FindRuntimeField(State.GetType(), "_highestChildId");
                if (highestChildIdField == null)
                    throw new MissingFieldException(State.GetType().FullName, "_highestChildId");

                var allModifiers = Invoke(system, "GetAllModifiers");
                if (!(allModifiers is IEnumerable))
                    throw new InvalidOperationException(
                        "Bacteria system did not expose its complete modifier-set collection.");
                var snapshot = new BacteriaRuntimeSnapshot
                {
                    HighestChildId = Convert.ToInt32(highestChildIdField.GetValue(State)),
                    ModifierSets = Enumerate(allModifiers).ToList()
                };

                var cache = GetBacteriaCache(system);
                foreach (DictionaryEntry entry in cache)
                {
                    if (entry.Value == null) continue;
                    var bacteriaId = Convert.ToInt32(entry.Key);
                    var bacteria = entry.Value;
                    var instance = new BacteriaInstanceRuntimeSnapshot
                    {
                        RuntimeTypeName = bacteria.GetType().AssemblyQualifiedName
                    };

                    foreach (var field in EnumerateRuntimeFields(bacteria.GetType()))
                    {
                        if (field.IsStatic || field.IsInitOnly) continue;
                        if (IsRuntimeScalar(field.FieldType))
                        {
                            instance.ScalarFields[RuntimeFieldKey(field)] = field.GetValue(bacteria);
                            continue;
                        }

                        if (field.Name == "_createdModifiers" || field.Name == "_appliedModifiers")
                        {
                            var values = field.GetValue(bacteria) as IEnumerable;
                            instance.ModifierLists[RuntimeFieldKey(field)] =
                                values == null ? Array.Empty<object>() : values.Cast<object>().ToArray();
                        }
                    }

                    var bacteriaReference = TryMember(bacteria, "BacteriaReference");
                    var duration = TryMember(bacteriaReference, "Duration");
                    if (duration != null)
                    {
                        instance.DurationType = TryMember(duration, "Type");
                        instance.DurationValue = Convert.ToInt32(TryMember(duration, "Duration"));
                        var expiredField = FindRuntimeField(duration.GetType(), "_hasExpired");
                        var dirtyField = FindRuntimeField(duration.GetType(), "_isDirty");
                        instance.DurationHasExpired = expiredField != null && Convert.ToBoolean(expiredField.GetValue(duration));
                        instance.DurationIsDirty = dirtyField != null && Convert.ToBoolean(dirtyField.GetValue(duration));
                    }

                    snapshot.Instances[bacteriaId] = instance;
                }

                snapshot.ImmutableFingerprint = BacteriaRuntimeFingerprint(snapshot);
                return snapshot;
            }

            public void RestoreBacteriaRuntimeSnapshot(BacteriaRuntimeSnapshot snapshot)
            {
                if (snapshot == null) throw new ArgumentNullException(nameof(snapshot));
                if (_battleManager == null)
                    throw new InvalidOperationException("Cannot restore bacteria runtime without a battle manager.");

                var system = Invoke(_battleManager, "GetBacteriaSystem", _battleManagerKey);
                if (system == null)
                    throw new InvalidOperationException(
                        "Could not resolve bacteria system for battle " + _battleManagerKey + ".");

                // BattleState JSON is only the persistent half of SoC's battle state.
                // BacteriaManager caches mutable runtime objects whose fields are not
                // serialized. Start from a clean cache so pooled simulation history
                // cannot leak across create/load_state operations, then overlay the
                // runtime cursor captured alongside the JSON snapshot.
                Invoke(system, "SetupSystem");
                var changeSet = TryMember(system, "ChangeSet");
                TryInvoke(changeSet, "Clear");
                Invoke(system, "Rebuild");
                TryInvoke(changeSet, "Clear");

                var cache = GetBacteriaCache(system);
                var currentIds = new HashSet<int>();
                foreach (DictionaryEntry entry in cache)
                    currentIds.Add(Convert.ToInt32(entry.Key));
                var expectedIds = new HashSet<int>(snapshot.Instances.Keys);
                if (!currentIds.SetEquals(expectedIds))
                {
                    throw new InvalidOperationException(
                        "Bacteria runtime restore cache mismatch for " + _battleManagerKey +
                        ": expected=[" + string.Join(",", expectedIds.OrderBy(x => x)) +
                        "], current=[" + string.Join(",", currentIds.OrderBy(x => x)) + "].");
                }

                foreach (var pair in snapshot.Instances)
                {
                    var bacteria = cache[pair.Key];
                    var saved = pair.Value;
                    if (bacteria == null)
                        throw new InvalidOperationException("Missing restored bacteria instance " + pair.Key + ".");
                    if (!string.Equals(
                        bacteria.GetType().AssemblyQualifiedName,
                        saved.RuntimeTypeName,
                        StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(
                            "Bacteria runtime type mismatch for id " + pair.Key +
                            ": expected " + saved.RuntimeTypeName +
                            ", got " + bacteria.GetType().AssemblyQualifiedName + ".");
                    }

                    foreach (var field in EnumerateRuntimeFields(bacteria.GetType()))
                    {
                        var key = RuntimeFieldKey(field);
                        if (!field.IsStatic && !field.IsInitOnly && saved.ScalarFields.TryGetValue(key, out var scalar))
                            field.SetValue(bacteria, scalar);

                        if (saved.ModifierLists.TryGetValue(key, out var modifiers))
                        {
                            var list = CreateListInstance(field.FieldType, field.Name);
                            foreach (var modifier in modifiers)
                                list.Add(modifier);
                            field.SetValue(bacteria, list);
                        }
                    }

                    var bacteriaReference = TryMember(bacteria, "BacteriaReference");
                    var duration = TryMember(bacteriaReference, "Duration");
                    if (duration != null && saved.DurationType != null)
                    {
                        SetMember(duration, "Type", saved.DurationType);
                        SetMember(duration, "Duration", saved.DurationValue);
                        var expiredField = FindRuntimeField(duration.GetType(), "_hasExpired");
                        var dirtyField = FindRuntimeField(duration.GetType(), "_isDirty");
                        expiredField?.SetValue(duration, saved.DurationHasExpired);
                        dirtyField?.SetValue(duration, saved.DurationIsDirty);
                    }
                }

                // Rebuild() necessarily materializes temporary modifier objects. They
                // are implementation artifacts of reconstruction, not part of the
                // snapshot. Remove them, restore SoC's own ModifierChangeSet snapshot,
                // then rewind the shared unique-ID allocator to its captured cursor.
                PurgeAllBacteriaModifiers(system);
                ApplyBacteriaModifierSnapshot(snapshot.ModifierSets);

                var highestChildIdField = FindRuntimeField(State.GetType(), "_highestChildId");
                if (highestChildIdField == null)
                    throw new MissingFieldException(State.GetType().FullName, "_highestChildId");
                highestChildIdField.SetValue(State, snapshot.HighestChildId);
                TryInvoke(changeSet, "Clear");
            }

            public void ClearBacteriaRuntimeForPool(string claimedBattleManagerKey)
            {
                if (_battleManager == null)
                    throw new InvalidOperationException(
                        "Cannot clear bacteria runtime without a BattleManager.");
                if (string.IsNullOrWhiteSpace(claimedBattleManagerKey) ||
                    !string.Equals(claimedBattleManagerKey, _battleManagerKey, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Pool cleanup key does not exactly match the facade's immutable BattleManager key.");
                }

                // Never derive this lookup from State.BattleIdentifier. Deserialize
                // copies the source identifier before creation has established the
                // simulation identifier, so a failed partial clone could otherwise
                // clear the rendered battle's runtime graph during cleanup.
                var system = Invoke(
                    _battleManager, "GetBacteriaSystem", claimedBattleManagerKey);
                if (system == null)
                    throw new InvalidOperationException(
                        "Could not resolve bacteria system for claimed simulation " +
                        claimedBattleManagerKey + ".");
                Invoke(system, "SetupSystem");
                var changeSet = GetMember(system, "ChangeSet")
                    ?? throw new InvalidOperationException(
                        "Claimed simulation bacteria ChangeSet is unavailable during pool cleanup.");
                Invoke(changeSet, "Clear");
            }

            private static IDictionary GetBacteriaCache(object system)
            {
                var managerField = FindRuntimeField(system.GetType(), "_bacteriaManager");
                var manager = managerField?.GetValue(system);
                if (manager == null)
                    throw new MissingFieldException(system.GetType().FullName, "_bacteriaManager");
                var cacheField = FindRuntimeField(manager.GetType(), "_cachedBacterias");
                var cache = cacheField?.GetValue(manager) as IDictionary;
                if (cache == null)
                    throw new MissingFieldException(manager.GetType().FullName, "_cachedBacterias");
                return cache;
            }

            private static IEnumerable<FieldInfo> EnumerateRuntimeFields(Type type)
            {
                for (var current = type; current != null && current != typeof(object); current = current.BaseType)
                {
                    foreach (var field in current.GetFields(
                        BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly))
                    {
                        yield return field;
                    }
                }
            }

            private static FieldInfo FindRuntimeField(Type type, string name)
            {
                return EnumerateRuntimeFields(type).FirstOrDefault(field => field.Name == name);
            }

            private static string RuntimeFieldKey(FieldInfo field)
            {
                return (field.DeclaringType?.FullName ?? "<unknown>") + "::" + field.Name;
            }

            private static bool IsRuntimeScalar(Type type)
            {
                return type.IsPrimitive || type.IsEnum || type == typeof(string) || type == typeof(decimal);
            }

            private static void PurgeAllBacteriaModifiers(object system)
            {
                foreach (var node in Enumerate(TryMember(system, "AllNodes")))
                {
                    var owner = TryMember(node, "Owner");
                    if (owner == null) continue;
                    TryInvoke(owner, "PurgeBacteriaModifiers");
                    var modifiers = TryMember(owner, "BacteriaModifiers") as IList;
                    modifiers?.Clear();
                }
            }

            public List<object> RebuildBacteriaRuntime()
            {
                if (_battleManager == null) return new List<object>();
                var system = Invoke(_battleManager, "GetBacteriaSystem", _battleManagerKey);
                if (system == null) return new List<object>();

                // Discard any pending runtime-only changes left by the branch being
                // rewound, then rebuild the graph/modifiers from the restored owners.
                var changeSet = TryMember(system, "ChangeSet");
                TryInvoke(changeSet, "Clear");
                Invoke(system, "Rebuild");
                return Enumerate(TryInvoke(system, "GetAllModifiers")).ToList();
            }

            public List<object> GetBacteriaModifierSnapshot()
            {
                if (_battleManager == null) return new List<object>();
                var system = Invoke(_battleManager, "GetBacteriaSystem", _battleManagerKey);
                return system == null
                    ? new List<object>()
                    : Enumerate(TryInvoke(system, "GetAllModifiers")).ToList();
            }

            public bool IsBacteriaChangeSetDirty()
            {
                if (_battleManager == null) return false;
                var system = TryInvoke(_battleManager, "GetBacteriaSystem", _battleManagerKey);
                var changeSet = TryMember(system, "ChangeSet");
                return NullableBool(TryMember(changeSet, "IsDirty")) ?? false;
            }

            public void ApplyBacteriaModifierSnapshot(IEnumerable<object> modifierSets)
            {
                if (modifierSets == null) return;
                var bacterias = GetMember(_facade, "Bacterias");
                foreach (var modifierSet in modifierSets)
                {
                    if (modifierSet == null) continue;
                    var typeName = Convert.ToString(GetMember(modifierSet, "TargetTypeName"));
                    var targetId = Convert.ToInt32(GetMember(modifierSet, "TargetId"));
                    var targetType = Type.GetType(typeName);
                    if (targetType == null)
                        throw new TypeLoadException("Could not resolve bacteria modifier target type: " + typeName);

                    var owner = Invoke(bacterias, "GetOwner", targetId, targetType);
                    if (owner == null)
                        throw new InvalidOperationException(
                            "Could not resolve bacteria modifier owner " + targetId + " (" + typeName + ").");

                    TryInvoke(owner, "PurgeBacteriaModifiers");
                    var modifiers = EnsureListMember(owner, "BacteriaModifiers");
                    modifiers.Clear();
                    foreach (var change in Enumerate(GetMember(modifierSet, "Changes")))
                    {
                        var changeType = Convert.ToString(GetMember(change, "ChangeType"));
                        if (!string.Equals(changeType, "Apply", StringComparison.Ordinal))
                            throw new InvalidOperationException(
                                "Unexpected non-Apply modifier change while restoring battle runtime: " + changeType);
                        modifiers.Add(GetMember(change, "Modifier"));
                    }
                    // ApplyAllModifiers is an extension method on BacteriaOwnerExtensions,
                    // not an instance member of CommanderState/TroopState/etc. Reflection
                    // over the owner therefore cannot invoke it directly. Mirror the
                    // extension exactly by applying every restored modifier to the owner.
                    foreach (var modifier in modifiers.Cast<object>().ToArray())
                    {
                        if (modifier != null)
                            Invoke(modifier, "Apply", owner);
                    }
                }
            }

            private static IList EnsureListMember(object target, string name)
            {
                var existing = TryMember(target, name) as IList;
                if (existing != null) return existing;

                var flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
                var property = target.GetType().GetProperty(name, flags);
                if (property != null && property.CanWrite)
                {
                    var created = CreateListInstance(property.PropertyType, name);
                    property.SetValue(target, created, null);
                    return created;
                }
                var field = target.GetType().GetField(name, flags);
                if (field != null)
                {
                    var created = CreateListInstance(field.FieldType, name);
                    field.SetValue(target, created);
                    return created;
                }
                throw new MissingMemberException(target.GetType().FullName, name);
            }

            private static IList CreateListInstance(Type declaredType, string memberName)
            {
                if (!declaredType.IsInterface && !declaredType.IsAbstract)
                {
                    var direct = Activator.CreateInstance(declaredType) as IList;
                    if (direct != null) return direct;
                }

                var elementType = declaredType.IsGenericType
                    ? declaredType.GetGenericArguments().FirstOrDefault()
                    : null;
                if (elementType != null)
                {
                    var concrete = typeof(List<>).MakeGenericType(elementType);
                    var list = Activator.CreateInstance(concrete) as IList;
                    if (list != null) return list;
                }

                throw new InvalidOperationException(
                    "Could not create list member " + memberName + " of type " + declaredType.FullName);
            }

            public bool TryGetCurrentTroop(out int troopId, out int teamId)
            {
                troopId = -1;
                teamId = -1;
                try
                {
                    var current = GetMember(Troops, "Current");
                    if (current == null) return false;
                    troopId = Convert.ToInt32(GetMember(current, "Id"));
                    teamId = Convert.ToInt32(GetMember(current, "TeamId"));
                    return troopId >= 0;
                }
                catch
                {
                    return false;
                }
            }

            public bool TryGetCurrentCommander(out int commanderId, out int teamId)
            {
                commanderId = -1;
                teamId = -1;
                try
                {
                    var current = GetMember(Commanders, "Current");
                    if (current == null) return false;
                    commanderId = Convert.ToInt32(GetMember(current, "Id"));
                    teamId = Convert.ToInt32(GetMember(current, "TeamId"));
                    return commanderId >= 0 && teamId >= 0;
                }
                catch
                {
                    return false;
                }
            }

            public string CurrentCommanderReferenceForTeam(int teamId)
            {
                if (!TryGetCurrentCommander(out var commanderId, out var commanderTeamId))
                    return null;
                if (commanderTeamId != teamId)
                    throw new InvalidOperationException(
                        "The current commander does not belong to the active team.");
                return OpaqueCommanderReferenceForInternalId(commanderId);
            }

            public string TeamRoleForInternalId(int teamId)
            {
                if (teamId == AttackingTeamId) return "attacker";
                if (teamId == DefendingTeamId) return "defender";
                throw new InvalidOperationException(
                    "A policy-visible team is outside the attacker/defender role binding.");
            }

            public bool CanMove(int troopId, Vector2Int destination)
                => Convert.ToBoolean(Invoke(Commands, "CanMove", troopId, destination));

            public void Move(int troopId, Vector2Int destination)
                => Invoke(Commands, "Move", troopId, destination);

            public bool CanAttack(int troopId, Vector2Int target)
                => Convert.ToBoolean(Invoke(Commands, "CanAttack", troopId, target));

            public void Attack(int troopId, Vector2Int target)
                => Invoke(Commands, "Attack", troopId, target);

            public bool CanEndTurn()
                => Convert.ToBoolean(Invoke(Commands, "CanEndTurn"));

            public void EndTurn()
                => Invoke(Commands, "EndTurn");

            public bool CanWait()
                => Convert.ToBoolean(Invoke(Commands, "CanWait"));

            public void Wait()
            {
                var requestType = FindLoadedType(WaitRequestTypeName)
                    ?? throw new TypeLoadException("Loaded game type not found: " + WaitRequestTypeName);
                var request = Activator.CreateInstance(requestType, new object[] { BattleIdentifier });
                if (request == null)
                    throw new InvalidOperationException("Could not construct WaitBattleTurnCommand.Request.");

                // The public common facade exposes CanWait() but no Wait() method.
                // ServerBattleCommandsFacade's protected ProcessRequest is the same
                // authoritative path used by its public semantic command methods.
                Invoke(Commands, "ProcessRequest", request);
            }


            public bool CanUseTroopAbility(int troopId, Vector2Int? target)
                => Convert.ToBoolean(Invoke(Commands, "CanUseTroopAbility", troopId, target));

            public int? GetCurrentTroopAbilityId(int troopId)
            {
                var utility = GetTroopAbilityUtility()
                    ?? throw new InvalidOperationException(
                        "Troop ability utility is unavailable for battle " + BattleIdentifier + ".");
                var troop = Invoke(Troops, "Get", troopId)
                    ?? throw new InvalidOperationException("Current troop " + troopId + " is unavailable.");
                var abilityType = Invoke(utility, "GetAbilityTypeForTroop", troop)
                    ?? throw new InvalidOperationException(
                        "Troop ability type is unavailable for current troop " + troopId + ".");
                var abilityId = NullableInt(abilityType)
                    ?? throw new InvalidOperationException(
                        "Troop ability type has no stable numeric identity for troop " + troopId + ".");
                var abilityName = StableIdentifier(abilityType);
                return string.Equals(abilityName, "None", StringComparison.Ordinal)
                    ? (int?)null
                    : abilityId;
            }

            public void UseTroopAbility(int troopId, Vector2Int? target)
                => Invoke(Commands, "UseTroopAbility", troopId, target);

            public bool CanCastSpell(int teamId, int spellId, List<Vector2Int> targets)
            {
                var spellType = GetSpellTypeValue(spellId);
                return Convert.ToBoolean(Invoke(Commands, "CanCastSpell", teamId, spellType, targets));
            }

            public void CastSpell(int teamId, int spellId, List<Vector2Int> targets)
            {
                var spellType = GetSpellTypeValue(spellId);
                Invoke(Commands, "CastSpell", teamId, spellType, targets);
            }

            public void AppendTroopAbilityActions(
                ActionEnumeration result,
                int troopId,
                string troopRef,
                int teamId,
                string teamRef)
            {
                if (_battleManager == null)
                {
                    result.IncompleteReasons.Add("troop_ability_metadata_unavailable");
                    return;
                }

                object abilityUtility;
                object troop;
                object abilityType;
                try
                {
                    abilityUtility = Invoke(_battleManager, "GetTroopAbilityUtility", BattleIdentifier);
                    troop = Invoke(Troops, "Get", troopId);
                    if (abilityUtility == null)
                        throw new InvalidOperationException("troop ability utility is unavailable");
                    if (troop == null)
                        throw new InvalidOperationException("current troop is unavailable");
                    abilityType = Invoke(abilityUtility, "GetAbilityTypeForTroop", troop);
                    if (abilityType == null)
                        throw new InvalidOperationException("current troop ability type is unavailable");
                }
                catch (Exception)
                {
                    result.IncompleteReasons.Add("troop_ability_metadata_unavailable");
                    return;
                }

                var abilityId = NullableInt(abilityType);
                var abilityName = StableIdentifier(abilityType);
                if (!abilityId.HasValue || string.IsNullOrWhiteSpace(abilityName))
                {
                    result.IncompleteReasons.Add("troop_ability_identity_unavailable");
                    return;
                }
                if (string.Equals(abilityName, "None", StringComparison.Ordinal))
                    return;

                var seenTargets = new HashSet<string>();
                try
                {
                    result.AbilityValidationCalls++;
                    if (CanUseTroopAbility(troopId, null))
                    {
                        result.Actions.Add(new
                        {
                            type = "use_troop_ability",
                            troop_ref = troopRef,
                            team_ref = teamRef,
                            ability_id = abilityId.Value,
                            ability = abilityName,
                            target = (object)null
                        });
                        seenTargets.Add("none");
                    }

                    var size = Size;
                    for (var y = 0; y < size.y; y++)
                    {
                        for (var x = 0; x < size.x; x++)
                        {
                            var point = new Vector2Int(x, y);
                            result.AbilityValidationCalls++;
                            if (!CanUseTroopAbility(troopId, point)) continue;
                            var key = x + ":" + y;
                            if (!seenTargets.Add(key)) continue;
                            result.Actions.Add(new
                            {
                                type = "use_troop_ability",
                                troop_ref = troopRef,
                                team_ref = teamRef,
                                ability_id = abilityId.Value,
                                ability = abilityName,
                                target = Point(point)
                            });
                        }
                    }
                }
                catch (Exception)
                {
                    result.IncompleteReasons.Add("troop_ability_validation_unavailable");
                }
            }

            public void AppendSpellActions(
                ActionEnumeration result,
                int teamId,
                string teamRef)
            {
                object currentCommander;
                try { currentCommander = GetMember(Commanders, "Current"); }
                catch (Exception)
                {
                    result.IncompleteReasons.Add("spell_commander_unavailable");
                    return;
                }
                if (currentCommander == null) return;
                var commanderId = FirstInt(currentCommander, "Id");
                var commanderTeamId = FirstInt(currentCommander, "TeamId", "TeamID");
                if (!commanderId.HasValue || !commanderTeamId.HasValue ||
                    commanderTeamId.Value != teamId)
                {
                    result.IncompleteReasons.Add("spell_commander_unavailable");
                    return;
                }
                var commanderRef = OpaqueCommanderReferenceForInternalId(commanderId.Value);

                List<object> definitions;
                try
                {
                    var rawDefinitions = Invoke(Spell, "GetAll");
                    if (!(rawDefinitions is IEnumerable))
                        throw new InvalidOperationException("spell definition collection is unavailable");
                    definitions = Enumerate(rawDefinitions).ToList();
                    if (definitions.Count == 0)
                        throw new InvalidOperationException("spell definition collection is empty");
                }
                catch (Exception)
                {
                    result.IncompleteReasons.Add("spell_definitions_unavailable");
                    return;
                }
                foreach (var definition in definitions)
                {
                    if (definition == null) continue;
                    result.SpellDefinitionsSeen++;
                    var spellId = FirstInt(definition, "Id");
                    if (!spellId.HasValue)
                    {
                        result.IncompleteReasons.Add("spell_identity_unavailable");
                        continue;
                    }

                    try
                    {
                        var spellType = GetSpellTypeValue(spellId.Value);
                        var spellName = Convert.ToString(spellType);
                        var tier = Invoke(definition, "GetHighestAvailableTier", currentCommander);
                        if (tier == null) continue;
                        if (!CanAffordSpell(currentCommander, definition)) continue;

                        var effectType = RequireMetadataIdentifier(tier, "EffectType", "spell effect type");
                        var targetType = RequireMetadataIdentifier(tier, "Target", "spell target type");
                        var targetCount = GetSpellTargetCount(tier, effectType);
                        if (targetCount < 0)
                        {
                            result.IncompleteReasons.Add("spell_target_count_invalid");
                            continue;
                        }

                        if (targetCount == 0)
                        {
                            var seen = new HashSet<string>();
                            var calls = 0;
                            TryAddSpellAction(
                                result, teamId, teamRef, commanderRef,
                                spellId.Value, spellName,
                                new List<Vector2Int>(), seen, ref calls);
                            continue;
                        }

                        // IMPORTANT: action_set must stay cheap. Do not search for a complete
                        // multi-target tuple here. The whole point of the factorized spell
                        // contract is that deeper target choices are resolved lazily only after
                        // the policy selects this spell.
                        var validationCalls = 0;
                        var candidateChecks = 0;
                        var initialCandidates = GetRawSpellTargetCandidates(
                            teamId, spellId.Value, tier, effectType, targetType, targetCount,
                            new List<Vector2Int>(), ref validationCalls, ref candidateChecks);
                        result.SpellValidationCalls += validationCalls;
                        result.SpellTargetCandidateChecks += candidateChecks;

                        if (initialCandidates.Count == 0) continue;

                        // Teleport's second target depends on the chosen source. Prune source
                        // anchors that have no legal destination. The source set is bounded by
                        // troop count, so this stays small while preserving a truly legal
                        // top-level spell mask.
                        if (effectType == "Teleport")
                        {
                            var sourceCount = initialCandidates.Count;
                            var processedSources = 0;
                            var viableSources = new List<Vector2Int>();
                            var searchNodes = 0;
                            foreach (var source in initialCandidates)
                            {
                                if (searchNodes >= MaxSpellTargetSearchNodes)
                                    break;
                                processedSources++;
                                var prefix = new List<Vector2Int> { source };
                                var localEnumeration = new ActionEnumeration();
                                var completion = TryFindSpellCompletion(
                                    teamId, spellId.Value, tier, effectType, targetType, targetCount,
                                    prefix, localEnumeration, ref searchNodes);
                                result.SpellValidationCalls += localEnumeration.SpellValidationCalls;
                                result.SpellTargetCandidateChecks += localEnumeration.SpellTargetCandidateChecks;
                                if (completion != null) viableSources.Add(source);
                            }
                            if (processedSources < sourceCount || searchNodes >= MaxSpellTargetSearchNodes)
                            {
                                result.IncompleteReasons.Add("spell_target_search_exhausted");
                                continue;
                            }
                            initialCandidates = viableSources;
                            if (initialCandidates.Count == 0) continue;
                        }

                        // For other multi-target spells the first-stage domain is independently
                        // generated by the game's targeting rules. If fewer distinct anchors
                        // exist than the spell requires, no completion can exist.
                        if (effectType != "Teleport" && targetCount > 1 &&
                            initialCandidates.Distinct().Count() < targetCount)
                            continue;

                        result.SpellActions.Add(new
                        {
                            type = "cast_spell_choice",
                            team_ref = teamRef,
                            commander_ref = commanderRef,
                            spell_id = spellId.Value,
                            spell = spellName,
                            targeting = new
                            {
                                mode = "factorized",
                                target_count = targetCount,
                                target_type = targetType,
                                effect_type = effectType,
                                initial_option_count = initialCandidates.Count
                            }
                        });
                    }
                    catch (Exception)
                    {
                        result.IncompleteReasons.Add("spell_validation_unavailable");
                    }
                }
            }

            public object BuildSpellTargetOptions(
                int teamId,
                int spellId,
                List<Vector2Int> selectedTargets)
            {
                var currentCommander = GetMember(Commanders, "Current");
                if (currentCommander == null)
                    throw new InvalidOperationException("No current commander is available for spell targeting.");
                var commanderId = FirstInt(currentCommander, "Id");
                var commanderTeamId = FirstInt(currentCommander, "TeamId", "TeamID");
                if (!commanderId.HasValue || !commanderTeamId.HasValue ||
                    commanderTeamId.Value != teamId)
                    throw new InvalidOperationException(
                        "The spell commander relation is unavailable or crosses teams.");

                var definition = FindSpellDefinition(spellId)
                    ?? throw new InvalidOperationException("Spell definition not found for id " + spellId + ".");
                var spellType = GetSpellTypeValue(spellId);
                var spellName = Convert.ToString(spellType);
                var tier = Invoke(definition, "GetHighestAvailableTier", currentCommander)
                    ?? throw new InvalidOperationException("Spell has no tier available to the current commander.");
                var effectType = RequireMetadataIdentifier(tier, "EffectType", "spell effect type");
                var targetType = RequireMetadataIdentifier(tier, "Target", "spell target type");
                var targetCount = GetSpellTargetCount(tier, effectType);
                if (selectedTargets.Count > targetCount)
                    throw new ArgumentException("Too many selected targets for " + spellName + ".");

                var validationCalls = 0;
                var candidateChecks = 0;
                var searchNodes = 0;
                bool canCast = false;
                var options = new List<Vector2Int>();
                bool searchComplete = true;

                if (selectedTargets.Count == targetCount)
                {
                    validationCalls++;
                    canCast = CanCastSpell(teamId, spellId, selectedTargets);
                }
                else
                {
                    var rawCandidates = GetRawSpellTargetCandidates(
                        teamId, spellId, tier, effectType, targetType, targetCount,
                        selectedTargets, ref validationCalls, ref candidateChecks);

                    // The raw generator already returns authoritative final-step
                    // options. For ordinary multi-target spells, each earlier anchor is
                    // independently player-valid, so exposing it directly avoids an
                    // O(board^2) "does this prefix have a completion?" scan. Teleport is
                    // the exception: a source troop can have no legal destination, so we
                    // prune those dead-end sources once at target index zero.
                    if (selectedTargets.Count == targetCount - 1 || effectType != "Teleport" || selectedTargets.Count > 0)
                    {
                        options.AddRange(rawCandidates);
                    }
                    else
                    {
                        foreach (var candidate in rawCandidates)
                        {
                            if (searchNodes >= MaxSpellTargetSearchNodes)
                            {
                                searchComplete = false;
                                break;
                            }
                            var prefix = new List<Vector2Int>(selectedTargets) { candidate };
                            var localEnumeration = new ActionEnumeration();
                            var completion = TryFindSpellCompletion(
                                teamId, spellId, tier, effectType, targetType, targetCount,
                                prefix, localEnumeration, ref searchNodes);
                            validationCalls += localEnumeration.SpellValidationCalls;
                            candidateChecks += localEnumeration.SpellTargetCandidateChecks;
                            if (completion != null) options.Add(candidate);
                        }
                    }
                }

                var hasActor = TryGetCurrentTroop(out var actorTroopId, out var actorTeamId);
                if (!hasActor || actorTeamId != teamId)
                    throw new InvalidOperationException(
                        "Spell targeting has no matching authoritative actor.");
                return new
                {
                    schema = SpellTargetWireSchema,
                    actor = new
                    {
                        troop_ref = OpaqueTroopReferenceForInternalId(actorTroopId),
                        team_ref = OpaqueTeamReferenceForInternalId(actorTeamId),
                        commander_ref = OpaqueCommanderReferenceForInternalId(commanderId.Value)
                    },
                    stale = false,
                    stale_reason = (string)null,
                    spell_id = spellId,
                    spell = spellName,
                    target_count = targetCount,
                    target_index = selectedTargets.Count,
                    target_type = targetType,
                    effect_type = effectType,
                    selected_targets = selectedTargets.Select(Point).ToList(),
                    complete = selectedTargets.Count == targetCount,
                    can_cast = canCast,
                    options_complete = searchComplete,
                    options = options.Select(Point).ToList(),
                    diagnostics = new
                    {
                        spell_validation_calls = validationCalls,
                        spell_target_candidate_checks = candidateChecks,
                        search_nodes = searchNodes
                    }
                };
            }

            private List<Vector2Int> TryFindSpellCompletion(
                int teamId,
                int spellId,
                object tier,
                string effectType,
                string targetType,
                int targetCount,
                List<Vector2Int> prefix,
                ActionEnumeration result,
                ref int searchNodes)
            {
                if (searchNodes >= MaxSpellTargetSearchNodes) return null;
                if (prefix.Count == targetCount)
                {
                    searchNodes++;
                    result.SpellValidationCalls++;
                    return CanCastSpell(teamId, spellId, prefix)
                        ? new List<Vector2Int>(prefix)
                        : null;
                }

                var validationCalls = 0;
                var candidateChecks = 0;
                var candidates = GetRawSpellTargetCandidates(
                    teamId, spellId, tier, effectType, targetType, targetCount,
                    prefix, ref validationCalls, ref candidateChecks);
                result.SpellValidationCalls += validationCalls;
                result.SpellTargetCandidateChecks += candidateChecks;

                foreach (var candidate in candidates)
                {
                    if (searchNodes >= MaxSpellTargetSearchNodes) return null;
                    var next = new List<Vector2Int>(prefix) { candidate };
                    var completion = TryFindSpellCompletion(
                        teamId, spellId, tier, effectType, targetType, targetCount,
                        next, result, ref searchNodes);
                    if (completion != null) return completion;
                }
                return null;
            }

            private List<Vector2Int> GetRawSpellTargetCandidates(
                int teamId,
                int spellId,
                object tier,
                string effectType,
                string targetType,
                int targetCount,
                List<Vector2Int> prefix,
                ref int validationCalls,
                ref int candidateChecks)
            {
                if (prefix.Count >= targetCount) return new List<Vector2Int>();

                List<Vector2Int> candidates;
                if (effectType == "Teleport")
                {
                    candidates = prefix.Count == 0
                        ? TeleportSourceCandidates(teamId, targetType)
                        : AllBoardPoints();
                }
                else
                {
                    candidates = SpellAnchorCandidates(spellId, tier, ref candidateChecks);
                }

                // Summon validation explicitly requires distinct selected anchor points.
                // Teleport also requires source and destination to differ.
                if (effectType == "Summon" || effectType == "Teleport")
                {
                    var selected = new HashSet<Vector2Int>(prefix);
                    candidates = candidates.Where(p => !selected.Contains(p)).ToList();
                }

                // The final factorized choice is a true legal-action mask: every
                // returned point completes a target list accepted by SoC.
                if (prefix.Count == targetCount - 1)
                {
                    var legal = new List<Vector2Int>();
                    foreach (var candidate in candidates)
                    {
                        var full = new List<Vector2Int>(prefix) { candidate };
                        validationCalls++;
                        if (CanCastSpell(teamId, spellId, full)) legal.Add(candidate);
                    }
                    return legal;
                }

                return candidates;
            }

            private List<Vector2Int> SpellAnchorCandidates(int spellId, object tier, ref int candidateChecks)
            {
                var handler = GetSpellHandler();
                var spellType = GetSpellTypeValue(spellId);
                var candidates = new List<Vector2Int>();
                foreach (var point in AllBoardPoints())
                {
                    candidateChecks++;
                    var targets = Invoke(handler, "GetTargetsForSpell", spellType, tier, point);
                    if (targets == null)
                        throw new InvalidOperationException(
                            "Spell target handler returned no target collection at " + point + ".");
                    if (CountEnumerable(targets) > 0) candidates.Add(point);
                }
                return candidates;
            }

            private List<Vector2Int> TeleportSourceCandidates(int teamId, string targetType)
            {
                var result = new List<Vector2Int>();
                var allTroops = GetMember(Troops, "All");
                if (!(allTroops is IEnumerable))
                    throw new InvalidOperationException("Troop collection is unavailable for teleport targeting.");
                foreach (var troop in Enumerate(allTroops))
                {
                    if (troop == null)
                        throw new InvalidOperationException("Troop collection contains a null entry.");
                    var stats = GetMember(troop, "Stats")
                        ?? throw new InvalidOperationException("Troop stats are unavailable for teleport targeting.");
                    var stackSize = NullableInt(GetMember(stats, "Size"))
                        ?? throw new InvalidOperationException("Troop stack size is unavailable for teleport targeting.");
                    if (stackSize <= 0) continue;
                    var point = NullablePoint(GetMember(troop, "Position"))
                        ?? throw new InvalidOperationException("Troop position is unavailable for teleport targeting.");
                    var troopTeam = NullableInt(GetMember(troop, "TeamId"))
                        ?? throw new InvalidOperationException("Troop team is unavailable for teleport targeting.");
                    if (targetType == "Friendly" && troopTeam != teamId) continue;
                    if (targetType == "Enemy" && troopTeam == teamId) continue;
                    result.Add(point);
                }
                return result;
            }

            private object GetSpellHandler()
            {
                if (_battleManager == null)
                    throw new InvalidOperationException("Battle manager is unavailable for spell targeting.");
                return Invoke(_battleManager, "GetSpellHandler", BattleIdentifier)
                    ?? throw new InvalidOperationException("Battle spell handler is unavailable.");
            }

            private object FindSpellDefinition(int spellId)
            {
                var rawDefinitions = Invoke(Spell, "GetAll");
                if (!(rawDefinitions is IEnumerable))
                    throw new InvalidOperationException("Spell definition collection is unavailable.");
                foreach (var definition in Enumerate(rawDefinitions))
                {
                    if (definition == null) continue;
                    if (FirstInt(definition, "Id") == spellId) return definition;
                }
                return null;
            }

            private bool CanAffordSpell(object commander, object definition)
            {
                var wallet = GetMember(commander, "EssenceWallet")
                    ?? throw new InvalidOperationException("Commander essence wallet is unavailable.");
                return Convert.ToBoolean(Invoke(wallet, "CanAffordToCast", definition, 1));
            }

            private int GetSpellTargetCount(object tier, string effectType)
            {
                if (Convert.ToBoolean(Invoke(tier, "IsCastedInstantly"))) return 0;
                if (effectType == "Teleport") return 2;
                return NullableInt(GetMember(tier, "AmountOfTargets"))
                    ?? throw new InvalidOperationException("Spell target count metadata is unavailable.");
            }

            private bool TryAddSpellAction(
                ActionEnumeration result,
                int teamId,
                string teamRef,
                string commanderRef,
                int spellId,
                string spellName,
                List<Vector2Int> targets,
                HashSet<string> seen,
                ref int spellCalls)
            {
                spellCalls++;
                result.SpellValidationCalls++;
                if (!CanCastSpell(teamId, spellId, targets)) return false;

                var key = string.Join(";", targets.Select(p => p.x + ":" + p.y));
                if (!seen.Add(key)) return true;
                result.Actions.Add(new
                {
                    type = "cast_spell",
                    team_ref = teamRef,
                    commander_ref = commanderRef,
                    spell_id = spellId,
                    spell = spellName,
                    targets = targets.Select(p => Point(p)).ToList()
                });
                return true;
            }

            private List<Vector2Int> AllBoardPoints()
            {
                var points = new List<Vector2Int>();
                var size = Size;
                for (var y = 0; y < size.y; y++)
                    for (var x = 0; x < size.x; x++)
                        points.Add(new Vector2Int(x, y));
                return points;
            }

            private object GetSpellTypeValue(int spellId)
            {
                var spellTypes = ResolveSpellTypesRuntimeType();
                if (!spellTypes.IsEnum)
                    throw new InvalidOperationException(
                        "Resolved CanCastSpell spell parameter is not an enum: " + spellTypes.FullName);
                return Enum.ToObject(spellTypes, spellId);
            }

            private Type ResolveSpellTypesRuntimeType()
            {
                if (_spellTypesRuntimeType != null) return _spellTypesRuntimeType;

                // Do not guess the fully-qualified SpellTypes name. Songs of Conquest
                // already exposes the exact runtime type in the semantic command
                // signature: CanCastSpell(int, SpellTypes, List<Vector2Int>). Reading
                // it from the loaded Commands object is robust even when that enum
                // lives in an assembly that has not otherwise been resolved by name.
                var commandType = Commands.GetType();
                var candidates = commandType
                    .GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                    .Where(m => m.Name == "CanCastSpell" || m.Name == "CastSpell")
                    .Where(m => m.GetParameters().Length == 3)
                    .OrderByDescending(m => m.Name == "CanCastSpell")
                    .ToArray();

                foreach (var method in candidates)
                {
                    var parameterType = method.GetParameters()[1].ParameterType;
                    if (parameterType == null) continue;
                    if (parameterType.IsEnum || parameterType.Name == "SpellTypes")
                    {
                        _spellTypesRuntimeType = parameterType;
                        return parameterType;
                    }
                }

                var signatures = candidates.Length == 0
                    ? "<none>"
                    : string.Join(", ", candidates.Select(m =>
                        m.Name + "(" + string.Join(", ", m.GetParameters().Select(p => p.ParameterType.FullName)) + ")"));
                throw new MissingMethodException(
                    commandType.FullName,
                    "Could not derive SpellTypes from CanCastSpell/CastSpell. Candidates: " + signatures);
            }

            private static int CountEnumerable(object value)
            {
                if (!(value is IEnumerable enumerable)) return 0;
                var count = 0;
                foreach (var _ in enumerable) count++;
                return count;
            }
        }
    }
}
