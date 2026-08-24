# Roadmap to 1.0

## Definition of 1.0

A fresh user can clone the repository, install the bridge, launch/generate supported battles, and train or evaluate an RL/search agent without reverse-engineering Songs of Conquest themselves.

A 1.0 release does **not** need to contain a strong learned CombatGod model.

This document is an outcome roadmap, not a claim that a milestone heading is
already release-qualified. The current `0.5.3.3` tree already contains substantial
later-stage platform scaffolding: fixture contracts, a Gymnasium adapter, action
masks, random and heuristic baselines, benchmark/evaluation/replay APIs, packaging,
CI, licensing, and repository-hygiene checks. Those implementations remain
pre-1.0 until the corresponding public schemas are frozen and the real Songs of
Conquest runtime is qualified.

The remaining release-critical work is evidence-driven: qualify deterministic
fixture creation and isolated multi-step/tree/lifecycle behavior on declared real
game/runtime/content tuples; qualify fair stochastic continuations without hidden
RNG foresight; close supported action/content coverage; verify clean installation
end to end; and then freeze the public contracts. Fake-backend tests and a successful
bridge compile do not satisfy those gates.

## v0.4 — Runtime contract

- Live/Simulation API split
- scene/container rebinding
- lightweight battle status
- player-legal normalized observation contract + policy/control separation
- versioned action-set contract
- complete move/attack/wait/end-turn/spell/troop-ability semantic action surface
- stale-action protection and live-turn synchronization
- renderer-unsafe attached restore clearly quarantined from Live mode
- v0.4.3.2 simulation contract with snapshot/RNG ownership checks
- v0.4.3.2 atomic attached branch diagnostics, bounded single-RPC spell regression resolution, structured stale handling, and explicit coverage semantics
- v0.4.3.3 nonserialized bacteria/modifier runtime restoration plus automatic structural branch-state diff diagnostics
- v0.4.3.4 attached-backend fail-closed safety guard and runtime lifecycle probe
- v0.4.4 isolated server-only BattleManager container bootstrap + live-isolation smoke test
- v0.4.5.4 isolated-simulator qualification harness: 100-cycle lifecycle soak, action-family determinism, multi-step replay, repeatable bounded trees, parallel isolation, leak checks, and performance/memory diagnostics
- v0.4.5.5 exact step-return drift snapshots with structural/runtime diagnostics
- v0.4.5.6 bounded hash-coherent observation materialization and explicit quiescence contract checks
- v0.4.5.8 exact isolated Bacteria runtime snapshot/restore and pooled battlefield runtime hygiene
- controlled regression-scenario specification for core actions, spells, abilities, and RNG

## v0.5 — Complete battle semantics

- v0.5.0 explicit normalized battle result/winner/casualty payload
- v0.5.1 normalized terrain layers + visible battle-map-entity geometry/health/ownership
- v0.5.1.1 schema-preserving static-terrain observation cache for search throughput
- v0.5.2.3 player-visible commander skills/battle stats + per-battle cached spell catalog RPC, compact catalog reference, unlocked/current-tier metadata and live affordability without per-step definition retransmission
- v0.5.2.4 bridge-only reflection metadata caching for the observation hot path; no policy/schema semantics change
- v0.5.2.5 diagnostic observation profiler for measuring per-component capture costs in live and isolated battles
- v0.5.2.6 diagnostic isolated-step profiler for separating command execution, reactive settling, observation capture, client-dispatch suppression, and JSON response costs
- finish any troop/stat fields still nullable across supported game builds
- v0.5.3 effective research-gated troop-ability state + out-of-band normalized ability catalog (category/targeting/cost/turn/abort/reload/bacteria/summon metadata)
- v0.5.3.3 fail-closed isolated lifecycle transactions, immutable manager-key cleanup, composite JSON+Bacteria settling, and strict Python lifecycle/result contracts
- harden action enumeration against future spell-definition changes
- hidden-information policy documented and tested

## v0.6 — Automated battle lifecycle + simulation throughput

- extend the now-isolated simulation backend across randomized state/scenario corpora
- automatic battle creation/reset from scenario descriptors
- configurable battle seeds/armies/maps
- animation-free / accelerated simulation where possible
- amortize confirmed Unity main-thread frame-dispatch latency with batched/vectorized simulation RPCs; report RPC wall time separately from bridge core compute
- repeated episodes without restarting SoC

## v0.7 — RL-facing environment

- Gymnasium-compatible wrapper
- action masking
- tensor/entity encoders separated from semantic observation
- vectorized/multi-instance runner where practical
- random and heuristic baseline agents
- CombatGod-0 benchmark baseline

## v0.8 — Evaluation platform

- fixed seeded benchmark suites
- win rate + confidence intervals
- army-value/casualty metrics
- Elo/league utilities
- deterministic replay artifacts
- environment/game/version metadata on every run
- profiling for sim throughput and IPC overhead

## v0.9 — Public release candidate

- API/schema freeze candidate
- clean installer/setup docs for supported platforms
- compatibility check for supported SoC version(s)
- CI for Python tests and bridge compilation where legally/technically possible
- soak tests over many battles
- contribution guide and issue templates
- choose and add an open-source license
- no game binaries/decompiled source in repository history

## v1.0 — RL-ready public foundation

Acceptance criteria:

- clean clone-to-running-environment setup is documented
- complete legal combat action surface
- normalized player-legal observations
- automatic deterministic episode reset
- isolated rendererless simulation qualified for exact replay
- fair stochastic continuations (or explicit chance outcomes) qualified without
  conditioning on hidden RNG state or its fixed future
- reproducible benchmark suite
- at least random + heuristic baselines
- stable versioned Python API
- public repository contains only redistributable project-owned material

After 1.0, model work becomes the main project: CombatGod Play, CombatGod Think, self-play league, adversarial hard-state generation, distillation, and eventually the strategic adventure-layer agent.
