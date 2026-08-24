# External fair-stochastic qualification runner

The production session API cannot be its own qualification harness. Production
`open_fair_stochastic_session()` requires exact-runtime registry evidence, while
the multi-step and tree checks needed to create that evidence require stochastic
continuations. CombatGod resolves this cycle with a separate, unpublished,
qualification-only transaction.

The Python runner is `soc_rl.stochastic_qualification_runner`. It uses only:

1. the existing read-only runtime preflight;
2. three existing handle-free, controller-reproducible probes (baseline, sibling
   permutation, and unrelated-sibling addition);
3. an existing canonical exact-simulation qualification report plus its explicit
   full-runtime binding;
4. one qualification-only raw-measurement RPC; and
5. four owner-bound qualification frame-lease RPCs used to observe real Unity
   frame progression without publishing a continuation.

It never receives a production session or continuation handle, never adopts a
continuation, never constructs `FairStochasticQualificationEvidence`, and never
modifies a registry. The bridge internally exercises the same unpublished
QualificationOnly production session, continuation, ledger, commit, rollback and
release structures that a productive implementation would use. Its output is
detailed material that an external operator may review and digest for an evidence
artifact. Even an all-green report is not authorization by itself.

## Backend capability boundary

`QualificationOnlyFairStochasticBackend` exposes exactly seven methods:

```python
qualification_runtime_preflight() -> FairStochasticRuntimePreflight
qualification_probe(actions, *, controller_seed, samples_per_action)
qualification_run(*, qualification_run_id, preflight, actions,
                  controller_seed, plan, fixture_id,
                  latent_visibility_inventory_sha256)
qualification_frame_begin(..., sampling_mode, phase, credentials)
qualification_frame_check(..., expected_check_index, previous_frame_count)
qualification_frame_finalize(...)
qualification_frame_abort(...)
```

There is no public Open, branch, continuation observe, continuation legal-actions,
release/adopt, snapshot, restore, or state-hash result on this interface. The
provided `IsolatedFairStochasticQualificationBackend` binds the operations to one
already owned isolated environment and one private root `EngineState`. A bridge
without the new RPC produces a closed `backend_unavailable` report rather than
falling back to exact hidden-RNG replay or production Open.

The in-memory fake remains a non-real-game runtime. The runner stops after its
preflight, calls neither probe nor core, sets `execution_status=ineligible_runtime`,
and fails all ten gates. It cannot produce an evidence-candidate report.

The C# route implements this qualification-only interface. It validates the exact
request, root/preflight binding, mutable seed, actions and closed plan, then executes
the raw measurement phases inside a restore-always isolated-simulation transaction.
It uses runtime RNG trace rows, policy-sanitized transition digests, complete private
EngineState checkpoints, parameter-bound reactive settling, rendered/live-state
captures and deterministic fault injection. Entry, every phase boundary, exit and
final publication recheck the runtime/root binding; every error releases private
checkpoints and keys and publishes no partial report. No `passed` bits, production
session/request/continuation handles, reusable root handles or capability promotion
are emitted. Availability is discoverable separately through
`battle_sim_fair_stochastic_qualification_run_implemented` and the four
`battle_sim_fair_stochastic_qualification_frame_*_implemented` fields. Capability
`/4` separately pins every frame request/response schema. Productive eligibility
remains false until external real-game evidence and authorization satisfy the
existing fail-closed gates.

The runtime identity accepts only the current coordinated contract tuple: PRF
`soc-fair-stochastic-prf/2`, RNG control
`combatgod-dual-rng-control-profile/2`, EngineState handle
`soc-engine-state-handle/1`, AgentObservation `soc-agent-observation/2`,
LegalActionSet `soc-agent-legal-actions/1`, sanitized transition
`soc-sanitized-transition-outcome/3`, and settling
`combatgod-isolated-reactive-settling/2`. A nonempty but stale or compatible-looking
alias is rejected before registry lookup; it cannot borrow qualification evidence
from another contract version.

## Exact-simulation evidence binding

The current exact-simulation report schema predates the complete stochastic
runtime identity. Game/Unity/bridge strings alone cannot prevent a report from
being replayed across a different content add-on, mod/Harmony topology, native
runtime, RNG manifest, settling contract, or simulation topology. Such an old
report is insufficient stochastic evidence on its own.

