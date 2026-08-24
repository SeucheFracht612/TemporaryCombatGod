# Semantic content discovery

CombatGod 1.0 defines a Python/controller contract for discovering the semantic
content installed in a Songs of Conquest runtime. The reflection adapter implements
the corresponding C# endpoints by enumerating the loaded runtime; it does **not** ship
a proprietary catalog or claim that an unqualified real-game build passes every kind.
Every runtime result remains subject to the per-kind fail-closed probe below.

Discovery is outside the policy boundary. `ContentDiscoveryController`, typed source
locators, provenance and availability are privileged controller metadata. They are not
part of `AgentEnvironment`, `AgentObservation`, `LegalActionSet`, a policy/value
callback, a tensor layout or a reward contract. Nothing in this document authorizes a
controller to copy discovery metadata into policy input.

## Version 1 surface

The injected transport has three conceptual RPCs:

| RPC | Request schema | Response schema |
| --- | --- | --- |
| `battle.content.probe` | `soc-content-probe-request/1` | `soc-content-probe/2` |
| `battle.content.list` | `soc-content-list-request/1` | `soc-content-list/2` |
| `battle.content.describe` | `soc-content-describe-request/1` | `soc-content-describe/2` |

All request, response and nested shapes are closed. Missing or unknown fields,
duplicate JSON keys, non-finite numbers, unknown discriminator strings,
noncanonical ordering, inconsistent cross-record identities and stale digests fail
closed. There is no permissive `/0.x` fallback.

The type-level kinds are `faction`, `unit_definition`, `unit_variant`, `commander`,
`spell`, `troop_ability`, `battle_map_entity` and `battle_map`. They are definitions,
families, assets or source payloads, never live battle instances. Stack size, battle
troop ID, serializer ID, Unity instance ID and object pointer are not content identity.

## Semantic keys and namespace provenance

A definition is addressed by:

```text
soc-content://v1/<namespace>/<kind>/<local-name>
```

`namespace` and `local-name` are case-significant Unicode NFC strings. UTF-8 bytes
outside RFC 3986 unreserved characters are percent-encoded using uppercase hex.
Malformed UTF-8, noncanonical escapes, raw spaces/slashes, control or format
characters, empty values, `.`/`..`, leading/trailing whitespace and non-NFC aliases
are rejected. Each decoded component is limited to 512 code points; the complete
escaped key is limited to 2,048 bytes.

Version 1 has exactly these origin rules:

| Origin | Namespace rule |
| --- | --- |
| official | exactly `lavapotion.songs-of-conquest` |
| mod | exactly `mod.` plus the nonempty, case-preserved `modServiceIdentifier` |
| local editor map | exactly `combatgod.local-editor` |

`ContentProvenance` carries `origin`, `namespace` and nullable
`mod_service_identifier`. For a mod, the identifier must be present and namespace
derivation is exact string concatenation; it is not lowercased, inferred from a
display name or replaced with an add-on token. Official and local origins require a
null mod identifier.

A binding is a controller claim that this provenance was verified against the loaded
runtime. The runtime adapter must also prove that nonempty mod service identifiers
identify one mod unambiguously. If it cannot attribute an entry, it reports
`provenance_unknown` and the kind cannot be complete. There is no "probably official"
or content-profile namespace fallback. `AddonProfile` describes availability, not
origin.

## Typed source locator union

The old `engine_symbol` plus nullable scalar `engine_index` shape is not part of
`/1`. Both `ContentSourceEntry.locator` and
`ControllerContentBinding.locator` carry the same member of this closed union.

### `enum_ref`

```json
{"type":"enum_ref","engine_symbol":"SomeMember","engine_value":17}
```

Used only for `spell`, `troop_ability` and `battle_map_entity`. Symbol and signed
32-bit value form a one-to-one pair across the kind. The intended authoritative SoC
types are `SpellTypes`, `TroopAbilityType` and `BattleMapEntities`, respectively; an
adapter must verify the exact build rather than accept a coincidentally similar enum.

### `faction_ref`

```json
{"type":"faction_ref","faction_index":0,"faction_id":10,"faction_symbol":"Arleon"}
```

