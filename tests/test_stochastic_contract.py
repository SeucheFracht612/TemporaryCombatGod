from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from typing import Any

import pytest

import soc_rl.stochastic as stochastic_contract
from soc_rl.agents import LEGAL_ACTION_SET_SCHEMA
from soc_rl.engine_state import (
    ENGINE_STATE_HANDLE_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_SCHEMA,
    SANITIZED_TRANSITION_SCHEMA,
    EngineState,
    FairStochasticBranchResult,
)
from soc_rl.fake_bridge import FakeBattle
from soc_rl.observation import (
    AGENT_OBSERVATION_SCHEMA,
    AgentObservationError,
    policy_view,
)
from soc_rl.stochastic import (
    CONTROLLER_REPRODUCIBILITY_SEED_BYTES,
    CONTROLLER_REPRODUCIBLE,
    FAIR_CHECKPOINT_BYTE_ACCOUNTING,
    FAIR_STOCHASTIC_BRANCH_COMMIT_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_ROLLBACK_SCHEMA,
    FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX,
    FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA,
    FAIR_STOCHASTIC_PROBE_ID_PREFIX,
    FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_PROBE_SCHEMA,
    FAIR_STOCHASTIC_RNG_CONTROL_PROFILE,
    FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX,
    FAIR_STOCHASTIC_SESSION_ID_PREFIX,
    FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
    FAIR_STOCHASTIC_SESSION_RELEASE_SCHEMA,
    FAIR_STOCHASTIC_SESSION_SCHEMA,
    FAIR_STOCHASTIC_SETTLING_PROFILE,
    INDEPENDENT_CONTINUATION_SAMPLES,
    MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SIMULATION,
    MAX_FAIR_BRANCH_ACTIONS,
    MAX_FAIR_CONTINUATION_DEPTH,
    MAX_FAIR_OUTCOMES_PER_CALL,
    MAX_FAIR_SAMPLES_PER_ACTION,
    MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION,
    SEALED_COMPETITIVE,
    STOCHASTIC_CONTINUATION_LEGAL_ACTIONS_SCHEMA,
    STOCHASTIC_CONTINUATION_OBSERVATION_SCHEMA,
    STOCHASTIC_CONTINUATION_RELEASE_SCHEMA,
    STOCHASTIC_CONTINUATION_SCHEMA,
    FairStochasticProbeResult,
    FairStochasticQualificationAuthorization,
    FairStochasticRuntimePreflight,
    FairStochasticSession,
    FairStochasticSessionOpenFailure,
    OwnedFairStochasticBranch,
    StochasticCleanupError,
    StochasticContinuation,
    canonical_fair_stochastic_authorization_reference_sha256,
    canonical_fair_stochastic_runtime_identity_sha256,
    fair_stochastic_authorization_reference,
    fair_stochastic_preflight_reference,
    fair_stochastic_runtime_identity,
    load_stochastic_json_object,
    new_fair_stochastic_probe_id,
    new_fair_stochastic_session_id,
    owned_fair_stochastic_session,
    scrub_controller_seed_material,
    validate_fair_stochastic_probe,
    validate_fair_stochastic_probe_request,
    validate_fair_stochastic_session_open,
    validate_fair_stochastic_session_open_request,
)

_QUALIFICATION_DIGEST = "a" * 64
_MANIFEST_DIGEST = "b" * 64
_SESSION_ID_1 = FAIR_STOCHASTIC_SESSION_ID_PREFIX + "1" * 32
_SESSION_ID_2 = FAIR_STOCHASTIC_SESSION_ID_PREFIX + "2" * 32
_FIXTURE_BATTLE = FakeBattle()
_FIXTURE_OBSERVATION = deepcopy(dict(policy_view(_FIXTURE_BATTLE.observe())))
_FIXTURE_BATTLE.b_hp = 0
_TERMINAL_FIXTURE_OBSERVATION = deepcopy(
    dict(policy_view(_FIXTURE_BATTLE.observe()))
)
_ATTACKER_TEAM = next(
    team for team in _FIXTURE_OBSERVATION["teams"] if team["role"] == "attacker"
)
_DEFENDER_TEAM = next(
    team for team in _FIXTURE_OBSERVATION["teams"] if team["role"] == "defender"
)
_ATTACKER_TROOP = next(
    troop
    for troop in _FIXTURE_OBSERVATION["troops"]
    if troop["team_ref"] == _ATTACKER_TEAM["team_ref"]
)


def _observation() -> dict[str, Any]:
    return deepcopy(_FIXTURE_OBSERVATION)


def _action() -> dict[str, Any]:
    return {
        "type": "wait",
        "troop_ref": _ATTACKER_TROOP["troop_ref"],
        "team_ref": _ATTACKER_TEAM["team_ref"],
    }


def _transition_wire(*, terminal: bool = False) -> dict[str, Any]:
    observation = deepcopy(
        _TERMINAL_FIXTURE_OBSERVATION if terminal else _FIXTURE_OBSERVATION
    )
    return {
        "schema": SANITIZED_TRANSITION_SCHEMA,
        "observation": observation,
        "reward": 0.0,
        "reward_perspective_team_ref": _ATTACKER_TEAM["team_ref"],
        "reward_perspective_role": "attacker",
        "terminated": terminal,
        "truncated": False,
        "accepted": True,
        "stale_action": False,
        "stale_reason": None,
    }


def _limits() -> dict[str, object]:
    return dict(stochastic_contract._SESSION_LIMITS)


def _runtime_wire(*, real_game: bool = True) -> dict[str, Any]:
    return {
        "schema": "soc-fair-stochastic-runtime/1",
        "game_version": "scripted-game/1",
        "unity_version": "scripted-unity/1",
        "runtime_platform": "scripted",
        "content_profile": "Releasable",
        "bridge_name": "ScriptedQualifiedBridge",
        "bridge_version": "1",
        "adapter": "scripted-qualified",
        "simulation_backend": "scripted-isolated",
        "game_bound": real_game,
        "qualification_fixture": not real_game,
        "real_game": real_game,
        "callsite_manifest_sha256": "d" * 64,
        "bridge_binary_sha256": "1" * 64,
        "bridge_module_mvid": "11111111-1111-1111-1111-111111111111",
        "game_files_manifest_sha256": "2" * 64,
        "mod_harmony_topology_sha256": "3" * 64,
        "native_runtime_manifest_sha256": "4" * 64,
        "content_addon_manifest_sha256": "5" * 64,
        "prf_contract_schema": FAIR_STOCHASTIC_PRF_CONTRACT_SCHEMA,
        "prf_contract_sha256": "6" * 64,
        "rng_control_profile": FAIR_STOCHASTIC_RNG_CONTROL_PROFILE,
        "rng_control_profile_sha256": "7" * 64,
        "engine_state_schema": ENGINE_STATE_HANDLE_SCHEMA,
        "engine_state_contract_sha256": "8" * 64,
        "observation_schema": AGENT_OBSERVATION_SCHEMA,
        "observation_contract_sha256": "9" * 64,
        "legal_action_schema": LEGAL_ACTION_SET_SCHEMA,
        "legal_action_contract_sha256": "a" * 64,
        "sanitized_transition_schema": SANITIZED_TRANSITION_SCHEMA,
        "sanitized_transition_contract_sha256": "b" * 64,
        "settling_profile": FAIR_STOCHASTIC_SETTLING_PROFILE,
        "settling_contract_sha256": "c" * 64,
        "runtime_topology_sha256": "e" * 64,
    }


