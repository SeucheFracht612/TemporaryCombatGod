# Battle observation schema

Controller schema: `soc-battle/1`
Nominal policy schema: `soc-agent-observation/2`

The normalized observation is intentionally **not** a dump of Songs of Conquest's internal `BattleState`. It is a project-owned semantic contract designed for RL/search agents and for long-term public compatibility.

## Visibility policy

CombatGod's tactical environment is full-information in the same sense as the normal battle UI: both armies, their visible stats, positions, initiative, battlefield geometry, commanders, current essence income, and the current spendable essence wallet are legitimate observations.

The normalized observation must not expose implementation-only or predictive information. In particular it excludes:

- the battle RNG seed/state
- built-in AI blackboards, decisions, utility scores, or target selections
- internal threat-evaluation payloads
- client/network identifiers and synchronization state
- serializer reference IDs and private object-graph metadata
- hidden future outcomes or precomputed random results

Raw serializer access remains available through `battle.observe_raw` for local interoperability/debugging. **Do not use raw observations as model input.**

## Control metadata vs policy data

The top-level `control` object exists only to make RPC actions safe:

```json
{
  "control": {
    "battle_identifier": "759v439",
    "state_hash": "...",
    "decision_token": "dec_..."
  }
}
```

These fields are not game features. Python exposes `soc_rl.policy_view(observation)`,
which validates the complete wire profile and returns a nominal
`soc-agent-observation/2` mapping. A plain dictionary is not an
`AgentObservation`. The projection removes `control`, the controller-only top-level
`completeness`/`missing` diagnostics, and the now-redundant
`result.casualties.complete` / per-team casualty `complete` flags.

`validate_observation()` still accepts correctly marked partial wire envelopes so a
controller can diagnose runtime support. `policy_view()` never projects them. It
raises `IncompleteAgentObservationError`; its `reasons` are sorted closed codes from
`terrain_layers`, `map_entity_geometry`, `troops`, `commander_semantics`, `spells`,
`troop_abilities`, and `battle_result`. The exception retains no partial envelope or
control values.

## Schema

The fragment below is an abridged field guide, not a schema-valid fixture: a real
13×9 board contains all 117 closed cell records, the catalog references and
completeness profile are required, and each populated entity uses the nested shapes
defined below. Use `soc-rl observe`/`soc-rl observe-policy` or the fake bridge when a
complete validator-ready example is needed.

```json
{
  "schema": "soc-battle/1",
  "control": {
    "battle_identifier": "...",
    "state_hash": "...",
    "decision_token": "dec_..."
  },
  "battle": {
    "active": true,
    "finalized": false,
    "quick_battle": false,
    "attacking_team_ref": "tm_...",
    "defending_team_ref": "tm_..."
  },
  "board": {
    "map_type": "Battle",
    "width": 13,
    "height": 9,
    "cells": []
  },
  "turn": {
    "round": 0,
    "turn_index": 3,
    "active_troop_ref": "tr_...",
    "active_team_ref": "tm_..."
  },
  "teams": [],
  "troops": [],
  "commanders": [],
  "spell_catalog": {
    "schema": "soc-spell-catalog/1",
    "catalog_id": "<sha256>",
    "spell_count": 0
  },
  "initiative": [],
  "map_entities": [],
  "result": {
    "terminal": false,
    "finalized": false,
    "winner_team_ref": null,
    "winner_role": null,
    "loser_team_ref": null,
    "loser_role": null,
    "draw": false,
    "outcomes": [],
    "casualties": {"complete": true, "teams": []}
  },
  "completeness": {}
}
```

### `board` and `board.cells[]`

v0.5.1 exposes the player-visible battlefield geometry as a normalized grid. `board.map_type` is the SoC map-type identifier for the current battlefield. Each coordinate exposes:

