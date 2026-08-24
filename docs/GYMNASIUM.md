# Optional Gymnasium adapter

`soc_rl.gymnasium_env.CombatGodGymnasiumEnv` adapts the policy-safe
`AgentEnvironment` contract to Gymnasium. Importing the module does not require
Gymnasium. Constructing the adapter does, so core CombatGod users do not acquire a
Gymnasium or NumPy dependency.

From a repository checkout, install the optional integration with:

```bash
python -m pip install -e '.[gymnasium]'
```

The public extra currently supports `gymnasium>=1.3,<2` and is exercised against
Gymnasium 1.3.0 in the release tests.

The adapter implements the current Gymnasium API:

- `reset(*, seed=None, options=None) -> (observation, info)`
- `step(action) -> (observation, reward, terminated, truncated, info)`
- the first operation in `reset` is `super().reset(seed=seed)`

These details follow Gymnasium's official [Env API][gym-env] and [custom environment
guide][gym-custom]. The authoritative dynamic mask is placed at
`info["action_mask"]`, following Gymnasium's official [action-masking
tutorial][gym-mask].

## No built-in learning architecture

The constructor requires all learning-problem choices to be injected:

| Collaborator | Required responsibility | Input it may see |
| --- | --- | --- |
| `EpisodeFactory` | create and own one episode/fixture environment | reset seed and copied options |
| `ObservationEncoder` | map semantic data into `observation_space` | `AgentObservation`, `EpisodeReferenceIndex` |
| `ActionCodec` | define the action representation and corresponding mask | `LegalActionSet`, `EpisodeReferenceIndex` |
| `RewardFunction` | define the Gym reward | accepted `TransitionRecord`, `EpisodeReferenceIndex` |
| `observation_space` + schema | validate encoded observations | encoder output |
| `action_space` + schema | validate submitted encoded actions | caller action |

Each collaborator has a required versioned `schema` such as `my-lab/encoder/1.2`;
each space has a required `observation_space_schema` or `action_space_schema` string.
The adapter records the six injected versions, its own schema, and the reference-index
schema in safe `info` metadata. It fails if a collaborator changes its schema during
an episode.

There is deliberately no default tensor layout, action enumeration, reward shaping,
model, team perspective, fixture, reset implementation, or environment backend. A
minimal factory returns an explicitly owned session:

```python
from soc_rl.agents import AgentEnvironment
from soc_rl.gymnasium_env import AgentEpisodeSession, CombatGodGymnasiumEnv


class MyEpisodeFactory:
    schema = "my-lab/battle-fixtures/1"

    def create(self, *, seed, options):
        low_level_environment, release = create_my_isolated_environment(
            seed=seed,
            options=options,
        )
        policy_environment = AgentEnvironment(
            low_level_environment,
            target_selectors=my_target_selectors(),
        )
        return AgentEpisodeSession(policy_environment, release)


env = CombatGodGymnasiumEnv(
    episode_factory=MyEpisodeFactory(),
    observation_encoder=my_versioned_encoder,
    action_codec=my_versioned_action_codec,
    reward_function=my_versioned_reward_function,
    observation_space=my_observation_space,
    action_space=my_action_space,
    observation_space_schema="my-lab/observation-space/1",
    action_space_schema="my-lab/action-space/1",
)
```

`create_my_isolated_environment`, the codecs, spaces, and target selectors in this
example are intentionally application-owned. The baseline does not choose them.

The callback signatures are strict:

```python
observation_encoder.encode(agent_observation, reference_index)
action_codec.decode(action, legal_actions, reference_index)
action_codec.action_mask(legal_actions, reference_index)
reward_function.reward(transition, reference_index)
```

There is no compatibility call with the reference index omitted. A collaborator with
an old arity fails through the generic callback-error boundary; this prevents an
experiment from silently using a different identity encoding contract.

## Episode-local opaque-reference indexes

`EpisodeReferenceIndex` (`soc-episode-reference-index/1`) gives injected codecs a
stable, zero-based integer representation for the four public opaque-reference kinds:

- `team_refs`;
- `troop_refs`;
- `commander_refs`;
- `map_entity_refs`.

Each kind has its own index domain. An index of `0` for a team and an index of `0` for
a troop are unrelated. `index_for(reference)` validates the reference kind and returns
its kind-local index; it never produces one shared cross-kind identifier.

Indexes are assigned only by first appearance in the canonical public arrays of an
`AgentObservation`: `teams`, `troops`, `commanders`, then `map_entities` within their
respective domains. The adapter does not sort opaque text, decode its payload into an
engine identifier, or infer identity from array positions outside this episode. A
reference that disappears remains at its original index. A newly visible summon or
entity is appended in its first-seen public array order. `reset()` discards the entire
mapping before the replacement episode is created.

At reset, the encoder and mask callback receive the initial index. At step time, the
decoder receives the index paired with the authoritative action set that it decodes.
After an accepted step, the reward function, successor encoder, and successor mask
receive the updated index, including retained disappeared references and newly seen
ones. The same immutable snapshot is returned as `info["reference_index"]`.
Before invoking a collaborator, the adapter verifies that the index covers every
opaque reference in that callback's observation, legal-action set, or transition. A
malformed uncovered input fails closed before policy/value code can consume it.

These integers are an encoding convenience, not engine IDs, global identities, or
portable replay aliases. They must not be compared across episodes. Applications that
persist data should persist the semantics required by their own versioned dataset
contract, not assume that episode-local indexes survive a new root.

