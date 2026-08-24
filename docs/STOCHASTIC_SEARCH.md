# Fair stochastic search contract

CombatGod 1.0 defines the controller-side contract for fair stochastic search, but
does **not** claim that the Songs of Conquest bridge is real-game qualified.
Current real and fake **production** capabilities remain fail-closed. Python now
implements the controller-side open/ownership/cleanup path, and the fake bridge
implements only unqualified contract plumbing. The C# bridge routes the `/1`
preflight, operator-authorized session, branch/rollback, continuation
observe/legal/release, lifecycle-metric, and qualification-run RPCs and implements
bounded private ownership beneath them. These routes are implementation underlay,
not capability claims: all production, qualification, competitive, and search-ready
flags remain false. The C# bridge now has a build-bound scoped RNG controller and a
bounded qualification-only execution trace. That is implementation underlay, not
evidence: it cannot open production until an exact-runtime real-game action corpus
has exercised the required channels and every other qualification gate below has
passed. A missing, rejected, ambiguous, or unsupported channel fails closed rather
than manufacturing measurements.

The production mechanism in version 1 is exactly
`independent_continuation_samples`. It reports samples, not probabilities.
Explicit chance nodes are not part of `/1`; adding them requires a separate
versioned contract backed by a real probability model.

Fairness applies to indirect outcome channels as well as response fields. Removing
an EngineState value from `AgentObservation` does not make a rollout fair when the
rollout remains conditioned on that policy-invisible value. Runtime qualification
must classify every outcome-relevant latent in its declared scope: it is either
already player-visible/semantically redundant, independently resampled conditional
on the public observation, or represented by a qualified chance outcome. Unknown or
unclassified hidden latents fail closed. The current implementation underlay does
not by itself establish that visibility-sufficiency claim.

Exact replay is also separated nominally from fair results in Python. The bridge
wire/capability declaration `soc-exact-replay-transition/1` is not a policy type and
is not the schema of the returned controller object. `simulate_exact()` returns
`DiagnosticTransition` (`soc-exact-replay-diagnostic-transition/1`) with an opaque
`DiagnosticObservation` (`soc-exact-replay-diagnostic-observation/1`). Neither is a
mapping, `AgentObservation`, `TransitionRecord`, or `SanitizedTransitionOutcome`;
the fixed future has no implicit conversion or direct reward/outcome properties.
Controller inspection requires `export_diagnostic()`, whose fresh envelope retains
the fixed-RNG provenance and `policy_usable=false` on the semantic copy itself; it
contains no nested ready-made `AgentObservation`. Policy ownership,
`AgentEnvironment`, and Gymnasium boundaries reject both nominal diagnostics and
their export envelopes.

## Current C# runtime lease and fail-closed gates

`runtime_preflight` and session Open each perform a stable double-byte hash of the
selected bridge, managed game, native runtime, content/add-on, and plugin manifests,
plus a complete loaded-assembly and Harmony topology inventory. Harmony identity
includes effective raw patch position, owner, priority, index, `before`/`after`
constraints and patch-method module/token identity. Open repeats the
full bind rather than adopting the earlier preflight bytes. A successful Open would
then own an immutable-runtime lease. Every session RPC recomputes the complete
path/file identity set (path, length, creation/change time, modification time and
attributes), loaded assembly/MVID inventory, Harmony patch topology, private
allowlist generation, and lease generation before touching a continuation. An
ordinary change invalidates the epoch and the session fails closed; the expensive
file-byte and IL results are reused only while that probe is identical.

The mod/runtime byte manifest includes BepInEx core, plugins, patchers, mutable
configuration files, and the selected doorstop loader files. RNG-affecting config
therefore cannot change under an active lease without invalidating the binding.