@pytest.mark.parametrize(
    "field",
    (
        "prf_contract_schema",
        "rng_control_profile",
        "engine_state_schema",
        "observation_schema",
        "legal_action_schema",
        "sanitized_transition_schema",
        "settling_profile",
    ),
)
def test_runtime_identity_pins_every_public_contract_schema(field: str) -> None:
    wire = _runtime_wire()
    wire[field] = "hostile-compatible-alias/999"

    with pytest.raises(ValueError, match=field):
        fair_stochastic_runtime_identity(wire)


def _preflight() -> FairStochasticRuntimePreflight:
    runtime = fair_stochastic_runtime_identity(_runtime_wire())
    return FairStochasticRuntimePreflight(
        simulation_id="sim-1",
        preflight_id=FAIR_STOCHASTIC_PREFLIGHT_ID_PREFIX + "1" * 32,
        root_state_id="state-root",
        root_state_binding_sha256="c" * 64,
        runtime_binding_epoch="runtime-epoch-1",
        runtime=runtime,
        runtime_identity_sha256=(
            canonical_fair_stochastic_runtime_identity_sha256(runtime)
        ),
        production_backend_available=True,
    )


def _authorization(mode: str) -> FairStochasticQualificationAuthorization:
    return FairStochasticQualificationAuthorization(
        runtime=_preflight().runtime,
        sampling_mode=mode,  # type: ignore[arg-type]
        qualification_evidence_sha256=_QUALIFICATION_DIGEST,
    )


_SESSION_TOKEN = FAIR_STOCHASTIC_SESSION_CREATION_TOKEN_PREFIX + "2" * 64


def _session_descriptor(
    *,
    session_id: str = _SESSION_ID_1,
    lineage_id: str = "lineage-1",
    session_index: int = 0,
    mode: str = SEALED_COMPETITIVE,
) -> dict[str, Any]:
    authorization = _authorization(mode)
    preflight = _preflight()
    return {
        "schema": FAIR_STOCHASTIC_SESSION_SCHEMA,
        "simulation_id": "sim-1",
        "session_id": session_id,
        "lineage_id": lineage_id,
        "session_index": session_index,
        "sampling_mode": mode,
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "live_hidden_rng_independent": True,
        "external_authorization_bound": True,
        "authorization_reference_sha256": (
            canonical_fair_stochastic_authorization_reference_sha256(authorization)
        ),
        "runtime_identity_sha256": preflight.runtime_identity_sha256,
        "runtime_binding_epoch": preflight.runtime_binding_epoch,
        "preflight_id": preflight.preflight_id,
        "root_state_binding_sha256": preflight.root_state_binding_sha256,
        "runtime": _runtime_wire(),
        "root_state_copied": True,
        "root_key_semantics": "session_lineage",
        "opaque": True,
        "policy_visible": False,
        "limits": _limits(),
    }


def _adopt(
    owner: InMemoryOwner,
    descriptor: Mapping[str, Any],
    *,
    mode: str = SEALED_COMPETITIVE,
    seed_consumed: bool = False,
) -> FairStochasticSession:
    return owned_fair_stochastic_session(
        owner,
        descriptor,
        authorization=_authorization(mode),
        preflight=_preflight(),
        session_creation_token=_SESSION_TOKEN,
        _controller_seed_was_consumed=seed_consumed,
    )


