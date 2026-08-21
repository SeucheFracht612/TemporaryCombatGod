using System;
using Newtonsoft.Json.Linq;

namespace SocRlBridge.Game
{
    internal sealed class UnboundGameAdapter : IGameAdapter
    {
        public object Capabilities()
        {
            return new
            {
                game_bound = false,
                battle_reset = false,
                battle_observe = false,
                battle_legal_actions = false,
                battle_step = false,
                battle_state_restore = false,
                deterministic_replay = false,
                note = "Bridge transport is alive; Songs of Conquest battle bindings are not implemented yet."
            };
        }

        public object HandleBattleRequest(string method, JObject parameters)
        {
            throw new NotSupportedException(
                "Songs of Conquest adapter is not bound yet. Reverse-engineer the battle/autoplay assemblies, then implement IGameAdapter. Requested method: " + method
            );
        }
    }
}
