using System;
using System.Threading;
using System.Threading.Tasks;
using BepInEx;
using BepInEx.Configuration;
using HarmonyLib;
using Newtonsoft.Json.Linq;
using SocRlBridge.Game;
using SocRlBridge.Protocol;
using SocRlBridge.Transport;
using UnityEngine;

namespace SocRlBridge
{
    internal static class BridgeMetadata
    {
        public const string Version = "0.5.3.3";
    }

    [BepInPlugin("dev.socrl.bridge", "SoC RL Bridge", BridgeMetadata.Version)]
    public sealed class BridgePlugin : BaseUnityPlugin
    {
        private const int Port = 47111;
        private const string BattleManagerTypeName = "SongsOfConquest.Common.Battle.BattleManager";
        private static readonly object LifecyclePatchLock = new object();
        private static ReflectionSocGameAdapter _lifecycleAdapter;
        private static bool _lifecyclePatchInstalled;

        private JsonLineServer _server;
        private IGameAdapter _adapter;
        private SynchronizationContext _unityContext;
        private int _unityThreadId;
        private string _gameVersion;
        private string _unityVersion;
        private string _runtimePlatform;
        private ConfigEntry<string> _fairStochasticOperatorAllowlist;
        private bool _quitting;

        private void Awake()
        {
            // Capture Unity's synchronization context while BepInEx invokes Awake on
            // the game thread. RPCs can then marshal work back to the Unity thread
            // without relying on this MonoBehaviour's Update() lifetime.
            _unityContext = SynchronizationContext.Current;
            _unityThreadId = Thread.CurrentThread.ManagedThreadId;
            _gameVersion = Application.version;
            _unityVersion = Application.unityVersion;
            _runtimePlatform = Application.platform.ToString();

            if (_unityContext == null)
                throw new InvalidOperationException("Unity SynchronizationContext was null in BridgePlugin.Awake()");

            Logger.LogInfo(
                "SoC RL Bridge " + BridgeMetadata.Version + " Awake on managed thread " + _unityThreadId +
                "; sync_context=" + _unityContext.GetType().FullName);

            var reflectionAdapter = GetOrCreateReflectionAdapter();
            _fairStochasticOperatorAllowlist = Config.Bind(
                "FairStochastic",
                "OperatorAuthorizationAllowlistJson",
                string.Empty,
                "Closed soc-fair-stochastic-operator-allowlist/1 JSON. " +
                "The empty default authorizes no production stochastic session.");
            ConfigureFairStochasticOperatorAllowlist(reflectionAdapter);
            _fairStochasticOperatorAllowlist.SettingChanged += (_, __) =>
                ConfigureFairStochasticOperatorAllowlist(reflectionAdapter);
            _adapter = reflectionAdapter;
            InstallBattleManagerLifecyclePatch(reflectionAdapter);
            if (!reflectionAdapter.InitializeFairStochasticRngControl())
            {
                Logger.LogWarning(
                    "Fair stochastic RNG control could not be closed during Awake; " +
                    "productive stochastic session open will remain fail-closed.");
            }
            _server = new JsonLineServer(
                Port,
                DispatchThreadSafe,
                msg => Logger.LogInfo(msg),
                msg => Logger.LogError(msg));
            _server.Start();

            Application.quitting += HandleApplicationQuitting;
            Logger.LogInfo(
                "SoC RL Bridge " + BridgeMetadata.Version +
                " loaded. Live/simulation contracts and stale-action guards enabled.");
        }

        private BridgeResponse DispatchThreadSafe(BridgeRequest request)
        {
            // JsonLineServer performs the raw-envelope check. Keep the typed dispatch
            // boundary defensive as well so future in-process callers cannot bypass
            // the same public request contract.
            var validationError = BridgeRequest.ValidationError(request);
            if (validationError != null)
                return BridgeResponse.Failure(
                    request?.id,
                    "invalid_request",
                    validationError);
            if (request.protocol != ProtocolConstants.Version)
                return BridgeResponse.Failure(
                    request.id,
                    "protocol_mismatch",
                    "Expected " + ProtocolConstants.Version + ", got " + request.protocol);

            // Ping is pure bridge metadata, so answer it directly on the socket
            // thread. This gives us a transport health check even if Unity main-thread
            // dispatch ever becomes unhealthy.
            if (request.method == "ping")
                return Dispatch(request);

            if (Thread.CurrentThread.ManagedThreadId == _unityThreadId)
                return Dispatch(request);

            var completion = new TaskCompletionSource<BridgeResponse>();
            _unityContext.Post(_ =>
            {
                try
                {
                    completion.SetResult(Dispatch(request));
                }
                catch (Exception ex)
                {
                    completion.SetResult(
                        BridgeResponse.Failure(
                            request.id,
                            "game_adapter_error",
                            InnermostMessage(ex),
                            ex.ToString()));
                }
            }, null);

            return completion.Task.GetAwaiter().GetResult();
        }

        private BridgeResponse Dispatch(BridgeRequest request)
        {
            var parameters = request.@params ?? new JObject();
            switch (request.method)
            {
                case "ping":
                    return BridgeResponse.Success(request.id, new
                    {
                        bridge = "SocRlBridge",
                        bridge_version = BridgeMetadata.Version,
                        protocol = ProtocolConstants.Version,
                        game_version = _gameVersion,
                        unity_version = _unityVersion,
                        runtime_platform = _runtimePlatform,
                        dispatch = "unity-synchronization-context"
                    });

                case "capabilities":
                    return BridgeResponse.Success(request.id, _adapter.Capabilities());

                default:
                    if (request.method != null && request.method.StartsWith("battle.", StringComparison.Ordinal))
                        return BridgeResponse.Success(
                            request.id,
                            _adapter.HandleBattleRequest(request.method, parameters));
                    return BridgeResponse.Failure(
                        request.id,
                        "unknown_method",
                        "Unknown RPC method: " + request.method);
            }
        }