- `position: {x, y}`
- `elevation`
- `walkable_static` — SoC's terrain-only static walkability before troop occupancy or map-entity blocking
- `terrain` — manifest-local numeric IDs for `theme`, `type`, `custom_type`, `decoration`, `effect`, `water`, `standalone_decoration`, `road`, and `bridge`
- `occupant_troop_ref` — nullable troop occupancy
- `map_entity_refs` — exposed map entities whose origin, blocking footprint, or interaction footprint touches the cell
- `blocking_map_entity_refs` — exposed entities that block this cell
- `interaction_map_entity_refs` — exposed entities with a legal interaction footprint on this cell

The terrain-layer numbers are **not** declared as stable cross-version public enums. They are compact identifiers from the loaded SoC map manifest/build. Consumers that need human-readable terrain classes should resolve them through versioned environment metadata rather than hard-code numeric meanings across game versions.

`walkable_static` deliberately remains terrain-only. Obstacles, destructibles, gates, and other battle map entities are represented separately so a policy can distinguish an impassable terrain tile from a dynamically stateful blocker.

### `teams[]`

Current core fields:

- `team_ref`
- `role`: exactly `attacker` or `defender`
- `name`
- `faction_index`
- `alive`

The schema deliberately does not tell a policy whether a team is controlled by a human or by a particular built-in AI difficulty.

### `troops[]`

The core troop record contains stable tactical information where the current game build exposes it:

- identity: `troop_ref`, `team_ref`, optional `commander_ref`,
  `troop_definition`, and faction/unit/upgrade identifiers
- location: `position`, `formation_index`
- life state: `alive`, `stack_size`, health summary
- action economy: movement, attacks, retaliations used/remaining
- core stats: initiative, movement, defense, melee/ranged offense
- essence generation
- visible statuses/restrictions from the schema's positive runtime enum manifests
- whether the troop's active ability has been activated

`faction_index`, `unit_index`, and `upgrade_type` are read from SoC's immutable
troop `Reference`; the live troop state does not own those fields. `formation_index`
is the initial `SpawnpointId` from the attacker/defender placement definition, not a
guessed live-state property. It is therefore legitimately `null` for summoned troops.

The textual `troop_definition` is accepted only when the runtime object is exactly
`SongsOfConquest.Common.TroopReference` and the build exposes its declared
player-facing `ToString()` implementation. The bridge never substitutes a Unity asset
name, CLR type name, arbitrary `Name`/`Id`/`Key` member or generic
`Convert.ToString()` fallback. The static `commander_definition` string likewise
comes only from the exact `SongsOfConquest.Common.CommanderReference.Name` field;
the separate `commander_ref` is an opaque dynamic identity. A failed exact static
binding emits `null` and marks the corresponding semantics partial. These policy
display/definition strings do **not** qualify a semantic content-discovery `local-name`; unit content
uses the separately verified case-preserved `IUnitDefinition.BaseKey` and its exact
localization-key/lookup roundtrips under the content contract.

In `completeness.troops="core"`, `troop_definition`, `faction_index`, `unit_index`, and
`upgrade_type` must be present. If a compatible build cannot expose one of them, the
bridge emits `completeness.troops="partial"` plus `missing += ["troops"]`; it does not
silently certify incomplete identity metadata. Other unavailable reflection fields
remain `null`/empty collections rather than being guessed.

The Python validator treats wire scalars strictly: booleans are not accepted as
integer aliases, numeric fields must be finite, and nullable reflection fields are
validated whenever present. It also cross-checks live troop positions against board
occupancy, the active troop against its team, and nested health/action-economy/stat
shapes. A malformed or internally inconsistent observation fails closed before it can
become policy input.

### `commanders[]`

v0.5.2 extends the player-visible commander record with the information exposed by
the normal battle commander-details UI and authoritative battle state:

- identity/team/faction/level and position/alive state
- `essence_income`: the current per-generation essence contribution from the commander plus living troops, as returned by SoC's `GetTotalEssenceAmounts`; this is **not** spendable balance
- `essence_wallet`: the commander's current spendable `EssenceWallet.Amount(...)` balance for every essence type
- `skills[]` as stable skill enum id/name + current level
- `battle_stats`: effective offense, defense, spell-damage-power percent, essence
  leech, and visible commander statuses
