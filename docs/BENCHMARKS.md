# Benchmark suites

CombatGod's benchmark layer schedules policy-safe battles. It is not a trained
agent, an observation encoder, a reward definition, or evidence that the real game
backend is qualified.

The public contracts are:

- suite manifest: `soc-benchmark-suite/1`
- run report: `soc-benchmark-run/2`
- execution receipt: `soc-benchmark-execution-receipt/2`
- policy request: `soc-benchmark-policy-request/1`
- referenced fixture: `soc-battle-fixture/1`

## Suite contract

A suite declares logical agent slots, one exact public policy seed per slot,
immutable fixture identities, exact engine seeds, explicit attacker/defender
assignments, and control-flow limits. Lists must be sorted and identifiers unique,
so execution order and SHA-256 identities are stable across implementations.

```json
{
  "schema": "soc-benchmark-suite/1",
  "suite_id": "combatgod-core-v1",
  "agent_slots": ["candidate", "reference"],
  "policy_seeds": {
    "candidate": 101,
    "reference": 202
  },
  "fixtures": [
    {
      "schema": "soc-battle-fixture/1",
      "fixture_id": "CombatGod_Core",
      "descriptor_sha256": "<lowercase SHA-256 of the validated descriptor>"
    }
  ],
  "matches": [
    {
      "match_id": "core-001",
      "fixture_id": "CombatGod_Core",
      "seeds": {
        "battle_rng_seed": 17,
        "unity_rng_seed": 29
      },
      "sides": {
        "attacker": "candidate",
        "defender": "reference"
      }
    },
    {
      "match_id": "core-002",
      "fixture_id": "CombatGod_Core",
      "seeds": {
        "battle_rng_seed": 17,
        "unity_rng_seed": 29
      },
      "sides": {
        "attacker": "reference",
        "defender": "candidate"
      }
    }
  ],
  "episode_limits": {
    "step_limit": 512,
    "stale_limit": 8
  }
}
```

The seed fields are intentionally redundant with the fixture descriptor. The runner
requires exact equality. This makes hidden engine RNG inputs visible during suite
review while the descriptor digest prevents them from being changed independently.
They are engine-only metadata: a match factory receives them, a policy does not.

Policy seeds are a separate public initialization input. They do not derive from,
copy, or reveal either engine RNG seed. The runner selects the factory through its
logical assignment and passes only that slot-scoped policy seed. It does not pass a
suite ID, match ID, fixture ID, slot, role, team reference, or other join key through
which policy code could directly resolve the exact engine schedule.

The fixture additionally fixes the first-decision ready state, normal battle essence
generation, disabled built-in AI, and rejection of setup-affecting debug cheats in
its engine-only `execution.setup` object. The digest therefore binds those setup
rules as well as map, armies, and RNG.

The current fixture RNG semantics are `fixed_hidden_rng_exact_replay`. Results from
such a suite can test reproducibility and compare agents on fixed episodes, but they
do not demonstrate fair stochastic search. A competitive search claim still needs
independent stochastic continuations or explicit chance outcomes and separate
real-game qualification.

## Execution boundary

`BenchmarkRunner` receives runtime and policy construction as dependencies:

- validated fixture descriptors keyed by fixture ID;
- a `BenchmarkMatchFactory` with versioned component metadata, which creates one
  owned isolated battle;
- one `BenchmarkAgentAssignment` per logical slot, binding versioned component
  metadata, a required configuration SHA-256, and a `BenchmarkPolicyFactory`;
- `RunMetadata` recording the observed environment, game, bridge, and schema
  versions.

The outcome-bearing path is not replaceable with an arbitrary episode factory. It
maps logical slots to the semantic `attacker` and `defender` roles and invokes
CombatGod's `EpisodeRunner`. The session binds those roles to opaque, battle-local
`TeamRef` values; no numeric engine ID crosses this boundary. Policies therefore
receive only `AgentObservation`, `LegalActionSet`, and policy-safe target masks.
Fixture descriptors, hidden seeds, raw RPC responses, state hashes, snapshots, and
engine IDs do not cross that callback argument boundary. The runner does not modify
the bridge reward or aggregate reward into benchmark outcomes; win/draw/loss comes
from the finalized policy observation.

For every slot and match, the runner calls `BenchmarkPolicyFactory.open_policy()`
with a frozen `BenchmarkPolicyRequest`. Its closed fields are only `schema` and
`policy_seed`. The factory must return a fresh owned `BenchmarkPolicySession`
containing a `DecisionAgent`, an optional `TargetSelector`, and cleanup callback.
Reusing an agent or selector across sessions fails closed, including across repeated
`run()` calls on the same runner.

This removal closes the direct metadata join, but an in-process exact-replay suite is
still not an adversarial policy sandbox: policy code can count callbacks and can infer
legitimately visible fixture/side information from observations. Public fixed engine
seeds therefore remain diagnostic-only. A future competitive benchmark must commit a
controller-private stochastic schedule after policy configuration is frozen, isolate
untrusted policy processes, publish receipts only after their sessions close, and
never reuse a disclosed schedule.

The in-process limitation is stronger than callback counting: trusted Python can use
`inspect`, `gc`, `sys._current_frames()`, closures, or private attributes to traverse
caller frames and controller objects. `AgentCallbackError` scrubs retained callback
exceptions and propagating tracebacks, but is accidental-disclosure hardening rather
than a sandbox. Mutually untrusted benchmark policies must run behind a process/service
serialization boundary; the baseline does not impose a process or thread model.