This lease has an explicit operator trust boundary. Deliberately rewriting a file
to the same length and restoring every observable filesystem identity during an
active process is not treated as a supported mutation. An operator who cannot
guarantee runtime files remain immutable for the session must not install an
allowlist entry. Hashing the roughly multi-gigabyte content set twice at every search
node would be byte-adversarial but unusable for RL/search; full byte binding is
therefore limited to Preflight/Open, while `recheck_policy=every_session_rpc` means
the lease, topology, file identities and private authorization epoch are checked at
each RPC. Cache/lease counters are controller-only metrics and expose no paths,
digests, allowlist entries, tokens, or seeds.

The static RNG manifest is identity evidence, not a demand to execute every UI or
Adventure callsite. The scoped controller combines it with actual Battle execution:
Unity RNG is isolated by the node-derived complete-state sandbox,
`InstanceRandomSeed` is replaced before deserialize, and `System.Random`
constructors/instances are node-PRF-controlled. Unsupported
`Unity.Mathematics.Random`, ambient/native sources, unresolved helper closures and
relevant foreign patches abort the reached fair path. Qualification totals count
only distinct nonzero trace rows executed by the declared action corpus. External
authorization cannot waive a rejected path or turn static inventory into runtime
evidence.

## Public result versus controller resources

`FairStochasticBranchResult` is safe to pass to a policy/value/search callback. It
contains only:

- the sampling mode and mechanism;
- semantic, validated actions; and
- `SanitizedTransitionOutcome` values containing an `AgentObservation`, the
  unmodified finite bridge reward and terminal/acceptance fields.

It contains no continuation/session handle, EngineState or engine identifier,
state hash, serializer data, RNG seed/cursor, probability, raw RPC response, or
qualification diagnostic.

This safe fair result contract does not apply to `DiagnosticTransition`. In
particular, code must not export an exact diagnostic and feed its nested semantic
copy or fixed reward into a policy/value/search callback. The explicit export exists
for controller inspection, regression evidence, and debugging only.

The engine controller receives a separate `OwnedFairStochasticBranch`. Its
`continuations` matrix aligns with the public branch/outcome matrix. A nonterminal
sample owns one opaque `StochasticContinuation`; a terminal sample owns none. The
controller must release the owned branch, individual continuations, or the parent
session. These objects must never be supplied to a policy/value callback.

This does not widen `AgentEnvironment`: an agent still receives only `observe()`,
`legal_actions()` and structured `step(action)`. EngineState, session open, probes,
continuations, snapshot/restore/fork/hash and raw transport remain resources of the
privileged engine controller. Search code may give only the handle-free
`FairStochasticBranchResult` (or selected sanitized fields) to a policy/value model.

An opaque continuation exposes only policy-safe search operations:

```python
observation = continuation.observe()
legal = continuation.legal_actions()
children = continuation.fair_branch(actions, samples_per_action=4)
continuation.release()
```

There is no snapshot, restore, clone/fork, state hash, raw-RPC, debug-info, seed,
or serializer method. A continuation belongs to exactly one simulation, session,
lineage and parent. Cross-session use, duplicate identities, released use, wrong
depth, reordered actions, and wrong action/sample indices fail locally or at the
closed response validator.

## Sampling modes

`sealed_competitive`

: The bridge creates the 256-bit root entropy from an operating-system CSPRNG. It
  never returns, logs, hashes into policy artifacts, or accepts an override for
  this value. A qualified result from this mode may set
  `competitive_eligible=true`.

`controller_reproducible`

: The engine controller explicitly supplies exactly 32 seed bytes while opening a
  session. This is useful for replaying qualification failures and regression
  tests. The seed is engine-controller-only: it is not retained by the Python
  session object, does not appear in `repr`, is absent from branch requests and
  results, and must not enter observations, replay-policy datasets or agent logs.
  Every result from this mode fixes `competitive_eligible=false` even if its
  runtime implementation has otherwise passed qualification.

Session open is an engine-controller operation. It binds exactly one active,
owner-validated `EngineState`, copies that complete state into the server-owned
session, and never exposes the root handle or complete-state hash in the descriptor
or any result. Root branching is consequently
`session.fair_branch(actions, samples_per_action=...)`; it accepts no interchangeable
state argument. Deeper branching is possible only through an owned continuation.
Releasing the original EngineState after a successful open does not invalidate the
session's private copy, while trying to open from an already released or
cross-environment state fails locally before an RPC.

