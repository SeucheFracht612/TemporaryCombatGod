# Battle fixture contract

CombatGod 1.0 treats scenario construction as an **engine lifecycle** concern. It
is not part of `AgentObservation`, `LegalActionSet`, an agent implementation, or a
reward definition.

The public descriptor schema is `soc-battle-fixture/1`. It identifies one exact
two-sided battle root without choosing who or what controls either side:

```json
{
  "schema": "soc-battle-fixture/1",
  "fixture_id": "CombatGod_Core",
  "runtime": {
    "game_version": "1.10.4",
    "unity_version": "2022.3.67f2",
    "content_profile": "Releasable"
  },
  "map": {
    "source": "local_editor",
    "level_type": "Battle",
    "relative_path": "regressions/CombatGod_Core.bytes",
    "content_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  },
  "execution": {
    "backend": "isolated_server_only",
    "rng_semantics": "fixed_hidden_rng_exact_replay",
    "battle_rng_seed": 17,
    "unity_rng_seed": 29,
    "battle_location": {"x": 4, "y": 8},
    "mode": {
      "game_mode": "Battle",
      "battle_mode": "Battle_vs_Hotseat",
      "quick_battle": false,
      "replay": false,
      "campaign": false
    },
    "setup": {
      "ready_state": "first_decision",
      "initial_essence": "normal_battle_generation",
      "built_in_ai": "disabled",
      "debug_cheats": "forbidden"
    }
  },
  "teams": [
    {
      "side": "attacker",
      "name": "CombatGod Attacker",
      "faction_index": 1,
      "commander": {"name": "Cecilia"},
      "troops": [
        {
          "faction_index": 1,
          "unit_index": 0,
          "size": 20,
          "upgrade_type": "vanilla",
          "spawnpoint_id": 0
        }
      ]
    },
    {
      "side": "defender",
      "name": "CombatGod Defender",
      "faction_index": 2,
      "commander": {"name": "Roderick"},
      "troops": [
        {
          "faction_index": 2,
          "unit_index": 0,
          "size": 15,
          "upgrade_type": "vanilla",
          "spawnpoint_id": 0
        }
      ]
    }
  ]
}
```

The names above illustrate the shape only. A descriptor is not runtime evidence
until the installed game has resolved every reference and verified the map digest.

## Contract boundaries

- `local_editor` means a battle map saved by Songs of Conquest's official editor.
  Schema 1 permits only `LevelType.Battle` for this source because the real
  `CommonLevelLoader` looks for local battle maps below that exact directory.
  `relative_path` is the exact canonical path below `Levels/Battle` returned by
  `ILocalLevelSerializer.List`, including the lowercase `.bytes` extension. Nested
  editor directories are supported; absolute paths, backslashes, empty/dot segments,
  Unicode non-NFC spellings, and paths not present in SoC's own listing fail closed.
- `internal` identifies a map shipped in SoC resources and allows the battle
  `LevelType` names exposed by the inspected runtime. CombatGod does not copy that
  resource into its repository. Its `relative_path` is the exact
  `InternalLevelDefinition.Path`, not a filesystem path.
- `content_sha256` prevents a changed map from silently retaining the same fixture
  identity. The runtime probe hashes the source-specific raw payload before SoC's
  compatibility conversion: the resolved editor `.bytes` file for `local_editor`,
  or the exact resolved `TextAsset.bytes` for `internal`. Probe/create receipts
  return that hash with
  `digest_domain="raw_source_payload_before_compatibility"`; reports must not mix
  these domains. The bridge first resolves the exact source-relative identity through
  SoC's own manifest/listing, then captures the source payload exactly once through the
  source serializer's own authority (`IDataLoader` for internal maps, the resolved
  local-editor file for editor maps), then mirrors SoC's decompression, JSON parsing,
  metadata path, and compatibility conversion directly from that in-memory byte
  array. The runtime map and reported digest therefore cannot be split by a path
  reopen/ABA race; errors never disclose filesystem/resource paths.
