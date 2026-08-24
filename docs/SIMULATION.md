# Simulation contract

Current simulation contract: **v0.5.3.3**

The public simulation API is separate from the renderer-safe live API.

- `LiveBattleEnv` may observe and act, but cannot rewind.
- `SimulationBattleEnv` adds snapshot lifecycle and non-mutating branch evaluation.
- `AttachedSimulationEnv` still exists for narrow diagnostics only. It shares the
  rendered battle and is not search-safe.
- `IsolatedSimulationEnv` is the v0.4.4 server-only backend. It claims a spare
  `BattleContainer` from SoC's own `BattleManager`, clones the current battle into it,
  and never creates/claims a corresponding client battlefield.

This split is deliberate: CombatGod Think must search private battle branches while
Live mode executes only the final chosen action.

## Snapshot lifecycle

```python
snapshot = sim.save_state()
try:
    ...
    sim.load_state(snapshot.snapshot_id)
finally:
    sim.release_state(snapshot.snapshot_id)
```

Snapshots are owned resources. `release_state()` is part of the contract because
search can create very large numbers of transient states. The bridge records the
battle identifier with every snapshot and refuses to restore a snapshot into a
different battle after a scene change.

Snapshot handles use a full 128-bit random component, are collision-checked before
publication, and are accepted only as exact non-empty JSON strings. They are opaque;
callers must not derive meaning from their formatting.

A real-game snapshot contains both:

- the authoritative serialized battle state; and
- `UnityEngine.Random.state` at the snapshot boundary.

`InstanceRandomSeed` is already part of the serialized battle state, but it is not
the same thing as the current global Unity PRNG cursor.

`battle.load_state` verifies the authoritative serialized hash after restore. It is
still renderer-unsafe and exists for explicit diagnostics, not normal Live mode.

### Opaque isolated EngineState API

New training/search infrastructure should use the strict isolated API instead of
passing legacy snapshot IDs around:

```python
with sim.snapshot() as root:
    sibling = root.clone()
    fork = root.fork()
    try:
        diagnostic = sim.simulate_exact(root, action)
        inspection = diagnostic.export_diagnostic()
        safe_observation = sim.restore(sibling)
        complete_digest = sim.state_hash()  # never an agent feature
    finally:
        sibling.release()
        fork.destroy()
```

The bridge schemas are `soc-engine-state-handle/1`,
`soc-engine-state-restore/1`, `soc-engine-state-release/1`, and
`soc-engine-state-hash/2`; exact EngineState branching uses the dedicated
`soc-engine-state-step/1` endpoint, and independent container creation uses
`soc-engine-state-fork/1`. The complete state comprises serializer data, Unity RNG,
Bacteria runtime, and the private opaque-identity registry, but only the opaque
owned handle and engine-side digest cross the control boundary. A container fork
preserves inherited refs but derives a new future-allocation domain, so its `/2`
digest is expected to differ without implying source mutation. `simulate_exact()`
strips its EngineState-only branch response
into the non-mapping nominal `DiagnosticTransition` /
`DiagnosticObservation` boundary. It is not an AgentObservation or sanitized
policy transition; an explicit `export_diagnostic()` call is required for
controller inspection. It remains fixed-hidden-RNG replay. The generic
`simulate(root, qualification_registry=...)` name opens an owned
`FairStochasticSession` only after
exact-runtime authorization and productive-backend checks succeed. Search samples
independent continuations through that session; it never receives the root
EngineState, fixed RNG cursor, or future roll as a policy feature. The session must
be released or used as a context manager. See [State contracts](STATE_CONTRACTS.md).
Fair-session response ledgers are not lifetime call quotas: terminal-only responses
receive an explicit capability-bound commit after complete Python validation, and a
request with continuations is compacted when its last continuation release is
acknowledged. Recent terminal requests remain in a bounded tombstone cache for
lost-ack retries. Checkpoint limits use the versioned
`conservative_retained_bytes_v2` accounting profile (including UTF-16 serializer
storage, Unity RNG allowance, cloned Bacteria collection topology, and the complete
owned opaque-identity registry snapshot), not UTF-8 payload length.

