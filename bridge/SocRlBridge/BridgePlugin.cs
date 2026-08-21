using System;
using System.Threading;
using System.Threading.Tasks;
using BepInEx;
using Newtonsoft.Json.Linq;
using SocRlBridge.Game;
using SocRlBridge.Protocol;
using SocRlBridge.Transport;
using UnityEngine;

namespace SocRlBridge
{
    [BepInPlugin("dev.socrl.bridge", "SoC RL Bridge", "0.4.5.8")]
    public sealed class BridgePlugin : BaseUnityPlugin
    {
        private const int Port = 47111;

        private JsonLineServer _server;
        private IGameAdapter _adapter;
        private SynchronizationContext _unityContext;
        private int _unityThreadId;
        private bool _quitting;

        private void Awake()
        {
            // Capture Unity's synchronization context while BepInEx invokes Awake on
            // the game thread. RPCs can then marshal work back to the Unity thread
            // without relying on this MonoBehaviour's Update() lifetime.
            _unityContext = SynchronizationContext.Current;
            _unityThreadId = Thread.CurrentThread.ManagedThreadId;

            if (_unityContext == null)
                throw new InvalidOperationException("Unity SynchronizationContext was null in BridgePlugin.Awake()");

            Logger.LogInfo(
                "SoC RL Bridge 0.4.5.8 Awake on managed thread " + _unityThreadId +
                "; sync_context=" + _unityContext.GetType().FullName);

            _adapter = new ReflectionSocGameAdapter();
            _server = new JsonLineServer(
                Port,
                DispatchThreadSafe,
                msg => Logger.LogInfo(msg),
                msg => Logger.LogError(msg));
            _server.Start();

            Application.quitting += HandleApplicationQuitting;
            Logger.LogInfo(
                "SoC RL Bridge 0.4.5.8 loaded. Live/simulation contracts and stale-action guards enabled.");
        }

        private BridgeResponse DispatchThreadSafe(BridgeRequest request)
        {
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
                        bridge_version = "0.4.5.8",
                        protocol = ProtocolConstants.Version,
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
        }
    }
}