Session creation is a three-stage trust flow: a read-only bridge
`runtime_preflight` returns a closed exact-runtime/root/epoch binding with
`qualification_claimed=false`; the injected operator registry selects a typed
authorization and evidence digest for that runtime and mode; only then may Python
send a mutating Open carrying the selected reference. The bridge must recompute the
runtime and verify the reference against its own operator-controlled allowlist. It
may echo `external_authorization_bound=true`, but raw wire data can never assert
`real_game_qualified=true`. Python constructs that public claim only after all
preflight, registry, Open and epoch checks succeed. No evidence or authorization is
installed by default.

## Required random channels

A fair backend must replace every battle-random channel that can affect a sampled
future. Runtime inspection currently identifies at least two independent channels:

1. the sandboxed `UnityEngine.Random` state used by battle calculations such as
   damage and random target selection; and
2. `BattleState.InstanceRandomSeed`, consumed by SoC-local seeded helpers and
   chained effects.

Those two state carriers are a lower bound, not a complete RNG inventory. The C#
implementation gate requires a build-bound `MethodBody`/IL callsite scan across all
battle, server, spell and reactive methods. It must inventory calls to at least
`UnityEngine.Random`, `System.Random`, `Random`, `GetRandom`, `TakeRandom` and
`GetRandomValue`, then canonicalize a controller-only sorted manifest with assembly
fingerprint/MVID and callsite metadata. Known targets that probes must cover include
BattleCalculator/FloatRange `GetRandomValue`, ServerSpellHandler `Random.Range` and
seeded `GetRandom`, AttackAdjacent `Random.Range`, FaeyFire sequence selection,
Lunge's instance-seed-plus-turn array selection (including unsigned overflow and
zero-clamp behavior), and Cloud/Arcana `GetRandomValue`. Built-in AI remains disabled
for fixture execution, but its reachable RNG calls still belong in the inventory.
An unknown or changed callsite fails qualification closed; an assumed two-seed
implementation is not sufficient evidence.

Within a fair sample, every seeded and parameterless `System.Random` constructor is
reseeded from the secret node key in constructor order; its source seed is not PRF
input. Output calls require an instance created by that exact sample scope. This
keeps seeded collection helpers usable when their transitive closure ends in
`System.Random`, including helpers whose original seed was computed from the
rewritten `InstanceRandomSeed`. A direct or helper-transitive
`Unity.Mathematics.Random` path is currently rejected because no inlining-safe
controller or exact seed-provenance proof is claimed. Derived `System.Random`
types are also rejected because an override may retain source-seeded state outside
the base instance controller. Unity RNG consumption is controlled, while
game/mod-side `InitState` and state/seed setters are rejected so only the bridge
transaction can install the node-derived cursor.

Restoring an exact EngineState and executing every sibling from its captured RNG
cursor is diagnostic exact replay, not fair stochastic search. Omitting the hidden
cursor from `AgentObservation` does not fix the problem: comparing exact sibling
outcomes still reveals the invisible future.

Each `(decision node, semantic action, private sample_set_id, sample index)` therefore receives an
independent two-channel stochastic continuation. Sampling is per action sample,
not once per rollout. A child continuation privately owns the sampled
post-action battle state, the post-settle cursors for both channels, and its PRF
lineage key. Deeper search derives only from that opaque child; it never restores
or queries the live hidden RNG future.

## PRF and derivation domains

The runtime implementation must use a standard keyed construction such as
HKDF-SHA-256 plus HMAC-SHA-256 with length-framed inputs. The following ASCII
domains are reserved by `/1`:

| Purpose | Domain |
| --- | --- |
| session root | `combatgod.fair-stochastic/session/v1` |
| decision/action/sample child | `combatgod.fair-stochastic/node/v1` |
| Unity random material | `combatgod.fair-stochastic/unity/v1` |
| InstanceRandomSeed material | `combatgod.fair-stochastic/instance-seed/v1` |
| `System.Random` constructor material | `combatgod.fair-stochastic/system-random/v1` |
| reserved `Unity.Mathematics.Random` material | `combatgod.fair-stochastic/mathematics-random/v1` |
| bounded sentinel rejection | `combatgod.fair-stochastic/sentinel-retry/v1` |