Used only for `faction`. It identifies one loaded `FactionManifest` entry using the
the exact non-sentinel `FactionTypes` symbol/value and its
`FactionTypesExtensions.GetFactionIndex()`/`FactionDefinition.FactionIndex`
roundtrip. `faction_id` is the unsigned 16-bit enum value accepted by
`FactionManifest.GetFactionById`; `faction_index` must retrieve the same loaded
definition through `GetFactionByIndex`. Symbol, ID and index must remain bijective.
`FactionDefinition.LanguageKey` is not a locator substitute.

### `unit_family_ref`

```json
{
  "type":"unit_family_ref",
  "faction":{"type":"faction_ref","faction_index":0,"faction_id":10,
             "faction_symbol":"Arleon"},
  "unit_index":2,
  "base_key":"FactionKey/VanillaKey"
}
```

Used only for `unit_definition`. One record means exactly one
`FactionDefinition.UnitDefinitionEntry` obtained from the owning faction and unit
index. `base_key` is exactly the non-null `Vanilla` definition's case-preserved
`IUnitDefinition.BaseKey`. It is the base family entry, not whichever troop asset is
selected for an upgrade and not a live stack.

### `troop_definition_ref`

```json
{
  "type":"troop_definition_ref",
  "family":{"type":"unit_family_ref",
            "faction":{"type":"faction_ref","faction_index":0,
                       "faction_id":10,"faction_symbol":"Arleon"},
            "unit_index":2,
            "base_key":"FactionKey/VanillaKey"},
  "upgrade_slot":"Vanilla",
  "upgrade_value":0,
  "base_key":"FactionKey/VanillaKey"
}
```

Used only for `unit_variant`. A runtime enumerates each non-null asset in the six
exact `FactionDefinition.UnitDefinitionEntry` fields: `Vanilla`, `Upgraded`,
`SuperUpgraded`, `ArcanaUpgraded`, `CreationUpgraded` and `OrderUpgraded`. The
corresponding `TroopUpgradeType` symbol and signed 32-bit value are carried together
and must be one-to-one. The outer `base_key` is exactly that slot asset's
case-preserved `IUnitDefinition.BaseKey`; the nested family `base_key` is always the
`Vanilla.BaseKey`. A complete runtime catalog requires all six direct fields to be
non-null. A missing slot makes the kind incomplete; the engine fallback from a missing
upgrade to `Vanilla` never fabricates a variant.

A `UnitDefinition.HasStatsVariant`/`StatsVariant` alternate stat block remains a
semantic property of that same troop definition. `StatsVariant` is explicitly not a
seventh `unit_variant` and is rejected as an upgrade-slot locator.

### `commander_definition`

```json
{
  "type":"commander_definition",
  "faction":{"type":"faction_ref","faction_index":0,"faction_id":10,
             "faction_symbol":"Arleon"},
  "unique_name":"Aurelian"
}
```

Used only for `commander`. It binds the owning faction entry and exact loaded
`LocalCommanderDefinition.UniqueName`. Availability and mod origin are separate
facets and do not change this identity. The runtime registry's dictionary key is
verified against the exact `WielderManifest` rule
`UniqueName.ToLower(CultureInfo.CurrentCulture)`; that lowercase lookup key is never
promoted into the locator or semantic name. The case-preserved `UniqueName` remains
the identity exposed by this contract.

### `battle_map_ref`

```json
{
  "type":"battle_map_ref",
  "source":"local_editor",
  "level_type_symbol":"Battle",
  "level_type_value":1,
  "relative_path":"MyFolder/MyMap.bytes",
  "digest_domain":"raw_source_payload_before_compatibility",
  "raw_content_sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
}
```

Used only for `battle_map`. `source` is `internal` or `local_editor`.
`level_type_symbol` and `level_type_value` identify the exact
`SongsOfConquest.Server.Adventure.Map.Provider.LevelType` member. `relative_path` is
case-preserved NFC, relative, forward-slash-separated, and has no empty, dot or parent
segments. It is the provider-relative path, not a guessed basename.