- `spellcasting`: spells cast during the current troop activation/current battle
  round plus authoritative spellbook-order `spells[]` entries containing static
  `spell_id`, player-visible `current_tier`, and `affordable`

The skill list deliberately does not try to classify normal skills vs powers unless
the battle facade can expose the authoritative skill-definition lookup; both are
retained as player-visible `SkillReference`s rather than guessed from names. The
commander's `SpellbookQuickbar` is intentionally omitted because it is a UI ordering
preference, not tactical game state.

### `spell_catalog` and `battle.spell_catalog`

`battle.observe` intentionally does **not** retransmit full spell definitions on every
step. The policy observation contains only a compact reference:

- `schema`: `soc-spell-catalog/1`
- `catalog_id`: SHA-256 identity for the battle's current spell-definition/tier catalog
- `spell_count`: number of entries in that catalog

Commander `spellcasting.spells[]` contains `{spell_id,current_tier,affordable}`
alongside the live cast counters. Affordability is derived from the live essence
wallet and static spell cost; it does **not** imply that a legal target currently
exists. This is dynamic commander state and is never hashed into the static catalog.

Consumers fetch the full catalog once with `battle.spell_catalog`; isolated
simulations expose the same contract through `battle.sim.spell_catalog`. The catalog
response is the closed `soc-spell-catalog/1` object
`{schema,catalog_id,complete,spells}`. It contains no control data, battle identifier,
opaque instance ref, current assignment, or affordability. Each spell entry contains:

- numeric `spell_id`, stable spell enum name, localization name/description keys
- essence `cost[]` and `converted_cost`
- `tiers[]`, the full static tier metadata from the authoritative spell definition
- tier `number`, `effect_type`, `target_type`, instant-cast flag, target count,
  circle/relative-tile metadata, occupied-tile rule and chaining
- spell bacteria + duration metadata for `AddBacteria` effects
- target-bacteria metadata for `AllWithBacteriaType`
- teleport range/destination for teleport effects
- summoned battle-map-entity blueprint for summon effects

The catalog digest covers only canonical static semantics. Live tier selection,
wallet balances, affordability and cast counters remain in the per-step commander
observation. The `catalog_id` remains in the policy-facing payload so semantic hashes
still distinguish different spell rule sets without becoming an allocation oracle.

Concrete cast legality and target masks remain authoritative in `battle.action_set`,
`battle.spell_target_options`, and `battle.resolve_spell_choice`. If a future SoC build
introduces an unsupported spell effect/tier shape, the bridge reports
`completeness.spells=partial` / `missing += ["spells"]` instead of guessing.

### `troop_ability_catalog`

The observation carries the compact `/1` catalog reference and each troop carries
only its current static `ability_id`/name plus live `activated` flag. The fetched
catalog is the closed standalone object `{schema,catalog_id,complete,abilities}` and
contains definition-only targeting, cost, bacteria and summon rules. It contains no
troop ref, battle identifier, control material or current activation state. A
map-entity summon identifies its static definition as `blueprint_id`/`blueprint`;
`map_entity_ref` is reserved for a live battle instance.

### `initiative[]`

The initiative queue is ordered and contains:

- `index`
- `troop_ref`
- `round`
- `has_waited`
- `starting_position`

`index` must be contiguous and match the list order; every `troop_ref` must reference a
troop in the same observation, and every starting position must lie on the board. This
turns a silently skipped reflection entry into a contract failure instead of a partial
mask that looks complete.

### `map_entities[]`

v0.5.1 exposes normalized **player-visible battle-map geometry** rather than serializer objects. Each record contains:

- identity: `map_entity_ref`, static `blueprint_id`, optional `name_key`, normalized `category`
- origin: `position`
- lifecycle visibility: `enabled=true`, `visible=true`
- optional `owner_team_ref` for claimable battle entities
- `blocking: {mode, points}` where mode is `none`, `all`, `non_partners`, or `unknown`
- `interaction_points`
- optional `health: {current, max, lost}` for destructible/health-bearing entities

