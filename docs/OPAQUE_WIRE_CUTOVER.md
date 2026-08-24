# Atomic opaque-identity wire cutover

This document records the coordinated 1.0 migration boundary now used across the
reflection bridge, fake bridge, Python validators, policy facade, artifacts,
qualification, and docs. The cutover was intentionally not backward-compatible: a
mixed integer/ref surface is invalid and old schemas fail closed.

## Version matrix

| Contract | Current cutover version |
| --- | --- |
| controller battle observation | `soc-battle/1` |
| nominal policy observation | `soc-agent-observation/2` |
| static spell catalog | `soc-spell-catalog/1` |
| static troop-ability catalog | `soc-troop-ability-catalog/1` |
| raw privileged observation | `soc-battle-raw/2` |
| action/action-set wire | `soc-actions/1` |
| factorized spell targets | `soc-spell-targets/1` |
| nominal legal action set | `soc-agent-legal-actions/1` |
| agent transition / step / episode | respective `/1` schemas |
| sanitized simulation transition | `soc-sanitized-transition-outcome/3` |
| complete EngineState hash | `soc-engine-state-hash/2` |
| isolated simulation lifecycle metrics | `soc-sim-metrics/1` |
| capability descriptor | `soc-capabilities/4` |
| fair qualification Core/Run reports | respective `/4` schemas; runner `:4` |
| fair qualification Input/RunRequest | respective `/2` schemas |

The exact-replay diagnostic schema has its own nominal diagnostic observation and
transition versions. The table describes the current coordinated contracts;
implementation flags and real-game qualification remain separate capability and
evidence questions.

## Dynamic identity mapping

Every policy-visible dynamic instance uses `soc-opaque-battle-identity/1`:

- `battle.attacking_team_id` -> `attacking_team_ref`;
- `battle.defending_team_id` -> `defending_team_ref`;
- `turn.active_team_id` / `active_troop_id` -> `active_team_ref` /
  `active_troop_ref`;
- team `id` -> `team_ref` plus exact semantic `role` (`attacker|defender`);
- troop `id`, `team_id`, and commander ownership -> `troop_ref`, `team_ref`, and
  `commander_ref` where present;
- commander `id` / `team_id` -> `commander_ref` / `team_ref`;
- initiative and cell occupancy use `troop_ref`;
- map-entity instance `id` and owner use `map_entity_ref` and `owner_team_ref`;
- winner, loser, per-team outcome and casualty ownership use team refs and roles.

All action families use the same refs. A troop action carries `troop_ref` and
`team_ref`; spell choices/actions carry `team_ref` and the acting
`commander_ref`. Attacks continue to use the semantic board target accepted by
SoC; the observation identifies any live entity at that position through
`map_entity_ref`. The bridge resolves every submitted ref privately and rejects
wrong-kind, foreign-lineage, retired, cross-fork and unavailable refs before any
value can reach a SoC request validator. SoC's validator remains authoritative
after resolution.

Static semantic identities do not become opaque. Spell IDs, troop-ability IDs,
faction/unit/upgrade identifiers, terrain, blueprints, formations, spawnpoints,
skills, bacteria, essence and scaling metadata remain semantic. Static
troop/commander fields are named `troop_definition` and `commander_definition`, and
the content locator uses the distinct `commander_definition` name. A
summon-map-entity catalog entry uses `blueprint_id`, never `map_entity_id`.

## Private decision handshake

At a nonterminal decision point with a resolved active actor, the controller
observation envelope owns a bridge-issued `DecisionToken` in its private `control`
section. The token is `null` when the battle is terminal or no active actor can be
resolved; the bridge must not invent an actor merely to issue a lease. The nominal
`AgentObservation` does not contain the field. Legal-action enumeration presents an
active token and binds the exact ordered, authoritative action set to it. The
controller retains the token while the nominal `LegalActionSet` contains only
public choices. A terminal observation instead yields the closed empty legal set
without a lease. Factorized target queries refine only a spell choice bound to the
same token. Step presents the token and one exact bound member.

`battle_identifier`, serializer/EngineState hashes, internal actor IDs, token
status and bridge diagnostics are absent from both nominal policy objects. Reset,
restore, fork, destroy, authority replacement and a completed step invalidate the
lease; EngineState snapshots never contain it. A bounded terminal ledger makes a
same-token/same-action lost-ack retry idempotent. Raw private mismatch reasons are
not forwarded to a policy. The hidden-only race handling in
`DECISION_BINDING.md` is mandatory.

The cached terminal step payload is token-free. It owns the sanitized transition
needed to replay a lost acknowledgement exactly once, but it does not create or
cache the lease for the following decision. Before the next legal-action query the
controller obtains a fresh observation lease and verifies that its public
observation agrees with the transition. Consequently, replaying an old step
acknowledgement cannot invalidate a newer in-flight decision token.

