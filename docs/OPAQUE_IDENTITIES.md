# Opaque dynamic battle identities

Current syntax contract: `soc-opaque-battle-identity/1`

This contract defines the syntax and nominal Python types used for dynamic objects
inside one battle. The reflection bridge, fake bridge, controller observations and
actions, policy projections, episode records, qualification artifacts, and the
complete EngineState mapping all use these references. Policy code may test them
for equality or map them through an episode-local adapter index, but must never
decode or order them as model features.

## Closed reference kinds

| Kind | Canonical prefix | Meaning |
| --- | --- | --- |
| `team_ref` | `tm_` | one dynamic battle team |
| `troop_ref` | `tr_` | one dynamic troop stack/instance |
| `commander_ref` | `cmd_` | one dynamic commander instance |
| `map_entity_ref` | `ent_` | one dynamic battle-map entity instance |

The payload after the prefix is exactly 128 bits (16 bytes) encoded as exactly 22
characters of canonical, unpadded base64url. The alphabet is `A-Z`, `a-z`, `0-9`,
`-`, and `_`; `=` padding is forbidden. For example, the fixed test bytes
`00 01 ... 0f` encode as `AAECAwQFBgcICQoLDA0ODw`, producing a syntactically
valid example such as `tr_AAECAwQFBgcICQoLDA0ODw`.

The 128-bit constant is a payload/security width, not a promise of independent
entropy in every token. The bridge registry derives the payload with a
domain-separated keyed PRF over private battle-local inputs; this does not create
128 new independent bits of entropy per reference. Generator secrecy, domain
separation, collision handling, and non-reuse are registry properties, not claims
made by this syntax validator. They are specified in
[`OPAQUE_IDENTITY_REGISTRY.md`](OPAQUE_IDENTITY_REGISTRY.md) and remain subject to
real-game lifecycle qualification.

The public validators reject non-strings (including integers and booleans), string
subclasses, the wrong kind prefix, wrong length, padding, non-base64url characters,
and encodings whose decode/re-encode roundtrip is not byte-for-byte canonical.
They do not coerce values.

## Semantics and lineage

The payload is nonsemantic. It does not encode a serializer ID, team side, owner,
board position, initiative, content index, spawn order, or any other feature. Its
lexical or decoded numeric order has no game meaning. Consumers may test exact
equality only after establishing that both references belong to the same
EngineState lineage; references from unrelated battle roots, resets, fixtures, or
lineages are not comparable.

Syntax validation alone does not prove randomness, uniqueness, existence, kind
membership in a live battle, or lineage ownership. The bridge-private
`OpaqueBattleIdentityRegistry` establishes those properties: it owns the
battle-local mapping, preserves inherited bindings across legitimate EngineState
descendants, and rejects wrong-kind, foreign, retired, or stale references at
controller boundaries. Token generation and those mappings intentionally remain
outside the public syntax object.

These references are identifiers, not ordered scalar features. This contract makes
no tensor layout, embedding, model architecture, or search-policy assumption.

## Static semantic identities stay semantic

Dynamic instance references do not replace static spell IDs, troop-ability IDs,
semantic content keys/locators, or blueprint/definition identities. Those values
continue to identify player-visible game concepts under their existing versioned
contracts.

### Static/dynamic naming separation

The coordinated wire cutover removed the former static content-locator name
`"commander_ref"`. Static content discovery now uses the object-valued
`"commander_definition"` locator, while the dynamic battle-local
`commander_ref` is always a `cmd_...` scalar. Old mixed naming and pre-cutover
schemas are rejected rather than reinterpreted.

Adding another dynamic reference kind, changing a prefix, changing payload width,
or changing canonical encoding requires a new opaque-identity schema.
