# Battle action contracts

Current controller/wire schema: `soc-actions/1`

Current nominal policy-mask schema: `soc-agent-legal-actions/1`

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
  "schema": "soc-actions/1",
  "actor": {
    "troop_ref": "tr_<opaque-128-bit-payload>",
    "team_ref": "tm_<opaque-128-bit-payload>",
    "commander_ref": "cmd_<opaque-128-bit-payload>"
  },
  "complete": true,
  "incomplete_reasons": [],
  "diagnostics": {
    "spell_definitions_seen": 3,
    "spell_validation_calls": 7,
    "spell_target_candidate_checks": 12,
    "troop_ability_validation_calls": 2,
    "action_set_ms": 0.42
  },
  "concrete_count": 1,
  "spell_action_count": 0,
  "count": 1,
  "actions": [
    {
      "type":"end_turn",
      "troop_ref":"tr_<opaque-128-bit-payload>",
      "team_ref":"tm_<opaque-128-bit-payload>"
    }
  ],
  "spell_actions": []
}
```

The wire envelope, `actor`, and `diagnostics` objects are closed: every shown
field is required and additional fields require a new wire schema. The four
diagnostic counters are nonnegative integers. `action_set_ms` is a finite,
nonnegative JSON number. Diagnostics describe enumeration cost only; exception
text, reflected member names, engine object identifiers, and hidden state are
not part of this contract.

`complete=false` means the bridge could not prove the public action surface
complete. Training code should reject such a set rather than silently learn
from a partial action mask.

`incomplete_reasons` is a closed code list in this schema. The only bridge codes
are `active_actor_unavailable`, `troop_ability_metadata_unavailable`,
`troop_ability_identity_unavailable`, `troop_ability_validation_unavailable`,
`spell_commander_unavailable`, `spell_definitions_unavailable`,
`spell_identity_unavailable`, `spell_metadata_unavailable`,
`spell_target_count_invalid`, `spell_target_search_exhausted`, and
`spell_validation_unavailable`. Exception messages, reflection member names,
spell names/IDs, and other diagnostic text are forbidden. The policy facade may
add the separately versioned control code `decision_point_stale` while refreshing
an observation/action-set race.

For an active battle, every concrete action and spell choice must carry the
same `team_ref` as `actor`, and every troop-bound action must carry the same
`troop_ref`. Spell actions additionally carry the actor's `commander_ref`. A
complete troop-ability entry also always carries a non-null
`ability_id`. If reflection or future game metadata prevents the bridge from
proving any of those identities, it emits `complete=false` with a concrete
reason. At a terminal battle the actor refs are null and both action arrays are
empty; that terminal empty set is complete.

## Concrete actions

### Move

```json
{"type":"move","troop_ref":"tr_<opaque>","team_ref":"tm_<opaque>","to":{"x":3,"y":4}}
```

### Attack

```json
{"type":"attack","troop_ref":"tr_<opaque>","team_ref":"tm_<opaque>","target":{"x":5,"y":4}}
```

The same action covers troop and battle-map-entity attacks because SoC resolves
and validates the target at that board position.

### Wait / end turn

```json
{"type":"wait","troop_ref":"tr_<opaque>","team_ref":"tm_<opaque>"}
{"type":"end_turn","troop_ref":"tr_<opaque>","team_ref":"tm_<opaque>"}
```

### Instant/no-target spell

```json
{
  "type":"cast_spell",
  "team_ref":"tm_<opaque>",
  "commander_ref":"cmd_<opaque>",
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
  "troop_ref":"tr_<opaque>",
  "team_ref":"tm_<opaque>",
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
  "team_ref":"tm_<opaque>",
  "commander_ref":"cmd_<opaque>",
  "spell_id":31,
  "spell":"ExplosiveSeeds",
  "targeting": {
    "mode":"factorized",
    "target_count":3,
    "target_type":"Tiles",
    "effect_type":"Summon",
    "initial_option_count":12
  }
}
```

The descriptor is a top-level policy choice, not an executable game command.
Its fields are closed: it contains semantic targeting facts only, never an RPC
method name, bridge routing hint, debug field, or hidden engine value. Python's
environment/controller owns the staged-target transport; a policy never needs to
know how the target mask was obtained.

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
  "schema":"soc-spell-targets/1",
  "actor": {
    "troop_ref":"tr_<opaque>",
    "team_ref":"tm_<opaque>",
    "commander_ref":"cmd_<opaque>"
  },
  "spell_id":31,
  "stale":false,
  "stale_reason":null,
  "spell":"ExplosiveSeeds",
  "target_count":3,
  "target_index":1,
  "target_type":"Tiles",
  "effect_type":"Summon",
  "selected_targets":[{"x":5,"y":4}],
  "complete":false,
  "can_cast":false,
  "options_complete":true,
  "options":[{"x":6,"y":4}, {"x":7,"y":4}],
  "diagnostics": {
    "spell_validation_calls":2,
    "spell_target_candidate_checks":2,
    "search_nodes":2
  }
}
```

On the last target-selection stage every returned point is checked through
SoC's authoritative `CanCastSpell` validator. The completed `cast_spell` action
is checked again by `battle.step` immediately before execution.

For non-teleport spells, earlier target anchors are generated with SoC's own
`CommonSpellHandler.GetTargetsForSpell` semantics. Teleport source/destination
is handled as an ordered two-stage choice and dead-end sources are pruned.

## Stale actions and decision leases

An observation creates a controller-session-owned, single-use decision token. The
SDK privately binds the action set, every staged spell-target query, and the final
`battle.step` to that exact token and battle instance. Neither token nor session is
present in `AgentObservation`, `LegalActionSet`, transition records, replay input,
or a policy/value callback.

If the rendered game advances first, the bridge returns `stale_action=true` with
one closed `soc-stale-reasons/1` code: `battle_terminal` or
`decision_point_stale`. The caller discards the choice and observes again. Normal
live races do not produce tracebacks. Once execution begins the lease is consumed;
an identical lost-ack retry receives its cached terminal result, while a different
payload or owner is rejected and cannot execute a second action.

Spell requests carry the chosen opaque `team_ref` and `commander_ref`, which must
match the leased actor. There is no legacy numeric-ID or missing-owner concession
in the `/1` contracts.

## Policy use

The wire response above belongs to the controller. It carries the opaque `actor`,
counts, and bounded enumeration diagnostics so the controller can validate and
coordinate a step. Private lease authority is held alongside it by the SDK, not
inside the response and not in the object passed to a model.

At the policy boundary CombatGod validates that wire response and constructs a
nominal `LegalActionSet` with schema `soc-agent-legal-actions/1`. That policy
object contains only the closed action choices, `complete`, and closed
`incomplete_reasons`; it has no raw response, state hash, actor identity, counts,
or diagnostics. Both schemas must be versioned independently whenever their
respective public fields change.

The recommended RL interpretation is hierarchical/parameterized:

1. choose one top-level entry from `actions + spell_actions`;
2. if it is a `cast_spell_choice`, choose each target from the returned target
   mask;
3. execute the resulting concrete action.

This avoids asking the policy to score hundreds of thousands of equivalent
multi-target tuples while preserving every player-facing decision.
