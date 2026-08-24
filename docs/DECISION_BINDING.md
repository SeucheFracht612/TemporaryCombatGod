# Battle roles and private decision bindings

Decision-binding syntax contract: `soc-decision-binding/1`

The Python controller and reflection bridge both implement this private contract.
It changes controller RPC coordination, but token/session values remain absent
from nominal policy objects, artifacts and model inputs.

## Semantic battle roles

`BattleRole` is the exact closed label `"attacker" | "defender"`. A role is a
controller-facing way to assign a policy, selector, participant, or reward
perspective before a battle's opaque dynamic identities exist. It is not team `0`
or team `1`, an initiative order, a board side, an array position, a tensor scalar,
or an ordering key.

After the first sanitized observation establishes both opaque team references, a
`BattleRoleBijection` binds exactly one distinct `TeamRef` to each role. Lookups
work in both directions. Swapping the two refs swaps their role meaning; refs from
a new root require a new binding. The helper accepts only canonical `tm_...`
references from `soc-opaque-battle-identity/1`, never team integers or ordinals.

## Decision tokens

A `DecisionToken` has the prefix `dec_` followed by exactly 128 bits (16 bytes)
encoded as 22 characters of canonical unpadded base64url. Validators require an
exact Python `str`, reject coercion and string subclasses, enforce the alphabet and
length, and reject noncanonical base64 pad bits by decode/re-encode roundtrip.

The syntax helper (used by the deterministic fake's controller boundary and by
contract tests) generates tokens only from the operating system CSPRNG. The
production reflection bridge issues its own tokens under the same rule. Neither
accepts a seed or derivation input. A token must never be derived from an
EngineState hash, serializer ID, hidden RNG state/cursor, opaque object reference,
team role, action index, fixture ordinal, or other game data. Its 128-bit payload is
a collision-security width, not a semantic or model feature.

The controller uses the token as transient, battle-local coordination
metadata to bind one decision lease to the exact privately held public decision
state. The bridge must compare it privately when resolving an action and must
invalidate or consume it when that decision state changes.

## Required controller handshake

The 1.0 controller integration uses a bridge-issued token as one short-lived
decision lease. It is not computed by Python from an observation and is never a
public replacement for `state_hash`.

1. The controller obtains an observation envelope. At a nonterminal decision with
   a resolved active actor, its private `control` section contains the new lease;
   the projected `AgentObservation` does not. A terminal/no-actor observation has
   `decision_token: null` and no lease is invented.
2. The controller presents that lease when requesting authoritative legal actions.
   The bridge verifies that the decision point still matches and privately binds
   the exact SoC-produced action set to the lease. The projected `LegalActionSet`
   contains neither the lease nor a state hash.
3. Factorized target queries retain the same private lease and may only refine a
   spell choice that was present in its bound legal-action set.
4. `step(action)` presents the lease and an exact member of the bound action set.
   SoC's validators remain authoritative. The lease is consumed before the
   exactly-once step callback; a pre-execution mismatch is stale, while a callback
   failure is not mislabeled as stale.

Only one unresolved lease may be active per controller-owned battle environment.
Issuing a new observation lease invalidates the previous unresolved lease. Reset,
restore, fork, destroy and authority transfer invalidate it; an accepted step
consumes it. Decision leases are intentionally not captured by `EngineState`,
so restoring an exact snapshot cannot resurrect a formerly usable action token.

The bridge must retain a bounded owner-bound terminal result for a consumed lease.
A retry with the same lease and exact action after a lost acknowledgement returns
the same result without executing the action twice. Reusing the lease with a
different action, battle, simulation, fork, or owner fails closed with a generic
structured control-flow result; error text must not reveal which private check
failed.

That retained terminal result is a token-free sanitized transition. It does not
issue or retain the next observation lease. Before the next legal-action query the
controller refreshes the private observation envelope and checks its public
projection against the transition's next `AgentObservation`. This keeps an old
lost-ack retry from replacing or invalidating a newer decision lease. An empty
authoritative mask remains a valid bound set (for example an incomplete fail-closed
enumeration); it simply has no member that can be consumed by `step`.

## Hidden-only races

A private full-state mismatch is not automatically policy-visible evidence. The
policy facade must not forward raw state-hash reasons, token status, or a distinct
"hidden state changed" bit. If a step is proven not to have executed and a refresh
produces an observation and authoritative legal-action set that are byte-for-byte
identical in their public projections, the facade may renew the private lease and
retry the same action once without notifying the policy. If the public decision
state changed, the facade returns one generic stale-decision control-flow result
with the newly visible observation. A legal-mask difference that cannot be
explained by legitimate policy-visible state is an information-flow qualification
failure, not a new policy feature.

The token is deliberately absent from all policy-facing and persisted artifacts:

- never include it in `AgentObservation` or its tensorization;
- never include it in `LegalActionSet` or an individual public action;
- never expose it to a policy/value callback;
- never include it in a sanitized `Transition`, episode artifact, replay, Gym
  `info`, benchmark receipt, or model input;
- never use lexical order, decoded numeric value, or token generation order as a
  tie-breaker.

It is private coordination metadata, not an authentication credential. It should
still be omitted from normal logs and error text because exposing it would reveal
an active decision lease. Syntax validation alone does not prove freshness,
ownership, existence, or a match to the current decision; the integrated private
decision-lease registry establishes those properties and fails stale tokens as
normal structured control flow.

## Controller-session ownership

The Python controller owns one OS-CSPRNG `controller_session` capability for the
lifetime of its low-level environment. It is sent only in private decision-facade
RPC parameters and is never returned in an observation, mask, transition,
exception, log, or persisted artifact. It remains stable when the TCP transport
reconnects, so retrying a step whose acknowledgement was lost still names the same
owner. A socket/remote-endpoint identity is insufficient because a lost connection
is precisely when idempotent replay is needed. A new environment/controller session
cannot adopt another session's active or terminal lease even if application code
copies a decision token.

Engine-controller lifecycle RPCs keep their existing creation/state ownership
credentials and carry no controller session. After validating those credentials,
the bridge invalidates the current decision owner through an authority-only
internal path. A fork child has no inherited session or lease and is first claimed
by its own session on a later observe.

Like `DecisionToken`, this controller-session value is coordination/ownership
material rather than model input or user authentication. It is independent of the
game, Unity RNG, EngineState, opaque refs, roles, fixture seeds, and request IDs.