Every real-game invocation therefore also requires a separately versioned
`soc-fair-stochastic-exact-simulation-runtime-binding/1` emitted by the external
exact-simulation qualifier in the same bound run. It contains the canonical exact
report digest/schema, fixture/run identities, completion time, the full
`runtime_identity_sha256`, and an inspectable closed map of the RNG callsite,
bridge binary, game-file, mod/Harmony, native-runtime, content-add-on, PRF,
RNG-control, EngineState, observation, legal-action, sanitized-transition,
settling, and runtime-topology digests.

The runner compares every component with the current preflight runtime. A missing
binding or any mismatch is a hard error before probes or core execution. There is
deliberately no path that stamps the current runtime onto an arbitrary old exact
report after the fact. `SimulationQualifier.run_with_runtime_binding()` captures a
full-byte preflight immediately before the exact qualifier, destroys that temporary
simulation, runs the normal qualification with its existing clean-registry checks,
then captures a second full-byte preflight. It emits a binding only when both full
runtime identities and binding epochs are identical and the report has a stable
fixture/run identity. `build_exact_simulation_runtime_binding()` applies the same
closed validation to already captured entry/exit preflights. Fake/ineligible
boundaries and one-sided or changed-runtime captures can never promote.

`validate_exact_simulation_runtime_binding_document()` checks the closed shape,
same-report digest/run/fixture links, every component digest and timestamp offline.
Only equality to the freshly observed runtime identity is deferred until preflight;
the CLI therefore rejects malformed binding files before allocating a temporary
simulation.

The CLI release-evidence form is:

```bash
soc-rl sim-qualify \
  --fixture-id YOUR_FIXTURE_ID \
  --output exact-qualification.json \
  --runtime-binding-output exact-runtime-binding.json
```

The binding option requires both `--fixture-id` and `--output`; the two artifacts
are produced from the same invocation.

## Qualification-run request `/2`

The private RPC name is:

```text
battle.sim.fair_stochastic_qualification_run
```

Its closed request schema is
`soc-fair-stochastic-qualification-run-request/2` with exactly:

- `qualification_run_id`: caller-owned
  `socrl-fair-qualification-<128-bit-lowercase-hex>`;
- `simulation_id` and private `root_state_id`;
- the deterministic `fixture_id` shared with the exact-simulation report;
- `latent_visibility_inventory_sha256`, binding the closed audit of every
  outcome-relevant latent value for that fixture/runtime scope;
- `preflight`: the closed `/1` reference containing `preflight_id`,
  `root_state_binding_sha256`, `runtime_identity_sha256`,
  `runtime_binding_epoch`, and `recheck_policy=every_session_rpc`;
- `mechanism=independent_continuation_samples`;
- a mutable 32-byte `controller_seed` JSON array, sent only on the private,
  redacting transport and scrubbed in `finally` on both sides;
- a unique list of closed semantic actions; and
- the exact `soc-fair-stochastic-qualification-plan/1` plan.

The plan contains both sampling modes, one-step probe sample count, multi-step
depth/repeats, tree depth/branching/node count, lifecycle cycles, frame checks,
settle limit, preregistered categorical distribution specs, and the closed fault
injection set. The evidence-quality floors are eight continuation steps, three
trajectory repeats, tree depth three, branching two, fifteen nodes, one hundred
lifecycle cycles, five frame checks, every required fault injection, and at least
one preregistered distribution for each sampling mode. Smaller plans remain useful
diagnostics but can never become evidence candidates.

The closed plan is also subject to the identical C#/Python
`soc-fair-stochastic-qualification-work-budget/1` cross-field validator. This is a
pre-execution safety boundary for the synchronous game-thread RPC, not a learning or
model assumption. Let `A` be submitted actions, `S` one-step samples, `D` trajectory
depth, `R` trajectory repeats, `N` tree nodes, `C` lifecycle cycles, `Q` stability
checks, `L` settle-pass limit, `K` requested faults, `U` the sum of distribution
minimum samples, and `delta=1` when lost-ack retry is requested (otherwise zero).
The conservative counters are:

```text
sample executions = 2A + 8 + 6(A-1)S + 2RD + 2 + U + 4RD + 2
                    + 2C(N+2) + 2 + 2(K+delta) + 2(A+1) + 4
settle passes      = sample executions * L
stability captures = 4RD + 4Q
measurement rows  = 8192 + 4 + 2(A-1)S + R + 3 + specs + 2RD
                    + 4 + 2 + 2 + 2K + 8 + 2
```

The 8,192-row term reserves both bounded 4,096-row runtime RNG traces. Plans fail
closed above 50,000 sample executions, 5,000,000 possible settle passes, 50,000
stability captures, or 100,000 measurement rows. The estimate deliberately assumes
that every allowed tree node expands; terminal battles may do less work but never
receive extra budget. Python rejects an over-budget action/plan artifact before
preflight/backend work, and the bridge independently recomputes the same counters
before any qualification sample executes.

The final four sample executions and two measurement rows are the two
independently re-keyed identity roots exercised once per sampling mode. They prove
that policy-visible observation, legal-action and transition semantics remain
equal even though the raw opaque reference bundles differ.

Each distribution spec is bound to one submitted action by
`action_sha256`. Its only `/1` outcome projection is
`canonical_sanitized_transition_sha256`: the canonical digest of the complete
policy-visible `SanitizedTransitionOutcome`, never an EngineState, source RNG value
or bridge diagnostic. Parallel `bin_labels`,
`sanitized_transition_sha256_bins` and `expected_probability_ppm` vectors map each
known transition digest to its preregistered probability. The final label is exactly
`unmatched` and its digest is JSON `null`; every transition not listed explicitly is
counted there. This makes classification total and auditable instead of relying on
bridge-specific names such as “low damage”.

`canonical_qualification_action_sha256()` and
`canonical_sanitized_transition_sha256()` construct the two digests from validated
public values. A plan referencing an action absent from the same request fails
before any trial executes.

The file form wraps those values in the closed
`soc-fair-stochastic-qualification-input/2` artifact with exactly `schema`,
`fixture_id`, `latent_visibility_inventory_sha256`, `actions`, and `plan`.
`FairStochasticQualificationInput.to_wire()` creates it;
`load_fair_stochastic_qualification_input()` rejects duplicate keys, unbound action
digests, noncanonical plans and oversized input before opening a bridge connection.

The same closed validation is available from the command line without a running
bridge:

```bash
soc-rl fair-stochastic-qualification-input-validate fair-input.json
```

Its summary reports the schema, fixture ID, latent-visibility inventory digest,
action/spec counts, per-mode spec counts, and whether the evidence-quality minima
are met. A valid diagnostic input may report the latter as false; duplicate keys
and unbound specifications are validation errors.

The bridge must recompute and compare the full runtime identity, binding epoch and
root-state binding at entry. The root handle is an input only; it is absent from the
response.

## Raw core report `/4`

The response schema is
`soc-fair-stochastic-qualification-core-report/4`. Core-report `/1` through `/3`
are rejected explicitly. Its exact top level is:

- the request's run and simulation identities, mechanism, closed preflight, exact
  plan and exact public action list;
- the echoed `fixture_id` and `latent_visibility_inventory_sha256`;
- `qualification_only=true`;
- `competitive_usable=false`;
- `production_handles_published=false`;
- `phase_bindings`; and
- `measurements`.

It contains no `passed` field, capability claim, production descriptor, session
handle, request capability, continuation handle, reusable checkpoint, hidden root
handle, or authorizing evidence.

`phase_bindings` is canonically ordered as `entry`, the ten gate names, then
`exit`. Every row carries the independently recomputed `runtime_identity_sha256`
and `runtime_binding_epoch`. Python rejects any entry/phase/exit change before gate
evaluation. The bridge should perform the recheck between phases, not fill the rows
from one cached value.

`measurements` contains these closed raw series. Rows that exercise stochastic
behavior carry `sampling_mode`; both modes must be covered.