The root key belongs to exactly one session lineage. It is created from the sealed
or controller-provided root entropy and never from an EngineState ID/hash, hidden RNG
cursor, serializer ID, or live seed. The descriptor's opaque lineage identifier is
an ownership tag, not PRF input. A node derivation frames the parent lineage key,
canonical semantic action identity, the explicit private 256-bit `sample_set_id`,
and zero-based index within that sample set. Display-only
`spell` and `ability` labels are not action identity. Duplicate semantic actions
are rejected. Request IDs and request-creation tokens are transport/cleanup
coordinates and never affect outcomes. Session/engine handle strings, wall-clock time,
execution order, and actual live Unity/InstanceRandomSeed values must not influence
derived randomness.

The PRF key and derived material stay in bridge-owned memory. Reproducibility means
that a controller seed plus the same qualified runtime, root content, public action
tree and sample indices reproduces the controller-mode samples. It does not make
the seed policy-visible or make controller mode competitive.

## Pre-deserialize seed scrubbing

An exact snapshot contains the source battle's hidden `InstanceRandomSeed`. A fair
sample must replace that value in the serialized/typed snapshot **before** SoC
deserializes or initializes runtime systems. Replacing it only after deserialization
is unsafe because constructors, subscribers or rebuilt modifier systems may already
have consumed the live hidden value.

For each unpublished sample transaction, the bridge must:

1. derive independent Unity and InstanceRandomSeed material;
2. rewrite the serialized InstanceRandomSeed before deserialization;
3. install a simulation-local Unity RNG sandbox without advancing the global/live
   stream;
4. rebuild/resync all nonserialized runtime systems, execute the action, and
   synchronously settle simulation-local reactive work until two clean complete
   EngineState hashes match (serializer, Unity cursor, and Bacteria runtime);
5. capture the child continuation's complete state and both post-settle cursors;
6. restore the process Unity state and dispatch-queue baseline in `finally`; and
7. publish the entire result batch atomically only after all samples validate.

Immediately before ownership transfer, the bridge rechecks the runtime identity and
binding epoch, re-resolves the current live battle instead of reusing its entry handle,
and re-verifies the isolated Context/dispatch topology. A lazy assembly or Harmony
change, live-source absent/present transition or A-to-B replacement, dispatch-queue
replacement, or tick-path re-registration aborts the batch; unpublished continuations
are released and no request-ledger entry commits.

No sample may create a client battlefield, renderer, network response, live tick
registration, AI/timer advance, or queued work that can execute on later frames.

## Sentinel and integer conversion policy

Some SoC seeded helper paths treat particular integer values as “unseeded” and may
fall back to ambient `System.Random`. A known example class of risk is helpers with
`-1` or `0` sentinel values. Feeding such a value to a supposedly deterministic
sample would silently escape the sandbox.

The runtime maintains a build-qualified callsite manifest with assembly/runtime
identity, method identity, RNG channel, and only the seed width/signedness provable
from exact API signatures. It does not invent checked/unchecked, sentinel, fallback,
or provenance claims from IL. The manifest is canonicalized and SHA-256 digested;
its digest is part of qualification provenance. An unknown build, unresolved
executed callsite, unsupported conversion, or incomplete manifest fails closed.

The current instance-seed channel derives an explicit Int32 and rejects the known
`0`/`-1` fallback sentinels with the framed `sentinel-retry/v1` counter and a fixed
retry bound. `System.Random` does not forward a helper seed at all: its constructor
argument is replaced with node-derived Int32 material. Other sentinel behavior is
not assumed. A helper that can reach an ambient fallback or unsupported RNG is
guarded and aborts the sample until exact-runtime qualification/control is added.
Do not clamp, substitute time, or continue through ambient randomness.

