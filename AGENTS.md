# Agent engineering rules

These rules apply to AI-assisted implementation work in this repository.

## Optimize for long-term correctness, not human implementation cost

AI implementation timelines are different from human timelines. If a small
adjacent improvement materially reduces future ambiguity, technical debt,
resource leaks, brittle behavior, or debugging cost, implement it in the current
change rather than filing it away as "later".

Examples:

- add the cleanup path when adding the resource;
- add the validator when adding the contract;
- add the regression test when fixing the bug;
- return structured expected-race results instead of leaving tracebacks for later;
- document a public API decision when introducing it;
- remove an obvious compatibility trap while the relevant code is already open.

Do not use this rule as permission for unrelated scope creep. The improvement
must be small, clearly beneficial, and adjacent to the current work.

## Project invariants

1. The 1.0 goal is an RL/search-ready public research platform, not a trained model.
2. Live play never rewinds the rendered battle.
3. Search/training simulation must be isolated from the renderer before it is used at scale.
4. Songs of Conquest's own validators are authoritative for action legality.
5. Policy observations must not expose hidden RNG, built-in AI internals, or other information unavailable to a legitimate player.
6. Public observation/action/simulation contracts are versioned and validated.
7. Temporary snapshots/resources must have explicit ownership and cleanup.
8. Race conditions caused by the live game advancing are normal control-flow results, not crashes.
9. Every correctness fix should get a regression test when practical.
10. Never commit or redistribute Songs of Conquest binaries or decompiled game source.
11. Snapshot correctness includes nonserialized SoC runtime systems (currently the bacteria/modifier graph), not only BattleState JSON and RNG. Restore must rebuild/resync those systems before branching.
12. Isolated simulations must be server-only claimed battle containers: no client battlefield, no renderer, explicit destroy/unclaim, and simulation RNG must be sandboxed from the live Unity RNG stream.
13. A simulation backend is not `search_ready` until real-game branch determinism and live-state isolation are verified; implementation capability is not evidence.
14. Search-readiness qualification must include multi-step replay, tree stress, repeated lifecycle cleanup, and structural leak checks; a successful single branch is only a smoke test.
15. Server-only simulations must emit zero client/network responses. Any response appended to the shared server dispatch queues during a simulation RPC must be suppressed before the RPC returns; otherwise live client processing can double-apply or corrupt simulation state on later frames.
16. `EngineState`, `AgentObservation`, and `LegalActionSet` are separate contracts. EngineState (including Unity/SoC RNG cursors, serializer IDs, and hidden runtime data) is bridge-internal and may be used only for ownership-safe save/load/clone/simulation. It must never be projected into policy input. AgentObservation is the closed player-legal semantic schema. LegalActionSet contains only choices certified by SoC's authoritative validators for that exact public decision state.
17. Exact hidden-RNG replay is diagnostic evidence, not competitive search evidence. A search algorithm can become clairvoyant merely by comparing exact outcomes from the same hidden RNG cursor even when the cursor is absent from AgentObservation. Competitive/search claims therefore require separately implemented and real-game-qualified stochastic continuations or explicit chance outcomes. Until then, deterministic branch APIs must be labeled exact-replay/diagnostic and competitive search readiness must fail closed.
18. The public policy facade is `observe() -> AgentObservation`, `legal_actions() -> LegalActionSet`, and structured `step(action)`. It exposes no snapshot, restore, clone/fork, state-hash, raw-RPC, debug-info, or engine-RNG access. Those operations belong to a separate engine controller, and even its simulated outcomes must be sanitized before any policy/value callback.
19. An EngineState identity/hash must cover every state component required for exact branching, including serialized BattleState, the simulation RNG cursor, and nonserialized runtime-system state. The existing serializer hash used for stale-action control is not proof that two complete EngineStates are equal.
20. Deterministic fixture creation must use SoC's own map loaders, state factories, command validators, and battle-start mechanics inside a claimed server-only container. Fixture-owned team names, formations, hidden seeds, normal essence generation, and disabled built-in AI must be set and read back explicitly; ambient lobby users, account nicknames, debug cheats, rendered clients, or fallback armies may not influence the root. A setup-affecting debug cheat must fail the fixture probe/create transaction before a root is accepted.
21. Hidden-information safety is an end-to-end information-flow property, not a field-name blacklist. A policy/value/search result must not depend on an outcome-relevant EngineState value unavailable in AgentObservation merely because that value was omitted from the returned JSON. Such latent state must either be proven player-visible/semantically redundant for the qualified scope, resampled from an observation-consistent distribution independently of the live hidden future, or represented as an explicit qualified chance outcome. Otherwise competitive search readiness fails closed.

## Attached branching safety

- Attached branch execution is diagnostic-only and is **not** a search backend.
- A branch RPC can restore authoritative state before returning while SoC still has queued/reactive work that executes on later Unity frames. This has been observed to mutate the live battle and corrupt the renderer during multi-action sweeps.
- Never use attached branching for MCTS, rollout generation, or multi-action regression sweeps. Fail closed unless an isolated simulator owns its own battle container/runtime systems.
- Do not claim `deterministic_replay` or `search_ready` for the attached backend even when a single action reproduces hashes.

## Isolated simulation timing invariant

A CombatGod isolated server battle must not remain registered in any Unity-driven tick path. SoC's `Context.Initialize()` both registers the context as a parent `_subContext` and directly registers it with Zenject's project-level `TickableManager` via `Add(this)` / `AddLate(this)`. Simulation creation must remove all three routes (parent sub-context, normal tick, late tick), and destruction must restore them before returning the battlefield to Songs of Conquest. Between explicit simulation RPCs, authoritative state must remain byte-for-byte stable both while idle and after an action has armed reactive work. Qualification must check both idle and post-action quiescence so frame-driven state drift fails closed.


### Atomic simulation-step settling

An isolated simulation action is not complete when the top-level command method returns.
The bridge must synchronously drain simulation-local reactive work before returning a
`battle.sim.step`/`branch_step` result. Only simulation-local reactive-system tickables
may be pumped; do not advance battle AI, timers, or rendered/live contexts. A simulation
that cannot reach a stable authoritative hash within the bounded settle pass count must
fail closed rather than returning a partially settled state.

- **Diagnose unexplained simulation drift structurally.** When an isolated step returns state A and the next explicit RPC sees B, capture/diff the raw authoritative states and runtime subscriber/tickable topology before changing settling logic again.
