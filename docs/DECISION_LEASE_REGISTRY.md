# Private decision-lease registry

Registry foundation contract: `soc-decision-lease-registry/1`

`bridge/SocRlBridge/Game/DecisionLeaseRegistry.cs` is the internal C# owner for
the private handshake fixed by `DECISION_BINDING.md` and
`OPAQUE_WIRE_CUTOVER.md`. The reflection adapter connects it to controller
observe, action-set, factorized-target and step RPCs for both attached and
isolated battles. Capability `/4` advertises the implementation; that flag is not
a search-readiness or real-game qualification claim.

## Boundary

The registry coordinates controller calls; it is not a policy object and is not
an authentication system. Its types are assembly-internal and provide no JSON,
reflection, wire, or other serialization helper. The reflection integration
keeps the token in the controller-only observation envelope and removes that
envelope before constructing `AgentObservation`, `LegalActionSet`, a transition,
Gym `info`, replay, dataset, metric label, or model input.

Decision leases are intentionally absent from `EngineState`. Snapshot, clone,
restore, and fork operations neither capture nor reconstruct registry state.
Those lifecycle operations call the bridge-private
`InvalidateBattleAuthority`, which accepts no caller-supplied controller owner,
after the engine-controller credential has been validated. Terminal observation
uses `InvalidateActiveBattleAuthority` so a completed lost-ack payload remains
replayable. Restoring the same complete state therefore cannot resurrect an old
token.

`DecisionLeasePrivateContext` is the strict pre-step boundary. It contains the
complete-state, actor and public-observation material required to issue, bind and
consume an active lease. `DecisionLeaseReplayAuthorityContext` is a separate
terminal-only boundary containing exactly controller owner, battle authority and
simulation lineage. It exists because a winning step may leave no active team,
troop, commander, nonterminal observation, or complete current decision state to
reconstruct. It cannot issue, bind, authorize or consume an active lease.

## Token and private binding

A token is `dec_` plus exactly 16 bytes encoded as 22 canonical, unpadded
base64url characters. The registry creates both its 256-bit binding key and every
128-bit token payload with `System.Security.Cryptography.RandomNumberGenerator`.
There is no entropy/seed injection constructor and no Unity, SoC, game, fixture,
EngineState, or simulation RNG input. Generation retries at most 32 collisions
against all retained active and terminal token bindings.

The registry does not retain the returned token string or its decoded payload.
It retains only a domain-separated HMAC-SHA-256 binding. While a lease is active,
it likewise retains only keyed bindings—not raw values—for:

- controller owner;
- battle authority;
- simulation lineage;
- the private complete-`EngineState` digest;
- active team/troop internal IDs and their `tm_`/`tr_` refs;
- the optional active commander internal ID and `cmd_` ref;
- the canonical public `AgentObservation` projection digest;
- the canonical ordered authoritative legal-action-set digest;
- the ordered sequence of exact action-member fingerprints; and
- the accepted action and exact step-request fingerprints.

After consumption, the bounded terminal record retains only the token binding,
controller-owner binding, battle-authority binding, simulation-lineage binding,
accepted-action binding, exact-request binding, terminal state, and optional
token-free sanitized payload owner. It deliberately drops the old complete-state,
actor, and public-observation bindings when it wipes the active lease.

All retained byte material is explicitly wiped on replacement, invalidation,
terminal eviction, failure cleanup, and registry disposal. Tokens, opaque refs,
raw IDs, fingerprints, and state/public hashes appear in no exception message,
metric, or log. Every malformed, stale, consumed, wrong-owner, wrong-battle,
wrong-lineage, post-restore, changed-action, and changed-request case uses the one
message `Decision lease request was rejected.` The RPC adapter maps it to a
closed generic stale result where that response schema supports stale control
flow and never forwards a private mismatch reason. A valid lease whose
exactly-once callback or sanitized-payload ownership transaction fails uses the
separate generic `Decision lease execution failed.` exception: it must propagate
as an RPC failure, because returning `stale_action` after a possibly mutating
callback would falsely imply that no action executed.

## State machine

Exactly one unresolved lease may exist for a battle authority, even across an
owner replacement. The registry may manage several battle authorities, subject
to its aggregate cap.

1. `IssueObservationLease(context)` creates `ObservationIssued`. Successful new
   issuance retires the prior unresolved lease for the same battle authority.
2. `AuthorizeActionSetEnumeration(...)` proves the observation-phase lease before
   any SoC legality enumeration runs. `BindAuthoritativeActionSet(...)` advances it to
   `AuthoritativeActionSetBound`. The canonical public set digest, the derived
   ordered-members digest, and every exact member binding must all match on a
   retry. An authoritative empty ordered mask is valid and retryable; it simply
   authorizes no member for refinement or step. The method returns the private
   disposition `NewlyBound` or `AlreadyBound` so a
   adapter retains and replays one deep-owned public mask after a lost
   legal-actions acknowledgement without asking SoC to enumerate it again.
   Different binding material fails generically.
