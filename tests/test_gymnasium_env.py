from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from types import TracebackType
from typing import Any

import pytest

import soc_rl.gymnasium_env as gymnasium_env_module
from soc_rl.agents import (
    AgentCallbackError,
    AgentEnvironment,
    AgentStepResult,
    LegalActionSet,
    PolicyEnvironmentError,
    TransitionRecord,
)
from soc_rl.env import BattleEnv
from soc_rl.fake_bridge import FakeBridgeState
from soc_rl.gymnasium_env import (
    EPISODE_REFERENCE_INDEX_SCHEMA,
    GYMNASIUM_ADAPTER_SCHEMA,
    GYMNASIUM_INFO_SCHEMA,
    AgentEpisodeSession,
    CombatGodGymnasiumEnv,
    EpisodeReferenceIndex,
    GymnasiumActionMaskError,
    GymnasiumActionRejectedError,
    GymnasiumDependencyError,
    GymnasiumResetRequiredError,
    validate_gymnasium_info,
)

_HOSTILE_GYM_CALLBACK_SECRET = "gym-callback-controller-secret-61af04"
_ENTITY_REF_SECOND = "ent_AAAAAAAAAAAAAAAAAAAAAg"
_ENTITY_REF_FIRST = "ent_AAAAAAAAAAAAAAAAAAAAAQ"
_ENTITY_REF_SUMMONED = "ent_AAAAAAAAAAAAAAAAAAAAAw"
_ENTITY_REF_NEXT_EPISODE = "ent_AAAAAAAAAAAAAAAAAAAABA"
_UNINDEXED_TROOP_REF = "tr_AAAAAAAAAAAAAAAAAAAABQ"


def _assert_secret_unreachable(error: BaseException) -> None:
    pending: list[Any] = [error]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        if value is None or id(value) in seen:
            continue
        seen.add(id(value))
        assert _HOSTILE_GYM_CALLBACK_SECRET not in repr(value)
        if isinstance(value, str):
            assert _HOSTILE_GYM_CALLBACK_SECRET not in value
        elif isinstance(value, BaseException):
            pending.extend(value.args)
            pending.extend(vars(value).values())
            pending.extend((value.__cause__, value.__context__, value.__traceback__))
            if isinstance(value, BaseExceptionGroup):
                pending.extend(value.exceptions)
        elif isinstance(value, TracebackType):
            pending.append(value.tb_next)
            pending.extend(value.tb_frame.f_locals.values())
        elif isinstance(value, Mapping):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (list, tuple, set, frozenset)):
            pending.extend(value)


class _DirectClient:
    def __init__(self, state: FakeBridgeState | None = None) -> None:
        self.state = state or FakeBridgeState()

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return self.state.call(method, dict(params or {}))

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        # The in-process fake is the test transport. BattleEnv still exercises the
        # production-only private RPC surface for controller sessions and decision
        # leases; the Gym adapter and its callbacks never receive either value.
        assert sensitive_fields
        return self.state.call(method, deepcopy(dict(params)))


def _agent_environment(*, selectors=None) -> AgentEnvironment:
    return AgentEnvironment(
        BattleEnv(_DirectClient()),  # type: ignore[arg-type]
        target_selectors=selectors or {},
    )


def test_episode_session_owns_cleanup_without_importing_gymnasium() -> None:
    closes: list[str] = []
    session = AgentEpisodeSession(
        _agent_environment(),
        close_callback=lambda: closes.append("closed"),
    )

    session.close()
    session.close()

    assert session.closed is True
    assert closes == ["closed"]


def test_episode_session_rejects_a_low_level_or_duck_typed_environment() -> None:
    with pytest.raises(TypeError, match="AgentEnvironment"):
        AgentEpisodeSession(object(), lambda: None)  # type: ignore[arg-type]


def test_episode_session_cleanup_can_be_retried_after_a_callback_failure() -> None:
    attempts = 0

    def close() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary cleanup failure")

    session = AgentEpisodeSession(_agent_environment(), close)

    with pytest.raises(RuntimeError, match="temporary cleanup failure"):
        session.close()
    assert session.closed is False

    session.close()
    assert session.closed is True
    assert attempts == 2