| Field | Required raw measurement |
| --- | --- |
| `rng_executed_channel_totals` | Per-mode counts of distinct actually reached trace rows for Unity RNG, `InstanceRandomSeed`, `System.Random`, and ambient helpers; this is not the unrelated global UI/adventure manifest inventory. |
| `rng_callsites` | Per-mode callsite ID/channel, executions, sandboxed executions, actual source-stream executions, manifest digest. |
| `hidden_source_pairs` | Per-mode pairs of distinct privileged source-state digests and equal controller-coordinate public sample digests. |
| `sibling_streams` | Per-mode action/sample digest triples for baseline, permuted, and augmented sibling sets. |
| `reproducibility` | Controller-mode paired public-tree and complete-tree digests at the requested depth. |
| `mode_contract_trials` | Actual accepted/rejected sealed-mode seed attempts, publication count and secret-field count. |
| `distributions` | Bound action digest, fixed public-transition projection, exact known-digest plus final `unmatched` bins, preregistration digest and raw observed counts; Python computes total variation. |
| `continuations` | Per-mode/per-depth paired serialized, Unity RNG, instance RNG, bacteria/modifier, and public digests plus stable settle hashes. |
| `synchronous_quiescence_diagnostics` | Per-mode idle/post-action same-RPC diagnostic captures, reactive queue depths, non-simulation tick count, shared dispatch count, settle passes/limit. These rows are never interpreted as across-frame proof. |
| `lifecycle` | Per-mode achieved cycles/nodes/depth/branching, malformed rollback and lost-ack attempt/success counts, generic before/after resource counters, and actual QualificationOnly production lifecycle metrics before/after. |
| `live_safety` | Per-mode before/after complete live state, Unity RNG and rendered-state digests plus shared dispatch count. |
| `atomicity` | Per-mode/per-fault before/after state and resource counters, measured production publication/orphan counts, and actual QualificationOnly lifecycle metrics before/after. |
| `policy_artifacts` | Actual per-mode sanitized observation, legal-action, transition, and public-branch payloads with canonical digests. |
| `semantic_identity_pairs` | Per-mode outcomes from two independently re-keyed fixture roots: distinct raw opaque-reference bundles plus equal role/encounter-normalized observation, legal-action and actually executed transition digests. |

Resource counter objects are exact and cover server battles, snapshots,
continuations, subscribers, normal/late tickables, dispatch queue entries, registry
entries, opaque-identity active/retired/issued bindings and estimated owned bytes,
checkpoint bytes, and inflight operations. The required fault set covers
action execution, settling, serialization, sanitization, response publication,
malformed-response rollback, and lost-ack retry.

Production lifecycle metric objects are also exact. They cover active sessions,
continuations, request-ledger entries/bytes, checkpoint bytes and inflight work;
session/request/continuation tombstone counts, fixed capacities, insertions,
evictions, idempotent absent-resource hits and authority-mismatch rejects; and
lifecycle high-water/cumulative counters. Successful gates require all active
resources to return to zero, counters to remain monotonic, capacities to remain
fixed and bounded, no authority mismatch, actual branch/sample activity, and
actual idempotent session release/replay activity. Tombstone growth is therefore
not hidden behind a misleading whole-object equality check.

Python derives every gate from comparisons and counts. Capability bits and bridge
`passed` assertions are neither present nor consulted. The existing exact-simulation
report and its separate binding are strictly revalidated against the full runtime
identity and every component digest. RNG coverage also requires the probe and core
manifests to match that preflight identity.

## Across-frame qualification lease `/1`

The isolation gate additionally requires four successfully finalized leases:
`idle` and `post_action` for both `controller_reproducible` and
`sealed_competitive`. The controller operations are:

```text
battle.sim.fair_stochastic_qualification_frame_begin
battle.sim.fair_stochastic_qualification_frame_check
battle.sim.fair_stochastic_qualification_frame_finalize
battle.sim.fair_stochastic_qualification_frame_abort
```

Their closed request and response schemas are the matching
`soc-fair-stochastic-frame-qualification-lease-{begin,check,finalize,abort}/1`
contracts, with `-request` before `/1` for requests. Begin uses a caller-owned
128-bit lease ID and a separate 256-bit cleanup capability. Both remain
controller-private and are absent from the final report, logs, exceptions and
object representations. Terminal cache entries retain only hashed ownership and
bounded closed results.