class InMemoryOwner:
    def __init__(self) -> None:
        self.state_owner_token = object()
        self.branch_calls: list[dict[str, Any]] = []
        self.observe_calls: list[dict[str, Any]] = []
        self.legal_calls: list[dict[str, Any]] = []
        self.release_calls: list[dict[str, Any]] = []
        self.commit_calls: list[dict[str, Any]] = []
        self.rollback_calls: list[dict[str, Any]] = []
        self.session_release_calls: list[dict[str, Any]] = []
        self.created: set[str] = set()
        self.handle_sessions: dict[str, str] = {}
        self.request_handles: dict[str, tuple[str, set[str]]] = {}
        self.terminal_requests: dict[str, str] = {}
        self.released_sessions: set[str] = set()
        self.depths: dict[str, int] = {}
        self.counter = 0
        self.release_failures = 0
        self.rollback_failures = 0
        self.commit_failures = 0
        self.session_release_failures = 0
        self.branch_mutator: (
            Callable[[dict[str, Any]], dict[str, Any]] | None
        ) = None
        self.observation_mutator: (
            Callable[[dict[str, Any]], dict[str, Any]] | None
        ) = None
        self.legal_mutator: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self.terminal = False
        self.authorized_qualification_digest = _QUALIFICATION_DIGEST

    @property
    def _stochastic_simulation_id(self) -> str:
        return "sim-1"

    def root_state(self) -> EngineState:
        return EngineState(
            _owner=self,
            _owner_token=self.state_owner_token,
            _state_id="state-root",
            _state_hash="c" * 64,
        )

    def _resolve_stochastic_engine_state(self, state: EngineState) -> str:
        if state._owner is not self or state._owner_token is not self.state_owner_token:
            raise ValueError("wrong EngineState owner")
        if state.released:
            raise RuntimeError("released EngineState")
        return state._bridge_state_id

    def _authorize_fair_stochastic_session(
        self, descriptor: Mapping[str, Any]
    ) -> FairStochasticQualificationAuthorization:
        assert descriptor["simulation_id"] == self._stochastic_simulation_id
        return FairStochasticQualificationAuthorization(
            runtime=fair_stochastic_runtime_identity(descriptor["runtime"]),
            sampling_mode=descriptor["sampling_mode"],
            qualification_evidence_sha256=self.authorized_qualification_digest,
        )

    def _commit_fair_stochastic_session_release(self, session_id: str) -> None:
        assert session_id.startswith(FAIR_STOCHASTIC_SESSION_ID_PREFIX)

    def _release_engine_state(self, state: EngineState) -> bool:
        self._resolve_stochastic_engine_state(state)
        state._mark_released()
        return True

    def clone_state(self, state: EngineState) -> EngineState:
        self._resolve_stochastic_engine_state(state)
        return self.root_state()

    def restore(self, state: EngineState) -> dict[str, Any]:
        self._resolve_stochastic_engine_state(state)
        return _observation()

    def fork(self, state: EngineState, simulation_id: str | None = None) -> None:
        raise NotImplementedError

    def _fair_stochastic_branch(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], Any],
    ) -> Any:
        copied = deepcopy(dict(request))
        self.branch_calls.append(copied)
        source = copied["source"]
        parent = (
            source["continuation_id"]
            if source["kind"] == "continuation"
            else None
        )
        depth = self.depths[parent] + 1 if parent is not None else 1
        branches: list[dict[str, Any]] = []
        for action_index, action in enumerate(copied["actions"]):
            outcomes: list[dict[str, Any]] = []
            for sample_index in range(copied["samples_per_action"]):
                if self.terminal:
                    continuation = None
                else:
                    self.counter += 1
                    continuation_id = f"continuation-{self.counter}"
                    self.created.add(continuation_id)
                    self.handle_sessions[continuation_id] = copied["session_id"]
                    self.depths[continuation_id] = depth
                    continuation = {
                        "schema": STOCHASTIC_CONTINUATION_SCHEMA,
                        "simulation_id": "sim-1",
                        "session_id": copied["session_id"],
                        "lineage_id": (
                            "lineage-2"
                            if copied["session_id"] == _SESSION_ID_2
                            else "lineage-1"
                        ),
                        "continuation_id": continuation_id,
                        "parent_continuation_id": parent,
                        "depth": depth,
                        "action_index": action_index,
                        "sample_index": sample_index,
                        "opaque": True,
                        "policy_visible": False,
                    }
                outcomes.append(
                    {
                        "transition": _transition_wire(terminal=self.terminal),
                        "continuation": continuation,
                    }
                )
            branches.append({"action": deepcopy(action), "outcomes": outcomes})
        request_handles = {
            outcome["continuation"]["continuation_id"]
            for branch in branches
            for outcome in branch["outcomes"]
            if outcome["continuation"] is not None
        }
        existing_request = self.request_handles.get(copied["request_id"])
        if existing_request is not None and existing_request[0] != copied[
            "request_creation_token"
        ]:
            raise ValueError("request ownership capability mismatch")
        self.request_handles[copied["request_id"]] = (
            copied["request_creation_token"],
            request_handles,
        )
        response = {
            "schema": FAIR_STOCHASTIC_BRANCH_SCHEMA,
            "simulation_id": "sim-1",
            "session_id": copied["session_id"],
            "request_id": copied["request_id"],
            "runtime_identity_sha256": copied["runtime_identity_sha256"],
            "runtime_binding_epoch": copied["runtime_binding_epoch"],
            "sampling_mode": copied["sampling_mode"],
            "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
            "live_hidden_rng_independent": True,
            "external_authorization_bound": True,
            "authorization_reference_sha256": (
                canonical_fair_stochastic_authorization_reference_sha256(
                    _authorization(copied["sampling_mode"])
                )
            ),
            "samples_per_action": copied["samples_per_action"],
            "active_continuations_in_session": sum(
                session_id == copied["session_id"]
                for session_id in self.handle_sessions.values()
            ),
            "active_continuations_in_simulation": len(self.created),
            "branches": branches,
        }
        if self.branch_mutator is not None:
            response = self.branch_mutator(response)
        return parse_response(response)

    def _commit_fair_stochastic_branch(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], Any],
    ) -> Any:
        copied = deepcopy(dict(request))
        self.commit_calls.append(copied)
        existing = self.request_handles.get(copied["request_id"])
        already_absent = existing is None
        if existing is not None:
            if existing[0] != copied["request_creation_token"]:
                raise ValueError("request ownership capability mismatch")
            if existing[1]:
                raise ValueError("request still owns continuations")
            self.request_handles.pop(copied["request_id"])
            self.terminal_requests[copied["request_id"]] = existing[0]
        else:
            terminal_token = self.terminal_requests.get(copied["request_id"])
            if terminal_token != copied["request_creation_token"]:
                raise ValueError("request is unavailable for commit")
        response = {
            "schema": FAIR_STOCHASTIC_BRANCH_COMMIT_SCHEMA,
            "simulation_id": copied["simulation_id"],
            "session_id": copied["session_id"],
            "request_id": copied["request_id"],
            "runtime_identity_sha256": copied["runtime_identity_sha256"],
            "runtime_binding_epoch": copied["runtime_binding_epoch"],
            "committed": True,
            "already_absent": already_absent,
        }
        if self.commit_failures:
            self.commit_failures -= 1
            # Model a lost acknowledgement after the terminal mutation.
            raise RuntimeError("injected terminal commit acknowledgement loss")
        return parse_response(response)

    def _rollback_fair_stochastic_branch(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], Any],
    ) -> Any:
        copied = deepcopy(dict(request))
        self.rollback_calls.append(copied)
        if self.rollback_failures:
            self.rollback_failures -= 1
            raise RuntimeError("injected request rollback failure")
        existing = self.request_handles.get(copied["request_id"])
        already_absent = existing is None
        if (
            existing is None
            and copied["request_id"] in self.terminal_requests
            and self.terminal_requests[copied["request_id"]]
            != copied["request_creation_token"]
        ):
            raise ValueError("request ownership capability mismatch")
        if existing is not None and existing[0] != copied["request_creation_token"]:
            raise ValueError("request ownership capability mismatch")
        handles = (
            set()
            if existing is None
            else self.request_handles.pop(copied["request_id"])[1]
        )
        self.terminal_requests[copied["request_id"]] = copied[
            "request_creation_token"
        ]
        released = 0
        for continuation_id in handles:
            if continuation_id in self.created:
                self.created.remove(continuation_id)
                self.handle_sessions.pop(continuation_id, None)
                released += 1
        return parse_response({
            "schema": FAIR_STOCHASTIC_BRANCH_ROLLBACK_SCHEMA,
            "simulation_id": copied["simulation_id"],
            "session_id": copied["session_id"],
            "request_id": copied["request_id"],
            "runtime_identity_sha256": copied["runtime_identity_sha256"],
            "runtime_binding_epoch": copied["runtime_binding_epoch"],
            "rolled_back": True,
            "released_continuation_count": released,
            "already_absent": already_absent,
        })

    def _observe_stochastic_continuation(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], Any],
    ) -> Any:
        copied = deepcopy(dict(request))
        self.observe_calls.append(copied)
        response = {
            "schema": STOCHASTIC_CONTINUATION_OBSERVATION_SCHEMA,
            "simulation_id": copied["simulation_id"],
            "session_id": copied["session_id"],
            "continuation_id": copied["continuation_id"],
            "runtime_identity_sha256": copied["runtime_identity_sha256"],
            "runtime_binding_epoch": copied["runtime_binding_epoch"],
            "observation": _observation(),
        }
        if self.observation_mutator is not None:
            response = self.observation_mutator(response)
        return parse_response(response)

    def _legal_actions_stochastic_continuation(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], Any],
    ) -> Any:
        copied = deepcopy(dict(request))
        self.legal_calls.append(copied)
        response = {
            "schema": STOCHASTIC_CONTINUATION_LEGAL_ACTIONS_SCHEMA,
            "simulation_id": copied["simulation_id"],
            "session_id": copied["session_id"],
            "continuation_id": copied["continuation_id"],
            "runtime_identity_sha256": copied["runtime_identity_sha256"],
            "runtime_binding_epoch": copied["runtime_binding_epoch"],
            "legal_actions": {
                "schema": LEGAL_ACTION_SET_SCHEMA,
                "actions": [_action()],
                "spell_actions": [],
                "complete": True,
                "incomplete_reasons": [],
            },
        }
        if self.legal_mutator is not None:
            response = self.legal_mutator(response)
        return parse_response(response)

    def _release_stochastic_continuations(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], Any],
    ) -> Any:
        copied = deepcopy(dict(request))
        self.release_calls.append(copied)
        if self.release_failures:
            self.release_failures -= 1
            raise RuntimeError("injected continuation cleanup failure")
        released = 0
        absent = 0
        for continuation_id in copied["continuation_ids"]:
            if continuation_id in self.created:
                self.created.remove(continuation_id)
                self.handle_sessions.pop(continuation_id, None)
                for _, handles in self.request_handles.values():
                    handles.discard(continuation_id)
                released += 1
            else:
                absent += 1
        for request_id, (token, handles) in tuple(self.request_handles.items()):
            if not handles:
                self.request_handles.pop(request_id)
                self.terminal_requests[request_id] = token
        return parse_response({
            "schema": STOCHASTIC_CONTINUATION_RELEASE_SCHEMA,
            "simulation_id": copied["simulation_id"],
            "session_id": copied["session_id"],
            "request_id": copied["request_id"],
            "runtime_identity_sha256": copied["runtime_identity_sha256"],
            "runtime_binding_epoch": copied["runtime_binding_epoch"],
            "released": True,
            "released_count": released,
            "already_absent_count": absent,
        })

    def _release_fair_stochastic_session(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], Any],
    ) -> Any:
        copied = deepcopy(dict(request))
        self.session_release_calls.append(copied)
        if self.session_release_failures:
            self.session_release_failures -= 1
            raise RuntimeError("injected session cleanup failure")
        already_absent = copied["session_id"] in self.released_sessions
        self.released_sessions.add(copied["session_id"])
        owned = {
            continuation_id
            for continuation_id, session_id in self.handle_sessions.items()
            if session_id == copied["session_id"]
        }
        count = len(owned)
        self.created.difference_update(owned)
        for continuation_id in owned:
            self.handle_sessions.pop(continuation_id, None)
        for _, handles in self.request_handles.values():
            handles.difference_update(owned)
        return parse_response({
            "schema": FAIR_STOCHASTIC_SESSION_RELEASE_SCHEMA,
            "simulation_id": copied["simulation_id"],
            "session_id": copied["session_id"],
            "request_id": copied["request_id"],
            "runtime_identity_sha256": copied["runtime_identity_sha256"],
            "runtime_binding_epoch": copied["runtime_binding_epoch"],
            "released": True,
            "released_continuation_count": count,
            "already_absent": already_absent,
        })


