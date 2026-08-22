using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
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
    internal sealed class ReflectionSocGameAdapter : IGameAdapter
    {
        private const string BattleManagerTypeName = "SongsOfConquest.Common.Battle.IBattleManager";
        private const string GameTypeName = "Lavapotion.Networking.IGame";
        private const string ProjectContextTypeName = "Zenject.ProjectContext";
        private const string SceneContextTypeName = "Zenject.SceneContext";

        private readonly Dictionary<string, SnapshotRecord> _snapshots = new Dictionary<string, SnapshotRecord>();
        private readonly Dictionary<string, IsolatedSimulationRecord> _simulations =
            new Dictionary<string, IsolatedSimulationRecord>();

        private sealed class BacteriaRuntimeSnapshot
        {
            public int HighestChildId;
            public List<object> ModifierSets = new List<object>();
            public Dictionary<int, BacteriaInstanceRuntimeSnapshot> Instances =
                new Dictionary<int, BacteriaInstanceRuntimeSnapshot>();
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

        private sealed class BattleStartUnitsSnapshot
        {
            public bool Complete;
            public Dictionary<int, int> UnitsByTroopId = new Dictionary<int, int>();
            public Dictionary<int, int> TeamByTroopId = new Dictionary<int, int>();
        }

        private sealed class SnapshotRecord
        {
            public string BattleIdentifier;
            public string SimulationId;
            public string StateHash;
            public string Serialized;
            public UnityEngine.Random.State UnityRandomState;
            public BacteriaRuntimeSnapshot SimulationBacteriaRuntime;
        }

        private sealed class IsolatedSimulationRecord
        {
            public string SimulationId;
            public string SourceBattleIdentifier;
            public string SourceStateHash;
            public BattleFacadeHandle Battle;
            public UnityEngine.Random.State UnityRandomState;
            public DateTime CreatedUtc;
            public object SimulationContext;
            public object ParentServerContext;
            public bool ContextDetachedFromParentTicks;
            public object SimulationTickableManager;
            public bool ContextRemovedFromTickableManager;
            public bool ContextRemovedFromLateTickableManager;
            public bool BattlefieldUnclaimed;
            public long SuppressedClientDispatchMessages;
            public int LastSuppressedClientDispatchMessages;
            public string LastStepImmediateSerialized;
            public string LastStepImmediateStateHash;
            public DateTime LastStepUtc;
        }

        private sealed class ObservationCapture
        {
            public object Observation;
            public string Serialized;
            public string StateHash;
            public int MaterializationPasses;
            public bool StateChangedDuringMaterialization;
            public string[] StateHashes;
        }

        private object _game;
        private object _serverBattleManager;
        private object _clientBattleManager;
        private Type _battleManagerType;
        private string _lastBindingError;

        public object Capabilities()
        {
            var binding = TryGetBattle(out var battle, out var error);
            if (!binding)
            {
                return new
                {
                    game_bound = false,
                    live_battle = false,
                    battle_reset = false,
                    battle_status = false,
                    battle_observe = false,
                    battle_observe_raw = false,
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
                    battle_sim_branch_step = false,
                    battle_sim_metrics = false,
                    simulation_qualification = false,
                    search_ready = false,
                    deterministic_replay = false,
                    live_restore_renderer_safe = false,
                    observation_schema = "soc-battle/0.5.1",
                    raw_observation_schema = "soc-battle-raw/1",
                    action_schema = "soc-actions/0.4.2-factorized1",
                    action_surface_complete = false,
                    spell_action_encoding = "factorized",
                    supported_action_types = Array.Empty<string>(),
                    adapter = "reflection-v0.5.1.1",
                    binding_error = error ?? _lastBindingError
                };
            }

            return new
            {
                game_bound = true,
                live_battle = true,
                battle_reset = false,
                battle_status = true,
                battle_observe = true,
                battle_observe_raw = true,
                battle_action_set = true,
                battle_spell_target_options = true,
                battle_resolve_spell_choice = true,
                battle_legal_actions = true,
                battle_step = true,
                battle_state_restore = true,
                battle_state_release = true,
                atomic_branch_step = true,
                branch_determinism_test = true,
                rng_state_restore = true,
                deterministic_replay = false,
                deterministic_replay_status = "isolated_backend_runtime_qualification_required",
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
                battle_sim_branch_step = true,
                battle_sim_metrics = true,
                simulation_qualification = true,
                simulation_qualification_command = "soc-rl sim-qualify",
                isolated_simulation_context_freezing = true,
                isolated_simulation_context_freezing_scope = "parent-subcontext+zenject-tickable-manager",
                isolated_simulation_step_settling = true,
                isolated_simulation_step_settling_scope = "reactive-system-manager-tick+late-tick-until-stable",
                isolated_simulation_client_dispatch_suppression = true,
                isolated_simulation_client_dispatch_suppression_scope = "truncate-server-dispatch-queues-to-pre-step-baseline",
                isolated_simulation_drift_diagnostics = true,
                search_ready = false,
                search_ready_status = "runtime_qualification_required",
                live_restore_renderer_safe = false,
                simulation_backend = "claimed-server-battle-container",
                observation_schema = "soc-battle/0.5.1",
                raw_observation_schema = "soc-battle-raw/1",
                action_schema = "soc-actions/0.4.2-factorized1",
                action_surface_complete = true,
                spell_action_encoding = "factorized",
                supported_action_types = new[] { "move", "attack", "wait", "end_turn", "cast_spell", "use_troop_ability" },
                adapter = "reflection-v0.5.1.1",
                battle_identifier = battle.BattleIdentifier
            };
        }

        public object HandleBattleRequest(string method, JObject parameters)
        {
            switch (method)
            {
                case "battle.status":
                    return Status();
                case "battle.observe":
                    return Observe();
                case "battle.observe_raw":
                    return ObserveRaw();
                case "battle.action_set":
                    return ActionSet();
                case "battle.spell_target_options":
                    return SpellTargetOptions(parameters);
                case "battle.resolve_spell_choice":
                    return ResolveSpellChoice(parameters);
                case "battle.save_state":
                    return SaveState(parameters);
                case "battle.load_state":
                    return LoadState(parameters);
                case "battle.release_state":
                    return ReleaseState(parameters);
                case "battle.legal_actions":
                    return LegalActions();
                case "battle.step":
                    return Step(parameters);
                case "battle.branch_step":
                    return BranchStep(parameters);
                case "battle.sim_probe":
                    return SimulationProbe();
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
                case "battle.sim.drift_diagnostics":
                    return SimulationDriftDiagnostics(parameters);
                case "battle.sim.action_set":
                    return SimulationActionSet(parameters);
                case "battle.sim.spell_target_options":
                    return SimulationSpellTargetOptions(parameters);
                case "battle.sim.resolve_spell_choice":
                    return SimulationResolveSpellChoice(parameters);
                case "battle.sim.step":
                    return SimulationStep(parameters);
                case "battle.sim.save_state":
                    return SimulationSaveState(parameters);
                case "battle.sim.load_state":
                    return SimulationLoadState(parameters);
                case "battle.sim.release_state":
                    return SimulationReleaseState(parameters);
                case "battle.sim.branch_step":
                    return SimulationBranchStep(parameters);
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
            ResolveGameAndBattleManagers();
            var source = RequireBattle();
            var sourceSerialized = source.Serialize();
            var sourceHash = Sha256(sourceSerialized);
            var sourceBacteriaRuntime = source.CaptureBacteriaRuntimeSnapshot();
            var sourceBattleStartUnits = source.CaptureBattleStartUnits();
            var sourceRandomState = UnityEngine.Random.state;
            var requestedId = parameters?["simulation_id"]?.Value<string>();
            var simulationId = string.IsNullOrWhiteSpace(requestedId)
                ? "socrl-sim-" + Guid.NewGuid().ToString("N").Substring(0, 12)
                : requestedId.Trim();

            if (_simulations.ContainsKey(simulationId))
                throw new InvalidOperationException("Simulation already exists: " + simulationId);

            var canClaim = Convert.ToBoolean(Invoke(_serverBattleManager, "CanClaimBattlefield", simulationId));
            if (!canClaim)
            {
                UnityEngine.Random.state = sourceRandomState;
                return new
                {
                    schema = "soc-isolated-sim-create/0.4.4",
                    created = false,
                    simulation_id = simulationId,
                    reason = "no_spare_battlefield",
                    source_battle_identifier = source.BattleIdentifier,
                    source_state_hash = sourceHash,
                    active_simulations = _simulations.Count
                };
            }

            object simulationContext = null;
            object parentServerContext = null;
            object simulationTickableManager = null;
            var contextDetached = false;
            var removedFromTickableManager = false;
            var removedFromLateTickableManager = false;
            Invoke(_serverBattleManager, "ClaimBattlefield", simulationId);
            try
            {
                var simulationContainer = Invoke(_serverBattleManager, "GetContainer", simulationId);
                simulationContext = ProbeTryMember(simulationContainer, "Context");
                var server = ProbeTryMember(_game, "server");
                parentServerContext = ProbeTryMember(server, "Context");
                if (simulationContext == null || parentServerContext == null)
                    throw new InvalidOperationException(
                        "Claimed isolated simulation did not expose both its Context and the parent server Context.");
                contextDetached = DetachSubContext(parentServerContext, simulationContext);
                if (!contextDetached)
                    throw new InvalidOperationException(
                        "Could not detach isolated simulation Context from parent server sub-context ticks. " +
                        "Search simulations must not advance on Unity frames between RPC calls.");

                // Context.Initialize() also registers every Context directly with the
                // project-level Zenject TickableManager (Add + AddLate). Removing only
                // the parent _subContexts entry therefore does NOT freeze the context.
                // Pending reactive work can wake up on the next Unity frame after an
                // action. Remove both registrations for the lifetime of the simulation.
                simulationTickableManager = GetContextTickableManager(simulationContext);
                if (simulationTickableManager == null)
                    throw new InvalidOperationException(
                        "Could not resolve the isolated simulation Context TickableManager.");
                removedFromTickableManager = RemoveContextTickRegistration(
                    simulationTickableManager, simulationContext, late: false);
                removedFromLateTickableManager = RemoveContextTickRegistration(
                    simulationTickableManager, simulationContext, late: true);
                if (!removedFromTickableManager || !removedFromLateTickableManager)
                    throw new InvalidOperationException(
                        "Could not remove isolated simulation Context from both Zenject Tick and LateTick lists.");

                var serverFacade = Invoke(_serverBattleManager, "GetServerFacade", simulationId);
                if (serverFacade == null)
                    throw new InvalidOperationException(
                        "BattleManager claimed " + simulationId + " but returned no server facade.");

                var simulation = new BattleFacadeHandle(serverFacade, _serverBattleManager, sourceBattleStartUnits);
                simulation.Deserialize(sourceSerialized);

                // Deserialize copies the source battle identifier as part of the JSON.
                // The simulation MUST use its claimed manager key so every command
                // resolves back to this isolated container rather than the live battle.
                simulation.SetBattleIdentifier(simulationId);
                var disabledAiTeams = simulation.DisableBattleAi();
                simulation.RestoreBacteriaRuntimeSnapshot(sourceBacteriaRuntime);

                var clonedSerialized = simulation.Serialize();
                var clonedHash = Sha256(clonedSerialized);
                var record = new IsolatedSimulationRecord
                {
                    SimulationId = simulationId,
                    SourceBattleIdentifier = source.BattleIdentifier,
                    SourceStateHash = sourceHash,
                    Battle = simulation,
                    UnityRandomState = sourceRandomState,
                    CreatedUtc = DateTime.UtcNow,
                    SimulationContext = simulationContext,
                    ParentServerContext = parentServerContext,
                    ContextDetachedFromParentTicks = contextDetached,
                    SimulationTickableManager = simulationTickableManager,
                    ContextRemovedFromTickableManager = removedFromTickableManager,
                    ContextRemovedFromLateTickableManager = removedFromLateTickableManager
                };
                _simulations.Add(simulationId, record);

                // Creating a server-only simulation must not mutate the source battle.
                var sourceAfterHash = Sha256(source.Serialize());
                if (!string.Equals(sourceHash, sourceAfterHash, StringComparison.Ordinal))
                {
                    _simulations.Remove(simulationId);
                    if (removedFromTickableManager)
                    {
                        try { RestoreContextTickRegistration(simulationTickableManager, simulationContext, late: false); } catch { }
                        removedFromTickableManager = false;
                    }
                    if (removedFromLateTickableManager)
                    {
                        try { RestoreContextTickRegistration(simulationTickableManager, simulationContext, late: true); } catch { }
                        removedFromLateTickableManager = false;
                    }
                    if (contextDetached)
                    {
                        try { AttachSubContext(parentServerContext, simulationContext); } catch { }
                        contextDetached = false;
                    }
                    try { Invoke(_serverBattleManager, "UnclaimBattlefield", simulationId); } catch { }
                    throw new InvalidOperationException(
                        "Isolated simulation creation changed the live source battle: before=" +
                        sourceHash + ", after=" + sourceAfterHash + ".");
                }

                UnityEngine.Random.state = sourceRandomState;
                return new
                {
                    schema = "soc-isolated-sim-create/0.4.4",
                    created = true,
                    simulation_id = simulationId,
                    simulation_battle_identifier = simulation.BattleIdentifier,
                    source_battle_identifier = source.BattleIdentifier,
                    source_state_hash = sourceHash,
                    simulation_state_hash = clonedHash,
                    source_unchanged = true,
                    ai_disabled_teams = disabledAiTeams,
                    server_only = true,
                    renderer_attached = false,
                    context_frozen = contextDetached && removedFromTickableManager && removedFromLateTickableManager,
                    parent_subcontext_detached = contextDetached,
                    zenject_tick_detached = removedFromTickableManager,
                    zenject_late_tick_detached = removedFromLateTickableManager,
                    simulation_backend = "claimed-server-battle-container"
                };
            }
            catch
            {
                UnityEngine.Random.state = sourceRandomState;
                if (removedFromTickableManager)
                {
                    try { RestoreContextTickRegistration(simulationTickableManager, simulationContext, late: false); } catch { }
                }
                if (removedFromLateTickableManager)
                {
                    try { RestoreContextTickRegistration(simulationTickableManager, simulationContext, late: true); } catch { }
                }
                if (contextDetached)
                {
                    try { AttachSubContext(parentServerContext, simulationContext); } catch { }
                }
                try { Invoke(_serverBattleManager, "UnclaimBattlefield", simulationId); } catch { }
                UnityEngine.Random.state = sourceRandomState;
                throw;
            }
        }

        private object DestroyIsolatedSimulation(JObject parameters)
        {
            var simulationId = RequireSimulationId(parameters);
            if (!_simulations.TryGetValue(simulationId, out var record))
            {
                return new
                {
                    schema = "soc-isolated-sim-destroy/0.4.4",
                    simulation_id = simulationId,
                    destroyed = false,
                    reason = "not_found"
                };
            }

            var source = TryGetBattle(out var live, out _) ? live : null;
            var sourceBefore = source == null ? null : Sha256(source.Serialize());

            // Keep ownership records intact until the pooled battlefield has actually
            // been returned successfully. If re-registration/unclaim throws, callers
            // can retry destroy instead of losing the only handle to a live resource.
            var ownedSnapshots = _snapshots
                .Where(kv => string.Equals(kv.Value.SimulationId, simulationId, StringComparison.Ordinal))
                .Select(kv => kv.Key)
                .ToArray();

            var processRandom = UnityEngine.Random.state;
            try
            {
                // Return the battlefield to SoC while its Context is still frozen.
                // Re-enabling frame ticks before BattleFacade.Clear() can let queued
                // simulation work escape during destruction. If unclaim succeeds but
                // restoring registrations fails, keep the record so destroy can retry.
                if (!record.BattlefieldUnclaimed)
                {
                    try
                    {
                        // SoC reuses claimed battle containers. Clear nonserialized
                        // BacteriaManager cache state before returning this one to the
                        // pool so the next simulation cannot inherit branch history.
                        record.Battle.ClearBacteriaRuntimeForPool();
                        Invoke(_serverBattleManager, "UnclaimBattlefield", simulationId);
                        record.BattlefieldUnclaimed = true;
                    }
                    catch (Exception ex)
                    {
                        var root = Unwrap(ex);
                        throw new InvalidOperationException(
                            "Failed to unclaim isolated simulation battlefield " + simulationId + ": " +
                            root.GetType().Name + ": " + root.Message, root);
                    }
                }

                if (record.ContextRemovedFromTickableManager)
                {
                    RestoreContextTickRegistration(record.SimulationTickableManager, record.SimulationContext, late: false);
                    record.ContextRemovedFromTickableManager = false;
                }
                if (record.ContextRemovedFromLateTickableManager)
                {
                    RestoreContextTickRegistration(record.SimulationTickableManager, record.SimulationContext, late: true);
                    record.ContextRemovedFromLateTickableManager = false;
                }
                if (record.ContextDetachedFromParentTicks)
                {
                    if (!AttachSubContext(record.ParentServerContext, record.SimulationContext))
                        throw new InvalidOperationException(
                            "Could not reattach isolated simulation Context after returning its battlefield to SoC.");
                    record.ContextDetachedFromParentTicks = false;
                }

                foreach (var snapshotId in ownedSnapshots)
                    _snapshots.Remove(snapshotId);
                _simulations.Remove(simulationId);
            }
            finally
            {
                UnityEngine.Random.state = processRandom;
            }
            var sourceAfter = source == null ? null : Sha256(source.Serialize());
            return new
            {
                schema = "soc-isolated-sim-destroy/0.4.4",
                simulation_id = simulationId,
                destroyed = true,
                released_snapshots = ownedSnapshots.Length,
                source_unchanged = sourceBefore == null || sourceBefore == sourceAfter
            };
        }

        private object ListIsolatedSimulations()
        {
            return new
            {
                schema = "soc-isolated-sim-list/0.4.4",
                count = _simulations.Count,
                simulations = _simulations.Values
                    .OrderBy(x => x.CreatedUtc)
                    .Select(x => new
                    {
                        simulation_id = x.SimulationId,
                        source_battle_identifier = x.SourceBattleIdentifier,
                        source_state_hash = x.SourceStateHash,
                        state_hash = Sha256(x.Battle.Serialize()),
                        active = x.Battle.IsBattleActive,
                        finalized = x.Battle.IsBattleFinalized,
                        context_frozen = x.ContextDetachedFromParentTicks && x.ContextRemovedFromTickableManager && x.ContextRemovedFromLateTickableManager,
                        parent_subcontext_detached = x.ContextDetachedFromParentTicks,
                        zenject_tick_detached = x.ContextRemovedFromTickableManager,
                        zenject_late_tick_detached = x.ContextRemovedFromLateTickableManager,
                        suppressed_client_dispatch_messages = x.SuppressedClientDispatchMessages,
                        last_suppressed_client_dispatch_messages = x.LastSuppressedClientDispatchMessages,
                        created_utc = x.CreatedUtc.ToString("O")
                    })
                    .ToArray()
            };
        }

        private object SimulationMetrics()
        {
            ResolveGameAndBattleManagers();
            var process = System.Diagnostics.Process.GetCurrentProcess();
            try { process.Refresh(); } catch { }

            var simulationSnapshotCount = _snapshots.Values.Count(x => !string.IsNullOrWhiteSpace(x.SimulationId));
            var liveSnapshotCount = _snapshots.Count - simulationSnapshotCount;
            var activeBattleCount = 0;
            try
            {
                foreach (var _ in ProbeEnumerate(ProbeTryMember(_serverBattleManager, "AllActiveBattles")))
                    activeBattleCount++;
            }
            catch { }

            return new
            {
                schema = "soc-sim-metrics/0.4.5",
                simulation_count = _simulations.Count,
                frozen_simulation_count = _simulations.Values.Count(x =>
                    x.ContextDetachedFromParentTicks &&
                    x.ContextRemovedFromTickableManager &&
                    x.ContextRemovedFromLateTickableManager),
                snapshot_count = _snapshots.Count,
                simulation_snapshot_count = simulationSnapshotCount,
                live_snapshot_count = liveSnapshotCount,
                active_battle_count = activeBattleCount,
                suppressed_client_dispatch_messages_total = _simulations.Values.Sum(x => x.SuppressedClientDispatchMessages),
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

        private static long SafeProcessMetric(Func<long> getter)
        {
            try { return getter(); }
            catch { return -1L; }
        }

        private object SimulationStatus(JObject parameters)
        {
            return Status(RequireSimulation(parameters).Battle);
        }

        private object SimulationObserve(JObject parameters)
        {
            return Observe(RequireSimulation(parameters).Battle);
        }

        private object SimulationObserveRaw(JObject parameters)
        {
            return ObserveRaw(RequireSimulation(parameters).Battle);
        }

        private object SimulationActionSet(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return WithSimulationReadOnlyRandom(record, () => ActionSet(record.Battle));
        }

        private object SimulationSpellTargetOptions(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return WithSimulationReadOnlyRandom(record, () => SpellTargetOptions(record.Battle, parameters));
        }

        private object SimulationResolveSpellChoice(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return WithSimulationReadOnlyRandom(record, () => ResolveSpellChoice(record.Battle, parameters));
        }

        private object SimulationStep(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            return WithSimulationNetworkIsolation(record, () =>
                WithSimulationRandom(record, () =>
                {
                    ObservationCapture returnedCapture = null;
                    var result = Step(
                        record.Battle,
                        parameters,
                        () => SettleSimulationAfterAction(record),
                        capture => returnedCapture = capture);
                    if (returnedCapture == null)
                        throw new InvalidOperationException("Simulation step returned without an observation capture.");

                    // Preserve exactly the same authoritative snapshot whose hash is
                    // embedded in the returned observation. The next RPC may run on a
                    // later Unity frame; reconstructing this A-side snapshot afterward
                    // would hide an observation/hash coherence bug.
                    record.LastStepImmediateSerialized = returnedCapture.Serialized;
                    record.LastStepImmediateStateHash = returnedCapture.StateHash;
                    record.LastStepUtc = DateTime.UtcNow;
                    return result;
                }));
        }

        private object SimulationDriftDiagnostics(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            var currentSerialized = record.Battle.Serialize();
            var currentHash = Sha256(currentSerialized);
            var immediateSerialized = record.LastStepImmediateSerialized;
            var immediateHash = record.LastStepImmediateStateHash;

            return new
            {
                schema = "soc-sim-drift-diagnostics/0.4.5.8",
                simulation_id = record.SimulationId,
                immediate_state_hash = immediateHash,
                current_state_hash = currentHash,
                drifted = !string.IsNullOrWhiteSpace(immediateHash) &&
                          !string.Equals(immediateHash, currentHash, StringComparison.Ordinal),
                immediate_state = string.IsNullOrWhiteSpace(immediateSerialized)
                    ? null
                    : ParseJsonOrString(immediateSerialized),
                current_state = ParseJsonOrString(currentSerialized),
                runtime = SimulationRuntimeDiagnostics(record),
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
            var record = RequireSimulation(parameters);
            var battle = record.Battle;
            var serialized = battle.Serialize();
            var stateHash = Sha256(serialized);
            var snapshotId = "sim-" + stateHash.Substring(0, 16) + "-" +
                             Guid.NewGuid().ToString("N").Substring(0, 8);
            _snapshots[snapshotId] = new SnapshotRecord
            {
                BattleIdentifier = battle.BattleIdentifier,
                SimulationId = record.SimulationId,
                StateHash = stateHash,
                Serialized = serialized,
                UnityRandomState = record.UnityRandomState,
                SimulationBacteriaRuntime = battle.CaptureBacteriaRuntimeSnapshot()
            };

            var includePayload = parameters?["include_payload"]?.Value<bool>() ?? false;
            return new
            {
                snapshot_id = snapshotId,
                simulation_id = record.SimulationId,
                state_hash = stateHash,
                payload = includePayload ? ParseJsonOrString(serialized) : null,
                battle_identifier = battle.BattleIdentifier,
                instance_random_seed = battle.InstanceRandomSeed
            };
        }

        private object SimulationLoadState(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            var snapshotId = parameters?["snapshot_id"]?.Value<string>();
            if (string.IsNullOrWhiteSpace(snapshotId))
                throw new ArgumentException("battle.sim.load_state requires snapshot_id");
            if (!_snapshots.TryGetValue(snapshotId, out var snapshot))
                throw new KeyNotFoundException("Unknown snapshot_id: " + snapshotId);
            if (!string.Equals(snapshot.SimulationId, record.SimulationId, StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "Snapshot " + snapshotId + " belongs to simulation " +
                    (snapshot.SimulationId ?? "<live>") + ", not " + record.SimulationId + ".");

            RestoreSimulationSnapshot(record, snapshot);
            return Observe(record.Battle);
        }

        private object SimulationReleaseState(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            var snapshotId = parameters?["snapshot_id"]?.Value<string>();
            if (string.IsNullOrWhiteSpace(snapshotId))
                throw new ArgumentException("battle.sim.release_state requires snapshot_id");
            if (!_snapshots.TryGetValue(snapshotId, out var snapshot))
            {
                return new
                {
                    snapshot_id = snapshotId,
                    simulation_id = record.SimulationId,
                    released = false
                };
            }
            if (!string.Equals(snapshot.SimulationId, record.SimulationId, StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "Snapshot " + snapshotId + " belongs to simulation " +
                    (snapshot.SimulationId ?? "<live>") + ", not " + record.SimulationId + ".");

            var released = _snapshots.Remove(snapshotId);
            return new
            {
                snapshot_id = snapshotId,
                simulation_id = record.SimulationId,
                released
            };
        }

        private object SimulationBranchStep(JObject parameters)
        {
            var record = RequireSimulation(parameters);
            var snapshotId = parameters?["snapshot_id"]?.Value<string>();
            if (string.IsNullOrWhiteSpace(snapshotId))
                throw new ArgumentException("battle.sim.branch_step requires snapshot_id");
            if (!_snapshots.TryGetValue(snapshotId, out var snapshot))
                throw new KeyNotFoundException("Unknown snapshot_id: " + snapshotId);
            if (!string.Equals(snapshot.SimulationId, record.SimulationId, StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "Snapshot " + snapshotId + " does not belong to simulation " + record.SimulationId + ".");

            var action = parameters?["action"] as JObject
                ?? throw new ArgumentException("battle.sim.branch_step requires an object action");
            var expected = parameters?["expected"] as JObject ?? new JObject();
            expected["state_hash"] = snapshot.StateHash;
            var includeDebugState = parameters?["include_debug_state"]?.Value<bool>() ?? false;

            var currentHash = Sha256(record.Battle.Serialize());
            if (!string.Equals(currentHash, snapshot.StateHash, StringComparison.Ordinal))
                throw new InvalidOperationException(
                    "Simulation branch base is stale: snapshot=" + snapshot.StateHash +
                    ", simulation=" + currentHash + ".");

            var source = TryGetBattle(out var live, out _) ? live : null;
            var sourceBeforeHash = source == null ? null : Sha256(source.Serialize());
            var simulationRandomBefore = record.UnityRandomState;
            var processRandomBefore = UnityEngine.Random.state;
            object stepResult = null;
            JToken debugState = null;
            object debugRuntime = null;
            var baseRestored = false;

            try
            {
                RestoreSimulationSnapshot(record, snapshot);
                UnityEngine.Random.state = snapshot.UnityRandomState;
                stepResult = WithSimulationNetworkIsolation(record, () =>
                    Step(record.Battle, new JObject
                    {
                        ["action"] = action.DeepClone(),
                        ["expected"] = expected.DeepClone()
                    }, () => SettleSimulationAfterAction(record)));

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
            }
            finally
            {
                try
                {
                    RestoreSimulationSnapshot(record, snapshot);
                    baseRestored = Sha256(record.Battle.Serialize()) == snapshot.StateHash;
                    record.UnityRandomState = simulationRandomBefore;
                }
                finally
                {
                    UnityEngine.Random.state = processRandomBefore;
                }
            }

            var sourceAfterHash = source == null ? null : Sha256(source.Serialize());
            if (sourceBeforeHash != null && sourceBeforeHash != sourceAfterHash)
                throw new InvalidOperationException(
                    "Isolated simulation branch mutated the live source battle: before=" +
                    sourceBeforeHash + ", after=" + sourceAfterHash + ".");

            return new
            {
                step = stepResult,
                simulation_id = record.SimulationId,
                base_restored = baseRestored,
                rng_state_restored = true,
                presentation_suppressed = true,
                source_live_unchanged = sourceBeforeHash == null || sourceBeforeHash == sourceAfterHash,
                debug_state = debugState,
                debug_runtime = debugRuntime
            };
        }

        private void RestoreSimulationSnapshot(IsolatedSimulationRecord record, SnapshotRecord snapshot)
        {
            var processRandom = UnityEngine.Random.state;
            try
            {
                // Runtime reconstruction is infrastructure, not simulated game
                // progression. Give it the simulation cursor but do not allow any
                // incidental RNG consumption to leak into either the live process or
                // the restored simulation cursor.
                UnityEngine.Random.state = snapshot.UnityRandomState;
                record.Battle.Deserialize(snapshot.Serialized);
                record.Battle.SetBattleIdentifier(record.SimulationId);
                record.Battle.DisableBattleAi();
                if (snapshot.SimulationBacteriaRuntime == null)
                    throw new InvalidOperationException(
                        "Simulation snapshot is missing bacteria runtime state: " + snapshot.StateHash + ".");
                record.Battle.RestoreBacteriaRuntimeSnapshot(snapshot.SimulationBacteriaRuntime);
                var restoredHash = Sha256(record.Battle.Serialize());
                if (!string.Equals(restoredHash, snapshot.StateHash, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        "Simulation snapshot restore hash mismatch: expected " + snapshot.StateHash +
                        ", got " + restoredHash + ".");
                }
                record.UnityRandomState = snapshot.UnityRandomState;
            }
            finally
            {
                UnityEngine.Random.state = processRandom;
            }
        }

        private T WithSimulationReadOnlyRandom<T>(IsolatedSimulationRecord record, Func<T> callback)
        {
            var processRandom = UnityEngine.Random.state;
            try
            {
                UnityEngine.Random.state = record.UnityRandomState;
                return callback();
            }
            finally
            {
                UnityEngine.Random.state = processRandom;
            }
        }

        private T WithSimulationRandom<T>(IsolatedSimulationRecord record, Func<T> callback)
        {
            var processRandom = UnityEngine.Random.state;
            try
            {
                UnityEngine.Random.state = record.UnityRandomState;
                var result = callback();
                record.UnityRandomState = UnityEngine.Random.state;
                return result;
            }
            finally
            {
                UnityEngine.Random.state = processRandom;
            }
        }

        private sealed class DispatchQueueBaseline
        {
            public object MessageQueue;
            public object ServerClientQueue;
            public List<object> MessageItems;
            public List<object> ServerClientItems;
        }

        private T WithSimulationNetworkIsolation<T>(IsolatedSimulationRecord record, Func<T> callback)
        {
            if (record == null) throw new ArgumentNullException(nameof(record));
            if (callback == null) throw new ArgumentNullException(nameof(callback));

            var dispatchQueue = record.Battle.GetServerCommandDispatchQueue();
            if (dispatchQueue == null)
                throw new InvalidOperationException(
                    "Could not resolve ServerCommandDispatchQueue for isolated simulation. " +
                    "A server-only simulation must not emit responses to the live client.");

            var baseline = CaptureDispatchQueueBaseline(dispatchQueue);
            T result = default(T);
            Exception callbackError = null;
            Exception isolationError = null;
            var suppressed = 0;

            try
            {
                result = callback();
            }
            catch (Exception ex)
            {
                callbackError = ex;
            }

            try
            {
                suppressed = RestoreDispatchQueueBaseline(baseline);
                record.LastSuppressedClientDispatchMessages = suppressed;
                record.SuppressedClientDispatchMessages += suppressed;
            }
            catch (Exception ex)
            {
                isolationError = ex;
            }

            if (callbackError != null && isolationError != null)
                throw new AggregateException(
                    "Simulation action failed and client-dispatch cleanup also failed.",
                    callbackError, isolationError);
            if (callbackError != null)
                throw callbackError;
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
                MessageQueue = messageQueue,
                ServerClientQueue = serverClientQueue,
                MessageItems = SnapshotQueue(messageQueue),
                ServerClientItems = SnapshotQueue(serverClientQueue)
            };
        }

        private static int RestoreDispatchQueueBaseline(DispatchQueueBaseline baseline)
        {
            if (baseline == null) throw new ArgumentNullException(nameof(baseline));
            return RestoreQueueBaseline(baseline.MessageQueue, baseline.MessageItems, "_messageQueue") +
                   RestoreQueueBaseline(baseline.ServerClientQueue, baseline.ServerClientItems, "_serverClientQueue");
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

        private static int RestoreQueueBaseline(object queue, IList<object> baselineItems, string queueName)
        {
            if (queue == null) throw new ArgumentNullException(nameof(queue));
            baselineItems = baselineItems ?? Array.Empty<object>();
            var current = SnapshotQueue(queue);
            if (current.Count < baselineItems.Count)
            {
                throw new InvalidOperationException(
                    "Server dispatch queue " + queueName + " was drained while an isolated simulation RPC was executing. " +
                    "baseline=" + baselineItems.Count + ", current=" + current.Count + ".");
            }

            // All simulation RPC work runs atomically on Unity's main thread, so the
            // dispatch queue cannot legitimately consume or reorder its pre-existing
            // prefix while this callback is executing. Verify that invariant before
            // removing anything.
            for (var i = 0; i < baselineItems.Count; i++)
            {
                if (!ReferenceEquals(current[i], baselineItems[i]) && !Equals(current[i], baselineItems[i]))
                {
                    throw new InvalidOperationException(
                        "Server dispatch queue " + queueName + " changed its pre-step prefix during isolated simulation execution.");
                }
            }

            var suppressed = current.Count - baselineItems.Count;
            if (suppressed <= 0) return 0;

            // A server-only simulation has no client battlefield. Any network response
            // appended while its command executes is therefore simulation leakage. If
            // allowed to survive until the next Unity frame, ClientCommandProcessor will
            // execute it against the rendered game (or throw because no client container
            // exists), producing exactly the one-frame A->B drift this guard prevents.
            Invoke(queue, "Clear");
            foreach (var item in baselineItems)
                Invoke(queue, "Enqueue", item);
            return suppressed;
        }

        private object SettleSimulationAfterAction(IsolatedSimulationRecord record)
        {
            if (record?.SimulationContext == null)
                throw new InvalidOperationException("Isolated simulation has no Context to settle.");

            const int maxPasses = 16;
            var passHashes = new List<string>();
            var pumpedTickables = new HashSet<string>(StringComparer.Ordinal);
            var previousHash = Sha256(record.Battle.Serialize());
            passHashes.Add(previousHash);
            var stablePasses = 0;

            for (var pass = 0; pass < maxPasses; pass++)
            {
                var pumped = PumpSimulationReactiveSystems(record.SimulationContext, pumpedTickables);
                var currentHash = Sha256(record.Battle.Serialize());
                passHashes.Add(currentHash);

                if (currentHash == previousHash)
                    stablePasses++;
                else
                    stablePasses = 0;

                // Require two consecutive unchanged Tick+LateTick passes. A late-phase
                // reactive handler can enqueue work that is only consumed on the next
                // Tick without mutating serialized BattleState in the current pass.
                // One stable pass therefore is not a sufficient quiescence proof.
                if (stablePasses >= 2)
                    return new
                    {
                        settled = true,
                        passes = pass + 1,
                        pumped_reactive_systems = pumpedTickables.OrderBy(x => x).ToArray(),
                        state_hashes = passHashes.ToArray()
                    };

                if (!pumped)
                {
                    // No simulation-local reactive manager exists to advance pending
                    // work. Returning an unsettled state would recreate inter-RPC drift.
                    throw new InvalidOperationException(
                        "Simulation action changed state but no local ReactiveSystemManager could be pumped.");
                }

                previousHash = currentHash;
            }

            throw new InvalidOperationException(
                "Isolated simulation did not settle after " + maxPasses + " reactive-system passes. " +
                "Hashes: " + string.Join(" -> ", passHashes));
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
            var simulationId = RequireSimulationId(parameters);
            if (!_simulations.TryGetValue(simulationId, out var record))
                throw new KeyNotFoundException("Unknown simulation_id: " + simulationId);
            return record;
        }

        private static string RequireSimulationId(JObject parameters)
        {
            var simulationId = parameters?["simulation_id"]?.Value<string>();
            if (string.IsNullOrWhiteSpace(simulationId))
                throw new ArgumentException("isolated simulation RPC requires simulation_id");
            return simulationId;
        }

        private static bool DetachSubContext(object parentContext, object childContext)
        {
            if (parentContext == null || childContext == null) return false;
            var subContexts = ProbeTryMember(parentContext, "_subContexts") as IList;
            if (subContexts == null) return false;
            for (var i = 0; i < subContexts.Count; i++)
            {
                if (!ReferenceEquals(subContexts[i], childContext)) continue;
                subContexts.RemoveAt(i);
                return true;
            }
            return false;
        }

        private static bool AttachSubContext(object parentContext, object childContext)
        {
            if (parentContext == null || childContext == null) return false;
            var subContexts = ProbeTryMember(parentContext, "_subContexts") as IList;
            if (subContexts == null) return false;
            for (var i = 0; i < subContexts.Count; i++)
            {
                if (ReferenceEquals(subContexts[i], childContext)) return true;
            }
            subContexts.Add(childContext);
            return true;
        }

        private static object GetContextTickableManager(object context)
        {
            if (context == null) return null;
            var managers = ProbeTryMember(context, "_managers");
            return managers == null ? null : ProbeTryMember(managers, "TickableManager");
        }

        private static bool RemoveContextTickRegistration(object tickableManager, object context, bool late)
        {
            if (tickableManager == null || context == null) return false;
            try
            {
                Invoke(tickableManager, late ? "RemoveLate" : "Remove", context);
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static void RestoreContextTickRegistration(object tickableManager, object context, bool late)
        {
            if (tickableManager == null || context == null)
                throw new InvalidOperationException("Cannot restore a null simulation tick registration.");
            Invoke(tickableManager, late ? "AddLate" : "Add", context);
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
            var actor = battle.TryGetCurrentTroop(out var troopId, out var teamId)
                ? new { troop_id = (int?)troopId, team_id = (int?)teamId }
                : new { troop_id = (int?)null, team_id = (int?)null };
            var size = battle.Size;
            var battleIdentifier = battle.BattleIdentifier;
            var isActive = battle.IsBattleActive;
            var isFinalized = battle.IsBattleFinalized;
            var round = battle.CurrentRound;
            var turn = battle.CurrentTurn;
            serialized = serialized ?? battle.Serialize();
            return new
            {
                schema = "soc-battle-status/0.4",
                battle_identifier = battleIdentifier,
                state_hash = Sha256(serialized),
                is_active = isActive,
                is_finalized = isFinalized,
                round,
                turn,
                actor,
                board = new { width = size.x, height = size.y }
            };
        }

        private object Observe()
        {
            return Observe(RequireBattle());
        }

        private object Observe(BattleFacadeHandle battle)
        {
            return CaptureObservation(battle).Observation;
        }

        private ObservationCapture CaptureObservation(BattleFacadeHandle battle)
        {
            const int maxPasses = 8;
            var stateHashes = new List<string>();
            var stateHash = Sha256(battle.Serialize());
            stateHashes.Add(stateHash);
            var changedDuringMaterialization = false;

            for (var pass = 1; pass <= maxPasses; pass++)
            {
                // All SoC-facing reads happen before the final Serialize call. This
                // is intentional: snapshot helpers can lazily materialize caches or
                // modifier bookkeeping that is serializer-visible even though the
                // player-semantic observation itself is unchanged.
                var battleIdentifier = battle.BattleIdentifier;
                var actor = battle.TryGetCurrentTroop(out var troopId, out var teamId)
                    ? new { troop_id = (int?)troopId, team_id = (int?)teamId }
                    : new { troop_id = (int?)null, team_id = (int?)null };
                var active = battle.IsBattleActive;
                var finalized = battle.IsBattleFinalized;
                var quickBattle = battle.IsQuickBattle;
                var attackingTeamId = battle.AttackingTeamId;
                var defendingTeamId = battle.DefendingTeamId;
                var size = battle.Size;
                var map = battle.MapSnapshot();
                var round = battle.CurrentRound;
                var turn = battle.CurrentTurn;
                var teams = battle.TeamSnapshot();
                var troops = battle.TroopSnapshot();
                var commanders = battle.CommanderSnapshot();
                var initiative = battle.QueueSnapshot();
                var result = battle.BattleResultSnapshot();

                var materializedSerialized = battle.Serialize();
                var materializedHash = Sha256(materializedSerialized);
                stateHashes.Add(materializedHash);

                if (!string.Equals(stateHash, materializedHash, StringComparison.Ordinal))
                {
                    // Discard the mixed pre/post-materialization payload and rebuild
                    // it from the now-authoritative state. The loop is bounded so a
                    // genuinely mutating read path cannot be mistaken for quiescence.
                    changedDuringMaterialization = true;
                    stateHash = materializedHash;
                    continue;
                }

                var missingSemantics = new List<string> { "spells", "troop_abilities" };
                if (!map.TerrainComplete) missingSemantics.Add("terrain_layers");
                if (!map.MapEntitiesComplete) missingSemantics.Add("map_entity_geometry");

                var observation = new
                {
                    schema = "soc-battle/0.5.1",
                    // `control` is RPC coordination metadata, deliberately separated
                    // from the semantic payload so policy encoders can drop it wholesale.
                    control = new
                    {
                        battle_identifier = battleIdentifier,
                        state_hash = materializedHash
                    },
                    battle = new
                    {
                        active,
                        finalized,
                        quick_battle = quickBattle,
                        attacking_team_id = attackingTeamId,
                        defending_team_id = defendingTeamId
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
                        active_troop_id = actor.troop_id,
                        active_team_id = actor.team_id
                    },
                    teams,
                    troops,
                    commanders,
                    initiative,
                    map_entities = map.Entities,
                    result,
                    completeness = new
                    {
                        terrain = map.TerrainComplete ? "layers_and_static_walkability" : "partial",
                        map_entities = map.MapEntitiesComplete ? "visible_geometry_identity_health" : "partial",
                        troops = "core",
                        commanders = "identity_and_essence",
                        battle_result = "outcome_and_casualties",
                        missing = missingSemantics.ToArray()
                    }
                };

                return new ObservationCapture
                {
                    Observation = observation,
                    Serialized = materializedSerialized,
                    StateHash = materializedHash,
                    MaterializationPasses = pass,
                    StateChangedDuringMaterialization = changedDuringMaterialization,
                    StateHashes = stateHashes.ToArray()
                };
            }

            throw new InvalidOperationException(
                "Normalized battle observation did not become hash-stable after " + maxPasses +
                " materialization passes. Hashes: " + string.Join(" -> ", stateHashes));
        }

        private object ObserveRaw()
        {
            return ObserveRaw(RequireBattle());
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
                schema = "soc-battle-raw/1",
                battle_identifier = battleIdentifier,
                instance_random_seed = instanceRandomSeed,
                is_active = isActive,
                is_finalized = isFinalized,
                is_quick_battle = isQuickBattle,
                state_hash = Sha256(serialized),
                state
            };
        }

        private object ActionSet()
        {
            return WithPreservedUnityRandom(() => ActionSet(RequireBattle()));
        }

        private object ActionSet(BattleFacadeHandle battle)
        {
            var actionSetTimer = System.Diagnostics.Stopwatch.StartNew();
            var enumeration = EnumerateLegalActions(battle);
            actionSetTimer.Stop();
            var actor = battle.TryGetCurrentTroop(out var troopId, out var teamId)
                ? new { troop_id = (int?)troopId, team_id = (int?)teamId }
                : new { troop_id = (int?)null, team_id = (int?)null };
            var battleIdentifier = battle.BattleIdentifier;
            var serialized = battle.Serialize();
            return new
            {
                schema = "soc-actions/0.4.2-factorized1",
                battle_identifier = battleIdentifier,
                state_hash = Sha256(serialized),
                actor,
                complete = enumeration.IncompleteReasons.Count == 0,
                incomplete_reasons = enumeration.IncompleteReasons,
                diagnostics = new
                {
                    spell_definitions_seen = enumeration.SpellDefinitionsSeen,
                    spell_validation_calls = enumeration.SpellValidationCalls,
                    spell_target_candidate_checks = enumeration.SpellTargetCandidateChecks,
                    troop_ability_validation_calls = enumeration.AbilityValidationCalls,
                    action_set_ms = actionSetTimer.Elapsed.TotalMilliseconds
                },
                concrete_count = enumeration.Actions.Count,
                spell_action_count = enumeration.SpellActions.Count,
                count = enumeration.Actions.Count + enumeration.SpellActions.Count,
                actions = enumeration.Actions,
                spell_actions = enumeration.SpellActions
            };
        }

        private object SpellTargetOptions(JObject parameters)
        {
            return WithPreservedUnityRandom(() => SpellTargetOptions(RequireBattle(), parameters));
        }

        private object SpellTargetOptions(BattleFacadeHandle battle, JObject parameters)
        {
            if (!battle.TryGetCurrentTroop(out var troopId, out var teamId))
                throw new InvalidOperationException("No current battle troop is available.");

            var spellId = parameters?["spell_id"]?.Value<int?>()
                ?? throw new ArgumentException("battle.spell_target_options requires spell_id");
            var selectedTargets = ReadPoints(parameters?["selected_targets"], "selected_targets");
            var serialized = battle.Serialize();
            var stateHash = Sha256(serialized);
            var expectedHash = parameters?["expected_state_hash"]?.Value<string>();
            if (!string.IsNullOrWhiteSpace(expectedHash) && expectedHash != stateHash)
            {
                return new
                {
                    schema = "soc-spell-targets/0.4.2-factorized1",
                    battle_identifier = battle.BattleIdentifier,
                    state_hash = stateHash,
                    actor = new { troop_id = troopId, team_id = teamId },
                    spell_id = spellId,
                    stale = true,
                    stale_reason = "state_hash_changed",
                    complete = false,
                    can_cast = false,
                    selected_targets = selectedTargets.Select(Point).ToList(),
                    options = Array.Empty<object>()
                };
            }

            return battle.BuildSpellTargetOptions(teamId, spellId, selectedTargets, stateHash);
        }

        private object ResolveSpellChoice(JObject parameters)
        {
            return WithPreservedUnityRandom(() => ResolveSpellChoice(RequireBattle(), parameters));
        }

        private object ResolveSpellChoice(BattleFacadeHandle battle, JObject parameters)
        {
            if (!battle.TryGetCurrentTroop(out var troopId, out var teamId))
                throw new InvalidOperationException("No current battle troop is available.");

            var spellId = parameters?["spell_id"]?.Value<int?>()
                ?? throw new ArgumentException("battle.resolve_spell_choice requires spell_id");
            var maxNodes = parameters?["max_nodes"]?.Value<int?>() ?? 4096;
            var maxMs = parameters?["max_ms"]?.Value<double?>() ?? 1500.0;
            if (maxNodes < 1) throw new ArgumentOutOfRangeException("max_nodes", "max_nodes must be >= 1");
            if (maxNodes > 20000) maxNodes = 20000;
            if (maxMs <= 0) throw new ArgumentOutOfRangeException("max_ms", "max_ms must be > 0");
            if (maxMs > 10000) maxMs = 10000;

            var serialized = battle.Serialize();
            var stateHash = Sha256(serialized);
            var expectedHash = parameters?["expected_state_hash"]?.Value<string>();
            if (!string.IsNullOrWhiteSpace(expectedHash) && expectedHash != stateHash)
            {
                return new
                {
                    schema = "soc-spell-resolution/0.4.3.3",
                    battle_identifier = battle.BattleIdentifier,
                    state_hash = stateHash,
                    resolved = false,
                    stale_action = true,
                    stale_reason = "state_hash_changed",
                    incomplete = false,
                    incomplete_reason = (string)null,
                    resolution_exhausted = false,
                    resolution_nodes = 0,
                    action = (object)null
                };
            }

            return battle.ResolveSpellChoice(teamId, spellId, stateHash, maxNodes, maxMs);
        }

        private object LegalActions()
        {
            return WithPreservedUnityRandom(() => EnumerateLegalActions(RequireBattle()).Actions);
        }

        private ActionEnumeration EnumerateLegalActions(BattleFacadeHandle battle)
        {
            var result = new ActionEnumeration();
            if (!battle.IsBattleActive || battle.IsBattleFinalized || !battle.TryGetCurrentTroop(out var troopId, out var teamId))
                return result;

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
                            troop_id = troopId,
                            team_id = teamId,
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
                            troop_id = troopId,
                            team_id = teamId,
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
                    troop_id = troopId,
                    team_id = teamId
                });
            }

            if (battle.CanEndTurn())
            {
                result.Actions.Add(new
                {
                    type = "end_turn",
                    troop_id = troopId,
                    team_id = teamId
                });
            }

            battle.AppendTroopAbilityActions(result, troopId, teamId);
            battle.AppendSpellActions(result, teamId);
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
            return Step(RequireBattle(), parameters);
        }

        private object Step(BattleFacadeHandle battle, JObject parameters)
        {
            return Step(battle, parameters, null);
        }

        private object Step(
            BattleFacadeHandle battle,
            JObject parameters,
            Action afterAction,
            Action<ObservationCapture> onObservationCaptured = null)
        {
            var action = parameters?["action"] as JObject
                ?? throw new ArgumentException("battle.step requires an object action");
            var actionType = action["type"]?.Value<string>();
            if (string.IsNullOrWhiteSpace(actionType))
                throw new ArgumentException("battle.step action requires type");

            if (!battle.TryGetCurrentTroop(out var currentTroopId, out var actingTeamId))
                throw new InvalidOperationException("No current battle troop is available.");

            var beforeSerialized = battle.Serialize();
            var beforeHash = Sha256(beforeSerialized);
            var expected = parameters?["expected"] as JObject;
            var staleReason = GetStaleReason(expected, beforeHash, currentTroopId, actingTeamId);
            if (staleReason != null)
            {
                var staleTerminated = !battle.IsBattleActive || battle.IsBattleFinalized;
                var staleCapture = CaptureObservation(battle);
                onObservationCaptured?.Invoke(staleCapture);
                return new
                {
                    observation = staleCapture.Observation,
                    reward = 0.0,
                    terminated = staleTerminated,
                    truncated = false,
                    info = new
                    {
                        accepted = false,
                        stale_action = true,
                        stale_reason = staleReason,
                        current_troop_id = currentTroopId,
                        current_team_id = actingTeamId,
                        state_hash = staleCapture.StateHash,
                        observation_materialization_passes = staleCapture.MaterializationPasses,
                        observation_state_changed_during_materialization = staleCapture.StateChangedDuringMaterialization,
                        observation_materialization_state_hashes = staleCapture.StateHashes
                    }
                };
            }

            var requestedTroopId = action["troop_id"]?.Value<int>() ?? currentTroopId;
            if (requestedTroopId != currentTroopId)
            {
                var mismatchedTroopTerminated = !battle.IsBattleActive || battle.IsBattleFinalized;
                var mismatchedTroopCapture = CaptureObservation(battle);
                onObservationCaptured?.Invoke(mismatchedTroopCapture);
                return new
                {
                    observation = mismatchedTroopCapture.Observation,
                    reward = 0.0,
                    terminated = mismatchedTroopTerminated,
                    truncated = false,
                    info = new
                    {
                        accepted = false,
                        stale_action = true,
                        stale_reason = "current_troop_changed",
                        current_troop_id = currentTroopId,
                        requested_troop_id = requestedTroopId,
                        current_team_id = actingTeamId,
                        state_hash = mismatchedTroopCapture.StateHash,
                        observation_materialization_passes = mismatchedTroopCapture.MaterializationPasses,
                        observation_state_changed_during_materialization = mismatchedTroopCapture.StateChangedDuringMaterialization,
                        observation_materialization_state_hashes = mismatchedTroopCapture.StateHashes
                    }
                };
            }

            switch (actionType)
            {
                case "move":
                {
                    var destination = ReadPoint(action["to"], "to");
                    if (!battle.CanMove(currentTroopId, destination))
                        throw new InvalidOperationException("Move is not legal in the current battle state.");
                    battle.Move(currentTroopId, destination);
                    break;
                }
                case "attack":
                {
                    var target = ReadPoint(action["target"], "target");
                    if (!battle.CanAttack(currentTroopId, target))
                        throw new InvalidOperationException("Attack is not legal in the current battle state.");
                    battle.Attack(currentTroopId, target);
                    break;
                }
                case "wait":
                    if (!battle.CanWait())
                        throw new InvalidOperationException("Wait is not legal in the current battle state.");
                    battle.Wait();
                    break;
                case "end_turn":
                    if (!battle.CanEndTurn())
                        throw new InvalidOperationException("End turn is not legal in the current battle state.");
                    battle.EndTurn();
                    break;
                case "use_troop_ability":
                {
                    Vector2Int? target = null;
                    if (action["target"] != null && action["target"].Type != JTokenType.Null)
                        target = ReadPoint(action["target"], "target");
                    if (!battle.CanUseTroopAbility(currentTroopId, target))
                        throw new InvalidOperationException("Troop ability is not legal in the current battle state.");
                    battle.UseTroopAbility(currentTroopId, target);
                    break;
                }
                case "cast_spell":
                {
                    var requestedTeamId = action["team_id"]?.Value<int>() ?? actingTeamId;
                    if (requestedTeamId != actingTeamId)
                        throw new InvalidOperationException("Spell caster team is not the currently acting team.");
                    var spellId = action["spell_id"]?.Value<int?>()
                        ?? throw new ArgumentException("cast_spell requires spell_id");
                    var targets = ReadPoints(action["targets"], "targets");
                    if (!battle.CanCastSpell(actingTeamId, spellId, targets))
                        throw new InvalidOperationException("Spell is not legal in the current battle state.");
                    battle.CastSpell(actingTeamId, spellId, targets);
                    break;
                }
                default:
                    throw new NotSupportedException("Unsupported v0.4.2 battle action type: " + actionType);
            }

            afterAction?.Invoke();

            var terminated = !battle.IsBattleActive || battle.IsBattleFinalized;
            var reward = terminated ? battle.TerminalRewardForTeam(actingTeamId) : 0.0;
            var capture = CaptureObservation(battle);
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
                    action_surface = "soc-actions/0.4.2-factorized1",
                    action_surface_complete = true,
                    acting_team_id = actingTeamId,
                    state_hash_before = beforeHash,
                    state_hash_after = capture.StateHash,
                    observation_materialization_passes = capture.MaterializationPasses,
                    observation_state_changed_during_materialization = capture.StateChangedDuringMaterialization,
                    observation_materialization_state_hashes = capture.StateHashes
                }
            };
        }

        private static string GetStaleReason(JObject expected, string currentHash, int troopId, int teamId)
        {
            if (expected == null) return null;
            var expectedHash = expected["state_hash"]?.Value<string>();
            if (!string.IsNullOrWhiteSpace(expectedHash) && expectedHash != currentHash)
                return "state_hash_changed";
            var expectedTroop = expected["troop_id"]?.Value<int?>();
            if (expectedTroop.HasValue && expectedTroop.Value != troopId)
                return "current_troop_changed";
            var expectedTeam = expected["team_id"]?.Value<int?>();
            if (expectedTeam.HasValue && expectedTeam.Value != teamId)
                return "current_team_changed";
            return null;
        }

        private static object Point(Vector2Int point)
        {
            return new { x = point.x, y = point.y };
        }

        private static Vector2Int ReadPoint(JToken token, string name)
        {
            if (!(token is JObject obj))
                throw new ArgumentException($"battle.step action.{name} must be an object with x/y");
            var x = obj["x"]?.Value<int?>();
            var y = obj["y"]?.Value<int?>();
            if (!x.HasValue || !y.HasValue)
                throw new ArgumentException($"battle.step action.{name} requires integer x/y");
            return new Vector2Int(x.Value, y.Value);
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
            var battle = RequireBattle();
            var serialized = battle.Serialize();
            var stateHash = Sha256(serialized);
            var snapshotId = "soc-" + stateHash.Substring(0, 16) + "-" + Guid.NewGuid().ToString("N").Substring(0, 8);
            _snapshots[snapshotId] = new SnapshotRecord
            {
                BattleIdentifier = battle.BattleIdentifier,
                StateHash = stateHash,
                Serialized = serialized,
                UnityRandomState = UnityEngine.Random.state
            };

            var includePayload = parameters?["include_payload"]?.Value<bool>() ?? false;
            return new
            {
                snapshot_id = snapshotId,
                state_hash = stateHash,
                payload = includePayload ? ParseJsonOrString(serialized) : null,
                battle_identifier = battle.BattleIdentifier,
                instance_random_seed = battle.InstanceRandomSeed
            };
        }

        private object LoadState(JObject parameters)
        {
            var snapshotId = parameters?["snapshot_id"]?.Value<string>();
            if (string.IsNullOrWhiteSpace(snapshotId))
                throw new ArgumentException("battle.load_state requires snapshot_id");
            if (!_snapshots.TryGetValue(snapshotId, out var snapshot))
                throw new KeyNotFoundException("Unknown snapshot_id: " + snapshotId);

            var battle = RequireBattle();
            if (!string.Equals(snapshot.BattleIdentifier, battle.BattleIdentifier, StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Snapshot belongs to battle " + snapshot.BattleIdentifier +
                    ", but the active battle is " + battle.BattleIdentifier + ".");
            }

            // SoC keeps separate client/server battle state. Its own debug loader
            // restores the client first and authoritative server second; mirror that
            // ordering so the rendered battle and simulation stay synchronized.
            var client = TryGetClientBattleFacade(battle.BattleIdentifier);
            client?.Deserialize(snapshot.Serialized);
            battle.Deserialize(snapshot.Serialized);

            // SoC's own battle sync sends bacteria/modifier runtime state separately
            // from the serialized BattleState. Rebuild it explicitly after every
            // deserialize; otherwise modifier spells (for example Defend) leak runtime
            // modifiers across branches even though the JSON state was restored.
            var modifierSnapshot = battle.RebuildBacteriaRuntime();
            if (client != null)
            {
                client.ReplaceStateFrom(battle, silent: true);
                try { client.RebuildBacteriaRuntime(); } catch { }
                client.ApplyBacteriaModifierSnapshot(modifierSnapshot);
            }

            // Battle serialization contains InstanceRandomSeed but not Unity's global
            // PRNG cursor. Restore it explicitly after deserialization so the next
            // random-consuming operation can reproduce the snapshot branch.
            UnityEngine.Random.state = snapshot.UnityRandomState;

            var restoredSerialized = battle.Serialize();
            var restoredHash = Sha256(restoredSerialized);
            if (!string.Equals(restoredHash, snapshot.StateHash, StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Snapshot restore hash mismatch: expected " + snapshot.StateHash +
                    ", got " + restoredHash + ".");
            }
            return Observe(battle);
        }

        private object BranchStep(JObject parameters)
        {
            var snapshotId = parameters?["snapshot_id"]?.Value<string>();
            if (string.IsNullOrWhiteSpace(snapshotId))
                throw new ArgumentException("battle.branch_step requires snapshot_id");
            if (!_snapshots.TryGetValue(snapshotId, out var snapshot))
                throw new KeyNotFoundException("Unknown snapshot_id: " + snapshotId);

            var action = parameters?["action"] as JObject
                ?? throw new ArgumentException("battle.branch_step requires an object action");
            var expected = parameters?["expected"] as JObject ?? new JObject();
            expected["state_hash"] = snapshot.StateHash;
            var includeDebugState = parameters?["include_debug_state"]?.Value<bool>() ?? false;

            var battle = RequireBattle();
            if (!string.Equals(snapshot.BattleIdentifier, battle.BattleIdentifier, StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Snapshot belongs to battle " + snapshot.BattleIdentifier +
                    ", but the active battle is " + battle.BattleIdentifier + ".");
            }

            // Never rewind over a battle that advanced since the snapshot was taken.
            // Search callers must refresh instead of clobbering real live progress.
            var liveSerialized = battle.Serialize();
            var liveHash = Sha256(liveSerialized);
            if (!string.Equals(liveHash, snapshot.StateHash, StringComparison.Ordinal))
            {
                throw new InvalidOperationException(
                    "Attached branch base is stale: snapshot=" + snapshot.StateHash +
                    ", live=" + liveHash + ". Refresh the action set/snapshot.");
            }

            var liveRandomState = UnityEngine.Random.state;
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

                // Atomic restore -> runtime rebuild -> act: no frame can consume RNG
                // or carry modifier-system state from a previous branch.
                battle.Deserialize(snapshot.Serialized);
                var branchBaseModifiers = battle.RebuildBacteriaRuntime();
                if (client != null)
                {
                    client.ReplaceStateFrom(battle, silent: true);
                    try { client.RebuildBacteriaRuntime(); } catch { }
                    client.ApplyBacteriaModifierSnapshot(branchBaseModifiers);
                }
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
                    // Restore authoritative state first, then silently mirror it to the
                    // client while presentation callbacks remain disabled.
                    battle.Deserialize(snapshot.Serialized);
                    var restoredModifiers = battle.RebuildBacteriaRuntime();
                    var restoredSerialized = battle.Serialize();
                    baseRestored = string.Equals(
                        Sha256(restoredSerialized), snapshot.StateHash, StringComparison.Ordinal);
                    if (client != null)
                    {
                        client.ReplaceStateFrom(battle, silent: true);
                        try { client.RebuildBacteriaRuntime(); } catch { }
                        client.ApplyBacteriaModifierSnapshot(restoredModifiers);
                    }
                }
                finally
                {
                    // A diagnostic/search branch must not perturb the live game's global
                    // RNG stream. Return exactly to the state observed on RPC entry.
                    UnityEngine.Random.state = liveRandomState;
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

        private object ReleaseState(JObject parameters)
        {
            var snapshotId = parameters?["snapshot_id"]?.Value<string>();
            if (string.IsNullOrWhiteSpace(snapshotId))
                throw new ArgumentException("battle.release_state requires snapshot_id");

            var released = _snapshots.Remove(snapshotId);
            return new
            {
                snapshot_id = snapshotId,
                released
            };
        }

        private BattleFacadeHandle RequireBattle()
        {
            if (!TryGetBattle(out var battle, out var error))
                throw new InvalidOperationException(error ?? "No live Songs of Conquest battle is available.");
            return battle;
        }

        private bool TryGetBattle(out BattleFacadeHandle battle, out string error)
        {
            battle = null;
            error = null;
            try
            {
                ResolveGameAndBattleManagers();
                if (_serverBattleManager == null)
                {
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

                battle = new BattleFacadeHandle(serverFacade, _serverBattleManager);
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

        private static object GetStaticMember(Type type, string name)
        {
            var property = type.GetProperty(name, BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic);
            if (property != null) return property.GetValue(null, null);
            var field = type.GetField(name, BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic);
            if (field != null) return field.GetValue(null);
            throw new MissingMemberException(type.FullName, name);
        }

        private static object GetMember(object target, string name)
        {
            if (target == null) throw new ArgumentNullException(nameof(target));
            var type = target.GetType();
            var property = type.GetProperty(name, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (property != null) return property.GetValue(target, null);
            var field = type.GetField(name, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (field != null) return field.GetValue(target);
            throw new MissingMemberException(type.FullName, name);
        }

        private static void SetMember(object target, string name, object value)
        {
            if (target == null) throw new ArgumentNullException(nameof(target));
            var type = target.GetType();
            var property = type.GetProperty(name, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (property != null && property.CanWrite)
            {
                property.SetValue(target, value, null);
                return;
            }

            var field = type.GetField(name, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                        ?? type.GetField("_" + char.ToLowerInvariant(name[0]) + name.Substring(1),
                            BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                        ?? type.GetField("<" + name + ">k__BackingField",
                            BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            if (field != null)
            {
                field.SetValue(target, value);
                return;
            }

            throw new MissingMemberException(type.FullName, name);
        }

        private static object Invoke(object target, string name, params object[] args)
        {
            if (target == null) throw new ArgumentNullException(nameof(target));
            args = args ?? Array.Empty<object>();
            var methods = target.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                .Where(m => m.Name == name && m.GetParameters().Length == args.Length)
                .ToArray();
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

        private sealed class BattleFacadeHandle
        {
            private const string WaitRequestTypeName = "SongsOfConquest.Common.Battle.WaitBattleTurnCommand+Request";
            private const int MaxSpellTargetSearchNodes = 20000;

            private readonly object _facade;
            private readonly object _battleManager;
            private readonly BattleStartUnitsSnapshot _battleStartUnitsOverride;
            private Type _spellTypesRuntimeType;
            private StaticBattleMapCapture _staticBattleMap;

            public BattleFacadeHandle(
                object facade,
                object battleManager = null,
                BattleStartUnitsSnapshot battleStartUnitsOverride = null)
            {
                _facade = facade ?? throw new ArgumentNullException(nameof(facade));
                _battleManager = battleManager;
                _battleStartUnitsOverride = battleStartUnitsOverride;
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
                public Vector2Int Position;
                public List<Vector2Int> BlockingPoints = new List<Vector2Int>();
                public List<Vector2Int> InteractionPoints = new List<Vector2Int>();
                public object Payload;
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
                catch { return result; }
                if (!(copy is IEnumerable enumerable)) return result;
                var index = 0;
                foreach (var entry in enumerable)
                {
                    if (entry == null) continue;
                    try
                    {
                        var id = Convert.ToInt32(GetMember(entry, "Id"));
                        var round = Convert.ToInt32(GetMember(entry, "Round"));
                        var hasWaited = Convert.ToBoolean(GetMember(entry, "HasWaited"));
                        var start = (Vector2Int)GetMember(entry, "StartingPosition");
                        result.Add(new
                        {
                            index,
                            troop_id = id,
                            round,
                            has_waited = hasWaited,
                            starting_position = Point(start)
                        });
                    }
                    catch
                    {
                        // Queue shape changes must not take down the observation.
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
                    .OrderBy(entity => entity.Id)
                    .ToList();
                capture.Entities.AddRange(entities.Select(entity => entity.Payload));

                var allEntityPoints = new Dictionary<Vector2Int, List<int>>();
                var blockingEntityPoints = new Dictionary<Vector2Int, List<int>>();
                var interactionEntityPoints = new Dictionary<Vector2Int, List<int>>();
                foreach (var entity in entities)
                {
                    AddPointEntity(allEntityPoints, entity.Position, entity.Id);
                    foreach (var point in entity.BlockingPoints)
                    {
                        AddPointEntity(allEntityPoints, point, entity.Id);
                        AddPointEntity(blockingEntityPoints, point, entity.Id);
                    }
                    foreach (var point in entity.InteractionPoints)
                    {
                        AddPointEntity(allEntityPoints, point, entity.Id);
                        AddPointEntity(interactionEntityPoints, point, entity.Id);
                    }
                }

                var occupants = new Dictionary<Vector2Int, int>();
                foreach (var troop in Enumerate(TryMember(Troops, "All")))
                {
                    if (troop == null) continue;
                    var id = NullableInt(TryMember(troop, "Id"));
                    var position = NullablePoint(TryMember(troop, "Position"));
                    var alive = ReadTroopAlive(troop);
                    if (id.HasValue && position.HasValue && alive)
                        occupants[position.Value] = id.Value;
                }

                foreach (var cell in staticMap.Cells)
                {
                    int occupant;
                    var hasOccupant = occupants.TryGetValue(cell.Position, out occupant);
                    capture.Cells.Add(new
                    {
                        position = cell.PositionPayload,
                        elevation = cell.Elevation,
                        walkable_static = cell.WalkableStatic,
                        terrain = cell.TerrainPayload,
                        occupant_troop_id = hasOccupant ? (int?)occupant : null,
                        map_entity_ids = PointEntityIds(allEntityPoints, cell.Position),
                        blocking_map_entity_ids = PointEntityIds(blockingEntityPoints, cell.Position),
                        interaction_map_entity_ids = PointEntityIds(interactionEntityPoints, cell.Position)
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
                    if (!ShouldExposeMapEntity(enabled.Value, visible.Value, rawCategory))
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

                    var entity = new MapEntityCapture
                    {
                        Id = id.Value,
                        Position = position.Value,
                        BlockingPoints = blockingPoints,
                        InteractionPoints = interactionPoints
                    };
                    entity.Payload = new
                    {
                        id = id.Value,
                        blueprint_id = blueprintId.Value,
                        name_key = nameKey,
                        category,
                        position = Point(position.Value),
                        enabled = enabled.Value,
                        visible = visible.Value,
                        owner_team_id = ownerTeamId,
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
                Dictionary<Vector2Int, List<int>> index,
                Vector2Int point,
                int entityId)
            {
                if (!index.TryGetValue(point, out var ids))
                {
                    ids = new List<int>();
                    index[point] = ids;
                }
                if (!ids.Contains(entityId)) ids.Add(entityId);
            }

            private static int[] PointEntityIds(Dictionary<Vector2Int, List<int>> index, Vector2Int point)
            {
                if (!index.TryGetValue(point, out var ids)) return Array.Empty<int>();
                return ids.OrderBy(id => id).ToArray();
            }

            private static bool ShouldExposeMapEntity(bool enabled, bool visible, string category)
            {
                if (!enabled || !visible) return false;
                switch (category)
                {
                    case "Utility":
                    case "AI":
                    case "Developer":
                    case "Hidden":
                    case "Trigger":
                        return false;
                    default:
                        return true;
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
                var result = new List<object>();
                foreach (var team in Enumerate(TryMember(Teams, "All")))
                {
                    if (team == null) continue;
                    var id = FirstInt(team, "Id", "TeamId", "TeamID");
                    if (!id.HasValue) continue;
                    result.Add(new
                    {
                        id = id.Value,
                        role = id.Value == AttackingTeamId ? "attacker" : id.Value == DefendingTeamId ? "defender" : "other",
                        name = FirstString(team, "Name", "StoredName"),
                        faction_index = FirstInt(team, "FactionIndex"),
                        alive = FirstBool(team, "IsAlive")
                    });
                }
                return result;
            }

            public List<object> TroopSnapshot()
            {
                var result = new List<object>();
                foreach (var troop in Enumerate(TryMember(Troops, "All")))
                {
                    if (troop == null) continue;
                    var id = FirstInt(troop, "Id");
                    var teamId = FirstInt(troop, "TeamId", "TeamID");
                    if (!id.HasValue || !teamId.HasValue) continue;

                    var stats = TryMember(troop, "Stats");
                    var size = NullableInt(stats == null ? null : TryMember(stats, "Size"));
                    var currentHealth = NullableInt(TryMember(troop, "CurrentHealth"));
                    var totalHealth = NullableInt(TryInvoke(Troops, "GetHealthInStack", troop));
                    var position = NullablePoint(TryMember(troop, "Position"));

                    result.Add(new
                    {
                        id = id.Value,
                        team_id = teamId.Value,
                        reference = StableIdentifier(TryMember(troop, "Reference")),
                        faction_index = FirstInt(troop, "FactionIndex"),
                        unit_index = FirstInt(troop, "UnitIndex"),
                        upgrade_type = StableIdentifier(TryMember(troop, "UpgradeType")),
                        formation_index = FirstInt(troop, "FormationIndex"),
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
                        statuses = StringList(TryMember(troop, "Statuses")),
                        restrictions = StringList(TryMember(troop, "Restrictions")),
                        has_activated_ability = FirstBool(troop, "HasActivatedAbility")
                    });
                }
                return result;
            }

            public object BattleResultSnapshot()
            {
                var attackerTeamId = AttackingTeamId;
                var defenderTeamId = DefendingTeamId;
                var attackerAliveStacks = 0;
                var defenderAliveStacks = 0;
                var attackerUnitsRemaining = 0;
                var defenderUnitsRemaining = 0;

                foreach (var troop in Enumerate(TryMember(Troops, "All")))
                {
                    if (troop == null) continue;
                    var teamId = FirstInt(troop, "TeamId", "TeamID");
                    var stats = TryMember(troop, "Stats");
                    var size = NullableInt(stats == null ? null : TryMember(stats, "Size"));
                    if (!teamId.HasValue || !size.HasValue || size.Value <= 0) continue;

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

                var startUnits = _battleStartUnitsOverride ?? CaptureBattleStartUnits();
                var attackerCasualties = CasualtySummary(startUnits, attackerTeamId);
                var defenderCasualties = CasualtySummary(startUnits, defenderTeamId);
                var casualtiesComplete = Convert.ToBoolean(attackerCasualties["complete"]) &&
                                          Convert.ToBoolean(defenderCasualties["complete"]);

                return new
                {
                    terminal,
                    finalized = IsBattleFinalized,
                    winner_team_id = winnerTeamId,
                    loser_team_id = loserTeamId,
                    draw = string.Equals(attackerOutcome, "draw", StringComparison.Ordinal),
                    outcomes = new object[]
                    {
                        new
                        {
                            team_id = attackerTeamId,
                            role = "attacker",
                            outcome = attackerOutcome,
                            alive_stacks = attackerAliveStacks,
                            units_remaining = attackerUnitsRemaining
                        },
                        new
                        {
                            team_id = defenderTeamId,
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

            private static bool CaptureTeamStartUnits(
                object teamStatistics,
                int fallbackTeamId,
                BattleStartUnitsSnapshot snapshot)
            {
                if (teamStatistics == null) return false;
                var teamId = FirstInt(teamStatistics, "TeamId") ?? fallbackTeamId;
                var rawTroops = TryMember(teamStatistics, "Troops");
                if (rawTroops == null) return false;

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
                    var currentTroop = TryInvoke(Troops, "Get", troopId);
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
                    ["team_id"] = teamId,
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

            public List<object> CommanderSnapshot()
            {
                var result = new List<object>();
                foreach (var commander in Enumerate(TryMember(Commanders, "All")))
                {
                    if (commander == null) continue;
                    var id = FirstInt(commander, "Id");
                    var teamId = FirstInt(commander, "TeamId", "TeamID");
                    if (!id.HasValue || !teamId.HasValue) continue;
                    Dictionary<string, int> essence;
                    try { essence = DictionaryStringInt(Invoke(Commanders, "GetTotalEssenceAmounts", id.Value)); }
                    catch { essence = new Dictionary<string, int>(); }
                    var position = NullablePoint(TryMember(commander, "Position"));
                    result.Add(new
                    {
                        id = id.Value,
                        team_id = teamId.Value,
                        reference = StableIdentifier(TryMember(commander, "Reference")),
                        faction_index = FirstInt(commander, "TeamFactionIndex", "DefinitionFactionIndex"),
                        level = FirstInt(commander, "Level"),
                        alive = FirstBool(commander, "IsAlive"),
                        position = position.HasValue ? Point(position.Value) : null,
                        essence
                    });
                }
                return result;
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

            private static Dictionary<string, int> ReadEssenceValues(object wallet)
            {
                var result = new Dictionary<string, int>();
                if (wallet == null) return result;
                var method = wallet.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                    .FirstOrDefault(m => m.Name == "GetValue" && m.GetParameters().Length == 1 && m.GetParameters()[0].ParameterType.IsEnum);
                if (method == null) return result;
                var essenceType = method.GetParameters()[0].ParameterType;
                foreach (var enumValue in Enum.GetValues(essenceType))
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

            public string Serialize() => Convert.ToString(Invoke(_facade, "Serialize"));
            public void Deserialize(string json) => Invoke(_facade, "Deserialize", json);

            public BacteriaRuntimeSnapshot CaptureBacteriaRuntimeSnapshot()
            {
                if (_battleManager == null)
                    throw new InvalidOperationException("Cannot capture bacteria runtime without a battle manager.");

                var system = Invoke(_battleManager, "GetBacteriaSystem", BattleIdentifier);
                if (system == null)
                    throw new InvalidOperationException(
                        "Could not resolve bacteria system for battle " + BattleIdentifier + ".");

                var changeSet = TryMember(system, "ChangeSet");
                var changeSetDirty = NullableBool(TryMember(changeSet, "IsDirty")) ?? false;
                var flaggedToRebuild = NullableBool(TryMember(system, "IsFlaggedToRebuild")) ?? false;
                var pendingDestroy = TryMember(system, "_bacteriasToDestroy") as ICollection;
                if (changeSetDirty || flaggedToRebuild || (pendingDestroy != null && pendingDestroy.Count != 0))
                {
                    throw new InvalidOperationException(
                        "Refusing to snapshot unsettled bacteria runtime for " + BattleIdentifier +
                        ": change_set_dirty=" + changeSetDirty +
                        ", flagged_to_rebuild=" + flaggedToRebuild +
                        ", pending_destroy=" + (pendingDestroy?.Count ?? 0) + ".");
                }

                var highestChildIdField = FindRuntimeField(State.GetType(), "_highestChildId");
                if (highestChildIdField == null)
                    throw new MissingFieldException(State.GetType().FullName, "_highestChildId");

                var snapshot = new BacteriaRuntimeSnapshot
                {
                    HighestChildId = Convert.ToInt32(highestChildIdField.GetValue(State)),
                    ModifierSets = Enumerate(TryInvoke(system, "GetAllModifiers")).ToList()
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

                return snapshot;
            }

            public void RestoreBacteriaRuntimeSnapshot(BacteriaRuntimeSnapshot snapshot)
            {
                if (snapshot == null) throw new ArgumentNullException(nameof(snapshot));
                if (_battleManager == null)
                    throw new InvalidOperationException("Cannot restore bacteria runtime without a battle manager.");

                var system = Invoke(_battleManager, "GetBacteriaSystem", BattleIdentifier);
                if (system == null)
                    throw new InvalidOperationException(
                        "Could not resolve bacteria system for battle " + BattleIdentifier + ".");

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
                        "Bacteria runtime restore cache mismatch for " + BattleIdentifier +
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

            public void ClearBacteriaRuntimeForPool()
            {
                if (_battleManager == null) return;
                var system = TryInvoke(_battleManager, "GetBacteriaSystem", BattleIdentifier);
                if (system == null) return;
                Invoke(system, "SetupSystem");
                TryInvoke(TryMember(system, "ChangeSet"), "Clear");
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
                var system = Invoke(_battleManager, "GetBacteriaSystem", BattleIdentifier);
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
                var system = Invoke(_battleManager, "GetBacteriaSystem", BattleIdentifier);
                return system == null
                    ? new List<object>()
                    : Enumerate(TryInvoke(system, "GetAllModifiers")).ToList();
            }

            public bool IsBacteriaChangeSetDirty()
            {
                if (_battleManager == null) return false;
                var system = TryInvoke(_battleManager, "GetBacteriaSystem", BattleIdentifier);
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

            public void AppendTroopAbilityActions(ActionEnumeration result, int troopId, int teamId)
            {
                if (_battleManager == null) return;

                object abilityUtility;
                object troop;
                object abilityType;
                try
                {
                    abilityUtility = Invoke(_battleManager, "GetTroopAbilityUtility", BattleIdentifier);
                    troop = Invoke(Troops, "Get", troopId);
                    if (abilityUtility == null || troop == null) return;
                    abilityType = Invoke(abilityUtility, "GetAbilityTypeForTroop", troop);
                }
                catch (Exception ex)
                {
                    result.IncompleteReasons.Add("troop_ability_metadata:" + Unwrap(ex).Message);
                    return;
                }

                var abilityId = abilityType == null ? (int?)null : NullableInt(abilityType);
                var abilityName = abilityType == null ? null : Convert.ToString(abilityType);
                var seenTargets = new HashSet<string>();

                result.AbilityValidationCalls++;
                if (CanUseTroopAbility(troopId, null))
                {
                    result.Actions.Add(new
                    {
                        type = "use_troop_ability",
                        troop_id = troopId,
                        team_id = teamId,
                        ability_id = abilityId,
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
                            troop_id = troopId,
                            team_id = teamId,
                            ability_id = abilityId,
                            ability = abilityName,
                            target = Point(point)
                        });
                    }
                }
            }

            public void AppendSpellActions(ActionEnumeration result, int teamId)
            {
                object currentCommander;
                try { currentCommander = GetMember(Commanders, "Current"); }
                catch { return; }
                if (currentCommander == null) return;

                var definitions = Enumerate(TryInvoke(Spell, "GetAll")).ToList();
                foreach (var definition in definitions)
                {
                    if (definition == null) continue;
                    result.SpellDefinitionsSeen++;
                    var spellId = FirstInt(definition, "Id");
                    if (!spellId.HasValue)
                    {
                        result.IncompleteReasons.Add("spell_without_id");
                        continue;
                    }

                    try
                    {
                        var spellType = GetSpellTypeValue(spellId.Value);
                        var spellName = Convert.ToString(spellType);
                        var tier = Invoke(definition, "GetHighestAvailableTier", currentCommander);
                        if (tier == null) continue;
                        if (!CanAffordSpell(currentCommander, definition)) continue;

                        var effectType = StableIdentifier(TryMember(tier, "EffectType")) ?? "Unknown";
                        var targetType = StableIdentifier(TryMember(tier, "Target")) ?? "Unknown";
                        var targetCount = GetSpellTargetCount(tier, effectType);
                        if (targetCount < 0)
                        {
                            result.IncompleteReasons.Add("spell:" + spellName + ":negative_target_count");
                            continue;
                        }

                        if (targetCount == 0)
                        {
                            var seen = new HashSet<string>();
                            var calls = 0;
                            TryAddSpellAction(
                                result, teamId, spellId.Value, spellName,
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
                            var viableSources = new List<Vector2Int>();
                            var searchNodes = 0;
                            foreach (var source in initialCandidates)
                            {
                                var prefix = new List<Vector2Int> { source };
                                var localEnumeration = new ActionEnumeration();
                                var completion = TryFindSpellCompletion(
                                    teamId, spellId.Value, tier, effectType, targetType, targetCount,
                                    prefix, localEnumeration, ref searchNodes);
                                result.SpellValidationCalls += localEnumeration.SpellValidationCalls;
                                result.SpellTargetCandidateChecks += localEnumeration.SpellTargetCandidateChecks;
                                if (completion != null) viableSources.Add(source);
                                if (searchNodes >= MaxSpellTargetSearchNodes) break;
                            }
                            initialCandidates = viableSources;
                            if (initialCandidates.Count == 0) continue;
                            if (searchNodes >= MaxSpellTargetSearchNodes)
                            {
                                result.IncompleteReasons.Add("spell:" + spellName + ":teleport_search_cap");
                                continue;
                            }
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
                            team_id = teamId,
                            spell_id = spellId.Value,
                            spell = spellName,
                            targeting = new
                            {
                                mode = "factorized",
                                target_count = targetCount,
                                target_type = targetType,
                                effect_type = effectType,
                                options_rpc = "battle.spell_target_options",
                                initial_option_count = initialCandidates.Count
                            }
                        });
                    }
                    catch (Exception ex)
                    {
                        result.IncompleteReasons.Add(
                            "spell:" + spellId.Value + ":" + Unwrap(ex).Message);
                    }
                }
            }

            public object BuildSpellTargetOptions(int teamId, int spellId, List<Vector2Int> selectedTargets, string stateHash)
            {
                var currentCommander = GetMember(Commanders, "Current");
                if (currentCommander == null)
                    throw new InvalidOperationException("No current commander is available for spell targeting.");

                var definition = FindSpellDefinition(spellId)
                    ?? throw new InvalidOperationException("Spell definition not found for id " + spellId + ".");
                var spellType = GetSpellTypeValue(spellId);
                var spellName = Convert.ToString(spellType);
                var tier = Invoke(definition, "GetHighestAvailableTier", currentCommander)
                    ?? throw new InvalidOperationException("Spell has no tier available to the current commander.");
                var effectType = StableIdentifier(TryMember(tier, "EffectType")) ?? "Unknown";
                var targetType = StableIdentifier(TryMember(tier, "Target")) ?? "Unknown";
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
                return new
                {
                    schema = "soc-spell-targets/0.4.2-factorized1",
                    battle_identifier = BattleIdentifier,
                    state_hash = stateHash,
                    actor = new
                    {
                        troop_id = hasActor ? (int?)actorTroopId : null,
                        team_id = hasActor ? (int?)actorTeamId : null
                    },
                    stale = false,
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

            public object ResolveSpellChoice(
                int teamId,
                int spellId,
                string stateHash,
                int maxNodes,
                double maxMs)
            {
                var timer = System.Diagnostics.Stopwatch.StartNew();
                var currentCommander = GetMember(Commanders, "Current");
                if (currentCommander == null)
                    throw new InvalidOperationException("No current commander is available for spell resolution.");

                var definition = FindSpellDefinition(spellId)
                    ?? throw new InvalidOperationException("Spell definition not found for id " + spellId + ".");
                var spellType = GetSpellTypeValue(spellId);
                var spellName = Convert.ToString(spellType);
                var tier = Invoke(definition, "GetHighestAvailableTier", currentCommander)
                    ?? throw new InvalidOperationException("Spell has no tier available to the current commander.");
                var effectType = StableIdentifier(TryMember(tier, "EffectType")) ?? "Unknown";
                var targetType = StableIdentifier(TryMember(tier, "Target")) ?? "Unknown";
                var targetCount = GetSpellTargetCount(tier, effectType);

                var validationCalls = 0;
                var candidateChecks = 0;
                var searchNodes = 0;
                var exhausted = false;
                List<Vector2Int> completion = null;

                if (targetCount == 0)
                {
                    searchNodes = 1;
                    validationCalls = 1;
                    if (CanCastSpell(teamId, spellId, new List<Vector2Int>()))
                        completion = new List<Vector2Int>();
                }
                else
                {
                    completion = TryFindSpellCompletionBounded(
                        teamId, spellId, tier, effectType, targetType, targetCount,
                        new List<Vector2Int>(), ref validationCalls, ref candidateChecks,
                        ref searchNodes, maxNodes, maxMs, timer, ref exhausted);
                }

                if (completion != null)
                {
                    validationCalls++;
                    if (!CanCastSpell(teamId, spellId, completion))
                        completion = null;
                }

                timer.Stop();
                object action = null;
                if (completion != null)
                {
                    action = new
                    {
                        type = "cast_spell",
                        team_id = teamId,
                        spell_id = spellId,
                        spell = spellName,
                        targets = completion.Select(Point).ToList()
                    };
                }

                return new
                {
                    schema = "soc-spell-resolution/0.4.3.3",
                    battle_identifier = BattleIdentifier,
                    state_hash = stateHash,
                    spell_id = spellId,
                    spell = spellName,
                    target_count = targetCount,
                    target_type = targetType,
                    effect_type = effectType,
                    resolved = completion != null,
                    stale_action = false,
                    stale_reason = (string)null,
                    incomplete = false,
                    incomplete_reason = completion == null && !exhausted
                        ? "no_legal_target_completion"
                        : null,
                    resolution_exhausted = exhausted,
                    resolution_nodes = searchNodes,
                    action,
                    diagnostics = new
                    {
                        elapsed_ms = timer.Elapsed.TotalMilliseconds,
                        spell_validation_calls = validationCalls,
                        spell_target_candidate_checks = candidateChecks,
                        max_nodes = maxNodes,
                        max_ms = maxMs
                    }
                };
            }

            private List<Vector2Int> TryFindSpellCompletionBounded(
                int teamId,
                int spellId,
                object tier,
                string effectType,
                string targetType,
                int targetCount,
                List<Vector2Int> prefix,
                ref int validationCalls,
                ref int candidateChecks,
                ref int searchNodes,
                int maxNodes,
                double maxMs,
                System.Diagnostics.Stopwatch timer,
                ref bool exhausted)
            {
                if (searchNodes >= maxNodes || timer.Elapsed.TotalMilliseconds >= maxMs)
                {
                    exhausted = true;
                    return null;
                }
                searchNodes++;

                if (prefix.Count == targetCount)
                {
                    validationCalls++;
                    return CanCastSpell(teamId, spellId, prefix)
                        ? new List<Vector2Int>(prefix)
                        : null;
                }

                var localValidationCalls = 0;
                var localCandidateChecks = 0;
                var candidates = GetRawSpellTargetCandidates(
                    teamId, spellId, tier, effectType, targetType, targetCount,
                    prefix, ref localValidationCalls, ref localCandidateChecks);
                validationCalls += localValidationCalls;
                candidateChecks += localCandidateChecks;

                if (timer.Elapsed.TotalMilliseconds >= maxMs)
                {
                    exhausted = true;
                    return null;
                }

                // GetRawSpellTargetCandidates performs authoritative CanCastSpell
                // validation on the final target stage. Return the first such completion
                // directly instead of validating it a second time.
                if (prefix.Count == targetCount - 1)
                {
                    if (candidates.Count == 0) return null;
                    var completed = new List<Vector2Int>(prefix) { candidates[0] };
                    return completed;
                }

                foreach (var candidate in candidates)
                {
                    if (searchNodes >= maxNodes || timer.Elapsed.TotalMilliseconds >= maxMs)
                    {
                        exhausted = true;
                        return null;
                    }
                    var next = new List<Vector2Int>(prefix) { candidate };
                    var completion = TryFindSpellCompletionBounded(
                        teamId, spellId, tier, effectType, targetType, targetCount,
                        next, ref validationCalls, ref candidateChecks, ref searchNodes,
                        maxNodes, maxMs, timer, ref exhausted);
                    if (completion != null) return completion;
                    if (exhausted) return null;
                }

                return null;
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
                    try
                    {
                        var targets = Invoke(handler, "GetTargetsForSpell", spellType, tier, point);
                        if (CountEnumerable(targets) > 0) candidates.Add(point);
                    }
                    catch
                    {
                        // Final CanCast validation remains authoritative. A point the
                        // game handler cannot describe is not a player-facing anchor.
                    }
                }
                return candidates;
            }

            private List<Vector2Int> TeleportSourceCandidates(int teamId, string targetType)
            {
                var result = new List<Vector2Int>();
                foreach (var troop in Enumerate(TryMember(Troops, "All")))
                {
                    if (troop == null || !ReadTroopAlive(troop)) continue;
                    var point = NullablePoint(TryMember(troop, "Position"));
                    var troopTeam = NullableInt(TryMember(troop, "TeamId"));
                    if (!point.HasValue || !troopTeam.HasValue) continue;
                    if (targetType == "Friendly" && troopTeam.Value != teamId) continue;
                    if (targetType == "Enemy" && troopTeam.Value == teamId) continue;
                    result.Add(point.Value);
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
                foreach (var definition in Enumerate(TryInvoke(Spell, "GetAll")))
                {
                    if (definition == null) continue;
                    if (FirstInt(definition, "Id") == spellId) return definition;
                }
                return null;
            }

            private bool CanAffordSpell(object commander, object definition)
            {
                try
                {
                    var wallet = GetMember(commander, "EssenceWallet");
                    return Convert.ToBoolean(Invoke(wallet, "CanAffordToCast", definition));
                }
                catch
                {
                    // If a future build changes the wallet API, completion search still
                    // goes through CanCastSpell and will safely reject unaffordable spells.
                    return true;
                }
            }

            private int GetSpellTargetCount(object tier, string effectType)
            {
                try
                {
                    if (Convert.ToBoolean(Invoke(tier, "IsCastedInstantly"))) return 0;
                }
                catch
                {
                    // Fall through to metadata.
                }
                if (effectType == "Teleport") return 2;
                return FirstInt(tier, "AmountOfTargets") ?? 0;
            }

            private bool TryAddSpellAction(
                ActionEnumeration result,
                int teamId,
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
                    team_id = teamId,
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

            public double TerminalRewardForTeam(int teamId)
            {
                try
                {
                    var otherTeamId = Convert.ToInt32(Invoke(Teams, "GetOtherTeamId", teamId));
                    var aliveOwn = CountEnumerable(Invoke(Troops, "GetAliveTroopsForTeam", teamId));
                    var aliveOther = CountEnumerable(Invoke(Troops, "GetAliveTroopsForTeam", otherTeamId));
                    if (aliveOwn > 0 && aliveOther == 0) return 1.0;
                    if (aliveOther > 0 && aliveOwn == 0) return -1.0;
                }
                catch
                {
                    // Terminal reward is a convenience for the smoke environment.
                    // Unknown/surrender edge cases remain neutral until the battle
                    // result payload is bound explicitly.
                }
                return 0.0;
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