## Policy-safe information contract

Both `reset` and successful `step` return a closed `info` object with schema
`soc-gymnasium-info/1`:

- `contract_schemas`: versions of the adapter and injected collaborators;
- `reference_index`: the immutable `EpisodeReferenceIndex` for this decision;
- `agent_observation`: an owned `AgentObservation`;
- `legal_actions`: an owned, complete `LegalActionSet`;
- `action_mask`: the injected codec's representation of that exact set;
- `transition`: an owned, sanitized accepted `TransitionRecord` (steps only).

`validate_gymnasium_info(info)` validates this closed envelope, its component
versions, observation/action contracts, terminal-mask coherence, forbidden-key
boundary, and that every opaque reference in the observation, legal choices, and
optional transition is present in the episode index. The mask's concrete dimensions
and values remain the injected codec's versioned contract because the baseline
intentionally does not assume an action layout.

There is no engine snapshot, RNG state, state hash, battle control identifier, raw RPC
response, or debug payload. The adapter also rejects those keys if an encoder or codec
attempts to put them in a mapping returned to policy code. Callbacks receive fresh
owned inputs, so mutating one cannot alter the authority snapshot retained for the
step.

Injected Python is trusted code, not a security sandbox. The guarantee is that the
adapter passes policy collaborators only the safe contracts listed above. An
application must not give its encoder, codec, or reward function an out-of-band engine
controller reference (or reuse the engine-owning factory as one of those objects). A
deployment that runs mutually untrusted agent plugins needs a separate process and
serialization boundary. Same-process code can deliberately use `inspect`, `gc`,
`sys._current_frames()`, closures, or private attributes to recover caller/controller
objects; underscores and slots are not a confidentiality mechanism. Callback failures
are converted to the versioned, generic `AgentCallbackError` only to prevent accidental
leakage through retained exception graphs and traceback locals. The adapter does not
choose a process or thread architecture on behalf of an application.

The action codec defines what a mask value means and how an action decodes. The
adapter cannot assume that actions are flat integers: a codec may use a structured,
factorized, or another Gym-compatible representation. It must derive its mask only
from the supplied `LegalActionSet`. `AgentEnvironment.step` performs the final exact
membership check against the privately retained authoritative choices.

Factorized spell targets are not flattened or guessed by this adapter. A top-level
spell choice is passed to `AgentEnvironment`, which uses the `TargetSelector` already
injected by the episode factory and checks every selected target against SoC's staged
authoritative masks.

The bridge reward stored in a transition is explicitly associated with
`transition.reward_perspective_role`, which equals the acting `transition.role`. It is
not a fixed Gym-agent perspective. The required `RewardFunction` must deliberately
preserve, flip, aggregate, or reshape that value for the experiment being implemented;
the adapter has no default interpretation.

## Failure and lifecycle semantics

An incomplete action set or normal live-state race cannot be represented as a valid
Gymnasium transition. The adapter therefore fails closed:

- an incomplete or invalid wire observation fails through the closed
  `PolicyEnvironmentError` operation boundary before the observation encoder or
  reward callback is invoked;
- reset-time mask failures raise `GymnasiumActionMaskError`;
- stale/incomplete/rejected steps raise `GymnasiumActionRejectedError` without a
  reward or transition;
- a terminal observation reached before an action is accepted is likewise a rejected
  decision point, not a fabricated terminal step;
- failure to obtain the *next* authoritative mask raises
  `GymnasiumActionMaskError`. In that special case the exception carries only the
  accepted sanitized transition and the actual injected reward already computed;
- after any such failure, `reset()` is required.

No zero reward, empty nonterminal mask, repeated observation, or synthetic truncation
is invented. Terminal transitions use the closed empty `LegalActionSet`, because the
validated terminal observation proves that no next policy decision exists.

Every factory result is an `AgentEpisodeSession` with an explicit close callback.
Replacement resets, terminal steps, adapter failures, and `close()` release it exactly
once. The factory remains responsible for the correctness and qualification of the
backend it creates.

## RNG and qualification boundary

The Gymnasium `seed` is forwarded to the episode factory and also initializes
Gymnasium's own `np_random` as required by its API. CombatGod does not equate that
integer with hidden Unity or Songs of Conquest RNG state. A factory may use it to
select a public fixture or a separately qualified stochastic continuation, but the
adapter makes no deterministic-reset, fair-sampling, search-readiness, or runtime
qualification claim.

Exact hidden-RNG replay remains diagnostic. Wrapping it in Gymnasium does not make it
a fair competitive training environment.

## Intentional limits

- Gymnasium is not added to CombatGod's core dependencies by this module.
- The adapter is not globally registered with `gymnasium.make`.
- Generic vector-environment or multiprocessing safety is not claimed; factories must
  establish their own per-worker bridge/container ownership.
- `action_space.sample()` is not automatically mask-aware for arbitrary codecs. Pass
  `info["action_mask"]` through the sampling mechanism defined by the chosen codec and
  space.
- Gymnasium's environment checker may sample unmasked actions. CombatGod rejects an
  encoded action that does not select an authoritative choice instead of assigning an
  invented illegal-action penalty.

[gym-env]: https://gymnasium.farama.org/api/env/
[gym-custom]: https://gymnasium.farama.org/main/introduction/create_custom_env/
[gym-mask]: https://gymnasium.farama.org/tutorials/training_agents/action_masking_taxi/
