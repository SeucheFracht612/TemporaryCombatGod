# Fair stochastic qualification evidence and registry

The fair-stochastic `/1` controller accepts production sessions only through an
external exact-runtime authority. A bridge descriptor, capability bit, successful
probe, or in-memory fake cannot authorize the bridge that produced it. The
file-backed authority lives in `soc_rl.stochastic_qualification` and implements the
`FairStochasticQualificationRegistry` protocol used by the controller.

CombatGod does not ship an evidence artifact or a populated registry. Consequently,
the current runtime remains unqualified and all production stochastic capabilities
stay fail-closed until a real-game qualification run has produced and an operator
has installed exact-build evidence.

The external, non-authorizing Python runner and its qualification-only bridge RPC
contract are specified in
[`STOCHASTIC_QUALIFICATION_RUNNER.md`](STOCHASTIC_QUALIFICATION_RUNNER.md). That
runner closes the production-Open/evidence chicken-and-egg problem without creating
production continuation handles. Its all-green report is reviewable external-check
material, not an evidence artifact or registry authorization. Evidence `/2` accepts
only reports from runner `soc-rl.fair-stochastic-qualification-runner:4` with schema
`soc-fair-stochastic-qualification-run-report/4`; runner `/3`, arbitrary harness
identifiers, and legacy report schemas cannot be promoted.

Because the current exact-simulation report does not contain the complete
content/mod/native/topology fingerprint, it is not reusable here by itself. The
runner additionally requires the versioned full-runtime binding described in that
document; legacy exact reports without it fail before stochastic probes execute.

## Trust boundary

Qualification has three separate inputs:

1. the session descriptor's closed `FairStochasticRuntimeIdentity`;
2. an operator-controlled evidence artifact produced by an external qualification
   harness; and
3. an operator-controlled registry manifest that names the evidence artifact and
   its canonical SHA-256 digest.

The evidence file is authority because it is supplied through the external
controller boundary, not because the bridge says it passed. The `/2` schema fixes
`scope.authority=external_qualification_harness` and
`scope.bridge_capability_claims_authoritative=false`. A file that changes either
value is rejected. The file digest detects accidental or malicious mutation after
the registry was assembled; it is not a digital signature and does not establish
who created the file. Distribution of a trusted registry therefore remains an
operator/release-process responsibility.

## Evidence artifact

The closed schema is `soc-fair-stochastic-qualification-evidence/2`. Evidence `/1`
and any other schema version fail closed. Its top-level
fields are exactly:

- `schema`, `profile`, `qualification_run_id`, and the fixed
  `mechanism=independent_continuation_samples`;
- the complete closed `runtime` plus `runtime_identity_sha256`;
- fixed external `scope` fields;
- explicit `mode_authorizations` for both `controller_reproducible` and
  `sealed_competitive`;
- the closed `qualification_corpus`;
- `external_checks`; and
- `gates`.

`runtime_identity_sha256` is SHA-256 over canonical JSON for the complete runtime
object. That object includes game version, Unity version, runtime platform, content
profile, bridge name/version, adapter, simulation backend, real-game/binding flags,
and the build-bound RNG callsite-manifest digest. A change to any field creates a
different runtime identity and cannot reuse the evidence.

An artifact is accepted only for a game-bound, non-fixture, real-game runtime.
Known fake, scripted, unbound, attached/diagnostic, stub, and in-memory identities
fail closed even if their boolean fields claim otherwise.

### Qualification corpus

`qualification_corpus` is a closed external-authority record with exactly these
fields:

- `fixture_ids`: at least two unique identifiers in lexical order;
- `report_sha256s`: at least two unique lowercase SHA-256 run-report digests in
  lexical order;
- `submitted_action_families` and `achieved_action_families`: both must equal the
  complete unique lexical inventory `attack`, `cast_spell`, `end_turn`, `move`,
  `use_troop_ability`, `wait`;
- `latent_visibility_inventory_sha256`: the digest of the single latent-visibility
  inventory externally audited across every run report in this corpus;
- `latent_visibility_sufficiency_verified=true`;
- `semantic_identity_invariance_verified=true`; and
- `opaque_identity_lifecycle_verified=true`.

The first two lists prevent a one-fixture or one-report smoke test from being
promoted. Requiring every public action family in both lists distinguishes merely
pre-registering an action from actually obtaining an accepted real-game branch for
it. Missing, duplicate, unsorted, partial, or future action inventories are rejected.

The four final fields are operator/external-authority attestations, not bridge
self-claims. Before signing off on the artifact, the authority must verify that all
referenced runner `/4` reports bind the same declared latent-visibility inventory,
that the inventory is sufficient for the qualified scope, that policy-visible
semantics are invariant to opaque identity allocation, and that opaque identity
ownership/release/retirement remains correct throughout the measured lifecycle.
Every boolean must be literal JSON `true`; omission or `false` prevents
authorization. The evidence file retains report digests rather than embedding the
reports, so reviewing report contents and their common inventory digest is part of
the external promotion process.

### External checks

Each external check has exactly:

- a unique, sorted `check_id` and one closed `gate` name;
- one or both canonically ordered sampling modes to which the check applies;
- fixed `runner_id=soc-rl.fair-stochastic-qualification-runner:4`;
- fixed `report_schema=soc-fair-stochastic-qualification-run-report/4`;
- a nonempty, unique, sorted `report_sha256s` list that is a subset of the corpus
  report digests;
