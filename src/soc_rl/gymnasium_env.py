from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Protocol,
    SupportsFloat,
    runtime_checkable,
)

from ._agent_boundary import _agent_error_boundary, _invoke_agent_callback
from .agents import (
    AgentEnvironment,
    AgentObservation,
    LegalActionSet,
    LegalTargetOptions,
    TargetSelectionRecord,
    TransitionRecord,
    owned_agent_observation,
)
from .engine_state import DiagnosticObservation, DiagnosticTransition
from .opaque_identity import (
    COMMANDER_REF_PREFIX,
    MAP_ENTITY_REF_PREFIX,
    TEAM_REF_PREFIX,
    TROOP_REF_PREFIX,
    OpaqueBattleRefKind,
    opaque_battle_ref_kind,
    validate_commander_ref,
    validate_map_entity_ref,
    validate_team_ref,
    validate_troop_ref,
)

_GYMNASIUM_IMPORT_ERROR: ImportError | None = None

if TYPE_CHECKING:
    # Gymnasium is optional at runtime. This local surface keeps the adapter fully
    # typed without forcing mypy to traverse third-party NumPy/Gymnasium stubs.
    _gymnasium: Any = None

    class _GymnasiumEnvBase:
        def reset(
            self,
            *,
            seed: int | None = None,
            options: dict[str, Any] | None = None,
        ) -> tuple[Any, dict[str, Any]]:
            return None, {}

else:
    try:  # Gymnasium is deliberately an optional dependency.
        import gymnasium as _gymnasium
    except ImportError as exc:
        _GYMNASIUM_IMPORT_ERROR = exc
        _gymnasium = None

        class _GymnasiumEnvBase:
            def reset(
                self,
                *,
                seed: int | None = None,
                options: dict[str, Any] | None = None,
            ) -> tuple[Any, dict[str, Any]]:
                return None, {}

    else:

        class _GymnasiumEnvBase(_gymnasium.Env):
            pass


GYMNASIUM_ADAPTER_SCHEMA = "soc-gymnasium-adapter/1"
GYMNASIUM_INFO_SCHEMA = "soc-gymnasium-info/1"
AGENT_EPISODE_SESSION_SCHEMA = "soc-agent-episode-session/1"
EPISODE_REFERENCE_INDEX_SCHEMA = "soc-episode-reference-index/1"

_VERSIONED_SCHEMA = re.compile(r"^[^\s/]+(?:/[^\s/]+)*/\d+(?:\.\d+)*$")
_FORBIDDEN_POLICY_KEYS = frozenset(
    {
        "battle_identifier",
        "complete_state_hash",
        "control",
        "controller_session",
        "creation_token",
        "decision_token",
        "engine_state",
        "engine_state_hash",
        "engine_state_id",
        "fork_simulation_id",
        "raw",
        "rng",
        "rng_semantics",
        "rng_state",
        "simulation_id",
        "snapshot_id",
        "source_simulation_id",
        "state_hash",
    }
)
_LEGACY_DYNAMIC_ID_KEYS = frozenset(
    {
        "active_team_id",
        "active_troop_id",
        "attacking_team_id",
        "blocking_map_entity_ids",
        "commander_id",
        "defending_team_id",
        "interaction_map_entity_ids",
        "loser_team_id",
        "map_entity_id",
        "map_entity_ids",
        "occupant_troop_id",
        "owner_team_id",
        "reward_perspective_team_id",
        "team_id",
        "troop_id",
        "winner_team_id",
    }
)


class GymnasiumAdapterError(RuntimeError):
    """Base class for fail-closed adapter failures."""


class GymnasiumDependencyError(ImportError):
    """Raised only when the optional adapter is constructed without Gymnasium."""


class GymnasiumResetRequiredError(GymnasiumAdapterError):
    """The previous episode is absent, terminal, or was closed after a failure."""


class GymnasiumActionRejectedError(GymnasiumAdapterError):
    """An expected AgentEnvironment result which is not an accepted transition."""

    def __init__(self, *, status: str, detail: str | None) -> None:
        self.status = status
        self.detail = detail
        message = f"AgentEnvironment rejected the Gymnasium step: {status}"
        if detail:
            message += f" ({detail})"
        super().__init__(message)