This strategy is fail-closed at the build/callsite boundary and deterministic only
inside a fully described domain. Probe results report observed sentinel rejections
but never expose the rejected values or PRF material to a policy.

## Atomic publication and limits

The `/1` descriptor must advertise these exact limits:

| Limit | Value |
| --- | ---: |
| sessions per isolated simulation | 4 |
| actions per branch call | 32 |
| samples per action | 32 |
| total outcomes per call | 32 |
| active continuations per session | 1024 |
| active continuations per isolated simulation | 2048 |
| continuation depth | 128 |
| continuations per release batch | 256 |
| conservatively accounted retained bytes per continuation checkpoint | 4 MiB |
| active conservatively accounted checkpoint bytes per session | 256 MiB |
| active conservatively accounted checkpoint bytes per simulation | 512 MiB |
| request-ledger entries per session | 4096 |
| response-ledger bytes per session | 256 MiB |
| request tombstones per session | 8192 |
| session tombstones per simulation | 4096 |
| continuation tombstones per session | 8192 |
| in-flight operations per session | 1 |
| request bytes | 1 MiB |
| response bytes | 64 MiB |

All action/sample children remain unpublished until every action executes, settles,
sanitizes and validates. Any failure releases all unpublished children and returns
no `FairStochasticBranchResult`. The server must retain a bounded, idempotent
`(request_id, private request_creation_token) -> published continuation set`
ownership ledger. The descriptor and metrics fix
`checkpoint_byte_accounting=conservative_retained_bytes_v2`: accounting charges
UTF-16 serializer strings, snapshot metadata and RNG storage, independently cloned
Bacteria list/dictionary/array topology, its canonical fingerprint, the complete
owned opaque-identity registry snapshot, and a deliberately high allowance for
retained opaque engine values. It is a conservative resource budget, not UTF-8 wire
size or an exact CLR heap profiler.

A terminal-only response is explicitly acknowledged with
`soc-fair-stochastic-branch-commit-request/1` only after Python validates the whole
response. The bridge then replaces its replay response with a bounded
capability-owned tombstone. For a nonterminal request, the last acknowledged
continuation release performs the same compaction automatically. Consequently the
4096-entry limit bounds currently unacknowledged/live request ownership; it is not a
4096-call lifetime limit. Commit, continuation release, and rollback all remain
idempotent across a lost acknowledgement while their bounded tombstones are
retained. Python immediately retries the identical terminal commit once before its
request-scoped rollback path takes over. Lifecycle metrics expose both live
`request_ledger_entries` and `request_ledger_bytes`, plus the cumulative
`compacted_terminal_request_count`. On **every** transport
or response-parse failure, Python invokes request-scoped rollback; this remains able
to release children even if their returned descriptors have missing/malformed IDs
or lineage fields. Descriptor scraping is not an ownership mechanism.

If the initial branch call and request rollback both fail, the raised
`BaseExceptionGroup` preserves the primary failure plus a `StochasticCleanupError`
whose `retry_cleanup()` repeats the exact request rollback. The whole session is the
final controller-owned cleanup boundary. Only after Python accepts the complete
response does ordinary continuation ownership transfer to
`FairStochasticSession`/`OwnedFairStochasticBranch`. A resource is marked released
only after a complete, validated acknowledgement. Context-manager work and cleanup
failures are likewise preserved together.

Release is idempotent across a lost acknowledgement: the response partitions the
request count into `released_count` and `already_absent_count`. Neither count is a
permission to release another lineage. Whole-session release uses a tombstoned
`already_absent` acknowledgement so a lost successful close can also be retried
without resurrecting or leaking the session.

Session open uses the same known-target rule. After preflight and external
authorization, Python creates a random caller-owned `session_id` and distinct
private 256-bit `session_creation_token` before the mutating RPC. Every session,
continuation, branch, rollback and release RPC carries that token. An ID collision
with a different token releases nothing and cannot become cleanup authority. A
registry refusal happens before these identities exist and needs no cleanup. A later
transport error, malformed acknowledgement, explicit rejection or local adoption
failure triggers idempotent release of the exact pair. If open and cleanup both fail, a `BaseExceptionGroup` preserves the
primary failure and a retryable `StochasticCleanupError` holding only a redacted
pending cleanup object. Ownership transfers to `FairStochasticSession` only after
the response, descriptor and external authorization have all validated.

