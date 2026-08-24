# Private opaque battle identity registry lifecycle

`OpaqueBattleIdentityRegistry.cs` is integrated into the bridge-private complete
EngineState and authoritative battle lifecycle. The registry itself remains a
private identity/ownership component rather than a wire serializer. The coordinated
public observation/action migration that consumes its refs has also landed and is
specified separately in [`OPAQUE_WIRE_CUTOVER.md`](OPAQUE_WIRE_CUTOVER.md).

## Identity derivation

Each root registry owns a 256-bit key sampled from the operating-system CSPRNG.
The key is independent of Songs of Conquest, Unity, battle, fixture, and fair-
stochastic RNG state. Opaque refs are the first 128 bits of a domain-separated
HMAC-SHA-256 result, encoded as canonical unpadded base64url under the closed
prefixes `tm_`, `tr_`, `cmd_`, and `ent_`.

The keyed input contains the allocation domain, kind, private internal integer,
exact lowercase SHA-256 birth fingerprint, per-internal-ID generation, global
allocation ordinal, and the actually consumed collision-attempt coordinate. The
result reveals none of those semantic inputs without the private key. Collision
retry is limited to 32 attempts and fails closed.

The birth fingerprint is supplied by the authoritative server adapter. It must be
exactly 64 lowercase hexadecimal characters representing 32 SHA-256 bytes. It
identifies one object's birth, not merely its currently reused serializer integer.
Changing the fingerprint of an active binding is rejected. The adapter must first
retire the old binding; rebinding the integer then consumes a higher generation
and can never revive the retired ref.

The installed SoC runtime was inspected without launching the game. In the current
managed build, `BattleState.GenerateUniqueId()` consumes and increments the
serialized `BattleState.HighestID` cursor, while `OnBeforeSerialize()` raises that
cursor above every serialized child state. `ServerBattleTroopFacade.Create` and
`ServerMapEntityManager.CreateState` obtain newly created troop/map-entity IDs from
that provider. Team and commander battle states retain their source team/commander
IDs and are disambiguated by registry kind. Before every complete checkpoint, the
server adapter reconciles all current team, troop, commander, and map-entity states.
The fingerprint length-frames the kind, private internal ID, immutable definition
discriminators, and a runtime-shape digest covering the responsible type names,
module MVIDs, fields, methods, signatures, and metadata tokens. Missing collections,
members, definitions, duplicate IDs, or a changed supported shape fail the whole
transaction closed and restore the prior registry. Errors are generic. No
decompiled source is stored or distributed by CombatGod.

## Ownership and branching

Four independent kind states hold separate active integer-to-ref and ref-to-
integer maps. Retired refs remain tombstoned for the registry lifetime. Resolution
first validates the expected kind and exact canonical syntax, then requires an
active reverse and forward binding before returning an internal integer. Errors
are generic and never include a raw ref, internal integer, fingerprint, key, or
domain.

An authoritative live server battle owns one registry outside the disposable
reflection facade cache. Rebuilding a facade for the same BattleManager/container
authority therefore retains its refs. Positive container replacement disposes its
public complete-state handles and wipes the superseded registry; successful
BattleManager disposal does the same for every live and isolated authority. Client
facades never create or receive a registry.

`CaptureSnapshot`, snapshot `DeepClone`, registry `DeepClone`, and `Restore`
deep-copy the key, current domain, all four maps, tombstones, fingerprints, birth
domains, generations, collision attempts, allocation ordinals, and the allocation
cursor.
Disposable snapshots own their copies.

An exact `DeepClone` preserves the future allocation stream for diagnostic replay.
`ForkDescendant` instead accepts an exact 256-bit controller-private creation/
claim context and HMAC-derives a new allocation domain without mutating the parent.
The bridge supplies a unique private context for every destination container or
claim by hashing its exact destination/capability coordinates together with a fresh
256-bit OS-CSPRNG nonce. Fixtures and other independent roots receive a fresh
OS-CSPRNG registry root instead.
The same snapshot and context reproduce the same descendant, while distinct
contexts separate sibling domains. Existing bindings retain their birth domains
and refs, while future child/sibling allocations use their derived domains.
No ref is sorted or decoded to establish public order. A private stable allocation
ordinal may order controller-produced collections, but must never be serialized,
tensorized, compared as a feature, or exposed to policy/value code.

## State identity and bounds

The canonical state contribution hashes every future-affecting registry field:
the secret key, current allocation domain, allocation cursor, both active
indices for all four kinds, tombstones, birth fingerprints and domains,
generations, collision attempts, and allocation ordinals. State validation
cryptographically reconstructs every active and retired ref from those values;
syntactically valid but unrelated refs fail closed. `soc-engine-state-hash/2`
length-frames this contribution alongside serializer, Unity RNG, and nonserialized
Bacteria state. A fork therefore preserves every inherited ref but normally has a
different complete hash immediately: the child allocation domain is already future
state. Source snapshots and source hashes remain immutable.

Registry memory is explicitly bounded:

- at most 65,536 active bindings per kind;
- at most 262,144 retired tombstones per kind;
- at most 524,288 active plus retired bindings across the registry.

Allocation or retirement that would exceed a limit fails closed without evicting
history. Tombstone eviction is forbidden because it could permit identity revival
or collision reuse. Disposal uses volatile writes to wipe owned key, domain,
fingerprint, and birth-domain byte arrays as far as managed memory permits, then
clears every index. Immutable managed ref strings cannot be reliably wiped and
must not be logged.

Registry and owned Snapshot expose controller-only aggregate
`ActiveBindingCount`, `RetiredBindingCount`, `IssuedBindingCount`, and
`EstimatedOwnedBytes`. They never enumerate identities or reveal refs, integers,
kinds, fingerprints, domains, or keys. The conservative byte estimate charges a
4,096-byte base plus 2,048 bytes for every issued binding. Because issued count
includes all permanent tombstones, it also covers high-water dictionary capacity
retained after churn. `soc-sim-metrics/1`, fair checkpoint byte accounting, and
fair structural qualification include these counts/bytes and fail closed if any
owned complete-state record or authoritative simulation is missing its registry
owner. Every public, temporary, rollback, lost-publication, fair-private, destroy,
and manager-disposal path explicitly disposes its deep-owned snapshot or authority.