Exactly one lease may be active for a simulation. The dispatcher rejects every
other RPC for that simulation while it is held, including ordinary observe, step,
snapshot/restore and productive fair-session calls; another simulation remains
available. The internal QualificationOnly lifecycle uses a private scoped path,
not a request field or publicly constructible bypass token. Begin publishes
recoverable cleanup authority before its first mutation. Destroy atomically aborts
an active lease and refuses to release the simulation unless cleanup completes.

An `idle` Begin holds the complete unchanged root before executing any action. A
`post_action` Begin exercises the real production branch path and holds exactly one
nonterminal child continuation; a corpus with only terminal successors returns
`no_nonterminal_continuation`, cleans up completely and fails the matrix. Check is
capture-only: it never pumps a simulation tick, action, timer or queue. A check
counts only when Unity's nonnegative frame counter strictly increases. Same-frame
polls return `pending_frame_advance`; unavailable, regressing or wrapped counters
fail closed. Every accepted check requires the complete EngineState, reactive and
shared queues, runtime binding, live state and topology to remain unchanged.

Finalize is allowed only after at least the plan's five distinct-frame checks. For
`idle`, only Finalize may begin the production lifecycle exercise, after the last
accepted idle proof. Finalize then exercises continuation observe/legal-actions,
release, commit, rollback and session release, restores the exact root and proves
all active lifecycle resources are zero. Abort is owner-bound and idempotent.
Malformed or lost acknowledgements are retried with the same private authority;
cleanup failure keeps that authority live for another Abort rather than creating a
contradictory terminal tombstone.

This measurement requires the surrounding live battle to be paused or otherwise
stable for the lease interval. Natural live progress is not ignored: any live,
runtime or topology change makes the proof fail. Such an expected live race does
not strand the simulation: Abort/Destroy restore the private caller root and
release production resources while comparing a fresh live before/after checkpoint
for the cleanup attempt. They neither require the historical Begin live state nor
rewind the rendered battle. The bridge does not create a false isolation success
by advancing or freezing the rendered battle itself.

## Runner report and promotion boundary

The final closed report schema is
`soc-fair-stochastic-qualification-run-report/4`; saved `/1` through `/3` reports
are rejected. It binds the validated `fixture_id`, latent-visibility inventory
digest, runtime, preflight reference, plan, exact public action list, submitted and
actually achieved action-family sets, exact-simulation report and full-runtime
binding, all three probes, raw core report, a sanitized
`frame_qualification` matrix of exactly four phase/mode rows, and derived per-gate
reason codes/counts. Frame rows contain no EngineState hash, continuation ID,
lease ID, cleanup capability, controller seed or production handle. Validation
derives its canonical report digest in memory. Loading a
saved report revalidates every embedded contract and independently re-derives all
ten gates; editing a top-level `passed` value is rejected.

The fixed scope says:

```text
non_authorizing=true
bridge_capability_claims_authoritative=false
production_handles_published=false
installs_evidence=false
installs_registry=false
```

`evidence_candidate_eligible=true` means only that the external report passed all
ten gates on a bound, non-fixture real-game identity with a canonical exact-sim
report and evidence-quality plan. An operator must still review the retained raw
report, place its canonical SHA-256 in a separate external check, construct the
closed evidence artifact, and install a digest-pinned registry entry. A failed or
partial report has no promotion helper and cannot be loaded by the registry.

Offline validation is available as:

```bash
soc-rl fair-stochastic-qualification-validate report.json
soc-rl fair-stochastic-qualification-validate report.json \
  --require-evidence-candidate
```

The second form exits nonzero unless every gate passed, but still creates or
installs nothing.

To collect real-game evidence, execute the unpublished runner against an open battle
with:

```bash
soc-rl fair-stochastic-qualification-run \
  --input fair-input.json \
  --exact-report exact-qualification.json \
  --exact-runtime-binding exact-runtime-binding.json \
  --output fair-qualification.json
```

The command creates one temporary isolated server battle and one private root
EngineState, releases both on every exit, and writes a non-authorizing report even
when the backend returns `backend_unavailable`. Its process exit is nonzero until
the report is an evidence candidate. By default the private
controller-reproducible seed comes from fresh OS entropy and is never written to the
report. `--controller-seed-file` accepts exactly 32 raw bytes for an explicitly
replayable operator run and overwrites the in-process mutable copy during cleanup.
