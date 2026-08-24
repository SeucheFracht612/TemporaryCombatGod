"""Replay contracts with an explicit hidden-state boundary.

There are two intentionally incompatible artifact families in this module:

* controller exact replay is fixed-hidden-RNG diagnostic evidence. It contains
  complete EngineState hashes and battle-local opaque references and is therefore
  never a policy/training artifact;
* portable semantic replay contains only player-legal observations, actions and
  sanitized transitions. Dynamic references are replaced by semantic team roles
  and episode-local aliases before the artifact exists.

The formats do not share schemas, validators, or compatibility fallbacks.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, TypeVar

from .actions import ACTION_SCHEMA, validate_action
from .battle_role import BattleRole, validate_battle_role
from .engine_state import (
    FIXED_HIDDEN_RNG_EXACT_REPLAY,
    SANITIZED_TRANSITION_SCHEMA,
    EngineState,
    SanitizedTransitionOutcome,
)
from .env import IsolatedSimulationEnv
from .evaluation import RunMetadata
from .observation import (
    AGENT_OBSERVATION_SCHEMA,
    AgentObservation,
    owned_agent_observation,
)
from .opaque_identity import (
    COMMANDER_REF_PREFIX,
    MAP_ENTITY_REF_PREFIX,
    TEAM_REF_PREFIX,
    TROOP_REF_PREFIX,
    TeamRef,
    validate_team_ref,
)
from .protocol import PROTOCOL_VERSION

if TYPE_CHECKING:
    from .agents.contracts import AgentStepResult

CONTROLLER_EXACT_REPLAY_ARTIFACT_SCHEMA = "soc-controller-exact-replay/1"
CONTROLLER_EXACT_REPLAY_VERIFICATION_SCHEMA = (
    "soc-controller-exact-replay-verification/1"
)

PORTABLE_REPLAY_ARTIFACT_SCHEMA = "soc-portable-semantic-replay/1"
PORTABLE_REPLAY_ALIAS_SCHEMA = "soc-portable-episode-alias/1"
PORTABLE_REPLAY_OBSERVATION_SCHEMA = "soc-portable-semantic-observation/1"
PORTABLE_REPLAY_ACTION_SCHEMA = "soc-portable-semantic-action/1"
PORTABLE_REPLAY_TRANSITION_SCHEMA = "soc-portable-semantic-transition/1"

_PORTABLE_CONTRACTS = {
    "source_observation": AGENT_OBSERVATION_SCHEMA,
    "source_action": ACTION_SCHEMA,
    "source_transition": SANITIZED_TRANSITION_SCHEMA,
    "aliases": PORTABLE_REPLAY_ALIAS_SCHEMA,
    "observation": PORTABLE_REPLAY_OBSERVATION_SCHEMA,
    "action": PORTABLE_REPLAY_ACTION_SCHEMA,
    "transition": PORTABLE_REPLAY_TRANSITION_SCHEMA,
}

_ALIAS_PATTERN = re.compile(r"(troop|commander|map-entity):([0-9]+)\Z", re.ASCII)
_ARTIFACT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z", re.ASCII)
_OPAQUE_REF_TEXT_PATTERN = re.compile(
    r"(?:tm_|tr_|cmd_|ent_)[A-Za-z0-9_-]{22}", re.ASCII
)
_PRIVATE_TOKEN_TEXT_PATTERN = re.compile(
    r"(?:dec_[A-Za-z0-9_-]{22}|ctl_[A-Za-z0-9_-]{43})", re.ASCII
)

_TEAM_REF_TO_ROLE_KEY = {
    "team_ref": "team_role",
    "attacking_team_ref": "attacking_team_role",
    "defending_team_ref": "defending_team_role",
    "active_team_ref": "active_team_role",
    "owner_team_ref": "owner_team_role",
    "winner_team_ref": "winner_team_role",
    "loser_team_ref": "loser_team_role",
}
_TROOP_REF_TO_ALIAS_KEY = {
    "troop_ref": "troop_alias",
    "active_troop_ref": "active_troop_alias",
    "occupant_troop_ref": "occupant_troop_alias",
}
_COMMANDER_REF_TO_ALIAS_KEY = {"commander_ref": "commander_alias"}
_MAP_ENTITY_REF_TO_ALIAS_KEY = {"map_entity_ref": "map_entity_alias"}
_MAP_ENTITY_REFS_TO_ALIASES_KEY = {
    "map_entity_refs": "map_entity_aliases",
    "blocking_map_entity_refs": "blocking_map_entity_aliases",
    "interaction_map_entity_refs": "interaction_map_entity_aliases",
}

_ROLE_TO_TEAM_REF_KEY = {value: key for key, value in _TEAM_REF_TO_ROLE_KEY.items()}
_ALIAS_TO_TROOP_REF_KEY = {value: key for key, value in _TROOP_REF_TO_ALIAS_KEY.items()}
_ALIAS_TO_COMMANDER_REF_KEY = {
    value: key for key, value in _COMMANDER_REF_TO_ALIAS_KEY.items()
}
_ALIAS_TO_MAP_ENTITY_REF_KEY = {
    value: key for key, value in _MAP_ENTITY_REF_TO_ALIAS_KEY.items()
}
_ALIASES_TO_MAP_ENTITY_REFS_KEY = {
    value: key for key, value in _MAP_ENTITY_REFS_TO_ALIASES_KEY.items()
}

_FORBIDDEN_PORTABLE_KEYS = frozenset(
    {
        "battle_identifier",
        "controller_session",
        "decision_token",
        "debug",
        "debug_info",
        "diagnostics",
        "engine_handle",
        "engine_state",
        "engine_state_handle",
        "engine_state_hash",
        "instance_random_seed",
        "random_seed",
        "raw_rpc",
        "raw_state_hash",
        "rng",
        "rng_state",
        "simulation_handle",
        "simulation_id",
        "snapshot",
        "snapshot_id",
        "state_hash",
        "state_id",
    }
)
_PRIVATE_HANDLE_TEXT_MARKERS = (
    "socrl-client-claim-",
    "socrl-client-sim-",
    "socrl-client-snapshot-",
    "socrl-client-state-",
)


class ReplayMismatchError(RuntimeError):
    """A prepared exact diagnostic root did not reproduce its artifact."""

    def __init__(self, path: str, expected: Any, actual: Any) -> None:
        super().__init__(
            f"controller exact replay mismatch at {path}: "
            f"expected {expected!r}, got {actual!r}"
        )
        self.path = path
        self.expected = expected
        self.actual = actual


@dataclass(frozen=True, slots=True)
class PortableReplayStep:
    """One owned source step for :func:`record_portable_replay`."""

    observation: AgentObservation
    action: Mapping[str, Any]
    transition: SanitizedTransitionOutcome

    def __post_init__(self) -> None:
        observation = owned_agent_observation(self.observation)
        if not isinstance(self.action, Mapping):
            raise TypeError("PortableReplayStep.action must be an object")
        validate_action(self.action)
        if not isinstance(self.transition, SanitizedTransitionOutcome):
            raise TypeError(
                "PortableReplayStep.transition must be SanitizedTransitionOutcome"
            )
        object.__setattr__(self, "observation", observation)
        object.__setattr__(
            self, "action", MappingProxyType(deepcopy(dict(self.action)))
        )

    @classmethod
    def from_agent_step_result(cls, result: AgentStepResult) -> PortableReplayStep:
        """Adapt one accepted public-facade result without retaining private refs.

        The returned source value still exists only in memory. Recording immediately
        replaces its concrete action refs and reward team ref with aliases/roles.
        Non-transition facade statuses (stale, incomplete, or terminal-before-step)
        are control-flow results and cannot be silently reinterpreted as replay
        transitions.
        """

        from .agents.contracts import AgentStepResult, TransitionRecord

        if not isinstance(result, AgentStepResult):
            raise TypeError("result must be an AgentStepResult")
        if result.status != "accepted" or not isinstance(
            result.transition, TransitionRecord
        ):
            raise ValueError(
                "portable replay requires an accepted AgentStepResult transition"
            )
        transition = result.transition
        return cls(
            observation=transition.observation,
            action=transition.action,
            transition=SanitizedTransitionOutcome(
                observation=transition.next_observation,
                reward=transition.reward,
                reward_perspective_team_ref=transition.team_ref,
                reward_perspective_role=transition.reward_perspective_role,
                terminated=transition.terminated,
                truncated=transition.truncated,
                accepted=True,
                stale_action=False,
            ),
        )


@dataclass(frozen=True, slots=True)
class _ExactPosition:
    engine_state_hash: str
    semantic_digest: str
    observation: AgentObservation


class _AliasEncoder:
    """Assign aliases by canonical encounter order, never opaque text order."""

    def __init__(self) -> None:
        self._roles_by_team_ref: dict[str, BattleRole] = {}
        self._team_refs_by_role: dict[BattleRole, str] = {}
        self._aliases: dict[str, dict[str, str]] = {
            "troop": {},
            "commander": {},
            "map-entity": {},
        }

    def observation(self, observation: Mapping[str, Any]) -> dict[str, Any]:
        owned = owned_agent_observation(observation)
        self._register_observation_definitions(owned)
        normalized = self._normalize(deepcopy(dict(owned)), "observation")
        assert isinstance(normalized, dict)
        normalized["schema"] = PORTABLE_REPLAY_OBSERVATION_SCHEMA
        return normalized

    def action(self, action: Mapping[str, Any]) -> dict[str, Any]:
        validate_action(action)
        normalized = self._normalize(deepcopy(dict(action)), "action")
        assert isinstance(normalized, dict)
        return {"schema": PORTABLE_REPLAY_ACTION_SCHEMA, **normalized}

    def _register_observation_definitions(self, observation: Mapping[str, Any]) -> None:
        teams = _list(observation.get("teams"), "observation.teams")
        for index, value in enumerate(teams):
            team = _mapping(value, f"observation.teams[{index}]")
            raw_ref = _nonempty_string(
                team.get("team_ref"), f"observation.teams[{index}].team_ref"
            )
            role = validate_battle_role(team.get("role"))
            previous_role = self._roles_by_team_ref.get(raw_ref)
            if previous_role is not None and previous_role != role:
                raise ValueError("one opaque team ref changed semantic role")
            previous_ref = self._team_refs_by_role.get(role)
            if previous_ref is not None and previous_ref != raw_ref:
                raise ValueError("one episode changed the opaque ref bound to a role")
            self._roles_by_team_ref[raw_ref] = role
            self._team_refs_by_role[role] = raw_ref
        if set(self._team_refs_by_role) != {"attacker", "defender"}:
            raise ValueError("portable replay requires attacker and defender roles")

        for collection, field, kind in (
            ("troops", "troop_ref", "troop"),
            ("commanders", "commander_ref", "commander"),
            ("map_entities", "map_entity_ref", "map-entity"),
        ):
            values = _list(observation.get(collection), f"observation.{collection}")
            for index, value in enumerate(values):
                item = _mapping(value, f"observation.{collection}[{index}]")
                raw_ref = _nonempty_string(
                    item.get(field), f"observation.{collection}[{index}].{field}"
                )
                aliases = self._aliases[kind]
                if raw_ref not in aliases:
                    aliases[raw_ref] = f"{kind}:{len(aliases)}"

    def _normalize(self, value: Any, path: str) -> Any:
        if isinstance(value, Mapping):
            result: dict[str, Any] = {}
            for raw_key, child in value.items():
                if type(raw_key) is not str:
                    raise TypeError(f"{path} keys must be strings")
                key = raw_key
                if key in _TEAM_REF_TO_ROLE_KEY:
                    result[_TEAM_REF_TO_ROLE_KEY[key]] = self._team_role(
                        child, f"{path}.{key}"
                    )
                elif key in _TROOP_REF_TO_ALIAS_KEY:
                    result[_TROOP_REF_TO_ALIAS_KEY[key]] = self._alias(
                        child, "troop", f"{path}.{key}"
                    )
                elif key in _COMMANDER_REF_TO_ALIAS_KEY:
                    result[_COMMANDER_REF_TO_ALIAS_KEY[key]] = self._alias(
                        child, "commander", f"{path}.{key}"
                    )
                elif key in _MAP_ENTITY_REF_TO_ALIAS_KEY:
                    result[_MAP_ENTITY_REF_TO_ALIAS_KEY[key]] = self._alias(
                        child, "map-entity", f"{path}.{key}"
                    )
                elif key in _MAP_ENTITY_REFS_TO_ALIASES_KEY:
                    entries = _list(child, f"{path}.{key}")
                    result[_MAP_ENTITY_REFS_TO_ALIASES_KEY[key]] = [
                        self._alias(item, "map-entity", f"{path}.{key}[{index}]")
                        for index, item in enumerate(entries)
                    ]
                else:
                    result[key] = self._normalize(child, f"{path}.{key}")
            return result
        if isinstance(value, list):
            return [
                self._normalize(child, f"{path}[{index}]")
                for index, child in enumerate(value)
            ]
        return deepcopy(value)

    def _team_role(self, value: Any, path: str) -> BattleRole | None:
        if value is None:
            return None
        raw_ref = _nonempty_string(value, path)
        try:
            return self._roles_by_team_ref[raw_ref]
        except KeyError as error:
            raise ValueError(f"{path} references an unknown episode team") from error

    def _alias(self, value: Any, kind: str, path: str) -> str | None:
        if value is None:
            return None
        raw_ref = _nonempty_string(value, path)
        try:
            return self._aliases[kind][raw_ref]
        except KeyError as error:
            raise ValueError(f"{path} references an unknown episode {kind}") from error


class _AliasDecoder:
    """Validate aliases and materialize throwaway refs for source validators."""

    def __init__(self) -> None:
        self._refs: dict[str, dict[str, str]] = {
            "troop": {},
            "commander": {},
            "map-entity": {},
        }
        self._team_refs: dict[BattleRole, str] = {
            "attacker": _dummy_ref(TEAM_REF_PREFIX, 0),
            "defender": _dummy_ref(TEAM_REF_PREFIX, 1),
        }

    def observation(self, value: Any, path: str) -> AgentObservation:
        portable = _mapping(value, path)
        if portable.get("schema") != PORTABLE_REPLAY_OBSERVATION_SCHEMA:
            raise ValueError(
                f"{path}.schema must be {PORTABLE_REPLAY_OBSERVATION_SCHEMA!r}"
            )
        self._register_definitions(portable, path)
        source = self._denormalize(deepcopy(dict(portable)), path)
        assert isinstance(source, dict)
        source["schema"] = AGENT_OBSERVATION_SCHEMA
        return owned_agent_observation(source)

    def action(self, value: Any, path: str) -> dict[str, Any]:
        portable = _mapping(value, path)
        if portable.get("schema") != PORTABLE_REPLAY_ACTION_SCHEMA:
            raise ValueError(f"{path}.schema must be {PORTABLE_REPLAY_ACTION_SCHEMA!r}")
        without_schema = {
            key: deepcopy(child) for key, child in portable.items() if key != "schema"
        }
        source = self._denormalize(without_schema, path)
        assert isinstance(source, dict)
        validate_action(source)
        return source

    def team_ref_for_role(self, role: Any) -> TeamRef:
        return validate_team_ref(self._team_refs[validate_battle_role(role)])

    def _register_definitions(self, observation: Mapping[str, Any], path: str) -> None:
        teams = _list(observation.get("teams"), f"{path}.teams")
        roles: list[BattleRole] = []
        for index, raw_team in enumerate(teams):
            team = _mapping(raw_team, f"{path}.teams[{index}]")
            roles.append(validate_battle_role(team.get("team_role")))
        if set(roles) != {"attacker", "defender"} or len(roles) != 2:
            raise ValueError(f"{path}.teams must contain each semantic role once")

        for collection, field, kind in (
            ("troops", "troop_alias", "troop"),
            ("commanders", "commander_alias", "commander"),
            ("map_entities", "map_entity_alias", "map-entity"),
        ):
            entries = _list(observation.get(collection), f"{path}.{collection}")
            for index, raw_entry in enumerate(entries):
                entry = _mapping(raw_entry, f"{path}.{collection}[{index}]")
                alias = _alias(
                    entry.get(field),
                    kind,
                    f"{path}.{collection}[{index}].{field}",
                )
                known = self._refs[kind]
                if alias not in known:
                    expected = f"{kind}:{len(known)}"
                    if alias != expected:
                        raise ValueError(
                            f"{path}.{collection} introduces {alias!r}; "
                            f"expected next episode alias {expected!r}"
                        )
                    known[alias] = _dummy_ref(_prefix_for_kind(kind), len(known))

    def _denormalize(self, value: Any, path: str) -> Any:
        if isinstance(value, Mapping):
            result: dict[str, Any] = {}
            for raw_key, child in value.items():
                if type(raw_key) is not str:
                    raise TypeError(f"{path} keys must be strings")
                key = raw_key
                if key in _ROLE_TO_TEAM_REF_KEY:
                    result[_ROLE_TO_TEAM_REF_KEY[key]] = self._team_ref(
                        child, f"{path}.{key}"
                    )
                elif key in _ALIAS_TO_TROOP_REF_KEY:
                    result[_ALIAS_TO_TROOP_REF_KEY[key]] = self._ref(
                        child, "troop", f"{path}.{key}"
                    )
                elif key in _ALIAS_TO_COMMANDER_REF_KEY:
                    result[_ALIAS_TO_COMMANDER_REF_KEY[key]] = self._ref(
                        child, "commander", f"{path}.{key}"
                    )
                elif key in _ALIAS_TO_MAP_ENTITY_REF_KEY:
                    result[_ALIAS_TO_MAP_ENTITY_REF_KEY[key]] = self._ref(
                        child, "map-entity", f"{path}.{key}"
                    )
                elif key in _ALIASES_TO_MAP_ENTITY_REFS_KEY:
                    aliases = _list(child, f"{path}.{key}")
                    result[_ALIASES_TO_MAP_ENTITY_REFS_KEY[key]] = [
                        self._ref(alias, "map-entity", f"{path}.{key}[{index}]")
                        for index, alias in enumerate(aliases)
                    ]
                else:
                    result[key] = self._denormalize(child, f"{path}.{key}")
            return result
        if isinstance(value, list):
            return [
                self._denormalize(child, f"{path}[{index}]")
                for index, child in enumerate(value)
            ]
        return deepcopy(value)

    def _team_ref(self, value: Any, path: str) -> str | None:
        if value is None:
            return None
        return self._team_refs[validate_battle_role(value)]

    def _ref(self, value: Any, kind: str, path: str) -> str | None:
        if value is None:
            return None
        alias = _alias(value, kind, path)
        try:
            return self._refs[kind][alias]
        except KeyError as error:
            raise ValueError(f"{path} uses an alias before its definition") from error


def record_portable_replay(
    initial_observation: Mapping[str, Any],
    steps: Iterable[PortableReplayStep],
    *,
    replay_id: str,
    fixture_id: str,
) -> dict[str, Any]:
    """Build an identity-root-independent policy/training replay artifact."""

    replay_id = _artifact_id(replay_id, "replay_id")
    fixture_id = _artifact_id(fixture_id, "fixture_id")
    if isinstance(steps, (str, bytes, Mapping)):
        raise TypeError("steps must be an iterable of PortableReplayStep values")
    source_steps = list(steps)
    if not source_steps:
        raise ValueError("a portable replay requires at least one step")
    if any(not isinstance(step, PortableReplayStep) for step in source_steps):
        raise TypeError("steps must contain only PortableReplayStep values")

    aliases = _AliasEncoder()
    initial = aliases.observation(initial_observation)
    current = initial
    current_digest = _semantic_digest(current)
    records: list[dict[str, Any]] = []
    ended = bool(initial["result"]["terminal"])

    for index, source_step in enumerate(source_steps):
        if ended:
            raise ValueError("portable replay contains a step after episode end")
        source_pre = aliases.observation(source_step.observation)
        if source_pre != current:
            raise ValueError(
                f"steps[{index}] source observation does not chain from "
                "the previous transition"
            )
        action = aliases.action(source_step.action)
        _require_action_actor_matches_observation(
            action, current, f"steps[{index}].action"
        )
        transition = source_step.transition
        if action["team_role"] != transition.reward_perspective_role:
            raise ValueError(
                f"steps[{index}] action and reward perspective roles disagree"
            )
        next_observation = aliases.observation(transition.observation)
        next_digest = _semantic_digest(next_observation)
        portable_transition = {
            "schema": PORTABLE_REPLAY_TRANSITION_SCHEMA,
            "observation": next_observation,
            "observation_semantic_digest": next_digest,
            "reward": transition.reward,
            "reward_perspective_role": transition.reward_perspective_role,
            "terminated": transition.terminated,
            "truncated": transition.truncated,
            "accepted": transition.accepted,
            "stale_action": transition.stale_action,
            "stale_reason": transition.stale_reason,
        }
        records.append(
            {
                "index": index,
                "pre_semantic_digest": current_digest,
                "action": action,
                "transition": portable_transition,
            }
        )
        current = next_observation
        current_digest = next_digest
        ended = transition.terminated or transition.truncated

    artifact = {
        "schema": PORTABLE_REPLAY_ARTIFACT_SCHEMA,
        "replay_id": replay_id,
        "fixture_id": fixture_id,
        "contracts": dict(_PORTABLE_CONTRACTS),
        "initial": {
            "observation": initial,
            "semantic_digest": _semantic_digest(initial),
        },
        "step_count": len(records),
        "steps": records,
        "final_semantic_digest": current_digest,
    }
    validate_portable_replay_artifact(artifact)
    return artifact


def validate_portable_replay_artifact(value: Mapping[str, Any]) -> None:
    """Validate the closed portable contract and its leakage boundary."""

    _canonical_portable_artifact(value)


def portable_replay_digest(value: Mapping[str, Any]) -> str:
    """Return a canonical digest stable across independently rekeyed roots."""

    return _json_digest(_canonical_portable_artifact(value))


def _canonical_portable_artifact(value: Mapping[str, Any]) -> dict[str, Any]:
    raw = _mapping(value, "portable_replay")
    _reject_portable_leakage(raw)
    _exact_keys(
        raw,
        {
            "schema",
            "replay_id",
            "fixture_id",
            "contracts",
            "initial",
            "step_count",
            "steps",
            "final_semantic_digest",
        },
        "portable_replay",
    )
    if raw["schema"] != PORTABLE_REPLAY_ARTIFACT_SCHEMA:
        raise ValueError(
            f"unsupported portable replay schema: {raw['schema']!r}; "
            f"expected {PORTABLE_REPLAY_ARTIFACT_SCHEMA!r}"
        )
    replay_id = _artifact_id(raw["replay_id"], "portable_replay.replay_id")
    fixture_id = _artifact_id(raw["fixture_id"], "portable_replay.fixture_id")
    contracts = _mapping(raw["contracts"], "portable_replay.contracts")
    _exact_keys(contracts, set(_PORTABLE_CONTRACTS), "portable_replay.contracts")
    if dict(contracts) != _PORTABLE_CONTRACTS:
        raise ValueError("portable_replay.contracts must match the pinned schemas")

    decoder = _AliasDecoder()
    initial_raw = _mapping(raw["initial"], "portable_replay.initial")
    _exact_keys(
        initial_raw,
        {"observation", "semantic_digest"},
        "portable_replay.initial",
    )
    initial_observation = decoder.observation(
        initial_raw["observation"], "portable_replay.initial.observation"
    )
    initial_portable = deepcopy(
        dict(
            _mapping(initial_raw["observation"], "portable_replay.initial.observation")
        )
    )
    current_digest = _semantic_digest(initial_portable)
    _require_digest_value(
        initial_raw["semantic_digest"],
        current_digest,
        "portable_replay.initial.semantic_digest",
    )
    current_portable = initial_portable

    step_count = _nonnegative_int(raw["step_count"], "portable_replay.step_count")
    if step_count < 1:
        raise ValueError("portable_replay.step_count must be at least one")
    steps_raw = _list(raw["steps"], "portable_replay.steps")
    if len(steps_raw) != step_count:
        raise ValueError("portable_replay.steps length must equal step_count")

    canonical_steps: list[dict[str, Any]] = []
    ended = bool(initial_observation["result"]["terminal"])
    for index, step_value in enumerate(steps_raw):
        if ended:
            raise ValueError("portable replay contains a step after episode end")
        path = f"portable_replay.steps[{index}]"
        step = _mapping(step_value, path)
        _exact_keys(
            step,
            {"index", "pre_semantic_digest", "action", "transition"},
            path,
        )
        if _nonnegative_int(step["index"], f"{path}.index") != index:
            raise ValueError("portable replay step indexes must be contiguous")
        _require_digest_value(
            step["pre_semantic_digest"],
            current_digest,
            f"{path}.pre_semantic_digest",
        )
        decoder.action(step["action"], f"{path}.action")
        portable_action = deepcopy(dict(_mapping(step["action"], f"{path}.action")))
        _require_action_actor_matches_observation(
            portable_action, current_portable, f"{path}.action"
        )

        transition_raw = _mapping(step["transition"], f"{path}.transition")
        _exact_keys(
            transition_raw,
            {
                "schema",
                "observation",
                "observation_semantic_digest",
                "reward",
                "reward_perspective_role",
                "terminated",
                "truncated",
                "accepted",
                "stale_action",
                "stale_reason",
            },
            f"{path}.transition",
        )
        if transition_raw["schema"] != PORTABLE_REPLAY_TRANSITION_SCHEMA:
            raise ValueError(
                f"{path}.transition.schema must be "
                f"{PORTABLE_REPLAY_TRANSITION_SCHEMA!r}"
            )
        next_observation = decoder.observation(
            transition_raw["observation"], f"{path}.transition.observation"
        )
        next_portable = deepcopy(
            dict(
                _mapping(
                    transition_raw["observation"],
                    f"{path}.transition.observation",
                )
            )
        )
        next_digest = _semantic_digest(next_portable)
        _require_digest_value(
            transition_raw["observation_semantic_digest"],
            next_digest,
            f"{path}.transition.observation_semantic_digest",
        )
        role = validate_battle_role(transition_raw["reward_perspective_role"])
        if portable_action.get("team_role") != role:
            raise ValueError(f"{path} action and reward perspective roles disagree")
        transition = SanitizedTransitionOutcome(
            observation=next_observation,
            reward=_finite_number(
                transition_raw["reward"], f"{path}.transition.reward"
            ),
            reward_perspective_team_ref=decoder.team_ref_for_role(role),
            reward_perspective_role=role,
            terminated=_bool(
                transition_raw["terminated"], f"{path}.transition.terminated"
            ),
            truncated=_bool(
                transition_raw["truncated"], f"{path}.transition.truncated"
            ),
            accepted=_bool(transition_raw["accepted"], f"{path}.transition.accepted"),
            stale_action=_bool(
                transition_raw["stale_action"], f"{path}.transition.stale_action"
            ),
            stale_reason=_optional_nonempty_string(
                transition_raw["stale_reason"], f"{path}.transition.stale_reason"
            ),
        )
        canonical_steps.append(
            {
                "index": index,
                "pre_semantic_digest": current_digest,
                "action": portable_action,
                "transition": {
                    "schema": PORTABLE_REPLAY_TRANSITION_SCHEMA,
                    "observation": next_portable,
                    "observation_semantic_digest": next_digest,
                    "reward": transition.reward,
                    "reward_perspective_role": transition.reward_perspective_role,
                    "terminated": transition.terminated,
                    "truncated": transition.truncated,
                    "accepted": transition.accepted,
                    "stale_action": transition.stale_action,
                    "stale_reason": transition.stale_reason,
                },
            }
        )
        current_portable = next_portable
        current_digest = next_digest
        ended = transition.terminated or transition.truncated

    _require_digest_value(
        raw["final_semantic_digest"],
        current_digest,
        "portable_replay.final_semantic_digest",
    )
    canonical = {
        "schema": PORTABLE_REPLAY_ARTIFACT_SCHEMA,
        "replay_id": replay_id,
        "fixture_id": fixture_id,
        "contracts": dict(_PORTABLE_CONTRACTS),
        "initial": {
            "observation": initial_portable,
            "semantic_digest": _semantic_digest(initial_portable),
        },
        "step_count": step_count,
        "steps": canonical_steps,
        "final_semantic_digest": current_digest,
    }
    _reject_portable_leakage(canonical)
    return canonical


def record_controller_exact_replay(
    simulation: IsolatedSimulationEnv,
    actions: Iterable[Mapping[str, Any]],
    *,
    replay_id: str,
    fixture_id: str,
    metadata: RunMetadata | Mapping[str, Any],
) -> dict[str, Any]:
    """Record fixed-hidden-RNG evidence and restore the owned EngineState root."""

    simulation = _isolated_simulation(simulation)
    replay_id = _artifact_id(replay_id, "replay_id")
    fixture_id = _artifact_id(fixture_id, "fixture_id")
    run_metadata = _run_metadata(metadata)
    _validate_metadata_contracts(run_metadata)
    _require_runtime_identity(simulation, run_metadata)
    concrete_actions = _concrete_actions(actions)
    if not concrete_actions:
        raise ValueError("a controller exact replay requires at least one action")

    def record(initial: _ExactPosition) -> dict[str, Any]:
        steps: list[dict[str, Any]] = []
        current = initial
        last_result: SanitizedTransitionOutcome | None = None
        for index, action in enumerate(concrete_actions):
            if last_result is not None and (
                last_result.terminated or last_result.truncated
            ):
                raise ValueError("exact replay continues after episode end")
            legal = simulation.action_set()
            if action not in legal.actions:
                raise RuntimeError(
                    f"exact replay action {index} is not in the authoritative action set"
                )
            result = simulation.step(deepcopy(action))
            if not result.accepted or result.stale_action:
                raise RuntimeError(
                    f"exact replay action {index} was not accepted from its root"
                )
            post = _capture_exact_position(simulation)
            _require_returned_observation_matches(result, post, index)
            steps.append(_exact_step_record(index, action, current, result, post))
            current = post
            last_result = result

        assert last_result is not None
        artifact = {
            "schema": CONTROLLER_EXACT_REPLAY_ARTIFACT_SCHEMA,
            "policy_usable": False,
            "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
            "replay_id": replay_id,
            "fixture_id": fixture_id,
            "metadata": run_metadata.to_dict(),
            "initial": _exact_position_record(initial),
            "step_count": len(steps),
            "steps": steps,
            "final": _exact_final_record(current, truncated=last_result.truncated),
        }
        validate_controller_exact_replay_artifact(artifact)
        return artifact

    return _run_from_owned_engine_root(simulation, record)


def verify_controller_exact_replay(
    simulation: IsolatedSimulationEnv,
    artifact: Mapping[str, Any],
) -> dict[str, Any]:
    """Re-run one controller diagnostic artifact from the same exact root."""

    simulation = _isolated_simulation(simulation)
    canonical = _canonical_exact_artifact(artifact)
    metadata = RunMetadata.from_dict(canonical["metadata"])
    _require_runtime_identity(simulation, metadata)

    def verify(initial: _ExactPosition) -> int:
        _match("initial", canonical["initial"], _exact_position_record(initial))
        current = initial
        last_result: SanitizedTransitionOutcome | None = None
        for index, expected_step in enumerate(canonical["steps"]):
            actor = _active_actor(current.observation, f"steps[{index}].pre")
            _match(
                f"steps[{index}].pre",
                expected_step["pre"],
                {**_exact_position_record(current), **actor},
            )
            legal = simulation.action_set()
            if expected_step["action"] not in legal.actions:
                raise ReplayMismatchError(
                    f"steps[{index}].action",
                    expected_step["action"],
                    tuple(legal.actions),
                )
            result = simulation.step(deepcopy(expected_step["action"]))
            post = _capture_exact_position(simulation)
            _require_returned_observation_matches(result, post, index)
            actual_step = _exact_step_record(
                index, expected_step["action"], current, result, post
            )
            _match(f"steps[{index}]", expected_step, actual_step)
            current = post
            last_result = result
        assert last_result is not None
        _match(
            "final",
            canonical["final"],
            _exact_final_record(current, truncated=last_result.truncated),
        )
        return len(canonical["steps"])

    steps_verified = _run_from_owned_engine_root(simulation, verify)
    return {
        "schema": CONTROLLER_EXACT_REPLAY_VERIFICATION_SCHEMA,
        "policy_usable": False,
        "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
        "replay_id": canonical["replay_id"],
        "fixture_id": canonical["fixture_id"],
        "verified": True,
        "steps_verified": steps_verified,
        "base_restored": True,
    }


def validate_controller_exact_replay_artifact(value: Mapping[str, Any]) -> None:
    _canonical_exact_artifact(value)


def _canonical_exact_artifact(value: Mapping[str, Any]) -> dict[str, Any]:
    raw = _mapping(value, "controller_exact_replay")
    _exact_keys(
        raw,
        {
            "schema",
            "policy_usable",
            "rng_semantics",
            "replay_id",
            "fixture_id",
            "metadata",
            "initial",
            "step_count",
            "steps",
            "final",
        },
        "controller_exact_replay",
    )
    if raw["schema"] != CONTROLLER_EXACT_REPLAY_ARTIFACT_SCHEMA:
        raise ValueError("unsupported controller exact replay schema")
    if _bool(raw["policy_usable"], "controller_exact_replay.policy_usable"):
        raise ValueError("controller exact replay must set policy_usable=false")
    if raw["rng_semantics"] != FIXED_HIDDEN_RNG_EXACT_REPLAY:
        raise ValueError("controller exact replay must declare fixed hidden RNG")
    metadata = RunMetadata.from_dict(
        _mapping(raw["metadata"], "controller_exact_replay.metadata")
    )
    _validate_metadata_contracts(metadata)
    initial = _exact_position_from_raw(
        raw["initial"], "controller_exact_replay.initial"
    )
    step_count = _nonnegative_int(
        raw["step_count"], "controller_exact_replay.step_count"
    )
    if step_count < 1:
        raise ValueError("controller exact replay requires at least one step")
    step_values = _list(raw["steps"], "controller_exact_replay.steps")
    if len(step_values) != step_count:
        raise ValueError("controller exact replay steps length must equal step_count")

    previous = initial
    ended = False
    steps: list[dict[str, Any]] = []
    for index, value_step in enumerate(step_values):
        if ended:
            raise ValueError(
                "controller exact replay contains a step after episode end"
            )
        path = f"controller_exact_replay.steps[{index}]"
        step = _mapping(value_step, path)
        _exact_keys(step, {"index", "action", "pre", "outcome", "post"}, path)
        if _nonnegative_int(step["index"], f"{path}.index") != index:
            raise ValueError("controller exact replay indexes must be contiguous")
        action = deepcopy(dict(_mapping(step["action"], f"{path}.action")))
        validate_action(action)
        pre = _exact_pre_from_raw(step["pre"], f"{path}.pre")
        if _exact_position_only(pre) != previous:
            raise ValueError(f"{path}.pre does not chain from previous state")
        if action.get("team_ref") != pre["team_ref"]:
            raise ValueError(f"{path}.action team ref does not match its actor")
        if "troop_ref" in action and action.get("troop_ref") != pre["troop_ref"]:
            raise ValueError(f"{path}.action troop ref does not match its actor")
        outcome = _exact_outcome_from_raw(step["outcome"], f"{path}.outcome")
        if outcome["reward_perspective_team_ref"] != action.get("team_ref"):
            raise ValueError(
                f"{path}.outcome reward perspective does not match the action team"
            )
        post = _exact_position_from_raw(step["post"], f"{path}.post")
        steps.append(
            {
                "index": index,
                "action": action,
                "pre": pre,
                "outcome": outcome,
                "post": post,
            }
        )
        previous = post
        ended = outcome["terminated"] or outcome["truncated"]

    final = _exact_final_from_raw(raw["final"], "controller_exact_replay.final")
    if _exact_position_only(final) != previous:
        raise ValueError("controller exact replay final does not match final step")
    last = steps[-1]["outcome"]
    if final["terminal"] != last["terminated"]:
        raise ValueError("controller exact replay final terminal mismatch")
    if final["truncated"] != last["truncated"]:
        raise ValueError("controller exact replay final truncation mismatch")
    return {
        "schema": CONTROLLER_EXACT_REPLAY_ARTIFACT_SCHEMA,
        "policy_usable": False,
        "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
        "replay_id": _artifact_id(
            raw["replay_id"], "controller_exact_replay.replay_id"
        ),
        "fixture_id": _artifact_id(
            raw["fixture_id"], "controller_exact_replay.fixture_id"
        ),
        "metadata": metadata.to_dict(),
        "initial": initial,
        "step_count": step_count,
        "steps": steps,
        "final": final,
    }


def _exact_step_record(
    index: int,
    action: Mapping[str, Any],
    pre: _ExactPosition,
    result: SanitizedTransitionOutcome,
    post: _ExactPosition,
) -> dict[str, Any]:
    return {
        "index": index,
        "action": deepcopy(dict(action)),
        "pre": {
            **_exact_position_record(pre),
            **_active_actor(pre.observation, f"steps[{index}].pre"),
        },
        "outcome": {
            "accepted": result.accepted,
            "stale_action": result.stale_action,
            "stale_reason": result.stale_reason,
            "reward": result.reward,
            "reward_perspective_team_ref": result.reward_perspective_team_ref,
            "reward_perspective_role": result.reward_perspective_role,
            "terminated": result.terminated,
            "truncated": result.truncated,
        },
        "post": _exact_position_record(post),
    }


def _exact_final_record(position: _ExactPosition, *, truncated: bool) -> dict[str, Any]:
    result = _mapping(position.observation["result"], "observation.result")
    return {
        **_exact_position_record(position),
        "terminal": _bool(result.get("terminal"), "observation.result.terminal"),
        "truncated": _bool(truncated, "truncated"),
        "draw": _bool(result.get("draw"), "observation.result.draw"),
        "winner_team_ref": result.get("winner_team_ref"),
        "winner_role": result.get("winner_role"),
        "loser_team_ref": result.get("loser_team_ref"),
        "loser_role": result.get("loser_role"),
    }


def _capture_exact_position(simulation: IsolatedSimulationEnv) -> _ExactPosition:
    before = simulation.state_hash()
    observation = simulation.observe()
    after = simulation.state_hash()
    if before != after:
        raise RuntimeError("engine state drifted while capturing exact replay position")
    return _ExactPosition(
        engine_state_hash=_sha256_digest(after, "engine_state_hash"),
        semantic_digest=_json_digest(dict(observation)),
        observation=owned_agent_observation(observation),
    )


def _require_returned_observation_matches(
    result: SanitizedTransitionOutcome,
    position: _ExactPosition,
    index: int,
) -> None:
    if _json_digest(dict(result.observation)) != position.semantic_digest:
        raise RuntimeError(
            f"exact replay step {index} observation drifted before next RPC"
        )


T = TypeVar("T")


def _run_from_owned_engine_root(
    simulation: IsolatedSimulationEnv,
    operation: Callable[[_ExactPosition], T],
) -> T:
    root: EngineState | None = None
    initial: _ExactPosition | None = None
    result: T | None = None
    primary: BaseException | None = None
    try:
        # Materialize the complete public identity surface before defining the
        # root. Lazy opaque allocations are part of EngineState identity, even
        # though their values remain controller-private in this artifact.
        simulation.observe()
        root = simulation.snapshot()
        # Snapshot capture invalidates the bridge lease. Restoring the just-captured
        # root is an exact no-op on EngineState but explicitly refreshes the Python
        # controller boundary before the first recorded action.
        root.restore()
        initial = _capture_exact_position(simulation)
        if root.state_hash != initial.engine_state_hash:
            raise RuntimeError("owned EngineState does not match exact replay root")
        result = operation(initial)
    except BaseException as error:  # noqa: BLE001 - owned state must always clean up
        primary = error

    cleanup_errors: list[BaseException] = []
    if root is not None:
        try:
            root.restore()
            restored = _capture_exact_position(simulation)
            if initial is not None and (
                restored.engine_state_hash != initial.engine_state_hash
                or restored.semantic_digest != initial.semantic_digest
            ):
                raise RuntimeError("exact replay cleanup did not restore its root")
        except BaseException as error:  # noqa: BLE001 - preserve cleanup evidence
            cleanup_errors.append(error)
        try:
            if not root.release():
                raise RuntimeError("owned EngineState disappeared before release")
        except BaseException as error:  # noqa: BLE001 - preserve cleanup evidence
            cleanup_errors.append(error)

    if primary is not None and cleanup_errors:
        raise BaseExceptionGroup(
            "controller exact replay failed and cleanup was incomplete",
            [primary, *cleanup_errors],
        )
    if primary is not None:
        raise primary
    if cleanup_errors:
        raise BaseExceptionGroup(
            "controller exact replay cleanup failed", cleanup_errors
        )
    assert result is not None
    return result


def _require_runtime_identity(
    simulation: IsolatedSimulationEnv, metadata: RunMetadata
) -> None:
    ping = _mapping(simulation.ping(), "ping")
    expected = {
        "protocol": metadata.schemas.get("protocol"),
        "bridge": metadata.bridge.name,
        "bridge_version": metadata.bridge.version,
        "game_version": metadata.game.version,
        "unity_version": metadata.game.unity_version,
        "runtime_platform": metadata.game.runtime_platform,
    }
    for field, expected_value in expected.items():
        actual = _nonempty_string(ping.get(field), f"ping.{field}")
        if actual != expected_value:
            raise ValueError(
                f"exact replay metadata {field} does not match current runtime"
            )


def _validate_metadata_contracts(metadata: RunMetadata) -> None:
    required = {
        "action": ACTION_SCHEMA,
        "observation": AGENT_OBSERVATION_SCHEMA,
        "protocol": PROTOCOL_VERSION,
    }
    for name, expected in required.items():
        actual = metadata.schemas.get(name)
        if actual != expected:
            raise ValueError(
                f"exact replay metadata.schemas.{name} must be {expected!r}, "
                f"got {actual!r}"
            )


def _concrete_actions(actions: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(actions, (str, bytes, Mapping)):
        raise TypeError("actions must be an iterable of concrete action objects")
    result: list[dict[str, Any]] = []
    for index, action in enumerate(actions):
        if not isinstance(action, Mapping):
            raise TypeError(f"actions[{index}] must be an object")
        validate_action(action)
        result.append(deepcopy(dict(action)))
    return result


def _run_metadata(value: RunMetadata | Mapping[str, Any]) -> RunMetadata:
    if isinstance(value, RunMetadata):
        return value
    return RunMetadata.from_dict(_mapping(value, "metadata"))


def _isolated_simulation(value: Any) -> IsolatedSimulationEnv:
    if not isinstance(value, IsolatedSimulationEnv):
        raise TypeError("controller exact replay requires IsolatedSimulationEnv")
    return value


def _active_actor(observation: Mapping[str, Any], path: str) -> dict[str, str]:
    turn = _mapping(observation.get("turn"), f"{path}.turn")
    troop_ref = _nonempty_string(turn.get("active_troop_ref"), f"{path}.troop_ref")
    team_ref = _nonempty_string(turn.get("active_team_ref"), f"{path}.team_ref")
    return {"troop_ref": troop_ref, "team_ref": team_ref}


def _exact_position_record(position: _ExactPosition) -> dict[str, str]:
    return {
        "engine_state_hash": position.engine_state_hash,
        "semantic_digest": position.semantic_digest,
    }


def _exact_position_from_raw(value: Any, path: str) -> dict[str, str]:
    raw = _mapping(value, path)
    _exact_keys(raw, {"engine_state_hash", "semantic_digest"}, path)
    return {
        "engine_state_hash": _sha256_digest(
            raw["engine_state_hash"], f"{path}.engine_state_hash"
        ),
        "semantic_digest": _sha256_digest(
            raw["semantic_digest"], f"{path}.semantic_digest"
        ),
    }


def _exact_pre_from_raw(value: Any, path: str) -> dict[str, Any]:
    raw = _mapping(value, path)
    _exact_keys(
        raw,
        {"engine_state_hash", "semantic_digest", "troop_ref", "team_ref"},
        path,
    )
    return {
        **_exact_position_from_raw(
            {
                "engine_state_hash": raw["engine_state_hash"],
                "semantic_digest": raw["semantic_digest"],
            },
            path,
        ),
        "troop_ref": _nonempty_string(raw["troop_ref"], f"{path}.troop_ref"),
        "team_ref": _nonempty_string(raw["team_ref"], f"{path}.team_ref"),
    }


def _exact_position_only(value: Mapping[str, Any]) -> dict[str, str]:
    return {
        "engine_state_hash": value["engine_state_hash"],
        "semantic_digest": value["semantic_digest"],
    }


def _exact_outcome_from_raw(value: Any, path: str) -> dict[str, Any]:
    raw = _mapping(value, path)
    _exact_keys(
        raw,
        {
            "accepted",
            "stale_action",
            "stale_reason",
            "reward",
            "reward_perspective_team_ref",
            "reward_perspective_role",
            "terminated",
            "truncated",
        },
        path,
    )
    accepted = _bool(raw["accepted"], f"{path}.accepted")
    stale = _bool(raw["stale_action"], f"{path}.stale_action")
    if not accepted or stale:
        raise ValueError(f"{path} must describe an accepted non-stale action")
    stale_reason = _optional_nonempty_string(
        raw["stale_reason"], f"{path}.stale_reason"
    )
    if stale_reason is not None:
        raise ValueError(f"{path}.stale_reason must be null for an accepted action")
    terminated = _bool(raw["terminated"], f"{path}.terminated")
    truncated = _bool(raw["truncated"], f"{path}.truncated")
    if terminated and truncated:
        raise ValueError(f"{path} cannot terminate and truncate")
    return {
        "accepted": True,
        "stale_action": False,
        "stale_reason": None,
        "reward": _finite_number(raw["reward"], f"{path}.reward"),
        "reward_perspective_team_ref": _nonempty_string(
            raw["reward_perspective_team_ref"],
            f"{path}.reward_perspective_team_ref",
        ),
        "reward_perspective_role": validate_battle_role(raw["reward_perspective_role"]),
        "terminated": terminated,
        "truncated": truncated,
    }


def _exact_final_from_raw(value: Any, path: str) -> dict[str, Any]:
    raw = _mapping(value, path)
    _exact_keys(
        raw,
        {
            "engine_state_hash",
            "semantic_digest",
            "terminal",
            "truncated",
            "draw",
            "winner_team_ref",
            "winner_role",
            "loser_team_ref",
            "loser_role",
        },
        path,
    )
    terminal = _bool(raw["terminal"], f"{path}.terminal")
    truncated = _bool(raw["truncated"], f"{path}.truncated")
    draw = _bool(raw["draw"], f"{path}.draw")
    if terminal and truncated:
        raise ValueError(f"{path} cannot terminate and truncate")
    winner_ref = _optional_nonempty_string(
        raw["winner_team_ref"], f"{path}.winner_team_ref"
    )
    loser_ref = _optional_nonempty_string(
        raw["loser_team_ref"], f"{path}.loser_team_ref"
    )
    winner_role = _optional_role(raw["winner_role"], f"{path}.winner_role")
    loser_role = _optional_role(raw["loser_role"], f"{path}.loser_role")
    outcome_values = (winner_ref, loser_ref, winner_role, loser_role)
    if not terminal:
        if draw or any(item is not None for item in outcome_values):
            raise ValueError(f"{path} nonterminal result must not name an outcome")
    elif draw:
        if any(item is not None for item in outcome_values):
            raise ValueError(f"{path} draw must not name winner or loser")
    elif (
        winner_ref is None
        or loser_ref is None
        or winner_role is None
        or loser_role is None
        or winner_ref == loser_ref
        or winner_role == loser_role
    ):
        raise ValueError(f"{path} win requires distinct team refs and roles")
    return {
        **_exact_position_from_raw(
            {
                "engine_state_hash": raw["engine_state_hash"],
                "semantic_digest": raw["semantic_digest"],
            },
            path,
        ),
        "terminal": terminal,
        "truncated": truncated,
        "draw": draw,
        "winner_team_ref": winner_ref,
        "winner_role": winner_role,
        "loser_team_ref": loser_ref,
        "loser_role": loser_role,
    }


def _require_action_actor_matches_observation(
    action: Mapping[str, Any], observation: Mapping[str, Any], path: str
) -> None:
    turn = _mapping(observation.get("turn"), f"{path}.observation.turn")
    if action.get("team_role") != turn.get("active_team_role"):
        raise ValueError(f"{path} team role does not match active team role")
    if "troop_alias" in action and action.get("troop_alias") != turn.get(
        "active_troop_alias"
    ):
        raise ValueError(f"{path} troop alias does not match active troop alias")
    if "commander_alias" in action:
        commanders = _list(
            observation.get("commanders"), f"{path}.observation.commanders"
        )
        matches = [
            _mapping(value, f"{path}.observation.commanders[{index}]")
            for index, value in enumerate(commanders)
            if isinstance(value, Mapping)
            and value.get("commander_alias") == action.get("commander_alias")
        ]
        if len(matches) != 1:
            raise ValueError(f"{path} commander alias is not currently observed")
        if matches[0].get("team_role") != action.get("team_role"):
            raise ValueError(f"{path} commander and action team roles disagree")


def _reject_portable_leakage(value: Any, path: str = "portable_replay") -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if type(key) is not str:
                raise TypeError(f"{path} keys must be strings")
            lowered = key.lower()
            if lowered in _FORBIDDEN_PORTABLE_KEYS or lowered.endswith(
                ("_ref", "_refs")
            ):
                raise ValueError(f"{path}.{key} is forbidden in portable replay")
            _reject_portable_leakage(child, f"{path}.{key}")
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            _reject_portable_leakage(child, f"{path}[{index}]")
        return
    if isinstance(value, tuple):
        raise TypeError(f"{path} must use JSON arrays, not tuples")
    if isinstance(value, str) and _contains_private_value(value):
        raise ValueError(f"{path} contains a controller or opaque reference value")


def _semantic_digest(value: Mapping[str, Any]) -> str:
    return _json_digest(value)


def _json_digest(value: Mapping[str, Any]) -> str:
    payload = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _dummy_ref(prefix: str, index: int) -> str:
    # Throwaway refs exist only while invoking authoritative source validators.
    # Alias assignment never reads, decodes, or sorts real opaque reference text.
    payload = index.to_bytes(16, "big")
    return prefix + base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _prefix_for_kind(kind: str) -> str:
    if kind == "troop":
        return TROOP_REF_PREFIX
    if kind == "commander":
        return COMMANDER_REF_PREFIX
    if kind == "map-entity":
        return MAP_ENTITY_REF_PREFIX
    raise AssertionError(f"unsupported alias kind: {kind}")


def _alias(value: Any, kind: str, path: str) -> str:
    text = _nonempty_string(value, path)
    match = _ALIAS_PATTERN.fullmatch(text)
    if match is None or match.group(1) != kind:
        raise ValueError(f"{path} must be a {kind} episode alias")
    ordinal = int(match.group(2))
    if str(ordinal) != match.group(2):
        raise ValueError(f"{path} alias ordinal must be canonical")
    return text


def _artifact_id(value: Any, path: str) -> str:
    text = _nonempty_string(value, path)
    if _ARTIFACT_ID_PATTERN.fullmatch(text) is None:
        raise ValueError(
            f"{path} must contain 1-128 ASCII letters, digits, dots, dashes or underscores"
        )
    if _contains_private_value(text):
        raise ValueError(f"{path} must not use a controller or opaque namespace")
    return text


def _contains_private_value(value: str) -> bool:
    return bool(
        _OPAQUE_REF_TEXT_PATTERN.search(value)
        or _PRIVATE_TOKEN_TEXT_PATTERN.search(value)
        or any(marker in value for marker in _PRIVATE_HANDLE_TEXT_MARKERS)
    )


def _require_digest_value(value: Any, expected: str, path: str) -> None:
    actual = _sha256_digest(value, path)
    if actual != expected:
        raise ValueError(f"{path} does not match its canonical semantic payload")


def _match(path: str, expected: Any, actual: Any) -> None:
    if expected != actual:
        raise ReplayMismatchError(path, expected, actual)


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    return value


def _list(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{path} must be a list")
    return value


def _exact_keys(value: Mapping[str, Any], required: set[str], path: str) -> None:
    missing = sorted(required - set(value))
    extra = sorted(set(value) - required)
    if missing:
        raise ValueError(f"{path} is missing required fields: {missing}")
    if extra:
        raise ValueError(f"{path} contains unsupported fields: {extra}")


def _nonempty_string(value: Any, path: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{path} must be an exact string")
    if not value.strip():
        raise ValueError(f"{path} must be non-empty")
    return value


def _optional_nonempty_string(value: Any, path: str) -> str | None:
    if value is None:
        return None
    return _nonempty_string(value, path)


def _sha256_digest(value: Any, path: str) -> str:
    text = _nonempty_string(value, path)
    if len(text) != 64 or any(
        character not in "0123456789abcdef" for character in text
    ):
        raise ValueError(f"{path} must be a lowercase SHA-256 digest")
    return text


def _bool(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{path} must be a boolean")
    return value


def _nonnegative_int(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    if value < 0:
        raise ValueError(f"{path} must be non-negative")
    return value


def _finite_number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{path} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{path} must be finite")
    return number


def _optional_role(value: Any, path: str) -> BattleRole | None:
    if value is None:
        return None
    try:
        return validate_battle_role(value)
    except (TypeError, ValueError) as error:
        raise type(error)(f"{path} is not a valid battle role") from error


__all__ = [
    "CONTROLLER_EXACT_REPLAY_ARTIFACT_SCHEMA",
    "CONTROLLER_EXACT_REPLAY_VERIFICATION_SCHEMA",
    "PORTABLE_REPLAY_ACTION_SCHEMA",
    "PORTABLE_REPLAY_ALIAS_SCHEMA",
    "PORTABLE_REPLAY_ARTIFACT_SCHEMA",
    "PORTABLE_REPLAY_OBSERVATION_SCHEMA",
    "PORTABLE_REPLAY_TRANSITION_SCHEMA",
    "PortableReplayStep",
    "ReplayMismatchError",
    "portable_replay_digest",
    "record_controller_exact_replay",
    "record_portable_replay",
    "validate_controller_exact_replay_artifact",
    "validate_portable_replay_artifact",
    "verify_controller_exact_replay",
]
