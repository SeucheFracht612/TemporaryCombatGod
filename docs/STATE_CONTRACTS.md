# State and policy trust boundaries

CombatGod exposes three deliberately separate concepts. They are not alternative
serializations of one object, and no generic conversion from engine state to model
input is permitted.

| Contract | Purpose | May contain hidden RNG? | Policy-visible? |
| --- | --- | --- | --- |
| EngineState | Exact save/load, clone, replay, and isolated simulation | Yes | No |
| AgentObservation | Information available to a legitimate player | No | Yes |
| LegalActionSet | Actions SoC currently accepts, in a maskable semantic form | No | Yes |

## EngineState

EngineState is bridge-internal authoritative state. For an isolated battle it
includes, at minimum:

- serialized SoC BattleState, including internal identifiers and
  InstanceRandomSeed;
- the current UnityEngine.Random.state cursor;
- nonserialized Bacteria/modifier runtime state needed for correct restoration; and
- the ownership/runtime metadata required to restore into the same claimed server
  battle container.

Python receives opaque, owned snapshot handles. An explicitly requested raw snapshot
payload or observe_raw response is privileged diagnostic data, not an observation
and not an agent API. Snapshot release is mandatory. Engine payloads, RNG cursors,
authoritative hashes, bridge diagnostics, and internal SoC AI state must never be
forwarded through an agent callback, replay-policy dataset, or observation encoder.

The isolated-control API fixes ownership explicitly:

```python
state = simulation.snapshot()           # EngineState, no payload/RNG fields
same_state = state.clone()              # independently releasable logical handle
fork = state.fork()                     # independently destroyable server battle
observation = simulation.restore(state) # AgentObservation only
digest = simulation.state_hash()        # engine/control path only
diagnostic = simulation.simulate_exact(state, action)  # DiagnosticTransition
inspection = diagnostic.export_diagnostic()            # explicit controller step
same_state.release()
state.release()
fork.destroy()
```

`soc-engine-state-handle/1` retains no raw response, serializer payload, RNG
cursor/seed, Bacteria graph, or generic serialization method in Python. It belongs
to one specific `IsolatedSimulationEnv`; wrong-owner use and released-handle reuse
fail before an RPC. Destroying the owner releases all outstanding bridge snapshots
and invalidates the corresponding Python handles.

Python selects each EngineState ID before `battle.sim.snapshot` or
`battle.sim.clone_state`, and selects each legacy diagnostic snapshot ID before
`battle.save_state` or `battle.sim.save_state`. This makes rollback independent of
the success envelope: transport loss, non-JSON/malformed data, or a mismatched
returned handle can release only the exact caller-owned ID. The bridge binds issued
IDs to their live/simulation owner and resource domain. EngineState and legacy
snapshot handles are never interchangeable, even though both are stored by the
bridge; every restore/clone/fork/step/release endpoint checks the exact domain.

SDK-generated IDs use the exact `socrl-client-{sim,state,snapshot}-` namespace plus
32 lowercase hexadecimal UUID4 characters. Active records are authoritative. After
release, owner-and-domain-bound history is retained in fixed bounded recent LRU
caches (4,096 simulations, 8,192 EngineStates, and 4,096 legacy snapshots), so a
lost cleanup acknowledgement retries as `already_absent` without making normal
training stop after a lifetime allocation limit. Metrics expose only aggregate
counts/capacities/evictions/hits/rejections, never handles or owners. Evicted IDs are
safe under the SDK threat model because Python creates a fresh 128-bit CSPRNG UUID
and never intentionally reuses an old value; deliberate raw-RPC reuse is unsupported.
Custom simulation IDs instead consume a separate 65,536-entry process-lifetime
no-ABA budget. Malformed or cross-domain reserved prefixes fail closed.
Simulation create/fixture/fork additionally require a caller-generated
`socrl-client-claim-` capability with exactly 256 bits of lowercase hexadecimal
entropy. Active destroy requires that same capability as
`expected_creation_token`; knowing or colliding with a simulation ID alone never
grants cleanup authority.