All mutating save/create calls carry a caller-selected rollback target:
`requested_state_id` for opaque EngineState snapshot/clone,
`requested_snapshot_id` for legacy diagnostic save-state, and a caller-selected
simulation ID for create/fixture/fork. Python chooses these IDs before transport and
never derives cleanup authority from a response envelope. Every simulation create
or fork also requires a caller-selected 256-bit `creation_token`; destroy requires
the matching `expected_creation_token`, checked without token-dependent early exit
for active records. Release/destroy retain owner-bound tombstones, so an
acknowledgement-loss retry returns `already_absent` as idempotent success while
foreign or never-issued IDs remain `not_found`. The three SDK ID namespaces are
exact 32-lowercase-hex UUID4 domains; a State handle can never be consumed by a
legacy snapshot endpoint or vice versa.

Rollback cleanup is acknowledged, not best-effort. Python validates the exact
resource ID, owner, schema, release/destroy flag, and unchanged-source proof. It
retries once immediately for the normal lost-ack race. If cleanup still fails,
`RollbackCleanupError` preserves the primary error, last cleanup error, and exact
private authority; callers can invoke `retry_cleanup()` until it receives a valid
absence proof. The original resource never silently becomes unreachable.

Handle cloning is not a battle fork. It only creates another independently
releasable reference to the same immutable checkpoint in the same simulation.
`fork()` claims a different server-only container, loads the selected EngineState,
and returns a separately destroyable `IsolatedSimulationEnv`. Publication requires
an exact source/live/dispatch-queue proof, frozen Context topology, identical RNG and
Bacteria fingerprints, and a structural serializer comparison that allows only the
new `BattleIdentifier`. A failed fork destroys/unclaims its unpublished destination.
Fork uses the source simulation's owned `BattleManager` and does not require an
ambient rendered live battle after that source was created. When a live battle is
present, its unchanged proof remains mandatory; every other active simulation is
also proved unchanged.
The capability is implementation-only until this path passes real-game fork/tree and
lifecycle qualification; exact cloned RNG remains diagnostic, not fair stochastic
search.

## Atomic exact-replay branch step

Search code must **not** implement a branch as separate `load_state()` and `step()`
RPCs. Frames can run between those calls and consume global RNG or advance other
runtime state.

Use the simulation primitive for deterministic diagnostics, replay verification,
and simulator qualification:

```python
result = sim.simulate_step(snapshot.snapshot_id, action)
```

The response is contractually labelled
`rng_semantics="fixed_hidden_rng_exact_replay"`. The branch restores the hidden
Unity RNG cursor stored in the snapshot. Repeating the same action therefore proves
exact replay, but comparing different sibling actions from that one cursor would let
a policy condition its choice on future random outcomes that a legitimate player
cannot know. This primitive is not, by itself, a competitive search policy.

The real attached backend executes one branch as a single Unity-main-thread RPC:

```text
verify live base still matches snapshot
        ↓
suppress client command presentation callbacks
        ↓
restore authoritative server snapshot
        ↓
restore snapshot Unity RNG state
        ↓
execute one authoritative semantic action
        ↓
capture successor observation/result
        ↓
restore authoritative base state
        ↓
silently resync client logical state
        ↓
restore the live RNG state seen on RPC entry
        ↓
restore client callbacks
```

This makes restore→random-consuming-action atomic and prevents branch evaluation
from intentionally advancing the caller-visible state. The presentation suppression
is still considered **experimental** until validated against the real game across all
action types.

### Bounded isolated batch branching

Per-request Unity main-thread scheduling is substantially more expensive than one
warm simulation step. `IsolatedSimulationEnv.batch_simulate_steps()` therefore
evaluates ordered sibling actions from the same owned snapshot in one RPC:

```python
batch = sim.batch_simulate_steps(
    snapshot.snapshot_id,
    candidate_actions,
)
for successor in batch.steps:
    ...
```