def test_optional_dependency_fails_only_when_adapter_is_constructed(
    monkeypatch,
) -> None:
    monkeypatch.setattr(gymnasium_env_module, "_gymnasium", None)
    monkeypatch.setattr(
        gymnasium_env_module,
        "_GYMNASIUM_IMPORT_ERROR",
        ImportError("simulated optional dependency absence"),
    )
    with pytest.raises(GymnasiumDependencyError, match="optional 'gymnasium'"):
        CombatGodGymnasiumEnv(
            episode_factory=object(),
            observation_encoder=object(),
            action_codec=object(),
            reward_function=object(),
            observation_space=object(),
            action_space=object(),
            observation_space_schema="tests-observation-space/1",
            action_space_schema="tests-action-space/1",
        )


@pytest.fixture
def gym_modules():
    gymnasium = pytest.importorskip("gymnasium")
    numpy = pytest.importorskip("numpy")
    return gymnasium, numpy


class _RecordingTargetSelector:
    def __init__(self) -> None:
        self.calls = 0

    def select_target(self, observation, spell_choice, target_options):
        assert "control" not in observation
        assert not hasattr(target_options, "raw")
        assert not hasattr(target_options, "state_hash")
        self.calls += 1
        return deepcopy(target_options.options[0])


class _Factory:
    schema = "tests-agent-episode-factory/1"

    def __init__(self) -> None:
        self.calls: list[tuple[int | None, dict[str, Any]]] = []
        self.sessions: list[AgentEpisodeSession] = []
        self.environments: list[AgentEnvironment] = []
        self.close_counts: list[int] = []
        self.selectors: list[_RecordingTargetSelector] = []
        self.configure = None

    def create(self, *, seed, options):
        self.calls.append((seed, deepcopy(dict(options))))
        # Prove reset() did not pass through the caller-owned options object.
        options.setdefault("factory_mutation", True)
        first = _RecordingTargetSelector()
        second = _RecordingTargetSelector()
        environment = _agent_environment(
            selectors={"attacker": first, "defender": second}
        )
        if self.configure is not None:
            self.configure(environment)
        close_index = len(self.close_counts)
        self.close_counts.append(0)

        def close() -> None:
            self.close_counts[close_index] += 1

        session = AgentEpisodeSession(environment, close)
        self.sessions.append(session)
        self.environments.append(environment)
        self.selectors.extend((first, second))
        return session


class _ObservationEncoder:
    schema = "tests-semantic-observation-vector/2.1"

    def __init__(self, numpy) -> None:
        self.numpy = numpy
        self.seen: list[dict[str, Any]] = []
        self.reference_indexes: list[EpisodeReferenceIndex] = []

    def encode(self, observation, reference_index):
        assert "control" not in observation
        assert "rng_state" not in observation
        assert isinstance(reference_index, EpisodeReferenceIndex)
        for team in observation["teams"]:
            assert reference_index.index_for(team["team_ref"]) in (0, 1)
        self.seen.append(deepcopy(observation))
        self.reference_indexes.append(reference_index)
        return self.numpy.asarray(
            [
                observation["turn"]["round"],
                int(observation["result"]["terminal"]),
            ],
            dtype=self.numpy.int64,
        )


class _IndexCodec:
    schema = "tests-authoritative-decision-index/3"

    def __init__(self, numpy, capacity: int = 16) -> None:
        self.numpy = numpy
        self.capacity = capacity
        self.decode_calls = 0
        self.mask_calls = 0
        self.decode_reference_indexes: list[EpisodeReferenceIndex] = []
        self.mask_reference_indexes: list[EpisodeReferenceIndex] = []

    def decode(self, action, legal_actions, reference_index):
        assert isinstance(legal_actions, LegalActionSet)
        assert not hasattr(legal_actions, "raw")
        assert not hasattr(legal_actions, "state_hash")
        assert isinstance(reference_index, EpisodeReferenceIndex)
        self.decode_calls += 1
        self.decode_reference_indexes.append(reference_index)
        index = int(action)
        if index < 0 or index >= len(legal_actions.decisions):
            raise ValueError("encoded action does not select a legal decision")
        return deepcopy(legal_actions.decisions[index])

    def action_mask(self, legal_actions, reference_index):
        assert isinstance(legal_actions, LegalActionSet)
        assert isinstance(reference_index, EpisodeReferenceIndex)
        self.mask_calls += 1
        self.mask_reference_indexes.append(reference_index)
        mask = self.numpy.zeros(self.capacity, dtype=self.numpy.int8)
        mask[: len(legal_actions.decisions)] = 1
        return mask