`battle.sim.clone_state` duplicates the complete snapshot record without restoring
SoC, ticking a Context, advancing RNG, creating a renderer, or creating another
battle. Thus `clone_state()`/`EngineState.clone()` mean **logical handle clone**.

`battle.sim.fork` / `EngineState.fork()` has the deliberately stronger
`soc-engine-state-fork/1` contract. It claims a new SoC server battle container,
loads the integrity-checked source EngineState, rewrites only the serialized
`BattleIdentifier` to the new manager key, preserves the exact Unity RNG cursor and
Bacteria fingerprint, disables SoC battle AI, and returns a new
`IsolatedSimulationEnv`. The source handle and current source simulation remain
owned and unchanged. The destination has no client battlefield or renderer, is
removed from parent/normal/late Unity tick routes, and must be destroyed separately.
Malformed Python responses trigger response-validated destination cleanup;
bridge-side failure and transaction rollback destroy/unclaim any unpublished
destination before the RPC returns. If both the primary operation and both immediate
idempotent cleanup attempts fail, Python raises `RollbackCleanupError`. That error
retains the exact caller-selected ID and private cleanup capability through
`retry_cleanup()` until a valid destroyed/released/already-absent acknowledgement is
received; a malformed acknowledgement can never make the resource unreachable.
Fork requires only the active owned source simulation, its
`BattleManager`, and the complete source EngineState. Once that source exists, loss
or replacement of the rendered live battle is not a blocker. If a live battle does
exist, its exact unchanged proof remains mandatory, as do unchanged proofs for every
other active simulation.

The bridge also carries a controller-private, fail-closed root-provenance label on
every simulation and owned state copy. A normal live root is explicitly labeled
`live`; a deterministic qualification fixture is explicitly labeled `fixture`; the
default is `unknown`, never implicitly live. Clone, checkpoint, restore and fork
must preserve the label exactly, and a fork rejects any source-record/state-label
mismatch. Productive fair-stochastic session open accepts only the explicit live
label. This metadata is not part of policy data and prevents a fixed-seed fixture
from being laundered into a real-game root through `EngineState.fork()`.

`battle_sim_fork=true` means only that this implementation is available. Its status
is `implementation_available_runtime_qualification_required`; it is not evidence for
`search_ready`, deterministic replay, or competitive stochastic search until the
real-game multi-step/tree/lifecycle/isolation qualification suite covers it.

The complete EngineState digest is distinct from
`observation.control.state_hash`, which remains serializer/race-coherence metadata.
`soc-engine-state-hash/2` length-frames and hashes the exact SoC serializer string,
all explicit `UnityEngine.Random.State` instance fields in canonical order, the
canonical Bacteria runtime fingerprint including its child-ID cursor, and the
complete private opaque-identity registry contribution. There is no
`GetHashCode()` or arbitrary-object `ToString()` fallback. Missing/unsupported RNG
fields, an unsupported Bacteria scalar, missing/corrupt registry ownership,
payload/hash disagreement, or a mutated clone fails closed. A container fork
inherits all existing opaque refs but derives a new future-allocation domain, so
its `/2` hash is expected to differ from its immutable source even before another
entity is born. This digest stays engine/runner-side and is absent from agent
observations and transition records.

Atomic post-action settling uses this same complete digest domain. Two consecutive
serializer hashes plus equal Bacteria fingerprints are not enough: if the local
reactive pump consumes Unity RNG without changing JSON, the EngineState changed and
settling continues (or fails at its bounded limit). The controller-only settling
diagnostics may expose opaque component fingerprints, but none enters an
AgentObservation, LegalActionSet, sanitized transition, or policy/value callback.

## AgentObservation

AgentObservation is the validated result of the public player-visibility policy. It
is the nominal `soc-agent-observation/2` mapping projected from `soc-battle/1`
with `soc_rl.policy_view()`. A plain dictionary or a wire envelope is not an
`AgentObservation`. The projection is a closed recursive allowlist: unknown nested
fields fail validation instead of becoming model features accidentally.

