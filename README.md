# SoC-CombatGod

Research platform for reinforcement-learning and search agents in **Songs of Conquest**.

The project goal for **1.0 is not a trained agent**. 1.0 is the clean,
reproducible environment from which serious RL/search work can start: semantic
observations/actions, isolated exact replay, hidden-information-safe stochastic
continuations, automated battle lifecycle, benchmarks, and a documented public API.

## Current milestone: v0.5

v0.5 builds complete player-facing battle semantics on top of a qualification-gated
isolated-simulation candidate. The canonical real-game profile can qualify
`simulation_search_ready` for exact replay/isolation; generic `search_ready` and
`competitive_search_ready` remain false until stochastic continuations have their own
real-game qualification:

CombatGod treats bridge-internal **EngineState** (including hidden RNG/runtime state),
player-legal **AgentObservation**, and SoC-authoritative **LegalActionSet** as three
separate contracts. Exact EngineState/RNG cloning is test/replay evidence and is never
fed to a policy or counted as competitive-search evidence.

The public 1.0 architecture is split into two capabilities, not one all-powerful
environment object:

```python
# Policy-facing capability
observe()       -> AgentObservation
legal_actions() -> LegalActionSet
step(action)    -> AgentStepResult

# Privileged engine-controller capability
snapshot()      -> EngineState
restore(state)  -> AgentObservation
clone(state)    -> EngineState
fork(state)     -> EngineController
state_hash()    -> str
simulate(state) -> FairStochasticSession
```

`PolicyEnvironment` has no snapshot, restore, fork, hash, raw-RPC, or RNG access.
`EngineController.simulate()` never falls back to fixed-hidden-RNG replay: it opens
only an independently sampled continuation backend that has been qualified for the
exact real-game runtime, otherwise it fails closed. The separate
`simulate_exact()` controller operation is diagnostic-only.

- versioned JSON-lines RPC over localhost (`127.0.0.1:47111`)
- BepInEx bridge with reflection-only access to SoC internals
- automatic rebinding when SoC replaces battle scenes/containers
- explicit **Live** vs **Simulation** Python interfaces
- closed controller wire observation (`soc-battle/1`) projected into the
  policy-only `soc-agent-observation/2` contract
- raw authoritative observation kept as an explicit debug endpoint
- race-safe complete battle action sets (`soc-actions/1`) bound to a private,
  single-use controller decision lease and exposing only opaque actor references
- stale-action rejection instead of crashing when the built-in AI/turn system advances first
- synchronized live runner with an attacker/defender `--role`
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
- v0.5.2 exposes player-visible commander skills/battle stats and each commander's unlocked current-tier spell semantics, costs, and affordability
- v0.5.3 exposes each troop's effective research-gated ability state plus a compact, player-visible troop-ability catalog
- v0.5.3.1 fixes troop-ability bacteria duration extraction (`BacteriaDuration.Duration`, not the spell-tier `Value` field) while keeping the `soc-battle/0.5.3` / `soc-troop-ability-catalog/0.5.3` contracts unchanged
- v0.5.3.2 makes simulation RPCs atomic across JSON, Unity RNG, Bacteria runtime,
  and both shared dispatch queues; manager disposal, lost freeze topology, and
  action-metadata uncertainty now fail closed instead of leaving a partially trusted backend
- v0.5.3.3 hardens isolated create/destroy/branch transactions against partial-clone
  cleanup, handle reuse, queue/source-proof failures, and claimed-container leaks;
  atomic settling now requires two identical clean JSON + Bacteria-runtime states,
  while the Python boundary rejects malformed lifecycle, snapshot, and battle-result payloads
- bounded isolated batch branching evaluates up to 32 sibling actions from one root
  in a single Unity dispatch while retaining per-child and outer atomic isolation proofs
- `soc-portable-semantic-replay/1` records root-invariant, player-legal training
  trajectories using roles and episode-local aliases; the incompatible
  `soc-controller-exact-replay/1` format owns complete-state hashes and fixed-hidden-
  RNG reproduction strictly as controller diagnostics
- the `soc-isolated-exact-replay-ready/1` qualifier gates on achieved multi-step/tree evidence,
  every peer/container lifecycle result, and structural leak counts; a short terminal
  trajectory or underfilled tree cannot satisfy the profile, and exact hidden-RNG replay
  is never presented as competitive-search evidence

