# Isolated simulation qualification

`IsolatedSimulationEnv` is intended to become the backend for CombatGod Think and
high-throughput RL/search. A server-only battle container existing is not enough even
for exact replay/search infrastructure; it requires evidence that the container is
deterministic, isolated, leak-free, and reusable. Competitive stochastic search has an
additional chance-outcome requirement described below.

Qualification keeps three contracts distinct:

- **EngineState** is bridge-internal authoritative state, including hidden RNG/runtime
  state needed for exact restore. It is never a policy observation.
- **AgentObservation** is the validated player-legal semantic view used by policies.
- **LegalActionSet** is the race-bound action surface produced from SoC's authoritative
  validators.

Matching cloned EngineState/RNG successors is exact-replay evidence. It does not prove
that a competitive search policy can sample the legitimate stochastic continuations of
one visible AgentObservation. See [`STATE_CONTRACTS.md`](STATE_CONTRACTS.md) for the
normative separation and the separately qualified stochastic-search requirement.

The bridge can implement `battle.sim.fork` while still reporting
`search_ready=false`. `battle_sim_fork_status=implementation_available_runtime_qualification_required`
means the source-to-new-container transaction exists, not that real SoC has certified
it. Qualification must exercise forked multi-step replay, sibling-tree stress,
source/live invariance, repeated destroy/unclaim, quiescence, and structural resource
leak checks before fork capability contributes to a readiness claim. The fake backend
is evidence only for API/ownership plumbing.

The current harness emits `soc-sim-qualification/0.5.5` reports:

```bash
soc-rl sim-qualify --fixture-id YOUR_FIXTURE_ID --output qualification.json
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

Inside the step RPC, quiescence is stronger than repeated JSON equality. The bridge pumps
only the isolated Context's `ReactiveSystemManager` and requires two consecutive clean,
identical complete EngineState hashes covering authoritative JSON, the Unity RNG cursor,
and the Bacteria/modifier runtime fingerprint. Bacteria dirty/rebuild/pending-destroy
state resets convergence, and RNG consumption during fingerprint capture fails closed.
The controller-only settle diagnostics retain the component and complete-state hashes;
a missing local reactive pump or bounded-pass non-convergence fails the transaction
instead of returning a state that can drift before the next RPC.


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

The report distinguishes `root_action_types_available` from
`root_action_types_qualified`. An available family is qualified only when its repeated
branch result is raw- and policy-semantically deterministic, every outcome was accepted,
and the base snapshot was restored.

### Multi-step trajectory determinism

The harness generates a deterministic multi-step trajectory, restores its root
snapshot, then replays the exact concrete action sequence several times.  Every
intermediate successor hash and policy-semantic hash must match the original run.

This detects runtime state that may not matter for a single branch but diverges over
multiple command transitions.

`trajectory_action_types_exercised` records what generation attempted. Those types are
copied to `trajectory_action_types_qualified` only if the complete trajectory phase,
including every accepted generation/replay step, full reward/terminal/truncation
signature, repeated restore, read/query-sequence probes, and final base restoration, is
verified. A terminal result does not waive the minimum multi-step depth; a battle that
ends too early is unsuitable as the corresponding stress fixture. Root, verified
trajectory, and verified tree types form `run_action_types_qualified`;
`--require-action-type` gates this run-wide union rather than root availability alone.

### Search-tree stress

The harness builds the same bounded depth/branching tree twice from one root snapshot.
Snapshots are created and released as nodes are expanded.  The complete ordered tree
signature must reproduce exactly, and the simulation must end at the original root.
Both runs must actually reach the bounded target node count, depth, and branching;
configuring a large limit does not qualify a tree that terminates after a few nodes.
Each edge signature includes raw and policy-semantic successor hashes, reward,
acceptance, termination, and truncation.

### Parallel-container isolation

The harness claims the configured number of isolated simulations at once. The requested
capacity must be met; when at least two containers are requested, mutating one must
produce a real state change while leaving every other container and the live battle
unchanged. All created contexts must report frozen. A one-container diagnostic can still
pass its configured checks, while the canonical exact-replay profile requires two so
container-to-container isolation is actually exercised.

### Resource and memory checks

The bridge exposes:

```bash
soc-rl sim-metrics
```

which reports CombatGod simulation/snapshot ownership plus process-level managed heap,
working set, and private-memory diagnostics.  Structural counts are authoritative for
leaks. Qualification therefore requires the final active-battle count to equal its
baseline and zero residual active, cleanup-pending, faulted, or frozen CombatGod
simulation records, zero simulation-owned snapshots, and no backend-fault marker, in
addition to zero owned snapshot growth. Every temporary snapshot release must also
return positive ownership proof. Memory growth is a
bounded diagnostic because Unity may legitimately retain newly initialized caches.

The default memory-growth allowance is 256 MiB and can be changed with
`--memory-growth-limit-mb`.

## Result semantics

A qualification report contains:

- `fixture_id`: an optional caller-owned stable identifier. It is deliberately not
  inferred from the current battle; release-suite input requires it;
- strict reusable `metadata` identifying the environment, bridge, game/Unity runtime,
  platform, public schemas, and unique run ID;
- `runtime_evidence.real_game`: true only for a game-bound `SocRlBridge` runtime that
  does not identify itself as a qualification fixture. The in-process fake bridge is
  useful for tests but can never produce exact-replay/simulation-readiness evidence;

- `configured_checks_passed` (and its compatibility alias `verified`): every requested
  correctness phase passed, live state stayed unchanged, no owned resources leaked,
  memory remained within the configured bound, and every required action family was in
  the run-wide qualified union;
- `exact_replay_ready`, `simulation_search_ready`, and
  `position_simulation_search_ready`: configured checks passed, the runtime is
  real-game evidence, and both the canonical
  `soc-isolated-exact-replay-ready/1` configuration thresholds and achieved
  exact-replay/isolation evidence were met;
- `stochastic_rng_sampling_qualified: false`, `competitive_search_ready: false`, and
  generic `search_ready: false`: exact cloned-RNG determinism is not stochastic chance
  sampling. These claims remain closed until the separate stochastic-continuation
  implementation has exact-runtime real-game evidence and external authorization;
- `canonical_exact_replay_configuration_met` and
  `canonical_exact_replay_evidence_met`: separate requested bounds from what the run
  actually exercised. The retained `canonical_search_ready_*` spellings name the same
  simulator profile and do not elevate it to competitive-search evidence;
- `root_action_types_available`, `root_action_types_qualified`,
  `trajectory_action_types_qualified`, `tree_action_types_qualified`, and
  `run_action_types_qualified`: position-local action evidence without conflating
  availability with successful qualification;
- `global_regression_coverage_complete: null` with
  `global_regression_coverage_status: not_assessed_by_single_position_run`: a single
  position cannot certify aggregate Core/Spells/Abilities/RNG fixture coverage; and
- `step_reported_hash_consistent` / `step_immediate_hash_consistent` in the
  quiescence phase, proving the returned step observation names the exact state at
  RPC return; and
- per-phase evidence and timing distributions.

The 0.4.5 fields `global_action_types_not_present_in_position` and the root-local
action-phase `required_coverage_complete` aliases remain present but are explicitly
listed under `deprecated_fields`. The old `search_ready_profile` and
`canonical_search_ready_*` names are likewise explicit aliases for the exact-replay
profile. New consumers should use the unambiguous fields above.

The canonical exact-replay/simulation minimum is 100 lifecycle cycles, three branch repeats, an
8-step/3-replay trajectory, a depth-3/branching-3 tree with 40 nodes, two simultaneous
simulations, bounded spell resolution with at least 4096 nodes/two seconds, five
quiescence samples spaced by at least 50 ms, and a memory-growth allowance no looser
than 256 MiB. These are not configuration-only checks: the report also requires the
corresponding completed cycles/outcomes/replays, 40 nodes at depth/branching 3 in both
trees, two actually isolated containers, and both sets of five quiescence samples.
Smaller or under-filled diagnostics can still return `verified: true`, but must return
`simulation_search_ready: false` and list the missing configuration/evidence thresholds in
`exact_replay_profile.unmet_requirements`. The retained `search_ready_profile` key is an
identical compatibility alias, not a competitive-search profile.

`soc-rl sim-qualify` exits non-zero when configured checks fail. Add
`--require-simulation-search-ready` when automation must also reject a correct but
non-canonical or under-filled exact-replay diagnostic run. `--require-search-ready` is
the stricter generic/competitive gate and intentionally fails while stochastic
sampling is unavailable or lacks exact-runtime qualification and authorization.

`search_ready` in the normal bridge capability report remains false. Capability is not
evidence, and exact replay alone is not a competitive-search claim.

## Recommended development acceptance run

```bash
soc-rl sim-qualify \
  --fixture-id YOUR_FIXTURE_ID \
  --cycles 100 \
  --branch-repeats 3 \
  --trajectory-depth 8 \
  --trajectory-repeats 3 \
  --tree-depth 3 \
  --tree-branching 3 \
  --tree-max-nodes 40 \
  --parallel-sims 2 \
  --require-simulation-search-ready \
  --output qualification.json
