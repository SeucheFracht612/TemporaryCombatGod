# Battle observation schema

Current schema: `soc-battle/0.4.1`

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
  "schema": "soc-battle/0.4.1",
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
  "completeness": {}
}
```

### `board.cells[]`

Each board coordinate currently exposes:

- `position: {x, y}`
- `elevation`
- `walkable_static` — static terrain walkability, before dynamic troop occupancy
- `occupant_troop_id` — nullable

Map-entity details and richer terrain semantics are scheduled for v0.5.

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

## Schema evolution

The wire protocol (`soc-rl/0.1`) and observation schema are versioned independently.

Before 1.0, normalized schemas may evolve as missing mechanics are added. Breaking changes must increment the schema identifier and update the Python validator/fake environment in the same commit. At 1.0 the public semantic contract becomes compatibility-sensitive.
