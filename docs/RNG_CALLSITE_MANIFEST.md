# RNG callsite manifest

`FairStochasticRngManifest` is the bridge-internal structural inventory used as
one input to fair-stochastic qualification. It is not a policy API and is not a
qualification authority.

## Runtime binding

The productive inventory is execution-rooted rather than a negative proof over
every assembly the CLR happens to have loaded. It includes `Assembly-CSharp`,
generated definitions, `Lavapotion.*`, the bridge, assemblies under the BepInEx
plugin root, registered plugin instances, managed Harmony participants, and their
currently loaded non-framework dependency closure. Both
`Assembly-CSharp` and the game-logic runtime root remain required. A dynamic or
unscannable selected plugin/patch participant fails closed; an unrelated dynamic
assembly elsewhere in the process does not become a Battle requirement merely by
being loaded. An unloaded optional dependency cannot execute in that snapshot; if
it is loaded later, the loaded-assembly topology changes and invalidates the runtime
lease before another session operation.

Every scanned module is bound by assembly name, assembly version, culture,
public-key token, module name, and MVID. The inventory is captured before and after
IL scanning; any change makes the result incomplete. Known framework assemblies
that own controlled endpoints such as `System.Random` are not application roots.
Their effective Harmony topology is nevertheless bound separately, including raw
patch position, owner, priority, index, `before`/`after` constraints, patch-method
module identity, and all prefixes/postfixes/finalizers/transpilers. A foreign patch
on a manifest or Battle-relevant method fails the scoped controller audit; the mere
existence of an unrelated transpiler does not globally fail Battle qualification.
Owner strings alone are not trusted: an allowed owner must also resolve to the
exact bridge assembly and one of its fixed controller/lifecycle owner IDs.

## IL coverage

The scanner walks every declared managed method and constructor, including nested
compiler-generated types. It decodes the complete method body and validates every
operand and metadata token. Direct calls, virtual calls, constructors, jumps,
function pointers, virtual function pointers, and method-token references are
resolved to build-bound method identities. Besides the RNG callsite inventory it
retains a digest-bound managed call graph. That graph lets an unpatchable open
generic/abstract rejected caller move its dormant guard outward to the nearest
concrete managed instantiation/caller, instead of turning every generic helper in
unrelated UI code into a global failure. Invalid opcodes, truncated operands,
unresolved tokens, invalid branch targets, partial type loading, or a missing
managed body produce a canonical issue and set `scan_complete=false`. An unresolved
`calli` is instead a canonical managed-caller hazard: the controller installs a
dormant rejection guard, so an irrelevant caller is not a global negative proof but
an executed fair path still aborts before entering it.

RNG classification covers all members of:

- `UnityEngine.Random`;
- `System.Random` and derived types; and
- `Unity.Mathematics.Random`.

It also heuristically records types named `Random` and callees named `Random`,
`GetRandom`, `TakeRandom`, `GetRandomValue`, `InitState`, `Range`, or `value`
(including the CLR getter name `get_value`). Exact known deterministic framework
name collisions are excluded; notably `System.Linq.Enumerable.Range` is an integer
enumerator, not an RNG source. Heuristic candidates are inventory leads, not proof
of runtime reachability or randomness. Function-pointer and method-token RNG
references require later flow proof and therefore receive the same scoped rejection
guard rather than being treated as controlled direct calls.

Calls are sorted by caller runtime identity, caller metadata token, IL offset,
callee runtime identity, opcode, invocation kind, and classification. The complete
manifest—including failures—is encoded with UTF-8 byte-length framing and hashed
with SHA-256. Each executable trace identity is `rngcs:` plus the SHA-256 of that
complete canonical callsite. No filesystem path or exception message enters either
identity.

## Scoped runtime control and executable trace

`FairStochasticRngControl` is installed while dormant, before a fair sample can
run. It activates only inside the unpublished isolated-simulation transaction:

- `UnityEngine.Random` uses the node-derived complete Unity state installed by the
  simulation transaction and restored on every exit;
- `BattleState.InstanceRandomSeed` is rewritten before deserialize and counted
  only after typed and serialized readback proves the replacement;
- every seeded or parameterless `System.Random` constructed in the sample is
  reseeded from a separate node-key PRF domain, ignoring the supplied seed, and
  every output call must use an instance owned by that exact sample scope; and