```

After the dedicated regression maps exist, qualification should be repeated across the
Core, Spells, Abilities, and RNG fixtures rather than relying on one arbitrary battle.
Use `--require-action-type` on a focused fixture, or `--require-all-action-types` on a
fixture deliberately constructed to expose the complete known action surface. Missing
required families make the qualification fail instead of being treated as merely absent.

## Persisted-report validation

Saved JSON is untrusted input. Validate it offline before it enters release tooling:

```bash
soc-rl sim-qualification-validate qualification.json \
  --require-canonical \
  --require-fixture-id
```

The validator accepts only the exact current schema and current top-level structure,
validates nested phase evidence without scalar coercion, and re-derives configuration,
action coverage, leak/memory, canonical-profile, exact-replay, and competitive-readiness
claims. Unknown,
missing, duplicated JSON fields and inconsistent derived values fail closed. An older
report is historical diagnostic data, even if it contains `"search_ready": true`; it is
never upgraded or interpreted as current release evidence.

## Cross-fixture release suite

After every intended fixture has produced a canonical real-game report, aggregate the
reports without depending on their command-line order:

```bash
soc-rl sim-qualification-suite \
  qualification-a.json \
  qualification-b.json \
  --output qualification-suite.json
```

The `soc-sim-qualification-suite/0.5.5` artifact is self-contained: each source report,
its SHA-256 digest, fixture/run identity, and normalized runtime identity are embedded.
The aggregator rejects a non-canonical or non-real/fake report and any
missing/duplicate fixture/run ID. It
credits an action family only from a report whose position is
`position_simulation_search_ready` and whose
runtime is real-game evidence. By default the suite requires every action family in the
current public `ACTION_TYPES` contract. It derives suite
`exact_replay_ready: true` / `simulation_search_ready: true` only when:

1. every input position passed its complete canonical runtime evidence;
2. every input is real-game rather than fake/unbound evidence;
3. environment, game, Unity, platform, bridge, and schema identities agree; and
4. the credited union covers the complete required action surface.

Even a complete suite keeps `stochastic_rng_sampling_qualified`,
`competitive_search_ready`, and generic `search_ready` false. Hidden-RNG exact replay is
never credited as competitive evidence.

No fixture names, scenario IDs, supported game builds, or platform support claims are
invented by the aggregator. Those remain release-owned inputs and policy decisions.

Persisted self-contained suite artifacts can be revalidated as an offline release gate:

```bash
soc-rl sim-qualification-suite-validate qualification-suite.json
```

The command exits non-zero both for an invalid artifact and for a valid but incomplete
exact-replay suite; its JSON summary distinguishes `valid`,
`simulation_search_ready`, and the deliberately false competitive/generic claims.