## Closed wire schemas

JSON transports must reject duplicate keys and non-finite numbers before schema
validation. Every object rejects unknown and missing fields.

`soc-fair-stochastic-runtime-preflight-request/1` names one simulation,
caller-owned preflight ID and private root-state ID. Its response binds the root,
closed runtime identity/digest and `runtime_binding_epoch`, requires
`recheck_policy=every_session_rpc`, and fixes `qualification_claimed=false`. The
registry receives only the typed runtime and mode and selects the evidence digest.

`soc-fair-stochastic-session-open-request/1` is privileged and contains exactly:

`schema`, `simulation_id`, the caller-owned 128-bit `session_id`, private 256-bit
`session_creation_token`, private `root_state_id`, closed `preflight` and external
operator `authorization` references, `sampling_mode`, fixed `mechanism`, and
`controller_seed`. The seed
is `null` in sealed mode and exactly 32 byte integers in reproducible mode. The
Python transport accepts no logging callback, redacts remote/transport exception
details, and wipes its mutable byte/list copies in `finally`. The runtime must
consume and overwrite its request copy immediately. Seed and root identity are
forbidden from every descriptor, response, `repr`, policy callback and log.

`soc-fair-stochastic-session-open/1` has two closed branches. Success echoes
`schema`, `opened=true`, `simulation_id`, `session_id`, and `session`. Failure echoes
the same ownership IDs with `opened=false`, one closed `reason`, and
`qualification_required`; it never invents a session. Either branch remains subject
to the caller's tombstone cleanup until Python atomically adopts a qualified session.

`soc-fair-stochastic-session/1` contains:

`schema`, `simulation_id`, `session_id`, `lineage_id`, `session_index`,
`sampling_mode`, `mechanism`, `live_hidden_rng_independent`,
`external_authorization_bound`, authorization-reference digest, runtime digest and
epoch, preflight/root binding, closed exact-runtime `runtime`,
`root_state_copied=true`, `root_key_semantics=session_lineage`, `opaque`,
`policy_visible`, and the exact `limits` map above. Raw descriptors contain no
`real_game_qualified` or `competitive_eligible` claim. The runtime object binds the
bridge binary/MVID, relevant game-file manifest, mod/Harmony topology, native
Unity/player architecture, content/add-ons, RNG callsites, PRF/RNG-control profile,
runtime topology, and exact EngineState, observation, LegalActionSet,
sanitized-transition and settling contract versions/digests.
IDs and digests are controller provenance and are not copied into the public result.

`soc-fair-stochastic-branch-request/1` contains:

`schema`, `simulation_id`, `session_id`, private session token, `request_id`, private
`request_creation_token`, explicit private `sample_set_id`, runtime digest/epoch, a
`session_root` or owned continuation `source`, `sampling_mode`, fixed
`mechanism=independent_continuation_samples`, `samples_per_action`, and `actions`.
There is no interchangeable EngineState, state identity/hash, seed or source RNG
cursor. Request IDs are correlation values and must not enter PRF derivation.

`soc-fair-stochastic-branch/1` contains:

`schema`, `simulation_id`, `session_id`, `request_id`, runtime digest/epoch,
`sampling_mode`, fixed `mechanism`, `live_hidden_rng_independent`,
`external_authorization_bound`, authorization-reference digest,
`samples_per_action`, and
controller-only `active_continuations_in_session` /
`active_continuations_in_simulation` counters, and ordered `branches`. Each branch
contains exactly `action` and `outcomes`; each
outcome contains exactly `transition` and an optional opaque controller
`continuation` descriptor. The parser removes descriptors into the separately
owned matrix before constructing the public result. A `probability` field is
unknown and rejected.