Spell enumeration is exhaustive for the currently supported target shapes and reports `complete=false` instead of silently truncating if a future game build exceeds the bounded candidate enumerator.

## Quick start: fake environment

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest
```

The core package has no third-party runtime dependency. To install only the optional
Gymnasium integration instead of the full development toolchain:

```bash
python -m pip install -e '.[gymnasium]'
```

For a non-editable core install from a checkout, use `python -m pip install .`.
Python/platform, bridge-build, and real-game qualification boundaries are listed in
[`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md). In particular, the repository does
not currently claim an unqualified Songs of Conquest version as supported.

Terminal A:

```bash
python -m soc_rl.fake_bridge
```

Terminal B:

```bash
soc-rl ping
soc-rl capabilities
soc-rl status
soc-rl observe-policy
soc-rl legal-actions
soc-rl actions-summary
soc-rl try-action cast_spell
soc-rl branch-test --allow-attached-branching --repeats 3
soc-rl random-play --seed 42
```

The fake server exercises a deterministic, capability-advertised subset of the
public Python/RPC contracts. It is useful for SDK, lifecycle, replay, fixture, and
policy-boundary tests, but it does not stand in for content discovery or real-game
qualification. Its capability report marks fake-only and unavailable features
explicitly. The closed, profile-discriminated response contract is documented in
[`docs/CAPABILITIES.md`](docs/CAPABILITIES.md).

## Real-game bridge

Songs of Conquest is currently a managed Unity game. The bridge is a BepInEx plugin and deliberately soft-binds the game through reflection so game DLLs are never shipped with this repository.

After BepInEx is installed:

```bash
export SOC_GAME_DIR="$(./scripts/find-game.sh)"
./scripts/build-bridge.sh
```

The default command builds and installs into the validated
`BepInEx/plugins/SocRlBridge` directory. To compile and verify the output without
copying anything into the game, use:

```bash
./scripts/build-bridge.sh --build-only
```

Unknown build-script arguments fail instead of being ignored. The script also
refuses symlinked or non-directory plugin destinations.

On Proton/Wine, configure the normal BepInEx `winhttp` DLL override in the game's Steam launch options.

Start Songs of Conquest, open a battle, then:

```bash
soc-rl ping
soc-rl capabilities
soc-rl status
soc-rl observe-summary
soc-rl observe-policy
soc-rl observe
soc-rl observe-raw
soc-rl legal-actions
soc-rl content-probe
soc-rl content-list unit_variant
soc-rl content-describe 'soc-content://v1/lavapotion.songs-of-conquest/unit_variant/FACTION%2FUNIT_BASE_KEY'
```

For `content-describe`, pass an exact `semantic_key` returned by
`content-list`; the example shows the required uppercase percent-encoding for a
slash inside a unit `BaseKey`.

`observe-policy` is the policy-facing observation command. `observe` prints the
normalized controller/wire contract, including `control.state_hash` and other
controller metadata, and is intended for diagnostics rather than model input;
`observe-raw` is still more privileged engine diagnostics.

If the localhost bridge refuses, times out, or closes the connection, `soc-rl`
prints one compact JSON error on stderr and exits nonzero rather than emitting a
traceback. Offline artifact validators do not connect to the bridge.

For a live smoke test:

```bash
soc-rl random-live --seed 42 --max-steps 10 --role attacker
```

`--role` is optional. When set, the runner waits through the opposing role's turns
instead of trying to issue commands for both sides; it never asks the caller for a
numeric SoC team identifier.

### Live vs simulation

`LiveBattleEnv` is renderer-safe and intentionally has **no restore method**.

`SimulationBattleEnv` defines the privileged engine-controller
save/restore/branching contract. It is not the policy facade.
`AttachedSimulationEnv` remains diagnostic-only because later-frame reactive work
can escape into the rendered battle.

v0.4.4 adds `IsolatedSimulationEnv`, backed by a **server-only battlefield claimed from SoC's own `BattleManager` pool**. The bridge clones the current authoritative battle into that independent `BattleContainer`, rewrites the battle identifier to the simulation key, rebuilds its bacteria/runtime graph, sandboxes Unity RNG around simulation calls, and never claims a corresponding client battlefield. The live renderer therefore has no simulation object to animate.

