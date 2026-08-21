using System.Threading.Tasks;
using SocRlBridge.Protocol;

namespace SocRlBridge.Transport
{
    internal sealed class PendingCall
    {
        public BridgeRequest Request { get; }
        public TaskCompletionSource<BridgeResponse> Completion { get; }

        public PendingCall(BridgeRequest request)
        {
            Request = request;
            Completion = new TaskCompletionSource<BridgeResponse>();
        }
    }
}
