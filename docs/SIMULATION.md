# Simulation contract

Current simulation contract: **v0.4.5.8**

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

A real-game snapshot contains both:

- the authoritative serialized battle state; and
- `UnityEngine.Random.state` at the snapshot boundary.

`InstanceRandomSeed` is already part of the serialized battle state, but it is not
the same thing as the current global Unity PRNG cursor.

`battle.load_state` verifies the authoritative serialized hash after restore. It is
still renderer-unsafe and exists for explicit diagnostics, not normal Live mode.

## Atomic branch step

Search code must **not** implement a branch as separate `load_state()` and `step()`
RPCs. Frames can run between those calls and consume global RNG or advance other
runtime state.

Use the simulation primitive:

```python
result = sim.simulate_step(snapshot.snapshot_id, action)
```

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

v0.4.3.2 improves attached diagnostic branching, but it does **not** make the live
rendered battle the long-term CombatGod Think simulator. High-throughput search and
training still require the isolated backend on the 1.0 roadmap.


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

Destroying a simulation releases all bridge snapshots owned by that simulation before
calling SoC's `UnclaimBattlefield`, returning the container to the game's inactive
battlefield pool.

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
state is stable, with a bounded fail-closed pass count. AI and unrelated timer
tickables are deliberately not pumped.

One simulation step means: **command + simulation-local reactive consequences + settled state**.
No further state change is permitted between explicit simulation RPCs.

Simulation destruction returns the battlefield to SoC while the context is still
frozen, then restores its Tick/LateTick/parent registrations. Ownership bookkeeping
is removed only after all cleanup succeeds, so a failed destroy remains retryable.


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
return settled simulation state
```

The operation runs atomically on Unity's main thread, so the shared dispatch queue cannot
legitimately drain or reorder its pre-existing prefix during the callback. If that
invariant is violated the simulation fails closed. A server-only simulation must produce
**zero client-visible network traffic**.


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