The backend intentionally reports generic `search_ready: false`. The real-game harness
can qualify `simulation_search_ready` for exact replay and isolation, but competitive
search remains false until the separately implemented stochastic-continuation path is
qualified and externally authorized for the exact runtime. Capability is not treated
as proof.

To validate the isolated backend against an already-open battle:

```bash
soc-rl sim-list
soc-rl sim-metrics
soc-rl sim-smoke --repeats 5 --action-type attack
soc-rl sim-qualify --fixture-id YOUR_FIXTURE_ID --output qualification.json
```

When the exact run will feed fair-stochastic qualification, bind it to the same
full game/bridge/mod/content runtime at both run boundaries:

```bash
soc-rl sim-qualify \
  --fixture-id YOUR_FIXTURE_ID \
  --output qualification.json \
  --runtime-binding-output exact-runtime-binding.json
```

This performs full-runtime captures immediately before and after the qualifier and
fails instead of attaching a current fingerprint to an older report.

The separate fair-stochastic qualification transaction consumes a preregistered
public action/transition plan and those two exact-simulation artifacts:

```bash
soc-rl fair-stochastic-qualification-input-validate fair-input.json
soc-rl fair-stochastic-qualification-run \
  --input fair-input.json \
  --exact-report qualification.json \
  --exact-runtime-binding exact-runtime-binding.json \
  --output fair-qualification.json
```

This report is external review material only; the command never installs
qualification evidence or changes the runtime registry.

`sim-smoke` is the short bootstrap check. `sim-qualify` soaks create/destroy lifecycle,
qualifies root, deterministic-trajectory, and tree-exercised action families separately, reproduces
bounded search trees, tests concurrent containers, checks owned-resource leaks, and
records throughput/process-memory diagnostics. A shortened invocation may pass all of
its configured checks, but only a real-game run that both requests and actually reaches
the canonical stress profile may report `simulation_search_ready: true`.
`stochastic_rng_sampling_qualified`, `competitive_search_ready`, and generic
`search_ready` remain false; fake-bridge qualification is always diagnostic-only. One position
never claims aggregate release-fixture coverage. Saved reports can be checked with
`soc-rl sim-qualification-validate`, then canonical real-game reports can be combined
with `soc-rl sim-qualification-suite`. See
[`docs/QUALIFICATION.md`](docs/QUALIFICATION.md).

For observation hot-path diagnostics, `soc-rl sim-observe-profile --samples 8` creates a temporary isolated battle and reports bridge-internal per-stage capture timings plus observation JSON serialization size/time.

For full isolated-step diagnostics, `soc-rl sim-step-profile --samples 8` restores one simulation root before each repeated legal action and reports action validation/execution, synchronous reactive-system settling, observation capture, network-isolation queue bookkeeping, and response JSON serialization separately. The simulation root is restored again before the command returns.

If you intentionally want to test attached restore on a disposable battle:

```bash
soc-rl snapshot-smoke --allow-live-restore
soc-rl branch-test --allow-attached-branching --repeats 3
```

The branch test repeatedly evaluates the same concrete action from the same snapshot through the atomic branch RPC, verifies identical authoritative successor hashes/outcomes, confirms the live base hash never changes, and releases temporary snapshots. Factorized spells are resolved once inside the bridge for regression tests, then the exact concrete cast is replayed. See [`docs/SIMULATION.md`](docs/SIMULATION.md) and [`docs/REGRESSION_SCENARIOS.md`](docs/REGRESSION_SCENARIOS.md).

## Public contracts

### Normalized observation

`battle.observe` returns the project-owned semantic contract rather than SoC's giant internal serializer graph. It includes terrain-layer semantics, static terrain walkability, visible battle-map entities and their blocking/interaction geometry, teams, core troop state, each troop's effective research-gated ability state, commander essence/skills/battle stats, compact static catalog references, initiative, and explicit battle-result/casualty semantics. Dynamic battle instances use battle-local opaque refs; attacker/defender roles carry the stable public meaning. Full spell and troop-ability metadata is fetched through the static catalog RPCs instead of being retransmitted on every step. RPC-only state hashes and the private decision token live under `control`; `policy_view()` removes that object before model encoding.

This JSON is an abridged orientation fragment, not a validator-ready observation;
the normative required/nested fields are in `docs/OBSERVATION_SCHEMA.md`.

