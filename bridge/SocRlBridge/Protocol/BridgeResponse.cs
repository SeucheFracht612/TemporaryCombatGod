using System;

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
            if (string.IsNullOrWhiteSpace(id))
                throw new ArgumentException("Successful response id must be non-empty.", nameof(id));
            return new BridgeResponse { id = id, ok = true, result = result };
        }

        public static BridgeResponse Failure(string id, string code, string message, object data = null)
        {
            if (string.IsNullOrWhiteSpace(code))
                throw new ArgumentException("Failure code must be non-empty.", nameof(code));
            if (string.IsNullOrWhiteSpace(message))
                throw new ArgumentException("Failure message must be non-empty.", nameof(message));
            return new BridgeResponse
            {
                id = id,
                ok = false,
                error = new BridgeError { code = code, message = message, data = data }
            };
        }

        // Newtonsoft honors these convention methods. They make success and failure
        // disjoint wire shapes instead of serializing the forbidden branch as null.
        public bool ShouldSerializeresult() => ok;
        public bool ShouldSerializeerror() => !ok;
    }

    internal sealed class BridgeError
    {
        public string code { get; set; }
        public string message { get; set; }
        public object data { get; set; }

        public bool ShouldSerializedata() => data != null;
    }
}