The RPC is isolated-only; there is deliberately no attached/live equivalent. Every
batch and child is labelled `fixed_hidden_rng_exact_replay`: all siblings start from
the same hidden RNG cursor. The batch is intended for regression, replay, profiling,
and deterministic simulator qualification—not for competitive action selection.
Competitive search requires a separate, qualified API that samples independent RNG
continuations or exposes explicit chance outcomes. CombatGod currently advertises
`stochastic_branch_sampling=false`, `chance_outcome_model=false`, and
`competitive_search_ready=false`.

The batch is bounded to 32 concrete actions so one request cannot monopolize Unity's
main thread for unbounded work. Input is validated before execution and result order
equals input order. Every child uses the full atomic branch transaction, while an
outer transaction again restores the caller's JSON state, Unity RNG cursor, and
Bacteria/modifier graph.
Both levels require dispatch suppression and complete live-source JSON, Bacteria, and
RNG isolation. A failed child aborts the RPC and returns no successful partial batch.

The result separates `bridge_elapsed_ms` from Python-observed `rpc_wall_ms`, making
Unity scheduling/IPC overhead measurable without confusing it with bridge compute.
The capability fields are `battle_sim_batch_branch_step=true` and
`battle_sim_batch_branch_step_max=32`. This is an implementation capability until the
same real-game qualification gates as the rest of the isolated backend pass.

## Branch determinism

`SimulationBattleEnv.check_branch_determinism()` stores one snapshot and calls the
atomic branch primitive repeatedly:

```text
snapshot S
  -> atomic A -> X, return to S
  -> atomic A -> X, return to S
  -> atomic A -> X, return to S
```

The helper compares:

- authoritative successor state hashes;
- reward;
- terminated/truncated flags;
- command acceptance; and
- the caller-visible hash after every branch.

Temporary snapshots are released even when a branch fails.

The CLI exposes this as:

```bash
soc-rl branch-test --allow-attached-branching --repeats 3 --action-type attack
```

`--allow-live-restore` remains as a compatibility alias for the opt-in flag, but the
branch implementation no longer performs a Python-level load→step→load loop.

The bridge deliberately reports `deterministic_replay: false` until real branch tests
prove identical successors. Support for RNG restoration is a capability; verified
determinism is evidence, not an assumption.

## Structured and bounded spell resolution

The RL-facing spell interface remains factorized: a policy chooses the spell, then
queries `battle.spell_target_options` for each successive target mask. Live state can
change between those RPCs, so `try_resolve_spell_action()` keeps structured stale and
budget-exhaustion handling for interactive/debug use.

Regression tests need a different property: obtain one concrete legal spell once,
then replay that exact concrete action through the atomic branch primitive. For that
case v0.4.3.2 adds a bounded single-RPC helper:

```python
resolution = env.resolve_spell_choice(
    choice,
    expected_state_hash=state_hash,
    max_nodes=4096,
    timeout=1.5,
)
```

The completion search runs inside the Unity/C# bridge instead of performing one
Python↔game round trip per target-search node. It is a test/convenience endpoint, not
a replacement for factorized policy actions.

Both resolution paths report `stale_action`, `incomplete`,
`resolution_exhausted`, `resolution_nodes`, and `resolved` as structured outcomes.

## Branch report semantics

The CLI does not conflate missing coverage with nondeterminism:

- `deterministic` means every branch that actually ran reproduced and the base was restored;
- `coverage_complete` means every action type requested for that invocation was tested;
- `verified` means both are true.

When no explicit `--action-type` is supplied, the default sweep tests every action
family available in the current state. Action families absent from the current
fixture are listed separately under `known_action_types_not_available`.

See [`REGRESSION_SCENARIOS.md`](REGRESSION_SCENARIOS.md) for the controlled-map
coverage required before 1.0.

## Current limitation

Attached diagnostic branching does **not** make the live rendered battle a CombatGod
Think simulator. Training and exact-replay simulation must use the implemented
server-only `IsolatedSimulationEnv`, and that backend must still pass the current
real-game qualification profile for the supported build/fixture before it is called
`simulation_search_ready`. `competitive_search_ready` remains false even after that
profile passes until the stochastic-continuation implementation receives
exact-runtime real-game qualification and external authorization, or a separately
versioned chance-outcome model receives equivalent qualification.