```json
{
  "schema": "soc-battle/1",
  "control": {"battle_identifier": "...", "state_hash": "...", "decision_token": "dec_..."},
  "battle": {"active": true, "attacking_team_ref": "tm_...", "defending_team_ref": "tm_..."},
  "board": {"map_type": "Battle", "width": 13, "height": 9, "cells": []},
  "turn": {"round": 0, "turn_index": 3, "active_troop_ref": "tr_...", "active_team_ref": "tm_..."},
  "teams": [],
  "troops": [],
  "commanders": [],
  "spell_catalog": {
    "schema": "soc-spell-catalog/1",
    "catalog_id": "...",
    "spell_count": 40
  },
  "troop_ability_catalog": {
    "schema": "soc-troop-ability-catalog/1",
    "catalog_id": "...",
    "ability_count": 3
  },
  "initiative": [],
  "map_entities": [],
  "result": {"terminal": false, "winner_team_ref": null, "winner_role": null, "casualties": {"complete": true, "teams": []}}
}
```

The normalized observation deliberately excludes the RNG seed, built-in AI blackboards/utility state, threat heuristics, network/client metadata, and serializer internals. `battle.observe_raw` remains a debug/interoperability endpoint only.

See [`docs/OBSERVATION_SCHEMA.md`](docs/OBSERVATION_SCHEMA.md) for the field contract and visibility policy.

Deterministic replay artifacts are documented in [`docs/REPLAY.md`](docs/REPLAY.md).

### Action set

`battle.action_set` couples legal actions to the privately leased observation and
opaque actor they were generated from. The lease token and controller session stay
inside the SDK and never enter a `LegalActionSet` or model callback:

The following JSON is an abridged orientation fragment. It omits required wire
identity, count, and enumeration-diagnostic fields; the validator-ready closed
envelope is defined in [`docs/ACTION_SCHEMA.md`](docs/ACTION_SCHEMA.md).

```json
{
  "schema": "soc-actions/1",
  "actor": {
    "troop_ref": "tr_...",
    "team_ref": "tm_...",
    "commander_ref": "cmd_..."
  },
  "complete": true,
  "incomplete_reasons": [],
  "actions": [],
  "spell_actions": []
}
```

`battle.step` consumes the exact private decision lease. If SoC advances the turn
before the command arrives, the step is rejected as a normal `stale_action` result
rather than becoming a hard error; an acknowledged retry replays the same terminal
lease result instead of executing twice. The action surface includes movement,
positional attacks (troops or battle map entities), wait/end-turn, troop abilities,
concrete no-target spells, and factorized targeted-spell choices. Multi-target spells
are resolved one target at a time through `battle.spell_target_options` rather than
materializing a Cartesian product.

See [`docs/ACTION_SCHEMA.md`](docs/ACTION_SCHEMA.md) for the complete action contract.

### Policy-safe agent and episode API

The public agent boundary is deliberately smaller than the low-level bridge API.
`AgentEnvironment.observe()` returns a nominal, validated
`soc-agent-observation/2` mapping only;
`legal_actions()` returns an owned `soc-agent-legal-actions/1`
`LegalActionSet` (with staged targets using `soc-agent-legal-targets/1`);
and `step()` returns
an `AgentStepResult` whose accepted case contains a `TransitionRecord`. Neither the
agent arguments nor transition/episode records contain `control`, state hashes, raw
RPC payloads, bridge `info`, hidden RNG, or serializer state. The unmodified numeric
reward returned by `battle.step` is recorded on each accepted transition together
with its opaque `reward_perspective_team_ref` and attacker/defender role. This layer does
not define shaping, perspective changes, discounts, tensors, networks, Gym, or
self-play conventions. `AgentStepResult.terminated` and `.truncated` are explicit,
validated outcome flags, including a terminal observation/action-set race that
returns the structured `terminated` status without submitting an action.
Low-level partial wire observations remain valid controller diagnostics, but cannot
become policy input: `policy_view()` raises the structured
`IncompleteAgentObservationError` with closed semantic reason codes before any
agent, target selector, encoder, or value/reward callback is invoked. Complete
policy observations omit `control`, the controller-only `completeness`/`missing`
profile, and redundant casualty completeness flags.