The low-level `validate_observation()` contract deliberately accepts correctly
marked partial wire envelopes for controller diagnostics. `policy_view()` requires
the complete profile. It raises `IncompleteAgentObservationError` with only closed
semantic reason codes before an `AgentObservation` exists. Consequently no
DecisionAgent, TargetSelector, observation encoder, or value/reward callback can be
given a partial observation. Once completeness is proven, controller-only
`completeness`/`missing` fields and redundant casualty `complete` flags are omitted
from the policy mapping.

It excludes:

- control.state_hash and control.battle_identifier;
- RNG seeds, RNG cursors, and sampled future outcomes;
- raw serializer data and internal object identifiers;
- SoC's built-in AI blackboards, utilities, and threat heuristics; and
- bridge, renderer, network, and simulation diagnostics.

The public baseline intentionally returns semantic structured data, not a fixed
tensor. Projects may supply their own encoder, history window, symmetry transform,
or neural architecture without changing the visibility contract.

## Public capability protocols

The runtime-checkable protocols make the trust boundary explicit:

- `PolicyEnvironment`: `observe()`, `legal_actions()`, and structured `step()` only;
- `EngineController`: `snapshot()`, `restore()`, `clone()`, `fork()`, the complete
  `state_hash()`, and controller-only qualified `simulate()`; and
- `FairSearchNode`: complete `observe()`/`legal_actions()` plus qualified
  `fair_branch()` continuations.

`AgentEnvironment` satisfies `PolicyEnvironment` but not the other two.
`IsolatedSimulationEnv` satisfies `EngineController` but is not a policy facade.
Opaque stochastic continuations satisfy `FairSearchNode`; they expose neither
EngineState operations nor exact hidden-RNG replay.

## LegalActionSet

LegalActionSet is the policy-facing projection of
`soc-actions/1`. Concrete actions are semantic JSON objects; targeted
spells remain factorized and expose one legal target mask at a time. This preserves a
finite, action-mask-capable interface without imposing one global action-vector size.

SoC's own targeting and command validators are authoritative. CombatGod may normalize
and validate their result, but it must not invent legality. The controller session,
battle binding, and single-use decision token used to reject races belong to the
runner/control layer. They are checked before execution and are not agent features.

An agent decision callback receives only AgentObservation and LegalActionSet. The
runner retains the corresponding private control envelope and submits the chosen
public action with those preconditions.

### Python callback trust boundary

The in-process Python facade is an API and ownership boundary, not a security
sandbox. `DecisionAgent`, `TargetSelector`, benchmark policy factories, Gymnasium
encoders/codecs, and reward/value callbacks are trusted extension code. CombatGod
passes them only closed policy contracts and converts callback failures to the
versioned `soc-agent-callback-error/1` `AgentCallbackError`; the original callback
exception, traceback frames, cause/context graph, and ordinary exception-owned
payloads are scrubbed before the generic error escapes. Policy projection failures
likewise expose only `AgentObservationError` or the closed reason codes on
`IncompleteAgentObservationError`.

The three `AgentEnvironment` operations add a second closed boundary around the
low-level environment. Arbitrary transport, remote, bridge, validator, and ordinary
`ExceptionGroup` failures from `observe()`, `legal_actions()`, or `step()` are
recreated as `soc-policy-environment-error/1` `PolicyEnvironmentError`. That error
contains only the closed operation code (`observe`, `legal_actions`, or `step`) and
generic redacted text: it retains no remote code/message/data, wire result, original
arguments, traceback, cause, or context. An already-closed `AgentObservationError`,
`IncompleteAgentObservationError`, or `AgentCallbackError` is instead recreated as
the same safe public type with a clean exception graph. `KeyboardInterrupt`,
`SystemExit`, and base-exception groups containing either are never converted to a
policy error.

That hardening prevents accidental exception/traceback disclosure. It cannot stop
code in the same interpreter from deliberately using `inspect`, `gc`,
`sys._current_frames()`, closures, or private attributes such as `_environment` to
reach controller objects. Mutually untrusted policy plugins require a separate
process (or external service) that serializes only `AgentObservation`,
`LegalActionSet`, and `LegalTargetOptions` in and a closed decision or structured
failure out. CombatGod 1.0 does not silently choose such a process/thread execution
architecture for users.