## Nonserialized runtime state

A critical v0.4.3.3 invariant is that SoC's serialized battle state is not the whole simulation state. The bacteria/modifier system maintains a runtime graph and applied modifier sets outside the BattleState JSON; SoC's own synchronization path treats these modifiers separately.

Attached diagnostic restore therefore performs, atomically on Unity's main thread:

1. deserialize the authoritative battle state;
2. clear/rebuild the bacteria runtime graph from restored owners;
3. mirror the authoritative state to the client;
4. rebuild the client bacteria graph and apply the server modifier snapshot;
5. restore Unity RNG;
6. execute the branch;
7. restore all of the above before returning.

`branch-test` requests raw successor payloads only for diagnostics. If successor hashes disagree, Python returns a bounded structural path diff and a nondeterminism-pattern classification without dumping the full internal game state.


## v0.4.3.4 safety conclusion

Repeated real-game testing proved that attached atomic branching is not search-safe. Although an individual RPC can restore the authoritative state and RNG before it returns, SoC can leave queued/reactive work that runs on later Unity frames. A multi-action sweep caused subsequent caller-visible state changes and renderer corruption.

Therefore the CLI fails closed for attached multi-action sweeps. Only one explicitly requested action family may be tested on a disposable battle. `soc-rl sim-probe` exposes the concrete manager/container/context lifecycle needed to implement the isolated backend.


## v0.4.4 isolated backend

The runtime probe established that SoC's concrete `BattleManager` owns:

- `_activeContainers: Dictionary<string, BattleContainer>`;
- `_inactiveContainers: Queue<BattleContainer>`;
- `ClaimBattlefield(string)` / `UnclaimBattlefield(string)`;
- per-container `BattleState`, `BattleFacade`, `BacteriaSystem`, `TriggerSystem`,
  caches, statistics, timers, and a networking/Zenject `Context`.

CombatGod uses this existing lifecycle rather than manually recreating SoC's DI graph.

Creation is:

```text
live authoritative BattleState
        ↓ Serialize
BattleManager.CanClaimBattlefield(sim-id)
        ↓
BattleManager.ClaimBattlefield(sim-id)
        ↓
server-only BattleContainer
        ↓ Deserialize(live state)
rewrite BattleState.BattleIdentifier = sim-id
        ↓
rebuild bacteria/modifier runtime
        ↓
IsolatedSimulationEnv
```

No client battlefield is claimed, so the simulation has no renderer-facing facade or
battle visuals.

### RNG ownership

`UnityEngine.Random` is process-global, so an isolated container alone is not enough.
Each simulation record owns a saved Unity RNG cursor. Every simulation step executes:

```text
save process/live Unity RNG
load simulation RNG
execute simulation command synchronously
capture updated simulation RNG
restore process/live Unity RNG
```

Simulation snapshots store the simulation RNG cursor alongside the serialized battle
state. Branch evaluation restores both and returns the simulation to its base state.

### Resource ownership

Every isolated simulation has an explicit ID and must be destroyed:

```python
with IsolatedSimulationEnv.create_from_live(client) as sim:
    ...
# destroy/unclaim occurs even on exceptions
```

Destroying a simulation first proves exact ownership, restores the Context registrations
required by SoC teardown, and calls `UnclaimBattlefield`. Only after that release is
proven successful does CombatGod remove the simulation record and its owned snapshots.
An ownership-unknown or partially pooled container remains visible for diagnostics and
faults the manager-wide simulation backend instead of being forgotten.

### Verification gate

v0.4.4 implements the backend but does **not** claim search readiness by construction.

```bash
soc-rl sim-smoke --repeats 5 --action-type attack
```

must prove all of the following in the real game:

1. a spare server battlefield can be claimed;
2. cloning does not alter the live source hash;
3. repeated RNG-sensitive branches produce identical successor hashes;
4. the simulation base is restored after every branch;
5. the live source hash remains unchanged after all branches;
6. destroying/unclaiming the simulation leaves no owned simulation behind.