`raw_content_sha256` hashes exact source bytes before compatibility conversion,
deserialization, normalization or resave. The domain is fixed to
`raw_source_payload_before_compatibility`. This is controller-only binding metadata,
not a semantic map property or policy input. Local source maps require local-editor
provenance; internal maps cannot claim it.

## Exact semantic `local-name` roundtrip

The semantic key's `local-name` is derived from the typed locator; an adapter may not
use a load-order index, display translation or guessed asset name:

| Kind | Exact `local-name` |
| --- | --- |
| `faction` | `faction_ref.faction_symbol` |
| `commander` | `faction_symbol + "/" + unique_name` |
| `spell`, `troop_ability`, `battle_map_entity` | `enum_ref.engine_symbol` |
| `battle_map` | `level_type_symbol + "/" + relative_path` |
| `unit_definition` | `unit_family_ref.base_key` (`Vanilla.BaseKey`) |
| `unit_variant` | `troop_definition_ref.base_key` (that slot asset's `BaseKey`) |

The slash is semantic data and is percent-encoded in the URI. Every list binding is
rejected unless parsing its semantic key yields exactly the derived, case-preserved
string. For factions this completes the `FactionTypes` symbol/ID/index roundtrip; for
maps it prevents same-basename aliases across `LevelType` directories.

The controller-only CLI exposes the three discovery operations directly:

```bash
soc-rl content-probe
soc-rl content-probe faction unit_definition unit_variant
soc-rl content-list unit_variant
soc-rl content-describe 'soc-content://v1/lavapotion.songs-of-conquest/unit_variant/FACTION%2FUNIT_BASE_KEY'
```

`content-describe` should normally receive an exact `semantic_key` copied from a
`content-list` result. The placeholder above demonstrates that an embedded `/` is
encoded as the canonical uppercase `%2F`; it is not a guessed asset identifier.

For every loaded unit asset, the adapter must additionally prove all of the following:
`BaseKey == IFactionDefinition.LanguageKey + "/" + NameKeyNoPath`,
`NameKey == BaseKey + "/Name"`, and
`DescriptionKey == BaseKey + "/Description"`. Family `BaseKey` values must be globally
unique, variant `BaseKey` values must be globally unique, and the `Vanilla` variant's
`BaseKey` must equal its family locator's `base_key`. Every direct non-null slot must
be reference-identical to `IFactionLookup.GetUnit(faction_index, unit_index,
TroopUpgradeType)` and report the same `FactionIndex`/`UnitIndex`. A failed formula,
uniqueness or roundtrip makes that runtime kind incomplete with
`semantic_local_name_unproven` or `binding_roundtrip_mismatch`. `unit_index`, Unity
asset name, policy `TroopReference` text and localized display strings are never
semantic-name fallbacks. `CONTENT_STRUCTURALLY_UNSUPPORTED_KINDS` remains an empty
compatibility export; runtime evidence, not a hard-coded kind exemption, controls
completeness.

## Manifest/binding bijection and availability

`ContentSourceManifest.entries` contain only typed locators. Enum manifests accept
only `enum_ref`; registry manifests accept the other five branches:

| Kind | Source | Locator |
| --- | --- | --- |
| `faction` | registry | `faction_ref` |
| `unit_definition` | registry | `unit_family_ref` |
| `unit_variant` | registry | `troop_definition_ref` |
| `commander` | registry | `commander_definition` |
| `spell` | enum | `enum_ref` |
| `troop_ability` | enum | `enum_ref` |
| `battle_map_entity` | enum | `enum_ref` |
| `battle_map` | registry | `battle_map_ref` |

`ControllerContentBinding` has exactly four fields: semantic key, identical locator,
verified provenance and `ContentAvailability`. Availability is a controller-only facet
with `content_profile_available`, `addon_available`, `campaign_available`,
`game_config_available`, nullable `battle_fixture_usable`, nullable
`required_content_profile` and canonical `required_addons` evidence. `available` must
equal the conjunction of the four general dimensions. `battle_fixture_usable=true`
also requires general availability. Availability changes neither identity nor origin.
For commanders, the bridge derives the campaign dimension from the exact
`AddonProfile.PreventUseInOlderCampaigns` and
`IAddonManager.AllowedInCurrentCampaign(IncludedInAddon)` gate; it does not publish a
constant-positive campaign claim.

Python validates:

```text
source-manifest typed-locator set == binding typed-locator set
binding semantic-key set          == definition-summary semantic-key set
source count == binding count == definition count
```

Additional invariants prevent two faction identities from reusing an index or ID,
two enum symbols from sharing a value, two upgrade slots from occupying one family
slot, or two maps from claiming one canonical source/type/path. Missing, extra,
contradictory or duplicate records reject the entire kind. No partial
`ContentListResult` is published.

## Semantic definitions and minimum coverage

`describe` follows a complete `list`. A `SemanticContentDefinition` contains a
semantic key, localization resource keys, ordered typed properties, semantic-key
relationships and a digest. It never contains a locator, provenance, availability,
raw payload digest or runtime object identity.

Property values use a closed scalar/list envelope: boolean, lossless JSON integer,
finite binary64 number, string or semantic key. Arbitrary objects are not an escape
hatch. Property roots `addon`, `availability`, `campaign`, `engine`, `enum`,
`instance`, `provenance`, `raw`, `runtime`, `serializer` and `source` are
controller-only and rejected in semantic definitions.

A kind is not semantically complete unless every definition has this minimum:

| Kind | Localization keys | Required properties | Required relationships |
| --- | --- | --- | --- |
| `faction` | name + description | `gameplay.fully_playable:boolean` | — |
| `unit_definition` | name + description | — | `belongs_to_faction -> faction`, `has_variant -> unit_variant` |
| `unit_variant` | name + description | `combat.has_stats_variant:boolean` | `belongs_to_faction -> faction`, `belongs_to_unit_definition -> unit_definition` |
| `commander` | name + description | `gameplay.purchasable_by_ai:boolean`, `gameplay.purchasable_by_players:boolean`, `gameplay.selectable_in_level_editor:boolean`, `gameplay.show_in_codex:boolean` | `belongs_to_faction -> faction` |
| `spell` | name + description | `spell.converted_cost:integer`, `spell.lowest_tier:integer`, `spell.tier_count:integer` | — |
| `troop_ability` | name + description | `ability.can_be_aborted:boolean`, `ability.ends_turn:boolean`, `ability.movement_cost:integer`, `ability.triggers_reload:boolean` | — |
| `battle_map_entity` | name + description | `map_entity.is_visible_in_game:boolean`, `map_entity.show_description_in_minimenu:boolean` | — |
| `battle_map` | forbidden | `map.ai_players:integer`, `map.height:integer`, `map.human_players:integer`, `map.randomly_generated:boolean`, `map.width:integer` | — |

Map-authored display text is not mislabeled as a localization key, so both key fields
are null for maps. More model-neutral fields may be added inside the closed envelope;
the minimum may not be omitted. Failure is `semantic_coverage_incomplete`.

## Probe completeness

`probe` reports support/completeness independently per kind, with source type,
manifest digest and source/binding/definition counts. A complete kind requires its
fixed source type, a digest, equal counts and no failure reasons. An incomplete kind
is inspectable but `usable == false`; the controller refuses to call `list` for it.

Fail-closed reasons include `provenance_unknown`, `semantic_coverage_incomplete`,
`locator_kind_mismatch`, duplicate typed locator, missing/extra binding or definition,
manifest digest mismatch and roundtrip mismatch. One broken kind is no evidence for
another.

## Canonical ordering and digests

Text ordering is strict UTF-8 byte ordering, never locale, case-folded, process-hash
or insertion order. Manifest entries sort by the canonical bytes of the full locator.
Bindings/summaries sort by semantic key, properties by name, and relationships by
`(relation, target)`.

Digests use this prefix-free stream rather than ordinary JSON serializer output:

```text
null                 N
false                B0
true                 B1
integer i            I<byte-length(decimal(i))>:<decimal(i)>
binary64 x           F<8-byte IEEE-754 binary64, big endian>
UTF-8 string s       S<byte-length(s)>:<UTF-8 bytes of s>
array [v...]         A<item-count>:<canonical(v0)>...<canonical(vN)>
object {k:v...}      O<member-count>:K<byte-length(k)>:<UTF-8 k><canonical(v)>...
```

Object keys sort by UTF-8 bytes. Integers are limited to `[-(2^53-1), +(2^53-1)]`.
Numbers are finite and negative zero normalizes to positive binary64 zero. Payloads
are exactly `{source_type, entries}` for a manifest;
`{semantic_key, display_name_key, description_key, properties, relationships}` for a
definition; and `{runtime, kind, source_manifest, bindings, definitions}` for a
catalog.

Normative synthetic vectors in `tests/test_content_contract.py`:

| Input | SHA-256 |
| --- | --- |
| enum locators `Zeta=3`, `Äther=7` | `d232fdb24a77443a5fa3c5171840a19d22db75e0544c1d4955550faf5a39d0c6` |
| two synthetic `faction_ref` manifest entries | `b2b548cad9bc62bc44c5e1c611e0d02b382b8fb75fea92a53bf02cbc6924ea03` |
| first synthetic faction definition | `095a56d0bb352641da63fa356cc2bfdb023499e0852a6dd4a06154bc434b78ad` |
| complete two-faction catalog | `43de97b21bdec0c381639cebb59cefb674549b49e53dca19ec6b3e710db237af` |
| signed-zero definition | `74c5172dec6c2ef599be4f32f6439e289664d8cd535216a4d0010f0aa0786731` |

## Bounds and controller use

Version 1 permits at most 32,768 entries/bindings/definitions per kind, 256
properties and 256 relationships per definition, 1,024 items per property list and
4,096 characters per semantic string. The detached wire snapshot also limits data to
64 MiB, 1,000,000 nodes, depth 16, 32 object fields, 32,768 items per generic list and
64 KiB UTF-8 per string. Duplicate keys, unsafe integers, overflowing exponents,
cycles and unsupported values fail before publication. Frozen constructors enforce
the same invariants; `ContentListResult.create(...)` computes the catalog digest.

```python
from soc_rl.content import ContentDiscoveryController, ContentListResult

content = ContentDiscoveryController(bridge_client)
probe = content.probe(("faction", "spell"))
factions = content.list("faction")
if isinstance(factions, ContentListResult):
    definition = content.describe(factions.definitions[0].semantic_key)
```

The controller validates immutable request snapshots and uses a transaction epoch so
failed or reentrant refreshes cannot publish an older catalog. It owns no engine
resources and exposes no policy method.

## Runtime implementation gates

The reflection adapter now applies these gates before advertising a kind:

1. enumerate the exact loaded authoritative source;
2. build its typed locator from exact SoC members without identity-changing fallback;
3. verify official/mod/local provenance and mod-service-identifier uniqueness;
4. compute controller availability without projecting it into observations;
5. meet minimum semantics and the full locator/key/definition bijection;
6. load maps through authoritative providers and hash raw bytes before compatibility;
7. bind digests to exact game build, profile and runtime fingerprint;
8. return structured incomplete evidence for every unknown or ambiguous source; and
9. demonstrate repeatable canonical ordering and digests.

`unit_definition` and `unit_variant` may report complete only after the six non-null-slot
`UnitDefinitionEntry`/`TroopUpgradeType` bijection, exact `IFactionLookup` reference
roundtrip, BaseKey/localization formula, global uniqueness, provenance, availability
and semantic coverage gates all pass. `StatsVariant` remains a property of its owning
asset and never creates a seventh variant. A loaded mod commander makes the commander
kind incomplete because `ICommanderDefinition.IsMod` is exposed but the inspected
`IWielderManifest`/`ICommanderDefinition` surface does not provide the nonempty unique
`modServiceIdentifier` needed for namespace provenance. Other kinds are implemented,
but `complete=true` is emitted only after their exact loaded enum/manifest/provider,
availability, provenance, coverage, bijection, ordering and digest checks all pass.

The C# implementation and a successful build are not real-game qualification. Release
evidence must still exercise all supported kinds against the target SoC build and
installed profile/add-on/mod set. This document makes no fixture, simulation,
deterministic-replay, stochastic-search or competitive-readiness claim.