class _RewardFunction:
    schema = "tests-transition-reward/4"

    def __init__(self) -> None:
        self.calls = []
        self.reference_indexes: list[EpisodeReferenceIndex] = []

    def reward(self, transition, reference_index):
        assert "control" not in transition.observation
        assert "control" not in transition.next_observation
        assert not hasattr(transition, "info")
        assert isinstance(reference_index, EpisodeReferenceIndex)
        self.calls.append(deepcopy(transition))
        self.reference_indexes.append(reference_index)
        return transition.reward + 7.5


def _adapter(gym_modules, *, factory=None, codec=None, reward=None, encoder=None):
    gymnasium, numpy = gym_modules
    factory = factory or _Factory()
    codec = codec or _IndexCodec(numpy)
    reward = reward or _RewardFunction()
    encoder = encoder or _ObservationEncoder(numpy)
    adapter = CombatGodGymnasiumEnv(
        episode_factory=factory,
        observation_encoder=encoder,
        action_codec=codec,
        reward_function=reward,
        observation_space=gymnasium.spaces.Box(
            low=numpy.asarray([0, 0], dtype=numpy.int64),
            high=numpy.asarray([10_000, 1], dtype=numpy.int64),
            dtype=numpy.int64,
        ),
        action_space=gymnasium.spaces.Discrete(codec.capacity),
        observation_space_schema="tests-observation-space/1",
        action_space_schema="tests-action-space/1",
    )
    return adapter, factory, codec, reward, encoder


def _observation_with_map_entity_order(
    observation: Mapping[str, Any],
    references: tuple[str, ...],
) -> dict[str, Any]:
    """Rebuild visible map-entity geometry in an explicit public array order."""

    updated = deepcopy(dict(observation))
    template = deepcopy(updated["map_entities"][0])
    updated["map_entities"] = []
    cells = {
        (cell["position"]["x"], cell["position"]["y"]): cell
        for cell in updated["board"]["cells"]
    }
    for cell in cells.values():
        cell["map_entity_refs"] = []
        cell["blocking_map_entity_refs"] = []
        cell["interaction_map_entity_refs"] = []

    for reference in references:
        entity = deepcopy(template)
        entity["map_entity_ref"] = reference
        updated["map_entities"].append(entity)

        visible_points = {
            (entity["position"]["x"], entity["position"]["y"]),
            *((point["x"], point["y"]) for point in entity["blocking"]["points"]),
            *((point["x"], point["y"]) for point in entity["interaction_points"]),
        }
        for point in visible_points:
            cells[point]["map_entity_refs"].append(reference)
        for point in entity["blocking"]["points"]:
            cells[(point["x"], point["y"])]["blocking_map_entity_refs"].append(
                reference
            )
        for point in entity["interaction_points"]:
            cells[(point["x"], point["y"])]["interaction_map_entity_refs"].append(
                reference
            )
    return updated


