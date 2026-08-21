namespace SocRlBridge.Protocol
{
    internal sealed class BridgeResponse
    {
        public string protocol { get; set; } = ProtocolConstants.Version;
        public string id { get; set; }
        public bool ok { get; set; }
        public object result { get; set; }
        public BridgeError error { get; set; }

        public static BridgeResponse Success(string id, object result)
        {
            return new BridgeResponse { id = id, ok = true, result = result };
        }

        public static BridgeResponse Failure(string id, string code, string message, object data = null)
        {
            return new BridgeResponse
            {
                id = id,
                ok = false,
                error = new BridgeError { code = code, message = message, data = data }
            };
        }
    }

    internal sealed class BridgeError
    {
        public string code { get; set; }
        public string message { get; set; }
        public object data { get; set; }
    }
}
