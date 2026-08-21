using Newtonsoft.Json.Linq;

namespace SocRlBridge.Game
{
    /// <summary>
    /// The only layer that is allowed to know Songs of Conquest internals.
    /// Everything above this boundary is stable research-platform code.
    /// </summary>
    internal interface IGameAdapter
    {
        object Capabilities();
        object HandleBattleRequest(string method, JObject parameters);
    }
}