def _session(
    owner: InMemoryOwner,
    *,
    session_id: str = _SESSION_ID_1,
    lineage_id: str = "lineage-1",
    mode: str = SEALED_COMPETITIVE,
):
    seed = (
        b"S" * CONTROLLER_REPRODUCIBILITY_SEED_BYTES
        if mode == CONTROLLER_REPRODUCIBLE
        else None
    )
    return _adopt(
        owner,
        _session_descriptor(
            session_id=session_id, lineage_id=lineage_id, mode=mode
        ),
        mode=mode,
        seed_consumed=seed is not None,
    )


def _probe_wire(*, complete: bool = True) -> dict[str, Any]:
    return {
        "schema": FAIR_STOCHASTIC_PROBE_SCHEMA,
        "simulation_id": "sim-1",
        "probe_id": "probe-1",
        "sampling_mode": CONTROLLER_REPRODUCIBLE,
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "qualification_only": True,
        "competitive_usable": False,
        "real_game_qualified": False,
        "complete": complete,
        "failure_code": None if complete else "sentinel_manifest_incomplete",
        "samples_per_action": 1,
        "branches": (
            [{"action": _action(), "outcomes": [{"transition": _transition_wire()}]}]
            if complete
            else []
        ),
        "diagnostics": {
            "source_unity_rng_unchanged": True,
            "source_instance_random_seed_ignored": True,
            "pre_deserialize_seed_scrubbing": True,
            "atomic_publication": True,
            "sentinel_manifest_complete": complete,
            "sentinel_manifest_sha256": _MANIFEST_DIGEST,
            "observed_sentinel_rejections": 0,
        },
    }


def test_v1_schemas_replace_the_old_placeholder_and_are_closed() -> None:
    assert FAIR_STOCHASTIC_BRANCH_SCHEMA == "soc-fair-stochastic-branch/1"
    assert FAIR_STOCHASTIC_SESSION_SCHEMA.endswith("/1")
    assert FAIR_STOCHASTIC_PROBE_SCHEMA.endswith("/1")

    owner = InMemoryOwner()
    descriptor = _session_descriptor()
    descriptor["schema"] = "soc-fair-stochastic-session/0.1"
    with pytest.raises(ValueError, match="unsupported schema"):
        _adopt(owner, descriptor)

    descriptor = _session_descriptor()
    descriptor["hidden_rng_seed"] = 7
    with pytest.raises(ValueError, match="unknown"):
        _adopt(owner, descriptor)

    with pytest.raises(TypeError, match="authorized descriptor"):
        FairStochasticSession(
            _owner=owner,
            _simulation_id="sim-1",
            _session_id="session-bypass",
            _lineage_id="lineage-bypass",
            _sampling_mode=SEALED_COMPETITIVE,
            _qualification_evidence_sha256=_QUALIFICATION_DIGEST,
            _session_creation_token=_SESSION_TOKEN,
            _runtime_identity_sha256=_preflight().runtime_identity_sha256,
            _runtime_binding_epoch=_preflight().runtime_binding_epoch,
            _authorization_reference_sha256=(
                canonical_fair_stochastic_authorization_reference_sha256(
                    _authorization(SEALED_COMPETITIVE)
                )
            ),
        )


def test_sampling_modes_keep_controller_seed_engine_only_and_out_of_repr() -> None:
    owner = InMemoryOwner()
    with pytest.raises(ValueError, match="forbids a controller seed"):
        _adopt(
            owner,
            _session_descriptor(),
            seed_consumed=True,
        )
    with pytest.raises(ValueError, match="consumed private-open seed"):
        _adopt(
            owner,
            _session_descriptor(mode=CONTROLLER_REPRODUCIBLE),
            mode=CONTROLLER_REPRODUCIBLE,
        )

    secret = b"never-log-this-controller-seed!"[:CONTROLLER_REPRODUCIBILITY_SEED_BYTES]
    secret = secret.ljust(CONTROLLER_REPRODUCIBILITY_SEED_BYTES, b"!")
    session = _adopt(
        owner,
        _session_descriptor(mode=CONTROLLER_REPRODUCIBLE),
        mode=CONTROLLER_REPRODUCIBLE,
        seed_consumed=True,
    )
    assert session.sampling_mode == CONTROLLER_REPRODUCIBLE
    assert session.competitive_eligible is False
    rendered = repr(session)
    assert secret.decode("ascii") not in rendered
    assert _SESSION_ID_1 not in rendered
    assert "lineage-1" not in rendered
    assert "sim-1" not in rendered
    assert not hasattr(session, "_controller_seed")
    assert not hasattr(session, "_controller_seed_material")

    branch = session.fair_branch([_action()])
    request_text = repr(owner.branch_calls[-1])
    assert secret.decode("ascii") not in request_text
    assert "seed" not in request_text.lower()
    assert branch.result.competitive_eligible is False
    branch.release()
    session.release()