def _configure_scripted_reference_episode(
    environment: AgentEnvironment,
    *,
    initial_map_entity_refs: tuple[str, ...],
    next_map_entity_refs: tuple[str, ...],
) -> None:
    root = environment.observe()
    legal_actions = environment.legal_actions()
    initial = _observation_with_map_entity_order(root, initial_map_entity_refs)
    successor = _observation_with_map_entity_order(root, next_map_entity_refs)
    decision = deepcopy(legal_actions.actions[0])
    active_team_ref = initial["turn"]["active_team_ref"]
    active_troop_ref = initial["turn"]["active_troop_ref"]
    assert active_team_ref is not None
    assert active_troop_ref is not None
    role = next(
        team["role"] for team in initial["teams"] if team["team_ref"] == active_team_ref
    )
    transition = TransitionRecord(
        index=0,
        role=role,
        team_ref=active_team_ref,
        troop_ref=active_troop_ref,
        reward_perspective_role=role,
        observation=initial,
        legal_actions=legal_actions,
        decision=decision,
        action=decision,
        target_selections=(),
        reward=0.0,
        next_observation=successor,
        terminated=False,
        truncated=False,
    )
    accepted = AgentStepResult(
        status="accepted",
        observation=successor,
        transition=transition,
        reward_perspective_role=role,
    )
    environment.observe = lambda: deepcopy(initial)
    environment.legal_actions = lambda: deepcopy(legal_actions)
    environment.step = lambda _action: deepcopy(accepted)


