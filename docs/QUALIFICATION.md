# Isolated simulation qualification

`IsolatedSimulationEnv` is intended to become the backend for CombatGod Think and
high-throughput RL/search.  A server-only battle container existing is not enough;
search requires evidence that it is deterministic, isolated, leak-free, and reusable.

v0.4.5.8 provides the current qualification harness:

```bash
soc-rl sim-qualify --output qualification.json
```

Run it on a stable player turn in a disposable or dedicated regression battle.  The
command never rewinds the rendered battle.  It operates only on server-only claimed
battlefields and continuously verifies that the live source hash does not change.

## Qualification phases

### Quiescence gate

Before stress/search qualification, the harness creates an isolated simulation and checks quiescence twice. First it samples the untouched authoritative state across real Unity frames. Then it executes one legal simulation action and samples the returned successor across additional frames without issuing another command. Both sequences must remain identical and the simulation must report `context_frozen: true`. The post-action half catches dormant Tick/LateTick registrations that only mutate state after reactive work has been armed.

The accepted step must also satisfy a separate hash-coherence invariant:

```text
observation.control.state_hash
    == info.state_hash_after
    == drift_diagnostics.immediate_state_hash
```

This prevents a read-time materialization change from being misclassified as a later
Unity-frame mutation. The report exposes materialization pass/hash diagnostics and
uses `step_observation_state_hash_mismatch` when this contract is violated.


### Lifecycle soak

The default qualification performs 100 create/use/destroy cycles.  Every cycle must:

1. claim a server-only battlefield;
2. clone the live authoritative state without changing it;
3. enumerate a complete action set;
4. execute one legal simulation action when available;
5. destroy/unclaim the simulation; and
6. leave zero owned simulations behind.

### Action-family branch determinism

One representative of every action family available in the current position is
replayed from the same snapshot several times.  Raw successor state, policy-semantic
state, command outcome, RNG restoration, and base restoration must agree.

A position is not expected to contain every Songs of Conquest action family.  Missing
families are reported separately.  The dedicated regression scenarios are responsible
for global move/attack/wait/end-turn/spell/ability coverage.

### Multi-step trajectory determinism

The harness generates a deterministic multi-step trajectory, restores its root
snapshot, then replays the exact concrete action sequence several times.  Every
intermediate successor hash and policy-semantic hash must match the original run.

This detects runtime state that may not matter for a single branch but diverges over
multiple command transitions.

### Search-tree stress

The harness builds the same bounded depth/branching tree twice from one root snapshot.
Snapshots are created and released as nodes are expanded.  The complete ordered tree
signature must reproduce exactly, and the simulation must end at the original root.

### Parallel-container isolation

The harness attempts to claim multiple isolated simulations at once.  Capacity beyond
one is useful for future vectorization but is not currently required for search
correctness.  When at least two containers are available, mutating one must leave the
other and the live battle unchanged.

### Resource and memory checks

The bridge exposes:

```bash
soc-rl sim-metrics
```

which reports CombatGod simulation/snapshot ownership plus process-level managed heap,
working set, and private-memory diagnostics.  Structural counts are authoritative for
leaks.  Memory growth is a bounded diagnostic because Unity may legitimately retain
newly initialized caches.

The default memory-growth allowance is 256 MiB and can be changed with
`--memory-growth-limit-mb`.

## Result semantics

A qualification report contains:

- `verified`: every correctness phase passed, live state stayed unchanged, no owned
  resources leaked, and memory remained within the configured bound;
- `search_ready`: equivalent to `verified` for the current game build/position;
- `global_regression_coverage_complete`: whether this position happened to expose all
  known action families; and
- `step_reported_hash_consistent` / `step_immediate_hash_consistent` in the
  quiescence phase, proving the returned step observation names the exact state at
  RPC return; and
- per-phase evidence and timing distributions.

`search_ready` in the normal bridge capability report remains false until the isolated
backend has passed this real-game qualification during development.  Capability is not
evidence.

## Recommended development acceptance run

```bash
soc-rl sim-qualify \
  --cycles 100 \
  --branch-repeats 3 \
  --trajectory-depth 8 \
  --trajectory-repeats 3 \
  --tree-depth 3 \
  --tree-branching 3 \
  --tree-max-nodes 40 \
  --parallel-sims 2 \
  --output qualification.json
```

After the dedicated regression maps exist, qualification should be repeated across the
Core, Spells, Abilities, and RNG fixtures rather than relying on one arbitrary battle.
Use `--require-action-type` on a focused fixture, or `--require-all-action-types` on a
fixture deliberately constructed to expose the complete known action surface. Missing
required families make the qualification fail instead of being treated as merely absent.
