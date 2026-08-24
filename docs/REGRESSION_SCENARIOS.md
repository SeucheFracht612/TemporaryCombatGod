# Battle regression scenarios

CombatGod's public environment must be verified against controlled, project-owned
Songs of Conquest test maps rather than only ad-hoc campaign/random battles. Release
evidence always uses server-only `IsolatedSimulationEnv`; attached branching is a
single-action developer diagnostic and can never satisfy this document.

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
soc-rl sim-qualify --fixture-id CombatGod_Core --require-simulation-search-ready \
  --require-action-type move \
  --require-action-type attack \
  --require-action-type wait \
  --require-action-type end_turn \
  --output qualification-core.json
```

The report must pass the current canonical profile and credit every requested family
under `run_action_types_qualified`; root availability alone is not sufficient.

### `CombatGod_Spells`

Purpose: spell targeting and spell branch determinism.

The opening player must have enough essence and spell access to expose:

- at least one ordinary targeted spell; and
- at least one multi-target spell. `ExplosiveSeeds` is the preferred current
  regression spell because it exercises factorized targeting.

Acceptance:

```bash
soc-rl sim-qualify --fixture-id CombatGod_Spells --require-simulation-search-ready \
  --require-action-type cast_spell --output qualification-spells.json
```

The qualifier uses the bridge-side bounded resolution helper only to obtain one
concrete legal target tuple for deterministic execution. This does **not** replace
the RL-facing factorized target-mask API.

The same concrete `cast_spell` action must produce an identical authoritative
successor hash on every branch.

### `CombatGod_Abilities`

Purpose: troop ability action and target semantics.

The opening current troop must have an immediately usable active troop ability.
Prefer a targeted ability so both the ability identifier and target payload are
covered.

Acceptance:

```bash
soc-rl sim-qualify --fixture-id CombatGod_Abilities --require-simulation-search-ready \
  --require-action-type use_troop_ability --output qualification-abilities.json
```

The report must have `verified=true`. An unavailable ability is **not** a pass; the
fixture must be changed until the action is actually present.

### `CombatGod_RNG`

Purpose: regression coverage for RNG restoration.

This can be the same map as `CombatGod_Core` if its attack has variable damage.
Run the attack branch test with at least 10 repeats during release qualification:

```bash
soc-rl sim-qualify --fixture-id CombatGod_RNG --require-simulation-search-ready \
  --branch-repeats 10 --require-action-type attack \
  --output qualification-rng.json
```

All successor hashes must be identical.

## Fixture runtime and ownership acceptance

For every descriptor/runtime tuple, exercise the closed `battle.fixture.probe` and
`battle.fixture.create` contracts before simulator qualification:

- exact runtime/profile and raw source map digest match;
- every commander/troop definition is authoritative and available without fallback;
- `BattlegroundsArmyValidator`, team-vs-troop faction semantics, and actual
  spawnpoints pass and roundtrip through the created state;
- AI is off, topology is frozen, renderer/client responses are absent, normal
  essence is read back, and the rendered source/RNG/dispatch queues are unchanged;
- repeated create/destroy roots are policy-equal and separately owned;
- injected failure before and after publication leaves no container, Context,
  snapshot, queue entry, or reused ID; and
- lost/malformed acknowledgements for create, fork, snapshot, clone, release, and
  destroy clean or retry only the caller-preselected owner-bound ID. Reuse must fail
  closed (no ABA), and a never-issued/foreign ID must not be mistaken for
  `already_absent`.

A main-menu probe must currently return `no_server_battle_manager_anchor`; it must
not bootstrap a client Game/Context as a side effect.

## Release-suite semantics

Validate each report offline, then aggregate the distinct canonical fixtures:

```bash
soc-rl sim-qualification-validate qualification-core.json \
  --require-canonical --require-fixture-id

soc-rl sim-qualification-suite \
  qualification-core.json qualification-spells.json \
  qualification-abilities.json qualification-rng.json \
  --output qualification-suite.json
```

The suite rejects legacy schemas, non-real/fake reports, underfilled stress profiles,
duplicate fixture/run IDs, inconsistent bridge/game/Unity/platform/schema metadata,
tampered derived claims, and missing action-family evidence. It reports
`simulation_search_ready=true` only when the union covers the complete public action
surface and every position independently passed the real canonical isolation profile.
It separately keeps `competitive_search_ready=false` until stochastic hidden-RNG
continuations or explicit chance outcomes have their own real-game qualification.

For a disposable rendered battle, a developer may still run one command such as
`soc-rl branch-test --allow-attached-branching --action-type attack`. That output is
diagnostic-only, must not sweep multiple action families, and is not accepted by the
qualification validator or release suite.

## 1.0 expectation

Before 1.0, these fixture specifications become reproducible project-owned official
editor maps plus versioned project-owned descriptors. CI/release checks consume saved,
strictly validated suite reports from every supported SoC/runtime-platform tuple; map
assets may be distributed only when the editor/export license permits it.
