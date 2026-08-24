from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import random
import secrets
import socketserver
import threading
from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable, NoReturn

from . import __version__
from .actions import (
    ACTION_SCHEMA,
    ACTION_SET_INCOMPLETE_REASON_SCHEMA,
    SPELL_TARGET_SCHEMA,
    STALE_REASON_SCHEMA,
    validate_action,
    validate_action_set,
    validate_spell_choice,
    validate_spell_target_options,
)
from .battle_role import BattleRole, BattleRoleBijection
from .decision_binding import (
    CONTROLLER_SESSION_SCHEMA,
    DECISION_BINDING_SCHEMA,
    generate_decision_token,
    validate_controller_session,
    validate_decision_token,
)
from .agents.contracts import LEGAL_ACTION_SET_SCHEMA
from .capabilities import CAPABILITY_SCHEMA, FAKE_CAPABILITY_PROFILE
from .engine_state import (
    ENGINE_STATE_FORK_SCHEMA,
    ENGINE_STATE_HANDLE_SCHEMA,
    ENGINE_STATE_HASH_SCHEMA,
    ENGINE_STATE_RELEASE_SCHEMA,
    ENGINE_STATE_RESTORE_SCHEMA,
    ENGINE_STATE_STEP_SCHEMA,
    EXACT_REPLAY_TRANSITION_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_SCHEMA,
    FIXED_HIDDEN_RNG_EXACT_REPLAY,
    SANITIZED_TRANSITION_SCHEMA,
    SIMULATION_METRICS_SCHEMA,
)
from .fixtures import (
    FIXTURE_EXECUTION_BACKEND,
    FIXTURE_EXECUTION_SCHEMA,
    FIXTURE_PROBE_SCHEMA,
    FIXTURE_RNG_SEMANTICS,
    fixture_descriptor_digest,
    validate_fixture_descriptor,
)
from .observation import (
    AGENT_OBSERVATION_SCHEMA,
    OBSERVATION_SCHEMA,
    RAW_OBSERVATION_SCHEMA,
    SPELL_CATALOG_SCHEMA,
    TROOP_ABILITY_CATALOG_SCHEMA,
)
from .opaque_identity import (
    COMMANDER_REF_PREFIX,
    MAP_ENTITY_REF_PREFIX,
    OPAQUE_BATTLE_IDENTITY_SCHEMA,
    TEAM_REF_PREFIX,
    TROOP_REF_PREFIX,
    CommanderRef,
    MapEntityRef,
    OpaqueBattleRefKind,
    TeamRef,
    TroopRef,
    validate_commander_ref,
    validate_map_entity_ref,
    validate_team_ref,
    validate_troop_ref,
)
from .protocol import DEFAULT_HOST, DEFAULT_PORT, PROTOCOL_VERSION
from .stochastic import (
    CONTROLLER_REPRODUCIBLE,
    FAIR_STOCHASTIC_BRANCH_COMMIT_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_COMMIT_SCHEMA,
    FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_PROBE_SCHEMA,
    FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA,
    FAIR_STOCHASTIC_RNG_CONTROL_PROFILE,
    FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA,
    FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
    FAIR_STOCHASTIC_SESSION_RELEASE_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_SESSION_RELEASE_SCHEMA,
    FAIR_STOCHASTIC_SETTLING_PROFILE,
    INDEPENDENT_CONTINUATION_SAMPLES,
    canonical_fair_stochastic_runtime_identity_sha256,
    fair_stochastic_runtime_identity,
    scrub_controller_seed_material,
    validate_fair_stochastic_probe_request,
    validate_fair_stochastic_runtime_preflight_request,
    validate_fair_stochastic_session_open_request,
    validate_fair_stochastic_session_release_request,
)
from .stochastic_frame_qualification import (
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA,
)


_SDK_SIMULATION_ID_PREFIX = "socrl-client-sim-"
_SDK_ENGINE_STATE_ID_PREFIX = "socrl-client-state-"
_SDK_SNAPSHOT_ID_PREFIX = "socrl-client-snapshot-"
_SDK_RESERVED_ID_PREFIX = "socrl-client-"
_SIMULATION_CREATION_TOKEN_PREFIX = "socrl-client-claim-"
_BRIDGE_GENERATED_SIMULATION_ID_PREFIX = "socrl-sim-"
_SDK_IDENTIFIER_HEX_LENGTH = 32
_SIMULATION_CREATION_TOKEN_HEX_LENGTH = 64
_SDK_SIMULATION_TOMBSTONE_CAPACITY = 4_096
_SDK_ENGINE_STATE_TOMBSTONE_CAPACITY = 8_192
_SDK_SNAPSHOT_TOMBSTONE_CAPACITY = 4_096
_CUSTOM_SIMULATION_ID_CAPACITY = 65_536
_FAKE_DECISION_ACTIVE_LEASE_CAPACITY = 1_024
_FAKE_DECISION_TERMINAL_CAPACITY = 4_096
_FAKE_DECISION_MAXIMUM_MEMBERS_PER_LEASE = 16_384
_FAKE_DECISION_BOUND_MEMBER_CAPACITY = 65_536
_FAKE_OPAQUE_REGISTRY_BASE_BYTES = 4_096
_FAKE_OPAQUE_BINDING_BYTES = 2_048
_AUTO_DECISION_TOKEN = object()


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _opaque_payload() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")


class _FakeOpaqueIdentityRegistry:
    """Private fake of one complete battle-local opaque identity authority.

    Internal integer keys exist only inside the deterministic fake mechanics.  The
    public values are independent CSPRNG references with disjoint kind prefixes.
    Allocation ordinals are retained solely for complete-state accounting; public
    producers never inspect reference text or use it as an ordering key.
    """

    _prefixes: dict[OpaqueBattleRefKind, str] = {
        "team_ref": TEAM_REF_PREFIX,
        "troop_ref": TROOP_REF_PREFIX,
        "commander_ref": COMMANDER_REF_PREFIX,
        "map_entity_ref": MAP_ENTITY_REF_PREFIX,
    }

    def __init__(self) -> None:
        self._lineage_key = secrets.token_bytes(32)
        self._allocation_domain = secrets.token_bytes(32)
        self._active: dict[OpaqueBattleRefKind, dict[int, str]] = {
            "team_ref": {},
            "troop_ref": {},
            "commander_ref": {},
            "map_entity_ref": {},
        }
        self._reverse: dict[str, tuple[OpaqueBattleRefKind, int]] = {}
        self._ordinals: dict[tuple[OpaqueBattleRefKind, int], int] = {}
        self._issued = 0

    @classmethod
    def from_snapshot(
        cls, snapshot: Mapping[str, Any], *, fork_destination: bool = False
    ) -> _FakeOpaqueIdentityRegistry:
        registry = cls.__new__(cls)
        registry._lineage_key = bytes(snapshot["lineage_key"])
        registry._allocation_domain = (
            secrets.token_bytes(32)
            if fork_destination
            else bytes(snapshot["allocation_domain"])
        )
        active_raw = snapshot["active"]
        registry._active = {
            "team_ref": {
                int(key): str(value)
                for key, value in active_raw["team_ref"].items()
            },
            "troop_ref": {
                int(key): str(value)
                for key, value in active_raw["troop_ref"].items()
            },
            "commander_ref": {
                int(key): str(value)
                for key, value in active_raw["commander_ref"].items()
            },
            "map_entity_ref": {
                int(key): str(value)
                for key, value in active_raw["map_entity_ref"].items()
            },
        }
        registry._reverse = {}
        for kind, entries in registry._active.items():
            for internal_id, opaque_ref in entries.items():
                if opaque_ref in registry._reverse:
                    raise ValueError("fake opaque registry snapshot contains a duplicate ref")
                registry._reverse[opaque_ref] = (kind, internal_id)
        registry._ordinals = {
            (str(kind), int(internal_id)): int(ordinal)  # type: ignore[misc]
            for kind, internal_id, ordinal in snapshot["ordinals"]
        }
        registry._issued = int(snapshot["issued"])
        if registry._issued < len(registry._reverse):
            raise ValueError("fake opaque registry issued count is inconsistent")
        return registry

    @property
    def lineage_key(self) -> bytes:
        return bytes(self._lineage_key)

    def reference(self, kind: OpaqueBattleRefKind, internal_id: int) -> str:
        existing = self._active[kind].get(internal_id)
        if existing is not None:
            return existing
        prefix = self._prefixes[kind]
        for _ in range(32):
            candidate = prefix + _opaque_payload()
            if candidate not in self._reverse:
                break
        else:
            raise RuntimeError("fake opaque identity allocation collision budget exhausted")
        self._issued += 1
        self._active[kind][internal_id] = candidate
        self._reverse[candidate] = (kind, internal_id)
        self._ordinals[(kind, internal_id)] = self._issued
        return candidate

    def resolve(self, kind: OpaqueBattleRefKind, value: object) -> int:
        if kind == "team_ref":
            opaque_ref = str(validate_team_ref(value))
        elif kind == "troop_ref":
            opaque_ref = str(validate_troop_ref(value))
        elif kind == "commander_ref":
            opaque_ref = str(validate_commander_ref(value))
        else:
            opaque_ref = str(validate_map_entity_ref(value))
        resolved = self._reverse.get(opaque_ref)
        if resolved is None or resolved[0] != kind:
            raise ValueError("opaque battle reference is unavailable for this lineage")
        return resolved[1]

    def snapshot(self) -> dict[str, Any]:
        return {
            "lineage_key": bytes(self._lineage_key),
            "allocation_domain": bytes(self._allocation_domain),
            "active": {
                kind: dict(entries) for kind, entries in self._active.items()
            },
            "ordinals": [
                (kind, internal_id, ordinal)
                for (kind, internal_id), ordinal in self._ordinals.items()
            ],
            "issued": self._issued,
        }

    def canonical_state(self) -> dict[str, Any]:
        # Lists are emitted in private allocation order, never in opaque-ref order.
        bindings = [
            {
                "kind": kind,
                "internal_id": internal_id,
                "opaque_ref": self._active[kind][internal_id],
                "ordinal": ordinal,
            }
            for (kind, internal_id), ordinal in self._ordinals.items()
        ]
        bindings.sort(key=lambda entry: int(entry["ordinal"]))
        return {
            "lineage_key": base64.b64encode(self._lineage_key).decode("ascii"),
            "allocation_domain": base64.b64encode(self._allocation_domain).decode(
                "ascii"
            ),
            "issued": self._issued,
            "bindings": bindings,
        }

    def metrics(self) -> dict[str, int]:
        active = len(self._reverse)
        return {
            "active_binding_count": active,
            "retired_binding_count": 0,
            "issued_binding_count": self._issued,
            "estimated_owned_bytes": (
                _FAKE_OPAQUE_REGISTRY_BASE_BYTES
                + _FAKE_OPAQUE_BINDING_BYTES * self._issued
            ),
        }


def _agent_observation_from_wire(observation: Mapping[str, Any]) -> dict[str, Any]:
    """Closed token-free projection used by the fake terminal result cache."""

    result = deepcopy(dict(observation))
    result.pop("control", None)
    result.pop("completeness", None)
    result["schema"] = AGENT_OBSERVATION_SCHEMA
    casualties = result.get("result", {}).get("casualties", {})
    casualties.pop("complete", None)
    for team in casualties.get("teams", []):
        team.pop("complete", None)
    return result


