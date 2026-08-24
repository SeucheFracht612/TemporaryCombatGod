# Capability contract

Current schema: `soc-capabilities/4`

The `capabilities` RPC is versioned controller metadata. It is validated before
`LiveBattleEnv.capabilities()` returns and is never part of `AgentObservation`.
Every `/4` response has a `schema` and an `adapter_profile` discriminator:

| `adapter_profile` | Producer |
| --- | --- |
| `reflection_no_battle` | Reflection adapter loaded without a bound battle |
| `reflection_live` | Reflection adapter bound to a live SoC battle |
| `unbound` | Transport-only fallback adapter |
| `fake` | Deterministic SDK/test bridge |

Each profile has an exact top-level field set. Missing and unknown fields fail
closed. `/4` defines no extension container, so adding a capability requires a
new capability schema rather than relying on an ignored field. All capability
flags are literal JSON booleans; strings and integers such as `"true"`, `1`, or
`0` are invalid. Batch limits are nonnegative integers, supported action types
are a closed profile-specific list, and every advertised observation, action,
EngineState, fixture, transition, content, and stochastic contract identifier
must equal its current public schema.

Capability names ending in `_implemented` describe installed RPC plumbing. A
productive capability without that suffix describes whether callers may use the
operation in the current runtime. Qualification fields describe independently
verified evidence. These meanings are intentionally independent: an operation
may be implemented while productive access and qualification remain false.

The `/4` safety profile fixes `agent_observation_hidden_rng=false`,
`engine_state_policy_exposed=false`, SoC-validator action authority, and exact
hidden-RNG replay semantics. It also pins opaque battle identities, controller
sessions, private decision binding, static spell/ability catalogs, and simulation
lifecycle metrics to their closed `/1` contracts. Policy actions require a private
decision lease, dynamic instance identities are opaque-only, and the policy facade
is separated from the EngineState controller. Decision tokens, controller sessions,
and exact-replay results are never policy input. Chance outcomes and stochastic
sampling are not yet real-game-qualified, so productive fair-stochastic
session/branch/continuation flags,
qualification claims, `search_ready`, and `competitive_search_ready` remain
strictly false. A future runtime that legitimately changes those safety claims
must introduce and qualify a new capability schema.

## Across-frame qualification RPC discovery

Capability `/4` advertises the four controller-only, qualification-only
frame-lease RPCs without treating them as productive simulation features. Each
operation has one exact implementation flag and separately pinned request and
response contracts:

| Operation | Implementation field | Request schema field and value | Response schema field and value |
| --- | --- | --- | --- |
| begin | `battle_sim_fair_stochastic_qualification_frame_begin_implemented` | `fair_stochastic_qualification_frame_begin_request_schema` = `soc-fair-stochastic-frame-qualification-lease-begin-request/1` | `fair_stochastic_qualification_frame_begin_response_schema` = `soc-fair-stochastic-frame-qualification-lease-begin/1` |
| check | `battle_sim_fair_stochastic_qualification_frame_check_implemented` | `fair_stochastic_qualification_frame_check_request_schema` = `soc-fair-stochastic-frame-qualification-lease-check-request/1` | `fair_stochastic_qualification_frame_check_response_schema` = `soc-fair-stochastic-frame-qualification-lease-check/1` |
| finalize | `battle_sim_fair_stochastic_qualification_frame_finalize_implemented` | `fair_stochastic_qualification_frame_finalize_request_schema` = `soc-fair-stochastic-frame-qualification-lease-finalize-request/1` | `fair_stochastic_qualification_frame_finalize_response_schema` = `soc-fair-stochastic-frame-qualification-lease-finalize/1` |
| abort | `battle_sim_fair_stochastic_qualification_frame_abort_implemented` | `fair_stochastic_qualification_frame_abort_request_schema` = `soc-fair-stochastic-frame-qualification-lease-abort-request/1` | `fair_stochastic_qualification_frame_abort_response_schema` = `soc-fair-stochastic-frame-qualification-lease-abort/1` |

Both reflection profiles report these implementation flags as `true` because
the dispatcher methods are installed; productive use still requires a bound,
qualified isolated runtime and controller authority. The transport-only
`unbound` and deterministic `fake` profiles report them as `false`. These fields
do not change `battle_sim_fair_stochastic_qualification_run`,
`fair_stochastic_probe_qualified`, `search_ready`, or
`competitive_search_ready`.

## Version history

`soc-capabilities/4` is the opaque policy-boundary cutover. It pins raw battle
observations to `soc-battle-raw/2`, policy observations to
`soc-agent-observation/2`, policy actions and legal-action sets to their `/1`
contracts, complete EngineState hashes to `/2`, sanitized transitions to `/3`,
fair qualification core reports to `/4`, and qualification run requests to `/2`.
It adds explicit schemas and fail-closed claims for opaque identity ownership,
decision leases, controller sessions, static catalogs, simulation metrics, and
the public policy/engine-controller separation. Capabilities `/1` through `/3`
are rejected rather than reinterpreted.

`soc-capabilities/3` changes
`fair_stochastic_qualification_core_report_schema` from
`soc-fair-stochastic-qualification-core-report/2` to `/3`. The core report now
separates same-RPC synchronous quiescence diagnostics from the independently
collected across-Unity-frame qualification evidence. Advertising that changed
contract through capability `/2` would silently reinterpret an already closed
schema, so both capability `/1` and `/2` are rejected rather than upgraded in
place. Capability booleans and readiness claims are unchanged.

`soc-capabilities/2` changes
`fair_stochastic_qualification_core_report_schema` from
`soc-fair-stochastic-qualification-core-report/1` to `/2`. The core report added
production-lifecycle evidence, so advertising its new contract under the old
capability schema would have silently changed `/1`. Capability `/1` is therefore
rejected rather than reinterpreted. In the current `/4` cutover, the qualification
plan remains `/1`, the fixture-bound input and run request are `/2`, and both the
raw core and separately stored Python run report are `/4`; all older variants fail
closed instead of being upgraded in place.

The fake profile proves SDK parsing and lifecycle behavior only. Its
`qualification_fixture=true`, `game_bound=false`, and fail-closed search claims
prevent it from being mistaken for real-game evidence. Likewise, reflection
capabilities never turn implementation presence into `search_ready` or
`competitive_search_ready` without the separately required qualification.

Python callers that receive capabilities outside `LiveBattleEnv` can apply the
same boundary explicitly with `soc_rl.validate_capabilities(...)`.