def test_handle_free_result_and_separate_opaque_continuations() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    branch = session.fair_branch([_action()], samples_per_action=2)

    assert isinstance(branch, OwnedFairStochasticBranch)
    assert isinstance(branch.result, FairStochasticBranchResult)
    assert branch.result.schema == FAIR_STOCHASTIC_BRANCH_SCHEMA
    assert branch.result.sampling_mode == SEALED_COMPETITIVE
    assert branch.result.competitive_eligible is True
    assert all(
        not hasattr(outcome, "probability")
        for action_branch in branch.result.branches
        for outcome in action_branch.outcomes
    )
    result_text = repr(branch.result).lower()
    for forbidden in (
        "continuation_id",
        "session_id",
        "lineage_id",
        "state_id",
        "state_hash",
        "rng_seed",
        "unity_rng",
    ):
        assert forbidden not in result_text
    assert not hasattr(branch.result, "continuations")
    with pytest.raises(AttributeError):
        branch.result = branch.result  # type: ignore[misc]
    with pytest.raises(AttributeError):
        branch.continuations = ()  # type: ignore[misc]

    with pytest.raises(ValueError, match="unsupported fair stochastic mechanism"):
        FairStochasticBranchResult(
            mechanism="explicit_chance_outcomes",  # type: ignore[arg-type]
            branches=branch.result.branches,
            live_hidden_rng_independent=True,
            real_game_qualified=True,
        )

    continuation = branch.continuations[0][0]
    assert isinstance(continuation, StochasticContinuation)
    assert "continuation-" not in repr(continuation)
    assert "state-root" not in repr(continuation)
    for forbidden_method in (
        "snapshot",
        "restore",
        "clone",
        "fork",
        "state_hash",
        "simulate",
        "debug_info",
        "raw_rpc",
    ):
        assert not hasattr(continuation, forbidden_method)
    assert "control" not in continuation.observe()
    assert continuation.legal_actions().decisions == (_action(),)
    assert owner.branch_calls[0]["schema"] == FAIR_STOCHASTIC_BRANCH_REQUEST_SCHEMA

    assert branch.release() is True
    assert branch.release() is False
    assert continuation.released is True
    assert not owner.created
    assert not owner.request_handles
    session.release()


def test_terminal_sample_has_no_continuation() -> None:
    owner = InMemoryOwner()
    owner.terminal = True
    session = _session(owner)
    branch = session.fair_branch([_action()])
    assert branch.result.branches[0].outcomes[0].transition.terminated is True
    assert branch.continuations == ((None,),)
    assert len(owner.commit_calls) == 1
    assert owner.commit_calls[0]["schema"] == (
        stochastic_contract.FAIR_STOCHASTIC_BRANCH_COMMIT_REQUEST_SCHEMA
    )
    assert not owner.request_handles
    assert branch.release() is False
    session.release()


def test_lost_terminal_commit_ack_retries_against_tombstone() -> None:
    owner = InMemoryOwner()
    owner.terminal = True
    owner.commit_failures = 1
    session = _session(owner)

    branch = session.fair_branch([_action()])
    assert branch.released is True
    assert not owner.request_handles
    assert len(owner.commit_calls) == 2
    assert owner.commit_calls[0] == owner.commit_calls[1]
    assert not owner.rollback_calls

    session.release()


def test_persistent_terminal_commit_failure_rolls_back_without_a_ledger_leak() -> None:
    owner = InMemoryOwner()
    owner.terminal = True
    owner.commit_failures = 2
    session = _session(owner)

    with pytest.raises(RuntimeError, match="commit acknowledgement loss"):
        session.fair_branch([_action()])
    assert not owner.request_handles
    assert len(owner.rollback_calls) == 1
    session.release()


def test_lineage_wrong_owner_released_use_and_semantic_duplicates_fail_locally() -> None:
    owner = InMemoryOwner()
    first = _session(owner)
    second = _session(owner, session_id=_SESSION_ID_2, lineage_id="lineage-2")
    branch = first.fair_branch([_action()])
    continuation = branch.continuations[0][0]
    assert continuation is not None

    before = len(owner.observe_calls)
    with pytest.raises(ValueError, match="different stochastic session"):
        second.observe(continuation)
    assert len(owner.observe_calls) == before

    continuation.release()
    with pytest.raises(RuntimeError, match="released"):
        continuation.observe()

    duplicate_a = {
        "type": "use_troop_ability",
        "troop_ref": _ATTACKER_TROOP["troop_ref"],
        "team_ref": _ATTACKER_TEAM["team_ref"],
        "ability_id": 7,
        "ability": "display-a",
        "target": None,
    }
    duplicate_b = {**duplicate_a, "ability": "display-b"}
    before = len(owner.branch_calls)
    with pytest.raises(ValueError, match="duplicate semantic actions"):
        first.fair_branch([duplicate_a, duplicate_b])
    assert len(owner.branch_calls) == before
    first.release()
    second.release()


