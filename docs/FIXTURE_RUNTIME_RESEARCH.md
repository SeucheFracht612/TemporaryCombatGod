# Fixture/reset runtime research notes

These interoperability notes summarize local inspection of Songs of Conquest
1.10.4 on Unity 2022.3.67f2. They do not contain game binaries, extracted assets,
or decompiled source, and they are not a support/qualification claim.

The inspected transaction is now implemented behind the closed
`battle.fixture.probe` and `battle.fixture.create` RPCs. Its capability status is
still `implementation_available_runtime_qualification_required`: source code and a
successful fake test are not real-game qualification evidence.

## Confirmed map path

The official level editor's `SerializationLevelEditorFacade` creates battle maps as
`LevelType.Battle` and saves non-internal maps through `ILocalLevelSerializer`.
`LocalLevelSerializer.List(LevelType.Battle, ...)` recursively returns authoritative
`FileSystemPath` records below the primary user's `Levels/Battle` location and applies
the game's compatibility manager when loading one. The simpler `GetFilePath` helper
flattens a supplied name to the root directory and therefore cannot address nested
editor maps; CombatGod fixtures intentionally do not use it for resolution.

The runtime `CommonLevelLoader.TryLoadLevel(string)` is the normal battle-map lookup
used by adventure battle initiation. It searches all internal battle `LevelType`s
through `IInternalLevelSerializer` and then checks the local
`LevelType.Battle` directory through `ILocalLevelSerializer`. This establishes a
real API boundary for project-authored editor maps; CombatGod does not need to parse
SoC map serialization itself.

The implementation enumerates and loads internal maps only through the internal
serializer, then hashes the resolved `TextAsset.bytes`. For `local_editor`, it first
matches the descriptor's canonical relative path against the exact recursive SoC
listing, resolves that returned `FileSystemPath`, and reads its bytes once. Both paths
hash and deserialize the same captured byte array while mirroring SoC's decompression,
JSON, metadata-path, and compatibility semantics. Both label the digest domain as raw
source payload before compatibility conversion. Runtime timing and compatibility on
the supported build remain qualification evidence to collect, not an assumption.

## Confirmed battle construction path

SoC's battleground flow creates or joins a complete `IGame`, constructs a
`BattleOnlyLobbyState`, joins two armies, computes placements against the selected
map, and then sends an `InitiateBattleCommand.Request`. The server path claims a
battlefield through `IBattleManager`, creates state through `IBattleStateFactory`,
replaces the facade state, initializes the queue/runtime systems, sends setup
responses, and transitions the client to the battle scene.

The path is not deterministic as exposed:

- `BattleOnlyLobbyStateFactory` chooses a battleground map from runtime time;
- `BattleOnlyUtility` chooses a battle location through `UnityEngine.Random`;
- `BattleState(int)` initializes `InstanceRandomSeed` from `DateTime.Now.Ticks`;
- neither `InitiateBattleCommand.Request` nor `IBattleStateFactory.Create` accepts a
  battle RNG seed parameter.

The state property is writable, and CombatGod's server-only creation transaction
sets it before `ReplaceState` and setup. Implementation is not evidence: that
ordering still must be proved in-game together with bacteria, queue, Unity RNG, and
dispatch behavior.

SoC also contains a debug `AOLoadBattleFromPredefinedState` flow, but it claims both
client and server battlefields and loads the rendered battle scene. It is therefore
incompatible with CombatGod's isolated training/reset contract.

`BattleOnlyCommanderLookup.Get(CommanderReference)` resolves the reference through
`CommanderReference.Name`, so the fixture commander name is a technical lookup key.
SoC's `BattlegroundsArmyValidator` requires every troop in one army to use the same
troop faction and enforces resource-cost ceilings, but it does not require that troop
faction to equal the lobby team's/commander's faction. The public descriptor mirrors
that shape; the runtime probe must still resolve the name uniquely, check add-on
ownership, and execute the authoritative cost validation before creation.

The normal battle-only lobby path also derives network-team names from joined-user
nickname state. That ambient value is policy-visible later as
`AgentObservation.teams[*].name`, so it is not a harmless engine detail. Fixture
schema 1 therefore owns an explicit name for each side. Creation must set and read
back those exact names without consulting a connected account or lobby nickname.

Content availability is also ambient in the installed client. Fixture schema 1
therefore binds the exact content profile and battle-mode fields. The probe must
match that profile before resolving maps/definitions, and creation must read back a
non-quick, non-replay, non-campaign `GameMode.Battle` state with the descriptor's
battle-only mode rather than inheriting a lobby choice.

The runtime's normal initiation builder performs useful authoritative setup, but it
also consults adventure/lobby state, may alter human-versus-hostile team ownership,
queues a rendered-client battle response, and conditionally fills commander essence
wallets from a debug setting. Calling that builder wholesale would therefore make a
fixture depend on unrelated process state. Schema 1 closes the ambiguity with
`execution.setup`: built-in battle AI is disabled, normal battle-start essence is
generated without a debug wallet fill, creation settles at the first externally
actionable decision, and setup-affecting debug cheats are forbidden. The inspected
army factory can otherwise replace troop movement/initiative or damage values from
ambient cheat settings, so the probe must detect those settings and reject creation
instead of silently producing a different root.

