# Battle observation schema

Current schema: `soc-battle/0.5.1`

The normalized observation is intentionally **not** a dump of Songs of Conquest's internal `BattleState`. It is a project-owned semantic contract designed for RL/search agents and for long-term public compatibility.

## Visibility policy

CombatGod's tactical environment is full-information in the same sense as the normal battle UI: both armies, their visible stats, positions, initiative, battlefield geometry, commanders, and current essence are legitimate observations.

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
    "state_hash": "..."
  }
}
```

These fields are not game features. Python exposes `soc_rl.policy_view(observation)`, which validates the contract and removes `control` before model encoding.

## Schema

```json
{
  "schema": "soc-battle/0.5.1",
  "control": {
    "battle_identifier": "...",
    "state_hash": "..."
  },
  "battle": {
    "active": true,
    "finalized": false,
    "quick_battle": false,
    "attacking_team_id": 0,
    "defending_team_id": 8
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
    "active_troop_id": 6,
    "active_team_id": 0
  },
  "teams": [],
  "troops": [],
  "commanders": [],
  "initiative": [],
  "map_entities": [],
  "result": {
    "terminal": false,
    "finalized": false,
    "winner_team_id": null,
    "loser_team_id": null,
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
- `occupant_troop_id` — nullable troop occupancy
- `map_entity_ids` — exposed map entities whose origin, blocking footprint, or interaction footprint touches the cell
- `blocking_map_entity_ids` — exposed entities that block this cell
- `interaction_map_entity_ids` — exposed entities with a legal interaction footprint on this cell

The terrain-layer numbers are **not** declared as stable cross-version public enums. They are compact identifiers from the loaded SoC map manifest/build. Consumers that need human-readable terrain classes should resolve them through versioned environment metadata rather than hard-code numeric meanings across game versions.

`walkable_static` deliberately remains terrain-only. Obstacles, destructibles, gates, and other battle map entities are represented separately so a policy can distinguish an impassable terrain tile from a dynamically stateful blocker.

### `teams[]`

Current core fields:

- `id`
- `role`: `attacker`, `defender`, or `other`
- `name`
- `faction_index`
- `alive`

The schema deliberately does not tell a policy whether a team is controlled by a human or by a particular built-in AI difficulty.

### `troops[]`

The core troop record contains stable tactical information where the current game build exposes it:

- identity: `id`, `team_id`, `reference`, faction/unit/upgrade identifiers
- location: `position`, `formation_index`
- life state: `alive`, `stack_size`, health summary
- action economy: movement, attacks, retaliations used/remaining
- core stats: initiative, movement, defense, melee/ranged offense
- essence generation
- visible statuses/restrictions
- whether the troop's active ability has been activated

Reflection fields that are unavailable in a future compatible game build are returned as `null`/empty collections rather than silently replaced with guessed values.

### `commanders[]`

v0.4.1 exposes commander identity, team, faction, level, position/alive state, and current essence amounts. Spellbook/skill metadata remains deliberately deferred even though spell execution is bound in v0.4.2; it will be added as a semantic observation field rather than copied from serializer internals.

### `initiative[]`

The initiative queue is ordered and contains:

- `index`
- `troop_id`
- `round`
- `has_waited`
- `starting_position`

### `map_entities[]`

v0.5.1 exposes normalized **player-visible battle-map geometry** rather than serializer objects. Each record contains:

- identity: `id`, `blueprint_id`, optional `name_key`, normalized `category`
- origin: `position`
- lifecycle visibility: `enabled=true`, `visible=true`
- optional `owner_team_id` for claimable battle entities
- `blocking: {mode, points}` where mode is `none`, `all`, `non_partners`, or `unknown`
- `interaction_points`
- optional `health: {current, max, lost}` for destructible/health-bearing entities

Blocking and interaction points are absolute board coordinates and are cross-checked against the per-cell entity ID lists by the Python validator. The entity origin is included in `map_entity_ids` even when the actual blocking/interaction footprint is offset from it.

The policy-facing observation intentionally filters SoC categories that are implementation-only or not legitimate visible tactical information: `utility`, `ai`, `developer`, `hidden`, and `trigger`. An enabled entity must also report `IsVisibleInGame=true` before it is exposed. This prevents hidden scripting/AI helpers from becoming accidental policy features while retaining visible obstacles, pickups, objectives, walls/gates, resources, effects, buildings, and other battle geometry.

If a supported game build stops exposing required terrain or map-entity geometry fields, `completeness.terrain` / `completeness.map_entities` become `partial` and the corresponding missing-semantic marker is emitted rather than inventing values.

### `result`

v0.5.0 adds an explicit player-legal battle-result payload. It is present both
while a battle is active and after it becomes terminal:

- `terminal` — the tactical position has a conclusive outcome; this is distinct
  from SoC's later battle-finalization lifecycle.
- `finalized` — mirrors the authoritative finalized state.
- `winner_team_id` / `loser_team_id` — nullable until a non-draw terminal result.
- `draw` — true only for a terminal draw.
- `outcomes[]` — attacker/defender outcome plus surviving stack/unit counts.
- `casualties` — team-level tracked starting units, surviving tracked units and
  net units lost from the original stacks.

Outcome names are normalized to `inconclusive`, `victory`, `defeat`, `draw`,
and `walkover`. The normal tactical calculation follows SoC's battle outcome
rule: a side wins when it still has living troops and its opponent does not;
both sides dead is a draw.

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

## Schema evolution

The wire protocol (`soc-rl/0.1`) and observation schema are versioned independently.

Before 1.0, normalized schemas may evolve as missing mechanics are added. Breaking changes must increment the schema identifier and update the Python validator/fake environment in the same commit. At 1.0 the public semantic contract becomes compatibility-sensitive.
