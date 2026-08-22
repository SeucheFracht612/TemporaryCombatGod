# SoC-CombatGod

Research platform for reinforcement-learning and search agents in **Songs of Conquest**.

The project goal for **1.0 is not a trained agent**. 1.0 is the clean, reproducible environment from which serious RL/search work can start: semantic observations/actions, deterministic simulation, automated battle lifecycle, benchmarks, and a documented public API.

## Current milestone: v0.5

v0.5 builds complete player-facing battle semantics on top of the now-qualified deterministic simulation runtime:

- versioned JSON-lines RPC over localhost (`127.0.0.1:47111`)
- BepInEx bridge with reflection-only access to SoC internals
- automatic rebinding when SoC replaces battle scenes/containers
- explicit **Live** vs **Simulation** Python interfaces
- player-legal semantic observation schema (`soc-battle/0.5.1`) with control metadata separated from policy data
- raw authoritative observation kept as an explicit debug endpoint
- race-safe complete battle action sets (`soc-actions/0.4.2-factorized1`) carrying the state hash + active actor
- stale-action rejection instead of crashing when the built-in AI/turn system advances first
- synchronized live runner with optional `--team-id`
- deterministic snapshot/restore plumbing with explicit snapshot release
- v0.4.3.2 atomic branch-determinism harness with explicit RNG-state restoration
- single-RPC bounded concrete spell resolution for deterministic regression tests
- branch reports separate deterministic behavior from fixture/coverage completeness
- structured stale spell-resolution results for race-safe live targeting
- factorized spell choices + troop-ability actions generated from SoC's own targeting/validator paths
- attackable battle-map entities covered by the semantic `attack` action
- deterministic fake bridge + end-to-end tests
- v0.5.0 explicit terminal/winner/loser/team-outcome/casualty observation payload
- v0.5.1 normalized terrain layers + visible map-entity geometry, interaction/blocking footprints, health, and ownership
- v0.5.1.1 caches immutable terrain/static-walkability capture per battle facade so search steps do not re-reflect the full grid

Spell enumeration is exhaustive for the currently supported target shapes and reports `complete=false` instead of silently truncating if a future game build exceeds the bounded candidate enumerator.