Every private handshake request is also owner-bound to an OS-CSPRNG
`controller_session` created by the low-level environment and retained across TCP
reconnects. The value is request-only and is absent from every returned controller
or policy object. Transport connection identity cannot be used for this purpose:
an acknowledgement loss may require reconnecting before the same-owner retry.

## Static catalogs and indirect information

Policy-visible spell/ability catalog digests cover only canonical static semantic
metadata. They must not contain or hash commander/troop refs, internal IDs, current
tiers, current affordability, encounter allocation order or reflection discovery
order. Dynamic spell assignment, tier, affordability and cast counters live in
the corresponding commander observation; dynamic ability activation lives in the
troop observation. Encounter-limited catalog availability may be used only when it
is a deterministic function of already visible definitions. Otherwise catalog
construction is controller-only and the policy surface fails closed.

Both `/1` catalog responses are closed, standalone semantic values: they contain
only `schema`, canonical content-derived `catalog_id`, `complete`, and their static
entry list. They contain no battle identifier, control envelope, decision token or
opaque instance ref. A spell entry keeps definition-level essence cost and an
ordered `tiers[]` list obtained from the authoritative full definition tier
collection. Commander observation carries the authoritative spellbook-order
`spells[]` records `{spell_id,current_tier,affordable}`. It must never reconstruct
the static tier list by grouping commanders' currently selected tiers.

No public digest, ordering, stale code, result classification or exception shape
may become an indirect oracle for a policy-invisible EngineState latent.

## Canonical ordering

Opaque refs and decision tokens support equality only. Never sort or tie-break by
their text, decoded bytes, generation or allocation ordinal in public code.

- teams and commanders use attacker/defender role order;
- initiative preserves SoC's authoritative queue order;
- cells preserve canonical board-coordinate order;
- actions preserve SoC producer order and use mask index only as a final local
  duplicate guard;
- troops and visible entities use player-visible structural fields, followed only
  by a bridge-private stable registry ordinal for otherwise indistinguishable
  records.

Baseline agents may use visible semantics and the received mask order. They may
not decode refs or treat them as scalar features.

## Roles, artifacts and replay

Policy/selector assignment and reward perspective are configured by
`BattleRole`, not an integer or a random ref. The first complete observation
establishes and validates a closed attacker/defender-to-`TeamRef` bijection for
that episode. Reset/new root discards it; restore within the same lineage validates
the inherited binding.

Benchmark, evaluation and fixture specifications persist roles and semantic
content locators, not battle-local refs. Ordinary policy datasets never persist
decision tokens or complete-state hashes. Diagnostic replay may retain private raw
hashes only in its controller artifact. Portable replay assigns deterministic
local aliases to opaque refs and computes semantic hashes after alias
normalization, so two independent roots with different random refs can reproduce
the same visible trajectory.

Gym/tensor adapters map refs to episode-local indices derived from the canonical
public ordering; they never decode ref payloads. The mapping is adapter state, not
a model-architecture requirement.

## Fair qualification `/4`

The coordinated `/4` contracts add:

- preregistered multi-fixture submitted/achieved action-family corpus union;
- latent-visibility-sufficiency classification for every outcome-relevant random
  or hidden runtime source in scope;
- semantic outcome normalization across independently randomized opaque-ref sets;
- registry-entry/owned-byte leak accounting across snapshot, fork, continuation,
  rollback and destruction paths; and
- negative scans proving no legacy dynamic integer field or decision/state hash
  remains in a policy artifact.

Productive fair stochastic, `search_ready`, and `competitive_search_ready` remain
false until the real installed game supplies all required multi-step, tree,
lifecycle, across-frame, action-corpus, isolation and hidden-latent evidence and an
external authority installs the exact-runtime authorization. Current schema
validation and implementation flags are not that evidence.

## Minimum cutover gates

- reject integer, boolean, malformed, wrong-kind, foreign-lineage and tombstoned
  refs before SoC validation;
- inherited refs survive snapshot/clone/restore/fair internal branches;
- independent roots differ; sibling container forks preserve inherited refs but
  derive different future refs without mutating the source EngineState;
- complete hashes change for every registry-state change and release wipes every
  owned registry snapshot;
- stale, consumed, cross-owner, cross-fork and post-restore decision tokens fail
  as structured control flow; same exact lost-ack retry executes once;
- observation/action/catalog ordering is invariant under ref-value randomization;
- role binding resets and swaps correctly;
- benchmark/evaluation/policy replay artifacts contain no refs that outlive their
  battle and no decision tokens;
- portable replay succeeds across two different opaque-ref sets;
- fair sanitization contains no raw dynamic integers or control material;
- old static `commander_ref`, summon `map_entity_id`, legacy dynamic `*_id` fields
  on observation/action/policy-artifact surfaces, and all pre-cutover schemas are
  explicitly rejected. Controller-only fixture receipts may retain explicitly
  documented engine-ID readback solely as setup evidence; it never crosses the
  policy boundary.
