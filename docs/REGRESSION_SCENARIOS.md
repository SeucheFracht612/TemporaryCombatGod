# Battle regression scenarios

CombatGod's public environment must be verified against controlled, project-owned
Songs of Conquest test maps rather than only ad-hoc campaign/random battles.

The test maps themselves should be authored in the official editor and must not
contain redistributed game binaries or decompiled source. Until those map files are
created, this document is the fixture specification and acceptance matrix.

## Required fixtures

### `CombatGod_Core`

Purpose: baseline movement/turn/action correctness.

The opening player state must expose, without requiring setup turns:

- at least one legal `move`;
- at least one legal `attack`;
- `wait`;
- `end_turn`; and
- an attack whose damage path can consume RNG.

Acceptance:

```bash
soc-rl branch-test --allow-attached-branching --repeats 3 \
  --action-type move \
  --action-type attack \
  --action-type wait \
  --action-type end_turn
```

The report must have `deterministic=true`, `coverage_complete=true`,
`verified=true`, and `base_restored=true`.

### `CombatGod_Spells`

Purpose: spell targeting and spell branch determinism.

The opening player must have enough essence and spell access to expose:

- at least one ordinary targeted spell; and
- at least one multi-target spell. `ExplosiveSeeds` is the preferred current
  regression spell because it exercises factorized targeting.

Acceptance:

```bash
soc-rl branch-test --allow-attached-branching --repeats 3 \
  --action-type cast_spell
```

For regression/debugging, `branch-test` uses the bridge-side bounded
`battle.resolve_spell_choice` helper to obtain one concrete legal target tuple in a
single RPC. This does **not** replace the RL-facing factorized target-mask API.

The same concrete `cast_spell` action must produce an identical authoritative
successor hash on every branch.

### `CombatGod_Abilities`

Purpose: troop ability action and target semantics.

The opening current troop must have an immediately usable active troop ability.
Prefer a targeted ability so both the ability identifier and target payload are
covered.

Acceptance:

```bash
soc-rl branch-test --allow-attached-branching --repeats 3 \
  --action-type use_troop_ability
```

The report must have `verified=true`. An unavailable ability is **not** a pass; the
fixture must be changed until the action is actually present.

### `CombatGod_RNG`

Purpose: regression coverage for RNG restoration.

This can be the same map as `CombatGod_Core` if its attack has variable damage.
Run the attack branch test with at least 10 repeats during release qualification:

```bash
soc-rl branch-test --allow-attached-branching --repeats 10 \
  --action-type attack
```

All successor hashes must be identical.

## Report semantics

`branch-test` intentionally separates two concepts:

- `deterministic`: every branch that actually ran reproduced exactly and the base
  state was restored;
- `coverage_complete`: every action family requested for this invocation was
  successfully resolved and tested;
- `verified`: both of the above are true.

An action family that simply is not available in the current position is reported
separately. This prevents a missing test fixture from being mislabeled as
nondeterminism.

## 1.0 expectation

Before 1.0, these fixture specifications should become reproducible project-owned
editor maps or equivalent automated scenario descriptors, and CI/release checks
should consume saved regression reports from every supported SoC version.