Every valid match session must also contain a closed
`BenchmarkExecutionReceipt`. It attests the actually applied suite/match identity,
fixture ID and descriptor SHA-256, both engine seeds and exact-replay RNG semantics,
game/Unity/runtime-platform/content-profile identity, execution backend, observed
bridge component, server-only and renderer-created flags, role bindings, and applied
setup rules. The `/2` receipt represents dynamic participants only as the closed
`attacker`/`defender` mapping to opaque `TeamRef` values; serializer team IDs are
forbidden. Before opening any policy, the runner compares every receipt field to the
engine-only request, the returned session, the fixture descriptor, and
`RunMetadata`. A mismatch closes the match and fails without a policy callback.

The receipt is a structured assertion made by the match factory, not remote
attestation or qualification evidence. Its producer identity is recorded separately
as match-factory component provenance. A dishonest or defective factory can still lie
about external state; real-game qualification must independently establish that the
factory issues truthful receipts.

Each successful match or policy open transfers a concrete session to the runner. The
runner closes policy sessions in reverse creation order and closes the match last,
including when receipt validation, later policy creation, or episode execution
raises. A real match callback should destroy and unclaim the isolated server-only
battle and verify the corresponding runtime cleanup contract.

Ownership transfers to the runner only when `open_match()` returns a valid
`BenchmarkMatchSession`. If opening raises, or a factory returns an object outside
that contract, the factory still owns and must clean every partially-created
resource; the runner will not guess how to destroy an unknown object. The same rule
applies when a policy factory returns an object outside `BenchmarkPolicySession`.
A session is marked closed only after its cleanup callback succeeds, so failed
cleanup remains explicitly retryable. `BenchmarkCleanupError` identifies `match` or
`policy`, retains that still-owned session, and offers `retry_cleanup()`. If execution
and one or more cleanups fail together, a `BaseExceptionGroup` preserves the original
execution error plus every cleanup error; one failed cleanup never prevents attempts
on the remaining owned resources.

The shipped `FixtureBenchmarkMatchFactory` is the canonical runtime adapter. It
calls `battle.fixture.create`, retains the validated engine receipt only as
controller provenance, returns the isolated environment to `BenchmarkRunner`, and
destroys that exact simulation when the match session closes. It does not own or
close the shared bridge connection. If receipt conversion fails after fixture
creation, it rolls the simulation back before raising; a simultaneous rollback
failure remains reachable through `FixtureMatchOpenCleanupError.retry_cleanup()`.

Minimal construction looks like this:

```python
from soc_rl.benchmarks import BenchmarkRunner
from soc_rl.benchmark_runtime import FixtureBenchmarkMatchFactory

runner = BenchmarkRunner(
    suite,
    fixture_descriptors=fixtures,
    match_factory=FixtureBenchmarkMatchFactory(bridge_client),
    assignments=assignments,
    metadata=run_metadata,
)
report = runner.run()
```

Having this factory available is implementation plumbing, not qualification. A
match still fails closed if the installed bridge cannot create the requested
server-only fixture, and a completed report keeps both qualification flags false.

## Fail-closed results

A match produces an outcome only when its `EpisodeRecord` stops as `terminated` and
the final player-visible result is finalized. Step limits, stale limits, partial
action/target masks, missing assignments, truncation, or a terminal-but-unfinalized
state produce:

- `status: "not_completed"`;
- a closed control-flow reason;
- `outcome: null`.

If any match is not completed, the run has `complete: false` and `summary: null`.
CombatGod therefore does not turn a race, partial legality result, or timeout into a
win, loss, draw, or aggregate score. Free-form episode details are intentionally not
copied into the public report.

A complete report summarizes only observed W/D/L counts. `points_half_units` is the
integer `2 * wins + draws`; avoiding floating reduction keeps artifacts deterministic
without defining a training reward.

Every generated report records the suite digest, `RunMetadata`, the frozen run-schema
compatibility matrix, match-factory identity, each agent component/configuration
digest/policy seed, and the execution receipt for every match. Its qualification
flags are fixed to false: a receipt or completed suite is not proof of real-game
correctness or competitive search readiness. Qualification evidence can reference a
report digest from a separate evidence contract.

## Loading and validation

Use `load_benchmark_suite()` and `load_benchmark_run_report()` for JSON files. Both
reject duplicate object keys before applying their closed schemas. The matching
`validate_*` functions reject unknown fields, noncanonical ordering, fabricated
partial outcomes, and inconsistent summaries. `benchmark_suite_digest()` and
`benchmark_run_digest()` use sorted-key, compact UTF-8 JSON and SHA-256.

`soc-benchmark-run/2` has a literal compatibility matrix. Loading a stored run/2
artifact does not consult whatever action, observation, episode, or run-metadata
constants a future runtime happens to call current. A new dependency contract set
must receive a new benchmark-run compatibility entry. Overlapping schema entries in
embedded `RunMetadata` must exactly equal the benchmark matrix; contradictory
provenance fails closed.

The in-memory tests execute the standard `EpisodeRunner` against CombatGod's fake
bridge and verify policy isolation, side swaps, seed/digest binding, deterministic
reports, per-match policy isolation, receipt rejection, failure behavior, and
multi-resource cleanup. They deliberately make no claim about Songs of Conquest
runtime support.