`soc-fair-stochastic-branch-commit-request/1` and
`soc-fair-stochastic-branch-commit/1` acknowledge only a request whose continuation
set is empty. They compact the replay payload and capability into a bounded terminal
tombstone; retry reports `already_absent=true` and a never-issued request fails
closed.

`soc-fair-stochastic-branch-rollback-request/1` and
`soc-fair-stochastic-branch-rollback/1` address exactly one request ledger entry.
Rollback is idempotent, acknowledges whether the request was already absent, and
never depends on parseable continuation descriptors.

Continuation request references use the distinct
`soc-stochastic-continuation-reference-request/1` schema; they never reuse the
server-created `soc-stochastic-continuation/1` descriptor schema. Continuation
observation and action-set envelopes are
`soc-stochastic-continuation-observation/1` and
`soc-stochastic-continuation-legal-actions/1`. They echo exact ownership IDs, but
return only the closed `AgentObservation` or `LegalActionSet` projection. Release
uses `soc-stochastic-continuation-release/1` and
`soc-fair-stochastic-session-release/1` with exact ownership and request echoes.

## Qualification-only probe

`soc-fair-stochastic-probe-request/1` contains a caller-owned probe ID, one private
validated root-state ID, fixed reproducible mode/mechanism, exactly 32 seed bytes,
bounded action/sample inputs, and no production-session identity. It uses the same
private transport and immediate seed scrubbing as open.

`soc-fair-stochastic-probe/1` is deliberately a different type and schema. A probe
fixes:

- `sampling_mode=controller_reproducible`;
- `qualification_only=true`;
- `competitive_usable=false`; and
- `real_game_qualified=false`.

It returns no continuation handle and cannot be used to construct an
`OwnedFairStochasticBranch`. A complete probe may expose sanitized samples for
inspection. An incomplete probe returns no branches and exactly one closed failure
code. Diagnostics contain only booleans/counts plus the callsite-manifest digest:
source Unity RNG unchanged, source InstanceRandomSeed ignored, pre-deserialize
scrubbing observed, atomic publication observed, sentinel manifest complete, and
observed sentinel rejection count.

“Complete probe” means only that this one probe ran to completion. Qualification is
an external evidence aggregation decision; a probe can never self-promote into a
production result. In particular, the current C# probe deliberately reports
`sentinel_manifest_complete=false` even after a complete sample batch. Its
`source_instance_random_seed_ignored` diagnostic is structural evidence that the
source seed is excluded from PRF inputs, rewritten before `Deserialize`, read back,
and left immutable at the root; it is not empirical outcome-independence evidence.

The fake preflight reports `production_backend_available=false` and no
qualification claim, so a legitimate registry rejects it before mutating Open.
Direct wire-contract tests can still exercise an Open rejection with
`opened=false, reason=backend_unqualified`. Its probe always returns the separate
unqualified type (currently incomplete with `unsupported_runtime`), consumes no
Songs of Conquest state, and cannot construct a production session. It retains
owner-bound process-lifetime session-ID/token tombstones solely to test lost-ack cleanup
and no-ABA behavior. `battle_sim_fair_stochastic_session_open`,
`battle_sim_fair_stochastic_branch`, `fair_stochastic_probe_qualified`, and
`competitive_search_ready` remain false; endpoint plumbing is not a capability or
qualification claim.

The bound C# adapter advertises `battle_sim_fair_stochastic_probe=true` only to
indicate that this qualification-only RPC is callable. It likewise fixes
`fair_stochastic_probe_qualified=false`; a successful probe response cannot alter
that capability.

Capability discovery separates code presence from productive eligibility. Every
fair-stochastic route has a `battle_sim_fair_stochastic_*_implemented` field; it is
true only when the selected adapter actually contains that route. The reflection
adapter can therefore report implementation presence while `game_bound=false`; the
fallback `UnboundGameAdapter` reports false, and the fake backend exposes only its
actual unqualified rejection/cleanup plumbing. The shorter
`battle_sim_fair_stochastic_*` fields for session/search execution remain the
fail-closed productive claims and stay false until exact-runtime qualification and
external authorization pass. The qualification-only probe is the explicit exception
described above: its callable flag may be true while its separate `*_qualified` flag
is false. Code presence therefore cannot be mistaken for a search-ready backend.