## Quick start: fake environment

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest
```

Terminal A:

```bash
python -m soc_rl.fake_bridge
```

Terminal B:

```bash
soc-rl ping
soc-rl capabilities
soc-rl status
soc-rl observe
soc-rl legal-actions
soc-rl actions-summary
soc-rl try-action cast_spell
soc-rl branch-test --allow-attached-branching --repeats 3
soc-rl random-play --seed 42
```

The fake server exercises the same public Python/RPC contracts as the real bridge.

## Real-game bridge

Songs of Conquest is currently a managed Unity game. The bridge is a BepInEx plugin and deliberately soft-binds the game through reflection so game DLLs are never shipped with this repository.

After BepInEx is installed:

```bash
export SOC_GAME_DIR="$(./scripts/find-game.sh)"
./scripts/build-bridge.sh
```

On Proton/Wine, configure the normal BepInEx `winhttp` DLL override in the game's Steam launch options.

Start Songs of Conquest, open a battle, then:

```bash
soc-rl ping
soc-rl capabilities
soc-rl status
soc-rl observe-summary
soc-rl observe
soc-rl observe-policy
soc-rl observe-raw
soc-rl legal-actions
```

For a live smoke test:

```bash
soc-rl random-live --seed 42 --max-steps 10 --team-id 0
```

`--team-id` is optional. When set, the runner waits through opponent turns instead of trying to issue commands for both sides.

### Live vs simulation

`LiveBattleEnv` is renderer-safe and intentionally has **no restore method**.

`SimulationBattleEnv` defines the public save/restore/branching contract. `AttachedSimulationEnv` remains diagnostic-only because later-frame reactive work can escape into the rendered battle.

v0.4.4 adds `IsolatedSimulationEnv`, backed by a **server-only battlefield claimed from SoC's own `BattleManager` pool**. The bridge clones the current authoritative battle into that independent `BattleContainer`, rewrites the battle identifier to the simulation key, rebuilds its bacteria/runtime graph, sandboxes Unity RNG around simulation calls, and never claims a corresponding client battlefield. The live renderer therefore has no simulation object to animate.

The backend is intentionally reported as `search_ready: false` until the real-game qualification harness passes. Capability is not treated as proof.

To validate the isolated backend against an already-open battle:

```bash
soc-rl sim-list
soc-rl sim-metrics
soc-rl sim-smoke --repeats 5 --action-type attack
soc-rl sim-qualify --output qualification.json
```

`sim-smoke` is the short bootstrap check. `sim-qualify` is the search-readiness gate: it soaks create/destroy lifecycle, verifies every currently available action family, replays multi-step trajectories, reproduces bounded search trees, tests concurrent containers when available, checks owned-resource leaks, and records throughput/process-memory diagnostics. See [`docs/QUALIFICATION.md`](docs/QUALIFICATION.md).

If you intentionally want to test attached restore on a disposable battle:

```bash
soc-rl snapshot-smoke --allow-live-restore
soc-rl branch-test --allow-attached-branching --repeats 3
```

The branch test repeatedly evaluates the same concrete action from the same snapshot through the atomic branch RPC, verifies identical authoritative successor hashes/outcomes, confirms the live base hash never changes, and releases temporary snapshots. Factorized spells are resolved once inside the bridge for regression tests, then the exact concrete cast is replayed. See [`docs/SIMULATION.md`](docs/SIMULATION.md) and [`docs/REGRESSION_SCENARIOS.md`](docs/REGRESSION_SCENARIOS.md).

## Public contracts

### Normalized observation

`battle.observe` returns the project-owned semantic contract rather than SoC's giant internal serializer graph. v0.5.1 includes terrain-layer semantics, static terrain walkability, visible battle-map entities and their blocking/interaction geometry, teams, core troop state, commanders + essence, initiative, and the explicit battle-result/casualty payload introduced in v0.5.0. RPC-only state hashes/identifiers live under `control`; the Python `policy_view()` helper removes them before model encoding.

```json
{
  "schema": "soc-battle/0.5.1",
  "control": {"battle_identifier": "...", "state_hash": "..."},
  "battle": {"active": true, "attacking_team_id": 0, "defending_team_id": 8},
  "board": {"map_type": "Battle", "width": 13, "height": 9, "cells": []},
  "turn": {"round": 0, "turn_index": 3, "active_troop_id": 6, "active_team_id": 0},
  "teams": [],
  "troops": [],
  "commanders": [],
  "initiative": [],
  "map_entities": [],
  "result": {"terminal": false, "winner_team_id": null, "casualties": {"complete": true, "teams": []}}
}
```

The normalized observation deliberately excludes the RNG seed, built-in AI blackboards/utility state, threat heuristics, network/client metadata, and serializer internals. `battle.observe_raw` remains a debug/interoperability endpoint only.

See [`docs/OBSERVATION_SCHEMA.md`](docs/OBSERVATION_SCHEMA.md) for the field contract and visibility policy.

### Action set

`battle.action_set` couples legal actions to the exact state and actor they were generated from:

```json
{
  "schema": "soc-actions/0.4.2-factorized1",
  "state_hash": "...",
  "actor": {"troop_id": 6, "team_id": 0},
  "complete": true,
  "incomplete_reasons": [],
  "actions": [],
  "spell_actions": []
}
```

`battle.step` accepts those values as preconditions. If SoC advances the turn before the command arrives, the step is rejected as a normal `stale_action` result rather than becoming a hard error. The action surface includes movement, positional attacks (troops or battle map entities), wait/end-turn, troop abilities, concrete no-target spells, and factorized targeted-spell choices. Multi-target spells are resolved one target at a time through `battle.spell_target_options` rather than materializing a Cartesian product.

See [`docs/ACTION_SCHEMA.md`](docs/ACTION_SCHEMA.md) for the complete action contract.

## Protocol

The wire envelope remains `soc-rl/0.1`; observation/action schemas have their own versions and can evolve independently.

Request:

```json
{"protocol":"soc-rl/0.1","id":"abc","method":"battle.status","params":{}}
```

Success:

```json
{"protocol":"soc-rl/0.1","id":"abc","ok":true,"result":{}}
```

## Architecture rules

1. Game-specific reflection/hooks never leak past `IGameAdapter`.
2. Live play never rewinds the rendered battle.
3. Search/training simulation must eventually be isolated from the renderer.
4. Agents use semantic game actions, not mouse coordinates or pixels.
5. SoC's own validators remain authoritative for legality.
6. Observations must exclude hidden/internal information unavailable to a legitimate player.
7. Seeds, state hashes, environment version, game version, and model version are first-class metadata.
8. Transport is replaceable; the Python environment contract is the long-lived interface.

## Public-repository hygiene

Do **not** commit or redistribute Songs of Conquest DLLs or decompiled game source. Reverse-engineering output is local interoperability tooling only and is ignored by git. The public repository should contain only original CombatGod code, documentation, tests, and scripts.

v0.5.0 starts the complete-battle-semantics phase with normalized battle results.
v0.5.1 adds the player-visible battlefield itself: terrain-layer IDs and static
walkability per cell plus normalized visible map entities with exact blocking and
interaction footprints, optional health, and claimable-team ownership. Hidden,
AI, utility, trigger, and developer entities remain outside the policy contract.

v0.5.1.1 is a schema-preserving performance hotfix: immutable terrain layers and
static walkability are captured once per battle facade, while troop occupancy and
map-entity geometry/health/ownership remain live on every observation.

See [`docs/ROADMAP.md`](docs/ROADMAP.md) for the path to 1.0 and [`docs/SIMULATION.md`](docs/SIMULATION.md) for the v0.4.5.8 simulation/qualification contract.


### v0.4.2 action-set performance hotfix

Targeted spells are factorized lazily. `battle.action_set` never searches for a
complete multi-target tuple; it computes only the first target-stage domain.
Deeper target masks are requested only after the spell is selected.

### v0.4.3.4 runtime-complete restore diagnostics

Spell regression exposed that SoC battle JSON does not contain the full bacteria/modifier runtime graph. v0.4.3.4 rebuilds that runtime after every diagnostic deserialize, resynchronizes client modifiers, and automatically reports bounded structural raw-state diffs if repeated branches still disagree. Branch reports also include a policy-observation semantic hash so serializer/runtime noise can be distinguished from an actually different agent-visible state.

### v0.4.3.2 simulation correctness

The simulation API owns snapshot lifecycle (`save_state` / `load_state` /
`release_state`), verifies battle ownership and exact authoritative restore hashes,
captures/restores Unity's PRNG state, and exposes an atomic non-mutating branch
primitive. Factorized spell resolution reports both live-state staleness and bounded
search exhaustion as structured results instead of tracebacks or indefinite hangs.
Regression/debug callers can request one bounded concrete spell completion in a
single bridge RPC, avoiding target-search round-trip explosions while preserving the
staged RL action contract.


### v0.4.3.4 attached-backend safety guard

Real-game regression testing demonstrated that post-command reactive work can escape an attached branch RPC after the authoritative state has already been restored. Multi-action attached sweeps are therefore disabled. Use `soc-rl sim-probe` to inspect the live battle-manager/container lifecycle while the isolated simulation backend is being bound.


### v0.4.4 isolated simulation bootstrap

Songs of Conquest's `BattleManager` already owns a pool of reusable `BattleContainer`s and exposes `ClaimBattlefield` / `UnclaimBattlefield`. CombatGod now uses that lifecycle directly for server-only simulations instead of constructing private game systems manually.

`battle.sim.create` clones the live authoritative state into a newly claimed container, rewrites `BattleState.BattleIdentifier` to the simulation key, rebuilds the container's bacteria/modifier runtime, and records a simulation-local Unity RNG cursor. `battle.sim.step` temporarily swaps in that RNG state and restores the process RNG before returning. `battle.sim.destroy` releases owned snapshots and unclaims the container.

The implementation is deliberately **not** marked `search_ready` until the real game proves branch determinism and live-state isolation through `soc-rl sim-smoke`.


### v0.4.5.3 explicit simulation settling

A frozen simulation context can still contain reactive queues armed by a command.
`battle.sim.step` and `battle.sim.branch_step` now synchronously pump only the
simulation-local `ReactiveSystemManager` (`Tick` + `LateTick`) until the
authoritative state hash is stable, with a bounded fail-closed pass count. AI,
timers, rendered contexts, and the live battle are never pumped.

Simulation teardown now unclaims the battlefield while its context is still frozen,
then restores parent/Zenject tick registrations. Failed cleanup keeps ownership
bookkeeping intact for retry and surfaces the innermost game exception.


### v0.4.5.4 server-only dispatch isolation

Runtime tracing found that authoritative simulation responses were still being queued
for the live network client even though the simulation has no client battlefield. The
client processed those responses on the following Unity frame, producing null-reference
errors and the observed one-frame `A -> B -> B...` simulation drift. Isolated simulation
steps now transactionally restore the shared `ServerCommandDispatchQueue` to its pre-step
baseline before returning. Server execution remains intact; simulation responses never
reach the rendered client.


### v0.4.5.5 drift diagnostics

`sim-quiescence` now captures the exact raw state at `sim.step()` return and compares it with the first post-step RPC, including semantic hashes, structural JSON differences, local Context tickables, and `IServerCommandProcessor.OnResponseExecuted` subscribers. This is diagnostic-only and must not be used as a model input.

The reactive settler now requires two consecutive unchanged Tick+LateTick passes before a simulation step is considered settled, preventing late-phase work from hiding behind a single unchanged serialization pass.


### v0.4.5.6 hash-coherent observation capture

SoC can lazily materialize serializer-visible runtime bookkeeping while CombatGod is
building a normalized observation. Earlier bridge builds captured
`control.state_hash` before those reads, so `sim.step()` could return an observation
with hash `A` while the exact authoritative state at RPC return was already `B`.
This looked like post-return Unity drift even when no frame mutation occurred.

Normalized observations are now built behind a bounded materialization barrier. The
bridge reads the full semantic payload, serializes afterward, and rebuilds the payload
when the read changed the authoritative hash. A step fails closed if the observation
does not converge. The returned observation hash, `info.state_hash_after`, and the
drift diagnostic's immediate hash therefore describe the same state.

### v0.4.5.8 exact Bacteria runtime restore

Isolated simulation snapshots now include SoC's nonserialized Bacteria runtime cursor in
addition to BattleState JSON and Unity RNG state. Pooled battlefield containers are cleaned
before release so hidden modifier/cache history cannot leak between simulations.