The smoke test is necessary but no longer sufficient for promotion. v0.4.5.1 adds the
full qualification gate below.


## v0.4.5.1 qualification gate

The isolated backend is qualified through `soc-rl sim-qualify`, not by a capability
flag alone. The harness performs repeated create/destroy cycles, representative
action-family branch checks, deterministic multi-step trajectory replay, duplicate
bounded search-tree construction, concurrent-container isolation, structural leak
checks, and process-level memory/throughput measurement.

`battle.sim.metrics` exposes bridge-owned simulation/snapshot counts so long-running
search cannot silently leak serialized states or claimed battle containers. See
[`QUALIFICATION.md`](QUALIFICATION.md) for the acceptance contract.


## v0.4.5.2 complete context freeze

Runtime inspection found that detaching a battle `Context` from its parent `_subContexts` list is not sufficient. `Context.Initialize()` independently registers the same object with the project-level Zenject `TickableManager` for both normal and late ticks. Those registrations can remain dormant while a simulation is idle and then process reactive work on the first Unity frame after a simulated action.

An isolated simulation therefore freezes all automatic frame entry points for its lifetime:

```text
parent Context._subContexts  -> detached
TickableManager normal tick -> Remove(context)
TickableManager late tick   -> RemoveLate(context)
```

Destroy restores `Add(context)`, `AddLate(context)`, and the parent sub-context registration before `BattleManager.UnclaimBattlefield()`.

The quiescence gate now has two halves: it first proves an untouched simulation is stable across wall-clock frames, then executes one legal simulation action and proves that returned successor remains unchanged across additional frames. The second half is required because pending reactive work may only become visible after an action.


## v0.4.5.3 explicit reactive settling

A frozen server context is necessary but not sufficient: a semantic command can leave
simulation-local reactive queues armed. The isolated `battle.sim.step` and
`battle.sim.branch_step` paths therefore synchronously pump only the local
`ReactiveSystemManager` (`Tick` + `LateTick`) until the authoritative serialized
state is stable, with a bounded fail-closed pass count. Stability means two
consecutive clean, identical **complete EngineStates**: serializer payload, Unity RNG
cursor, and nonserialized Bacteria/modifier runtime. JSON-plus-Bacteria equality is
not sufficient because an otherwise invisible reactive RNG read changes the exact
continuation. Fingerprint capture itself must leave the Unity cursor unchanged. AI
and unrelated timer tickables are deliberately not pumped.

One simulation step means: **command + simulation-local reactive consequences + settled state**.
No further state change is permitted between explicit simulation RPCs.

Simulation destruction keeps the battlefield frozen while its simulation-only runtime
is cleaned, then restores Tick/LateTick/parent registration immediately before SoC's
`UnclaimBattlefield`/pool-return path. Ownership bookkeeping is removed only after all
cleanup succeeds, so a failed destroy remains retryable.


## v0.4.5.4 server-only client-dispatch isolation

Runtime tracing showed that simulation commands execute their authoritative server
responses synchronously but still enqueue those same battle responses into the shared
`ServerCommandDispatchQueue`. On the next Unity frame the live `ClientCommandProcessor`
would receive responses carrying the simulation battle identifier. Because no client
battlefield exists for a server-only simulation, this produced client-side null
references and could double-apply shared battle response logic after `sim.step()` had
already returned.

Every isolated simulation action/branch is now wrapped in a dispatch transaction:

```text
snapshot shared server dispatch queues
        ↓
execute simulation command + local reactive settling
        ↓
remove every response appended during the simulation RPC
        ↓
restore the exact pre-RPC queue prefix
        ↓
re-resolve and verify queue objects + frozen Context topology
        ↓
return settled simulation state
```

The operation runs atomically on Unity's main thread, so the shared dispatch queue cannot
legitimately drain or reorder its pre-existing prefix during the callback. If that
invariant is violated the simulation fails closed. A server-only simulation must produce
**zero client-visible network traffic**.