```python
from soc_rl import (
    AgentEnvironment,
    BattleEnv,
    BridgeClient,
    FirstLegalTargetSelector,
    HeuristicAgent,
)

with BridgeClient() as client:
    low_level = BattleEnv(client)
    safe = AgentEnvironment(
        low_level,
        target_selectors={
            "attacker": FirstLegalTargetSelector(),
            "defender": FirstLegalTargetSelector(),
        },
    )
    observation = safe.observe()
    legal = safe.legal_actions()
    decision = HeuristicAgent().select_action(observation, legal)
    result = safe.step(decision)
    if result.accepted:
        transition = result.transition
```

Factorized spells remain top-level `cast_spell_choice` candidates. Their
`TargetSelector` is explicitly injected and is called once per target stage with a
sanitized `LegalTargetOptions`; each returned point must be an exact member of that
stage's authoritative `spell_target_options` mask. `FirstLegalTargetSelector` and
`RandomTargetSelector` are optional reference baselines, never implicit defaults.

For complete episodes, team ownership and target policies are explicit as well:

```python
from soc_rl import BattleEnv, BridgeClient, EpisodeRunner, RandomAgent, RandomTargetSelector

with BridgeClient() as client:
    episode = EpisodeRunner(
        BattleEnv(client),
        agents={
            "attacker": RandomAgent(seed=10),
            "defender": RandomAgent(seed=20),
        },
        target_selectors={
            "attacker": RandomTargetSelector(seed=30),
            "defender": RandomTargetSelector(seed=40),
        },
        step_limit=1_000,
        stale_limit=8,
    ).run()
```

Only accepted steps consume `step_limit`. `stale_limit` is the number of stale
decision-point/target/step races that may be retried; `0` stops on the first stale
result. Stale and
incomplete masks are structured, fail-closed results, while fabricated decisions or
targets raise contract errors before `battle.step`. This policy facade intentionally
has no snapshot, restore, fork, state-hash, branching, or search-mode methods.
Callback and policy-projection failures are recreated as versioned, generic
`AgentCallbackError`/`AgentObservationError` values after their original exception
graphs and traceback frames are scrubbed. This prevents accidental traceback leakage,
but same-process Python is not a security sandbox: deliberate `inspect`, `gc`,
`sys._current_frames()`, closure, or private-attribute access requires process/service
isolation for mutually untrusted policies. The baseline deliberately imposes no
process or thread architecture.
The runtime-checkable `PolicyEnvironment`, `EngineController`, and `FairSearchNode`
protocols encode these three non-overlapping capability roles for integrations.
`EngineController.simulate(state, qualification_registry=...)` opens an owned fair
stochastic session only for an externally qualified exact runtime; it never aliases
diagnostic fixed-hidden-RNG replay.
Deterministic replay/branch evidence therefore never becomes an implicit competitive
search claim through this API.

### Optional Gymnasium adapter

`soc_rl.gymnasium_env.CombatGodGymnasiumEnv` implements Gymnasium's current
`reset -> (observation, info)` and five-value `step` API over `AgentEnvironment`.
Its episode factory, observation encoder, action codec, reward function, observation
space, and action space are all required, injected, versioned contracts. The adapter
therefore chooses no tensor layout, action indexing, model, reward shaping, team
perspective, fixture, or reset backend.

Every reset/step `info` contains the safe `AgentObservation`, complete
`LegalActionSet`, and codec-defined authoritative `action_mask`; accepted steps also
contain a sanitized `TransitionRecord`. EngineState, hidden RNG, raw RPC values,
control identifiers, and state hashes are excluded. Incomplete or stale decision
points fail closed without manufacturing a Gym reward or transition. Wrapping exact
hidden-RNG replay in Gymnasium does not make it competitive-search-ready.

Install with `python -m pip install -e '.[gymnasium]'`. See
[`docs/GYMNASIUM.md`](docs/GYMNASIUM.md) for collaborator protocols, ownership,
failure semantics, reward perspective, and qualification limits.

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

Failure:

```json
{"protocol":"soc-rl/0.1","id":"abc","ok":false,"error":{"code":"invalid_request","message":"...","data":{}}}
```

The envelopes are closed contracts: requests contain exactly `protocol`, `id`,
`method`, and object-valued `params`; responses use an exact boolean `ok` and contain
either `result` or a structured `error`, never both. Error `data` is optional.

## Architecture rules