- the exact `runtime_identity_sha256`;
- `passed=true`; and
- a canonical UTC completion timestamp.

Every check must be referenced by exactly one gate, and every gate needs at least
one referenced check. The union of all check report lists must equal the complete
corpus report list, so an unreferenced digest cannot pad the two-report minimum or
escape the fixed runner/report-schema binding. An authorized mode needs a passed
external check applicable to that mode at every gate. This is what keeps
controller-reproducible and sealed competitive authorization distinct: evidence
may authorize either mode or both, but qualification of one never promotes the
other.

The gate object contains exactly `passed=true` and a nonempty, sorted
`external_check_ids` list. The ten required keys match
[`STOCHASTIC_SEARCH.md`](STOCHASTIC_SEARCH.md):

1. `rng_coverage`
2. `sibling_fairness`
3. `reproducibility`
4. `distribution_checks`
5. `complete_state_continuation`
6. `isolation_and_settling`
7. `tree_lifecycle_stress`
8. `live_safety`
9. `atomicity`
10. `policy_leakage`

Unknown/missing fields, a missing gate, failed or unreferenced checks, duplicate
identities, incomplete per-mode coverage, mismatched runtime digests, and schema
drift are all hard errors. Failed qualification runs may retain their detailed raw
reports, but they cannot be encoded as an authorizing `/2` evidence artifact.

## Canonical evidence digest

`artifact_sha256` is derived in memory; it is deliberately not a self-referential
field inside the evidence JSON. The canonical representation is UTF-8 JSON with
object keys sorted, no insignificant whitespace, non-ASCII text preserved, and
non-finite numbers forbidden. The digest therefore does not depend on source-file
indentation or object-key order.

Use
`canonical_fair_stochastic_qualification_evidence_sha256(document)` to validate an
already decoded document and compute the digest, or
`load_fair_stochastic_qualification_evidence(path, expected_sha256=...)` to perform
strict file loading and digest verification together.

## Registry manifest

The closed manifest schema is `soc-fair-stochastic-qualification-registry/2`.
Registry `/1` and any other schema version fail closed:

```json
{
  "schema": "soc-fair-stochastic-qualification-registry/2",
  "profile": "soc-fair-stochastic-real-game-qualification/2",
  "entries": [
    {
      "evidence_path": "evidence/example-build.json",
      "evidence_sha256": "<64 lowercase hex characters>"
    }
  ]
}
```

This is a format example, not installed qualification evidence. Entries must be
sorted by path and unique. Evidence paths use POSIX separators, are relative to the
manifest directory, end in `.json`, and cannot contain `.`, `..`, absolute paths,
backslashes, or symlink traversal. Both manifests and evidence must be bounded,
regular, non-symlink files. JSON decoding rejects duplicate object keys and
`NaN`/`Infinity` before schema validation.

`load_fair_stochastic_qualification_registry(path)` eagerly loads and validates all
evidence, verifies every declared canonical digest, rejects duplicate or conflicting
entries for the same exact runtime, and returns an immutable registry. There is no
last-writer-wins or path-order conflict policy.

After a read-only bridge preflight, the registry lookup receives only the typed
exact runtime and requested sampling mode. The registry—not the bridge descriptor
or caller—selects the evidence artifact and its digest. It returns authorization
only when all of these values agree:

- the requested `FairStochasticRuntimeIdentity` equals the evidence runtime exactly;
- the requested mode is explicitly authorized and has evidence at all ten gates;
- the runtime is real-game, game-bound, non-fixture, and non-diagnostic; and
- the corpus satisfies its multi-fixture, multi-report, action-family, and external
  authority requirements; and
- every external check passed, uses only corpus runner `/4` report digests, and
  binds the same runtime digest.

Any mismatch returns no authorization. An invalid mode is rejected as caller
error. The typed authorization contains the registry-selected canonical evidence
digest. Open carries only a closed reference; the bridge must recompute the same
runtime and independently verify that reference against an operator-controlled
allowlist before echoing `external_authorization_bound=true`. Raw wire never creates
the `real_game_qualified` claim.

## Installation workflow

After the real C# backend and qualification harness exist, the release workflow is:

1. run runner `/4` against at least two real-game fixtures under one exact
   game/Unity/bridge/adapter/backend/manifest identity;
2. submit and achieve accepted branches for all six public action families, and run
   all ten gates for every mode that will be authorized;
3. retain at least two detailed `/4` run reports, verify their exact-runtime and
   common latent-inventory bindings, and audit the three required sufficiency and
   opaque-identity claims;
4. put the sorted fixture IDs, sorted report digests, complete action inventories,
   and literal authority attestations into an evidence `/2` artifact;
5. validate the artifact and compute its canonical digest offline;
6. add a relative, digest-pinned entry to an operator-owned registry `/2` manifest;
7. load that registry and inject it into the privileged engine controller; and
8. enable only the sampling mode(s) explicitly covered by that exact artifact.

Changing the game build, bridge, adapter, backend, content profile, Unity runtime,
RNG callsite manifest, audited latent-visibility inventory, or runner/report version
requires new evidence. Contract/fake tests are useful for validating this boundary
but can never create real-game authorization.