- `runtime.content_profile` binds the SoC content-availability profile used to
  resolve internal maps, commanders, and units. A probe must reject a different
  active profile instead of resolving a fallback from ambient debug settings.
- Teams contain their exact player-visible `name`, semantic runtime references,
  and explicit spawnpoint indices. The runtime must pass that name through the
  server-only team setup without substituting a nickname, account name, localized
  label, or generated fallback. Because `AgentObservation.teams[*].name` is
  policy-visible, the team name is part of the descriptor digest and therefore of
  the reproducible fixture root. A
  commander's `name` is the technical `CommanderReference.Name` lookup key, not a
  localized display name. Troops within one army must share one faction, as required
  by SoC's `BattlegroundsArmyValidator`; that troop faction may legitimately differ
  from the commander's team faction, so CombatGod does not impose equality. Probe
  and execution receipts expose `faction_index` and `troop_faction_indices`
  separately, and creation reads every troop reference back from the destination.
  Teams
  contain no controller, policy, neural-network, reward, or built-in-AI choice. SoC
  must resolve commander/troop references, content ownership, army-cost limits, and
  spawnpoints against the loaded map before creation.
- `battle_rng_seed` and `unity_rng_seed` are hidden EngineState initialization
  directives. They must never appear in `AgentObservation`, `LegalActionSet`, agent
  transitions, evaluation trajectories, or model input.
- `mode` explicitly binds SoC's battle metadata. Schema 1 creates a non-quick,
  non-replay, non-campaign `GameMode.Battle`; `battle_mode` remains a descriptor
  choice among SoC's battle-only enum values and does not select a controller.
- `setup` makes the otherwise ambient battle-start choices reproducible. The bridge
  must run SoC's normal commander/current-troop essence generation without applying
  a debug wallet fill, disable SoC's built-in battle AI for both teams, and settle at
  the first externally actionable decision. Setup-affecting debug cheats are
  forbidden: the runtime probe must reject them rather than silently baking boosted
  movement, initiative, damage, or essence into the root. These are engine
  initialization facts, not a choice of controller, policy, model, or reward
  function.
- `fixed_hidden_rng_exact_replay` is suitable for regression and deterministic
  replay only. It does not make a fixture competitive-search-ready. Sampling
  independent RNG continuations or representing chance outcomes remains a
  separately implemented and qualified capability.
- `isolated_server_only` is mandatory. Loading this descriptor may not replace,
  rewind, or reuse the rendered live battlefield.

Python callers can validate and identify descriptors without a running game:

```python
from soc_rl.fixtures import fixture_descriptor_digest, load_fixture_descriptor

fixture = load_fixture_descriptor("test_scenarios/core.fixture.json")
fixture_digest = fixture_descriptor_digest(fixture)
```

Structural validation is intentionally not SoC validation. It cannot prove that a
map exists, a commander belongs to a faction, a troop index is available in the
current build, a map has enough spawnpoints, or an add-on is owned.

## Runtime implementation status

The bridge now implements two closed engine-controller RPCs:

- `battle.fixture.probe` returns `soc-battle-fixture-probe/1` without creating a
  battle. It binds the descriptor ID/digest, exact runtime/profile, backend, raw map
  digest/domain, definition/army/spawnpoint/debug/capacity checks, and structured
  reasons from the public allowlist.
- `battle.fixture.create` returns either a closed failure or a
  `soc-battle-fixture-execution/1` receipt plus an owned isolated simulation. It
  binds the exact descriptor, runtime/backend, applied map, seed semantics, setup,
  engine-private team-ID readback, names/factions/commander definitions, troop
  factions/formations, frozen topology, zero renderer, source/queue proof, and
  `qualification_required=true`. It never returns an EngineState payload.