## Runtime qualification gates

Production session creation and capability publication must remain disabled until
all gates pass on the exact game, bridge, Unity/runtime and callsite-manifest
fingerprints:

1. **RNG coverage:** instrumentation shows all battle-affecting Unity,
   InstanceRandomSeed and ambient fallback callsites are sandboxed; varying the
   hidden source cursor/seed does not change controller-seeded samples.
2. **Sibling fairness:** action-order permutations and unrelated sibling additions
   do not change another action/sample's derived stream. No branch consumes the
   actual source future.
3. **Reproducibility:** controller mode repeats multi-step trees exactly across fresh
   sessions; sealed mode accepts no seed and emits no seed/key in responses or logs.
4. **Distribution checks:** preregistered tests compare qualified samples with
   observed real-game mechanics over enough trials. Statistical agreement supports
   but does not replace structural RNG-coverage evidence.
5. **Complete-state continuation:** multi-step replay covers serialized BattleState,
   both RNG cursors and rebuilt nonserialized bacteria/modifier systems.
6. **Isolation and settling:** idle and post-action frame drift are zero; only
   simulation-local reactive work is pumped; bounded settling fails closed.
7. **Tree/lifecycle stress:** branching to the depth/count limits, repeated
   session/continuation release, malformed-response rollback and lost-ack retries
   leave no server battle, snapshot, subscriber, tickable, queue or registry leak.
8. **Live safety:** live EngineState/hash, Unity RNG and rendered battle remain
   unchanged; simulations append zero shared client/network responses.
9. **Atomicity:** injected action, settle, serialization, sanitization and response
   failures publish no partial result or orphaned continuation.
10. **Policy leakage:** recursive artifact/callback audits find no handle, IDs,
    hashes, seeds, cursors, PRF material, built-in AI data or raw diagnostics.

Targeted runtime probes must wrap each sampling mode in the bounded RNG execution
trace, explicitly reset it, execute the declared stochastic action corpus, and drain
only actual rows. Unity receives a row only when the node-derived cursor changed;
the instance-seed row follows successful rewrite/readback; `System.Random` rows come
from hooked constructors/outputs mapped to unique manifest callsites. No static zero
rows are evidence. The same run must compare roots that differ only in hidden RNG,
permute siblings, replay deep child continuations, force settle/serialization/release
failures, and inspect tick/subscriber/dispatch topology before and after every
lifecycle stage. Reaching an ambient/native/unsupported-mathematics guard aborts the
run.

The versioned Python harness and the handle-free raw-measurement RPC needed to run
these checks before any production session is authorized are defined in
[`STOCHASTIC_QUALIFICATION_RUNNER.md`](STOCHASTIC_QUALIFICATION_RUNNER.md).

Until evidence for these gates is stored and checked by the exact-runtime
qualification registry, `battle_sim_fair_stochastic_branch` and
`competitive_search_ready` must remain false. Type availability is not runtime
capability, and a fake/in-memory contract test is not real-game qualification.

## Remaining release qualification

The controller, reflection-adapter, and deliberately unqualified fake plumbing above
are implemented. That implementation presence does not satisfy the runtime gates.
Before any productive or readiness capability can change, the release process must:

1. run the current external qualification runner against at least two deterministic
   real-game fixtures under one exact runtime and latent-visibility inventory;
2. submit and achieve every public action family while exercising both sampling
   modes, multi-step continuations, tree/lifecycle stress, across-frame stability,
   failures, and opaque-identity invariance;
3. independently review the resulting `/4` reports and build digest-pinned `/2`
   evidence and registry artifacts for that exact runtime;
4. install matching operator-controlled bridge authorization and registry inputs;
   and
5. keep every productive and readiness flag false unless the runtime independently
   revalidates all bindings and the evidence authorizes the requested mode.
