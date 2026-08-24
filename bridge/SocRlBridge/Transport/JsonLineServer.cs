using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using Newtonsoft.Json;
using SocRlBridge.Protocol;

namespace SocRlBridge.Transport
{
    internal sealed class JsonLineServer : IDisposable
    {
        // Endpoint-specific validators apply much smaller semantic limits.  This
        // transport ceiling exists before JSON parsing so one unterminated or huge
        // line cannot force an unbounded string allocation on the bridge process.
        private const int MaxRequestCharacters = 8 * 1024 * 1024;
        private readonly int _port;
        private readonly Func<BridgeRequest, BridgeResponse> _dispatch;
        private readonly Action<string> _logInfo;
        private readonly Action<string> _logError;
        private TcpListener _listener;
        private Thread _thread;
        private volatile bool _running;

        public bool IsRunning => _running;

        public JsonLineServer(
            int port,
            Func<BridgeRequest, BridgeResponse> dispatch,
            Action<string> logInfo,
            Action<string> logError)
        {
            _port = port;
            _dispatch = dispatch ?? throw new ArgumentNullException(nameof(dispatch));
            _logInfo = logInfo;
            _logError = logError;
        }

        public void Start()
        {
            if (_running) return;
            _listener = new TcpListener(IPAddress.Loopback, _port);
            _listener.Start();
            _running = true;
            _thread = new Thread(Run) { IsBackground = true, Name = "SoC-RL bridge" };
            _thread.Start();

            var endpoint = _listener.LocalEndpoint != null
                ? _listener.LocalEndpoint.ToString()
                : "127.0.0.1:" + _port;
            _logInfo("Listening on " + endpoint + "; server thread started");
        }

        private void Run()
        {
            _logInfo("Bridge server thread entered Run() on managed thread " + Thread.CurrentThread.ManagedThreadId);
            try
            {
                while (_running)
                {
                    try
                    {
                        using (var client = _listener.AcceptTcpClient())
                        {
                            client.NoDelay = true;
                            HandleClient(client);
                        }
                    }
                    catch (SocketException ex) when (!_running)
                    {
                        _logInfo("Bridge server accept interrupted during shutdown: " + ex.SocketErrorCode);
                        return;
                    }
                    catch (Exception ex)
                    {
                        _logError("Bridge server error: " + ex);
                        Thread.Sleep(100);
                    }
                }
            }
            finally
            {
                _logInfo("Bridge server thread exiting; running=" + _running);
            }
        }

        private void HandleClient(TcpClient client)
        {
            _logInfo("Python client connected from " + client.Client.RemoteEndPoint);
            using (var stream = client.GetStream())
            {
            // The JSON wire contract is strict UTF-8. Replacement fallback would
            // silently normalize malformed bytes before the closed JSON and
            // identifier validators can see them.
            var strictUtf8 = new UTF8Encoding(
                encoderShouldEmitUTF8Identifier: false,
                throwOnInvalidBytes: true);
            using (var reader = new StreamReader(stream, strictUtf8, false, 8192, true))
            using (var writer = new StreamWriter(stream, strictUtf8, 8192, true) { AutoFlush = true })
            {
                string line;
                while (_running && (line = ReadBoundedLine(reader)) != null)
                {
                    BridgeResponse response;
                    BridgeRequest request = null;
                    string responseId = null;
                    try
                    {
                        if (!BridgeRequest.TryParseStrict(
                                line,
                                out request,
                                out responseId,
                                out var validationError))
                        {
                            response = BridgeResponse.Failure(
                                responseId,
                                "invalid_request",
                                validationError);
                        }
                        else if (request.protocol != ProtocolConstants.Version)
                        {
                            response = BridgeResponse.Failure(
                                request.id,
                                "protocol_mismatch",
                                "Expected " + ProtocolConstants.Version + ", got " + request.protocol);
                        }
                        else
                        {
                            _logInfo(
                                "RPC " + request.method + " received; dispatching from managed thread " +
                                Thread.CurrentThread.ManagedThreadId);
                            response = _dispatch(request);
                            if (response == null)
                                throw new InvalidOperationException(
                                    "RPC dispatcher returned a null response.");
                            _logInfo("RPC " + request.method + " completed");
                        }
                    }
                    catch (Exception ex)
                    {
                        _logError("RPC handling failed: " + ex);
                        response = BridgeResponse.Failure(
                            request?.id ?? responseId,
                            "bridge_transport_error",
                            ex.Message,
                            ex.ToString());
                    }

                    writer.WriteLine(JsonConvert.SerializeObject(response, Formatting.None));
                }
            }
            }
            _logInfo("Python client disconnected");
        }

        private static string ReadBoundedLine(TextReader reader)
        {
            if (reader == null) throw new ArgumentNullException(nameof(reader));
            var line = new StringBuilder();
            while (true)
            {
                var next = reader.Read();
                if (next < 0)
                {
                    if (line.Length == 0) return null;
                    break;
                }
                if (next == '\n') break;
                if (line.Length >= MaxRequestCharacters)
                {
                    throw new InvalidDataException(
                        "Bridge request line exceeds the transport character limit.");
                }
                line.Append((char)next);
            }
            if (line.Length > 0 && line[line.Length - 1] == '\r')
                line.Length--;
            return line.ToString();
        }

        public void Dispose()
        {
            if (!_running) return;
            _logInfo("Disposing bridge server");
            _running = false;
            try { _listener?.Stop(); } catch (Exception ex) { _logError("Listener stop failed: " + ex); }
            if (_thread != null && _thread.IsAlive && Thread.CurrentThread != _thread)
                _thread.Join(1000);
        }
    }
}