The execution receipt is controller-only setup evidence. Its numeric team IDs prove
that SoC created two distinct internal teams; they are never projected into
`AgentObservation`, `LegalActionSet`, a policy transition, or a persisted policy
dataset. Policy/participant assignment uses attacker/defender roles and battle-local
opaque refs instead.

Python validates and deep-copies the request and receipt. It also chooses the
simulation ID and an independent 256-bit creation capability before the mutating
RPC, so a lost or malformed success response can destroy exactly that destination
without trusting response data or treating the ID itself as authority:

```python
probe = IsolatedSimulationEnv.probe_fixture(client, fixture)
if not probe["compatible"]:
    raise RuntimeError(probe["reasons"])

with IsolatedSimulationEnv.create_fixture(client, fixture) as simulation:
    observation = simulation.observe()
```

The real implementation deliberately requires an existing server
`BattleManager` anchor. From a main menu it returns the closed reason
`no_server_battle_manager_anchor`; it does not invent a partial game/menu bootstrap.
It claims a fresh server battlefield, disables AI, creates state through SoC's
factories and normal server setup commands, omits all client/scene responses, and
uses the existing transactional freeze/settle/destroy machinery. The verified fake
backend reports `verified_fake_only` and is never real-game evidence.

Capability `battle_fixture_create=true` means implementation availability only.
The status remains `implementation_available_runtime_qualification_required`, and
`search_ready`/competitive search remain false. Real-game qualification must still
show all of the following for the exact supported runtime:

1. Resolve the descriptor through SoC's `IInternalLevelSerializer` or
   `ILocalLevelSerializer`/`ICommonLevelLoader`, verify the map byte digest, and
   reject missing/add-on-incompatible content.
2. Resolve commander and troop references through SoC lookups, validate every
   explicit formation against the loaded map's attacker/defender spawnpoints, and
   fail closed instead of using SoC's battleground fallback army. Set and read back
   each descriptor-owned team name exactly; no connected-user nickname or ambient
   lobby state may affect the root.
3. Create a unique server-only claimed battle container, remove every Unity-driven
   tick route, and emit no client battlefield or renderer work.
4. Sandbox and restore the live Unity RNG stream. Set the requested battle RNG on
   the new state before runtime-system rebuild/setup; apply the descriptor's exact
   setup semantics without consulting ambient cheat or AI settings; then prove the
   two hidden seed inputs reproduce the same root and multi-step trajectory.
   Repeated creation of one descriptor digest must also reproduce the same
   policy-observation hash, including the two visible team names.
5. Suppress all shared server dispatch responses while initial commands and
   simulation-local reactive work settle atomically.
6. Destroy/unclaim the fixture through explicit ownership cleanup. Repeated create,
   step, destroy, and failure-injection cycles must show no contexts, tickables,
   snapshots, queue entries, bacteria subscribers, or battle containers leaking.
7. Prove the rendered live battle and its Unity RNG are unchanged throughout.

The remaining runtime risks are intentionally fail-closed: exact Reflection member
compatibility on the supported SoC build, Zenject resolution of the private
server-response builder, content/add-on availability shapes, and normal essence
readback. Passing one creation is only a smoke test, not qualification.

## Content discovery

Schema 1 accepts technical map, commander, and troop references, but a new user does
not have to guess or reverse-engineer those values. The implemented, versioned
controller-only discovery API lists the loaded runtime's internal/local maps,
commander definitions, unit families and concrete upgrade variants with typed
locators, exact provenance, availability/add-on evidence, and raw map digest binding.
Incomplete attribution, a missing roundtrip, or an engine fallback makes that kind
unusable instead of fabricating a fixture reference.

Use `soc-rl content-probe`, `soc-rl content-list`, and `soc-rl content-describe` to
construct descriptors from authoritative results. See
[`CONTENT_DISCOVERY.md`](CONTENT_DISCOVERY.md) for the closed `/1` schemas. This
surface remains an engine-controller facility and is never copied into
`AgentObservation`, `LegalActionSet`, or an agent callback.