class GymnasiumActionMaskError(GymnasiumAdapterError):
    """No complete authoritative mask can be paired with a Gymnasium observation.

    If this happens after an accepted action, ``transition`` and ``reward`` are the
    actual sanitized values produced before the next decision mask failed closed.
    They are provided for diagnostics/recovery; no Gymnasium transition tuple was
    fabricated.
    """

    def __init__(
        self,
        *,
        phase: str,
        reasons: tuple[str, ...],
        transition: TransitionRecord | None = None,
        reward: float | None = None,
    ) -> None:
        self.phase = phase
        self.reasons = tuple(reasons)
        self.transition = (
            _owned_transition(transition) if transition is not None else None
        )
        self.reward = reward
        detail = "; ".join(self.reasons) or "no complete legal-action mask"
        super().__init__(
            f"authoritative action mask unavailable during {phase}: {detail}"
        )


@dataclass(frozen=True, slots=True)
class EpisodeReferenceIndex:
    """Episode-stable, kind-local indexes for opaque battle references.

    Indexes are assigned only from the bridge's canonical public array order.
    Opaque payloads are never interpreted as engine identifiers or lexicographically
    sorted. References that disappear remain indexed until reset, while newly
    observed summons/entities are appended in first-seen canonical order.
    """

    team_refs: tuple[str, ...]
    troop_refs: tuple[str, ...]
    commander_refs: tuple[str, ...]
    map_entity_refs: tuple[str, ...]
    schema: str = field(default=EPISODE_REFERENCE_INDEX_SCHEMA, init=False)

    def __post_init__(self) -> None:
        validators = (
            ("team_refs", validate_team_ref),
            ("troop_refs", validate_troop_ref),
            ("commander_refs", validate_commander_ref),
            ("map_entity_refs", validate_map_entity_ref),
        )
        for field_name, validator in validators:
            value = getattr(self, field_name)
            if not isinstance(value, Sequence) or isinstance(
                value,
                (str, bytes, bytearray),
            ):
                raise TypeError(
                    f"EpisodeReferenceIndex.{field_name} must be a sequence"
                )
            owned = tuple(str(validator(reference)) for reference in value)
            if len(owned) != len(set(owned)):
                raise ValueError(
                    f"EpisodeReferenceIndex.{field_name} must contain unique refs"
                )
            object.__setattr__(self, field_name, owned)

    def index_for(self, reference: object) -> int:
        """Return a zero-based index in the reference's own closed kind domain."""

        kind = opaque_battle_ref_kind(reference)
        refs = self._refs_for_kind(kind)
        try:
            return refs.index(str(reference))
        except ValueError as error:
            raise KeyError(
                "opaque battle reference is not indexed in this episode"
            ) from error

    def count(self, kind: OpaqueBattleRefKind) -> int:
        if kind not in {
            "team_ref",
            "troop_ref",
            "commander_ref",
            "map_entity_ref",
        }:
            raise ValueError("unsupported opaque battle reference kind")
        return len(self._refs_for_kind(kind))

    def _refs_for_kind(self, kind: OpaqueBattleRefKind) -> tuple[str, ...]:
        if kind == "team_ref":
            return self.team_refs
        if kind == "troop_ref":
            return self.troop_refs
        if kind == "commander_ref":
            return self.commander_refs
        return self.map_entity_refs

    def __repr__(self) -> str:
        return (
            "EpisodeReferenceIndex("
            f"teams={len(self.team_refs)}, troops={len(self.troop_refs)}, "
            f"commanders={len(self.commander_refs)}, "
            f"map_entities={len(self.map_entity_refs)})"
        )