- named `Random`/`GetRandom` helpers are accepted only when their scanned
  transitive closure ends in one of those controlled channels.

Only the exact runtime `System.Random` implementation is admitted. A derived
random type may keep additional source-seeded state or override an output method,
so its construction/use path is rejected until that exact type has its own
controller. Static factories/shared-instance access and unknown non-output members
are rejected for the same reason. The scanner enumerates every selected derived
type and installs dormant rejection prefixes on all patchable declared members, so
virtual dispatch or reflective construction cannot bypass only a base-method hook;
an uninstrumentable generic derived type closes the structural gate. Likewise Unity
RNG consumers run against the sandboxed cursor, but a
game/mod caller may not invoke `InitState` or a Unity RNG state/seed setter inside a
sample. Those mutators would overwrite the node-derived cursor and are guarded;
the byte-bound bridge transaction remains the sole writer of the sandbox state.

This means a seeded collection helper remains usable when its closure ends in
`System.Random`: the helper's source seed can contain `InstanceRandomSeed`, but the
constructor hook replaces it with node-derived material before it can select an
outcome. A helper whose closure instead reaches `Unity.Mathematics.Random`, ambient
time/entropy, an unclassified native source, a cycle without a proven sink, or an
unknown classification receives a dormant caller guard. It aborts only if that
managed path is actually entered by a fair sample. `Unity.Mathematics.Random` is
intentionally not claimed controlled until an inlining-safe implementation or an
exact build-bound seed-provenance proof exists.

Qualification can open a bounded, thread-owned raw trace with explicit `Reset` and
`Drain`. `System.Random` constructor/output hooks map a live managed stack back to a
unique manifest callsite using MVID, metadata token and IL offset; ambiguity or an
absent callsite aborts the sample. Unity evidence uses the synthetic manifest-bound
controller ID `controller.unity_random_state_sandbox` and is emitted only when the
installed Unity cursor actually changes during action execution/settling. Merely
opening a scope is not an execution. The successful seed rewrite similarly uses
`controller.instance_random_seed_rewrite`. Rows aggregate actual executions,
sandboxed executions, and source-stream executions; the last value must remain
zero. Row and execution bounds fail closed rather than truncating evidence.

The process-wide Unity sandbox is exclusively leased to one sample at a time. A
concurrent sample or qualification trace is rejected. System-random hooks and all
dormant rejected-channel guards also reject execution on a different thread while
that lease is active, rather than silently losing the thread-local node key. The
isolated backend remains responsible for its stronger synchronous-main-thread and
no-background-reactive-work qualification invariants.

The trace totals are the distinct rows actually executed by a qualification action
corpus. They are not a demand to execute unrelated UI or Adventure callsites and
are not populated with static zero rows.

## What the scanner does not prove

IL can prove the CLR width and signedness of an exact known seed parameter. The
scanner records that limited fact only for the exact signatures of
`System.Random` construction, `UnityEngine.Random.InitState`, and
`Unity.Mathematics.Random` construction/initialization. It does not infer that an
integer parameter on a SoC helper is a seed.

IL alone cannot prove forbidden sentinels, checked versus unchecked conversion,
ambient fallback behavior, runtime reachability, distribution fidelity, or that a
callsite is sandboxed. Sentinel metadata therefore remains absent until an external
build-bound runtime probe establishes it. Reflection-generated calls and native
code also require separate instrumentation and coverage evidence.

For that reason every structural result fixes `qualification_ready=false`, even
when `scan_complete=true`. The implemented scoped controller can satisfy only the
structural gate for an exact stable runtime. It is not evidence that the qualifying
action corpus reached every required Battle semantic, that distributions are
correct, or that unsupported paths are absent. Productive and competitive flags
remain false until real-game qualification supplies nonzero raw trace rows for the
required Unity and instance-seed channels (and every additional channel actually
reached), hidden-source independence, distribution measurements, multi-step/tree
stress, settling, lifecycle, and live-isolation evidence. A rejected path aborts
qualification; an external report cannot waive it, and the bridge never invents
measurements to open production.

Structural installation by itself does not change bridge capabilities; only a
complete exact-runtime qualification record can authorize productive publication.