The action and nested targeting fields are closed. In particular, a factorized
spell contains no RPC name, bridge/debug routing hint, RNG value, or arbitrary
metadata. Incomplete and stale results carry only schema-versioned reason codes;
engine exception text stays in explicitly raw diagnostic surfaces. Exact duplicate
top-level decisions and duplicate next-target options are rejected because they
would otherwise change mask/index semantics and bias a baseline policy.

Fixed-hidden-RNG exact replay has a separate nominal boundary. Its
`DiagnosticObservation` is neither a `Mapping` nor an `AgentObservation`, and its
`DiagnosticTransition` is neither a `TransitionRecord` nor a
`SanitizedTransitionOutcome`. Neither type provides implicit iteration, dictionary
conversion, reward/outcome properties, or conversion to policy input. The exact
future can be inspected only by the explicitly named `export_diagnostic()` method,
which returns a fresh semantic copy whose own schema, rather than a nested ready-made
`AgentObservation`, retains `rng_semantics=fixed_hidden_rng_exact_replay` and
`policy_usable=false`. `policy_view()`, `owned_agent_observation()`,
`AgentEnvironment`, and the Gymnasium adapter reject both the nominal values and
their diagnostic export envelopes. This is an accidental-misuse boundary, not a
sandbox against trusted same-process code deliberately accessing private objects.

Every accepted `TransitionRecord` names an opaque
`reward_perspective_team_ref` plus its attacker/defender
`reward_perspective_role`; rewards are not silently changed to a fixed player
perspective. `AgentStepResult` also exposes validated `terminated` and `truncated`
flags and can represent a terminal observation/action-set race without executing an
action.

The current policy record schemas are `soc-agent-legal-actions/1`,
`soc-agent-legal-targets/1`, `soc-agent-transition/1`,
`soc-agent-step-result/1`, and `soc-agent-episode/1`. Constructors validate and
take ownership copies of nested records so caller mutation cannot rewrite a stored
transition or episode after validation.
Sanitized failure schemas are `soc-agent-callback-error/1`,
`soc-agent-observation-error/1`, `soc-incomplete-agent-observation/1`, and
`soc-policy-environment-error/1`.

## Hidden RNG and search modes

An exact clone restores the hidden RNG cursor. This is essential for regression tests
and deterministic replay, but it creates an information leak if sibling outcomes are
used to choose the live action. A policy could learn that one action happens to roll
better for the current invisible cursor even though a legitimate player cannot know
that outcome.

CombatGod therefore distinguishes:

- fixed_hidden_rng_exact_replay: implemented for deterministic replay,
  diagnostics, and isolated-simulator qualification;
- independent stochastic continuation sampling: its Python `/1` ownership/schema,
  real-game bridge execution paths, and unpublished qualification-only raw
  measurement transaction are implemented. No runtime has yet supplied the external
  real-game qualification/authorization evidence required to make those productive
  paths eligible, so all productive and competitive capability claims remain false;
  and
- explicit chance outcomes/chance nodes: outside the `/1` contract and reserved for
  a later independently versioned probability model.

Every exact branch response declares
rng_semantics=fixed_hidden_rng_exact_replay. Capabilities publish
stochastic_branch_sampling=false, chance_outcome_model=false, and
competitive_search_ready=false. Passing exact-replay isolation and determinism
gates may establish simulation_search_ready; it cannot establish competitive
search-readiness.