The cached dispatch queue is only an entry identity anchor. Transaction exit resolves
the current command processor again and requires the outer queue plus both underlying
shared queue objects to be the same objects captured at entry. Queue removal/replacement,
or re-registration of the simulation Context in the parent, normal-tick, or late-tick
path, aborts publication and rolls the state transaction back. Queue suppression is
still attempted before reporting a freeze-topology failure so appended responses are
not left for a later rendered frame.


## v0.4.5.5 structural drift diagnostics

`battle.sim.step` retains the exact serialized state captured at return. The next
`battle.sim.drift_diagnostics` call compares that A-side snapshot with the current
B-side state and returns bounded structural differences plus simulation Context,
tickable, response-subscriber, bacteria, and dispatch-suppression diagnostics.

The qualification harness also compares policy-semantic observation hashes so raw
serializer/runtime noise is distinguishable from a genuinely different agent-visible
state.


## v0.4.5.6 hash-coherent observation barrier

Runtime evidence showed a different failure mode from frame drift: the normalized
observation itself can invoke SoC facade reads that lazily materialize
serializer-visible bookkeeping. Capturing `control.state_hash` before those reads
returned a stale hash even though the state was stable by the time `sim.step()`
finished.

Observation capture is now a bounded convergence operation:

```text
serialize authoritative state A
        ↓
materialize every normalized observation section
        ↓
serialize authoritative state B
        ↓
A == B ? return payload + hash B : rebuild from B
```

The bridge returns only a payload built during a pass whose start and end hashes are
equal. If no stable pass is reached within the bound, the RPC fails closed. No
SoC-facing reads occur after the final hash is captured. For an accepted step the
following values must be identical:

- `observation.control.state_hash`;
- `info.state_hash_after`; and
- `battle.sim.drift_diagnostics.immediate_state_hash`.

`sim-quiescence` verifies this three-way equality separately from wall-clock
quiescence. A mismatch is reported as `step_observation_state_hash_mismatch`, not as
post-return Unity drift.

## v0.4.5.8 bacteria runtime snapshots

Songs of Conquest does not serialize the complete battle runtime into `BattleState` JSON.
In particular, `BacteriaManager` caches bacteria instances whose runtime cursors, generated
modifier lists, enable/dirty flags, and duration bookkeeping live outside the serialized
state. SoC also synchronizes effective bacteria modifier sets separately from the serialized
battle state.

Isolated simulation snapshots therefore capture, in addition to BattleState JSON and Unity
RNG state:

- the authoritative `_highestChildId` cursor,
- the active bacteria cache keyed by bacteria reference id,
- nonserialized scalar runtime fields on bacteria instances,
- generated/applied bacteria modifier lists,
- duration dirty/expired runtime flags, and
- SoC's effective `ModifierChangeSet` snapshot.

Restore is fail-closed. The bridge clears the pooled bacteria runtime, rebuilds a clean graph,
requires the rebuilt cache ids/types to match the snapshot, restores the captured runtime
cursor, removes temporary reconstruction modifiers, reapplies the captured effective
modifiers, restores `_highestChildId`, and clears reconstruction-only change-set work.

Simulation destruction also clears the bacteria runtime before returning a battlefield to
SoC's pool. This prevents one CombatGod simulation from inheriting nonserialized bacteria
history from a previously released simulation container.

## v0.5.3.2 atomic RPC and owner lifecycle

Every isolated read, write, query, profile, load, step, and branch now executes inside one
transaction spanning all authoritative state that CombatGod must own:

- exact BattleState JSON and hash;
- simulation-local Unity RNG cursor while preserving the process cursor;
- an immutable fingerprint plus restore payload for the nonserialized Bacteria/modifier graph;
- both shared `ServerCommandDispatchQueue` queues; and
- the last committed observation/state anchor.

The bridge publishes snapshot IDs, RNG cursors, counters, and drift anchors only after the
full commit succeeds. Any callback, observation, settle, or queue-cleanup failure restores
the entry checkpoint. An incomplete state rollback faults the simulation; any uncertainty
about a shared dispatch queue, pool, or freeze route faults every simulation owned by that
`BattleManager` and requires a scene/process reset.