Blocking and interaction points are absolute board coordinates and are cross-checked
against the per-cell entity-ref lists by the Python validator. The entity origin is
included in `map_entity_refs` even when the actual blocking/interaction footprint is
offset from it.

The policy-facing observation uses a positive, schema-versioned manifest of reviewed
SoC map-entity categories. It suppresses the known implementation-only categories
`utility`, `ai`, `developer`, `hidden`, and `trigger`; an enabled entity must also
report `IsVisibleInGame=true` before it is exposed. An unknown category is omitted
and makes `completeness.map_entities="partial"` instead of becoming a new model
feature automatically. The same fail-closed rule applies to troop/commander status
and troop-restriction enums: only values proven to be rendered by the supported
battle-details UI are accepted by the current schema. This retains visible
obstacles, pickups, objectives, walls/gates, resources, effects, buildings, and
other battle geometry without trusting future enum additions implicitly.

If a supported game build stops exposing required terrain or map-entity geometry fields, `completeness.terrain` / `completeness.map_entities` become `partial` and the corresponding missing-semantic marker is emitted rather than inventing values.

### `result`

v0.5.0 adds an explicit player-legal battle-result payload. It is present both
while a battle is active and after it becomes terminal:

- `terminal` — the tactical position has a conclusive outcome; this is distinct
  from SoC's later battle-finalization lifecycle.
- `finalized` — mirrors the authoritative finalized state.
- `winner_team_ref` / `loser_team_ref` plus their semantic roles — nullable until a
  non-draw terminal result.
- `draw` — true only for a terminal draw.
- `outcomes[]` — attacker/defender outcome plus surviving stack/unit counts.
- `casualties` — team-level tracked starting units, surviving tracked units and
  net units lost from the original stacks.

Outcome names are normalized to `inconclusive`, `victory`, `defeat`, `draw`,
and `walkover`. The normal tactical calculation follows SoC's battle outcome
rule: a side wins when it still has living troops and its opponent does not;
both sides dead is a draw.

The validator independently aggregates living stacks and units from `troops[]` and
requires those exact totals in `result.outcomes[]` and `teams[].alive`. Except for an
explicit `walkover`, the living-stack state also determines the terminal flag, draw flag,
and attacker/defender outcome pair exactly. `battle.active=false` requires a terminal
result; the reverse is intentionally not required because a conclusive result may precede
SoC's later lifecycle deactivation/finalization.

Casualty statistics are auxiliary to the authoritative winner calculation. SoC's
battle statistics provide the original `UnitsBeforeFight` baseline once; current
tracked stack sizes come from the authoritative battle state. Isolated simulations
copy that immutable baseline from the live source, so search branches do not depend
on mutable statistics-manager counters. `units_lost` is therefore a deterministic
net loss from original tracked stacks, not a count of repeated death events after
resurrection. If a supported game build does not expose the starting-size fields,
the payload uses `casualties.complete=false` instead of reconstructing or guessing
missing historical values. The policy does not receive AI difficulty, threat
heuristics, or other statistics-manager metadata.

Casualty completeness participates in the top-level semantic completeness contract. If
the immutable starting-unit baseline cannot be read exactly, the bridge emits
`casualties.complete=false`, `completeness.battle_result="partial"`, and
`missing += ["battle_result"]`; it does not label a partial historical result complete.
These completeness flags remain on the wire/controller contract only. They are
removed after `policy_view()` has required all of them to be complete.

## Schema evolution

The wire protocol (`soc-rl/0.1`) and observation schema are versioned independently.

Before 1.0, normalized schemas may evolve as missing mechanics are added. Breaking changes must increment the schema identifier and update the Python validator/fake environment in the same commit. At 1.0 the public semantic contract becomes compatibility-sensitive.