1. Game-specific reflection/hooks never leak past `IGameAdapter`.
2. Live play never rewinds the rendered battle.
3. Search/training simulation must use an isolated, server-only battle container;
   attached/rendered rewinds are diagnostic-only.
4. Agents use semantic game actions, not mouse coordinates or pixels.
5. SoC's own validators remain authoritative for legality.
6. Observations must exclude hidden/internal information unavailable to a legitimate player.
7. Seeds and state hashes are controller/replay metadata only and never policy
   features; environment, game, and model versions remain first-class run metadata.
8. Transport is replaceable; the Python environment contract is the long-lived interface.

## Public-repository hygiene

Do **not** commit or redistribute Songs of Conquest DLLs or decompiled game source. Reverse-engineering output is local interoperability tooling only and is ignored by git. The public repository should contain only original CombatGod code, documentation, tests, scripts, and explicitly reviewable project-owned assets. The fail-closed hygiene gate checks both the current release candidate and every blob in reachable Git history by path and bounded content; see [`docs/PUBLIC_REPOSITORY_HYGIENE.md`](docs/PUBLIC_REPOSITORY_HYGIENE.md).

v0.5.0 starts the complete-battle-semantics phase with normalized battle results.
v0.5.1 adds the player-visible battlefield itself: terrain-layer IDs and static
walkability per cell plus normalized visible map entities with exact blocking and
interaction footprints, optional health, and claimable-team ownership. Hidden,
AI, utility, trigger, and developer entities remain outside the policy contract.

v0.5.1.1 is a schema-preserving performance hotfix: immutable terrain layers and
static walkability are captured once per battle facade, while troop occupancy and
map-entity geometry/health/ownership remain live on every observation.

v0.5.2 adds player-visible commander skill references and battle-relevant commander
stats, separate essence-generation income and current spendable wallet balances, spell-cast counters, and normalized spellbook entries for every spell whose
current tier is actually unlocked by that commander's skills. Spell definitions are
static-cached per battle facade; the spendable essence wallet and affordability remain live. Concrete target
legality still comes only from SoC's authoritative action-set/target-resolution path.

v0.5.3 adds the same static/dynamic split for troop abilities. Each troop carries only
its effective research-gated ability id/name and current activated flag in the hot
observation. `battle.troop_ability_catalog` exposes the corresponding definition
metadata: category, targeting mode, movement cost, turn/abort/reload behavior,
bacteria durations, and category-specific map-entity or troop summon parameters. Map-entity summons expose the server-used scaling mode and HP-per-stack factor; troop summons expose the full summoned troop reference including stack size. Ability-specific command behavior is not guessed or reimplemented as prose/formulas: the stable ability id/name identifies it, while concrete target legality and outcomes remain authoritative in SoC via `battle.action_set` and isolated simulation.

See [`docs/ROADMAP.md`](docs/ROADMAP.md) for the path to 1.0,
[`docs/SIMULATION.md`](docs/SIMULATION.md) for the simulator contract, and
[`docs/QUALIFICATION.md`](docs/QUALIFICATION.md) for the canonical exact-replay gate and
the separate competitive-search status. The normative EngineState/AgentObservation/
LegalActionSet split is documented in
[`docs/STATE_CONTRACTS.md`](docs/STATE_CONTRACTS.md).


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

`battle.sim.create` clones the live authoritative state into a newly claimed container, rewrites `BattleState.BattleIdentifier` to the simulation key, rebuilds the container's bacteria/modifier runtime, and records a simulation-local Unity RNG cursor. Create/fixture/fork require a caller-selected simulation ID plus an independent 256-bit creation capability; destroy must present the matching capability, so an ID collision never grants cleanup authority. `battle.sim.step` temporarily swaps in that RNG state and restores the process RNG before returning. `battle.sim.destroy` releases owned snapshots and unclaims the container.

Snapshot/create/clone/fork rollback is response-validated and retryable. If the
operation and both immediate cleanup attempts fail, `RollbackCleanupError` retains
the exact caller-owned target and private cleanup authority through
`retry_cleanup()`; malformed acknowledgements never silently orphan a resource.

The implementation is deliberately **not** marked generically or competitively
`search_ready`. The real game can prove the narrower `simulation_search_ready` claim
through branch determinism, multi-step/tree replay, lifecycle cleanup, and live-state
isolation; a separate stochastic-continuation qualification is still required for
competitive search.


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