## Implemented transaction shape

The dedicated server-only transaction reuses SoC's mechanics instead of
reimplementing them:

1. Resolve the exact internal or editor map through its source-specific SoC
   serializer and verify the SHA-256 of the raw source payload before compatibility
   conversion. Capture that payload once through the serializer's own source
   authority, then apply SoC's decompression, JSON deserialization, metadata-path,
   and compatibility semantics to the same in-memory bytes. Do not reopen the path
   to construct the runtime map: a before/load/after sandwich does not prevent an
   ABA replacement. The report must state the digest domain.
2. Resolve every commander and troop reference, run SoC's battleground army
   validator, and resolve the map's real attacker/defender spawnpoint lists. Reject
   a missing, unowned, over-budget, or out-of-range reference; do not substitute a
   fallback army or placement.
3. Claim a fresh server battlefield, detach its Context from the parent and both
   project tick lists, and establish the shared-dispatch baseline before any setup
   mutation.
4. Use SoC's battle-only army/request construction and authoritative battle-state
   factory to create IDs, commanders, troops, stats, map entities, and queue state.
   Override only descriptor-owned inputs: battle location, explicit formations,
   exact visible team names, battle identifier, hidden battle seed, and disabled
   built-in AI. Set these before runtime setup and read them back afterward.
5. Run the same server-side queue initialization, position-bacteria rebuild,
   initiative sort, commander/current-troop essence generation, and battle-start
   response used by a normal battle, while deliberately omitting client/scene work,
   ambient debug essence, and adventure/lobby mutation. Drain only the isolated
   simulation's reactive systems until two clean authoritative states agree.
6. Read back battle/mode/location/seed, engine-private team IDs, names/factions,
   commander definitions, every troop definition (faction, unit, size, upgrade),
   formations, AI-off state, and normal essence. Team faction and the army's
   homogeneous troop faction are separate SoC concepts and remain separate in the
   controller-only receipt. None of those internal readback IDs enters an
   `AgentObservation`, `LegalActionSet`, or policy artifact.
7. Capture the complete EngineState root, restore the process Unity RNG and both
   dispatch queues exactly, prove the rendered source unchanged, and return only an
   owned isolated-simulation handle plus non-hidden probe evidence.

Every failure after claim must undo topology mutations, destroy/unclaim the
destination, suppress any queued responses, restore process RNG, and retain enough
structured lifecycle evidence to prove cleanup. Implementation availability alone
does not qualify this path; repeated roots, multi-step replays, failure injection,
idle/post-action drift, and structural leak counts remain mandatory real-game gates.

## Why this is create/destroy, not live reset

Calling the editor play path, `BattleOnlyUtility.StartBattle`, or the debug state
loader would mutate global game/scene/client state. Directly calling only the state
factory would omit command-driven setup and reactive lifecycle work. Neither option
meets the repository's renderer isolation, explicit ownership, tick detachment,
atomic settling, and zero-network-response invariants without a dedicated creation
transaction and real-game qualification.

The bridge therefore implements fixture reset as destroy plus create of a separately
owned server-only simulation. It never rewinds a rendered battle and never returns
hidden seeds or raw EngineState to the agent layer.

## Existing-anchor boundary and rejected menu shortcut

The safe implementation currently requires an existing server `BattleManager`
anchor. If none exists, probe/create fail closed with
`no_server_battle_manager_anchor`. Inspection found a possible internal
`GameFactory`/`NoNetGame(1)` route related to `CreateLocalGame(1)`, but the SoC game
constructor creates both client and server Contexts. It is not used here. A future
menu bootstrap would first need positive proof of no client battlefield/renderer,
no ambient `currentGame`/lobby/account dependency, complete Game/NoNet/team/Context
lifecycle cleanup, and zero shared dispatch output.

## Implemented content discovery architecture

Users do not need to reverse-engineer descriptor definition names. The versioned,
engine-controller-only content discovery API enumerates exact
runtime/profile-bound internal and local maps, their source/digest domain/hash, and
technical commander/troop definitions with availability and add-on evidence. It
rejects or omits fallbacks and remains outside `AgentEnvironment`. Use
`soc-rl content-probe`, `soc-rl content-list`, and `soc-rl content-describe`; the
closed provenance, locator, and resource contracts are documented in
[`CONTENT_DISCOVERY.md`](CONTENT_DISCOVERY.md). Discovery data must never be
projected into the policy observation merely because the engine controller can
inspect it.

## Remaining real-runtime qualification unknowns

The implementation deliberately fails closed when Reflection shapes differ. The
main unknowns are private server-response-builder resolution through Zenject,
content/add-on availability members, exact map serializer behavior on the supported
build, normal essence readback, repeated-root equality, and lifecycle/queue/tickable
leak evidence under stress. None changes `search_ready` until the full qualification
suite passes in the real game.