def test_unknown_probability_and_malformed_result_are_rejected_and_cleaned() -> None:
    owner = InMemoryOwner()
    session = _session(owner)

    def add_probability(response: dict[str, Any]) -> dict[str, Any]:
        response["branches"][0]["outcomes"][0]["probability"] = 0.5
        return response

    owner.branch_mutator = add_probability
    with pytest.raises(ValueError, match="unknown"):
        session.fair_branch([_action()])
    assert not owner.created
    assert len(owner.rollback_calls) == 1

    owner.branch_mutator = lambda response: {**response, "engine_state_hash": "f" * 64}
    with pytest.raises(ValueError, match="unknown"):
        session.fair_branch([_action()])
    assert not owner.created

    def remove_opaque_id(response: dict[str, Any]) -> dict[str, Any]:
        del response["branches"][0]["outcomes"][0]["continuation"][
            "continuation_id"
        ]
        return response

    owner.branch_mutator = remove_opaque_id
    with pytest.raises(ValueError, match="missing"):
        session.fair_branch([_action()])
    # Cleanup is request-scoped, so it does not depend on being able to parse a
    # continuation descriptor out of the malformed response.
    assert not owner.created

    def raise_after_publication(response: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("transport failed after server publication")

    owner.branch_mutator = raise_after_publication
    with pytest.raises(RuntimeError, match="after server publication"):
        session.fair_branch([_action()])
    assert not owner.created
    session.release()


def test_malformed_cleanup_failure_retains_retryable_session_cleanup() -> None:
    owner = InMemoryOwner()
    session = _session(owner)

    def malformed(response: dict[str, Any]) -> dict[str, Any]:
        response["unexpected"] = True
        return response

    owner.branch_mutator = malformed
    owner.rollback_failures = 1
    with pytest.raises(BaseExceptionGroup) as caught:
        session.fair_branch([_action()])
    errors = caught.value.exceptions
    assert isinstance(errors[0], ValueError)
    cleanup = errors[1]
    assert isinstance(cleanup, StochasticCleanupError)
    assert cleanup.resource is session
    assert owner.created
    cleanup.retry_cleanup()
    assert not owner.created
    session.release()


def test_late_local_publication_failure_rolls_back_without_active_handles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = InMemoryOwner()
    session = _session(owner)

    class ExplodingOwnedBranch:
        def __init__(self, **_: Any) -> None:
            raise MemoryError("injected final owned-branch construction failure")

    monkeypatch.setattr(
        stochastic_contract, "OwnedFairStochasticBranch", ExplodingOwnedBranch
    )
    with pytest.raises(MemoryError, match="final owned-branch"):
        session.fair_branch([_action()])
    assert session._active == {}
    assert not owner.created
    assert len(owner.rollback_calls) == 1
    session.release()


def test_owned_branch_cleanup_failure_is_reachable_and_retryable() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    branch = session.fair_branch([_action()])
    continuation = branch.continuations[0][0]
    owner.release_failures = 1

    with pytest.raises(StochasticCleanupError) as caught:
        branch.release()
    assert caught.value.resource is branch
    assert branch.released is False
    assert continuation is not None and continuation.released is False
    assert owner.created
    assert caught.value.retry_cleanup() is True
    assert branch.released is True
    assert not owner.created
    session.release()


def test_continuation_cleanup_failure_is_typed_and_retryable() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    branch = session.fair_branch([_action()])
    continuation = branch.continuations[0][0]
    assert continuation is not None
    owner.release_failures = 1
    with pytest.raises(StochasticCleanupError) as caught:
        continuation.release()
    assert caught.value.resource is continuation
    assert continuation.released is False
    assert caught.value.retry_cleanup() is True
    assert continuation.released is True
    session.release()


def test_context_preserves_work_and_cleanup_failures() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    branch = session.fair_branch([_action()])
    owner.release_failures = 1
    with pytest.raises(BaseExceptionGroup) as caught, branch:
        raise LookupError("primary work failure")
    assert isinstance(caught.value.exceptions[0], LookupError)
    cleanup = caught.value.exceptions[1]
    assert isinstance(cleanup, StochasticCleanupError)
    assert cleanup.resource is branch
    cleanup.retry_cleanup()
    session.release()


def test_session_cleanup_marks_released_only_after_success() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    branch = session.fair_branch([_action()])
    continuation = branch.continuations[0][0]
    owner.session_release_failures = 1

    with pytest.raises(StochasticCleanupError) as caught:
        session.release()
    assert caught.value.resource is session
    assert session.released is False
    assert continuation is not None and continuation.released is False
    assert caught.value.retry_cleanup() is True
    assert session.released is True
    assert continuation.released is True
    assert session.release() is False


def test_observation_and_legal_action_envelopes_are_closed_policy_projections() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    branch = session.fair_branch([_action()])
    continuation = branch.continuations[0][0]
    assert continuation is not None

    def add_unknown(response: dict[str, Any]) -> dict[str, Any]:
        response["state_hash"] = "d" * 64
        return response

    owner.observation_mutator = add_unknown
    with pytest.raises(ValueError, match="unknown"):
        continuation.observe()

    owner.observation_mutator = None

    def add_control(response: dict[str, Any]) -> dict[str, Any]:
        response["observation"]["control"] = {
            "state_hash": "secret",
            "battle_identifier": "secret",
        }
        return response

    owner.observation_mutator = add_control
    with pytest.raises(AgentObservationError, match="details redacted"):
        continuation.observe()

    owner.observation_mutator = None
    owner.legal_mutator = add_unknown
    with pytest.raises(ValueError, match="unknown"):
        continuation.legal_actions()
    branch.release()
    session.release()


def test_probe_is_inspectable_but_type_incapable_of_production_use() -> None:
    probe = validate_fair_stochastic_probe(_probe_wire())
    assert isinstance(probe, FairStochasticProbeResult)
    assert not isinstance(probe, FairStochasticBranchResult)
    assert probe.qualification_only is True
    assert probe.competitive_usable is False
    assert probe.real_game_qualified is False
    assert not hasattr(probe, "continuations")

    owner = InMemoryOwner()
    session = _session(owner)
    with pytest.raises(TypeError, match="FairStochasticBranchResult"):
        OwnedFairStochasticBranch(
            _session=session,
            result=probe,  # type: ignore[arg-type]
            continuations=(),
        )

    claimed = _probe_wire()
    claimed["real_game_qualified"] = True
    with pytest.raises(ValueError, match="cannot self-assert"):
        validate_fair_stochastic_probe(claimed)

    with_probability = _probe_wire()
    with_probability["branches"][0]["outcomes"][0]["probability"] = 1.0
    with pytest.raises(ValueError, match="unknown"):
        validate_fair_stochastic_probe(with_probability)

    wrong_perspective = _probe_wire()
    wrong_perspective["branches"][0]["outcomes"][0]["transition"][
        "reward_perspective_team_ref"
    ] = _DEFENDER_TEAM["team_ref"]
    with pytest.raises(ValueError, match="reward perspective"):
        validate_fair_stochastic_probe(wrong_perspective)

    incomplete = validate_fair_stochastic_probe(_probe_wire(complete=False))
    assert incomplete.complete is False
    assert incomplete.branches == ()
    assert incomplete.failure_code == "sentinel_manifest_incomplete"
    session.release()


def test_probe_schema_and_session_limits_fail_closed() -> None:
    old = _probe_wire()
    old["schema"] = "soc-fair-stochastic-probe/0.1"
    with pytest.raises(ValueError, match="unsupported schema"):
        validate_fair_stochastic_probe(old)

    owner = InMemoryOwner()
    descriptor = _session_descriptor()
    descriptor["limits"]["max_release_batch"] += 1
    with pytest.raises(ValueError, match="limits disagree"):
        _adopt(owner, descriptor)

    descriptor = _session_descriptor()
    descriptor["limits"]["max_sessions_per_simulation"] = True
    with pytest.raises(TypeError, match="must be an integer"):
        _adopt(owner, descriptor)

    descriptor = _session_descriptor(
        session_index=MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION
    )
    with pytest.raises(ValueError, match="per-simulation limit"):
        _adopt(owner, descriptor)

    wrong_authorization = FairStochasticQualificationAuthorization(
        runtime=_preflight().runtime,
        sampling_mode=SEALED_COMPETITIVE,
        qualification_evidence_sha256="c" * 64,
    )
    with pytest.raises(ValueError, match="authorization binding"):
        owned_fair_stochastic_session(
            owner,
            _session_descriptor(),
            authorization=wrong_authorization,
            preflight=_preflight(),
            session_creation_token=_SESSION_TOKEN,
        )

    session = _session(owner)

    def overflow_simulation(response: dict[str, Any]) -> dict[str, Any]:
        response["active_continuations_in_simulation"] = (
            MAX_FAIR_ACTIVE_CONTINUATIONS_PER_SIMULATION + 1
        )
        return response

    owner.branch_mutator = overflow_simulation
    with pytest.raises(ValueError, match="simulation active limit"):
        session.fair_branch([_action()])
    assert not owner.created
    session.release()


def test_json_loader_rejects_duplicate_keys_nonfinite_and_nonobjects() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        load_stochastic_json_object('{"schema":"a","schema":"b"}')
    with pytest.raises(ValueError, match="non-finite"):
        load_stochastic_json_object('{"value":NaN}')
    with pytest.raises(ValueError, match="non-finite"):
        load_stochastic_json_object('{"value":1e10000}')
    with pytest.raises(ValueError, match="lossless range"):
        load_stochastic_json_object('{"value":9007199254740992}')
    with pytest.raises(ValueError, match="integer token exceeds"):
        load_stochastic_json_object('{"value":' + ("1" * 129) + "}")
    with pytest.raises(ValueError, match="valid UTF-8"):
        load_stochastic_json_object('{"value":"\ud800"}')
    with pytest.raises(TypeError, match="must be an object"):
        load_stochastic_json_object("[]")
    assert load_stochastic_json_object('{"schema":"x"}') == {"schema": "x"}


def test_branch_limits_fail_before_transport_and_depth_is_bounded() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    before = len(owner.branch_calls)
    with pytest.raises(ValueError, match="contract limit"):
        session.fair_branch(
            [_action()] * (MAX_FAIR_BRANCH_ACTIONS + 1),
        )
    with pytest.raises(ValueError, match="contract limit"):
        session.fair_branch(
            [_action()],
            samples_per_action=MAX_FAIR_SAMPLES_PER_ACTION + 1,
        )
    with pytest.raises(ValueError, match="requested outcomes"):
        session.fair_branch(
            [
                _action(),
                {
                    "type": "end_turn",
                    "troop_ref": _ATTACKER_TROOP["troop_ref"],
                    "team_ref": _ATTACKER_TEAM["team_ref"],
                },
            ],
            samples_per_action=(MAX_FAIR_OUTCOMES_PER_CALL // 2) + 1,
        )
    assert len(owner.branch_calls) == before

    branch = session.fair_branch([_action()])
    continuation = branch.continuations[0][0]
    assert continuation is not None
    # Build a locally owned depth-limit handle to exercise the guard without a
    # deep fake rollout.  Registration is controller-internal and token-bound.
    continuation._depth = MAX_FAIR_CONTINUATION_DEPTH
    with pytest.raises(ValueError, match="depth limit"):
        continuation.fair_branch([_action()])
    branch.release()
    session.release()


def test_caller_owned_open_and_probe_ids_are_cryptographic_and_distinct() -> None:
    sessions = {new_fair_stochastic_session_id() for _ in range(16)}
    probes = {new_fair_stochastic_probe_id() for _ in range(16)}
    assert len(sessions) == 16
    assert len(probes) == 16
    assert all(
        value.startswith(FAIR_STOCHASTIC_SESSION_ID_PREFIX)
        and len(value.removeprefix(FAIR_STOCHASTIC_SESSION_ID_PREFIX)) == 32
        for value in sessions
    )
    assert all(
        value.startswith(FAIR_STOCHASTIC_PROBE_ID_PREFIX)
        and len(value.removeprefix(FAIR_STOCHASTIC_PROBE_ID_PREFIX)) == 32
        for value in probes
    )


def test_open_request_is_closed_and_seed_mode_is_exact() -> None:
    session_id = new_fair_stochastic_session_id()
    sealed = {
        "schema": FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
        "simulation_id": "sim-1",
        "session_id": session_id,
        "session_creation_token": _SESSION_TOKEN,
        "root_state_id": "state-1",
        "preflight": fair_stochastic_preflight_reference(_preflight()),
        "authorization": fair_stochastic_authorization_reference(
            _authorization(SEALED_COMPETITIVE)
        ),
        "sampling_mode": SEALED_COMPETITIVE,
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "controller_seed": None,
    }
    assert validate_fair_stochastic_session_open_request(sealed) is None

    controller = deepcopy(sealed)
    controller["sampling_mode"] = CONTROLLER_REPRODUCIBLE
    controller["authorization"] = fair_stochastic_authorization_reference(
        _authorization(CONTROLLER_REPRODUCIBLE)
    )
    controller["controller_seed"] = list(range(32))
    assert validate_fair_stochastic_session_open_request(controller) is None

    leaked = deepcopy(controller)
    leaked["root_state_hash"] = "f" * 64
    with pytest.raises(ValueError, match="unknown"):
        validate_fair_stochastic_session_open_request(leaked)

    wrong_id = deepcopy(controller)
    wrong_id["session_id"] = "predictable-session"
    with pytest.raises(ValueError, match="caller-owned cryptographic"):
        validate_fair_stochastic_session_open_request(wrong_id)

    secret_text = "".join(chr(value) for value in controller["controller_seed"])
    wrong_seed = deepcopy(controller)
    wrong_seed["controller_seed"] = controller["controller_seed"][:-1]
    with pytest.raises(ValueError) as caught:
        validate_fair_stochastic_session_open_request(wrong_seed)
    assert secret_text not in f"{caught.value!r} {caught.value}"


def test_open_response_requires_exact_echo_and_cannot_self_authorize() -> None:
    session_id = new_fair_stochastic_session_id()
    failure = validate_fair_stochastic_session_open(
        {
            "schema": FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
            "opened": False,
            "simulation_id": "sim-1",
            "session_id": session_id,
            "reason": "backend_unqualified",
            "qualification_required": True,
        },
        simulation_id="sim-1",
        session_id=session_id,
    )
    assert isinstance(failure, FairStochasticSessionOpenFailure)
    assert failure.reason == "backend_unqualified"
    assert session_id not in repr(failure)

    descriptor = _session_descriptor(session_id=session_id)
    opened = {
        "schema": FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
        "opened": True,
        "simulation_id": "sim-1",
        "session_id": session_id,
        "session": descriptor,
    }
    assert validate_fair_stochastic_session_open(
        opened, simulation_id="sim-1", session_id=session_id
    ) == descriptor

    mismatched = deepcopy(opened)
    mismatched["session_id"] = new_fair_stochastic_session_id()
    with pytest.raises(ValueError, match="caller-owned identity"):
        validate_fair_stochastic_session_open(
            mismatched, simulation_id="sim-1", session_id=session_id
        )

    self_attested = deepcopy(opened)
    self_attested["qualification_authorized"] = True
    with pytest.raises(ValueError, match="unknown"):
        validate_fair_stochastic_session_open(
            self_attested, simulation_id="sim-1", session_id=session_id
        )


def test_sample_set_is_explicit_private_prf_coordinate_not_transport_identity() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    sample_set_id = stochastic_contract.FAIR_STOCHASTIC_SAMPLE_SET_ID_PREFIX + "3" * 64

    first = session.fair_branch([_action()], sample_set_id=sample_set_id)
    second = session.fair_branch([_action()], sample_set_id=sample_set_id)
    first_request, second_request = owner.branch_calls[-2:]

    assert first_request["sample_set_id"] == second_request["sample_set_id"]
    assert first_request["request_id"] != second_request["request_id"]
    assert first_request["request_creation_token"] != second_request[
        "request_creation_token"
    ]
    assert first_request["session_creation_token"] == _SESSION_TOKEN
    assert sample_set_id not in repr(first.result)
    assert _SESSION_TOKEN not in repr(session)
    assert first_request["request_id"] not in sample_set_id

    first.release()
    second.release()
    session.release()


def test_request_capability_mismatch_cannot_rollback_foreign_publication() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    branch = session.fair_branch([_action()])
    request = owner.branch_calls[-1]
    created_before = set(owner.created)
    wrong = {
        "schema": stochastic_contract.FAIR_STOCHASTIC_BRANCH_ROLLBACK_REQUEST_SCHEMA,
        "simulation_id": request["simulation_id"],
        "session_id": request["session_id"],
        "session_creation_token": request["session_creation_token"],
        "request_id": request["request_id"],
        "request_creation_token": (
            stochastic_contract.FAIR_STOCHASTIC_REQUEST_CREATION_TOKEN_PREFIX
            + "f" * 64
        ),
        "runtime_identity_sha256": request["runtime_identity_sha256"],
        "runtime_binding_epoch": request["runtime_binding_epoch"],
    }
    stochastic_contract.validate_fair_stochastic_branch_rollback_request(wrong)
    with pytest.raises(ValueError, match="ownership capability mismatch"):
        owner._rollback_fair_stochastic_branch(wrong, lambda response: response)
    assert owner.created == created_before

    branch.release()
    session.release()


def test_preflight_and_raw_wire_cannot_self_claim_external_qualification() -> None:
    preflight = _preflight()
    response = {
        "schema": stochastic_contract.FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA,
        "simulation_id": preflight.simulation_id,
        "preflight_id": preflight.preflight_id,
        "root_state_binding_sha256": preflight.root_state_binding_sha256,
        "runtime_binding_epoch": preflight.runtime_binding_epoch,
        "runtime": _runtime_wire(),
        "runtime_identity_sha256": preflight.runtime_identity_sha256,
        "production_backend_available": True,
        "qualification_claimed": True,
        "recheck_policy": "every_session_rpc",
    }
    with pytest.raises(ValueError, match="cannot claim qualification"):
        stochastic_contract.validate_fair_stochastic_runtime_preflight(
            response,
            simulation_id=preflight.simulation_id,
            preflight_id=preflight.preflight_id,
            root_state_id=preflight.root_state_id,
        )

    owner = InMemoryOwner()
    session = _session(owner)

    def self_claim(raw: dict[str, Any]) -> dict[str, Any]:
        raw["real_game_qualified"] = True
        return raw

    owner.branch_mutator = self_claim
    with pytest.raises(ValueError, match="unknown"):
        session.fair_branch([_action()])
    assert not owner.created
    session.release()


def test_continuation_reference_schema_is_distinct_and_metrics_are_bounded() -> None:
    owner = InMemoryOwner()
    session = _session(owner)
    branch = session.fair_branch([_action()])
    continuation = branch.continuations[0][0]
    assert continuation is not None
    continuation.observe()
    request = owner.observe_calls[-1]
    assert request["schema"] == (
        stochastic_contract.STOCHASTIC_CONTINUATION_REFERENCE_REQUEST_SCHEMA
    )
    assert request["schema"] != STOCHASTIC_CONTINUATION_SCHEMA
    assert request["session_creation_token"] == _SESSION_TOKEN

    metrics = {
        "schema": stochastic_contract.FAIR_STOCHASTIC_LIFECYCLE_METRICS_SCHEMA,
        "active_sessions": 1,
        "active_continuations": 1,
        "checkpoint_byte_accounting": FAIR_CHECKPOINT_BYTE_ACCOUNTING,
        "active_checkpoint_bytes": 1024,
        "inflight_operations": 0,
        "request_ledger_entries": 1,
        "request_ledger_bytes": 2048,
        "request_tombstones": 0,
        "session_tombstones": 0,
        "continuation_tombstones": 0,
        "high_water_active_sessions": 1,
        "high_water_active_continuations": 1,
        "high_water_checkpoint_bytes": 1024,
        "high_water_inflight_operations": 1,
        "compacted_terminal_request_count": 0,
        "total_branch_requests": 1,
        "total_samples": 1,
        "ownership_mismatch_rejections": 0,
    }
    parsed = stochastic_contract.validate_fair_stochastic_lifecycle_metrics(metrics)
    assert parsed.request_ledger_entries == 1
    assert parsed.request_ledger_bytes == 2048
    overflow = deepcopy(metrics)
    overflow["request_ledger_entries"] = (
        stochastic_contract.MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION
        * stochastic_contract.MAX_FAIR_REQUEST_LEDGER_ENTRIES_PER_SESSION
        + 1
    )
    with pytest.raises(ValueError, match="request ledger"):
        stochastic_contract.validate_fair_stochastic_lifecycle_metrics(overflow)
    overflow = deepcopy(metrics)
    overflow["request_ledger_bytes"] = (
        stochastic_contract.MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION
        * stochastic_contract.MAX_FAIR_REQUEST_LEDGER_BYTES_PER_SESSION
        + 1
    )
    with pytest.raises(ValueError, match="request ledger bytes"):
        stochastic_contract.validate_fair_stochastic_lifecycle_metrics(overflow)

    branch.release()
    session.release()

def test_probe_request_is_closed_bounded_and_seed_copy_is_scrubbable() -> None:
    seed = list(range(32))
    request = {
        "schema": FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA,
        "simulation_id": "sim-1",
        "probe_id": new_fair_stochastic_probe_id(),
        "root_state_id": "state-1",
        "sampling_mode": CONTROLLER_REPRODUCIBLE,
        "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
        "controller_seed": seed,
        "samples_per_action": 1,
        "actions": [_action()],
    }
    assert validate_fair_stochastic_probe_request(request) is None

    oversized = deepcopy(request)
    oversized["samples_per_action"] = MAX_FAIR_OUTCOMES_PER_CALL
    oversized["actions"] = [
        _action(),
        {
            "type": "end_turn",
            "troop_ref": _ATTACKER_TROOP["troop_ref"],
            "team_ref": _ATTACKER_TEAM["team_ref"],
        },
    ]
    with pytest.raises(ValueError, match="outcomes exceed"):
        validate_fair_stochastic_probe_request(oversized)

    scrub_controller_seed_material(seed)
    assert seed == [0] * CONTROLLER_REPRODUCIBILITY_SEED_BYTES
    mutable = bytearray(range(32))
    scrub_controller_seed_material(mutable)
    assert mutable == bytearray(32)