class _EpisodeReferenceIndexBuilder:
    __slots__ = ("_commander_refs", "_map_entity_refs", "_team_refs", "_troop_refs")

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._team_refs: list[str] = []
        self._troop_refs: list[str] = []
        self._commander_refs: list[str] = []
        self._map_entity_refs: list[str] = []

    def update(self, observation: AgentObservation) -> EpisodeReferenceIndex:
        safe = owned_agent_observation(observation)
        self._append_section(
            safe["teams"], "team_ref", validate_team_ref, self._team_refs
        )
        self._append_section(
            safe["troops"], "troop_ref", validate_troop_ref, self._troop_refs
        )
        self._append_section(
            safe["commanders"],
            "commander_ref",
            validate_commander_ref,
            self._commander_refs,
        )
        self._append_section(
            safe["map_entities"],
            "map_entity_ref",
            validate_map_entity_ref,
            self._map_entity_refs,
        )
        return self.snapshot()

    def snapshot(self) -> EpisodeReferenceIndex:
        return EpisodeReferenceIndex(
            team_refs=tuple(self._team_refs),
            troop_refs=tuple(self._troop_refs),
            commander_refs=tuple(self._commander_refs),
            map_entity_refs=tuple(self._map_entity_refs),
        )

    @staticmethod
    def _append_section(
        rows: Sequence[Mapping[str, Any]],
        field_name: str,
        validator: Callable[[object], object],
        destination: list[str],
    ) -> None:
        known = set(destination)
        for row in rows:
            reference = str(validator(row[field_name]))
            if reference not in known:
                destination.append(reference)
                known.add(reference)


@runtime_checkable
class ObservationEncoder(Protocol):
    """Injected, versioned mapping from safe semantics to a Gym observation."""

    schema: str

    def encode(
        self,
        observation: AgentObservation,
        reference_index: EpisodeReferenceIndex,
    ) -> Any: ...


@runtime_checkable
class ActionCodec(Protocol):
    """Injected, versioned action representation and authoritative-mask mapping."""

    schema: str

    def decode(
        self,
        action: Any,
        legal_actions: LegalActionSet,
        reference_index: EpisodeReferenceIndex,
    ) -> Mapping[str, Any]: ...

    def action_mask(
        self,
        legal_actions: LegalActionSet,
        reference_index: EpisodeReferenceIndex,
    ) -> Any: ...


@runtime_checkable
class RewardFunction(Protocol):
    """Injected, versioned reward definition over a sanitized accepted transition."""

    schema: str

    def reward(
        self,
        transition: TransitionRecord,
        reference_index: EpisodeReferenceIndex,
    ) -> SupportsFloat: ...


@runtime_checkable
class EpisodeFactory(Protocol):
    """Injected, versioned owner of fixture/reset/environment construction."""

    schema: str

    def create(
        self,
        *,
        seed: int | None,
        options: Mapping[str, Any],
    ) -> AgentEpisodeSession: ...


@dataclass(slots=True)
class AgentEpisodeSession:
    """Explicit ownership boundary around one policy-safe AgentEnvironment."""

    environment: AgentEnvironment
    close_callback: Callable[[], None]
    schema: str = field(default=AGENT_EPISODE_SESSION_SCHEMA, init=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.environment, AgentEnvironment):
            raise TypeError("episode environment must be an AgentEnvironment")
        if not callable(self.close_callback):
            raise TypeError("episode close_callback must be callable")

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        self.close_callback()
        self._closed = True