3. `AuthorizeBoundActionMember(...)` is a no-output guard for factorized target
   refinement. The choice must be an exact member of the bound set.
4. `ConsumeOrReplay(...)` validates one exact bound member and request, installs
   an `Executing` terminal entry, removes and wipes the active lease, and only
   then calls `executeExactlyOnce`. Registry operations cannot re-enter during
   that callback. Success retains one deep-owned sanitized result and returns the
   caller-owned original. A retry with the same token, controller owner, battle
   authority, simulation lineage, action, and request receives a new deep-owned
   clone without executing again. Its current complete state, actor, and public
   observation are expected to differ because the successful step already changed
   them; requiring those obsolete bindings would force the adapter to retain an
   unsafe second raw-context cache. A changed authority/lineage/action/request,
   in-progress retry, invalidation, or missing/evicted terminal entry fails
   generically and never re-executes. A first callback/clone failure consumes the
   lease, marks its terminal entry failed, wipes temporary payloads, and raises
   the distinct generic execution-failure exception; later retries reject without
   executing.
5. `ReplayConsumedTerminalResult(...)` is the same terminal-ledger replay with a
   `DecisionLeaseReplayAuthorityContext`. It accepts no execution callback and no
   EngineState, actor, opaque ref, or observation input. This is the required path
   after a terminal/winning outcome where the strict private context can no longer
   be constructed. Wrong owner, battle, lineage, action or request uses the same
   generic rejection.

The terminal payload contract is deliberately opaque and token-free:
`ISanitizedDecisionTerminalPayloadOwner` exposes only `DeepCloneOwned()` and
`Dispose()`. It has no game or JSON type. The callback transfers temporary result
ownership to `ConsumeOrReplay` until that method succeeds; on an exception the
registry disposes it. The caller owns and must dispose a successfully returned
original or replay clone. Registry disposal/eviction owns and disposes only its
cached clone.

The payload contains the sanitized result of the consumed step, never a successor
decision token or successor private control envelope. While the callback runs,
the registry deliberately rejects re-entry, so it cannot issue the successor
lease there. After `ConsumeOrReplay` returns, the integration acquires the next
observation and private lease as a separate operation. A lost-ack retry of the old
token then returns only its cached token-free result and does not invalidate,
replace, or otherwise touch that later active lease.

## Bounded ownership

Default hard limits are:

- 1,024 simultaneous battle-authority leases;
- 4,096 retained terminal entries;
- 16,384 exact members in one action set; and
- 65,536 exact bound members across all active leases.

The internal test constructor can lower, never remove, those categories of caps.
The terminal ledger is LRU-bounded. Eviction only forgets retry evidence; it does
not make an old token active, and an evicted retry fails closed. Aggregate metrics
contain only counts, capacities, high-water marks, and operation totals. They
contain no per-owner, per-battle, per-token, per-ref, per-action, per-request, or
hash-labelled record.

`InvalidateAuthority` is idempotent when no active lease exists and rejects an
attempt by another owner to invalidate an active authority.
`InvalidateBattleAuthority` is the adapter's privileged lifecycle path: it
retires any active owner and releases completed payloads for that battle without
requiring a session on lifecycle wire requests. `InvalidateActiveBattleAuthority`
retires only an unresolved lease and preserves completed lost-ack results.
`InvalidateAll` retires all active leases into bounded tombstones. `Dispose`
wipes active and terminal bindings, disposes cached payload owners and the OS
CSPRNG, wipes the binding key, and makes every further operation fail.

## Integration evidence and remaining qualification

C# runtime-contract and source-contract tests cover the following integration
properties. Real-game qualification is still required before any readiness claim:

- the token exists only in the controller envelope, never nominal policy data;
- SoC legal actions are enumerated exactly once per lease, with an exact retry
  served from the retained bound-mask owner;
- ref resolution and membership checks finish before any chosen value reaches a
  SoC validator, after which the SoC validator remains authoritative;
- a step callback executes once across an injected lost acknowledgement and the
  replay response is semantically and byte-for-byte canonical-equivalent;
- that replay succeeds from the post-step state/actor/observation while exact
  owner/battle/lineage mismatches fail, without retaining the pre-step raw context;
- a winning terminal step replays through the authority-only context when no
  post-step actor/observation exists, and cannot invoke an execution callback;
- reset, restore, fork, destroy and authority transfer call the privileged
  invalidation path, while an accepted transition consumes its lease;
- terminal-result owners and bound-mask owners are released on every error,
  eviction, destroy, and shutdown path; and
- adversarial policy/artifact scans find no token, private digest, internal ID,
  raw mismatch reason, or lease metric label.