class _FakeDecisionLeaseRejected(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Decision lease request was rejected.")


@dataclass(slots=True)
class _FakeDecisionLease:
    token_binding: bytes
    owner_binding: bytes
    battle_identifier_binding: bytes
    lineage_binding: bytes
    state_hash_binding: bytes
    observation_binding: bytes
    actor_binding: bytes
    bound_action_set: dict[str, Any] | None = None
    member_documents: tuple[str, ...] = ()


@dataclass(slots=True)
class _FakeTerminalLease:
    owner_binding: bytes
    authority: object
    battle_identifier_binding: bytes
    lineage_binding: bytes
    action_binding: bytes | None
    request_binding: bytes | None
    result: dict[str, Any] | None


class _FakeDecisionLeaseRegistry:
    """Bounded owner/authority registry with exact-once fake step replay."""

    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)
        self._active: dict[object, _FakeDecisionLease] = {}
        self._terminal: OrderedDict[bytes, _FakeTerminalLease] = OrderedDict()
        self._high_water_active_lease_count = 0
        self._high_water_terminal_entry_count = 0
        self._high_water_bound_member_count = 0
        self._issued_lease_count = 0
        self._bound_action_set_count = 0
        self._consumed_lease_count = 0
        self._completed_execution_count = 0
        self._replayed_result_count = 0
        self._invalidated_lease_count = 0
        self._terminal_eviction_count = 0
        self._generic_rejection_count = 0
        self._resource_limit_rejection_count = 0
        self._identifier_collision_retry_count = 0
        self._execution_failure_count = 0
        self._payload_clone_failure_count = 0
        self._payload_cleanup_failure_count = 0

    def _bind(self, domain: str, value: bytes | str) -> bytes:
        raw = value if isinstance(value, bytes) else value.encode("utf-8")
        return hmac.new(
            self._key,
            domain.encode("ascii") + b"\x00" + raw,
            hashlib.sha256,
        ).digest()

    def _reject(self) -> NoReturn:
        self._generic_rejection_count += 1
        raise _FakeDecisionLeaseRejected()

    def _reject_resource_limit(self) -> NoReturn:
        self._resource_limit_rejection_count += 1
        self._reject()

    def _bound_member_count(self) -> int:
        return sum(len(lease.member_documents) for lease in self._active.values())

    def _update_high_water_marks(self) -> None:
        self._high_water_active_lease_count = max(
            self._high_water_active_lease_count, len(self._active)
        )
        self._high_water_terminal_entry_count = max(
            self._high_water_terminal_entry_count, len(self._terminal)
        )
        self._high_water_bound_member_count = max(
            self._high_water_bound_member_count, self._bound_member_count()
        )

    def _add_terminal(
        self, token_binding: bytes, terminal: _FakeTerminalLease
    ) -> None:
        if token_binding in self._terminal:
            raise RuntimeError("fake decision lease terminal invariant failed")
        if len(self._terminal) == _FAKE_DECISION_TERMINAL_CAPACITY:
            self._terminal.popitem(last=False)
            self._terminal_eviction_count += 1
        self._terminal[token_binding] = terminal
        self._update_high_water_marks()

    def _retire_active_as_invalidated(self, authority: object) -> None:
        lease = self._active.pop(authority, None)
        if lease is None:
            return
        self._add_terminal(
            lease.token_binding,
            _FakeTerminalLease(
                owner_binding=lease.owner_binding,
                authority=authority,
                battle_identifier_binding=lease.battle_identifier_binding,
                lineage_binding=lease.lineage_binding,
                action_binding=None,
                request_binding=None,
                result=None,
            ),
        )
        self._invalidated_lease_count += 1

    @staticmethod
    def _actor_document(battle: FakeBattle) -> str:
        actor = battle.actor_refs()
        return _canonical_json(actor)

    @staticmethod
    def _observation_document(battle: FakeBattle) -> str:
        return _canonical_json(battle.agent_observation())

    def invalidate(self, authority: object) -> None:
        self._retire_active_as_invalidated(authority)
        for terminal in self._terminal.values():
            if terminal.authority is authority:
                terminal.action_binding = None
                terminal.request_binding = None
                terminal.result = None

    def issue(
        self,
        *,
        authority: object,
        battle: FakeBattle,
        controller_session: object,
    ) -> str | None:
        owner = str(validate_controller_session(controller_session))
        self._retire_active_as_invalidated(authority)
        if battle.terminal():
            return None
        if len(self._active) >= _FAKE_DECISION_ACTIVE_LEASE_CAPACITY:
            self._reject_resource_limit()
        for _ in range(32):
            token = str(generate_decision_token())
            token_binding = self._bind("token", token)
            if token_binding not in self._terminal and all(
                lease.token_binding != token_binding for lease in self._active.values()
            ):
                break
            self._identifier_collision_retry_count += 1
        else:
            self._reject_resource_limit()
        lease = _FakeDecisionLease(
            token_binding=token_binding,
            owner_binding=self._bind("owner", owner),
            battle_identifier_binding=self._bind(
                "battle_identifier", battle.battle_identifier
            ),
            lineage_binding=self._bind(
                "lineage", battle._identity_registry.lineage_key
            ),
            state_hash_binding=self._bind("complete_state", battle.state_hash()),
            observation_binding=self._bind(
                "public_observation", self._observation_document(battle)
            ),
            actor_binding=self._bind("actor", self._actor_document(battle)),
        )
        self._active[authority] = lease
        self._issued_lease_count += 1
        self._update_high_water_marks()
        return token

    def _validated_active(
        self,
        *,
        authority: object,
        battle: FakeBattle,
        controller_session: object,
        battle_identifier: object,
        decision_token: object,
    ) -> _FakeDecisionLease:
        try:
            owner = str(validate_controller_session(controller_session))
            token = str(validate_decision_token(decision_token))
        except (TypeError, ValueError):
            self._reject()
        if type(battle_identifier) is not str or not battle_identifier:
            self._reject()
        identifier = battle_identifier
        lease = self._active.get(authority)
        if lease is None:
            self._reject()
        checks = (
            hmac.compare_digest(lease.token_binding, self._bind("token", token)),
            hmac.compare_digest(lease.owner_binding, self._bind("owner", owner)),
            hmac.compare_digest(
                lease.battle_identifier_binding,
                self._bind("battle_identifier", identifier),
            ),
            hmac.compare_digest(
                lease.lineage_binding,
                self._bind("lineage", battle._identity_registry.lineage_key),
            ),
            hmac.compare_digest(
                lease.state_hash_binding,
                self._bind("complete_state", battle.state_hash()),
            ),
            hmac.compare_digest(
                lease.observation_binding,
                self._bind("public_observation", self._observation_document(battle)),
            ),
            hmac.compare_digest(
                lease.actor_binding,
                self._bind("actor", self._actor_document(battle)),
            ),
        )
        if not all(checks):
            self._reject()
        return lease

    def bind_action_set(
        self,
        *,
        authority: object,
        battle: FakeBattle,
        controller_session: object,
        battle_identifier: object,
        decision_token: object,
    ) -> dict[str, Any]:
        lease = self._validated_active(
            authority=authority,
            battle=battle,
            controller_session=controller_session,
            battle_identifier=battle_identifier,
            decision_token=decision_token,
        )
        if lease.bound_action_set is not None:
            return deepcopy(lease.bound_action_set)
        action_set = battle.action_set()
        validate_action_set(action_set)
        member_documents = tuple(
            _canonical_json(member)
            for member in [*action_set["actions"], *action_set["spell_actions"]]
        )
        if len(member_documents) > _FAKE_DECISION_MAXIMUM_MEMBERS_PER_LEASE:
            self._reject_resource_limit()
        if (
            len(member_documents)
            > _FAKE_DECISION_BOUND_MEMBER_CAPACITY - self._bound_member_count()
        ):
            self._reject_resource_limit()
        lease.bound_action_set = deepcopy(action_set)
        lease.member_documents = member_documents
        self._bound_action_set_count += 1
        self._update_high_water_marks()
        return deepcopy(action_set)

    def authorize_spell(
        self,
        *,
        authority: object,
        battle: FakeBattle,
        controller_session: object,
        battle_identifier: object,
        decision_token: object,
        team_ref: object,
        commander_ref: object,
        spell_id: object,
    ) -> dict[str, Any]:
        lease = self._validated_active(
            authority=authority,
            battle=battle,
            controller_session=controller_session,
            battle_identifier=battle_identifier,
            decision_token=decision_token,
        )
        bound_action_set = lease.bound_action_set
        if bound_action_set is None:
            self._reject()
        try:
            requested_team = str(validate_team_ref(team_ref))
            requested_commander = str(validate_commander_ref(commander_ref))
        except (TypeError, ValueError):
            self._reject()
        if type(spell_id) is not int:
            self._reject()
        matches = [
            choice
            for choice in bound_action_set["spell_actions"]
            if choice["team_ref"] == requested_team
            and choice["commander_ref"] == requested_commander
            and choice["spell_id"] == spell_id
        ]
        if len(matches) != 1:
            self._reject()
        document = _canonical_json(matches[0])
        if document not in lease.member_documents:
            self._reject()
        return deepcopy(matches[0])

    @staticmethod
    def _bound_member_document(
        lease: _FakeDecisionLease, action: Mapping[str, Any]
    ) -> str | None:
        action_document = _canonical_json(action)
        if action_document in lease.member_documents:
            return action_document
        if action.get("type") != "cast_spell" or lease.bound_action_set is None:
            return None
        matches = [
            choice
            for choice in lease.bound_action_set["spell_actions"]
            if choice["team_ref"] == action.get("team_ref")
            and choice["commander_ref"] == action.get("commander_ref")
            and choice["spell_id"] == action.get("spell_id")
            and choice.get("spell") == action.get("spell")
            and choice["targeting"]["target_count"] == len(action.get("targets", []))
        ]
        if len(matches) != 1:
            return None
        document = _canonical_json(matches[0])
        return document if document in lease.member_documents else None

    def consume_or_replay(
        self,
        *,
        authority: object,
        battle: FakeBattle,
        controller_session: object,
        battle_identifier: object,
        decision_token: object,
        action: Mapping[str, Any],
        execute_exactly_once: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        try:
            owner = str(validate_controller_session(controller_session))
            token = str(validate_decision_token(decision_token))
        except (TypeError, ValueError):
            self._reject()
        if type(battle_identifier) is not str or not battle_identifier:
            self._reject()
        identifier = battle_identifier
        token_binding = self._bind("token", token)
        action_document = _canonical_json(action)
        action_binding = self._bind("action", action_document)
        request_binding = self._bind("step_request", action_document)
        terminal = self._terminal.get(token_binding)
        if terminal is not None:
            if not (
                terminal.authority is authority
                and hmac.compare_digest(terminal.owner_binding, self._bind("owner", owner))
                and hmac.compare_digest(
                    terminal.battle_identifier_binding,
                    self._bind("battle_identifier", identifier),
                )
                and hmac.compare_digest(
                    terminal.lineage_binding,
                    self._bind("lineage", battle._identity_registry.lineage_key),
                )
                and terminal.action_binding is not None
                and terminal.request_binding is not None
                and hmac.compare_digest(terminal.action_binding, action_binding)
                and hmac.compare_digest(terminal.request_binding, request_binding)
                and terminal.result is not None
            ):
                self._reject()
            self._terminal.move_to_end(token_binding)
            cached_result = terminal.result
            if cached_result is None:
                self._reject()
            try:
                replay = deepcopy(cached_result)
            except Exception:
                self._payload_clone_failure_count += 1
                self._reject()
            self._replayed_result_count += 1
            return replay

        lease = self._validated_active(
            authority=authority,
            battle=battle,
            controller_session=owner,
            battle_identifier=battle_identifier,
            decision_token=token,
        )
        if lease.bound_action_set is None:
            self._reject()
        if self._bound_member_document(lease, action) is None:
            self._reject()

        terminal = _FakeTerminalLease(
            owner_binding=lease.owner_binding,
            authority=authority,
            battle_identifier_binding=lease.battle_identifier_binding,
            lineage_binding=lease.lineage_binding,
            action_binding=action_binding,
            request_binding=request_binding,
            result=None,
        )
        self._add_terminal(token_binding, terminal)
        self._active.pop(authority, None)
        self._consumed_lease_count += 1
        try:
            result = execute_exactly_once()
        except Exception:
            # Keep the non-replayable tombstone: an ambiguous callback failure must
            # never make the consumed token executable again.
            self._execution_failure_count += 1
            self._reject()
        try:
            terminal.result = deepcopy(result)
        except Exception:
            self._payload_clone_failure_count += 1
            self._execution_failure_count += 1
            self._reject()
        self._completed_execution_count += 1
        return result

    def metrics(self) -> dict[str, Any]:
        return {
            "active_lease_count": len(self._active),
            "active_lease_capacity": _FAKE_DECISION_ACTIVE_LEASE_CAPACITY,
            "terminal_entry_count": len(self._terminal),
            "terminal_entry_capacity": _FAKE_DECISION_TERMINAL_CAPACITY,
            "bound_member_count": self._bound_member_count(),
            "bound_member_capacity": _FAKE_DECISION_BOUND_MEMBER_CAPACITY,
            "maximum_members_per_lease": (
                _FAKE_DECISION_MAXIMUM_MEMBERS_PER_LEASE
            ),
            "high_water_active_lease_count": (
                self._high_water_active_lease_count
            ),
            "high_water_terminal_entry_count": (
                self._high_water_terminal_entry_count
            ),
            "high_water_bound_member_count": (
                self._high_water_bound_member_count
            ),
            "issued_lease_count": self._issued_lease_count,
            "bound_action_set_count": self._bound_action_set_count,
            "consumed_lease_count": self._consumed_lease_count,
            "completed_execution_count": self._completed_execution_count,
            "replayed_result_count": self._replayed_result_count,
            "invalidated_lease_count": self._invalidated_lease_count,
            "terminal_eviction_count": self._terminal_eviction_count,
            "generic_rejection_count": self._generic_rejection_count,
            "resource_limit_rejection_count": (
                self._resource_limit_rejection_count
            ),
            "identifier_collision_retry_count": (
                self._identifier_collision_retry_count
            ),
            "execution_failure_count": self._execution_failure_count,
            "payload_clone_failure_count": self._payload_clone_failure_count,
            "payload_cleanup_failure_count": self._payload_cleanup_failure_count,
        }


class _FakeOwnerTombstoneCache:
    """Strictly bounded fake of the bridge's owner/domain recent-ID cache."""

    def __init__(self, capacity: int) -> None:
        if type(capacity) is not int or capacity <= 0:
            raise ValueError("tombstone capacity must be a positive integer")
        self.capacity = capacity
        self._entries: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self.insertions = 0
        self.evictions = 0
        self.already_absent_hits = 0
        self.authority_mismatch_rejects = 0

    def contains_identifier(self, identifier: str) -> bool:
        return identifier in self._entries

    def touch(self, identifier: str, owner: str, domain: str) -> None:
        existing = self._entries.get(identifier)
        if existing is not None:
            if existing != (owner, domain):
                self.authority_mismatch_rejects += 1
                raise RuntimeError(
                    "a recent identifier cannot be rebound to another authority domain"
                )
            self._entries.move_to_end(identifier)
            return
        self._entries[identifier] = (owner, domain)
        self.insertions += 1
        if len(self._entries) > self.capacity:
            self._entries.popitem(last=False)
            self.evictions += 1

    def acknowledge_absent(self, identifier: str, owner: str, domain: str) -> bool:
        existing = self._entries.get(identifier)
        if existing is None:
            return False
        if existing != (owner, domain):
            self.authority_mismatch_rejects += 1
            return False
        self.already_absent_hits += 1
        self._entries.move_to_end(identifier)
        return True

    def metrics(self) -> dict[str, int]:
        return {
            "count": len(self._entries),
            "capacity": self.capacity,
            "insertions": self.insertions,
            "evictions": self.evictions,
            "already_absent_hits": self.already_absent_hits,
            "authority_mismatch_rejects": self.authority_mismatch_rejects,
        }


class FakeBattle:
    """Tiny deterministic simulator used only to exercise platform plumbing."""

    turn_limit = 20
    board_width = 3
    board_height = 1

    def __init__(
        self,
        *,
        battle_identifier: str = "fake-battle",
        source_state_hash: str | None = None,
    ) -> None:
        self.battle_identifier = battle_identifier
        self.source_state_hash = source_state_hash
        self.snapshots: dict[str, dict[str, Any]] = {}
        self._next_snapshot_id = 1
        self.team_names = ["A", "B"]
        self.team_factions = [0, 1]
        self.commander_names = ["fake_commander_a", "fake_commander_b"]
        self.map_type = "Battle"
        self.quick_battle = True
        self._identity_registry = _FakeOpaqueIdentityRegistry()
        self._direct_decision_token: str | None = None
        self._direct_decision_state_hash: str | None = None
        self.reset(0)

    def reset(self, seed: int | None) -> dict[str, Any]:
        if seed is None:
            seed = 0
        if type(seed) is not int or seed < 0:
            raise ValueError("seed must be a nonnegative integer or null")
        self.snapshots.clear()
        self._identity_registry = _FakeOpaqueIdentityRegistry()
        self._allocate_root_identities()
        self._direct_decision_token = None
        self._direct_decision_state_hash = None
        self.seed = seed
        self.rng = random.Random(self.seed)
        self.turn = 0
        self.a_hp = 5
        self.b_hp = 5
        return self.observe()

    def _allocate_root_identities(self) -> None:
        # Public producer order is semantic role/structure order.  Allocation is
        # deliberately private and its resulting text is never an ordering key.
        for team_id in (0, 1):
            self._identity_registry.reference("team_ref", team_id)
        for troop_id in (0, 1):
            self._identity_registry.reference("troop_ref", troop_id)
        for commander_id in (10, 11):
            self._identity_registry.reference("commander_ref", commander_id)
        self._identity_registry.reference("map_entity_ref", 100)

    def _team_ref(self, team_id: int) -> TeamRef:
        return validate_team_ref(
            self._identity_registry.reference("team_ref", team_id)
        )

    def _troop_ref(self, troop_id: int) -> TroopRef:
        return validate_troop_ref(
            self._identity_registry.reference("troop_ref", troop_id)
        )

    def _commander_ref(self, commander_id: int) -> CommanderRef:
        return validate_commander_ref(
            self._identity_registry.reference("commander_ref", commander_id)
        )

    def _map_entity_ref(self, entity_id: int) -> MapEntityRef:
        return validate_map_entity_ref(
            self._identity_registry.reference("map_entity_ref", entity_id)
        )

    def role_bijection(self) -> BattleRoleBijection:
        return BattleRoleBijection(
            attacker_team_ref=self._team_ref(0),
            defender_team_ref=self._team_ref(1),
        )

    def actor_refs(self) -> dict[str, str | None]:
        if self.terminal():
            return {
                "troop_ref": None,
                "team_ref": None,
                "commander_ref": None,
            }
        return {
            "troop_ref": self._troop_ref(self.active_troop),
            "team_ref": self._team_ref(self.active_team),
            "commander_ref": self._commander_ref(10 + self.active_team),
        }

    def board_dimensions(self) -> dict[str, int]:
        return {"width": self.board_width, "height": self.board_height}

    @property
    def active_player(self) -> str:
        return "A" if self.turn % 2 == 0 else "B"

    @property
    def active_team(self) -> int:
        return 0 if self.active_player == "A" else 1

    @property
    def active_troop(self) -> int:
        return 0 if self.active_player == "A" else 1

    def observe_raw(self) -> dict[str, Any]:
        return {
            "schema": RAW_OBSERVATION_SCHEMA,
            "controller_private": True,
            "policy_visible": False,
            "seed": self.seed,
            "turn": self.turn,
            "active_player": self.active_player,
            "stacks": [
                {"id": "A0", "owner": "A", "hp": self.a_hp},
                {"id": "B0", "owner": "B", "hp": self.b_hp},
            ],
            "state_hash": self.state_hash(),
        }


    def observation_profile(self, samples: int = 8) -> dict[str, Any]:
        samples = int(samples)
        stage = {
            "count": samples,
            "mean_ms": 0.01,
            "p50_ms": 0.01,
            "min_ms": 0.01,
            "max_ms": 0.01,
        }
        return {
            "schema": "soc-observation-profile/0.5.2.5",
            "samples": samples,
            "observation_schema": OBSERVATION_SCHEMA,
            "battle_identifier": self.battle_identifier,
            "summary": {
                "capture_total": stage,
                "initial_serialize": stage,
                "initial_hash": stage,
                "stable_pass": {
                    "total": stage,
                    "identity_and_battle": stage,
                    "map": stage,
                    "turn": stage,
                    "teams": stage,
                    "troops": stage,
                    "commanders": stage,
                    "spell_catalog": stage,
                    "initiative": stage,
                    "result": stage,
                    "final_serialize": stage,
                    "final_hash": stage,
                    "assemble_observation": stage,
                },
            },
            "captures": [],
        }

    def step_profile(
        self,
        action: dict[str, Any],
        expected: dict[str, Any] | None = None,
        samples: int = 8,
    ) -> dict[str, Any]:
        samples = int(samples)
        root = {
            "seed": self.seed,
            "turn": self.turn,
            "a_hp": self.a_hp,
            "b_hp": self.b_hp,
            "rng_state": self.rng.getstate(),
            "team_names": deepcopy(self.team_names),
            "team_factions": list(self.team_factions),
            "commander_names": list(self.commander_names),
            "map_type": self.map_type,
            "quick_battle": self.quick_battle,
            "opaque_identity_registry": self._identity_registry.snapshot(),
        }
        root_hash = self.state_hash()
        captures = []
        try:
            for sample in range(samples):
                self._restore_state(deepcopy(root))
                self.step(dict(action), dict(expected or {}))
                captures.append(
                    {
                        "sample": sample,
                        "restore_ms": 0.01,
                        "timing": {
                            "resolve_actor_ms": 0.01,
                            "before_serialize_ms": 0.01,
                            "before_hash_ms": 0.01,
                            "expected_validation_ms": 0.01,
                            "legality_ms": 0.01,
                            "execute_action_ms": 0.01,
                            "settle_initial_serialize_ms": 0.01,
                            "settle_initial_hash_ms": 0.01,
                            "settle_ms": 0.02,
                            "settling_passes": 2,
                            "settle_passes": [],
                            "terminal_reward_ms": 0.01,
                            "observation_ms": 0.01,
                            "core_total_ms": 0.08,
                            "network_baseline_ms": 0.01,
                            "network_callback_ms": 0.08,
                            "network_cleanup_ms": 0.01,
                            "wrapped_total_ms": 0.10,
                            "result_json_serialize_ms": 0.01,
                            "result_json_chars": 100,
                        },
                    }
                )
        finally:
            self._restore_state(root)
        stage = {"count": samples, "mean_ms": 0.01, "p50_ms": 0.01, "min_ms": 0.01, "max_ms": 0.01}
        return {
            "schema": "soc-simulation-step-profile/0.5.3.2",
            "simulation_id": self.battle_identifier,
            "battle_identifier": self.battle_identifier,
            "samples": samples,
            "action": dict(action),
            "root_state_hash": root_hash,
            "captures": captures,
            "summary": {
                "wrapped_total": stage,
                "core_total": stage,
                "execute_action": stage,
                "settle": stage,
                "observation": stage,
                "network_baseline": stage,
                "network_cleanup": stage,
                "result_json_serialize": stage,
            },
        }

    def spell_catalog(self) -> dict[str, Any]:
        spells = [self._fake_spell_semantics()]
        payload = _canonical_json(spells).encode("utf-8")
        return {
            "schema": SPELL_CATALOG_SCHEMA,
            "catalog_id": hashlib.sha256(payload).hexdigest(),
            "complete": True,
            "spells": spells,
        }

    def spell_catalog_reference(self) -> dict[str, Any]:
        catalog = self.spell_catalog()
        return {
            "schema": SPELL_CATALOG_SCHEMA,
            "catalog_id": catalog["catalog_id"],
            "spell_count": len(catalog["spells"]),
        }

    def troop_ability_catalog(self) -> dict[str, Any]:
        abilities = [
            {
                "ability_id": 12,
                "ability": "FakeFocusedStrike",
                "name_key": "TroopAbilities/FakeFocusedStrike/Name",
                "description_key": "TroopAbilities/FakeFocusedStrike/Description",
                "category_id": 3,
                "category": "SummonMapEntity",
                "targeting_id": 6,
                "targeting": "EnemyWithinRadius3",
                "movement_cost": 0,
                "ends_turn": True,
                "can_be_aborted": False,
                "triggers_reload": False,
                "bacterias": [
                    {
                        "bacteria_id": 101,
                        "bacteria": "FakeAbilityBuff",
                        "duration": {
                            "type_id": 1,
                            "type": "BattleRound",
                            "value": 2,
                        },
                    }
                ],
                "summon": {
                    "kind": "map_entity",
                    "blueprint_id": 7,
                    "blueprint": "FakeBarrier",
                    "scaling_id": 0,
                    "scaling": "TroopSize",
                    "hp_per_stack_size": 3,
                },
            }
        ]
        payload = _canonical_json(abilities).encode("utf-8")
        return {
            "schema": TROOP_ABILITY_CATALOG_SCHEMA,
            "catalog_id": hashlib.sha256(payload).hexdigest(),
            "complete": True,
            "abilities": abilities,
        }

    def troop_ability_catalog_reference(self) -> dict[str, Any]:
        catalog = self.troop_ability_catalog()
        return {
            "schema": TROOP_ABILITY_CATALOG_SCHEMA,
            "catalog_id": catalog["catalog_id"],
            "ability_count": len(catalog["abilities"]),
        }

    def _legacy_observe(self) -> dict[str, Any]:
        terminal = self.terminal()
        a_alive = self.a_hp > 0
        b_alive = self.b_hp > 0
        if a_alive and b_alive:
            a_outcome = b_outcome = "draw" if terminal else "inconclusive"
            winner_team_id = loser_team_id = None
        elif a_alive:
            a_outcome, b_outcome = "victory", "defeat"
            winner_team_id, loser_team_id = 0, 1
        elif b_alive:
            a_outcome, b_outcome = "defeat", "victory"
            winner_team_id, loser_team_id = 1, 0
        else:
            a_outcome = b_outcome = "draw"
            winner_team_id = loser_team_id = None
        active_troop = None if terminal else self.active_troop
        active_team = None if terminal else self.active_team
        state_hash = self.state_hash()
        return {
            "schema": OBSERVATION_SCHEMA,
            "control": {
                "battle_identifier": self.battle_identifier,
                "state_hash": state_hash,
            },
            "battle": {
                "active": not terminal,
                "finalized": terminal,
                "quick_battle": self.quick_battle,
                "attacking_team_id": 0,
                "defending_team_id": 1,
            },
            "board": {
                **self.board_dimensions(),
                "map_type": self.map_type,
                "cells": [
                    {
                        "position": {"x": 0, "y": 0},
                        "elevation": 0,
                        "walkable_static": True,
                        "terrain": {
                            "theme_id": 0,
                            "type_id": 3,
                            "custom_type_id": 0,
                            "decoration_id": 0,
                            "effect_id": 0,
                            "water_id": 0,
                            "standalone_decoration_id": 0,
                            "road_id": 0,
                            "bridge_id": 0,
                        },
                        "occupant_troop_id": 0 if a_alive else None,
                        "map_entity_ids": [],
                        "blocking_map_entity_ids": [],
                        "interaction_map_entity_ids": [],
                    },
                    {
                        "position": {"x": 1, "y": 0},
                        "elevation": 0,
                        "walkable_static": True,
                        "terrain": {
                            "theme_id": 0,
                            "type_id": 3,
                            "custom_type_id": 0,
                            "decoration_id": 0,
                            "effect_id": 0,
                            "water_id": 0,
                            "standalone_decoration_id": 0,
                            "road_id": 0,
                            "bridge_id": 0,
                        },
                        "occupant_troop_id": None,
                        "map_entity_ids": [100],
                        "blocking_map_entity_ids": [100],
                        "interaction_map_entity_ids": [],
                    },
                    {
                        "position": {"x": 2, "y": 0},
                        "elevation": 0,
                        "walkable_static": True,
                        "terrain": {
                            "theme_id": 0,
                            "type_id": 3,
                            "custom_type_id": 0,
                            "decoration_id": 0,
                            "effect_id": 0,
                            "water_id": 0,
                            "standalone_decoration_id": 0,
                            "road_id": 0,
                            "bridge_id": 0,
                        },
                        "occupant_troop_id": 1 if b_alive else None,
                        "map_entity_ids": [],
                        "blocking_map_entity_ids": [],
                        "interaction_map_entity_ids": [],
                    },
                ],
            },
            "turn": {
                "round": self.turn // 2,
                "turn_index": self.turn,
                "active_troop_id": active_troop,
                "active_team_id": active_team,
            },
            "teams": [
                {"id": 0, "role": "attacker", "name": self.team_names[0], "faction_index": self.team_factions[0], "alive": a_alive},
                {"id": 1, "role": "defender", "name": self.team_names[1], "faction_index": self.team_factions[1], "alive": b_alive},
            ],
            "troops": [
                {
                    "id": 0,
                    "team_id": 0,
                    "reference": "fake_a",
                    "faction_index": self.team_factions[0],
                    "unit_index": 0,
                    "upgrade_type": "base",
                    "formation_index": 0,
                    "position": {"x": 0, "y": 0},
                    "alive": a_alive,
                    "stack_size": 1 if a_alive else 0,
                    "health": {"current_unit": max(self.a_hp, 0), "stack_total": max(self.a_hp, 0), "max_per_unit": 5},
                    "action_economy": {
                        "moves_left": 0,
                        "moves_taken": 0,
                        "attacks_left": 1 if active_troop == 0 else 0,
                        "attacks_made": 0,
                        "retaliations_left": 1,
                        "retaliations_made": 0,
                    },
                    "stats": {"initiative": 10, "movement": 0, "defense": 0, "melee_offense": 1, "ranged_offense": 0},
                    "essence_generation": {"Order": 1},
                    "statuses": [],
                    "restrictions": [],
                    "troop_ability": {
                        "ability_id": 12,
                        "ability": "FakeFocusedStrike",
                        "activated": False,
                    },
                },
                {
                    "id": 1,
                    "team_id": 1,
                    "reference": "fake_b",
                    "faction_index": self.team_factions[1],
                    "unit_index": 0,
                    "upgrade_type": "base",
                    "formation_index": 0,
                    "position": {"x": 2, "y": 0},
                    "alive": b_alive,
                    "stack_size": 1 if b_alive else 0,
                    "health": {"current_unit": max(self.b_hp, 0), "stack_total": max(self.b_hp, 0), "max_per_unit": 5},
                    "action_economy": {
                        "moves_left": 0,
                        "moves_taken": 0,
                        "attacks_left": 1 if active_troop == 1 else 0,
                        "attacks_made": 0,
                        "retaliations_left": 1,
                        "retaliations_made": 0,
                    },
                    "stats": {"initiative": 9, "movement": 0, "defense": 0, "melee_offense": 1, "ranged_offense": 0},
                    "essence_generation": {"Order": 1},
                    "statuses": [],
                    "restrictions": [],
                    "troop_ability": {
                        "ability_id": 12,
                        "ability": "FakeFocusedStrike",
                        "activated": False,
                    },
                },
            ],
            "commanders": [
                {
                    "id": 10,
                    "team_id": 0,
                    "reference": self.commander_names[0],
                    "faction_index": self.team_factions[0],
                    "level": 1,
                    "alive": a_alive,
                    "position": {"x": 0, "y": 0},
                    "essence_income": {"Order": 2},
                    "essence_wallet": {"Order": 2, "Creation": 0, "Chaos": 0, "Arcana": 0, "Destruction": 0},
                    "skills": [{"id": 1, "skill": "OrderMagic", "level": 1}],
                    "battle_stats": {
                        "offense": 0,
                        "defense": 0,
                        "spell_damage_power_percent": 0,
                        "essence_leech": 0,
                        "statuses": [],
                    },
                    "spellcasting": {
                        "spells_cast_during_current_troop": 0,
                        "spells_cast_during_current_battle_round": 0,
                        "unlocked_spell_ids": [99],
                        "affordable_spell_ids": [99],
                    },
                },
                {
                    "id": 11,
                    "team_id": 1,
                    "reference": self.commander_names[1],
                    "faction_index": self.team_factions[1],
                    "level": 1,
                    "alive": b_alive,
                    "position": {"x": 2, "y": 0},
                    "essence_income": {"Order": 2},
                    "essence_wallet": {"Order": 2, "Creation": 0, "Chaos": 0, "Arcana": 0, "Destruction": 0},
                    "skills": [{"id": 1, "skill": "OrderMagic", "level": 1}],
                    "battle_stats": {
                        "offense": 0,
                        "defense": 0,
                        "spell_damage_power_percent": 0,
                        "essence_leech": 0,
                        "statuses": [],
                    },
                    "spellcasting": {
                        "spells_cast_during_current_troop": 0,
                        "spells_cast_during_current_battle_round": 0,
                        "unlocked_spell_ids": [99],
                        "affordable_spell_ids": [99],
                    },
                },
            ],
            "spell_catalog": self.spell_catalog_reference(),
            "troop_ability_catalog": self.troop_ability_catalog_reference(),
            "initiative": [] if terminal else [
                {
                    "index": 0,
                    "troop_id": active_troop,
                    "round": self.turn // 2,
                    "has_waited": False,
                    "starting_position": {"x": 0 if active_troop == 0 else 2, "y": 0},
                }
            ],
            "map_entities": [
                {
                    "id": 100,
                    "blueprint_id": 7,
                    "name_key": "BattleMapEntities/FakeBarrier/Name",
                    "category": "obstacle",
                    "position": {"x": 1, "y": 0},
                    "enabled": True,
                    "visible": True,
                    "owner_team_id": None,
                    "blocking": {
                        "mode": "all",
                        "points": [{"x": 1, "y": 0}],
                    },
                    "interaction_points": [],
                    "health": {"current": 3, "max": 3, "lost": 0},
                }
            ],
            "result": {
                "terminal": terminal,
                "finalized": terminal,
                "winner_team_id": winner_team_id,
                "loser_team_id": loser_team_id,
                "draw": terminal and a_outcome == "draw",
                "outcomes": [
                    {
                        "team_id": 0,
                        "role": "attacker",
                        "outcome": a_outcome,
                        "alive_stacks": 1 if a_alive else 0,
                        "units_remaining": 1 if a_alive else 0,
                    },
                    {
                        "team_id": 1,
                        "role": "defender",
                        "outcome": b_outcome,
                        "alive_stacks": 1 if b_alive else 0,
                        "units_remaining": 1 if b_alive else 0,
                    },
                ],
                "casualties": {
                    "complete": True,
                    "teams": [
                        {
                            "team_id": 0,
                            "complete": True,
                            "tracked_stacks": 1,
                            "units_before_fight": 1,
                            "units_remaining_tracked": 1 if a_alive else 0,
                            "units_lost": 0 if a_alive else 1,
                        },
                        {
                            "team_id": 1,
                            "complete": True,
                            "tracked_stacks": 1,
                            "units_before_fight": 1,
                            "units_remaining_tracked": 1 if b_alive else 0,
                            "units_lost": 0 if b_alive else 1,
                        },
                    ],
                },
            },
            "completeness": {
                "terrain": "layers_and_static_walkability",
                "map_entities": "visible_geometry_identity_health",
                "troops": "core",
                "commanders": "identity_essence_income_wallet_skills_and_battle_stats",
                "spells": "catalog_reference_plus_commander_spell_state",
                "troop_abilities": "catalog_reference_plus_troop_state",
                "battle_result": "outcome_and_casualties",
                "missing": [],
            },
        }

    def _fake_spell_semantics(self) -> dict[str, Any]:
        return {
            "spell_id": 99,
            "spell": "FakeTwoTargetSpell",
            "name_key": "Spells/FakeTwoTargetSpell/Name",
            "description_key": "Spells/FakeTwoTargetSpell/Description",
            "converted_cost": 1,
            "cost": [{"essence_id": 1, "essence": "Order", "amount": 1}],
            "tiers": [
                {
                    "number": 1,
                    "effect_type": "Summon",
                    "target_type": "Tiles",
                    "instant": False,
                    "amount_of_targets": 2,
                    "circle_radius": 0,
                    "include_tiles_occupied_by_troops": False,
                    "chain_times": 0,
                    "chain_distance": 0,
                    "relative_target_tiles": [{"x": 0, "y": 0}],
                    "target_bacteria": None,
                    "teleport": None,
                    "summon": {
                        "blueprint_id": 7,
                        "blueprint": "FakeBarrier",
                    },
                    "bacterias": [],
                }
            ],
        }

    def observe(
        self,
        *,
        decision_token: object = _AUTO_DECISION_TOKEN,
    ) -> dict[str, Any]:
        """Return the closed controller observation with opaque dynamic refs."""

        observation = self._legacy_observe()
        terminal = self.terminal()
        current_hash = self.state_hash()
        if terminal:
            token: str | None = None
        elif decision_token is _AUTO_DECISION_TOKEN:
            if (
                self._direct_decision_token is None
                or self._direct_decision_state_hash != current_hash
            ):
                self._direct_decision_token = str(generate_decision_token())
                self._direct_decision_state_hash = current_hash
            token = self._direct_decision_token
        else:
            token = str(validate_decision_token(decision_token))
        observation["control"] = {
            "battle_identifier": self.battle_identifier,
            "state_hash": current_hash,
            "decision_token": token,
        }

        teams = {0: self._team_ref(0), 1: self._team_ref(1)}
        troops = {0: self._troop_ref(0), 1: self._troop_ref(1)}
        commanders = {10: self._commander_ref(10), 11: self._commander_ref(11)}
        commander_by_team = {0: commanders[10], 1: commanders[11]}
        entity = self._map_entity_ref(100)

        battle = observation["battle"]
        battle["attacking_team_ref"] = teams[battle.pop("attacking_team_id")]
        battle["defending_team_ref"] = teams[battle.pop("defending_team_id")]

        turn = observation["turn"]
        active_team_id = turn.pop("active_team_id")
        active_troop_id = turn.pop("active_troop_id")
        turn["active_team_ref"] = (
            None if active_team_id is None else teams[active_team_id]
        )
        turn["active_troop_ref"] = (
            None if active_troop_id is None else troops[active_troop_id]
        )

        for team in observation["teams"]:
            team["team_ref"] = teams[team.pop("id")]
        for commander in observation["commanders"]:
            commander_id = commander.pop("id")
            team_id = commander.pop("team_id")
            commander["commander_ref"] = commanders[commander_id]
            commander["team_ref"] = teams[team_id]
            commander["commander_definition"] = commander.pop("reference")
            spellcasting = commander["spellcasting"]
            spellcasting.pop("unlocked_spell_ids", None)
            spellcasting.pop("affordable_spell_ids", None)
            spellcasting["spells"] = [
                {"spell_id": 99, "current_tier": 1, "affordable": True}
            ]
        for troop in observation["troops"]:
            troop_id = troop.pop("id")
            team_id = troop.pop("team_id")
            troop["troop_ref"] = troops[troop_id]
            troop["team_ref"] = teams[team_id]
            troop["commander_ref"] = commander_by_team[team_id]
            troop["troop_definition"] = troop.pop("reference")

        for cell in observation["board"]["cells"]:
            occupant = cell.pop("occupant_troop_id")
            cell["occupant_troop_ref"] = (
                None if occupant is None else troops[occupant]
            )
            for old, new in (
                ("map_entity_ids", "map_entity_refs"),
                ("blocking_map_entity_ids", "blocking_map_entity_refs"),
                ("interaction_map_entity_ids", "interaction_map_entity_refs"),
            ):
                cell[new] = [entity for _ in cell.pop(old)]

        for entry in observation["initiative"]:
            entry["troop_ref"] = troops[entry.pop("troop_id")]
        for map_entity in observation["map_entities"]:
            map_entity.pop("id")
            owner = map_entity.pop("owner_team_id")
            map_entity["map_entity_ref"] = entity
            map_entity["owner_team_ref"] = None if owner is None else teams[owner]

        roles = self.role_bijection()
        result = observation["result"]
        for old, new in (
            ("winner_team_id", "winner_team_ref"),
            ("loser_team_id", "loser_team_ref"),
        ):
            value = result.pop(old)
            result[new] = None if value is None else teams[value]
        result["winner_role"] = (
            None
            if result["winner_team_ref"] is None
            else roles.role_for_team_ref(result["winner_team_ref"])
        )
        result["loser_role"] = (
            None
            if result["loser_team_ref"] is None
            else roles.role_for_team_ref(result["loser_team_ref"])
        )
        for outcome in result["outcomes"]:
            team_id = outcome.pop("team_id")
            outcome["team_ref"] = teams[team_id]
        for casualty in result["casualties"]["teams"]:
            team_id = casualty.pop("team_id")
            casualty["team_ref"] = teams[team_id]
            casualty["role"] = roles.role_for_team_ref(teams[team_id])
        return observation

    def agent_observation(self) -> dict[str, Any]:
        return _agent_observation_from_wire(self.observe())

    def legal_actions(self) -> list[dict[str, Any]]:
        if self.terminal():
            return []
        actor = self.actor_refs()
        enemy_x = 2 if self.active_team == 0 else 0
        return [
            {
                "type": "attack",
                "troop_ref": actor["troop_ref"],
                "team_ref": actor["team_ref"],
                "target": {"x": enemy_x, "y": 0},
            },
            {
                "type": "use_troop_ability",
                "troop_ref": actor["troop_ref"],
                "team_ref": actor["team_ref"],
                "ability_id": 12,
                "ability": "FakeFocusedStrike",
                "target": {"x": enemy_x, "y": 0},
            },
            {
                "type": "end_turn",
                "troop_ref": actor["troop_ref"],
                "team_ref": actor["team_ref"],
            },
        ]

    def spell_choice(self) -> dict[str, Any]:
        actor = self.actor_refs()
        if actor["team_ref"] is None or actor["commander_ref"] is None:
            raise ValueError("terminal fake battle has no spell choice")
        return {
            "type": "cast_spell_choice",
            "team_ref": actor["team_ref"],
            "commander_ref": actor["commander_ref"],
            "spell_id": 99,
            "spell": "FakeTwoTargetSpell",
            "targeting": {
                "mode": "factorized",
                "target_count": 2,
                "target_type": "Tiles",
                "effect_type": "Summon",
                "initial_option_count": 3,
            },
        }

    def action_set(self) -> dict[str, Any]:
        actions = self.legal_actions()
        spells = [] if self.terminal() else [self.spell_choice()]
        result = {
            "schema": ACTION_SCHEMA,
            "actor": self.actor_refs(),
            "complete": True,
            "incomplete_reasons": [],
            "diagnostics": {
                "spell_definitions_seen": 0 if self.terminal() else 1,
                "spell_validation_calls": 0,
                "spell_target_candidate_checks": 0,
                "troop_ability_validation_calls": 0 if self.terminal() else 1,
                "action_set_ms": 0.0,
            },
            "concrete_count": len(actions),
            "spell_action_count": len(spells),
            "count": len(actions) + len(spells),
            "actions": actions,
            "spell_actions": spells,
        }
        validate_action_set(result)
        return result

    def spell_target_options(
        self, selected_targets: list[dict[str, int]]
    ) -> dict[str, Any]:
        selected = deepcopy(selected_targets)
        target_count = 2
        pool = [
            {"x": 0, "y": 0},
            {"x": 1, "y": 0},
            {"x": 2, "y": 0},
        ]
        complete = len(selected) == target_count
        options = [] if complete else [point for point in pool if point not in selected]
        result = {
            "schema": SPELL_TARGET_SCHEMA,
            "actor": self.actor_refs(),
            "spell_id": 99,
            "stale": False,
            "stale_reason": None,
            "spell": "FakeTwoTargetSpell",
            "target_count": target_count,
            "target_index": len(selected),
            "target_type": "Tiles",
            "effect_type": "Summon",
            "selected_targets": selected,
            "complete": complete,
            "can_cast": complete
            and len({(point["x"], point["y"]) for point in selected}) == target_count,
            "options_complete": True,
            "options": options,
            "diagnostics": {
                "spell_validation_calls": 0,
                "spell_target_candidate_checks": len(pool),
                "search_nodes": 0,
            },
        }
        validate_spell_target_options(result)
        return result

    def stale_spell_target_options(
        self, selected_targets: list[dict[str, int]], reason: str
    ) -> dict[str, Any]:
        result = {
            "schema": SPELL_TARGET_SCHEMA,
            "actor": {
                "troop_ref": None,
                "team_ref": None,
                "commander_ref": None,
            },
            "spell_id": 99,
            "stale": True,
            "stale_reason": reason,
            "complete": False,
            "can_cast": False,
            "options_complete": False,
            "selected_targets": deepcopy(selected_targets),
            "options": [],
        }
        validate_spell_target_options(result)
        return result

    def _reward_perspective_for_action(
        self, action: Mapping[str, Any]
    ) -> tuple[TeamRef, BattleRole]:
        roles = self.role_bijection()
        raw_ref = action.get("team_ref")
        if type(raw_ref) is str:
            try:
                ref = validate_team_ref(raw_ref)
                role = roles.role_for_team_ref(ref)
                return ref, role
            except (TypeError, ValueError):
                pass
        ref = (
            roles.attacker_team_ref
            if self.terminal()
            else self._team_ref(self.active_team)
        )
        return ref, roles.role_for_team_ref(ref)

    def _internal_action(self, action: Mapping[str, Any]) -> dict[str, Any]:
        validate_action(action)
        action_type = str(action["type"])
        team_id = self._identity_registry.resolve("team_ref", action["team_ref"])
        if team_id != self.active_team:
            raise ValueError("illegal action for the current fake actor")
        internal: dict[str, Any] = {"type": action_type, "team_id": team_id}
        if action_type == "cast_spell":
            commander_id = self._identity_registry.resolve(
                "commander_ref", action["commander_ref"]
            )
            if commander_id != 10 + team_id:
                raise ValueError("illegal commander for the current fake actor")
            internal.update(
                spell_id=action["spell_id"],
                spell=action.get("spell"),
                targets=deepcopy(action["targets"]),
            )
            return internal
        troop_id = self._identity_registry.resolve("troop_ref", action["troop_ref"])
        if troop_id != self.active_troop:
            raise ValueError("illegal troop for the current fake actor")
        internal["troop_id"] = troop_id
        if action_type == "move":
            internal["to"] = deepcopy(action["to"])
        elif action_type == "attack":
            internal["target"] = deepcopy(action["target"])
        elif action_type == "use_troop_ability":
            internal.update(
                ability_id=action.get("ability_id"),
                ability=action.get("ability"),
                target=deepcopy(action.get("target")),
            )
        return internal

    def step(
        self,
        action: dict[str, Any],
        expected: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute one public opaque action and return sanitized transition `/3`."""

        validate_action(action)
        perspective_ref, perspective_role = self._reward_perspective_for_action(action)
        if self.terminal():
            return self.stale_transition(
                action,
                reason="battle_terminal",
                perspective_ref=perspective_ref,
                perspective_role=perspective_role,
            )
        internal = self._internal_action(action)
        normalized_expected: dict[str, Any] = {}
        if expected:
            if "troop_ref" in expected:
                normalized_expected["troop_id"] = self._identity_registry.resolve(
                    "troop_ref", expected["troop_ref"]
                )
            elif "troop_id" in expected:
                normalized_expected["troop_id"] = expected["troop_id"]
            if "team_ref" in expected:
                normalized_expected["team_id"] = self._identity_registry.resolve(
                    "team_ref", expected["team_ref"]
                )
            elif "team_id" in expected:
                normalized_expected["team_id"] = expected["team_id"]
            if "state_hash" in expected:
                normalized_expected["state_hash"] = expected["state_hash"]
        raw = self._execute_legacy_step(internal, normalized_expected)
        stale = bool(raw["info"].get("stale_action", False))
        reason = None if not stale else (
            "battle_terminal"
            if raw["info"].get("stale_reason") == "battle_terminal"
            else "decision_point_stale"
        )
        return {
            "schema": SANITIZED_TRANSITION_SCHEMA,
            "observation": _agent_observation_from_wire(raw["observation"]),
            "reward": float(raw["reward"]),
            "reward_perspective_team_ref": perspective_ref,
            "reward_perspective_role": perspective_role,
            "terminated": bool(raw["terminated"]),
            "truncated": bool(raw["truncated"]),
            "accepted": not stale,
            "stale_action": stale,
            "stale_reason": reason,
        }

    def stale_transition(
        self,
        action: Mapping[str, Any],
        *,
        reason: str = "decision_point_stale",
        perspective_ref: TeamRef | None = None,
        perspective_role: BattleRole | None = None,
    ) -> dict[str, Any]:
        if perspective_ref is None or perspective_role is None:
            perspective_ref, perspective_role = self._reward_perspective_for_action(
                action
            )
        return {
            "schema": SANITIZED_TRANSITION_SCHEMA,
            "observation": self.agent_observation(),
            "reward": 0.0,
            "reward_perspective_team_ref": perspective_ref,
            "reward_perspective_role": perspective_role,
            "terminated": self.terminal(),
            "truncated": False,
            "accepted": False,
            "stale_action": True,
            "stale_reason": reason,
        }

    def status(self) -> dict[str, Any]:
        terminal = self.terminal()
        return {
            "schema": "soc-battle-status/1",
            "battle_identifier": self.battle_identifier,
            "state_hash": self.state_hash(),
            "is_active": not terminal,
            "is_finalized": terminal,
            "round": self.turn // 2,
            "turn": self.turn,
            "actor": self.actor_refs(),
            "board": self.board_dimensions(),
        }

    def terminal(self) -> bool:
        return self.a_hp <= 0 or self.b_hp <= 0

    def truncated(self) -> bool:
        return self.turn >= self.turn_limit and not self.terminal()

    def _legacy_legal_actions(self) -> list[dict[str, Any]]:
        if self.terminal():
            return []
        enemy_x = 2 if self.active_team == 0 else 0
        return [
            {"type": "attack", "troop_id": self.active_troop, "team_id": self.active_team, "target": {"x": enemy_x, "y": 0}},
            {
                "type": "use_troop_ability",
                "troop_id": self.active_troop,
                "team_id": self.active_team,
                "ability_id": 12,
                "ability": "FakeFocusedStrike",
                "target": {"x": enemy_x, "y": 0},
            },
            {"type": "end_turn", "troop_id": self.active_troop, "team_id": self.active_team},
        ]

    def _legacy_spell_choice(self) -> dict[str, Any]:
        return {
            "type": "cast_spell_choice",
            "team_id": self.active_team,
            "spell_id": 99,
            "spell": "FakeTwoTargetSpell",
            "targeting": {
                "mode": "factorized",
                "target_count": 2,
                "target_type": "Tiles",
                "effect_type": "Summon",
                "initial_option_count": 3,
            },
        }

    def _legacy_action_set(self) -> dict[str, Any]:
        status = self.status()
        actions = self._legacy_legal_actions()
        spells = [] if self.terminal() else [self._legacy_spell_choice()]
        actor = status["actor"] or {"troop_id": None, "team_id": None}
        return {
            "schema": ACTION_SCHEMA,
            "battle_identifier": self.battle_identifier,
            "state_hash": status["state_hash"],
            "actor": actor,
            "complete": True,
            "incomplete_reasons": [],
            "diagnostics": {
                "spell_definitions_seen": 0 if self.terminal() else 1,
                "spell_validation_calls": 0,
                "spell_target_candidate_checks": 0,
                "troop_ability_validation_calls": 0 if self.terminal() else 1,
                "action_set_ms": 0.0,
            },
            "concrete_count": len(actions),
            "spell_action_count": len(spells),
            "count": len(actions) + len(spells),
            "actions": actions,
            "spell_actions": spells,
        }

    def _reject_stale_step(
        self,
        reason: str,
        action: dict[str, Any],
        *,
        requested_troop_id: int | None = None,
        requested_team_id: int | None = None,
        current_ability_id: int | None = None,
    ) -> dict[str, Any]:
        terminal = self.terminal()
        current_troop_id = None if terminal else self.active_troop
        current_team_id = None if terminal else self.active_team
        observation = self.observe()
        state_hash = observation["control"]["state_hash"]
        return {
            "observation": observation,
            "reward": 0.0,
            "terminated": terminal,
            "truncated": False,
            "info": {
                "fake": True,
                "accepted": False,
                "stale_action": True,
                "stale_reason": reason,
                "reward_perspective_team_id": (
                    action.get("team_id")
                    if action.get("team_id") is not None
                    else current_team_id
                ),
                "current_troop_id": current_troop_id,
                "requested_troop_id": (
                    action.get("troop_id")
                    if requested_troop_id is None
                    else requested_troop_id
                ),
                "current_team_id": current_team_id,
                "requested_team_id": (
                    action.get("team_id")
                    if requested_team_id is None
                    else requested_team_id
                ),
                "current_ability_id": current_ability_id,
                "requested_ability_id": action.get("ability_id"),
                "state_hash": state_hash,
                "observation_materialization_passes": 1,
                "observation_state_changed_during_materialization": False,
                "observation_materialization_state_hashes": [state_hash, state_hash],
            },
        }

    def _execute_legacy_step(
        self,
        action: dict[str, Any],
        expected: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.terminal():
            return self._reject_stale_step("battle_terminal", action)

        acting_team = self.active_team
        expected = expected or {}
        current_hash = self.state_hash()
        stale_reason = None
        if expected.get("state_hash") not in (None, current_hash):
            stale_reason = "state_hash_changed"
        elif expected.get("troop_id") not in (None, self.active_troop):
            stale_reason = "current_troop_changed"
        elif expected.get("team_id") not in (None, self.active_team):
            stale_reason = "current_team_changed"

        if stale_reason is not None:
            return self._reject_stale_step(stale_reason, action)

        requested_troop_id = action.get("troop_id", self.active_troop)
        if requested_troop_id is None:
            requested_troop_id = self.active_troop
        if requested_troop_id != self.active_troop:
            return self._reject_stale_step(
                "current_troop_changed",
                action,
                requested_troop_id=requested_troop_id,
            )

        requested_team_id = action.get("team_id", self.active_team)
        if requested_team_id is None:
            requested_team_id = self.active_team
        if requested_team_id != self.active_team:
            return self._reject_stale_step(
                "current_team_changed",
                action,
                requested_troop_id=requested_troop_id,
                requested_team_id=requested_team_id,
            )

        if action.get("type") == "use_troop_ability":
            current_ability_id = 12
            requested_ability_id = action.get("ability_id")
            if (
                requested_ability_id is not None
                and requested_ability_id != current_ability_id
            ):
                return self._reject_stale_step(
                    "current_ability_changed",
                    action,
                    requested_troop_id=requested_troop_id,
                    requested_team_id=requested_team_id,
                    current_ability_id=current_ability_id,
                )

        legal = self._legacy_legal_actions()
        is_spell = (
            action.get("type") == "cast_spell"
            and action.get("team_id") == self.active_team
            and action.get("spell_id") == 99
            and len(action.get("targets", [])) == 2
            and len({(int(p["x"]), int(p["y"])) for p in action.get("targets", [])}) == 2
        )
        enemy_x = 2 if self.active_team == 0 else 0
        is_ability = (
            action.get("type") == "use_troop_ability"
            and requested_troop_id == self.active_troop
            and requested_team_id == self.active_team
            and action.get("ability_id") in (None, 12)
            and action.get("target") == {"x": enemy_x, "y": 0}
        )
        if action not in legal and not is_spell and not is_ability:
            raise ValueError(f"illegal action: {action!r}")

        active_a = self.turn % 2 == 0
        damage = 0
        if action["type"] == "attack":
            damage = 1 + self.rng.randrange(2)
        elif action["type"] == "use_troop_ability":
            damage = 1
        elif action["type"] == "cast_spell":
            damage = 2
        if damage:
            if active_a:
                self.b_hp -= damage
            else:
                self.a_hp -= damage

        self.turn += 1
        terminated = self.terminal()
        reward = 0.0
        if terminated:
            winning_team = (
                0
                if self.a_hp > 0 and self.b_hp <= 0
                else 1
                if self.b_hp > 0 and self.a_hp <= 0
                else None
            )
            if winning_team is not None:
                reward = 1.0 if winning_team == acting_team else -1.0
        observation = self.observe()
        state_hash_after = observation["control"]["state_hash"]
        return {
            "observation": observation,
            "reward": reward,
            "terminated": terminated,
            "truncated": self.truncated(),
            "info": {
                "fake": True,
                "accepted": True,
                "stale_action": False,
                "reward_perspective_team_id": acting_team,
                "state_hash_after": state_hash_after,
                "observation_materialization_passes": 1,
                "observation_state_changed_during_materialization": False,
                "observation_materialization_state_hashes": [
                    state_hash_after,
                    state_hash_after,
                ],
            },
        }

    def _state(self) -> dict[str, Any]:
        return {
            "battle_identifier": self.battle_identifier,
            "seed": self.seed,
            "turn": self.turn,
            "a_hp": self.a_hp,
            "b_hp": self.b_hp,
            "rng_state": repr(self.rng.getstate()),
            "team_names": self.team_names,
            "team_factions": self.team_factions,
            "commander_names": self.commander_names,
            "map_type": self.map_type,
            "quick_battle": self.quick_battle,
            "opaque_identity_registry": self._identity_registry.canonical_state(),
        }

    def state_hash(self) -> str:
        raw = json.dumps(self._state(), sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _snapshot_state_hash(state: Mapping[str, Any]) -> str:
        canonical = {
            "battle_identifier": state["battle_identifier"],
            "seed": state["seed"],
            "turn": state["turn"],
            "a_hp": state["a_hp"],
            "b_hp": state["b_hp"],
            "rng_state": repr(state["rng_state"]),
            "team_names": state.get("team_names", ["A", "B"]),
            "team_factions": state.get("team_factions", [0, 1]),
            "commander_names": state.get(
                "commander_names", ["fake_commander_a", "fake_commander_b"]
            ),
            "map_type": state.get("map_type", "Battle"),
            "quick_battle": state.get("quick_battle", True),
            "opaque_identity_registry": _FakeOpaqueIdentityRegistry.from_snapshot(
                state["opaque_identity_registry"]
            ).canonical_state(),
        }
        raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(raw).hexdigest()

    def _verified_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        state = self.snapshots[snapshot_id]
        expected = state.get("complete_state_hash")
        actual = self._snapshot_state_hash(state)
        if expected != actual:
            raise RuntimeError(
                f"complete EngineState hash mismatch for {snapshot_id}: "
                f"expected {expected}, got {actual}"
            )
        return state

    def save(self, requested_snapshot_id: str | None = None) -> tuple[str, str]:
        state_hash = self.state_hash()
        if requested_snapshot_id is None:
            snapshot_id = (
                f"{self.battle_identifier}-snapshot-{self._next_snapshot_id}"
            )
            self._next_snapshot_id += 1
        else:
            snapshot_id = requested_snapshot_id
        if snapshot_id in self.snapshots:
            raise ValueError(f"snapshot id is already active: {snapshot_id}")
        self.snapshots[snapshot_id] = {
            "battle_identifier": self.battle_identifier,
            "seed": self.seed,
            "turn": self.turn,
            "a_hp": self.a_hp,
            "b_hp": self.b_hp,
            "rng_state": self.rng.getstate(),
            "team_names": deepcopy(self.team_names),
            "team_factions": list(self.team_factions),
            "commander_names": list(self.commander_names),
            "map_type": self.map_type,
            "quick_battle": self.quick_battle,
            "opaque_identity_registry": self._identity_registry.snapshot(),
            "complete_state_hash": state_hash,
        }
        return snapshot_id, state_hash

    def clone_snapshot(
        self,
        source_snapshot_id: str,
        requested_snapshot_id: str | None = None,
    ) -> tuple[str, str]:
        source = self._verified_snapshot(source_snapshot_id)
        if requested_snapshot_id is None:
            snapshot_id = (
                f"{self.battle_identifier}-snapshot-{self._next_snapshot_id}"
            )
            self._next_snapshot_id += 1
        else:
            snapshot_id = requested_snapshot_id
        if snapshot_id in self.snapshots:
            raise ValueError(f"snapshot id is already active: {snapshot_id}")
        self.snapshots[snapshot_id] = deepcopy(source)
        return snapshot_id, str(source["complete_state_hash"])

    def load(self, snapshot_id: str) -> dict[str, Any]:
        state = deepcopy(self._verified_snapshot(snapshot_id))
        self._restore_state(state)
        return self.observe()

    def _restore_state(
        self,
        state: dict[str, Any],
        *,
        preserve_battle_identifier: bool = False,
    ) -> None:
        if not preserve_battle_identifier and "battle_identifier" in state:
            self.battle_identifier = state["battle_identifier"]
        self.seed = state["seed"]
        self.turn = state["turn"]
        self.a_hp = state["a_hp"]
        self.b_hp = state["b_hp"]
        self.rng = random.Random()
        self.rng.setstate(state["rng_state"])
        self.team_names = list(state.get("team_names", ["A", "B"]))
        self.team_factions = list(state.get("team_factions", [0, 1]))
        self.commander_names = list(
            state.get("commander_names", ["fake_commander_a", "fake_commander_b"])
        )
        self.map_type = str(state.get("map_type", "Battle"))
        self.quick_battle = bool(state.get("quick_battle", True))
        registry = state.get("opaque_identity_registry")
        if registry is not None:
            if not isinstance(registry, Mapping):
                raise TypeError("opaque_identity_registry snapshot must be an object")
            self._identity_registry = _FakeOpaqueIdentityRegistry.from_snapshot(
                registry
            )
        self._direct_decision_token = None
        self._direct_decision_state_hash = None

    def branch_step(
        self,
        snapshot_id: str,
        action: dict[str, Any],
        expected: dict[str, Any] | None = None,
        include_debug_state: bool = False,
    ) -> dict[str, Any]:
        live = {
            "seed": self.seed,
            "turn": self.turn,
            "a_hp": self.a_hp,
            "b_hp": self.b_hp,
            "rng_state": self.rng.getstate(),
            "team_names": deepcopy(self.team_names),
            "team_factions": list(self.team_factions),
            "commander_names": list(self.commander_names),
            "map_type": self.map_type,
            "quick_battle": self.quick_battle,
            "opaque_identity_registry": self._identity_registry.snapshot(),
        }
        debug_state = None
        base_state_hash = None
        try:
            self._restore_state(deepcopy(self._verified_snapshot(snapshot_id)))
            base_state_hash = self.state_hash()
            result = deepcopy(self.step(action, expected))
            if include_debug_state:
                debug_state = {
                    "seed": self.seed,
                    "turn": self.turn,
                    "a_hp": self.a_hp,
                    "b_hp": self.b_hp,
                }
        finally:
            self._restore_state(live)
        return {
            "step": result,
            "snapshot_id": snapshot_id,
            "base_state_hash": base_state_hash,
            "base_restored": True,
            "rng_state_restored": True,
            "presentation_suppressed": True,
            "debug_state": debug_state,
            "debug_runtime": {"fake": True} if include_debug_state else None,
        }


class FakeBridgeState:
    def __init__(self) -> None:
        self.battle = FakeBattle()
        self._decision_leases = _FakeDecisionLeaseRegistry()
        self.simulations: dict[str, FakeBattle] = {}
        self._custom_simulation_ids: set[str] = set()
        self._active_simulation_creation_tokens: dict[str, str] = {}
        self._sdk_simulation_tombstones = _FakeOwnerTombstoneCache(
            _SDK_SIMULATION_TOMBSTONE_CAPACITY
        )
        self._sdk_engine_state_tombstones = _FakeOwnerTombstoneCache(
            _SDK_ENGINE_STATE_TOMBSTONE_CAPACITY
        )
        self._sdk_snapshot_tombstones = _FakeOwnerTombstoneCache(
            _SDK_SNAPSHOT_TOMBSTONE_CAPACITY
        )
        self._active_engine_state_owners: dict[str, str] = {}
        self._active_snapshot_owners: dict[str, str] = {}
        # The fake never creates a production stochastic session. It still keeps
        # process-lifetime owner tombstones so caller-selected IDs cannot undergo
        # ABA reuse and lost-open cleanup remains addressable.
        self._issued_stochastic_session_owners: dict[str, tuple[str, str]] = {}
        self.fixture_create_failure_stage: str | None = None
        self.lock = threading.RLock()

    def _battle_authority(self, battle: FakeBattle | None = None) -> object:
        return self.battle if battle is None else battle

    def _invalidate_battle_lease(self, battle: FakeBattle | None = None) -> None:
        target = self.battle if battle is None else battle
        self._decision_leases.invalidate(self._battle_authority(target))

    def _opaque_identity_metrics(self) -> dict[str, Any]:
        live_battles = [self.battle]
        simulation_battles = list(self.simulations.values())
        snapshots = [
            snapshot
            for battle in [*live_battles, *simulation_battles]
            for snapshot in battle.snapshots.values()
            if isinstance(snapshot.get("opaque_identity_registry"), Mapping)
        ]

        def total(registries: list[_FakeOpaqueIdentityRegistry]) -> dict[str, int]:
            rows = [registry.metrics() for registry in registries]
            return {
                field: sum(row[field] for row in rows)
                for field in (
                    "active_binding_count",
                    "retired_binding_count",
                    "issued_binding_count",
                    "estimated_owned_bytes",
                )
            }

        live = total([battle._identity_registry for battle in live_battles])
        simulations = total(
            [battle._identity_registry for battle in simulation_battles]
        )
        snapshot_registries = [
            _FakeOpaqueIdentityRegistry.from_snapshot(
                snapshot["opaque_identity_registry"]
            )
            for snapshot in snapshots
        ]
        snapshot_totals = total(snapshot_registries)
        return {
            "accounting": "conservative_owned_bytes_v1",
            "authority_count": len(live_battles) + len(simulation_battles),
            "snapshot_count": len(snapshot_registries),
            "active_binding_count": (
                live["active_binding_count"]
                + simulations["active_binding_count"]
                + snapshot_totals["active_binding_count"]
            ),
            "retired_binding_count": (
                live["retired_binding_count"]
                + simulations["retired_binding_count"]
                + snapshot_totals["retired_binding_count"]
            ),
            "issued_binding_count": (
                live["issued_binding_count"]
                + simulations["issued_binding_count"]
                + snapshot_totals["issued_binding_count"]
            ),
            "estimated_owned_bytes": (
                live["estimated_owned_bytes"]
                + simulations["estimated_owned_bytes"]
                + snapshot_totals["estimated_owned_bytes"]
            ),
            "live_authorities": {"count": len(live_battles), **live},
            "simulation_authorities": {
                "count": len(simulation_battles),
                **simulations,
            },
            "snapshots": {"count": len(snapshot_registries), **snapshot_totals},
        }

    @staticmethod
    def fixture_map_sha256(
        source: str, level_type: str, relative_path: str
    ) -> str:
        """Return the fake runtime's deterministic raw-map payload digest."""

        payload = json.dumps(
            {
                "schema": "soc-fake-map-content/1",
                "source": source,
                "level_type": level_type,
                "relative_path": relative_path,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _fixture_runtime() -> dict[str, str]:
        return {
            "game_version": "fake-game/1",
            "unity_version": "fake-unity/1",
            "runtime_platform": "fake",
            "content_profile": "Releasable",
        }

    @staticmethod
    def _fair_stochastic_runtime() -> dict[str, Any]:
        """Closed exact identity for the deliberately unqualified fake backend."""

        digest: Callable[[str], str] = lambda label: hashlib.sha256(
            ("combatgod-fake-stochastic/" + label).encode("utf-8")
        ).hexdigest()
        return {
            "schema": "soc-fair-stochastic-runtime/1",
            "game_version": "fake-game/1",
            "unity_version": "fake-unity/1",
            "runtime_platform": "fake-python",
            "content_profile": "fake-contract-fixture",
            "bridge_name": "CombatGodFakeBridge",
            "bridge_version": __version__,
            "adapter": "FakeBridgeState",
            "simulation_backend": "fake-isolated",
            "game_bound": False,
            "qualification_fixture": True,
            "real_game": False,
            "callsite_manifest_sha256": digest("callsite-manifest"),
            "bridge_binary_sha256": digest("bridge-binary"),
            "bridge_module_mvid": "00000000-0000-0000-0000-000000000001",
            "game_files_manifest_sha256": digest("game-files"),
            "mod_harmony_topology_sha256": digest("mod-harmony-topology"),
            "native_runtime_manifest_sha256": digest("native-runtime"),
            "content_addon_manifest_sha256": digest("content-addons"),
            "prf_contract_schema": FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA,
            "prf_contract_sha256": digest("prf-contract"),
            "rng_control_profile": FAIR_STOCHASTIC_RNG_CONTROL_PROFILE,
            "rng_control_profile_sha256": digest("rng-control-profile"),
            "engine_state_schema": ENGINE_STATE_HANDLE_SCHEMA,
            "engine_state_contract_sha256": digest("engine-state-contract"),
            "observation_schema": AGENT_OBSERVATION_SCHEMA,
            "observation_contract_sha256": digest("observation-contract"),
            "legal_action_schema": LEGAL_ACTION_SET_SCHEMA,
            "legal_action_contract_sha256": digest("legal-action-contract"),
            "sanitized_transition_schema": SANITIZED_TRANSITION_SCHEMA,
            "sanitized_transition_contract_sha256": digest(
                "sanitized-transition-contract"
            ),
            "settling_profile": FAIR_STOCHASTIC_SETTLING_PROFILE,
            "settling_contract_sha256": digest("settling-contract"),
            "runtime_topology_sha256": digest("runtime-topology"),
        }

    @staticmethod
    def _fixture_backend() -> dict[str, str]:
        return {
            "bridge_name": "fake",
            "bridge_version": __version__,
            "adapter": "verified_fake_only",
            "simulation_backend": "fake-isolated",
        }

    def _fixture_request(
        self, params: Mapping[str, Any], *, allow_simulation_id: bool
    ) -> tuple[dict[str, Any], str, str | None, str | None]:
        required = {"fixture", "fixture_descriptor_sha256"}
        allowed = set(required)
        if allow_simulation_id:
            required.update({"simulation_id", "creation_token"})
            allowed = set(required)
        if not required.issubset(params) or not set(params).issubset(allowed):
            raise ValueError("fixture RPC has unsupported or missing fields")
        fixture_raw = params.get("fixture")
        if not isinstance(fixture_raw, Mapping):
            raise TypeError("fixture must be an object")
        fixture = deepcopy(dict(fixture_raw))
        validate_fixture_descriptor(fixture)
        digest = fixture_descriptor_digest(fixture)
        if params.get("fixture_descriptor_sha256") != digest:
            raise ValueError(
                "fixture_descriptor_sha256 does not match the canonical descriptor"
            )
        if allow_simulation_id:
            requested = self._require_allowed_simulation_identifier(
                params.get("simulation_id"), "simulation_id"
            )
            creation_token = self._require_simulation_creation_token(
                params.get("creation_token"), "creation_token"
            )
        else:
            requested = None
            creation_token = None
        return fixture, digest, requested, creation_token

    def _fixture_probe_result(
        self, fixture: Mapping[str, Any], digest: str
    ) -> dict[str, Any]:
        runtime = self._fixture_runtime()
        map_descriptor = fixture["map"]
        actual_map_digest = self.fixture_map_sha256(
            map_descriptor["source"],
            map_descriptor["level_type"],
            map_descriptor["relative_path"],
        )
        teams = fixture["teams"]
        supported_commanders = {"Cecilia", "Roderick", "FakeAttacker", "FakeDefender"}
        definitions = all(
            team["commander"]["name"] in supported_commanders
            and 0 <= team["faction_index"] <= 7
            and all(
                0 <= troop["faction_index"] <= 7
                and 0 <= troop["unit_index"] <= 9
                for troop in team["troops"]
            )
            for team in teams
        )
        # The fake intentionally models one authoritative stack/spawnpoint per side.
        armies = definitions and all(len(team["troops"]) == 1 for team in teams)
        spawnpoints = armies and all(
            team["troops"][0]["spawnpoint_id"] == 0 for team in teams
        )
        checks = {
            "runtime_identity": (
                fixture["runtime"]["game_version"] == runtime["game_version"]
                and fixture["runtime"]["unity_version"] == runtime["unity_version"]
            ),
            "content_profile": (
                fixture["runtime"]["content_profile"] == runtime["content_profile"]
            ),
            "server_battle_manager_anchor": True,
            "map_source": True,
            "map_digest": map_descriptor["content_sha256"] == actual_map_digest,
            "definitions": definitions,
            "armies": armies,
            "spawnpoints": spawnpoints,
            "debug_cheats": True,
            "isolated_capacity": len(self.simulations) < 64,
        }
        reason_by_check = {
            "runtime_identity": "runtime_identity_mismatch",
            "content_profile": "content_profile_mismatch",
            "server_battle_manager_anchor": "no_server_battle_manager_anchor",
            "map_source": "map_source_unavailable",
            "map_digest": "map_digest_mismatch",
            "definitions": "definition_unavailable",
            "armies": "army_validation_failed",
            "spawnpoints": "spawnpoint_validation_failed",
            "debug_cheats": "setup_affecting_debug_cheat_enabled",
            "isolated_capacity": "no_spare_battlefield",
        }
        reasons = [
            reason_by_check[field] for field, passed in checks.items() if not passed
        ]
        compatible = not reasons
        return {
            "schema": FIXTURE_PROBE_SCHEMA,
            "fixture_id": fixture["fixture_id"],
            "fixture_descriptor_sha256": digest,
            "compatible": compatible,
            "status": "verified_fake_only" if compatible else "unavailable",
            "reasons": reasons,
            "runtime": runtime,
            "backend": self._fixture_backend(),
            "checks": checks,
            "map": {
                "source": map_descriptor["source"],
                "level_type": map_descriptor["level_type"],
                "relative_path": map_descriptor["relative_path"],
                "raw_content_sha256": actual_map_digest,
                "digest_domain": "raw_source_payload_before_compatibility",
                "attacker_spawnpoints": 1,
                "defender_spawnpoints": 1,
            },
            "teams": [
                {
                    "side": team["side"],
                    "name": team["name"],
                    "faction_index": team["faction_index"],
                    "commander_name": team["commander"]["name"],
                    "troop_count": len(team["troops"]),
                    "troop_faction_indices": [
                        troop["faction_index"] for troop in team["troops"]
                    ],
                    "spawnpoint_ids": [
                        troop["spawnpoint_id"] for troop in team["troops"]
                    ],
                    "army_valid": armies,
                }
                for team in teams
            ],
            "qualification_required": True,
        }

    @staticmethod
    def _require_handle(value: Any, label: str) -> str:
        if not isinstance(value, str):
            raise TypeError(f"{label} must be a string")
        if not value:
            raise ValueError(f"{label} must not be empty")
        if any(character.isspace() for character in value):
            raise ValueError(f"{label} must not contain whitespace")
        return value

    @staticmethod
    def _is_exact_sdk_identifier(identifier: str, prefix: str) -> bool:
        suffix = identifier[len(prefix):] if identifier.startswith(prefix) else ""
        return (
            len(suffix) == _SDK_IDENTIFIER_HEX_LENGTH
            and all(character in "0123456789abcdef" for character in suffix)
        )

    @classmethod
    def _require_exact_sdk_identifier(
        cls, value: Any, prefix: str, label: str
    ) -> str:
        identifier = cls._require_handle(value, label)
        if not cls._is_exact_sdk_identifier(identifier, prefix):
            raise ValueError(
                f"{label} must use its exact SDK CSPRNG namespace and "
                "32 lowercase hexadecimal suffix"
            )
        return identifier

    @classmethod
    def _require_allowed_simulation_identifier(cls, value: Any, label: str) -> str:
        identifier = cls._require_handle(value, label)
        if cls._is_exact_sdk_identifier(identifier, _SDK_SIMULATION_ID_PREFIX):
            return identifier
        if identifier.startswith(_BRIDGE_GENERATED_SIMULATION_ID_PREFIX):
            raise ValueError(
                f"{label} uses the bridge-reserved generated-handle namespace"
            )
        if identifier.startswith(_SDK_RESERVED_ID_PREFIX):
            raise ValueError(
                f"{label} uses a malformed or cross-domain reserved SDK namespace"
            )
        return identifier

    @staticmethod
    def _simulation_handle_owner(simulation_id: str) -> str:
        return "simulation-handle:" + simulation_id

    @staticmethod
    def _simulation_snapshot_owner(simulation_id: str) -> str:
        return "simulation:" + simulation_id

    @staticmethod
    def _require_simulation_creation_token(value: Any, label: str) -> str:
        if not isinstance(value, str):
            raise TypeError(f"{label} must be a string")
        if not value.startswith(_SIMULATION_CREATION_TOKEN_PREFIX):
            raise ValueError(f"{label} has an unsupported namespace")
        suffix = value[len(_SIMULATION_CREATION_TOKEN_PREFIX) :]
        if len(suffix) != _SIMULATION_CREATION_TOKEN_HEX_LENGTH or any(
            character not in "0123456789abcdef" for character in suffix
        ):
            raise ValueError(
                f"{label} must contain exactly 256 bits of lowercase hex"
            )
        return value

    def _allocate_simulation_id(
        self, requested: Any, creation_token: Any
    ) -> str:
        self._require_simulation_creation_token(creation_token, "creation_token")

        simulation_id = self._require_allowed_simulation_identifier(
            requested, "simulation_id"
        )
        if simulation_id in self.simulations:
            raise ValueError("simulation id is already active")
        if self._is_exact_sdk_identifier(
            simulation_id, _SDK_SIMULATION_ID_PREFIX
        ):
            if self._sdk_simulation_tombstones.contains_identifier(simulation_id):
                raise ValueError("simulation id has already been issued")
            self._sdk_simulation_tombstones.touch(
                simulation_id,
                self._simulation_handle_owner(simulation_id),
                "simulation",
            )
            return simulation_id

        if simulation_id in self._custom_simulation_ids:
            raise ValueError("simulation id has already been issued")
        if len(self._custom_simulation_ids) >= _CUSTOM_SIMULATION_ID_CAPACITY:
            raise RuntimeError("custom simulation id process-lifetime budget is exhausted")
        # Reserve before all capacity/claim/setup probes. A delayed cleanup from a
        # failed create can therefore never destroy a later resource under this ID.
        self._custom_simulation_ids.add(simulation_id)
        return simulation_id

    def _reserve_engine_state_id(
        self,
        simulation_id: str,
        requested: Any,
    ) -> str:
        state_id = self._require_exact_sdk_identifier(
            requested, _SDK_ENGINE_STATE_ID_PREFIX, "requested_state_id"
        )
        if (
            state_id in self._active_engine_state_owners
            or state_id in self._active_snapshot_owners
            or self._sdk_engine_state_tombstones.contains_identifier(state_id)
            or self._sdk_snapshot_tombstones.contains_identifier(state_id)
        ):
            raise ValueError("EngineState id has already been issued")
        self._sdk_engine_state_tombstones.touch(
            state_id,
            self._simulation_snapshot_owner(simulation_id),
            "engine_state",
        )
        return state_id

    def _snapshot_owner(self) -> str:
        if self.battle.battle_identifier in self.simulations:
            return "simulation:" + self.battle.battle_identifier
        return "live:" + self.battle.battle_identifier

    def _reserve_snapshot_id(self, requested: Any) -> str:
        snapshot_id = self._require_exact_sdk_identifier(
            requested, _SDK_SNAPSHOT_ID_PREFIX, "requested_snapshot_id"
        )
        if (
            snapshot_id in self._active_snapshot_owners
            or snapshot_id in self._active_engine_state_owners
            or self._sdk_snapshot_tombstones.contains_identifier(snapshot_id)
            or self._sdk_engine_state_tombstones.contains_identifier(snapshot_id)
        ):
            raise ValueError("snapshot id has already been issued")
        battles = [self.battle, *self.simulations.values()]
        if any(snapshot_id in battle.snapshots for battle in battles):
            raise ValueError("snapshot id is already active")
        self._sdk_snapshot_tombstones.touch(
            snapshot_id, self._snapshot_owner(), "legacy_snapshot"
        )
        return snapshot_id

    def _require_engine_state(
        self, simulation_id: str, state_id: Any
    ) -> tuple[FakeBattle, str]:
        identifier = self._require_exact_sdk_identifier(
            state_id, _SDK_ENGINE_STATE_ID_PREFIX, "state_id"
        )
        simulation = self.simulations[simulation_id]
        owner = self._simulation_snapshot_owner(simulation_id)
        if (
            self._active_engine_state_owners.get(identifier) != owner
            or identifier not in simulation.snapshots
        ):
            raise KeyError("requested handle is unavailable for this authority domain")
        return simulation, identifier

    def _require_legacy_snapshot(
        self, battle: FakeBattle, snapshot_id: Any
    ) -> str:
        identifier = self._require_exact_sdk_identifier(
            snapshot_id, _SDK_SNAPSHOT_ID_PREFIX, "snapshot_id"
        )
        owner = self._snapshot_owner()
        if (
            self._active_snapshot_owners.get(identifier) != owner
            or identifier not in battle.snapshots
        ):
            raise KeyError("requested handle is unavailable for this authority domain")
        return identifier

    def _retire_simulation_handles(self, simulation_id: str, battle: FakeBattle) -> int:
        owner = self._simulation_snapshot_owner(simulation_id)
        released = 0
        for identifier in tuple(battle.snapshots):
            if self._active_engine_state_owners.get(identifier) == owner:
                self._active_engine_state_owners.pop(identifier, None)
                self._sdk_engine_state_tombstones.touch(
                    identifier, owner, "engine_state"
                )
                released += 1
            elif self._active_snapshot_owners.get(identifier) == owner:
                self._active_snapshot_owners.pop(identifier, None)
                self._sdk_snapshot_tombstones.touch(
                    identifier, owner, "legacy_snapshot"
                )
                released += 1
        battle.snapshots.clear()
        return released

    def _spell_query_stale_reason(self, params: dict[str, Any]) -> str | None:
        if self.battle.terminal():
            return "battle_terminal"
        state_hash = self.battle.state_hash()
        if params.get("expected_state_hash") not in (None, state_hash):
            return "state_hash_changed"
        requested_team_id = params.get("team_id", self.battle.active_team)
        if requested_team_id is None:
            requested_team_id = self.battle.active_team
        if requested_team_id != self.battle.active_team:
            return "current_team_changed"
        return None

    def _spell_query_identity(self, params: dict[str, Any]) -> dict[str, Any]:
        terminal = self.battle.terminal()
        return {
            "actor": {
                "troop_id": None if terminal else self.battle.active_troop,
                "team_id": None if terminal else self.battle.active_team,
            },
            "current_team_id": None if terminal else self.battle.active_team,
            "requested_team_id": params.get("team_id"),
        }

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        """In-memory private transport with the same redaction boundary as TCP."""

        expected_by_method = {
            "battle.observe": frozenset({"controller_session"}),
            "battle.action_set": frozenset(
                {"controller_session", "decision_token"}
            ),
            "battle.spell_target_options": frozenset(
                {"controller_session", "decision_token"}
            ),
            "battle.resolve_spell_choice": frozenset(
                {"controller_session", "decision_token"}
            ),
            "battle.step": frozenset({"controller_session", "decision_token"}),
            "battle.sim.observe": frozenset({"controller_session"}),
            "battle.sim.action_set": frozenset(
                {"controller_session", "decision_token"}
            ),
            "battle.sim.spell_target_options": frozenset(
                {"controller_session", "decision_token"}
            ),
            "battle.sim.resolve_spell_choice": frozenset(
                {"controller_session", "decision_token"}
            ),
            "battle.sim.step": frozenset(
                {"controller_session", "decision_token"}
            ),
            "battle.sim.fair_stochastic_runtime_preflight": frozenset(
                {"root_state_id"}
            ),
            "battle.sim.fair_stochastic_session_open": frozenset(
                {"controller_seed", "session_creation_token", "root_state_id"}
            ),
            "battle.sim.fair_stochastic_probe": frozenset({"controller_seed"}),
            "battle.sim.fair_stochastic_branch": frozenset(
                {
                    "session_creation_token",
                    "request_creation_token",
                    "sample_set_id",
                }
            ),
            "battle.sim.fair_stochastic_branch_commit": frozenset(
                {"session_creation_token", "request_creation_token"}
            ),
            "battle.sim.fair_stochastic_branch_rollback": frozenset(
                {"session_creation_token", "request_creation_token"}
            ),
            "battle.sim.fair_stochastic_continuation_observe": frozenset(
                {"session_creation_token"}
            ),
            "battle.sim.fair_stochastic_continuation_legal_actions": frozenset(
                {"session_creation_token"}
            ),
            "battle.sim.fair_stochastic_continuation_release": frozenset(
                {"session_creation_token"}
            ),
            "battle.sim.fair_stochastic_session_release": frozenset(
                {"session_creation_token"}
            ),
        }
        if sensitive_fields != expected_by_method.get(method):
            raise ValueError("fake private RPC sensitive-field contract mismatch")
        if any(field not in params for field in sensitive_fields):
            raise ValueError("fake private RPC is missing a sensitive field")
        try:
            result = self.call(method, dict(params))
        except Exception:
            pass
        else:
            return result
        raise RuntimeError("private fake bridge call failed; details redacted")

    def call(self, method: str, params: dict[str, Any]) -> Any:
        with self.lock:
            if method == "battle.fixture.probe":
                fixture, digest, requested, creation_token = self._fixture_request(
                    params, allow_simulation_id=False
                )
                if requested is not None:
                    raise AssertionError("probe unexpectedly accepted simulation_id")
                if creation_token is not None:
                    raise AssertionError("probe unexpectedly accepted creation_token")
                return self._fixture_probe_result(fixture, digest)
            if method == "battle.fixture.create":
                fixture, digest, requested, creation_token = self._fixture_request(
                    params, allow_simulation_id=True
                )
                if creation_token is None:
                    raise AssertionError(
                        "fixture create unexpectedly omitted creation_token"
                    )
                probe = self._fixture_probe_result(fixture, digest)
                if not probe["compatible"]:
                    return {
                        "schema": FIXTURE_EXECUTION_SCHEMA,
                        "created": False,
                        "reason": probe["reasons"][0],
                        "fixture_id": fixture["fixture_id"],
                        "fixture_descriptor_sha256": digest,
                        "simulation_id": requested,
                        "qualification_required": True,
                    }

                source_hash = self.battle.state_hash()
                source_snapshot_count = len(self.battle.snapshots)
                simulation_id = self._allocate_simulation_id(
                    requested, creation_token
                )
                if self.fixture_create_failure_stage == "no_spare_after_reservation":
                    return {
                        "schema": FIXTURE_EXECUTION_SCHEMA,
                        "created": False,
                        "reason": "no_spare_battlefield",
                        "fixture_id": fixture["fixture_id"],
                        "fixture_descriptor_sha256": digest,
                        "simulation_id": simulation_id,
                        "qualification_required": True,
                    }
                clone: FakeBattle | None = None
                try:
                    if self.fixture_create_failure_stage == "after_reservation":
                        raise RuntimeError("injected fixture failure after reservation")
                    clone = FakeBattle(
                        battle_identifier=simulation_id,
                        source_state_hash=source_hash,
                    )
                    execution = fixture["execution"]
                    clone.seed = execution["battle_rng_seed"]
                    clone.rng = random.Random(execution["unity_rng_seed"])
                    clone.turn = 0
                    clone.a_hp = 5
                    clone.b_hp = 5
                    clone.team_names = [team["name"] for team in fixture["teams"]]
                    clone.team_factions = [
                        team["faction_index"] for team in fixture["teams"]
                    ]
                    clone.commander_names = [
                        team["commander"]["name"] for team in fixture["teams"]
                    ]
                    clone.map_type = fixture["map"]["level_type"]
                    clone.quick_battle = False
                    self.simulations[simulation_id] = clone
                    self._active_simulation_creation_tokens[
                        simulation_id
                    ] = creation_token
                    if self.fixture_create_failure_stage == "after_publication":
                        raise RuntimeError("injected fixture failure after publication")
                    observation = clone.observe()
                    if [team["name"] for team in observation["teams"]] != clone.team_names:
                        raise RuntimeError("fake fixture team-name readback failed")
                    if self.battle.state_hash() != source_hash:
                        raise RuntimeError("fake fixture creation changed the live source")
                    if len(self.battle.snapshots) != source_snapshot_count:
                        raise RuntimeError("fake fixture creation changed live snapshots")
                except Exception:
                    published = self.simulations.pop(simulation_id, None)
                    self._active_simulation_creation_tokens.pop(
                        simulation_id, None
                    )
                    if published is not None:
                        published.snapshots.clear()
                    raise

                map_evidence = probe["map"]
                return {
                    "schema": FIXTURE_EXECUTION_SCHEMA,
                    "created": True,
                    "simulation_id": simulation_id,
                    "battle_identifier": simulation_id,
                    "fixture_id": fixture["fixture_id"],
                    "fixture_descriptor_sha256": digest,
                    "runtime": probe["runtime"],
                    "backend": probe["backend"],
                    "execution_backend": FIXTURE_EXECUTION_BACKEND,
                    "map": map_evidence,
                    "rng": {
                        "semantics": FIXTURE_RNG_SEMANTICS,
                        "battle_rng_seed": fixture["execution"]["battle_rng_seed"],
                        "unity_rng_seed": fixture["execution"]["unity_rng_seed"],
                        "seed_application": (
                            "battle_seed_before_replace;"
                            "unity_seed_sandboxed_for_full_setup"
                        ),
                    },
                    "setup_applied": dict(fixture["execution"]["setup"]),
                    "teams": [
                        {
                            "side": team["side"],
                            "team_id": index,
                            "name": team["name"],
                            "faction_index": team["faction_index"],
                            "commander_name": team["commander"]["name"],
                            "troop_faction_indices": [
                                troop["faction_index"] for troop in team["troops"]
                            ],
                            "formation_spawnpoint_ids": [
                                troop["spawnpoint_id"]
                                for troop in team["troops"]
                            ],
                        }
                        for index, team in enumerate(fixture["teams"])
                    ],
                    "server_only": True,
                    "renderer_created": False,
                    "context_frozen": True,
                    "parent_subcontext_detached": True,
                    "zenject_tick_detached": True,
                    "zenject_late_tick_detached": True,
                    "dispatch_queues_unchanged": True,
                    "source_live_unchanged": True,
                    "qualification_required": True,
                }
            if method == "battle.sim.create":
                required = {"simulation_id", "creation_token"}
                if set(params) != required:
                    raise ValueError(
                        "battle.sim.create has unsupported or missing fields"
                    )
                creation_token = self._require_simulation_creation_token(
                    params.get("creation_token"), "creation_token"
                )
                simulation_id = self._allocate_simulation_id(
                    params.get("simulation_id"), creation_token
                )
                source_state_hash = self.battle.state_hash()
                clone = FakeBattle(
                    battle_identifier=simulation_id,
                    source_state_hash=source_state_hash,
                )
                clone._restore_state({
                    "seed": self.battle.seed,
                    "turn": self.battle.turn,
                    "a_hp": self.battle.a_hp,
                    "b_hp": self.battle.b_hp,
                    "rng_state": self.battle.rng.getstate(),
                    "team_names": deepcopy(self.battle.team_names),
                    "team_factions": list(self.battle.team_factions),
                    "commander_names": list(self.battle.commander_names),
                    "map_type": self.battle.map_type,
                    "quick_battle": self.battle.quick_battle,
                    "opaque_identity_registry": self.battle._identity_registry.snapshot(),
                })
                clone._identity_registry = _FakeOpaqueIdentityRegistry.from_snapshot(
                    clone._identity_registry.snapshot(), fork_destination=True
                )
                self.simulations[simulation_id] = clone
                self._active_simulation_creation_tokens[
                    simulation_id
                ] = creation_token
                return {
                    "schema": "soc-isolated-sim-create/0.4.4",
                    "created": True,
                    "simulation_id": simulation_id,
                    "simulation_battle_identifier": clone.battle_identifier,
                    "source_battle_identifier": self.battle.battle_identifier,
                    "source_state_hash": source_state_hash,
                    "simulation_state_hash": clone.state_hash(),
                    "source_unchanged": True,
                    "server_only": True,
                    "renderer_attached": False,
                    "context_frozen": True,
                    "parent_subcontext_detached": True,
                    "zenject_tick_detached": True,
                    "zenject_late_tick_detached": True,
                    "simulation_backend": "fake-isolated",
                }
            if method == "battle.sim.destroy":
                required = {"simulation_id", "expected_creation_token"}
                if set(params) != required:
                    raise ValueError(
                        "battle.sim.destroy has unsupported or missing fields"
                    )
                simulation_id = self._require_allowed_simulation_identifier(
                    params.get("simulation_id"), "simulation_id"
                )
                expected_creation_token = self._require_simulation_creation_token(
                    params.get("expected_creation_token"), "expected_creation_token"
                )
                simulation = self.simulations.get(simulation_id)
                if simulation is not None:
                    active_creation_token = self._active_simulation_creation_tokens.get(
                        simulation_id
                    )
                    if active_creation_token is None or not hmac.compare_digest(
                        active_creation_token, expected_creation_token
                    ):
                        return {
                            "schema": "soc-isolated-sim-destroy/0.4.4",
                            "simulation_id": simulation_id,
                            "destroyed": False,
                            "reason": "ownership_mismatch",
                        }
                    self._invalidate_battle_lease(simulation)
                    self.simulations.pop(simulation_id, None)
                    self._active_simulation_creation_tokens.pop(
                        simulation_id, None
                    )
                destroyed = simulation is not None
                result = {
                    "schema": "soc-isolated-sim-destroy/0.4.4",
                    "simulation_id": simulation_id,
                    "destroyed": destroyed,
                }
                if simulation is not None:
                    released_snapshots = self._retire_simulation_handles(
                        simulation_id, simulation
                    )
                    if self._is_exact_sdk_identifier(
                        simulation_id, _SDK_SIMULATION_ID_PREFIX
                    ):
                        self._sdk_simulation_tombstones.touch(
                            simulation_id,
                            self._simulation_handle_owner(simulation_id),
                            "simulation",
                        )
                    result.update(
                        released_snapshots=released_snapshots,
                        source_unchanged=True,
                        source_json_unchanged=True,
                        source_bacteria_unchanged=True,
                        source_rng_unchanged=True,
                    )
                else:
                    if self._is_exact_sdk_identifier(
                        simulation_id, _SDK_SIMULATION_ID_PREFIX
                    ):
                        known_absent = self._sdk_simulation_tombstones.acknowledge_absent(
                            simulation_id,
                            self._simulation_handle_owner(simulation_id),
                            "simulation",
                        )
                    else:
                        known_absent = simulation_id in self._custom_simulation_ids
                    result["reason"] = "already_absent" if known_absent else "not_found"
                return result
            if method == "battle.sim.list":
                return {
                    "schema": "soc-isolated-sim-list/0.4.4",
                    "count": len(self.simulations),
                    "backend_fault": None,
                    "simulations": [
                        {
                            "simulation_id": simulation_id,
                            "lifecycle_state": "active",
                            "ownership_state": "claimed",
                            "ready": True,
                            "battlefield_claimed": True,
                            "no_touch": False,
                            "faulted": False,
                            "fault_reason": None,
                            "last_lifecycle_error": None,
                            "source_battle_identifier": "fake-battle",
                            "source_state_hash": battle.source_state_hash,
                            "state_hash": battle.state_hash(),
                            "state_inspected": False,
                            "active": not battle.terminal(),
                            "finalized": battle.terminal(),
                            "context_frozen": True,
                            "context_topology_error": None,
                            "topology_was_normalized": False,
                            "claim_attempted": True,
                            "claim_returned_and_ownership_confirmed": True,
                            "clean_release_proven": False,
                            "parent_subcontext_detached": True,
                            "zenject_tick_detached": True,
                            "zenject_late_tick_detached": True,
                            "suppressed_client_dispatch_messages": 0,
                            "last_suppressed_client_dispatch_messages": 0,
                            "created_utc": "fake",
                        }
                        for simulation_id, battle in sorted(self.simulations.items())
                    ],
                }
            if method == "battle.sim.metrics":
                simulation_snapshot_count = sum(len(sim.snapshots) for sim in self.simulations.values())
                live_snapshot_count = len(self.battle.snapshots)
                return {
                    "schema": SIMULATION_METRICS_SCHEMA,
                    "simulation_count": len(self.simulations),
                    "active_simulation_count": len(self.simulations),
                    "cleanup_pending_simulation_count": 0,
                    "faulted_simulation_count": 0,
                    "frozen_simulation_count": len(self.simulations),
                    "simulation_backend_fault": None,
                    "snapshot_count": simulation_snapshot_count + live_snapshot_count,
                    "simulation_snapshot_count": simulation_snapshot_count,
                    "live_snapshot_count": live_snapshot_count,
                    "active_battle_count": 1 + len(self.simulations),
                    "suppressed_client_dispatch_messages_total": 0,
                    "opaque_identity_registry": self._opaque_identity_metrics(),
                    "decision_lease_registry": self._decision_leases.metrics(),
                    "handle_tombstones": {
                        "sdk_simulation": self._sdk_simulation_tombstones.metrics(),
                        "sdk_engine_state": self._sdk_engine_state_tombstones.metrics(),
                        "sdk_legacy_snapshot": self._sdk_snapshot_tombstones.metrics(),
                        "custom_simulation_process_lifetime_count": len(
                            self._custom_simulation_ids
                        ),
                        "custom_simulation_process_lifetime_capacity": (
                            _CUSTOM_SIMULATION_ID_CAPACITY
                        ),
                    },
                    "managed_heap_bytes": 10_000_000,
                    "working_set_bytes": 100_000_000,
                    "private_memory_bytes": 90_000_000,
                    "gc_collections": {"gen0": 0, "gen1": 0, "gen2": 0},
                    "timestamp_utc": "fake",
                }
            if method == "battle.sim.drift_diagnostics":
                simulation_id = self._require_handle(
                    params.get("simulation_id"), "simulation_id"
                )
                simulation = self.simulations[simulation_id]
                raw_state = simulation.observe_raw()
                return {
                    "schema": "soc-sim-drift-diagnostics/0.5.3.2",
                    "comparable": True,
                    "simulation_faulted": False,
                    "fault_reason": None,
                    "simulation_id": simulation_id,
                    "immediate_state_hash": simulation.state_hash(),
                    "current_state_hash": simulation.state_hash(),
                    "drifted": False,
                    "immediate_state": raw_state,
                    "current_state": raw_state,
                    "last_committed_state_hash": simulation.state_hash(),
                    "last_committed_operation": "fake",
                    "last_committed_utc": "fake",
                    "runtime": {
                        "context_type": "fake",
                        "context_detached_from_parent": True,
                        "context_removed_from_tickable_manager": True,
                        "context_removed_from_late_tickable_manager": True,
                        "local_tickables": [],
                        "local_late_tickables": [],
                        "server_response_subscribers": [],
                        "bacteria_change_set_dirty": False,
                        "bacteria_modifier_sets": 0,
                        "suppressed_client_dispatch_messages": 0,
                        "last_suppressed_client_dispatch_messages": 0,
                    },
                    "last_step_utc": None,
                }
            if method == "battle.sim.snapshot":
                simulation_id = self._require_handle(
                    params.get("simulation_id"), "simulation_id"
                )
                if set(params) != {"simulation_id", "requested_state_id"}:
                    raise ValueError("battle.sim.snapshot has unsupported fields")
                simulation = self.simulations[simulation_id]
                state_id = self._reserve_engine_state_id(
                    simulation_id, params.get("requested_state_id")
                )
                state_id, state_hash = simulation.save(state_id)
                self._active_engine_state_owners[state_id] = (
                    self._simulation_snapshot_owner(simulation_id)
                )
                return {
                    "schema": ENGINE_STATE_HANDLE_SCHEMA,
                    "operation": "snapshot",
                    "simulation_id": simulation_id,
                    "state_id": state_id,
                    "state_hash": state_hash,
                    "source_state_id": None,
                    "opaque": True,
                    "complete": True,
                    "policy_visible": False,
                    "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
                }
            if method == "battle.sim.clone_state":
                simulation_id = self._require_handle(
                    params.get("simulation_id"), "simulation_id"
                )
                if set(params) != {
                    "simulation_id",
                    "state_id",
                    "requested_state_id",
                }:
                    raise ValueError("battle.sim.clone_state has unsupported fields")
                source_state_id = self._require_handle(
                    params.get("state_id"), "state_id"
                )
                simulation, source_state_id = self._require_engine_state(
                    simulation_id, source_state_id
                )
                state_id = self._reserve_engine_state_id(
                    simulation_id, params.get("requested_state_id")
                )
                state_id, state_hash = simulation.clone_snapshot(
                    source_state_id, state_id
                )
                self._active_engine_state_owners[state_id] = (
                    self._simulation_snapshot_owner(simulation_id)
                )
                return {
                    "schema": ENGINE_STATE_HANDLE_SCHEMA,
                    "operation": "clone",
                    "simulation_id": simulation_id,
                    "state_id": state_id,
                    "state_hash": state_hash,
                    "source_state_id": source_state_id,
                    "opaque": True,
                    "complete": True,
                    "policy_visible": False,
                    "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
                }
            if method == "battle.sim.fork":
                simulation_id = self._require_handle(
                    params.get("simulation_id"), "simulation_id"
                )
                allowed = {
                    "simulation_id",
                    "state_id",
                    "fork_simulation_id",
                    "creation_token",
                }
                if set(params) != allowed:
                    raise ValueError("battle.sim.fork has unsupported or missing fields")
                source, source_state_id = self._require_engine_state(
                    simulation_id, params.get("state_id")
                )
                self._invalidate_battle_lease(source)
                source_snapshot = deepcopy(
                    source._verified_snapshot(source_state_id)
                )
                source_state_hash = str(source_snapshot["complete_state_hash"])
                source_current_hash = source.state_hash()
                live_hash = self.battle.state_hash()

                fork_simulation_id = self._allocate_simulation_id(
                    params.get("fork_simulation_id"), params.get("creation_token")
                )
                if fork_simulation_id == simulation_id:
                    raise ValueError(
                        "battle.sim.fork destination must differ from its source"
                    )
                fork = FakeBattle(
                    battle_identifier=fork_simulation_id,
                    source_state_hash=source_state_hash,
                )
                fork._restore_state(
                    source_snapshot,
                    preserve_battle_identifier=True,
                )
                fork._identity_registry = _FakeOpaqueIdentityRegistry.from_snapshot(
                    fork._identity_registry.snapshot(), fork_destination=True
                )
                fork_state_hash = fork.state_hash()
                if fork_state_hash == source_state_hash:
                    raise RuntimeError(
                        "fake fork complete hash did not include its rewritten identifier"
                    )
                if source.state_hash() != source_current_hash:
                    raise RuntimeError("fake fork changed its source simulation")
                if self.battle.state_hash() != live_hash:
                    raise RuntimeError("fake fork changed the live battle")

                creation_token = self._require_simulation_creation_token(
                    params.get("creation_token"), "creation_token"
                )
                self.simulations[fork_simulation_id] = fork
                self._active_simulation_creation_tokens[
                    fork_simulation_id
                ] = creation_token
                return {
                    "schema": ENGINE_STATE_FORK_SCHEMA,
                    "forked": True,
                    "source_simulation_id": simulation_id,
                    "source_state_id": source_state_id,
                    "source_state_hash": source_state_hash,
                    "fork_simulation_id": fork_simulation_id,
                    "fork_battle_identifier": fork_simulation_id,
                    "fork_state_hash": fork_state_hash,
                    "source_state_unchanged": True,
                    "source_simulation_unchanged": True,
                    "source_live_unchanged": True,
                    "source_live_json_unchanged": True,
                    "source_live_bacteria_unchanged": True,
                    "source_live_rng_unchanged": True,
                    "serializer_equivalent_except_battle_identifier": True,
                    "rng_equal": True,
                    "bacteria_equal": True,
                    "server_only": True,
                    "renderer_attached": False,
                    "context_frozen": True,
                    "parent_subcontext_detached": True,
                    "zenject_tick_detached": True,
                    "zenject_late_tick_detached": True,
                    "simulation_backend": "fake-isolated",
                    "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
                    "runtime_qualification_required": True,
                }
            if method == "battle.sim.restore_state":
                simulation_id = self._require_handle(
                    params.get("simulation_id"), "simulation_id"
                )
                if set(params) != {"simulation_id", "state_id"}:
                    raise ValueError("battle.sim.restore_state has unsupported fields")
                simulation, state_id = self._require_engine_state(
                    simulation_id, params.get("state_id")
                )
                self._invalidate_battle_lease(simulation)
                state_hash = str(
                    simulation.snapshots[state_id]["complete_state_hash"]
                )
                observation = simulation.load(state_id)
                return {
                    "schema": ENGINE_STATE_RESTORE_SCHEMA,
                    "simulation_id": simulation_id,
                    "state_id": state_id,
                    "state_hash": state_hash,
                    "restored": True,
                    "observation": _agent_observation_from_wire(observation),
                }
            if method == "battle.sim.release_engine_state":
                simulation_id = self._require_handle(
                    params.get("simulation_id"), "simulation_id"
                )
                if set(params) != {"simulation_id", "state_id"}:
                    raise ValueError(
                        "battle.sim.release_engine_state has unsupported fields"
                    )
                state_id = self._require_exact_sdk_identifier(
                    params.get("state_id"),
                    _SDK_ENGINE_STATE_ID_PREFIX,
                    "state_id",
                )
                simulation = self.simulations[simulation_id]
                owner = self._simulation_snapshot_owner(simulation_id)
                released = False
                if self._active_engine_state_owners.get(state_id) == owner:
                    released = simulation.snapshots.pop(state_id, None) is not None
                    if released:
                        self._active_engine_state_owners.pop(state_id, None)
                        self._sdk_engine_state_tombstones.touch(
                            state_id, owner, "engine_state"
                        )
                result = {
                    "schema": ENGINE_STATE_RELEASE_SCHEMA,
                    "simulation_id": simulation_id,
                    "state_id": state_id,
                    "released": released,
                }
                if not released:
                    result["reason"] = (
                        "already_absent"
                        if self._sdk_engine_state_tombstones.acknowledge_absent(
                            state_id, owner, "engine_state"
                        )
                        else "not_found"
                    )
                return result
            if method == "battle.sim.engine_state_hash":
                simulation_id = self._require_handle(
                    params.get("simulation_id"), "simulation_id"
                )
                if set(params) != {"simulation_id"}:
                    raise ValueError(
                        "battle.sim.engine_state_hash has unsupported fields"
                    )
                simulation = self.simulations[simulation_id]
                return {
                    "schema": ENGINE_STATE_HASH_SCHEMA,
                    "simulation_id": simulation_id,
                    "state_hash": simulation.state_hash(),
                    "policy_visible": False,
                }
            if method == "battle.sim.engine_state_step":
                if set(params) != {
                    "simulation_id",
                    "state_id",
                    "action",
                    "include_debug_state",
                }:
                    raise ValueError(
                        "battle.sim.engine_state_step has unsupported fields"
                    )
                simulation_id = self._require_allowed_simulation_identifier(
                    params.get("simulation_id"), "simulation_id"
                )
                simulation, state_id = self._require_engine_state(
                    simulation_id, params.get("state_id")
                )
                self._invalidate_battle_lease(simulation)
                action = params.get("action")
                if not isinstance(action, Mapping):
                    raise TypeError("action must be an object")
                validate_action(action)
                include_debug = params.get("include_debug_state")
                if not isinstance(include_debug, bool):
                    raise TypeError("include_debug_state must be a boolean")

                source_hash = self.battle.state_hash()
                entry_hash = simulation.state_hash()
                branch = simulation.branch_step(
                    state_id,
                    dict(action),
                    {},
                    include_debug,
                )
                return {
                    "schema": ENGINE_STATE_STEP_SCHEMA,
                    "step": branch["step"],
                    "simulation_id": simulation_id,
                    "base_restored": branch["base_restored"],
                    "entry_state_hash": entry_hash,
                    "branch_base_state_hash": branch["base_state_hash"],
                    "rng_state_restored": branch["rng_state_restored"],
                    "rng_semantics": FIXED_HIDDEN_RNG_EXACT_REPLAY,
                    "presentation_suppressed": branch["presentation_suppressed"],
                    "source_live_unchanged": self.battle.state_hash() == source_hash,
                    "source_live_json_unchanged": True,
                    "source_live_bacteria_unchanged": True,
                    "source_live_rng_unchanged": True,
                    "debug_state": branch["debug_state"],
                    "debug_runtime": branch["debug_runtime"],
                }
            if method == "battle.sim.fair_stochastic_runtime_preflight":
                validate_fair_stochastic_runtime_preflight_request(params)
                simulation_id = str(params["simulation_id"])
                preflight_id = str(params["preflight_id"])
                root_state_id = str(params["root_state_id"])
                simulation, state_id = self._require_engine_state(
                    simulation_id, root_state_id
                )
                root_binding = str(
                    simulation.snapshots[state_id]["complete_state_hash"]
                )
                runtime = self._fair_stochastic_runtime()
                # Parse locally too: the fake must exercise the same closed identity
                # contract even though it can never be externally qualified.
                parsed_runtime = fair_stochastic_runtime_identity(runtime)
                return {
                    "schema": FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA,
                    "simulation_id": simulation_id,
                    "preflight_id": preflight_id,
                    "root_state_binding_sha256": root_binding,
                    "runtime_binding_epoch": "fake-runtime-epoch-1",
                    "runtime": runtime,
                    "runtime_identity_sha256": (
                        canonical_fair_stochastic_runtime_identity_sha256(
                            parsed_runtime
                        )
                    ),
                    "production_backend_available": False,
                    "qualification_claimed": False,
                    "recheck_policy": "every_session_rpc",
                }
            if method == "battle.sim.fair_stochastic_session_open":
                seed_wire = params.get("controller_seed")
                try:
                    validate_fair_stochastic_session_open_request(params)
                    simulation_id = str(params["simulation_id"])
                    session_id = str(params["session_id"])
                    session_creation_token = str(
                        params["session_creation_token"]
                    )
                    root_state_id = str(params["root_state_id"])
                    simulation = self.simulations.get(simulation_id)
                    if simulation is None:
                        raise KeyError("unknown simulation for stochastic open")

                    existing_owner = self._issued_stochastic_session_owners.get(
                        session_id
                    )
                    if existing_owner is not None:
                        if (
                            existing_owner[0] != simulation_id
                            or not hmac.compare_digest(
                                existing_owner[1], session_creation_token
                            )
                        ):
                            raise ValueError(
                                "stochastic session id ownership capability mismatch"
                            )
                        reason = "session_id_already_issued"
                        qualification_required = False
                    else:
                        # Reserve before inspecting the requested root. Even a
                        # structured rejection remains a process-lifetime no-ABA
                        # tombstone owned by this simulation.
                        self._issued_stochastic_session_owners[
                            session_id
                        ] = (simulation_id, session_creation_token)
                        try:
                            self._require_engine_state(simulation_id, root_state_id)
                        except (KeyError, ValueError):
                            reason = "root_state_unavailable"
                            qualification_required = False
                        else:
                            reason = "backend_unqualified"
                            qualification_required = True
                    return {
                        "schema": FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
                        "opened": False,
                        "simulation_id": simulation_id,
                        "session_id": session_id,
                        "reason": reason,
                        "qualification_required": qualification_required,
                    }
                finally:
                    if type(seed_wire) is list:
                        scrub_controller_seed_material(seed_wire)
            if method == "battle.sim.fair_stochastic_session_release":
                validate_fair_stochastic_session_release_request(params)
                simulation_id = str(params["simulation_id"])
                session_id = str(params["session_id"])
                session_creation_token = str(params["session_creation_token"])
                request_id = str(params["request_id"])
                if simulation_id not in self.simulations:
                    raise KeyError("unknown simulation for stochastic release")
                existing_owner = self._issued_stochastic_session_owners.get(session_id)
                if existing_owner is None:
                    # Cleanup may race a lost request that never reached the fake.
                    # The cleanup itself establishes the owner-bound tombstone.
                    self._issued_stochastic_session_owners[
                        session_id
                    ] = (simulation_id, session_creation_token)
                elif (
                    existing_owner[0] != simulation_id
                    or not hmac.compare_digest(
                        existing_owner[1], session_creation_token
                    )
                ):
                    raise ValueError(
                        "stochastic session id ownership capability mismatch"
                    )
                return {
                    "schema": FAIR_STOCHASTIC_SESSION_RELEASE_SCHEMA,
                    "simulation_id": simulation_id,
                    "session_id": session_id,
                    "request_id": request_id,
                    "runtime_identity_sha256": params[
                        "runtime_identity_sha256"
                    ],
                    "runtime_binding_epoch": params["runtime_binding_epoch"],
                    "released": True,
                    "released_continuation_count": 0,
                    "already_absent": True,
                }
            if method == "battle.sim.fair_stochastic_probe":
                seed_wire = params.get("controller_seed")
                try:
                    validate_fair_stochastic_probe_request(params)
                    simulation_id = str(params["simulation_id"])
                    probe_id = str(params["probe_id"])
                    root_state_id = str(params["root_state_id"])
                    simulation = self.simulations.get(simulation_id)
                    if simulation is None:
                        raise KeyError("unknown stochastic probe root")
                    try:
                        self._require_engine_state(simulation_id, root_state_id)
                    except (KeyError, ValueError):
                        raise KeyError("unknown stochastic probe root") from None
                    return {
                        "schema": FAIR_STOCHASTIC_PROBE_SCHEMA,
                        "simulation_id": simulation_id,
                        "probe_id": probe_id,
                        "sampling_mode": CONTROLLER_REPRODUCIBLE,
                        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
                        "qualification_only": True,
                        "competitive_usable": False,
                        "real_game_qualified": False,
                        "complete": False,
                        "failure_code": "unsupported_runtime",
                        "samples_per_action": params["samples_per_action"],
                        "branches": [],
                        "diagnostics": {
                            "source_unity_rng_unchanged": False,
                            "source_instance_random_seed_ignored": False,
                            "pre_deserialize_seed_scrubbing": False,
                            "atomic_publication": False,
                            "sentinel_manifest_complete": False,
                            "sentinel_manifest_sha256": hashlib.sha256(
                                b"fake-unqualified-no-stochastic-callsite-manifest"
                            ).hexdigest(),
                            "observed_sentinel_rejections": 0,
                        },
                    }
                finally:
                    if type(seed_wire) is list:
                        scrub_controller_seed_material(seed_wire)
            if method == "battle.sim.fair_stochastic_branch":
                raise NotImplementedError(
                    FAIR_STOCHASTIC_BRANCH_SCHEMA
                    + " is unavailable: fair stochastic continuations are not implemented"
                )
            if method == "battle.sim.batch_branch_step":
                simulation_id = self._require_handle(
                    params.get("simulation_id"), "simulation_id"
                )
                simulation = self.simulations[simulation_id]
                self._invalidate_battle_lease(simulation)
                previous_battle = self.battle
                self.battle = simulation
                try:
                    snapshot_id = self._require_legacy_snapshot(
                        simulation, params.get("snapshot_id")
                    )
                finally:
                    self.battle = previous_battle
                actions = params.get("actions")
                if not isinstance(actions, list):
                    raise TypeError("actions must be a list")
                if not 1 <= len(actions) <= 32:
                    raise ValueError("actions must contain between 1 and 32 entries")
                expected = params.get("expected", {})
                if not isinstance(expected, Mapping):
                    raise TypeError("expected must be an object")
                if set(expected) - {"troop_id", "team_id"}:
                    raise ValueError("expected contains unsupported fields")
                include_debug = params.get("include_debug_state", False)
                if not isinstance(include_debug, bool):
                    raise TypeError("include_debug_state must be a boolean")
                normalized_actions: list[dict[str, Any]] = []
                for index, action in enumerate(actions):
                    if not isinstance(action, Mapping):
                        raise TypeError(f"actions[{index}] must be an object")
                    validate_action(action)
                    normalized_actions.append(dict(action))

                source_hash = self.battle.state_hash()
                entry_hash = simulation.state_hash()
                branch_results: list[dict[str, Any]] = []
                for action in normalized_actions:
                    result = dict(
                        simulation.branch_step(
                            snapshot_id,
                            action,
                            dict(expected),
                            include_debug,
                        )
                    )
                    result.update(
                        simulation_id=simulation_id,
                        entry_state_hash=simulation.state_hash(),
                        branch_base_state_hash=result["base_state_hash"],
                        rng_semantics="fixed_hidden_rng_exact_replay",
                        source_live_unchanged=self.battle.state_hash() == source_hash,
                        source_live_json_unchanged=True,
                        source_live_bacteria_unchanged=True,
                        source_live_rng_unchanged=True,
                    )
                    branch_results.append(result)
                return {
                    "schema": "soc-sim-batch-branch/0.6",
                    "simulation_id": simulation_id,
                    "snapshot_id": snapshot_id,
                    "count": len(branch_results),
                    "entry_state_hash": entry_hash,
                    "branch_base_state_hash": branch_results[0][
                        "branch_base_state_hash"
                    ],
                    "base_restored": simulation.state_hash() == entry_hash,
                    "rng_state_restored": True,
                    "rng_semantics": "fixed_hidden_rng_exact_replay",
                    "presentation_suppressed": True,
                    "source_live_unchanged": self.battle.state_hash() == source_hash,
                    "source_live_json_unchanged": True,
                    "source_live_bacteria_unchanged": True,
                    "source_live_rng_unchanged": True,
                    "batch_elapsed_ms": 0.0,
                    "branches": branch_results,
                }
            if method.startswith("battle.sim."):
                simulation_id = self._require_handle(
                    params.get("simulation_id"), "simulation_id"
                )
                simulation = self.simulations[simulation_id]
                suffix = method[len("battle.sim."):]
                nested_method = "battle." + suffix
                nested_params = dict(params)
                nested_params.pop("simulation_id", None)
                previous = self.battle
                source_state_hash = previous.state_hash()
                self.battle = simulation
                try:
                    result = self.call(nested_method, nested_params)
                finally:
                    self.battle = previous
                if suffix == "branch_step":
                    result = dict(result)
                    result["simulation_id"] = simulation_id
                    result["entry_state_hash"] = simulation.state_hash()
                    result["branch_base_state_hash"] = result["base_state_hash"]
                    result["rng_semantics"] = "fixed_hidden_rng_exact_replay"
                    result["source_live_unchanged"] = (
                        previous.state_hash() == source_state_hash
                    )
                    result["source_live_json_unchanged"] = True
                    result["source_live_bacteria_unchanged"] = True
                    result["source_live_rng_unchanged"] = True
                elif suffix in {"save_state", "release_state"}:
                    result = dict(result)
                    result["simulation_id"] = simulation_id
                return result

            if method == "ping":
                return {
                    "bridge": "fake",
                    "bridge_version": __version__,
                    "protocol": PROTOCOL_VERSION,
                    "game_version": "fake-game/1",
                    "unity_version": "fake-unity/1",
                    "runtime_platform": "fake",
                }
            if method == "capabilities":
                return {
                    "schema": CAPABILITY_SCHEMA,
                    "adapter_profile": FAKE_CAPABILITY_PROFILE,
                    "game_bound": False,
                    "fake_battle": True,
                    "battle_reset": True,
                    "battle_observe": True,
                    "battle_observe_raw": True,
                    "battle_observation_profile": True,
                    "battle_spell_catalog": True,
                    "battle_troop_ability_catalog": True,
                    "battle_status": True,
                    "battle_action_set": True,
                    "battle_spell_target_options": True,
                    "battle_resolve_spell_choice": False,
                    "battle_legal_actions": True,
                    "battle_step": True,
                    "battle_state_restore": True,
                    "battle_state_release": True,
                    "deterministic_replay": True,
                    "engine_state_access": "bridge_internal_only",
                    "engine_state_policy_exposed": False,
                    "engine_state_schema": ENGINE_STATE_HANDLE_SCHEMA,
                    "engine_state_hash_schema": ENGINE_STATE_HASH_SCHEMA,
                    "engine_state_status": "verified_fake_only",
                    "battle_sim_snapshot": True,
                    "battle_sim_restore_state": True,
                    "battle_sim_clone_state": True,
                    "battle_sim_fork": True,
                    "battle_sim_fork_status": "verified_fake_only",
                    "battle_sim_fork_schema": ENGINE_STATE_FORK_SCHEMA,
                    "battle_fixture_probe": True,
                    "battle_fixture_create": True,
                    "battle_fixture_status": "verified_fake_only",
                    "battle_fixture_probe_schema": FIXTURE_PROBE_SCHEMA,
                    "battle_fixture_execution_schema": FIXTURE_EXECUTION_SCHEMA,
                    "battle_sim_release_engine_state": True,
                    "battle_sim_engine_state_hash": True,
                    "battle_sim_engine_state_step": True,
                    "battle_sim_engine_state_step_schema": ENGINE_STATE_STEP_SCHEMA,
                    "battle_sim_metrics_schema": SIMULATION_METRICS_SCHEMA,
                    "exact_replay_transition_schema": EXACT_REPLAY_TRANSITION_SCHEMA,
                    "sanitized_transition_schema": SANITIZED_TRANSITION_SCHEMA,
                    "agent_observation_schema": AGENT_OBSERVATION_SCHEMA,
                    "agent_observation_hidden_rng": False,
                    "controller_session_schema": CONTROLLER_SESSION_SCHEMA,
                    "controller_session_policy_exposed": False,
                    "decision_binding_schema": DECISION_BINDING_SCHEMA,
                    "decision_binding_policy_exposed": False,
                    "decision_binding_required_for_policy_actions": True,
                    "decision_lease_registry_implemented": True,
                    "legal_action_set_schema": LEGAL_ACTION_SET_SCHEMA,
                    "action_set_wire_schema": ACTION_SCHEMA,
                    "action_incomplete_reason_schema": ACTION_SET_INCOMPLETE_REASON_SCHEMA,
                    "stale_reason_schema": STALE_REASON_SCHEMA,
                    "legal_action_set_authority": "soc_runtime_validators",
                    "opaque_battle_identity_schema": OPAQUE_BATTLE_IDENTITY_SCHEMA,
                    "opaque_dynamic_identity_only": True,
                    "opaque_identity_registry_implemented": True,
                    "policy_facade_engine_controller_separated": True,
                    "exact_replay_policy_exposed": False,
                    "exact_replay_rng_mode": "fixed_hidden_rng_exact_replay",
                    "stochastic_branch_sampling": False,
                    "chance_outcome_model": False,
                    "fair_stochastic_branch_schema": FAIR_STOCHASTIC_BRANCH_SCHEMA,
                    "fair_stochastic_branch_commit_request_schema": (
                        FAIR_STOCHASTIC_BRANCH_COMMIT_REQUEST_SCHEMA
                    ),
                    "fair_stochastic_branch_commit_schema": (
                        FAIR_STOCHASTIC_BRANCH_COMMIT_SCHEMA
                    ),
                    "battle_sim_fair_stochastic_branch": False,
                    "battle_sim_fair_stochastic_branch_implemented": False,
                    "battle_sim_fair_stochastic_branch_commit_implemented": False,
                    "battle_sim_fair_stochastic_branch_rollback_implemented": False,
                    "fair_stochastic_branch_status": "not_implemented_or_real_game_qualified",
                    "fair_stochastic_session_open_request_schema": FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
                    "fair_stochastic_session_open_schema": FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
                    "fair_stochastic_runtime_preflight_request_schema": FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REQUEST_SCHEMA,
                    "fair_stochastic_runtime_preflight_schema": FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA,
                    "battle_sim_fair_stochastic_runtime_preflight": False,
                    "battle_sim_fair_stochastic_runtime_preflight_implemented": True,
                    "fair_stochastic_runtime_preflight_qualification_authoritative": False,
                    "battle_sim_fair_stochastic_session_open": False,
                    "battle_sim_fair_stochastic_session_open_implemented": True,
                    "battle_sim_fair_stochastic_session_release_implemented": True,
                    "fair_stochastic_session_open_status": "unqualified_contract_plumbing_only",
                    "fair_stochastic_probe_request_schema": FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA,
                    "fair_stochastic_probe_schema": FAIR_STOCHASTIC_PROBE_SCHEMA,
                    "battle_sim_fair_stochastic_probe": True,
                    "battle_sim_fair_stochastic_probe_implemented": True,
                    "battle_sim_fair_stochastic_continuations": False,
                    "battle_sim_fair_stochastic_continuations_implemented": False,
                    "battle_sim_fair_stochastic_metrics_implemented": False,
                    "battle_sim_fair_stochastic_runtime_cache_metrics_implemented": False,
                    "fair_stochastic_qualification_frame_begin_request_schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA,
                    "fair_stochastic_qualification_frame_begin_response_schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA,
                    "fair_stochastic_qualification_frame_check_request_schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA,
                    "fair_stochastic_qualification_frame_check_response_schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA,
                    "fair_stochastic_qualification_frame_finalize_request_schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA,
                    "fair_stochastic_qualification_frame_finalize_response_schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA,
                    "fair_stochastic_qualification_frame_abort_request_schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA,
                    "fair_stochastic_qualification_frame_abort_response_schema": FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA,
                    "battle_sim_fair_stochastic_qualification_frame_begin_implemented": False,
                    "battle_sim_fair_stochastic_qualification_frame_check_implemented": False,
                    "battle_sim_fair_stochastic_qualification_frame_finalize_implemented": False,
                    "battle_sim_fair_stochastic_qualification_frame_abort_implemented": False,
                    "battle_sim_fair_stochastic_qualification_run": False,
                    "battle_sim_fair_stochastic_qualification_run_implemented": False,
                    "fair_stochastic_probe_qualified": False,
                    "competitive_search_ready": False,
                    "competitive_search_status": "stochastic_rng_continuations_not_implemented_or_qualified",
                    "rng_state_restore": True,
                    "atomic_branch_step": True,
                    "branch_determinism_test": True,
                    "live_restore_renderer_safe": False,
                    "isolated_simulation": True,
                    "isolated_simulation_available": True,
                    "isolated_simulation_status": "verified_fake",
                    "battle_sim_create": True,
                    "battle_sim_destroy": True,
                    "battle_sim_step": True,
                    "battle_sim_step_profile": True,
                    "battle_sim_observation_profile": True,
                    "battle_sim_spell_catalog": True,
                    "battle_sim_troop_ability_catalog": True,
                    "battle_sim_branch_step": True,
                    "battle_sim_batch_branch_step": True,
                    "battle_sim_batch_branch_step_max": 32,
                    "battle_sim_metrics": True,
                    "simulation_qualification": True,
                    "isolated_simulation_context_freezing": True,
                    "isolated_simulation_step_settling": True,
                    "search_ready": False,
                    "qualification_fixture": True,
                    "search_readiness_requires_real_game_qualification": True,
                    "simulation_backend": "fake-isolated",
                    "observation_schema": OBSERVATION_SCHEMA,
                    "raw_observation_schema": RAW_OBSERVATION_SCHEMA,
                    "spell_catalog_schema": SPELL_CATALOG_SCHEMA,
                    "troop_ability_catalog_schema": TROOP_ABILITY_CATALOG_SCHEMA,
                    "action_schema": ACTION_SCHEMA,
                    "action_surface_complete": True,
                    "supported_action_types": ["attack", "end_turn", "cast_spell", "use_troop_ability"],
                }
            if method == "battle.reset":
                scenario = params.get("scenario", {})
                if not isinstance(scenario, Mapping):
                    raise TypeError("scenario must be a mapping")
                if scenario:
                    raise NotImplementedError(
                        "the fake bridge does not support scenario specifications"
                    )
                seed = params.get("seed")
                if seed is not None and (type(seed) is not int or seed < 0):
                    raise ValueError("seed must be a nonnegative integer or null")
                if self.simulations:
                    raise RuntimeError(
                        "cannot reset while isolated simulations are active"
                    )
                self._invalidate_battle_lease(self.battle)
                released_snapshot_count = len(self.battle.snapshots)
                live_owner = "live:" + self.battle.battle_identifier
                for snapshot_id in tuple(self.battle.snapshots):
                    if self._active_snapshot_owners.get(snapshot_id) == live_owner:
                        self._active_snapshot_owners.pop(snapshot_id, None)
                        self._sdk_snapshot_tombstones.touch(
                            snapshot_id, live_owner, "legacy_snapshot"
                        )
                obs = self.battle.reset(seed)
                return {
                    "observation": _agent_observation_from_wire(obs),
                    "info": {
                        "fake": True,
                        "released_snapshot_count": released_snapshot_count,
                    },
                }
            if method == "battle.status":
                return self.battle.status()
            if method == "battle.observe":
                if set(params) != {"controller_session"}:
                    raise ValueError("battle.observe has unsupported or missing fields")
                controller_session = params.get("controller_session")
                token = self._decision_leases.issue(
                    authority=self._battle_authority(),
                    battle=self.battle,
                    controller_session=controller_session,
                )
                return self.battle.observe(decision_token=token)
            if method == "battle.observe_raw":
                return self.battle.observe_raw()
            if method == "battle.observation_profile":
                return self.battle.observation_profile(params.get("samples", 8))
            if method == "battle.step_profile":
                return self.battle.step_profile(
                    dict(params["action"]),
                    dict(params.get("expected") or {}),
                    int(params.get("samples", 8)),
                )
            if method == "battle.spell_catalog":
                return self.battle.spell_catalog()
            if method == "battle.troop_ability_catalog":
                return self.battle.troop_ability_catalog()
            if method == "battle.action_set":
                if set(params) != {
                    "controller_session",
                    "battle_identifier",
                    "decision_token",
                }:
                    raise ValueError(
                        "battle.action_set has unsupported or missing fields"
                    )
                return self._decision_leases.bind_action_set(
                    authority=self._battle_authority(),
                    battle=self.battle,
                    controller_session=params.get("controller_session"),
                    battle_identifier=params.get("battle_identifier"),
                    decision_token=params.get("decision_token"),
                )
            if method == "battle.spell_target_options":
                required = {
                    "controller_session",
                    "battle_identifier",
                    "decision_token",
                    "team_ref",
                    "commander_ref",
                    "spell_id",
                    "selected_targets",
                }
                if set(params) != required:
                    raise ValueError(
                        "battle.spell_target_options has unsupported or missing fields"
                    )
                selected_raw = params.get("selected_targets")
                if not isinstance(selected_raw, list):
                    raise TypeError("selected_targets must be a list")
                selected = [dict(point) for point in selected_raw]
                try:
                    self._decision_leases.authorize_spell(
                        authority=self._battle_authority(),
                        battle=self.battle,
                        controller_session=params.get("controller_session"),
                        battle_identifier=params.get("battle_identifier"),
                        decision_token=params.get("decision_token"),
                        team_ref=params.get("team_ref"),
                        commander_ref=params.get("commander_ref"),
                        spell_id=params.get("spell_id"),
                    )
                except _FakeDecisionLeaseRejected:
                    return self.battle.stale_spell_target_options(
                        selected, "decision_point_stale"
                    )
                return self.battle.spell_target_options(selected)
            if method == "battle.resolve_spell_choice":
                raise KeyError(
                    "battle.resolve_spell_choice has no frozen 1.0 contract; "
                    "use lease-bound spell_target_options"
                )
            if method == "battle.legal_actions":
                raise KeyError(
                    "battle.legal_actions is unavailable; bind battle.action_set"
                )
            if method == "battle.step":
                required = {
                    "controller_session",
                    "battle_identifier",
                    "decision_token",
                    "action",
                }
                if set(params) != required:
                    raise ValueError("battle.step has unsupported or missing fields")
                raw_action = params.get("action")
                if not isinstance(raw_action, Mapping):
                    raise TypeError("action must be an object")
                action = deepcopy(dict(raw_action))
                validate_action(action)
                try:
                    return self._decision_leases.consume_or_replay(
                        authority=self._battle_authority(),
                        battle=self.battle,
                        controller_session=params.get("controller_session"),
                        battle_identifier=params.get("battle_identifier"),
                        decision_token=params.get("decision_token"),
                        action=action,
                        execute_exactly_once=lambda: self.battle.step(action),
                    )
                except _FakeDecisionLeaseRejected:
                    return self.battle.stale_transition(action)
            if method == "battle.branch_step":
                self._invalidate_battle_lease(self.battle)
                snapshot_id = self._require_legacy_snapshot(
                    self.battle, params.get("snapshot_id")
                )
                return self.battle.branch_step(
                    snapshot_id,
                    dict(params["action"]),
                    dict(params.get("expected") or {}),
                    bool(params.get("include_debug_state", False)),
                )
            if method == "battle.save_state":
                if set(params) != {"include_payload", "requested_snapshot_id"}:
                    raise ValueError("battle.save_state has unsupported fields")
                if not isinstance(params.get("include_payload"), bool):
                    raise TypeError("include_payload must be a boolean")
                snapshot_id = self._reserve_snapshot_id(
                    params.get("requested_snapshot_id")
                )
                snapshot_id, state_hash = self.battle.save(snapshot_id)
                self._active_snapshot_owners[snapshot_id] = self._snapshot_owner()
                return {
                    "snapshot_id": snapshot_id,
                    "state_hash": state_hash,
                    "battle_identifier": self.battle.battle_identifier,
                    "payload": (
                        deepcopy(self.battle.snapshots[snapshot_id])
                        if params["include_payload"]
                        else None
                    ),
                }
            if method == "battle.load_state":
                self._invalidate_battle_lease(self.battle)
                return self.battle.load(
                    self._require_legacy_snapshot(
                        self.battle, params.get("snapshot_id")
                    )
                )
            if method == "battle.release_state":
                snapshot_id = self._require_exact_sdk_identifier(
                    params.get("snapshot_id"),
                    _SDK_SNAPSHOT_ID_PREFIX,
                    "snapshot_id",
                )
                expected_owner = self._snapshot_owner()
                released = False
                if self._active_snapshot_owners.get(snapshot_id) == expected_owner:
                    released = self.battle.snapshots.pop(snapshot_id, None) is not None
                    if released:
                        self._active_snapshot_owners.pop(snapshot_id, None)
                        self._sdk_snapshot_tombstones.touch(
                            snapshot_id, expected_owner, "legacy_snapshot"
                        )
                result = {"snapshot_id": snapshot_id, "released": released}
                if not released:
                    result["reason"] = (
                        "already_absent"
                        if self._sdk_snapshot_tombstones.acknowledge_absent(
                            snapshot_id, expected_owner, "legacy_snapshot"
                        )
                        else "not_found"
                    )
                return result
            raise KeyError(f"unknown method: {method}")


class Handler(socketserver.StreamRequestHandler):
    state: FakeBridgeState

    def handle(self) -> None:
        for raw in self.rfile:
            request: dict[str, Any] | None = None
            try:
                request = json.loads(raw)
                if request.get("protocol") != PROTOCOL_VERSION:
                    raise ValueError("protocol mismatch")
                result = self.state.call(request["method"], request.get("params") or {})
                response = {
                    "protocol": PROTOCOL_VERSION,
                    "id": request.get("id"),
                    "ok": True,
                    "result": result,
                }
            except Exception as exc:  # fake server should return errors over the wire
                response = {
                    "protocol": PROTOCOL_VERSION,
                    "id": request.get("id") if request else None,
                    "ok": False,
                    "error": {"code": type(exc).__name__, "message": str(exc)},
                }
            self.wfile.write((json.dumps(response, separators=(",", ":")) + "\n").encode())
            self.wfile.flush()


def make_server(
    host: str = DEFAULT_HOST, port: int = DEFAULT_PORT
) -> socketserver.ThreadingTCPServer:
    state = FakeBridgeState()

    class BoundHandler(Handler):
        pass

    BoundHandler.state = state
    server = socketserver.ThreadingTCPServer((host, port), BoundHandler)
    server.daemon_threads = True
    server.allow_reuse_address = True
    return server


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    with make_server(args.host, args.port) as server:
        print(f"fake SoC bridge listening on {args.host}:{args.port}")
        server.serve_forever()


if __name__ == "__main__":
    main()