`BattleManager.Dispose` is lifecycle-patched at the owner boundary. Before SoC destroys its
active and inactive containers, CombatGod best-effort restores all three Context routes for
every topology-mutated record so Zenject teardown cannot remove an already-removed tickable.
The finalizer preserves SoC's exact original exception. Successful owner disposal retires
the records; failed disposal refreezes only positively still-claimed live Contexts and keeps
fault diagnostics. No simulation is allowed to continue after it loses structural freeze.

Branch isolation is checked even when the simulated action or rollback throws. The live
source's JSON, Bacteria fingerprint, and process RNG cursor must all remain identical.

## v0.5.3.3 transactional lifecycle and composite quiescence

Creation now takes an exact live-source checkpoint and shared-dispatch-queue baseline
before probing or claiming a pooled battlefield. A provisional ownership record exists
before `ClaimBattlefield`; it becomes ready only after clone initialization, exact
Bacteria-runtime restoration, all three Context freeze routes, live-source equality, and
final queue restoration have been proven. Caller-supplied simulation IDs are strict,
custom handles reserved before capacity/claim probing and consume a fixed 65,536-entry
process-lifetime no-ABA budget, so delayed cleanup from a no-spare attempt cannot acquire
or destroy a later resource with the same name. SDK calls use `socrl-client-sim-` plus a
32-lowercase-hex UUID4 and bounded recent owner tombstones. Malformed
`socrl-client-*` identifiers and cross-domain prefixes are rejected. The `socrl-sim-`
prefix remains bridge-reserved.

Claim start and positively confirmed registry ownership are recorded separately. If SoC
throws while creating or dequeuing a container before its active-registry key exists,
`IsClaimed=false` is not treated as proof of clean release: the record is retained no-touch
and the manager is faulted until disposal/reset.

The BattleManager's immutable claimed-container key is separate from the mutable
`BattleState.BattleIdentifier`. This matters during failed creation: `Deserialize` may
already have copied the live identifier when a later operation throws. Pool cleanup
therefore resolves and clears only the explicitly claimed simulation Bacteria system and
can never use the partially cloned state as lookup authority.

Destroy is idempotent after a clean pool return, even if a later source- or queue-proof
failed and the caller retries. Conversely, any incomplete pool return faults the current
BattleManager backend before another container can be claimed. The retained record remains
available to destroy/list/metrics for cleanup and diagnosis; ordinary simulation work
requires a scene/process reset. Successful BattleManager disposal also retires snapshots
owned by that manager when no simulation record remains.

The same ownership rule covers opaque EngineState IDs and legacy diagnostic snapshot
IDs, not only simulation containers. Their caller-owned namespaces are disjoint,
active records are checked before history, and endpoint kind plus owner are part of
authority. Released SDK IDs enter fixed bounded LRU caches (simulation 4,096,
EngineState 8,192, legacy snapshot 4,096). This lets training allocate indefinitely;
old evicted UUID4 values rely on 128-bit CSPRNG non-reuse, which is the supported SDK
threat model. Deliberate raw-RPC reuse is unsupported. `battle.sim.metrics` schema
`soc-sim-metrics/1` reports aggregate cache capacity, occupancy, insertions,
evictions, idempotent-cleanup hits, authority-mismatch rejects, and conservative
opaque-identity authority/snapshot binding counts and owned bytes without identifiers
or owner data. It fails closed if an owned complete-state record or simulation facade
is missing its registry owner. Future fair-session and continuation handles must use
the same bounded owner/domain approach rather than a process-lifetime allocation
ceiling.

An action is complete only after CombatGod synchronously pumps simulation-local
`ReactiveSystemManager` tick/late-tick work. It never advances AI, timers, live contexts,
or other tickables. Settling requires two consecutive clean, identical composite states
(authoritative JSON hash plus immutable Bacteria/modifier fingerprint). Dirty/rebuild/
pending-destroy flags reset that proof, and failure to converge within the bounded pass
count rolls the transaction back and fails closed. Step diagnostics expose both JSON hashes
and runtime fingerprints so unexplained drift can be compared structurally.
