# Battle action contract

Current schema: `soc-actions/0.4.2-factorized1`

`battle.action_set` is the race-safe action surface for the exact current battle
state. Simple actions are returned as concrete, immediately executable actions.
Targeted spells are **factorized**: the set contains one top-level spell choice
and target points are selected through `battle.spell_target_options`.

This is deliberate. A spell such as Explosive Seeds can select several board
positions; enumerating every complete tuple creates a combinatorial action space
and previously required more than 200,000 `CanCastSpell` calls for one state.
The factorized representation preserves the full choice without materializing
the Cartesian product.

## Envelope

```json
{
  "schema": "soc-actions/0.4.2-factorized1",
  "battle_identifier": "...",
  "state_hash": "...",
  "actor": {"troop_id": 6, "team_id": 0},
  "complete": true,
  "incomplete_reasons": [],
  "concrete_count": 25,
  "spell_action_count": 3,
  "count": 28,
  "actions": [],
  "spell_actions": []
}
```

`complete=false` means the bridge could not prove the public action surface
complete. Training code should reject such a set rather than silently learn
from a partial action mask.

## Concrete actions

### Move

```json
{"type":"move","troop_id":6,"team_id":0,"to":{"x":3,"y":4}}
```

### Attack

```json
{"type":"attack","troop_id":6,"team_id":0,"target":{"x":5,"y":4}}
```

The same action covers troop and battle-map-entity attacks because SoC resolves
and validates the target at that board position.

### Wait / end turn

```json
{"type":"wait","troop_id":6,"team_id":0}
{"type":"end_turn","troop_id":6,"team_id":0}
```

### Instant/no-target spell

```json
{
  "type":"cast_spell",
  "team_id":0,
  "spell_id":12,
  "spell":"ExampleInstantSpell",
  "targets":[]
}
```

No-target spells remain concrete because there is no target combinatorics.

### Troop ability

```json
{
  "type":"use_troop_ability",
  "troop_id":6,
  "team_id":0,
  "ability_id":21,
  "ability":"Teleport",
  "target":{"x":4,"y":3}
}
```

Abilities without an explicit target use `"target": null`.

## Factorized targeted spells

A targeted spell is represented once in `spell_actions`:

```json
{
  "type":"cast_spell_choice",
  "team_id":0,
  "spell_id":31,
  "spell":"ExplosiveSeeds",
  "targeting": {
    "mode":"factorized",
    "target_count":3,
    "target_type":"Tiles",
    "effect_type":"Summon",
    "options_rpc":"battle.spell_target_options",
    "initial_option_count":12
  }
}
```

The descriptor is a top-level policy choice, not an executable game command.

### Top-level performance rule

`battle.action_set` does **not** search for a complete multi-target spell tuple.
It only establishes the first target-stage domain and emits a
`cast_spell_choice`. Deeper target masks are queried lazily through
`battle.spell_target_options` after the spell is selected. The final concrete
cast is still accepted only after Songs of Conquest's authoritative
`CanCastSpell` validation.

This is a permanent part of the public action contract: multi-target spell
complexity scales by target stage rather than by the Cartesian product of all
possible target tuples.
Resolve it one target at a time:

```text
spell choice
   -> legal target 0
   -> legal target 1
   -> legal target 2
   -> concrete cast_spell
```

Python exposes this as `LiveBattleEnv.spell_target_options(...)`. New live code should resolve a spell with `LiveBattleEnv.try_resolve_spell_action(...)`, which returns staleness as structured data; `resolve_spell_action(...)` remains a compatibility convenience wrapper.

### Target-options response

```json
{
  "schema":"soc-spell-targets/0.4.2-factorized1",
  "state_hash":"...",
  "spell_id":31,
  "target_count":3,
  "target_index":1,
  "selected_targets":[{"x":5,"y":4}],
  "complete":false,
  "can_cast":false,
  "options_complete":true,
  "options":[{"x":6,"y":4}, {"x":7,"y":4}]
}
```

On the last target-selection stage every returned point is checked through
SoC's authoritative `CanCastSpell` validator. The completed `cast_spell` action
is checked again by `battle.step` immediately before execution.

For non-teleport spells, earlier target anchors are generated with SoC's own
`CommonSpellHandler.GetTargetsForSpell` semantics. Teleport source/destination
is handled as an ordered two-stage choice and dead-end sources are pruned.

## Stale actions

Both action sets and spell-target queries belong to one `state_hash`. Callers
should pass the hash back while resolving a spell and as a `battle.step`
precondition. If the rendered game advances first, `try_resolve_spell_action(...)` returns `stale_action=true` with a reason and current state hash. The caller discards the old choice and fetches a fresh action set; normal live races do not require exception handling or produce CLI tracebacks.

## Policy use

The recommended RL interpretation is hierarchical/parameterized:

1. choose one top-level entry from `actions + spell_actions`;
2. if it is a `cast_spell_choice`, choose each target from the returned target
   mask;
3. execute the resulting concrete action.

This avoids asking the policy to score hundreds of thousands of equivalent
multi-target tuples while preserving every player-facing decision.