def _assert_policy_safe(value: Any) -> None:
    forbidden = {
        "battle_identifier",
        "control",
        "engine_state",
        "engine_state_hash",
        "raw",
        "rng",
        "rng_state",
        "state_hash",
    }
    if isinstance(value, dict):
        assert forbidden.isdisjoint(
            key.lower() for key in value if isinstance(key, str)
        )
        for child in value.values():
            _assert_policy_safe(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _assert_policy_safe(child)
    elif isinstance(value, LegalActionSet):
        _assert_policy_safe(value.actions)
        _assert_policy_safe(value.spell_actions)


def test_reset_and_step_follow_modern_gym_api_with_injected_contracts(
    gym_modules,
) -> None:
    adapter, factory, codec, reward, encoder = _adapter(gym_modules)
    options = {"fixture": {"id": "public-test"}}

    observation, info = adapter.reset(seed=43, options=options)

    assert adapter.observation_space.contains(observation)
    assert info["schema"] == GYMNASIUM_INFO_SCHEMA
    assert info["contract_schemas"] == {
        "adapter": GYMNASIUM_ADAPTER_SCHEMA,
        "reference_index": EPISODE_REFERENCE_INDEX_SCHEMA,
        "episode_factory": factory.schema,
        "observation_encoder": encoder.schema,
        "action_codec": codec.schema,
        "reward_function": reward.schema,
        "observation_space": "tests-observation-space/1",
        "action_space": "tests-action-space/1",
    }
    assert info["legal_actions"].complete is True
    assert isinstance(info["reference_index"], EpisodeReferenceIndex)
    assert int(info["action_mask"].sum()) == len(info["legal_actions"].decisions)
    assert "transition" not in info
    assert options == {"fixture": {"id": "public-test"}}
    assert factory.calls == [(43, options)]
    validate_gymnasium_info(info)
    _assert_policy_safe(info)

    next_observation, shaped, terminated, truncated, next_info = adapter.step(0)

    assert adapter.observation_space.contains(next_observation)
    assert shaped == 7.5
    assert terminated is False
    assert truncated is False
    assert len(reward.calls) == 1
    assert next_info["transition"].reward == 0.0
    assert next_info["transition"].next_observation == next_info["agent_observation"]
    assert int(next_info["action_mask"].sum()) == len(
        next_info["legal_actions"].decisions
    )
    assert codec.decode_calls == 1
    validate_gymnasium_info(next_info)
    _assert_policy_safe(next_info)
    for forbidden_method in (
        "snapshot",
        "restore",
        "clone",
        "fork",
        "state_hash",
        "observe_raw",
    ):
        assert not hasattr(adapter, forbidden_method)

    adapter.close()
    assert factory.close_counts == [1]

    malformed = deepcopy(next_info)
    malformed["state_hash"] = "forbidden"
    with pytest.raises(ValueError, match="closed schema"):
        validate_gymnasium_info(malformed)

    class ExtendedReferenceIndex(EpisodeReferenceIndex):
        pass

    extended = ExtendedReferenceIndex(
        team_refs=next_info["reference_index"].team_refs,
        troop_refs=next_info["reference_index"].troop_refs,
        commander_refs=next_info["reference_index"].commander_refs,
        map_entity_refs=next_info["reference_index"].map_entity_refs,
    )
    object.__setattr__(extended, "engine_state", "forbidden")
    malformed_reference_index = deepcopy(next_info)
    malformed_reference_index["reference_index"] = extended
    with pytest.raises(TypeError, match="EpisodeReferenceIndex"):
        validate_gymnasium_info(malformed_reference_index)

    malformed_transition = deepcopy(next_info)
    malformed_transition["transition"].action["engine_hint"] = "forbidden"
    with pytest.raises(ValueError, match="unknown"):
        validate_gymnasium_info(malformed_transition)


def test_reference_indexes_follow_public_order_survive_churn_and_reset(
    gym_modules,
) -> None:
    factory = _Factory()
    episode = 0

    def configure(environment: AgentEnvironment) -> None:
        nonlocal episode
        if episode == 0:
            _configure_scripted_reference_episode(
                environment,
                # This is deliberately the reverse of lexical order and of the
                # integers represented by these test-only payload bytes.
                initial_map_entity_refs=(
                    _ENTITY_REF_SECOND,
                    _ENTITY_REF_FIRST,
                ),
                # The first entity disappears; a new visible entity is encountered
                # before the retained one in the successor's canonical array.
                next_map_entity_refs=(
                    _ENTITY_REF_SUMMONED,
                    _ENTITY_REF_FIRST,
                ),
            )
        else:
            _configure_scripted_reference_episode(
                environment,
                initial_map_entity_refs=(_ENTITY_REF_NEXT_EPISODE,),
                next_map_entity_refs=(_ENTITY_REF_NEXT_EPISODE,),
            )
        episode += 1

    factory.configure = configure
    adapter, _, codec, reward, encoder = _adapter(
        gym_modules,
        factory=factory,
    )

    _, initial_info = adapter.reset()
    initial_index = initial_info["reference_index"]
    initial_observation = initial_info["agent_observation"]

    assert initial_index.team_refs == tuple(
        team["team_ref"] for team in initial_observation["teams"]
    )
    assert initial_index.troop_refs == tuple(
        troop["troop_ref"] for troop in initial_observation["troops"]
    )
    assert initial_index.commander_refs == tuple(
        commander["commander_ref"] for commander in initial_observation["commanders"]
    )
    assert initial_index.map_entity_refs == (
        _ENTITY_REF_SECOND,
        _ENTITY_REF_FIRST,
    )
    assert initial_index.map_entity_refs != tuple(sorted(initial_index.map_entity_refs))
    assert initial_index.index_for(_ENTITY_REF_SECOND) == 0
    assert initial_index.index_for(_ENTITY_REF_FIRST) == 1
    assert _ENTITY_REF_SECOND not in repr(initial_index)
    assert encoder.reference_indexes[-1] is initial_index
    assert codec.mask_reference_indexes[-1] is initial_index

    _, _, terminated, truncated, successor_info = adapter.step(0)
    successor_index = successor_info["reference_index"]

    assert terminated is False
    assert truncated is False
    assert (
        successor_info["agent_observation"]["map_entities"][0]["map_entity_ref"]
        == _ENTITY_REF_SUMMONED
    )
    assert successor_index.map_entity_refs == (
        _ENTITY_REF_SECOND,
        _ENTITY_REF_FIRST,
        _ENTITY_REF_SUMMONED,
    )
    # Disappearance never renumbers an old reference, and a summon is appended in
    # first-seen public order instead of being sorted by its opaque text/payload.
    assert successor_index.index_for(_ENTITY_REF_SECOND) == 0
    assert successor_index.index_for(_ENTITY_REF_FIRST) == 1
    assert successor_index.index_for(_ENTITY_REF_SUMMONED) == 2
    assert codec.decode_reference_indexes[-1] == initial_index
    assert reward.reference_indexes[-1] is successor_index
    assert encoder.reference_indexes[-1] is successor_index
    assert codec.mask_reference_indexes[-1] is successor_index
    validate_gymnasium_info(successor_info)

    _, reset_info = adapter.reset()
    reset_index = reset_info["reference_index"]

    assert reset_index.map_entity_refs == (_ENTITY_REF_NEXT_EPISODE,)
    for prior_reference in (
        _ENTITY_REF_SECOND,
        _ENTITY_REF_FIRST,
        _ENTITY_REF_SUMMONED,
    ):
        with pytest.raises(KeyError, match="not indexed"):
            reset_index.index_for(prior_reference)
    assert encoder.reference_indexes[-1] is reset_index
    assert codec.mask_reference_indexes[-1] is reset_index
    adapter.close()


def test_reference_index_is_required_by_injected_callback_contracts(
    gym_modules,
) -> None:
    _, numpy = gym_modules

    class LegacyOneArgumentEncoder:
        schema = "tests-legacy-one-argument-encoder/1"

        def encode(self, observation):
            return numpy.asarray(
                [observation["turn"]["round"], 0],
                dtype=numpy.int64,
            )

    factory = _Factory()
    adapter, _, _, _, _ = _adapter(
        gym_modules,
        factory=factory,
        encoder=LegacyOneArgumentEncoder(),
    )

    with pytest.raises(AgentCallbackError) as caught:
        adapter.reset()

    assert caught.value.callback_kind == "observation_encoder"
    assert factory.close_counts == [1]


def test_unindexed_legal_reference_is_rejected_before_mask_callback(
    gym_modules,
) -> None:
    factory = _Factory()

    def configure(environment: AgentEnvironment) -> None:
        observation = environment.observe()
        original = environment.legal_actions()
        malformed_actions = [deepcopy(action) for action in original.actions]
        malformed_actions[0]["troop_ref"] = _UNINDEXED_TROOP_REF
        malformed = LegalActionSet(
            actions=malformed_actions,
            spell_actions=original.spell_actions,
        )
        environment.observe = lambda: deepcopy(observation)
        environment.legal_actions = lambda: deepcopy(malformed)

    factory.configure = configure
    adapter, _, codec, reward, encoder = _adapter(
        gym_modules,
        factory=factory,
    )

    with pytest.raises(ValueError, match="unindexed opaque reference"):
        adapter.reset()

    # The safe observation can be encoded, but no policy callback receives the
    # malformed LegalActionSet or a reference index that does not cover its inputs.
    assert len(encoder.seen) == 1
    assert codec.mask_calls == 0
    assert reward.calls == []
    assert factory.close_counts == [1]


def test_observation_encoder_failure_is_redacted_and_closes_episode(
    gym_modules,
) -> None:
    _, numpy = gym_modules

    class RetainingEncoder(_ObservationEncoder):
        retained: BaseException | None = None

        def encode(self, observation, reference_index):
            try:
                raise RuntimeError(_HOSTILE_GYM_CALLBACK_SECRET)
            except BaseException as error:
                self.retained = error
                raise

    factory = _Factory()
    encoder = RetainingEncoder(numpy)
    adapter, _, _, _, _ = _adapter(gym_modules, factory=factory, encoder=encoder)

    with pytest.raises(AgentCallbackError) as caught:
        adapter.reset()

    assert caught.value.callback_kind == "observation_encoder"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert encoder.retained is not None
    _assert_secret_unreachable(caught.value)
    _assert_secret_unreachable(encoder.retained)
    assert factory.close_counts == [1]


def test_action_codec_failure_is_redacted_and_closes_active_episode(
    gym_modules,
) -> None:
    _, numpy = gym_modules

    class RetainingCodec(_IndexCodec):
        retained: BaseException | None = None

        def decode(self, action, legal_actions, reference_index):
            try:
                raise RuntimeError(_HOSTILE_GYM_CALLBACK_SECRET)
            except BaseException as error:
                self.retained = error
                raise

    factory = _Factory()
    codec = RetainingCodec(numpy)
    adapter, _, _, _, _ = _adapter(gym_modules, factory=factory, codec=codec)
    adapter.reset()

    with pytest.raises(AgentCallbackError) as caught:
        adapter.step(0)

    assert caught.value.callback_kind == "action_codec_decode"
    assert codec.retained is not None
    _assert_secret_unreachable(caught.value)
    _assert_secret_unreachable(codec.retained)
    assert factory.close_counts == [1]


def test_reward_callback_failure_is_redacted_and_closes_active_episode(
    gym_modules,
) -> None:
    class RetainingReward(_RewardFunction):
        retained: BaseException | None = None

        def reward(self, transition, reference_index):
            try:
                raise RuntimeError(_HOSTILE_GYM_CALLBACK_SECRET)
            except BaseException as error:
                self.retained = error
                raise

    factory = _Factory()
    reward = RetainingReward()
    adapter, _, _, _, _ = _adapter(gym_modules, factory=factory, reward=reward)
    adapter.reset()

    with pytest.raises(AgentCallbackError) as caught:
        adapter.step(0)

    assert caught.value.callback_kind == "reward_function"
    assert reward.retained is not None
    _assert_secret_unreachable(caught.value)
    _assert_secret_unreachable(reward.retained)
    assert factory.close_counts == [1]


def test_factorized_spell_is_resolved_only_by_injected_agent_target_selector(
    gym_modules,
) -> None:
    adapter, factory, _, _, _ = _adapter(gym_modules)
    _, info = adapter.reset()
    spell_index = len(info["legal_actions"].actions)

    _, _, terminated, truncated, next_info = adapter.step(spell_index)

    transition = next_info["transition"]
    assert transition.decision["type"] == "cast_spell_choice"
    assert transition.action["type"] == "cast_spell"
    assert len(transition.target_selections) == 2
    assert factory.selectors[0].calls == 2
    assert terminated is False
    assert truncated is False


def test_reset_replaces_and_closes_the_previous_owned_episode(gym_modules) -> None:
    adapter, factory, _, _, _ = _adapter(gym_modules)

    adapter.reset(seed=1)
    adapter.reset(seed=2)
    adapter.close()

    assert [seed for seed, _ in factory.calls] == [1, 2]
    assert factory.close_counts == [1, 1]


def test_failed_replacement_cleanup_blocks_steps_and_remains_retryable(
    gym_modules,
) -> None:
    adapter, factory, _, _, _ = _adapter(gym_modules)
    adapter.reset()
    attempts = 0

    def close() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("cleanup temporarily unavailable")

    factory.sessions[0].close_callback = close

    with pytest.raises(RuntimeError, match="cleanup temporarily unavailable"):
        adapter.reset()
    assert factory.sessions[0].closed is False
    with pytest.raises(GymnasiumResetRequiredError):
        adapter.step(0)

    adapter.close()
    assert attempts == 2
    assert factory.sessions[0].closed is True


def test_incomplete_reset_mask_raises_structured_error_and_closes(gym_modules) -> None:
    factory = _Factory()

    def configure(environment):
        environment.legal_actions = lambda: LegalActionSet(
            actions=(),
            spell_actions=(),
            complete=False,
            incomplete_reasons=("spell_metadata_unavailable",),
        )

    factory.configure = configure
    adapter, _, _, reward, _ = _adapter(gym_modules, factory=factory)

    with pytest.raises(GymnasiumActionMaskError) as caught:
        adapter.reset()

    assert caught.value.phase == "reset"
    assert caught.value.reasons == ("spell_metadata_unavailable",)
    assert caught.value.transition is None
    assert caught.value.reward is None
    assert reward.calls == []
    assert factory.close_counts == [1]


def test_partial_reset_observation_calls_no_policy_or_value_collaborator(
    gym_modules,
) -> None:
    factory = _Factory()

    def configure(environment):
        low_level = environment._environment
        original_observe = low_level.observe

        def partial_observe():
            observation = original_observe()
            observation["completeness"]["terrain"] = "partial"
            observation["completeness"]["missing"] = ["terrain_layers"]
            return observation

        low_level.observe = partial_observe

    factory.configure = configure
    adapter, _, codec, reward, encoder = _adapter(gym_modules, factory=factory)

    with pytest.raises(PolicyEnvironmentError) as caught:
        adapter.reset()

    assert caught.value.operation == "observe"
    assert encoder.seen == []
    assert reward.calls == []
    assert codec.mask_calls == 0
    assert factory.selectors[0].calls == 0
    assert factory.selectors[1].calls == 0
    assert factory.close_counts == [1]


def test_rejected_agent_step_has_no_gym_reward_or_transition(gym_modules) -> None:
    adapter, factory, _, reward, _ = _adapter(gym_modules)
    _, info = adapter.reset()
    observation = deepcopy(info["agent_observation"])

    factory.environments[0].step = lambda action: AgentStepResult(
        status="incomplete_spell_targets",
        observation=observation,
        detail="authoritative target mask incomplete",
    )

    with pytest.raises(GymnasiumActionRejectedError) as caught:
        adapter.step(0)

    assert caught.value.status == "incomplete_spell_targets"
    assert caught.value.detail == "authoritative target mask incomplete"
    assert not hasattr(caught.value, "transition")
    assert not hasattr(caught.value, "reward")
    assert reward.calls == []
    assert factory.close_counts == [1]
    with pytest.raises(GymnasiumResetRequiredError):
        adapter.step(0)


def test_next_mask_failure_preserves_only_the_real_sanitized_transition(
    gym_modules,
) -> None:
    factory = _Factory()

    def configure(environment):
        original = environment.legal_actions
        calls = 0

        def legal_actions():
            nonlocal calls
            calls += 1
            if calls == 1:
                return original()
            return LegalActionSet(
                actions=(),
                spell_actions=(),
                complete=False,
                incomplete_reasons=("decision_point_stale",),
            )

        environment.legal_actions = legal_actions

    factory.configure = configure
    adapter, _, _, reward, _ = _adapter(gym_modules, factory=factory)
    adapter.reset()

    with pytest.raises(GymnasiumActionMaskError) as caught:
        adapter.step(0)

    assert caught.value.phase == "step"
    assert caught.value.reasons == ("decision_point_stale",)
    assert caught.value.transition is not None
    assert caught.value.transition.reward == 0.0
    assert caught.value.reward == 7.5
    assert "control" not in caught.value.transition.observation
    assert len(reward.calls) == 1
    assert factory.close_counts == [1]


def test_terminal_step_has_codec_defined_empty_mask_and_requires_reset(
    gym_modules,
) -> None:
    adapter, factory, _, _, _ = _adapter(gym_modules)
    _, info = adapter.reset()

    for _ in range(10):
        spell_index = len(info["legal_actions"].actions)
        _, _, terminated, truncated, info = adapter.step(spell_index)
        if terminated or truncated:
            break

    assert terminated is True
    assert truncated is False
    assert info["legal_actions"].decisions == ()
    assert int(info["action_mask"].sum()) == 0
    assert factory.close_counts == [1]
    with pytest.raises(GymnasiumResetRequiredError):
        adapter.step(0)


@pytest.mark.parametrize("leaked_key", ["state_hash", "simulation_id"])
def test_codec_cannot_put_engine_metadata_in_info(gym_modules, leaked_key) -> None:
    _, numpy = gym_modules

    class LeakingCodec(_IndexCodec):
        def action_mask(self, legal_actions, reference_index):
            return {leaked_key: "forbidden", "mask": [1]}

    factory = _Factory()
    codec = LeakingCodec(numpy)
    adapter, _, _, _, _ = _adapter(
        gym_modules,
        factory=factory,
        codec=codec,
    )

    with pytest.raises(ValueError, match=f"forbidden policy key '{leaked_key}'"):
        adapter.reset()

    assert factory.close_counts == [1]


def test_component_schema_is_versioned_and_cannot_change_mid_episode(
    gym_modules,
) -> None:
    adapter, factory, codec, _, _ = _adapter(gym_modules)
    adapter.reset()
    codec.schema = "tests-authoritative-decision-index/4"

    with pytest.raises(Exception, match="schema changed"):
        adapter.step(0)

    assert factory.close_counts == [1]
    with pytest.raises(GymnasiumResetRequiredError):
        adapter.step(0)
