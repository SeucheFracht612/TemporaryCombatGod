# Replay contracts

CombatGod has two replay formats because exact engine reproduction and portable
learning data have different trust boundaries. They are deliberately incompatible.

## Portable semantic replay

`soc-portable-semantic-replay/1` is the public policy/training artifact. It records
the complete player-legal observation before the first action and the normalized
action and sanitized transition for each step.

```python
from soc_rl import (
    PortableReplayStep,
    portable_replay_digest,
    record_portable_replay,
)

initial = env.observe()
legal = env.legal_actions()
action = choose(legal)
result = env.step(action)
step = PortableReplayStep.from_agent_step_result(result)

artifact = record_portable_replay(
    initial,
    [step],
    replay_id="episode-0001",
    fixture_id="CombatGod_Core",
)
digest = portable_replay_digest(artifact)
```

`from_agent_step_result()` accepts only the public facade's `accepted` status.
Stale, incomplete, target-resolution, and already-terminal statuses remain explicit
control flow and are never silently converted into learning transitions. A logger
already holding a nominal `SanitizedTransitionOutcome` may construct
`PortableReplayStep(observation=pre_observation, action=concrete_action,
transition=transition)` directly. The pre-observation is mandatory so every source
step is bound to the preceding portable transition rather than merely carrying a
plausible action/outcome pair.

The artifact pins all source and portable schemas. Its validator re-materializes
throwaway opaque references and runs the normal `AgentObservation`, action, and
sanitized-transition validators. This checks the semantic relationships without
putting those temporary references into the artifact.

### Episode-local identities

Opaque bridge values are never treated as stable data identities:

- team references become the semantic roles `attacker` and `defender`;
- troops become `troop:0`, `troop:1`, and so on;
- commanders become `commander:0`, `commander:1`, and so on;
- map entities become `map-entity:0`, `map-entity:1`, and so on.

Aliases are allocated from the canonical public array encounter order. New visible
entities append to the episode registry. A disappeared entity keeps its alias if it
later reappears. Allocation never sorts, compares, decodes, hashes, or otherwise
derives meaning from opaque reference text.

The result is invariant under an independently rekeyed opaque identity root: if
two trajectories have the same player-visible semantics and order, their portable
artifacts and `portable_replay_digest()` values are identical.

### Closed leakage boundary

Portable validation fails closed if any nested key or value contains:

- a decision token or controller session;
- a state hash, complete EngineState hash, state handle, or state identifier;
- a simulation or snapshot handle;
- raw RPC material;
- RNG, random-seed, debug, or diagnostics material; or
- any team, troop, commander, or map-entity opaque battle reference.

The format contains semantic SHA-256 digests of its normalized public payloads.
Those are portable content digests, not hashes of an EngineState or a bridge race
control state. Unknown fields are rejected. The old ambiguous deterministic replay
schema has no compatibility parser.

## Controller exact replay

`soc-controller-exact-replay/1` is controller-only diagnostic evidence. It captures
the complete `EngineState` hash, exact opaque action/actor references, and the
fixed-hidden-RNG transition outcome. Every artifact is marked:

```json
{
  "policy_usable": false,
  "rng_semantics": "fixed_hidden_rng_exact_replay"
}
```

Use the explicit diagnostic API only with an owned isolated simulation:

```python
from soc_rl import (
    RunMetadata,
    record_controller_exact_replay,
    verify_controller_exact_replay,
)

metadata = RunMetadata.from_runtime(
    run_id="diagnostic-001",
    environment_name="bridge-regression",
    environment_version="1",
    ping=simulation.ping(),
    seed=17,
)

artifact = record_controller_exact_replay(
    simulation,
    concrete_actions,
    replay_id="exact-core-17",
    fixture_id="CombatGod_Core",
    metadata=metadata,
)
verification = verify_controller_exact_replay(simulation, artifact)
assert verification["verified"] is True
```

Recording and verification own a temporary complete `EngineState`. They restore
the root and require positive release proof on success, mismatch, and exception.
Attached/rendered battle environments are rejected.

Exact replay is valuable for serializer, RNG, runtime-system, and deterministic
regression checks. It is not competitive search evidence: comparing actions from
the same hidden RNG cursor can reveal a future unavailable to a legitimate player.
Only separately qualified fair stochastic continuations or explicit chance outcomes
may support competitive search readiness.