class CombatGodGymnasiumEnv(_GymnasiumEnvBase):
    """Architecture-neutral Gymnasium adapter over :class:`AgentEnvironment`.

    The adapter owns episode lifecycle but has no snapshot, restore, fork, hash,
    raw-RPC, fixture, tensor, action-index, model, or reward semantics. Those are
    supplied by four versioned collaborators and two explicitly versioned Gymnasium
    spaces.
    """

    metadata: ClassVar[dict[str, list[str]]] = {"render_modes": []}
    render_mode = None

    def __init__(
        self,
        *,
        episode_factory: EpisodeFactory,
        observation_encoder: ObservationEncoder,
        action_codec: ActionCodec,
        reward_function: RewardFunction,
        observation_space: Any,
        action_space: Any,
        observation_space_schema: str,
        action_space_schema: str,
    ) -> None:
        if _gymnasium is None:
            raise GymnasiumDependencyError(
                "CombatGodGymnasiumEnv requires the optional 'gymnasium' package"
            ) from _GYMNASIUM_IMPORT_ERROR
        super().__init__()

        self._validate_collaborator(
            episode_factory, "episode_factory", methods=("create",)
        )
        self._validate_collaborator(
            observation_encoder, "observation_encoder", methods=("encode",)
        )
        self._validate_collaborator(
            action_codec, "action_codec", methods=("decode", "action_mask")
        )
        self._validate_collaborator(
            reward_function, "reward_function", methods=("reward",)
        )
        if not isinstance(observation_space, _gymnasium.spaces.Space):
            raise TypeError("observation_space must be a gymnasium.spaces.Space")
        if not isinstance(action_space, _gymnasium.spaces.Space):
            raise TypeError("action_space must be a gymnasium.spaces.Space")

        self._episode_factory = episode_factory
        self._observation_encoder = observation_encoder
        self._action_codec = action_codec
        self._reward_function = reward_function
        self.observation_space = observation_space
        self.action_space = action_space
        self._schemas = {
            "adapter": GYMNASIUM_ADAPTER_SCHEMA,
            "reference_index": EPISODE_REFERENCE_INDEX_SCHEMA,
            "episode_factory": _component_schema(episode_factory, "episode_factory"),
            "observation_encoder": _component_schema(
                observation_encoder, "observation_encoder"
            ),
            "action_codec": _component_schema(action_codec, "action_codec"),
            "reward_function": _component_schema(reward_function, "reward_function"),
            "observation_space": _validated_schema_string(
                observation_space_schema, "observation_space_schema"
            ),
            "action_space": _validated_schema_string(
                action_space_schema, "action_space_schema"
            ),
        }
        self._session: AgentEpisodeSession | None = None
        self._environment: AgentEnvironment | None = None
        self._legal_actions: LegalActionSet | None = None
        self._reference_index_builder = _EpisodeReferenceIndexBuilder()
        self._needs_reset = True

    @_agent_error_boundary
    def reset(
        self,
        *,
        seed: int | None = None,
        options: dict[str, Any] | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        # Required as the first reset operation by Gymnasium's custom-environment
        # contract. The adapter does not consume this RNG or equate it with SoC's
        # hidden stochastic state.
        super().reset(seed=seed)
        if seed is not None and type(seed) is not int:
            raise TypeError("reset seed must be an integer or None")
        if options is not None and not isinstance(options, Mapping):
            raise TypeError("reset options must be a mapping or None")

        self._needs_reset = True
        self._legal_actions = None
        self._environment = None
        self._reference_index_builder.reset()
        self._close_current_session()
        self._assert_component_schemas()

        session: AgentEpisodeSession | None = None
        try:
            created = self._episode_factory.create(
                seed=seed,
                options=deepcopy(dict(options or {})),
            )
            if not isinstance(created, AgentEpisodeSession):
                raise TypeError(
                    "episode_factory.create() must return AgentEpisodeSession"
                )
            if created.closed:
                raise ValueError("episode_factory returned an already-closed session")
            session = created
            # Ownership transfers immediately, before any observation/encoding work,
            # so a failed cleanup remains retryable through close()/reset().
            self._session = session
            environment = created.environment
            observation = environment.observe()
            if observation["result"]["terminal"]:
                raise GymnasiumAdapterError(
                    "episode_factory produced a terminal initial observation"
                )
            legal_actions = environment.legal_actions()
            self._require_complete_mask(legal_actions, phase="reset")
            reference_index = self._reference_index_builder.update(observation)
            encoded = self._encode_observation(observation, reference_index)
            info = self._info(
                observation=observation,
                legal_actions=legal_actions,
                transition=None,
                reference_index=reference_index,
            )
        except BaseException as exc:
            if session is not None:
                self._fail_episode(exc)
            raise

        self._session = session
        self._environment = environment
        self._legal_actions = _owned_legal_actions(legal_actions)
        self._needs_reset = False
        return encoded, info

    @_agent_error_boundary
    def step(self, action: Any) -> tuple[Any, float, bool, bool, dict[str, Any]]:
        if (
            self._needs_reset
            or self._session is None
            or self._environment is None
            or self._legal_actions is None
        ):
            raise GymnasiumResetRequiredError(
                "reset() must create an active episode before step()"
            )
        try:
            self._assert_component_schemas()
        except BaseException as exc:
            self._fail_episode(exc)
            raise
        if not _space_contains(self.action_space, action):
            raise ValueError("action is outside the injected action_space")

        try:
            authoritative = _owned_legal_actions(self._legal_actions)
            reference_index = self._reference_index_builder.snapshot()
            _require_all_opaque_refs_indexed(
                authoritative,
                reference_index,
                "action codec legal_actions",
            )
            decoded = _invoke_agent_callback(
                "action_codec_decode",
                self._action_codec.decode,
                deepcopy(action),
                authoritative,
                reference_index,
            )
            if not isinstance(decoded, Mapping):
                raise TypeError("action_codec.decode() must return an action mapping")
            _reject_forbidden_policy_keys(decoded, "decoded action")
            result = self._environment.step(deepcopy(dict(decoded)))
        except BaseException as exc:
            self._fail_episode(exc)
            raise
        if not result.accepted or result.transition is None:
            rejection = GymnasiumActionRejectedError(
                status=result.status,
                detail=result.detail,
            )
            self._fail_episode(rejection)
            raise rejection

        try:
            transition = _owned_transition(result.transition)
            observation = owned_agent_observation(transition.next_observation)
            reference_index = self._reference_index_builder.update(observation)
            reward = self._encode_reward(transition, reference_index)
            encoded = self._encode_observation(observation, reference_index)
            terminated = transition.terminated
            truncated = transition.truncated

            if terminated or truncated:
                # The validated terminal flags prove there is no next policy
                # decision. This closed empty set is not an engine-state projection
                # or a guessed nonterminal mask.
                next_legal = LegalActionSet(actions=(), spell_actions=())
            else:
                next_legal = self._environment.legal_actions()
                reasons = next_legal.incomplete_reasons
                if next_legal.complete and not next_legal.decisions:
                    reasons = ("complete_nonterminal_action_set_was_empty",)
                if not next_legal.complete or not next_legal.decisions:
                    mask_error = GymnasiumActionMaskError(
                        phase="step",
                        reasons=reasons,
                        transition=transition,
                        reward=reward,
                    )
                    self._fail_episode(mask_error)
                    raise mask_error

            info = self._info(
                observation=observation,
                legal_actions=next_legal,
                transition=transition,
                reference_index=reference_index,
            )
            self._legal_actions = _owned_legal_actions(next_legal)
            if terminated or truncated:
                self._needs_reset = True
                self._legal_actions = None
                self._environment = None
                self._close_current_session()
            return encoded, reward, terminated, truncated, info
        except BaseException as exc:
            if not self._needs_reset:
                self._fail_episode(exc)
            raise

    def close(self) -> None:
        self._needs_reset = True
        self._legal_actions = None
        self._environment = None
        self._close_current_session()

    def _encode_observation(
        self,
        observation: AgentObservation,
        reference_index: EpisodeReferenceIndex,
    ) -> Any:
        safe_observation = owned_agent_observation(observation)
        _require_all_opaque_refs_indexed(
            safe_observation,
            reference_index,
            "observation encoder input",
        )
        encoded = _invoke_agent_callback(
            "observation_encoder",
            self._observation_encoder.encode,
            safe_observation,
            reference_index,
        )
        _reject_forbidden_policy_keys(encoded, "encoded observation")
        if not _space_contains(self.observation_space, encoded):
            raise ValueError(
                "observation_encoder output is outside the injected observation_space"
            )
        return encoded

    def _encode_reward(
        self,
        transition: TransitionRecord,
        reference_index: EpisodeReferenceIndex,
    ) -> float:
        safe_transition = _owned_transition(transition)
        _require_all_opaque_refs_indexed(
            safe_transition,
            reference_index,
            "reward function transition",
        )
        value = _invoke_agent_callback(
            "reward_function",
            self._reward_function.reward,
            safe_transition,
            reference_index,
        )
        if isinstance(value, bool) or not isinstance(value, SupportsFloat):
            raise TypeError("reward_function.reward() must return a real number")
        reward = float(value)
        if not math.isfinite(reward):
            raise ValueError("reward_function.reward() must return a finite value")
        return reward

    def _info(
        self,
        *,
        observation: AgentObservation,
        legal_actions: LegalActionSet,
        transition: TransitionRecord | None,
        reference_index: EpisodeReferenceIndex,
    ) -> dict[str, Any]:
        safe_observation = owned_agent_observation(observation)
        safe_legal = _owned_legal_actions(legal_actions)
        _require_all_opaque_refs_indexed(
            safe_observation,
            reference_index,
            "Gymnasium info observation",
        )
        _require_all_opaque_refs_indexed(
            safe_legal,
            reference_index,
            "action codec legal_actions",
        )
        safe_transition = (
            _owned_transition(transition) if transition is not None else None
        )
        if safe_transition is not None:
            _require_all_opaque_refs_indexed(
                safe_transition,
                reference_index,
                "Gymnasium info transition",
            )
        mask = _invoke_agent_callback(
            "action_codec_mask",
            self._action_codec.action_mask,
            _owned_legal_actions(safe_legal),
            reference_index,
        )
        _reject_forbidden_policy_keys(mask, "action mask")
        info: dict[str, Any] = {
            "schema": GYMNASIUM_INFO_SCHEMA,
            "contract_schemas": deepcopy(self._schemas),
            "reference_index": reference_index,
            "agent_observation": safe_observation,
            "legal_actions": safe_legal,
            "action_mask": deepcopy(mask),
        }
        if safe_transition is not None:
            info["transition"] = safe_transition
        validate_gymnasium_info(info)
        return info

    def _require_complete_mask(
        self, legal_actions: LegalActionSet, *, phase: str
    ) -> None:
        if not legal_actions.complete:
            raise GymnasiumActionMaskError(
                phase=phase,
                reasons=legal_actions.incomplete_reasons,
            )
        if not legal_actions.decisions:
            raise GymnasiumActionMaskError(
                phase=phase,
                reasons=("complete_nonterminal_action_set_was_empty",),
            )

    def _assert_component_schemas(self) -> None:
        components = {
            "episode_factory": self._episode_factory,
            "observation_encoder": self._observation_encoder,
            "action_codec": self._action_codec,
            "reward_function": self._reward_function,
        }
        for name, component in components.items():
            current = _component_schema(component, name)
            if current != self._schemas[name]:
                raise GymnasiumAdapterError(
                    f"{name}.schema changed during the adapter lifetime"
                )

    def _fail_episode(self, primary: BaseException) -> None:
        self._needs_reset = True
        self._legal_actions = None
        self._environment = None
        if self._session is not None:
            try:
                self._close_current_session()
            # Preserve both failures even when cleanup raises a control-flow signal.
            except BaseException as close_error:  # noqa: BLE001
                raise BaseExceptionGroup(
                    "episode failed and cleanup also failed",
                    [primary, close_error],
                ) from None

    def _close_current_session(self) -> None:
        session = self._session
        if session is not None:
            session.close()
            self._session = None
        self._reference_index_builder.reset()

    @staticmethod
    def _validate_collaborator(
        collaborator: Any,
        name: str,
        *,
        methods: tuple[str, ...],
    ) -> None:
        _component_schema(collaborator, name)
        for method in methods:
            if not callable(getattr(collaborator, method, None)):
                raise TypeError(f"{name}.{method} must be callable")


def _component_schema(component: Any, name: str) -> str:
    schema = getattr(component, "schema", None)
    return _validated_schema_string(schema, f"{name}.schema")


def _validated_schema_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _VERSIONED_SCHEMA.fullmatch(value):
        raise ValueError(
            f"{name} must be a versioned identifier ending in /MAJOR[.MINOR...]"
        )
    return value


def validate_gymnasium_info(value: Mapping[str, Any]) -> None:
    """Validate the closed policy-safe ``info`` envelope produced by the adapter."""

    if not isinstance(value, Mapping):
        raise TypeError("Gymnasium info must be a mapping")
    allowed = {
        "schema",
        "contract_schemas",
        "reference_index",
        "agent_observation",
        "legal_actions",
        "action_mask",
        "transition",
    }
    required = allowed - {"transition"}
    keys = set(value)
    if not required.issubset(keys) or not keys.issubset(allowed):
        raise ValueError("Gymnasium info fields do not match its closed schema")
    if value["schema"] != GYMNASIUM_INFO_SCHEMA:
        raise ValueError(f"unsupported Gymnasium info schema: {value['schema']!r}")

    schemas = value["contract_schemas"]
    expected_schema_keys = {
        "adapter",
        "reference_index",
        "episode_factory",
        "observation_encoder",
        "action_codec",
        "reward_function",
        "observation_space",
        "action_space",
    }
    if not isinstance(schemas, Mapping) or set(schemas) != expected_schema_keys:
        raise ValueError("Gymnasium info contract_schemas fields are invalid")
    for name, schema in schemas.items():
        _validated_schema_string(schema, f"contract_schemas.{name}")
    if schemas["adapter"] != GYMNASIUM_ADAPTER_SCHEMA:
        raise ValueError("Gymnasium info adapter schema is unsupported")
    if schemas["reference_index"] != EPISODE_REFERENCE_INDEX_SCHEMA:
        raise ValueError("Gymnasium info reference-index schema is unsupported")

    reference_index = value["reference_index"]
    if type(reference_index) is not EpisodeReferenceIndex:
        raise TypeError(
            "Gymnasium info reference_index must be an EpisodeReferenceIndex"
        )

    observation = owned_agent_observation(value["agent_observation"])
    legal_actions = value["legal_actions"]
    if not isinstance(legal_actions, LegalActionSet):
        raise TypeError("Gymnasium info legal_actions must be a LegalActionSet")
    legal_actions = _owned_legal_actions(legal_actions)
    if not legal_actions.complete:
        raise ValueError("Gymnasium info cannot expose an incomplete action mask")

    transition = value.get("transition")
    if transition is not None:
        if not isinstance(transition, TransitionRecord):
            raise TypeError("Gymnasium info transition must be a TransitionRecord")
        transition = _owned_transition(transition)
        if transition.next_observation != observation:
            raise ValueError(
                "Gymnasium info transition disagrees with agent_observation"
            )
    episode_done = observation["result"]["terminal"] or bool(
        transition is not None and transition.truncated
    )
    if episode_done != (not legal_actions.decisions):
        raise ValueError(
            "Gymnasium info legal actions disagree with episode completion"
        )
    _require_all_opaque_refs_indexed(
        observation,
        reference_index,
        "Gymnasium info agent_observation",
    )
    _require_all_opaque_refs_indexed(
        legal_actions,
        reference_index,
        "Gymnasium info legal_actions",
    )
    if transition is not None:
        _require_all_opaque_refs_indexed(
            transition,
            reference_index,
            "Gymnasium info transition",
        )
    _reject_forbidden_policy_keys(value["action_mask"], "action mask")
    _reject_forbidden_policy_keys(value, "Gymnasium info")


def _require_all_opaque_refs_indexed(
    value: Any,
    reference_index: EpisodeReferenceIndex,
    path: str,
) -> None:
    if isinstance(value, str) and value.startswith(
        (
            TEAM_REF_PREFIX,
            TROOP_REF_PREFIX,
            COMMANDER_REF_PREFIX,
            MAP_ENTITY_REF_PREFIX,
        )
    ):
        try:
            opaque_battle_ref_kind(value)
        except (TypeError, ValueError):
            return
        try:
            reference_index.index_for(value)
        except KeyError as error:
            raise ValueError(
                f"{path} contains an unindexed opaque reference"
            ) from error
        return
    if isinstance(value, Mapping):
        for key, child in value.items():
            _require_all_opaque_refs_indexed(
                child,
                reference_index,
                f"{path}.{key}",
            )
        return
    if isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _require_all_opaque_refs_indexed(
                child,
                reference_index,
                f"{path}[{index}]",
            )
        return
    if isinstance(value, LegalActionSet):
        _require_all_opaque_refs_indexed(
            value.actions,
            reference_index,
            f"{path}.actions",
        )
        _require_all_opaque_refs_indexed(
            value.spell_actions,
            reference_index,
            f"{path}.spell_actions",
        )
        return
    if isinstance(value, TransitionRecord):
        for field_name in ("team_ref", "troop_ref"):
            _require_all_opaque_refs_indexed(
                getattr(value, field_name),
                reference_index,
                f"{path}.{field_name}",
            )
        for field_name in (
            "observation",
            "legal_actions",
            "decision",
            "action",
            "next_observation",
        ):
            _require_all_opaque_refs_indexed(
                getattr(value, field_name),
                reference_index,
                f"{path}.{field_name}",
            )


def _owned_legal_actions(value: LegalActionSet) -> LegalActionSet:
    if not isinstance(value, LegalActionSet):
        raise TypeError("expected a LegalActionSet")
    return LegalActionSet(
        actions=deepcopy(value.actions),
        spell_actions=deepcopy(value.spell_actions),
        complete=value.complete,
        incomplete_reasons=value.incomplete_reasons,
        schema=value.schema,
    )


def _owned_transition(value: TransitionRecord) -> TransitionRecord:
    if not isinstance(value, TransitionRecord):
        raise TypeError("expected a TransitionRecord")
    selections: list[TargetSelectionRecord] = []
    for selection in value.target_selections:
        if not isinstance(selection, TargetSelectionRecord):
            raise TypeError("transition target selections are invalid")
        options = selection.target_options
        if not isinstance(options, LegalTargetOptions):
            raise TypeError("transition target options are invalid")
        safe_options = LegalTargetOptions(
            spell_id=options.spell_id,
            target_count=options.target_count,
            target_index=options.target_index,
            selected_targets=deepcopy(options.selected_targets),
            options=deepcopy(options.options),
            complete=options.complete,
            can_cast=options.can_cast,
            schema=options.schema,
        )
        selections.append(
            TargetSelectionRecord(
                target_options=safe_options,
                selected_target=deepcopy(selection.selected_target),
            )
        )
    return TransitionRecord(
        index=value.index,
        role=value.role,
        team_ref=value.team_ref,
        troop_ref=value.troop_ref,
        reward_perspective_role=value.reward_perspective_role,
        observation=owned_agent_observation(value.observation),
        legal_actions=_owned_legal_actions(value.legal_actions),
        decision=deepcopy(value.decision),
        action=deepcopy(value.action),
        target_selections=tuple(selections),
        reward=value.reward,
        next_observation=owned_agent_observation(value.next_observation),
        terminated=value.terminated,
        truncated=value.truncated,
    )


def _space_contains(space: Any, value: Any) -> bool:
    try:
        return bool(space.contains(value))
    except Exception as exc:
        raise ValueError("injected Gymnasium space.contains() failed") from exc


def _reject_forbidden_policy_keys(value: Any, path: str) -> None:
    if isinstance(value, (DiagnosticObservation, DiagnosticTransition)):
        raise TypeError(f"{path} contains an exact-replay diagnostic value")
    if isinstance(value, Mapping):
        for key, child in value.items():
            if isinstance(key, str):
                lowered = key.lower()
                if lowered in _FORBIDDEN_POLICY_KEYS:
                    raise ValueError(f"{path} contains forbidden policy key {key!r}")
                if lowered in _LEGACY_DYNAMIC_ID_KEYS:
                    raise ValueError(
                        f"{path} contains legacy dynamic identity key {key!r}"
                    )
            _reject_forbidden_policy_keys(child, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _reject_forbidden_policy_keys(child, f"{path}[{index}]")
    elif isinstance(value, LegalActionSet):
        _reject_forbidden_policy_keys(value.actions, f"{path}.actions")
        _reject_forbidden_policy_keys(value.spell_actions, f"{path}.spell_actions")
    elif isinstance(value, TransitionRecord):
        _reject_forbidden_policy_keys(value.observation, f"{path}.observation")
        _reject_forbidden_policy_keys(
            value.next_observation, f"{path}.next_observation"
        )
        _reject_forbidden_policy_keys(value.legal_actions, f"{path}.legal_actions")
        _reject_forbidden_policy_keys(value.decision, f"{path}.decision")
        _reject_forbidden_policy_keys(value.action, f"{path}.action")


__all__ = [
    "AGENT_EPISODE_SESSION_SCHEMA",
    "EPISODE_REFERENCE_INDEX_SCHEMA",
    "GYMNASIUM_ADAPTER_SCHEMA",
    "GYMNASIUM_INFO_SCHEMA",
    "ActionCodec",
    "AgentEpisodeSession",
    "CombatGodGymnasiumEnv",
    "EpisodeFactory",
    "EpisodeReferenceIndex",
    "GymnasiumActionMaskError",
    "GymnasiumActionRejectedError",
    "GymnasiumAdapterError",
    "GymnasiumDependencyError",
    "GymnasiumResetRequiredError",
    "ObservationEncoder",
    "RewardFunction",
    "validate_gymnasium_info",
]
