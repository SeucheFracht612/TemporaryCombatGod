using Newtonsoft.Json.Linq;

namespace SocRlBridge.Protocol
{
    internal sealed class BridgeRequest
    {
        public string protocol { get; set; }
        public string id { get; set; }
        public string method { get; set; }
        public JObject @params { get; set; }
    }
}