        private void OnEnable()
        {
            Logger.LogInfo("SoC RL Bridge OnEnable");
        }

        private static void InstallBattleManagerLifecyclePatch(ReflectionSocGameAdapter adapter)
        {
            if (adapter == null) throw new ArgumentNullException(nameof(adapter));
            lock (LifecyclePatchLock)
            {
                _lifecycleAdapter = adapter;
                if (_lifecyclePatchInstalled) return;

                var battleManagerType = AccessTools.TypeByName(BattleManagerTypeName)
                    ?? throw new TypeLoadException(
                        "Could not install simulation lifecycle safety hook: " + BattleManagerTypeName);
                var dispose = AccessTools.DeclaredMethod(battleManagerType, "Dispose")
                    ?? throw new MissingMethodException(BattleManagerTypeName, "Dispose");
                var prefix = AccessTools.DeclaredMethod(
                    typeof(BridgePlugin), nameof(BeforeBattleManagerDispose));
                var finalizer = AccessTools.DeclaredMethod(
                    typeof(BridgePlugin), nameof(AfterBattleManagerDispose));
                var prefixPatch = new HarmonyMethod(prefix) { priority = Priority.First };
                var finalizerPatch = new HarmonyMethod(finalizer) { priority = Priority.Last };
                new Harmony("dev.socrl.bridge.simulation-lifecycle").Patch(
                    dispose,
                    prefix: prefixPatch,
                    finalizer: finalizerPatch);
                _lifecyclePatchInstalled = true;
            }
        }

        private static ReflectionSocGameAdapter GetOrCreateReflectionAdapter()
        {
            lock (LifecyclePatchLock)
            {
                if (_lifecycleAdapter == null)
                    _lifecycleAdapter = new ReflectionSocGameAdapter();
                return _lifecycleAdapter;
            }
        }

        private void ConfigureFairStochasticOperatorAllowlist(
            ReflectionSocGameAdapter adapter)
        {
            if (adapter == null) throw new ArgumentNullException(nameof(adapter));
            var document = _fairStochasticOperatorAllowlist?.Value ?? string.Empty;
            var configured = adapter.ConfigureFairStochasticOperatorAuthorizationAllowlist(
                document);
            if (string.IsNullOrWhiteSpace(document))
            {
                Logger.LogInfo(
                    "Fair stochastic operator allowlist is empty; production session open remains disabled.");
            }
            else if (!configured)
            {
                Logger.LogError(
                    "Fair stochastic operator allowlist is invalid; production session open remains disabled.");
            }
            else
            {
                // Never log the document, entries, evidence digests, or canonical
                // configuration digest.  They are operator trust material.
                Logger.LogInfo(
                    "Fair stochastic operator allowlist loaded; exact runtime/evidence pins are private.");
            }
        }

        private static void BeforeBattleManagerDispose(object __instance)
        {
            try
            {
                _lifecycleAdapter?.PrepareForBattleManagerDisposal(__instance);
            }
            catch (Exception ex)
            {
                // A safety-hook failure must never replace/abort Songs of Conquest's
                // own disposal. The adapter method is best-effort per route as well;
                // this outer guard protects teardown from unforeseen bridge bugs.
                SafeLifecycleLog("CombatGod BattleManager pre-disposal hook failed", ex);
            }
        }

        private static Exception AfterBattleManagerDispose(object __instance, Exception __exception)
        {
            try
            {
                _lifecycleAdapter?.CompleteBattleManagerDisposal(__instance, __exception);
                return __exception;
            }
            catch (Exception cleanupError)
            {
                SafeLifecycleLog("CombatGod BattleManager disposal finalization failed", cleanupError);
                return __exception;
            }
        }

        private static void SafeLifecycleLog(string message, Exception error)
        {
            try { Debug.LogError(message + ": " + error); }
            catch { }
        }

        private void OnDisable()
        {
            Logger.LogWarning("SoC RL Bridge OnDisable (quitting=" + _quitting + ")");
        }

        private void OnDestroy()
        {
            // The game destroys the BepInEx component during its own scene/lifecycle
            // setup on this Proton build. The transport deliberately survives this;
            // it owns a delegate to this managed object and dispatches through Unity's
            // global SynchronizationContext instead of Update().
            Logger.LogWarning(
                "SoC RL Bridge OnDestroy (quitting=" + _quitting +
                "). Listener intentionally remains alive.");

            if (_quitting)
                _server?.Dispose();
        }

        private static string InnermostMessage(Exception ex)
        {
            if (ex == null) return "unknown error";
            while (ex.InnerException != null) ex = ex.InnerException;
            return ex.GetType().Name + ": " + ex.Message;
        }

        private void OnApplicationQuit()
        {
            HandleApplicationQuitting();
        }

        private void HandleApplicationQuitting()
        {
            if (_quitting) return;
            _quitting = true;
            Logger.LogInfo("SoC RL Bridge application quitting; stopping listener");
            _server?.Dispose();
            try
            {
                (_adapter as ReflectionSocGameAdapter)?
                    .DisposeDecisionLeaseIntegration();
            }
            catch (Exception ex)
            {
                SafeLifecycleLog(
                    "CombatGod decision-lease shutdown cleanup failed", ex);
            }
        }
    }
}