`simulation.simulate_exact(EngineState, action)` (also exposed as the explicit
`exact_replay_step` alias) uses the complete-integrity-checked
EngineState-only `battle.sim.engine_state_step` (`soc-engine-state-step/1`) path and
returns the Python-only nominal `DiagnosticTransition` contract
`soc-exact-replay-diagnostic-transition/1`, whose observation is the distinct
`soc-exact-replay-diagnostic-observation/1`. The bridge/capability wire pin
`soc-exact-replay-transition/1` remains a separate transport declaration and is not
accepted as either nominal diagnostic type. Exact replay does not construct a
`SanitizedTransitionOutcome` and does not return an `AgentObservation`; those types
remain reserved for ordinary policy transitions and qualified fair stochastic
outcomes. The legacy `battle.sim.branch_step` accepts only legacy diagnostic
snapshots. `simulation.simulate(EngineState,
qualification_registry=...)` is the owned controller entry point for qualified
hidden-information-safe stochastic simulation. It returns a
`FairStochasticSession`, which must be released (or used as a context manager), and
never silently routes to exact hidden-RNG replay. Missing exact-runtime evidence or
an unavailable productive backend fails closed before a usable session exists.

The `soc-fair-stochastic-branch/1` contract permits only independently sampled
continuations and has no probability field. Its public
`FairStochasticBranchResult` is handle-free; opaque child continuations are owned
separately by a controller-only `FairStochasticSession`. A production result is
valid only when hidden-live-RNG independence and exact-runtime real-game
qualification are both true. The distinct `soc-fair-stochastic-probe/1` type fixes
`real_game_qualified=false` and `competitive_usable=false`, so probe data cannot
self-promote into a production result. One session copies and binds exactly one root
EngineState at open; root branching accepts no later state argument and deeper nodes
are reachable only through opaque continuations. A successful descriptor still
cannot be adopted without a read-only runtime preflight followed by authorization
selected by an injected external exact-runtime qualification registry. Open and all
session RPCs bind the preflight runtime digest/epoch plus private session/request
capabilities. Raw descriptors only echo external authorization binding and cannot
self-claim `real_game_qualified`. Current real and fake production capabilities continue to
report `battle_sim_fair_stochastic_branch=false`; the legacy direct environment call
raises `NotImplementedError` and accepts no hidden seed/cursor override.
The bound bridge may separately advertise
`battle_sim_fair_stochastic_probe=true`, but always reports
`fair_stochastic_probe_qualified=false`; this exposes diagnostic evidence collection,
not a search backend.
The sibling `battle_sim_fair_stochastic_*_implemented` capability fields report only
whether the selected adapter contains each RPC implementation. The reflection
adapter reports code presence even before a battle is bound; `game_bound=false` and
the productive fields still make that state inoperable. The fallback
`UnboundGameAdapter` reports false, while the fake backend reports true only for the
rejection/cleanup contract plumbing it actually implements. These fields never imply
qualification.

The implemented fair-stochastic path is specified to sample continuations
independently of the actual hidden live-game RNG future; an alternative contract
could instead represent chance outcomes explicitly. Samples and hidden RNG state
remain simulator-internal and must not be added to AgentObservation. The current
path remains nonproductive; its readiness flag cannot become true before separate
real-game determinism, isolation, distribution, lifecycle, and latent-visibility
qualification plus external authorization.
The detailed two-channel RNG, opaque-lineage, cleanup, sentinel and qualification
requirements are defined in [STOCHASTIC_SEARCH.md](STOCHASTIC_SEARCH.md).

Omitting a private field from JSON is necessary but not sufficient. A sampled
transition is itself an information channel: if it is conditioned on any
outcome-relevant EngineState value that a legitimate player cannot know, search can
infer that value from counterfactual outcomes. Qualification must therefore account
for every such latent, not only fields literally named `rng` or `seed`. For the
declared runtime/action scope, each latent must be shown to be player-visible or
semantically redundant, be resampled from an observation-consistent distribution
independently of the live future, or be represented by an explicit qualified chance
outcome. An unclassified latent keeps `competitive_search_ready=false`.

## Versioning rule

Observation, action, simulation, replay, and stochastic-transition contracts
version independently. A schema version change must be validated at the boundary and
must not silently widen policy visibility. Adding a field to an engine/debug payload
does not add it to AgentObservation; adding an internal validator path does not
change LegalActionSet until its public contract and tests are updated explicitly.
