from __future__ import annotations

import hashlib
import json
import math
import secrets
import time
import uuid
import weakref
from copy import deepcopy
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Callable, Mapping, NoReturn, TypeVar, cast

from .actions import (
    validate_action,
    validate_action_set,
    validate_spell_choice,
    validate_spell_stale_reason,
    validate_spell_target_options,
    validate_step_stale_reason,
)
from .client import BridgeClient
from .capabilities import validate_capabilities
from .battle_role import BattleRole, BattleRoleBijection, validate_battle_role
from .decision_binding import (
    ControllerSession,
    DecisionToken,
    generate_controller_session,
    validate_controller_session,
    validate_decision_token,
)
from .engine_state import (
    ENGINE_STATE_FORK_SCHEMA,
    ENGINE_STATE_HANDLE_SCHEMA,
    ENGINE_STATE_HASH_SCHEMA,
    ENGINE_STATE_RELEASE_SCHEMA,
    ENGINE_STATE_RESTORE_SCHEMA,
    ENGINE_STATE_STEP_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_SCHEMA,
    FIXED_HIDDEN_RNG_EXACT_REPLAY,
    SIMULATION_METRICS_SCHEMA,
    DiagnosticTransition,
    EngineState,
    FairStochasticBranchResult,
)
from .fixtures import (
    FIXTURE_EXECUTION_SCHEMA,
    fixture_rpc_payload,
    validate_fixture_create_failure,
    validate_fixture_execution_receipt,
    validate_fixture_probe,
)
from .observation import (
    AgentObservation,
    owned_agent_observation,
    policy_view,
    validate_observation,
    validate_spell_catalog,
    validate_troop_ability_catalog,
)
from .protocol import (
    BattleActionSet,
    BattleSnapshot,
    BattleStatus,
    BatchBranchResult,
    BranchDeterminismResult,
    BranchOutcome,
    DecisionPointStaleError,
    SpellResolutionResult,
    SpellTargetOptions,
    ProtocolError,
    StaleActionError,
    StepResult,
)
from .opaque_identity import (
    CommanderRef,
    TeamRef,
    TroopRef,
    validate_commander_ref,
    validate_team_ref,
    validate_troop_ref,
)
from .stochastic import (
    CONTROLLER_REPRODUCIBILITY_SEED_BYTES,
    CONTROLLER_REPRODUCIBLE,
    FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_SESSION_RELEASE_REQUEST_SCHEMA,
    INDEPENDENT_CONTINUATION_SAMPLES,
    MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION,
    SEALED_COMPETITIVE,
    FairStochasticQualificationAuthorization,
    FairStochasticQualificationRegistry,
    FairStochasticProbeResult,
    FairStochasticRuntimePreflight,
    FairStochasticSession,
    FairStochasticSessionOpenFailure,
    StochasticCleanupError,
    StochasticSamplingMode,
    fair_stochastic_authorization_reference,
    fair_stochastic_preflight_reference,
    new_fair_stochastic_probe_id,
    new_fair_stochastic_preflight_id,
    new_fair_stochastic_session_creation_token,
    new_fair_stochastic_session_id,
    owned_fair_stochastic_session,
    scrub_controller_seed_material,
    validate_fair_stochastic_probe,
    validate_fair_stochastic_probe_request,
    validate_fair_stochastic_runtime_preflight,
    validate_fair_stochastic_runtime_preflight_request,
    validate_fair_stochastic_session_open,
    validate_fair_stochastic_session_open_request,
    validate_fair_stochastic_session_release,
    validate_fair_stochastic_session_release_request,
)

SIMULATION_CREATE_SCHEMA = "soc-isolated-sim-create/0.4.4"
SIMULATION_DESTROY_SCHEMA = "soc-isolated-sim-destroy/0.4.4"
SIMULATION_LIST_SCHEMA = "soc-isolated-sim-list/0.4.4"
SIMULATION_DRIFT_SCHEMA = "soc-sim-drift-diagnostics/0.5.3.2"
SIMULATION_BATCH_BRANCH_SCHEMA = "soc-sim-batch-branch/0.6"
MAX_SIMULATION_BATCH_BRANCHES = 32
_OPAQUE_IDENTITY_REGISTRY_BASE_BYTES = 4_096
_OPAQUE_IDENTITY_BINDING_BYTES = 2_048
_OPAQUE_IDENTITY_MAX_BINDINGS_PER_REGISTRY = 524_288
_SIMULATION_CREATION_TOKEN_PREFIX = "socrl-client-claim-"
_SIMULATION_CREATION_TOKEN_HEX_LENGTH = 64
_PrivateResponseT = TypeVar("_PrivateResponseT")


@dataclass(slots=True)
class ResetResult:
    observation: AgentObservation
    info: dict[str, Any]


class RollbackCleanupError(RuntimeError):
    """A failed operation whose exact rollback target remains caller-owned.

    The primary failure and the last cleanup failure are both retained without
    discarding the private cleanup authority. ``retry_cleanup()`` targets only the
    caller-selected resource identifier and remains available until a validated
    absent/released acknowledgement is received.
    """

    __slots__ = (
        "resource_kind",
        "resource_id",
        "primary_error",
        "cleanup_error",
        "_cleanup",
        "_resolved",
    )

    def __init__(
        self,
        *,
        resource_kind: str,
        resource_id: str,
        primary_error: BaseException,
        cleanup_error: BaseException,
        cleanup: Callable[[], Any],
    ) -> None:
        self.resource_kind = resource_kind
        self.resource_id = resource_id
        self.primary_error = primary_error
        self.cleanup_error = cleanup_error
        self._cleanup = cleanup
        self._resolved = False
        super().__init__(
            f"{resource_kind} rollback failed for caller-owned id {resource_id!r}; "
            "retry_cleanup() retains the exact cleanup authority"
        )

    @property
    def resolved(self) -> bool:
        return self._resolved

    def retry_cleanup(self) -> bool:
        if self._resolved:
            return False
        cleanup_error = _attempt_rollback_cleanup(self._cleanup)
        if cleanup_error is not None:
            self.cleanup_error = cleanup_error
            raise cleanup_error
        self._resolved = True
        return True


class _PendingFairStochasticSessionCleanup:
    """Retryable known-target cleanup for a session whose open was not adopted."""

    __slots__ = (
        "_owner",
        "_session_id",
        "_session_creation_token",
        "_runtime_identity_sha256",
        "_runtime_binding_epoch",
        "_released",
    )

    def __init__(
        self,
        owner: "IsolatedSimulationEnv",
        session_id: str,
        session_creation_token: str,
        runtime_identity_sha256: str,
        runtime_binding_epoch: str,
    ) -> None:
        self._owner = owner
        self._session_id = session_id
        self._session_creation_token = session_creation_token
        self._runtime_identity_sha256 = runtime_identity_sha256
        self._runtime_binding_epoch = runtime_binding_epoch
        self._released = False

    def release(self) -> bool:
        if self._released:
            return False
        self._owner._release_pending_fair_stochastic_session(
            self._session_id,
            self._session_creation_token,
            self._runtime_identity_sha256,
            self._runtime_binding_epoch,
        )
        self._released = True
        return True

    def __repr__(self) -> str:
        status = "released" if self._released else "active"
        return f"PendingFairStochasticSessionCleanup(status={status!r})"


class LiveBattleEnv:
    """Renderer-safe interface to an already-open Songs of Conquest battle.

    Live mode deliberately has no restore/reset methods. It is the interface used
    for human-visible matches and for attaching to the normal game client.
    """

    def __init__(
        self,
        client: BridgeClient,
        *,
        _controller_session: ControllerSession | None = None,
    ) -> None:
        self.client = client
        self._controller_session = (
            generate_controller_session()
            if _controller_session is None
            else validate_controller_session(_controller_session)
        )
        self._decision_token: DecisionToken | None = None
        self._decision_battle_identifier: str | None = None
        self._decision_observation: AgentObservation | None = None
        self._step_observation_pending_refresh: AgentObservation | None = None

    def ping(self) -> dict[str, Any]:
        return dict(self.client.call("ping"))

    def capabilities(self) -> dict[str, Any]:
        result = self.client.call("capabilities")
        validate_capabilities(result)
        return dict(result)

    def status(self) -> BattleStatus:
        return _status_from_raw(self.client.call("battle.status"))

    def observe(self) -> AgentObservation:
        """Acquire a fresh private lease and return only its nominal projection."""

        observation, _changed_from_step = self._acquire_observation()
        return observation

    def _acquire_observation(self) -> tuple[AgentObservation, bool]:
        """Acquire and cache one lease, reporting a visible post-step race privately."""

        wire = dict(
            self._private_call(
                self._battle_rpc_method("observe"),
                {
                    **self._controller_authority_params(),
                    "controller_session": self._controller_session,
                },
                sensitive_fields=frozenset({"controller_session"}),
            )
        )
        validate_observation(wire)
        observation = policy_view(wire)
        control = cast(Mapping[str, Any], wire["control"])
        battle_identifier = _required_nonempty_string(
            control, "battle_identifier", "battle.observe control"
        )
        raw_token = control["decision_token"]
        token = None if raw_token is None else validate_decision_token(raw_token)
        if bool(observation["result"]["terminal"]) != (token is None):
            raise ProtocolError(
                "battle.observe lease availability disagrees with terminal state"
            )
        pending = self._step_observation_pending_refresh
        changed_from_step = pending is not None and pending != observation
        if pending is not None and changed_from_step:
            self._validate_step_lease_refresh(pending, observation)
        self._step_observation_pending_refresh = None
        self._decision_token = token
        self._decision_battle_identifier = battle_identifier
        self._decision_observation = owned_agent_observation(observation)
        return owned_agent_observation(observation), changed_from_step

    def policy_observation(self) -> AgentObservation:
        """Return a separately owned model-facing observation."""
        return self.observe()

    def observe_raw(self) -> dict[str, Any]:
        """Return SoC's authoritative serializer payload for debugging only."""
        return dict(self.client.call("battle.observe_raw"))

    def observation_profile(self, *, samples: int = 8) -> dict[str, Any]:
        """Profile normalized observation capture inside the game process."""
        if not 1 <= int(samples) <= 32:
            raise ValueError("samples must be between 1 and 32")
        return dict(self.client.call("battle.observation_profile", {"samples": int(samples)}))

    def spell_catalog(
        self, observation: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Fetch static/current-tier spell metadata outside the per-step hot path."""
        catalog = dict(self.client.call("battle.spell_catalog"))
        validate_spell_catalog(catalog, observation=observation)
        return catalog

    def troop_ability_catalog(
        self, observation: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Fetch player-visible troop ability definitions outside the per-step hot path."""
        catalog = dict(self.client.call("battle.troop_ability_catalog"))
        validate_troop_ability_catalog(catalog, observation=observation)
        return catalog

    def action_set(self) -> BattleActionSet:
        observation = self._ensure_decision_observation()
        if observation["result"]["terminal"]:
            return _terminal_action_set()
        token, battle_identifier = self._require_active_lease()
        result = dict(
            self._private_call_with_retry(
                self._battle_rpc_method("action_set"),
                {
                    **self._controller_authority_params(),
                    "controller_session": self._controller_session,
                    "battle_identifier": battle_identifier,
                    "decision_token": token,
                },
                sensitive_fields=frozenset(
                    {"controller_session", "decision_token"}
                ),
            )
        )
        validate_action_set(result)
        actor = cast(Mapping[str, Any], result["actor"])
        action_set = BattleActionSet(
            troop_ref=_optional_troop_ref(actor["troop_ref"]),
            team_ref=_optional_team_ref(actor["team_ref"]),
            commander_ref=_optional_commander_ref(actor["commander_ref"]),
            actions=tuple(deepcopy(result["actions"])),
            spell_actions=tuple(deepcopy(result["spell_actions"])),
            complete=result["complete"],
            incomplete_reasons=tuple(result["incomplete_reasons"]),
            raw=result,
        )
        _validate_action_set_actor(observation, action_set)
        return action_set

    def legal_actions(self) -> list[dict[str, Any]]:
        """Return concrete actions only when the complete mask is proven.

        Factorized spell choices are intentionally excluded; callers that need the
        full hierarchical surface should use :meth:`action_set`.
        """
        action_set = self.action_set()
        if not action_set.complete:
            raise RuntimeError(
                "refusing to expose partial legal actions: "
                + "; ".join(action_set.incomplete_reasons)
            )
        return [deepcopy(action) for action in action_set.actions]

    def spell_target_options(
        self,
        spell_choice: dict[str, Any],
        selected_targets: list[dict[str, int]] | None = None,
    ) -> SpellTargetOptions:
        """Return the legal next target anchors for a factorized spell choice."""
        validate_spell_choice(spell_choice)
        selected_targets = list(selected_targets or [])
        token, battle_identifier = self._require_active_lease()
        payload: dict[str, Any] = {
            **self._controller_authority_params(),
            "controller_session": self._controller_session,
            "battle_identifier": battle_identifier,
            "decision_token": token,
            "team_ref": spell_choice["team_ref"],
            "commander_ref": spell_choice["commander_ref"],
            "spell_id": int(spell_choice["spell_id"]),
            "selected_targets": selected_targets,
        }
        result = dict(
            self._private_call(
                self._battle_rpc_method("spell_target_options"),
                payload,
                sensitive_fields=frozenset(
                    {"controller_session", "decision_token"}
                ),
            )
        )
        validate_spell_target_options(result)
        actor = cast(Mapping[str, Any], result["actor"])
        stale = result["stale"]
        return SpellTargetOptions(
            troop_ref=_optional_troop_ref(actor["troop_ref"]),
            team_ref=_optional_team_ref(actor["team_ref"]),
            commander_ref=_optional_commander_ref(actor["commander_ref"]),
            spell_id=result["spell_id"],
            target_count=None if stale else result["target_count"],
            target_index=None if stale else result["target_index"],
            selected_targets=tuple(deepcopy(result["selected_targets"])),
            options=tuple(deepcopy(result["options"])),
            complete=result["complete"],
            can_cast=result["can_cast"],
            options_complete=result["options_complete"],
            stale=stale,
            stale_reason=result["stale_reason"],
            raw=result,
        )

    def resolve_spell_choice(
        self,
        spell_choice: dict[str, Any],
        *,
        max_nodes: int = 4096,
        timeout: float = 1.5,
    ) -> SpellResolutionResult:
        """Resolve one factorized spell in a single bridge RPC.

        This is a regression/debug convenience path, not the RL action interface.
        Policies should still choose targets stage-by-stage through
        :meth:`spell_target_options`. Keeping the bounded completion search inside
        Unity avoids dozens of Python↔game round trips when a test needs one fully
        concrete cast action.
        """

        validate_spell_choice(spell_choice)
        if max_nodes < 1:
            raise ValueError("max_nodes must be >= 1")
        if timeout <= 0:
            raise ValueError("timeout must be > 0")
        return self.try_resolve_spell_action(
            spell_choice,
            max_nodes=max_nodes,
            timeout=timeout,
        )

    def try_resolve_spell_action(
        self,
        spell_choice: dict[str, Any],
        *,
        choose: Callable[[list[dict[str, int]]], dict[str, int]] | None = None,
        max_nodes: int = 512,
        timeout: float = 3.0,
    ) -> SpellResolutionResult:
        """Try to resolve a factorized spell without treating live races as errors.

        A state change while querying successive target masks is expected in a live
        rendered game. It is returned as ``stale_action=True`` so callers can throw
        away the old choice and refresh their action set. Contract incompleteness is
        also reported explicitly; it is never silently converted into a partial cast.
        """

        validate_spell_choice(spell_choice)
        target_count = int(spell_choice["targeting"]["target_count"])
        if max_nodes < 1:
            raise ValueError("max_nodes must be >= 1")
        if timeout <= 0:
            raise ValueError("timeout must be > 0")
        abort: SpellResolutionResult | None = None
        last_raw: dict[str, Any] = {}
        started = time.monotonic()
        nodes = 0

        def search(prefix: list[dict[str, int]]) -> list[dict[str, int]] | None:
            nonlocal abort, last_raw, nodes
            if nodes >= max_nodes or time.monotonic() - started >= timeout:
                abort = SpellResolutionResult(
                    action=None,
                    resolved=False,
                    stale_action=False,
                    stale_reason=None,
                    incomplete=False,
                    incomplete_reason=None,
                    resolution_exhausted=True,
                    resolution_nodes=nodes,
                    raw=last_raw,
                )
                return None
            nodes += 1
            result = self.spell_target_options(spell_choice, prefix)
            last_raw = dict(result.raw)
            if result.stale:
                abort = SpellResolutionResult(
                    action=None,
                    resolved=False,
                    stale_action=True,
                    stale_reason=_validated_spell_stale_reason(
                        result.raw.get("stale_reason")
                    ),
                    incomplete=False,
                    incomplete_reason=None,
                    resolution_nodes=nodes,
                    raw=last_raw,
                )
                return None
            if not result.options_complete:
                abort = SpellResolutionResult(
                    action=None,
                    resolved=False,
                    stale_action=False,
                    stale_reason=None,
                    incomplete=True,
                    incomplete_reason=str(
                        result.raw.get("incomplete_reason")
                        or "spell_target_options_incomplete"
                    ),
                    resolution_nodes=nodes,
                    raw=last_raw,
                )
                return None
            if result.complete:
                return list(prefix) if result.can_cast else None

            candidates = [dict(point) for point in result.options]
            if not candidates:
                return None
            if choose is not None:
                preferred = dict(choose(candidates))
                candidates = [preferred] + [p for p in candidates if p != preferred]

            for candidate in candidates:
                resolved = search([*prefix, candidate])
                if abort is not None:
                    return None
                if resolved is not None:
                    return resolved
            return None

        selected = search([])
        if abort is not None:
            return abort
        if selected is None or len(selected) != target_count:
            return SpellResolutionResult(
                action=None,
                resolved=False,
                stale_action=False,
                stale_reason=None,
                incomplete=False,
                incomplete_reason="no_legal_target_completion",
                resolution_nodes=nodes,
                raw=last_raw,
            )

        action = {
            "type": "cast_spell",
            "team_ref": spell_choice["team_ref"],
            "commander_ref": spell_choice["commander_ref"],
            "spell_id": int(spell_choice["spell_id"]),
            "spell": spell_choice.get("spell"),
            "targets": selected,
        }
        return SpellResolutionResult(
            action=action,
            resolved=True,
            stale_action=False,
            stale_reason=None,
            incomplete=False,
            incomplete_reason=None,
            resolution_nodes=nodes,
            raw=last_raw,
        )

    def resolve_spell_action(
        self,
        spell_choice: dict[str, Any],
        *,
        choose: Callable[[list[dict[str, int]]], dict[str, int]] | None = None,
        max_nodes: int = 512,
        timeout: float = 3.0,
    ) -> dict[str, Any]:
        """Resolve a factorized spell into a concrete action.

        This convenience wrapper preserves the pre-0.4.3 API. New live runners
        should prefer :meth:`try_resolve_spell_action`, which returns normal stale
        races as structured data instead of exceptions.
        """

        result = self.try_resolve_spell_action(
            spell_choice,
            choose=choose,
            max_nodes=max_nodes,
            timeout=timeout,
        )
        if result.resolved and result.action is not None:
            return result.action
        if result.stale_action:
            raise StaleActionError(result.stale_reason)
        if result.incomplete:
            raise RuntimeError(
                f"spell target options are incomplete: {result.incomplete_reason}"
            )
        if result.resolution_exhausted:
            raise RuntimeError(
                f"spell target resolution budget exhausted after {result.resolution_nodes} nodes"
            )
        raise RuntimeError(
            f"no legal target completion for spell {spell_choice.get('spell')!r}"
        )

    def step(
        self,
        action: dict[str, Any],
    ) -> StepResult:
        validate_action(action)
        token, battle_identifier = self._require_active_lease()
        result = self._private_call_with_retry(
            self._battle_rpc_method("step"),
            {
                **self._controller_authority_params(),
                "controller_session": self._controller_session,
                "battle_identifier": battle_identifier,
                "decision_token": token,
                "action": deepcopy(action),
            },
            sensitive_fields=frozenset(
                {"controller_session", "decision_token"}
            ),
        )
        parsed = _step_result_from_raw(result)
        self._clear_decision_lease()
        self._decision_observation = owned_agent_observation(parsed.observation)
        self._step_observation_pending_refresh = owned_agent_observation(
            parsed.observation
        )
        return parsed

    def wait_until_actionable(
        self,
        *,
        team_ref: TeamRef | None = None,
        timeout: float = 30.0,
        poll_interval: float = 0.05,
    ) -> BattleStatus:
        """Poll until a live battle has an actor we are allowed to control.

        This never blocks Unity's game thread; polling happens over small RPCs
        from Python. If team_ref is None, any current actor is accepted.
        """
        deadline = time.monotonic() + timeout
        last: BattleStatus | None = None
        while time.monotonic() < deadline:
            last = self.status()
            if last.finalized or not last.active:
                return last
            if last.current_troop_ref is not None and (
                team_ref is None or last.current_team_ref == team_ref
            ):
                return last
            time.sleep(poll_interval)
        detail = "" if last is None else f" last_status={last.raw!r}"
        raise TimeoutError(f"battle did not become actionable within {timeout:.1f}s.{detail}")

    def _ensure_decision_observation(self) -> AgentObservation:
        if self._step_observation_pending_refresh is not None:
            observation, changed_from_step = self._acquire_observation()
            if changed_from_step:
                raise DecisionPointStaleError(
                    "decision_point_stale",
                    "battle advanced before the successor decision lease was acquired",
                )
            return observation
        if self._decision_observation is None:
            observation, _changed_from_step = self._acquire_observation()
            return observation
        return owned_agent_observation(self._decision_observation)

    def _battle_rpc_method(self, operation: str) -> str:
        return f"battle.{operation}"

    def _controller_authority_params(self) -> dict[str, Any]:
        return {}

    def _validate_step_lease_refresh(
        self,
        transition_observation: AgentObservation,
        refreshed_observation: AgentObservation,
    ) -> None:
        # A rendered live battle may advance between RPCs.  The transition retains
        # its exact token-free successor; the separately cached lease belongs only
        # to this newer, visibly different decision point.
        return None

    def _require_active_lease(self) -> tuple[DecisionToken, str]:
        self._ensure_decision_observation()
        if self._decision_token is None or self._decision_battle_identifier is None:
            raise RuntimeError("no active nonterminal decision lease")
        return self._decision_token, self._decision_battle_identifier

    def _clear_decision_lease(self) -> None:
        self._decision_token = None
        self._decision_battle_identifier = None
        self._decision_observation = None
        self._step_observation_pending_refresh = None

    def _private_call(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        private_call = getattr(self.client, "call_private", None)
        if not callable(private_call):
            raise TypeError("bridge client does not provide a private RPC transport")
        return private_call(
            method,
            deepcopy(dict(params)),
            sensitive_fields=sensitive_fields,
        )

    def _private_call_with_retry(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        owned = deepcopy(dict(params))
        for _attempt in range(2):
            try:
                return self._private_call(
                    method,
                    owned,
                    sensitive_fields=sensitive_fields,
                )
            except ProtocolError:
                pass
        raise ProtocolError("private bridge call failed after retry; details redacted")


class SimulationBattleEnv(LiveBattleEnv):
    """Public save/restore/branching contract for search-capable environments.

    ``AttachedSimulationEnv`` retains the historical renderer-attached diagnostic
    implementation; ``IsolatedSimulationEnv`` is the server-only search candidate.
    Branch helpers are deliberately non-mutating: the base state is restored in
    ``finally`` and temporary snapshots are released even when an action or validator
    fails.
    """

    simulation_backend = "simulation"
    restore_renderer_safe = False

    def save_state(self, *, include_payload: bool = False) -> BattleSnapshot:
        if not isinstance(include_payload, bool):
            raise TypeError("include_payload must be a boolean")
        requested_snapshot_id = _new_client_snapshot_id()
        try:
            raw = self.client.call(
                "battle.save_state",
                {
                    "include_payload": include_payload,
                    "requested_snapshot_id": requested_snapshot_id,
                },
            )
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="attached_snapshot",
                resource_id=requested_snapshot_id,
                cleanup=lambda: self.release_state(requested_snapshot_id),
            )
        try:
            result = _require_mapping(raw, "battle.save_state result")
            snapshot = _snapshot_from_raw(result, path="battle.save_state result")
            if snapshot.snapshot_id != requested_snapshot_id:
                raise ValueError(
                    "battle.save_state result.snapshot_id does not match the "
                    "caller-owned requested_snapshot_id"
                )
            return snapshot
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="attached_snapshot",
                resource_id=requested_snapshot_id,
                cleanup=lambda: self.release_state(requested_snapshot_id),
            )

    def load_state(self, snapshot_id: str) -> AgentObservation:
        snapshot_id = _validate_handle_identifier(snapshot_id, "snapshot_id")
        self._clear_decision_lease()
        wire = _require_mapping(
            self.client.call("battle.load_state", {"snapshot_id": snapshot_id}),
            "battle.load_state result",
        )
        validate_observation(wire)
        observation = policy_view(wire)
        self._decision_observation = owned_agent_observation(observation)
        self._step_observation_pending_refresh = owned_agent_observation(observation)
        return owned_agent_observation(observation)

    def release_state(self, snapshot_id: str) -> bool:
        """Release bridge-side storage for a snapshot.

        Search code can create enormous numbers of transient snapshots. Explicit
        release is part of the contract so long training/search runs do not leak the
        serialized state strings inside the bridge process.
        """

        snapshot_id = _validate_handle_identifier(snapshot_id, "snapshot_id")
        result = self.client.call(
            "battle.release_state", {"snapshot_id": snapshot_id}
        )
        return _release_state_result_from_raw(
            result,
            expected_snapshot_id=snapshot_id,
            path="battle.release_state result",
        )

    def simulate_step(
        self,
        snapshot_id: str,
        action: dict[str, Any],
        *,
        include_debug_state: bool = False,
    ) -> StepResult:
        """Evaluate one action from a stored snapshot without changing the caller state.

        Real-game backends implement this atomically on Unity's main thread: restore
        authoritative state + RNG, execute, capture the successor, then restore the
        live state before returning. This is the primitive search code should use; it
        avoids the frame gap inherent in separate load_state()/step() RPCs.
        """

        snapshot_id = _validate_handle_identifier(snapshot_id, "snapshot_id")
        if not isinstance(include_debug_state, bool):
            raise TypeError("include_debug_state must be a boolean")
        validate_action(action)
        result = _require_mapping(
            self.client.call(
                "battle.branch_step",
                {
                    "snapshot_id": snapshot_id,
                    "action": action,
                    "include_debug_state": include_debug_state,
                },
            ),
            "battle.branch_step result",
        )
        response_snapshot_id = _required_handle_identifier(
            result, "snapshot_id", "battle.branch_step result"
        )
        if response_snapshot_id != snapshot_id:
            raise ValueError(
                "battle.branch_step result.snapshot_id does not match the "
                "requested snapshot_id"
            )
        _required_nonempty_string(
            result, "base_state_hash", "battle.branch_step result"
        )
        for field in (
            "base_restored",
            "rng_state_restored",
            "presentation_suppressed",
        ):
            _required_bool_value(
                result,
                field,
                "battle.branch_step result",
                expected=True,
            )
        if include_debug_state:
            _required_field(result, "debug_state", "battle.branch_step result")
            _required_field(result, "debug_runtime", "battle.branch_step result")
        return _step_result_from_raw(
            _required_field(result, "step", "battle.branch_step result")
        )

    def check_branch_determinism(
        self,
        action: dict[str, Any],
        *,
        repeats: int = 3,
        diagnostics: bool = True,
    ) -> BranchDeterminismResult:
        """Execute one concrete action repeatedly from one stored state.

        Each branch is one atomic bridge RPC.  The backend owns RNG restoration and
        restores the caller-visible state before returning, so no load→frame→step gap
        exists between restoring a snapshot and consuming randomness.
        """

        validate_action(action)
        if repeats < 2:
            raise ValueError("branch determinism requires repeats >= 2")

        started = time.perf_counter()
        snapshot = self.save_state(include_payload=False)
        base_hash = snapshot.state_hash
        outcomes: list[BranchOutcome] = []
        restored_hashes: list[str] = []
        debug_states: list[Any] = []
        runtime_diagnostics: list[dict[str, Any]] = []
        caught: BaseException | None = None

        try:
            for run in range(repeats):
                result = self.simulate_step(
                    snapshot.snapshot_id,
                    action,
                    include_debug_state=diagnostics,
                )
                semantic_hash = _semantic_observation_hash(result.observation)
                successor_hash = semantic_hash
                outcomes.append(
                    BranchOutcome(
                        run=run,
                        state_hash=successor_hash,
                        reward=result.reward,
                        terminated=result.terminated,
                        truncated=result.truncated,
                        accepted=result.accepted,
                        semantic_hash=semantic_hash,
                    )
                )
                if diagnostics:
                    debug_states.append(None)
                    runtime_diagnostics.append({})
                if not result.accepted:
                    reason = result.stale_reason or "action rejected"
                    raise RuntimeError(f"branch action was not accepted: {reason}")
                current_hash = self.status().state_hash
                restored_hashes.append(current_hash)
                if current_hash != base_hash:
                    raise RuntimeError(
                        "atomic branch changed caller-visible state: "
                        f"expected {base_hash}, got {current_hash}"
                    )
        except BaseException as exc:
            caught = exc
            raise
        finally:
            try:
                current_hash = self.status().state_hash
                if current_hash != base_hash:
                    # This is an emergency recovery path, not the normal branch path.
                    self.load_state(snapshot.snapshot_id)
                    current_hash = self.status().state_hash
                restored_hashes.append(current_hash)
            except BaseException:
                if caught is None:
                    raise
            finally:
                try:
                    released = self.release_state(snapshot.snapshot_id)
                    if not released:
                        raise RuntimeError(
                            "temporary branch snapshot was already missing during release: "
                            + snapshot.snapshot_id
                        )
                except BaseException:
                    if caught is None:
                        raise

        signatures = [outcome.signature() for outcome in outcomes]
        deterministic = len(outcomes) == repeats and len(set(signatures)) == 1
        semantic_hashes = [outcome.semantic_hash for outcome in outcomes]
        semantic_deterministic = (
            len(outcomes) == repeats
            and None not in semantic_hashes
            and len(set(semantic_hashes)) == 1
        )
        base_restored = bool(restored_hashes) and restored_hashes[-1] == base_hash
        pattern = _nondeterminism_pattern([outcome.state_hash for outcome in outcomes])
        state_differences: list[dict[str, Any]] = []
        if diagnostics and not deterministic and len(debug_states) >= 2 and debug_states[0] is not None:
            for run in range(1, len(debug_states)):
                if debug_states[run] is None:
                    continue
                differences = _json_state_differences(debug_states[0], debug_states[run])
                state_differences.append({
                    "baseline_run": 0,
                    "run": run,
                    "difference_count_returned": len(differences),
                    "differences": differences,
                })
        return BranchDeterminismResult(
            action=dict(action),
            base_state_hash=base_hash,
            repeats=repeats,
            outcomes=tuple(outcomes),
            restored_hashes=tuple(restored_hashes),
            deterministic=deterministic and base_restored,
            base_restored=base_restored,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
            snapshot_id=snapshot.snapshot_id,
            semantic_deterministic=semantic_deterministic and base_restored,
            nondeterminism_pattern=pattern,
            state_differences=tuple(state_differences),
            runtime_diagnostics=tuple(runtime_diagnostics),
        )


def _semantic_observation_hash(observation: Mapping[str, Any]) -> str:
    payload = owned_agent_observation(observation)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _nondeterminism_pattern(hashes: list[str]) -> str | None:
    if not hashes or len(set(hashes)) == 1:
        return None
    if len(hashes) >= 3 and len(set(hashes[1:])) == 1 and hashes[0] != hashes[1]:
        return "first_run_only"
    if len(hashes) >= 2 and all(hashes[i] == hashes[i % 2] for i in range(len(hashes))):
        return "alternating"
    if len(set(hashes)) == len(hashes):
        return "all_unique"
    return "mixed"


def _json_state_differences(left: Any, right: Any, *, max_differences: int = 64) -> list[dict[str, Any]]:
    """Return a bounded structural JSON diff suitable for branch diagnostics.

    The bridge only ships raw successor state for explicit branch diagnostics.  We
    collapse it here to paths/value summaries so normal reports remain readable and
    do not dump Lavapotion's full internal state.
    """

    differences: list[dict[str, Any]] = []

    def short(value: Any) -> Any:
        if isinstance(value, (dict, list)):
            text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            return text if len(text) <= 240 else text[:237] + "..."
        if isinstance(value, str) and len(value) > 240:
            return value[:237] + "..."
        return value

    def walk(a: Any, b: Any, path: str) -> None:
        if len(differences) >= max_differences:
            return
        if type(a) is not type(b):
            differences.append({
                "path": path,
                "kind": "type_changed",
                "left": short(a),
                "right": short(b),
            })
            return
        if isinstance(a, dict):
            keys = sorted(set(a) | set(b), key=str)
            for key in keys:
                if len(differences) >= max_differences:
                    return
                child = f"{path}.{key}"
                if key not in a:
                    differences.append({"path": child, "kind": "added", "left": None, "right": short(b[key])})
                elif key not in b:
                    differences.append({"path": child, "kind": "removed", "left": short(a[key]), "right": None})
                else:
                    walk(a[key], b[key], child)
            return
        if isinstance(a, list):
            if len(a) != len(b):
                differences.append({
                    "path": path,
                    "kind": "length_changed",
                    "left": len(a),
                    "right": len(b),
                })
                if len(differences) >= max_differences:
                    return
            for index, (av, bv) in enumerate(zip(a, b)):
                walk(av, bv, f"{path}[{index}]")
                if len(differences) >= max_differences:
                    return
            return
        if a != b:
            differences.append({
                "path": path,
                "kind": "value_changed",
                "left": short(a),
                "right": short(b),
            })

    walk(left, right, "$")
    return differences


class IsolatedSimulationEnv(SimulationBattleEnv):
    """Server-only Songs of Conquest battle container.

    The simulation is claimed from SoC's own BattleManager pool and has no matching
    client battlefield. It therefore shares game code/assets with the live process
    without sharing the rendered battle state.
    """

    simulation_backend = "claimed-server-battle-container"
    restore_renderer_safe = True

    def __init__(
        self,
        client: BridgeClient,
        simulation_id: str,
        *,
        creation_info: dict[str, Any] | None = None,
        _creation_token: str | None = None,
    ) -> None:
        super().__init__(client)
        self.simulation_id = _validate_handle_identifier(
            simulation_id, "simulation_id"
        )
        self._creation_token = (
            None
            if _creation_token is None
            else _validate_simulation_creation_token(
                _creation_token, "simulation creation token"
            )
        )
        self.creation_info = deepcopy(dict(creation_info or {}))
        self._destroyed = False
        self._engine_owner_token = object()
        self._engine_states: weakref.WeakSet[EngineState] = weakref.WeakSet()
        self._engine_state_ids: set[str] = set()
        # Authorizations exist only during descriptor adoption. Sessions remain
        # strongly owned until a validated release acknowledgement commits removal.
        self._stochastic_authorizations: dict[
            str, FairStochasticQualificationAuthorization
        ] = {}
        self._stochastic_sessions: dict[str, FairStochasticSession] = {}

    def _battle_rpc_method(self, operation: str) -> str:
        return f"battle.sim.{operation}"

    def _controller_authority_params(self) -> dict[str, Any]:
        if self._destroyed:
            raise RuntimeError("isolated simulation has already been destroyed")
        return {"simulation_id": self.simulation_id}

    def _validate_step_lease_refresh(
        self,
        transition_observation: AgentObservation,
        refreshed_observation: AgentObservation,
    ) -> None:
        raise ProtocolError(
            "isolated simulation changed between settled step and lease refresh"
        )

    @classmethod
    def probe_fixture(
        cls,
        client: BridgeClient,
        fixture: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Resolve one fixture through the installed runtime without creating state."""

        descriptor = deepcopy(dict(fixture))
        raw = _require_mapping(
            client.call("battle.fixture.probe", fixture_rpc_payload(descriptor)),
            "battle.fixture.probe result",
        )
        validate_fixture_probe(raw, descriptor)
        return deepcopy(dict(raw))

    @classmethod
    def create_fixture(
        cls,
        client: BridgeClient,
        fixture: Mapping[str, Any],
        *,
        simulation_id: str | None = None,
    ) -> "IsolatedSimulationEnv":
        """Create and own a deterministic server-only fixture battle.

        The receipt is privileged engine-controller provenance.  It is retained in
        ``creation_info`` and must not be forwarded to a policy/value callback.
        """

        descriptor = deepcopy(dict(fixture))
        payload = fixture_rpc_payload(descriptor)
        if simulation_id is None:
            simulation_id = _new_client_simulation_id()
        else:
            simulation_id = _validate_handle_identifier(
                simulation_id, "simulation_id"
            )
        creation_token = _new_simulation_creation_token()
        payload["simulation_id"] = simulation_id
        payload["creation_token"] = creation_token
        try:
            raw_result = client.call("battle.fixture.create", payload)
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="fixture_simulation",
                resource_id=simulation_id,
                cleanup=lambda: _destroy_simulation_for_rollback(
                    client, simulation_id, creation_token=creation_token
                ),
            )
        try:
            raw = _require_mapping(raw_result, "battle.fixture.create result")
            if raw.get("created") is not True:
                validate_fixture_create_failure(raw, descriptor)
                reason = str(raw["reason"])
                raise RuntimeError(f"could not create fixture: {reason}")
            validate_fixture_execution_receipt(raw, descriptor)
            response_simulation_id = _required_handle_identifier(
                raw, "simulation_id", "battle.fixture.create result"
            )
            if simulation_id is not None and response_simulation_id != simulation_id:
                raise ValueError(
                    "battle.fixture.create result.simulation_id does not match the request"
                )
            return cls(
                client,
                response_simulation_id,
                creation_info=deepcopy(dict(raw)),
                _creation_token=creation_token,
            )
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="fixture_simulation",
                resource_id=simulation_id,
                cleanup=lambda: _destroy_simulation_for_rollback(
                    client, simulation_id, creation_token=creation_token
                ),
            )

    @classmethod
    def create_from_live(
        cls,
        client: BridgeClient,
        *,
        simulation_id: str | None = None,
    ) -> "IsolatedSimulationEnv":
        payload: dict[str, Any] = {}
        if simulation_id is None:
            simulation_id = _new_client_simulation_id()
        else:
            simulation_id = _validate_handle_identifier(
                simulation_id, "simulation_id"
            )
        creation_token = _new_simulation_creation_token()
        payload["simulation_id"] = simulation_id
        payload["creation_token"] = creation_token
        try:
            raw_result = client.call("battle.sim.create", payload)
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="isolated_simulation",
                resource_id=simulation_id,
                cleanup=lambda: _destroy_simulation_for_rollback(
                    client, simulation_id, creation_token=creation_token
                ),
            )
        try:
            raw = _require_mapping(
                raw_result,
                "battle.sim.create result",
            )
            schema = _required_nonempty_string(
                raw, "schema", "battle.sim.create result"
            )
            if schema != SIMULATION_CREATE_SCHEMA:
                raise ValueError(
                    f"unsupported battle.sim.create schema: {schema!r}; "
                    f"expected {SIMULATION_CREATE_SCHEMA!r}"
                )
            created = _required_bool(
                raw, "created", "battle.sim.create result"
            )
            response_simulation_id = _required_handle_identifier(
                raw, "simulation_id", "battle.sim.create result"
            )
            if (
                simulation_id is not None
                and response_simulation_id != simulation_id
            ):
                raise ValueError(
                    "battle.sim.create result.simulation_id does not match the "
                    "requested simulation_id"
                )
            reason = _lifecycle_reason(raw, "battle.sim.create result")
            if created and reason is not None:
                raise ValueError(
                    "successful battle.sim.create result must not include reason"
                )
            if not created and reason is None:
                raise ValueError(
                    "failed battle.sim.create result requires a non-empty reason"
                )
            if not created:
                raise RuntimeError(
                    "could not create isolated simulation: " + (reason or "unknown")
                )

            simulation_battle_identifier = _required_handle_identifier(
                raw,
                "simulation_battle_identifier",
                "battle.sim.create result",
            )
            if simulation_battle_identifier != response_simulation_id:
                raise ValueError(
                    "battle.sim.create result.simulation_battle_identifier "
                    "must match simulation_id"
                )
            source_battle_identifier = _required_handle_identifier(
                raw, "source_battle_identifier", "battle.sim.create result"
            )
            if source_battle_identifier == response_simulation_id:
                raise ValueError(
                    "battle.sim.create result.source_battle_identifier must "
                    "differ from simulation_id"
                )
            _required_nonempty_string(
                raw, "source_state_hash", "battle.sim.create result"
            )
            _required_nonempty_string(
                raw, "simulation_state_hash", "battle.sim.create result"
            )
            _required_bool_value(
                raw,
                "source_unchanged",
                "battle.sim.create result",
                expected=True,
            )
            _required_bool_value(
                raw,
                "server_only",
                "battle.sim.create result",
                expected=True,
            )
            _required_bool_value(
                raw,
                "renderer_attached",
                "battle.sim.create result",
                expected=False,
            )
            for field in (
                "context_frozen",
                "parent_subcontext_detached",
                "zenject_tick_detached",
                "zenject_late_tick_detached",
            ):
                _required_bool_value(
                    raw,
                    field,
                    "battle.sim.create result",
                    expected=True,
                )
            backend = _required_nonempty_string(
                raw, "simulation_backend", "battle.sim.create result"
            )
            if backend not in {
                "claimed-server-battle-container",
                "fake-isolated",
            }:
                raise ValueError(
                    "battle.sim.create result.simulation_backend is unsupported: "
                    f"{backend!r}"
                )
            return cls(
                client,
                response_simulation_id,
                creation_info=dict(raw),
                _creation_token=creation_token,
            )
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="isolated_simulation",
                resource_id=simulation_id,
                cleanup=lambda: _destroy_simulation_for_rollback(
                    client, simulation_id, creation_token=creation_token
                ),
            )

    @staticmethod
    def list_simulations(client: BridgeClient) -> dict[str, Any]:
        return _simulation_list_from_raw(client.call("battle.sim.list"))

    @staticmethod
    def metrics(client: BridgeClient) -> dict[str, Any]:
        """Return bridge/process resource counters used by qualification tooling."""
        return _simulation_metrics_from_raw(client.call("battle.sim.metrics"))

    def _sim_call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        if self._destroyed:
            raise RuntimeError("isolated simulation has already been destroyed")
        payload = {"simulation_id": self.simulation_id}
        if params:
            payload.update(params)
        return self.client.call(f"battle.sim.{method}", payload)

    def destroy(self) -> bool:
        if self._destroyed:
            return False
        self._clear_decision_lease()
        cleanup_failures: list[BaseException] = []
        for session in tuple(self._stochastic_sessions.values()):
            try:
                session.release()
            except BaseException as exc:
                cleanup_failures.append(exc)
        if cleanup_failures:
            if len(cleanup_failures) == 1:
                raise cleanup_failures[0]
            raise BaseExceptionGroup(
                "fair stochastic sessions could not be released before destroy",
                cleanup_failures,
            )
        destroy_request: dict[str, Any] = {"simulation_id": self.simulation_id}
        if self._creation_token is not None:
            destroy_request["expected_creation_token"] = self._creation_token
        raw = _require_mapping(
            self.client.call("battle.sim.destroy", destroy_request),
            "battle.sim.destroy result",
        )
        schema = _required_nonempty_string(
            raw, "schema", "battle.sim.destroy result"
        )
        if schema != SIMULATION_DESTROY_SCHEMA:
            raise ValueError(
                f"unsupported battle.sim.destroy schema: {schema!r}; "
                f"expected {SIMULATION_DESTROY_SCHEMA!r}"
            )
        response_simulation_id = _required_handle_identifier(
            raw, "simulation_id", "battle.sim.destroy result"
        )
        if response_simulation_id != self.simulation_id:
            raise ValueError(
                "battle.sim.destroy result.simulation_id does not match the "
                "owned simulation_id"
            )
        destroyed = _required_bool(
            raw, "destroyed", "battle.sim.destroy result"
        )
        reason = _lifecycle_reason(raw, "battle.sim.destroy result")
        if destroyed and reason is not None:
            raise ValueError(
                "successful battle.sim.destroy result must not include reason"
            )
        if not destroyed and reason is None:
            raise ValueError(
                "failed battle.sim.destroy result requires a non-empty reason"
            )
        if destroyed:
            _require_exact_fields(
                raw,
                {
                    "schema",
                    "simulation_id",
                    "destroyed",
                    "released_snapshots",
                    "source_unchanged",
                    "source_json_unchanged",
                    "source_bacteria_unchanged",
                    "source_rng_unchanged",
                },
                "battle.sim.destroy result",
            )
            _required_non_bool_int(
                raw,
                "released_snapshots",
                "battle.sim.destroy result",
                minimum=0,
            )
            for field in (
                "source_unchanged",
                "source_json_unchanged",
                "source_bacteria_unchanged",
                "source_rng_unchanged",
            ):
                _required_bool_value(
                    raw,
                    field,
                    "battle.sim.destroy result",
                    expected=True,
                )
            self._invalidate_engine_states()
            self._destroyed = True
            return True
        _require_exact_fields(
            raw,
            {"schema", "simulation_id", "destroyed", "reason"},
            "battle.sim.destroy result",
        )
        if reason == "already_absent":
            # This is emitted only for an owner-bound process-lifetime tombstone.
            # It closes a lost-acknowledgement window without treating an arbitrary
            # unknown handle as proof that our resource was cleaned up.
            self._invalidate_engine_states()
            self._destroyed = True
            return True
        if reason == "not_found":
            self._invalidate_engine_states()
            self._destroyed = True
            return False
        if reason == "ownership_mismatch":
            raise RuntimeError(
                "could not destroy isolated simulation: ownership_mismatch"
            )
        raise RuntimeError(
            "could not destroy isolated simulation: " + (reason or "unknown")
        )

    def __enter__(self) -> "IsolatedSimulationEnv":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._destroyed:
            return
        if not self.destroy():
            raise RuntimeError(
                "owned isolated simulation disappeared before clean destroy proof"
            )

    def _invalidate_engine_states(self) -> None:
        for state in tuple(self._engine_states):
            state._mark_released()
        self._engine_state_ids.clear()

    def status(self) -> BattleStatus:
        return _status_from_raw(self._sim_call("status"))

    def observe(self) -> AgentObservation:
        return super().observe()

    def observe_raw(self) -> dict[str, Any]:
        return dict(self._sim_call("observe_raw"))

    def observation_profile(self, *, samples: int = 8) -> dict[str, Any]:
        """Profile observation capture on this isolated server battle."""
        if not 1 <= int(samples) <= 32:
            raise ValueError("samples must be between 1 and 32")
        return dict(self._sim_call("observation_profile", {"samples": int(samples)}))

    def step_profile(
        self,
        action: dict[str, Any],
        *,
        samples: int = 8,
    ) -> dict[str, Any]:
        """Profile the isolated simulation step path without advancing the sim.

        The bridge restores the same root snapshot before every sample and restores it
        again before returning. This is a diagnostic endpoint, not a policy API.
        """
        validate_action(action)
        if not 1 <= int(samples) <= 32:
            raise ValueError("samples must be between 1 and 32")
        return dict(
            self._sim_call(
                "step_profile",
                {"samples": int(samples), "action": action},
            )
        )

    def spell_catalog(
        self, observation: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        catalog = dict(self._sim_call("spell_catalog"))
        validate_spell_catalog(catalog, observation=observation)
        return catalog

    def troop_ability_catalog(
        self, observation: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        catalog = dict(self._sim_call("troop_ability_catalog"))
        validate_troop_ability_catalog(catalog, observation=observation)
        return catalog

    def drift_diagnostics(self) -> dict[str, Any]:
        """Return bounded-debug inputs for the most recent simulation step.

        This is a development diagnostic, not a policy-facing API. The bridge keeps
        the exact raw state at the point sim.step returned so we can distinguish
        serializer/runtime drift from a genuinely different tactical position.
        """
        return _simulation_drift_from_raw(
            self._sim_call("drift_diagnostics"),
            expected_simulation_id=self.simulation_id,
        )

    def action_set(self) -> BattleActionSet:
        return super().action_set()

    def spell_target_options(
        self,
        spell_choice: dict[str, Any],
        selected_targets: list[dict[str, int]] | None = None,
    ) -> SpellTargetOptions:
        return super().spell_target_options(spell_choice, selected_targets)

    def resolve_spell_choice(
        self,
        spell_choice: dict[str, Any],
        *,
        max_nodes: int = 4096,
        timeout: float = 1.5,
    ) -> SpellResolutionResult:
        return super().resolve_spell_choice(
            spell_choice,
            max_nodes=max_nodes,
            timeout=timeout,
        )

    def step(
        self,
        action: dict[str, Any],
    ) -> StepResult:
        return super().step(action)

    def snapshot(self) -> EngineState:
        """Capture complete bridge-owned state as an opaque, releasable handle.

        Unlike the legacy diagnostic ``save_state`` API, this operation cannot
        request a serializer payload and its result object never retains the wire
        response.  Hidden serializer, Unity RNG, and Bacteria runtime values remain
        inside the bridge.
        """

        existing_state_ids = set(self._engine_state_ids)
        requested_state_id = _new_client_engine_state_id()
        try:
            raw = self._sim_call(
                "snapshot", {"requested_state_id": requested_state_id}
            )
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="engine_state",
                resource_id=requested_state_id,
                cleanup=lambda: _release_engine_state_id_for_rollback(
                    self, requested_state_id
                ),
            )
        try:
            state = _engine_state_handle_from_raw(
                raw,
                owner=self,
                owner_token=self._engine_owner_token,
                expected_simulation_id=self.simulation_id,
                expected_operation="snapshot",
                expected_source_state_id=None,
                path="battle.sim.snapshot result",
            )
            if state._bridge_state_id in existing_state_ids:
                raise ValueError(
                    "battle.sim.snapshot reused an active EngineState handle"
                )
            if state._bridge_state_id != requested_state_id:
                raise ValueError(
                    "battle.sim.snapshot result.state_id does not match the "
                    "caller-owned requested_state_id"
                )
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="engine_state",
                resource_id=requested_state_id,
                cleanup=lambda: _release_engine_state_id_for_rollback(
                    self, requested_state_id
                ),
            )
        self._engine_states.add(state)
        self._engine_state_ids.add(state._bridge_state_id)
        return state

    def clone_state(self, state: EngineState) -> EngineState:
        """Duplicate one complete state record without restoring or ticking SoC."""

        source = self._require_owned_engine_state(state)
        existing_state_ids = set(self._engine_state_ids)
        requested_state_id = _new_client_engine_state_id()
        try:
            raw = self._sim_call(
                "clone_state",
                {
                    "state_id": source._bridge_state_id,
                    "requested_state_id": requested_state_id,
                },
            )
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="engine_state",
                resource_id=requested_state_id,
                cleanup=lambda: _release_engine_state_id_for_rollback(
                    self, requested_state_id
                ),
            )
        try:
            clone = _engine_state_handle_from_raw(
                raw,
                owner=self,
                owner_token=self._engine_owner_token,
                expected_simulation_id=self.simulation_id,
                expected_operation="clone",
                expected_source_state_id=source._bridge_state_id,
                path="battle.sim.clone_state result",
            )
            if clone._bridge_state_id == source._bridge_state_id:
                raise ValueError(
                    "battle.sim.clone_state returned the source handle instead of an independent handle"
                )
            if clone._bridge_state_id != requested_state_id:
                raise ValueError(
                    "battle.sim.clone_state result.state_id does not match the "
                    "caller-owned requested_state_id"
                )
            if clone._bridge_state_id in existing_state_ids:
                raise ValueError(
                    "battle.sim.clone_state reused an active EngineState handle"
                )
            if clone.state_hash != source.state_hash:
                raise ValueError(
                    "battle.sim.clone_state changed the complete EngineState hash"
                )
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="engine_state",
                resource_id=requested_state_id,
                cleanup=lambda: _release_engine_state_id_for_rollback(
                    self, requested_state_id
                ),
            )
        self._engine_states.add(clone)
        self._engine_state_ids.add(clone._bridge_state_id)
        return clone

    def clone(self, state: EngineState) -> EngineState:
        return self.clone_state(state)

    def fork(
        self,
        state: EngineState,
        simulation_id: str | None = None,
    ) -> "IsolatedSimulationEnv":
        """Create a separately destroyable server-only container from EngineState.

        The source handle remains owned by this environment.  The destination owns
        only its new claimed battle container; destroying either environment cannot
        release or mutate the other one's EngineState handles.
        """

        owned = self._require_owned_engine_state(state)
        payload: dict[str, Any] = {"state_id": owned._bridge_state_id}
        if simulation_id is None:
            simulation_id = _new_client_simulation_id()
        else:
            simulation_id = _validate_handle_identifier(
                simulation_id, "simulation_id"
            )
        if simulation_id == self.simulation_id:
            raise ValueError("fork simulation_id must differ from its source")
        creation_token = _new_simulation_creation_token()
        payload["fork_simulation_id"] = simulation_id
        payload["creation_token"] = creation_token
        self._clear_decision_lease()

        try:
            raw_result = self._sim_call("fork", payload)
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="forked_simulation",
                resource_id=simulation_id,
                cleanup=lambda: _destroy_simulation_for_rollback(
                    self.client,
                    simulation_id,
                    creation_token=creation_token,
                ),
            )
        path = "battle.sim.fork result"
        try:
            raw = _require_mapping(raw_result, path)
            schema = _required_nonempty_string(raw, "schema", path)
            if schema != ENGINE_STATE_FORK_SCHEMA:
                raise ValueError(
                    f"unsupported EngineState fork schema: {schema!r}; "
                    f"expected {ENGINE_STATE_FORK_SCHEMA!r}"
                )
            forked = _required_bool(raw, "forked", path)
            if forked:
                _require_exact_fields(
                    raw,
                    {
                        "schema",
                        "forked",
                        "source_simulation_id",
                        "source_state_id",
                        "source_state_hash",
                        "fork_simulation_id",
                        "fork_battle_identifier",
                        "fork_state_hash",
                        "source_state_unchanged",
                        "source_simulation_unchanged",
                        "source_live_unchanged",
                        "source_live_json_unchanged",
                        "source_live_bacteria_unchanged",
                        "source_live_rng_unchanged",
                        "serializer_equivalent_except_battle_identifier",
                        "rng_equal",
                        "bacteria_equal",
                        "server_only",
                        "renderer_attached",
                        "context_frozen",
                        "parent_subcontext_detached",
                        "zenject_tick_detached",
                        "zenject_late_tick_detached",
                        "simulation_backend",
                        "rng_semantics",
                        "runtime_qualification_required",
                    },
                    path,
                )
            else:
                _require_exact_fields(
                    raw,
                    {
                        "schema",
                        "forked",
                        "reason",
                        "source_simulation_id",
                        "source_state_id",
                        "fork_simulation_id",
                        "runtime_qualification_required",
                    },
                    path,
                )

            source_simulation_id = _required_handle_identifier(
                raw, "source_simulation_id", path
            )
            if source_simulation_id != self.simulation_id:
                raise ValueError(
                    f"{path}.source_simulation_id does not match the source owner"
                )
            source_state_id = _required_handle_identifier(
                raw, "source_state_id", path
            )
            if source_state_id != owned._bridge_state_id:
                raise ValueError(
                    f"{path}.source_state_id does not match the source EngineState"
                )
            fork_simulation_id = _required_handle_identifier(
                raw, "fork_simulation_id", path
            )
            if fork_simulation_id == self.simulation_id:
                raise ValueError(f"{path} reused the source simulation identifier")
            if simulation_id is not None and fork_simulation_id != simulation_id:
                raise ValueError(
                    f"{path}.fork_simulation_id does not match the requested simulation_id"
                )
            _required_bool_value(
                raw, "runtime_qualification_required", path, expected=True
            )

            if not forked:
                reason = _required_nonempty_string(raw, "reason", path)
                if reason != "no_spare_battlefield":
                    raise ValueError(f"{path}.reason is unsupported: {reason!r}")
                raise RuntimeError(
                    "could not fork isolated simulation: no_spare_battlefield"
                )

            source_state_hash = _required_sha256(raw, "source_state_hash", path)
            if source_state_hash != owned.state_hash:
                raise ValueError(
                    f"{path}.source_state_hash does not match the source EngineState"
                )
            fork_state_hash = _required_sha256(raw, "fork_state_hash", path)
            if fork_state_hash == source_state_hash:
                raise ValueError(
                    f"{path}.fork_state_hash did not include the new battle identifier"
                )
            fork_battle_identifier = _required_handle_identifier(
                raw, "fork_battle_identifier", path
            )
            if fork_battle_identifier != fork_simulation_id:
                raise ValueError(
                    f"{path}.fork_battle_identifier must match fork_simulation_id"
                )
            for field in (
                "source_state_unchanged",
                "source_simulation_unchanged",
                "source_live_unchanged",
                "source_live_json_unchanged",
                "source_live_bacteria_unchanged",
                "source_live_rng_unchanged",
                "serializer_equivalent_except_battle_identifier",
                "rng_equal",
                "bacteria_equal",
                "server_only",
                "context_frozen",
                "parent_subcontext_detached",
                "zenject_tick_detached",
                "zenject_late_tick_detached",
            ):
                _required_bool_value(raw, field, path, expected=True)
            _required_bool_value(
                raw, "renderer_attached", path, expected=False
            )
            rng_semantics = _required_nonempty_string(raw, "rng_semantics", path)
            if rng_semantics != FIXED_HIDDEN_RNG_EXACT_REPLAY:
                raise ValueError(f"{path}.rng_semantics is unsupported")
            backend = _required_nonempty_string(raw, "simulation_backend", path)
            if backend not in {
                "claimed-server-battle-container",
                "fake-isolated",
            }:
                raise ValueError(f"{path}.simulation_backend is unsupported")

            return IsolatedSimulationEnv(
                self.client,
                fork_simulation_id,
                creation_info=dict(raw),
                _creation_token=creation_token,
            )
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="forked_simulation",
                resource_id=simulation_id,
                cleanup=lambda: _destroy_simulation_for_rollback(
                    self.client,
                    simulation_id,
                    creation_token=creation_token,
                ),
            )

    def restore(self, state: EngineState) -> AgentObservation:
        """Restore complete state and return only the closed AgentObservation."""

        owned = self._require_owned_engine_state(state)
        self._clear_decision_lease()
        path = "battle.sim.restore_state result"
        raw = _require_mapping(
            self._sim_call(
                "restore_state", {"state_id": owned._bridge_state_id}
            ),
            path,
        )
        _require_exact_fields(
            raw,
            {
                "schema",
                "simulation_id",
                "state_id",
                "state_hash",
                "restored",
                "observation",
            },
            path,
        )
        schema = _required_nonempty_string(raw, "schema", path)
        if schema != ENGINE_STATE_RESTORE_SCHEMA:
            raise ValueError(
                f"unsupported EngineState restore schema: {schema!r}; "
                f"expected {ENGINE_STATE_RESTORE_SCHEMA!r}"
            )
        _require_matching_engine_state_envelope(
            raw,
            path=path,
            expected_simulation_id=self.simulation_id,
            expected_state_id=owned._bridge_state_id,
            expected_state_hash=owned.state_hash,
        )
        _required_bool_value(raw, "restored", path, expected=True)
        observation = owned_agent_observation(
            _require_mapping(
                _required_field(raw, "observation", path), f"{path}.observation"
            )
        )
        self._decision_observation = owned_agent_observation(observation)
        self._step_observation_pending_refresh = owned_agent_observation(observation)
        return owned_agent_observation(observation)

    def state_hash(self) -> str:
        """Return a complete engine hash, never the policy/race-control hash."""

        path = "battle.sim.engine_state_hash result"
        raw = _require_mapping(self._sim_call("engine_state_hash"), path)
        _require_exact_fields(
            raw,
            {"schema", "simulation_id", "state_hash", "policy_visible"},
            path,
        )
        schema = _required_nonempty_string(raw, "schema", path)
        if schema != ENGINE_STATE_HASH_SCHEMA:
            raise ValueError(
                f"unsupported EngineState hash schema: {schema!r}; "
                f"expected {ENGINE_STATE_HASH_SCHEMA!r}"
            )
        simulation_id = _required_handle_identifier(raw, "simulation_id", path)
        if simulation_id != self.simulation_id:
            raise ValueError(f"{path}.simulation_id does not match the owned simulation")
        _required_bool_value(raw, "policy_visible", path, expected=False)
        return _required_sha256(raw, "state_hash", path)

    def simulate(
        self,
        state: EngineState,
        *,
        qualification_registry: FairStochasticQualificationRegistry,
        sampling_mode: StochasticSamplingMode = SEALED_COMPETITIVE,
        controller_seed: bytes | bytearray | memoryview | None = None,
    ) -> FairStochasticSession:
        """Open an owned, qualified fair stochastic lineage from ``state``.

        The returned controller-only session samples independent continuations and
        exposes only policy-safe observations, masks, and sanitized transitions to
        search code.  It never routes through fixed-hidden-RNG exact replay.  The
        caller owns the session and must release it or use it as a context manager.
        """

        return self.open_fair_stochastic_session(
            state,
            qualification_registry=qualification_registry,
            sampling_mode=sampling_mode,
            controller_seed=controller_seed,
        )

    def simulate_exact(
        self,
        state: EngineState,
        action: Mapping[str, Any],
    ) -> DiagnosticTransition:
        """Run one fixed-hidden-RNG branch into an opaque diagnostic value.

        The result contains no state handle/hash, raw payload, RNG value, or bridge
        diagnostic.  Unlike fair stochastic outcomes, its observation and outcome
        fields are *not* policy contracts: inspection requires the explicit
        ``export_diagnostic()`` operation.  This prevents a fixed-hidden-RNG future
        from being accepted accidentally as ordinary model input.  Exact replay is
        not a competitive stochastic-search oracle.
        """

        owned = self._require_owned_engine_state(state)
        if not isinstance(action, Mapping):
            raise TypeError("action must be an object")
        concrete = dict(action)
        validate_action(concrete)
        path = "battle.sim.engine_state_step result"
        raw = _require_mapping(
            self._sim_call(
                "engine_state_step",
                {
                    "state_id": owned._bridge_state_id,
                    "action": concrete,
                    "include_debug_state": False,
                },
            ),
            path,
        )
        _require_exact_fields(
            raw,
            {
                "schema",
                "step",
                "simulation_id",
                "base_restored",
                "entry_state_hash",
                "branch_base_state_hash",
                "rng_state_restored",
                "rng_semantics",
                "presentation_suppressed",
                "source_live_unchanged",
                "source_live_json_unchanged",
                "source_live_bacteria_unchanged",
                "source_live_rng_unchanged",
                "debug_state",
                "debug_runtime",
            },
            path,
        )
        schema = _required_nonempty_string(raw, "schema", path)
        if schema != ENGINE_STATE_STEP_SCHEMA:
            raise ValueError(
                f"unsupported EngineState step schema: {schema!r}; "
                f"expected {ENGINE_STATE_STEP_SCHEMA!r}"
            )
        result = _isolated_branch_step_from_raw(
            raw,
            expected_simulation_id=self.simulation_id,
            include_debug_state=False,
            path=path,
        )
        submitted_team_ref = validate_team_ref(concrete["team_ref"])
        if result.reward_perspective_team_ref != submitted_team_ref:
            raise ValueError(
                "exact-replay reward perspective must match the submitted action team"
            )
        return DiagnosticTransition._from_exact_replay(
            observation=result.observation,
            reward=result.reward,
            reward_perspective_team_ref=result.reward_perspective_team_ref,
            reward_perspective_role=result.reward_perspective_role,
            terminated=result.terminated,
            truncated=result.truncated,
            accepted=result.accepted,
            stale_action=result.stale_action,
            stale_reason=result.stale_reason,
        )

    exact_replay_step = simulate_exact

    def fair_stochastic_branch(
        self,
        state: EngineState,
        actions: list[Mapping[str, Any]],
    ) -> FairStochasticBranchResult:
        """Future fair-branch contract; the current bridge fails closed.

        No seed/cursor override is accepted here.  A backend may implement this only
        with independently qualified continuation sampling whose returned
        transitions remain sanitized. Explicit chance outcomes are outside `/1`
        and require a separately versioned future contract.
        """

        self._require_owned_engine_state(state)
        if not isinstance(actions, list) or not actions:
            raise ValueError("actions must be a non-empty list")
        for index, action in enumerate(actions):
            if not isinstance(action, Mapping):
                raise TypeError(f"actions[{index}] must be an object")
            validate_action(action)
        raise NotImplementedError(
            f"{FAIR_STOCHASTIC_BRANCH_SCHEMA} is defined but unavailable: "
            "independent RNG continuations are not implemented or real-game "
            "qualified"
        )

    def open_fair_stochastic_session(
        self,
        root_state: EngineState,
        *,
        qualification_registry: FairStochasticQualificationRegistry,
        sampling_mode: StochasticSamplingMode = SEALED_COMPETITIVE,
        controller_seed: bytes | bytearray | memoryview | None = None,
    ) -> FairStochasticSession:
        """Copy one EngineState into an externally authorized stochastic session.

        A read-only exact-runtime preflight happens first.  The injected operator
        registry selects an authorization for that typed fingerprint before any
        session ID is reserved or any mutating open is attempted.  The bridge then
        only recomputes, binds and echoes that authorization reference.
        """

        owned_root = self._require_owned_engine_state(root_state)
        registry_authorize = getattr(
            qualification_registry, "authorize_fair_stochastic", None
        )
        if not callable(registry_authorize):
            raise TypeError(
                "qualification_registry must provide authorize_fair_stochastic"
            )
        mode = _validated_stochastic_sampling_mode(sampling_mode)
        seed_buffer, seed_wire = _stochastic_seed_transport_copies(
            mode, controller_seed
        )
        if not callable(getattr(self.client, "call_private", None)):
            _scrub_stochastic_seed_copies(seed_buffer, seed_wire)
            raise TypeError("bridge client does not provide a private RPC transport")
        if (
            len(self._stochastic_sessions)
            >= MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION
        ):
            _scrub_stochastic_seed_copies(seed_buffer, seed_wire)
            raise RuntimeError(
                "fair stochastic session limit reached for this simulation "
                f"({MAX_FAIR_STOCHASTIC_SESSIONS_PER_SIMULATION})"
            )

        # Read-only preflight precedes authorization and all mutating identities.
        try:
            preflight_id = new_fair_stochastic_preflight_id()
            preflight_request = {
                "schema": FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REQUEST_SCHEMA,
                "simulation_id": self.simulation_id,
                "preflight_id": preflight_id,
                "root_state_id": owned_root._bridge_state_id,
            }
            validate_fair_stochastic_runtime_preflight_request(preflight_request)
            preflight = self._private_sim_call(
                "fair_stochastic_runtime_preflight",
                preflight_request,
                sensitive_fields=frozenset({"root_state_id"}),
                parse_response=lambda response: (
                    validate_fair_stochastic_runtime_preflight(
                        response,
                        simulation_id=self.simulation_id,
                        preflight_id=preflight_id,
                        root_state_id=owned_root._bridge_state_id,
                    )
                ),
            )
            authorization = registry_authorize(
                preflight.runtime,
                sampling_mode=mode,
            )
            if not isinstance(
                authorization, FairStochasticQualificationAuthorization
            ):
                raise PermissionError(
                    "exact-runtime stochastic qualification was not authorized"
                )
            if (
                authorization.runtime != preflight.runtime
                or authorization.sampling_mode != mode
            ):
                raise PermissionError(
                    "stochastic qualification authorization does not match preflight"
                )
            if not preflight.production_backend_available:
                raise RuntimeError(
                    "exact runtime is authorized but its production stochastic "
                    "backend is unavailable"
                )

            session_id = new_fair_stochastic_session_id()
            session_creation_token = new_fair_stochastic_session_creation_token()
            pending = _PendingFairStochasticSessionCleanup(
                self,
                session_id,
                session_creation_token,
                preflight.runtime_identity_sha256,
                preflight.runtime_binding_epoch,
            )
        except BaseException:
            _scrub_stochastic_seed_copies(seed_buffer, seed_wire)
            raise
        attempted = False
        try:
            request = {
                "schema": FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
                "simulation_id": self.simulation_id,
                "session_id": session_id,
                "session_creation_token": session_creation_token,
                "root_state_id": owned_root._bridge_state_id,
                "preflight": fair_stochastic_preflight_reference(preflight),
                "authorization": fair_stochastic_authorization_reference(
                    authorization
                ),
                "sampling_mode": mode,
                "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
                "controller_seed": seed_wire,
            }
            try:
                validate_fair_stochastic_session_open_request(request)
                attempted = True
                parsed = self._private_sim_call(
                    "fair_stochastic_session_open",
                    request,
                    sensitive_fields=frozenset(
                        {
                            "controller_seed",
                            "session_creation_token",
                            "root_state_id",
                        }
                    ),
                    parse_response=lambda response: (
                        validate_fair_stochastic_session_open(
                            response,
                            simulation_id=self.simulation_id,
                            session_id=session_id,
                        )
                    ),
                )
            finally:
                # Consume the controller copies before the private transport and
                # closed response parser boundary returns to session construction,
                # registry lookup or cleanup.
                _scrub_stochastic_seed_copies(seed_buffer, seed_wire)

            if isinstance(parsed, FairStochasticSessionOpenFailure):
                raise RuntimeError(
                    "fair stochastic session open rejected: " + parsed.reason
                )
            descriptor = parsed
            descriptor_mode = _required_nonempty_string(
                descriptor,
                "sampling_mode",
                "fair stochastic session descriptor",
            )
            if descriptor_mode != mode:
                raise ValueError("opened stochastic session sampling mode mismatch")

            self._stochastic_authorizations[session_id] = authorization
            try:
                session = owned_fair_stochastic_session(
                    self,
                    descriptor,
                    authorization=authorization,
                    preflight=preflight,
                    session_creation_token=session_creation_token,
                    _controller_seed_was_consumed=(
                        mode == CONTROLLER_REPRODUCIBLE
                    ),
                )
                self._adopt_fair_stochastic_session(session_id, session)
            finally:
                # Registry decisions are construction-scoped capabilities, not
                # long-lived session state.
                self._stochastic_authorizations.pop(session_id, None)
            return session
        except BaseException as primary:
            self._stochastic_authorizations.pop(session_id, None)
            self._stochastic_sessions.pop(session_id, None)
            if attempted:
                try:
                    pending.release()
                except BaseException as cleanup_cause:
                    cleanup = StochasticCleanupError(
                        pending, cleanup_cause, pending.release
                    )
                    raise BaseExceptionGroup(
                        "stochastic session open and known-id cleanup both failed",
                        [primary, cleanup],
                    )
            raise
        finally:
            # Also covers validator, registry, adoption and cleanup exceptions.
            _scrub_stochastic_seed_copies(seed_buffer, seed_wire)

    def probe_fair_stochastic(
        self,
        root_state: EngineState,
        actions: list[Mapping[str, Any]],
        *,
        controller_seed: bytes | bytearray | memoryview,
        samples_per_action: int = 1,
    ) -> FairStochasticProbeResult:
        """Run an inspectable qualification probe that can never become production."""

        owned_root = self._require_owned_engine_state(root_state)
        seed_buffer, seed_wire = _stochastic_seed_transport_copies(
            CONTROLLER_REPRODUCIBLE, controller_seed
        )
        if not callable(getattr(self.client, "call_private", None)):
            _scrub_stochastic_seed_copies(seed_buffer, seed_wire)
            raise TypeError("bridge client does not provide a private RPC transport")
        try:
            probe_id = new_fair_stochastic_probe_id()
        except BaseException:
            _scrub_stochastic_seed_copies(seed_buffer, seed_wire)
            raise
        try:
            request = {
                "schema": FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA,
                "simulation_id": self.simulation_id,
                "probe_id": probe_id,
                "root_state_id": owned_root._bridge_state_id,
                "sampling_mode": CONTROLLER_REPRODUCIBLE,
                "mechanism": INDEPENDENT_CONTINUATION_SAMPLES,
                "controller_seed": seed_wire,
                "samples_per_action": samples_per_action,
                "actions": deepcopy(actions),
            }
            try:
                validate_fair_stochastic_probe_request(request)
                result = self._private_sim_call(
                    "fair_stochastic_probe",
                    request,
                    sensitive_fields=frozenset({"controller_seed"}),
                    parse_response=validate_fair_stochastic_probe,
                )
            finally:
                _scrub_stochastic_seed_copies(seed_buffer, seed_wire)
            if result.simulation_id != self.simulation_id:
                raise ValueError("stochastic probe simulation ownership mismatch")
            if result.probe_id != probe_id:
                raise ValueError("stochastic probe caller-owned identity mismatch")
            return result
        finally:
            _scrub_stochastic_seed_copies(seed_buffer, seed_wire)

    @property
    def _stochastic_simulation_id(self) -> str:
        return self.simulation_id

    def _authorize_fair_stochastic_session(
        self, descriptor: Mapping[str, Any]
    ) -> FairStochasticQualificationAuthorization:
        session_id = descriptor.get("session_id")
        if not isinstance(session_id, str):
            raise PermissionError("stochastic session has no authorized identity")
        authorization = self._stochastic_authorizations.get(session_id)
        if authorization is None:
            raise PermissionError("stochastic session adoption is not authorized")
        return authorization

    def _adopt_fair_stochastic_session(
        self, session_id: str, session: FairStochasticSession
    ) -> None:
        if session_id in self._stochastic_sessions:
            raise RuntimeError("stochastic session identity is already active")
        self._stochastic_sessions[session_id] = session

    def _commit_fair_stochastic_session_release(self, session_id: str) -> None:
        # Called only after FairStochasticSession has validated the server ack.
        self._stochastic_sessions.pop(session_id, None)
        self._stochastic_authorizations.pop(session_id, None)

    def _fair_stochastic_branch(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT:
        return self._private_sim_call(
            "fair_stochastic_branch",
            dict(request),
            sensitive_fields=frozenset(
                {
                    "session_creation_token",
                    "request_creation_token",
                    "sample_set_id",
                }
            ),
            parse_response=parse_response,
        )

    def _rollback_fair_stochastic_branch(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT:
        return self._private_sim_call(
            "fair_stochastic_branch_rollback",
            dict(request),
            sensitive_fields=frozenset(
                {"session_creation_token", "request_creation_token"}
            ),
            parse_response=parse_response,
        )

    def _commit_fair_stochastic_branch(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT:
        return self._private_sim_call(
            "fair_stochastic_branch_commit",
            dict(request),
            sensitive_fields=frozenset(
                {"session_creation_token", "request_creation_token"}
            ),
            parse_response=parse_response,
        )

    def _observe_stochastic_continuation(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT:
        return self._private_sim_call(
            "fair_stochastic_continuation_observe",
            dict(request),
            sensitive_fields=frozenset({"session_creation_token"}),
            parse_response=parse_response,
        )

    def _legal_actions_stochastic_continuation(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT:
        return self._private_sim_call(
            "fair_stochastic_continuation_legal_actions",
            dict(request),
            sensitive_fields=frozenset({"session_creation_token"}),
            parse_response=parse_response,
        )

    def _release_stochastic_continuations(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT:
        return self._private_sim_call(
            "fair_stochastic_continuation_release",
            dict(request),
            sensitive_fields=frozenset({"session_creation_token"}),
            parse_response=parse_response,
        )

    def _release_fair_stochastic_session(
        self,
        request: Mapping[str, Any],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT:
        return self._private_sim_call(
            "fair_stochastic_session_release",
            dict(request),
            sensitive_fields=frozenset({"session_creation_token"}),
            parse_response=parse_response,
        )

    def _release_pending_fair_stochastic_session(
        self,
        session_id: str,
        session_creation_token: str,
        runtime_identity_sha256: str,
        runtime_binding_epoch: str,
    ) -> None:
        request_id = uuid.uuid4().hex
        request = {
            "schema": FAIR_STOCHASTIC_SESSION_RELEASE_REQUEST_SCHEMA,
            "simulation_id": self.simulation_id,
            "session_id": session_id,
            "session_creation_token": session_creation_token,
            "request_id": request_id,
            "runtime_identity_sha256": runtime_identity_sha256,
            "runtime_binding_epoch": runtime_binding_epoch,
        }
        validate_fair_stochastic_session_release_request(request)
        self._release_fair_stochastic_session(
            request,
            lambda response: validate_fair_stochastic_session_release(
                response,
                simulation_id=self.simulation_id,
                session_id=session_id,
                request_id=request_id,
                runtime_identity_sha256=runtime_identity_sha256,
                runtime_binding_epoch=runtime_binding_epoch,
            ),
        )
        self._stochastic_sessions.pop(session_id, None)
        self._stochastic_authorizations.pop(session_id, None)

    def _private_sim_call(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
        parse_response: Callable[[Any], _PrivateResponseT],
    ) -> _PrivateResponseT:
        if self._destroyed:
            raise RuntimeError("isolated simulation has already been destroyed")
        private_call = getattr(self.client, "call_private", None)
        if not callable(private_call):
            raise TypeError("bridge client does not provide a private RPC transport")
        raw_response: Any = None
        parsed_response: Any = None
        try:
            raw_response = private_call(
                f"battle.sim.{method}",
                params,
                sensitive_fields=sensitive_fields,
            )
            # Closed response validation is part of this boundary. Returning the
            # untrusted mapping first would preserve it in a later parser traceback.
            parsed_response = parse_response(raw_response)
        except BaseException:
            # Exit the handler before replacing the exception so hostile successful
            # output and parser locals are absent from the replacement exception.
            pass
        else:
            return cast(_PrivateResponseT, parsed_response)
        finally:
            # Break the frame -> hostile raw response reference before the generic
            # replacement traceback is constructed.
            raw_response = None
            parsed_response = None
        raise RuntimeError("private stochastic bridge call failed; details redacted")

    def _require_owned_engine_state(self, state: EngineState) -> EngineState:
        if not isinstance(state, EngineState):
            raise TypeError("state must be an EngineState")
        if state._owner is not self or state._owner_token is not self._engine_owner_token:
            raise ValueError("EngineState belongs to a different isolated simulation")
        if state.released:
            raise RuntimeError("EngineState has already been released")
        if self._destroyed:
            raise RuntimeError("isolated simulation has already been destroyed")
        return state

    def _release_engine_state(self, state: EngineState) -> bool:
        owned = self._require_owned_engine_state(state)
        path = "battle.sim.release_engine_state result"
        raw = _require_mapping(
            self._sim_call(
                "release_engine_state", {"state_id": owned._bridge_state_id}
            ),
            path,
        )
        schema = _required_nonempty_string(raw, "schema", path)
        if schema != ENGINE_STATE_RELEASE_SCHEMA:
            raise ValueError(
                f"unsupported EngineState release schema: {schema!r}; "
                f"expected {ENGINE_STATE_RELEASE_SCHEMA!r}"
            )
        simulation_id = _required_handle_identifier(raw, "simulation_id", path)
        if simulation_id != self.simulation_id:
            raise ValueError(f"{path}.simulation_id does not match the owned simulation")
        state_id = _required_handle_identifier(raw, "state_id", path)
        if state_id != owned._bridge_state_id:
            raise ValueError(f"{path}.state_id does not match the owned EngineState")
        released = _required_bool(raw, "released", path)
        if released:
            _require_exact_fields(
                raw,
                {"schema", "simulation_id", "state_id", "released"},
                path,
            )
        else:
            _require_exact_fields(
                raw,
                {"schema", "simulation_id", "state_id", "released", "reason"},
                path,
            )
            reason = _required_nonempty_string(raw, "reason", path)
            if reason not in {"already_absent", "not_found"}:
                raise ValueError(f"{path}.reason is unsupported: {reason!r}")
            if reason == "already_absent":
                owned._mark_released()
                self._engine_state_ids.discard(owned._bridge_state_id)
                return True
        if not released:
            owned._mark_released()
            self._engine_state_ids.discard(owned._bridge_state_id)
            raise RuntimeError("owned EngineState disappeared before explicit release")
        owned._mark_released()
        self._engine_state_ids.discard(owned._bridge_state_id)
        return True

    def save_state(self, *, include_payload: bool = False) -> BattleSnapshot:
        if not isinstance(include_payload, bool):
            raise TypeError("include_payload must be a boolean")
        requested_snapshot_id = _new_client_snapshot_id()
        try:
            raw = self._sim_call(
                "save_state",
                {
                    "include_payload": include_payload,
                    "requested_snapshot_id": requested_snapshot_id,
                },
            )
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="isolated_snapshot",
                resource_id=requested_snapshot_id,
                cleanup=lambda: self.release_state(requested_snapshot_id),
            )
        try:
            result = _require_mapping(raw, "battle.sim.save_state result")
            snapshot = _snapshot_from_raw(
                result,
                path="battle.sim.save_state result",
                expected_simulation_id=self.simulation_id,
            )
            if snapshot.snapshot_id != requested_snapshot_id:
                raise ValueError(
                    "battle.sim.save_state result.snapshot_id does not match the "
                    "caller-owned requested_snapshot_id"
                )
            return snapshot
        except BaseException as primary_error:
            _rollback_or_raise(
                primary_error,
                resource_kind="isolated_snapshot",
                resource_id=requested_snapshot_id,
                cleanup=lambda: self.release_state(requested_snapshot_id),
            )

    def load_state(self, snapshot_id: str) -> AgentObservation:
        snapshot_id = _validate_handle_identifier(snapshot_id, "snapshot_id")
        self._clear_decision_lease()
        wire = _require_mapping(
            self._sim_call("load_state", {"snapshot_id": snapshot_id}),
            "battle.sim.load_state result",
        )
        validate_observation(wire)
        observation = policy_view(wire)
        self._decision_observation = owned_agent_observation(observation)
        self._step_observation_pending_refresh = owned_agent_observation(observation)
        return owned_agent_observation(observation)

    def release_state(self, snapshot_id: str) -> bool:
        snapshot_id = _validate_handle_identifier(snapshot_id, "snapshot_id")
        result = self._sim_call(
            "release_state", {"snapshot_id": snapshot_id}
        )
        return _release_state_result_from_raw(
            result,
            expected_snapshot_id=snapshot_id,
            expected_simulation_id=self.simulation_id,
            path="battle.sim.release_state result",
        )

    def simulate_step(
        self,
        snapshot_id: str,
        action: dict[str, Any],
        *,
        include_debug_state: bool = False,
    ) -> StepResult:
        """Evaluate one exact-replay branch with the snapshot's hidden RNG cursor.

        This is deterministic regression/simulator evidence. Comparing siblings from
        this fixed hidden cursor is not a competitive-search policy because it can
        reveal future chance outcomes unavailable to a player.
        """
        snapshot_id = _validate_handle_identifier(snapshot_id, "snapshot_id")
        if not isinstance(include_debug_state, bool):
            raise TypeError("include_debug_state must be a boolean")
        validate_action(action)
        result = _require_mapping(
            self._sim_call(
                "branch_step",
                {
                    "snapshot_id": snapshot_id,
                    "action": action,
                    "include_debug_state": include_debug_state,
                },
            ),
            "battle.sim.branch_step result",
        )
        return _isolated_branch_step_from_raw(
            result,
            expected_simulation_id=self.simulation_id,
            include_debug_state=include_debug_state,
        )

    def batch_simulate_steps(
        self,
        snapshot_id: str,
        actions: list[Mapping[str, Any]],
        *,
        include_debug_state: bool = False,
    ) -> BatchBranchResult:
        """Evaluate ordered exact-replay siblings from one snapshot in one RPC.

        The bridge remains on Unity's main thread for the complete bounded batch.
        Every child and the outer batch independently prove atomic base/RNG restore,
        dispatch suppression, and live-source isolation. A malformed child aborts
        the whole RPC; partial results are never returned as successful evidence.
        All siblings share the snapshot's hidden RNG cursor, so this diagnostic API
        must not be used as a competitive action-selection oracle.
        """

        snapshot_id = _validate_handle_identifier(snapshot_id, "snapshot_id")
        if not isinstance(actions, list):
            raise TypeError("actions must be a list")
        if not 1 <= len(actions) <= MAX_SIMULATION_BATCH_BRANCHES:
            raise ValueError(
                "actions must contain between 1 and "
                f"{MAX_SIMULATION_BATCH_BRANCHES} entries"
            )
        if not isinstance(include_debug_state, bool):
            raise TypeError("include_debug_state must be a boolean")

        action_payloads: list[dict[str, Any]] = []
        for index, action in enumerate(actions):
            if not isinstance(action, Mapping):
                raise TypeError(f"actions[{index}] must be an object")
            validate_action(action)
            action_payloads.append(dict(action))

        started = time.monotonic()
        raw = _require_mapping(
            self._sim_call(
                "batch_branch_step",
                {
                    "snapshot_id": snapshot_id,
                    "actions": action_payloads,
                    "include_debug_state": include_debug_state,
                },
            ),
            "battle.sim.batch_branch_step result",
        )
        rpc_wall_ms = (time.monotonic() - started) * 1000.0

        path = "battle.sim.batch_branch_step result"
        schema = _required_nonempty_string(raw, "schema", path)
        if schema != SIMULATION_BATCH_BRANCH_SCHEMA:
            raise ValueError(
                f"unsupported batch-branch schema: {schema!r}; "
                f"expected {SIMULATION_BATCH_BRANCH_SCHEMA!r}"
            )
        simulation_id = _required_handle_identifier(raw, "simulation_id", path)
        if simulation_id != self.simulation_id:
            raise ValueError(f"{path}.simulation_id does not match the owned simulation_id")
        response_snapshot_id = _required_handle_identifier(raw, "snapshot_id", path)
        if response_snapshot_id != snapshot_id:
            raise ValueError(f"{path}.snapshot_id does not match the requested snapshot_id")
        count = _required_non_bool_int(raw, "count", path, minimum=1)
        if count != len(action_payloads):
            raise ValueError(f"{path}.count does not match the requested action count")
        entry_state_hash = _required_nonempty_string(raw, "entry_state_hash", path)
        branch_base_state_hash = _required_nonempty_string(
            raw, "branch_base_state_hash", path
        )
        for field in (
            "base_restored",
            "rng_state_restored",
            "presentation_suppressed",
            "source_live_unchanged",
            "source_live_json_unchanged",
            "source_live_bacteria_unchanged",
            "source_live_rng_unchanged",
        ):
            _required_bool_value(raw, field, path, expected=True)
        rng_semantics = _required_nonempty_string(raw, "rng_semantics", path)
        if rng_semantics != "fixed_hidden_rng_exact_replay":
            raise ValueError(f"{path}.rng_semantics is not the exact-replay contract")
        bridge_elapsed_ms = _required_finite_number(
            raw, "batch_elapsed_ms", path, minimum=0.0
        )
        branch_values = _required_field(raw, "branches", path)
        if not isinstance(branch_values, list):
            raise TypeError(f"{path}.branches must be a list")
        if len(branch_values) != count:
            raise ValueError(f"{path}.branches length must equal count")
        steps = tuple(
            _isolated_branch_step_from_raw(
                branch,
                expected_simulation_id=self.simulation_id,
                include_debug_state=include_debug_state,
                expected_entry_state_hash=entry_state_hash,
                expected_branch_base_state_hash=branch_base_state_hash,
                path=f"{path}.branches[{index}]",
            )
            for index, branch in enumerate(branch_values)
        )
        return BatchBranchResult(
            simulation_id=simulation_id,
            snapshot_id=response_snapshot_id,
            entry_state_hash=entry_state_hash,
            branch_base_state_hash=branch_base_state_hash,
            rng_semantics=rng_semantics,
            steps=steps,
            bridge_elapsed_ms=bridge_elapsed_ms,
            rpc_wall_ms=rpc_wall_ms,
            raw=dict(raw),
        )


class AttachedSimulationEnv(SimulationBattleEnv):
    """Development simulation backed by the attached rendered battle.

    Restore is logically deterministic but does not rebuild all presentation state.
    Use this for explicit diagnostic branch tests only. Search and rollout code must
    use ``IsolatedSimulationEnv`` and require real-game qualification.
    """

    simulation_backend = "attached-state-restore"
    restore_renderer_safe = False


class BattleEnv(AttachedSimulationEnv):
    """Backward-compatible v0.x environment.

    New code should choose ``LiveBattleEnv`` or ``IsolatedSimulationEnv`` explicitly.
    Reset is available only on a backend that declares ``battle_reset=true``; the
    current real-game bridge deliberately does not claim that capability.
    """

    def reset(
        self,
        *,
        seed: int | None = None,
        scenario: Mapping[str, Any] | None = None,
    ) -> ResetResult:
        if seed is not None:
            if isinstance(seed, bool) or not isinstance(seed, int):
                raise TypeError("reset seed must be an integer or null")
            if seed < 0:
                raise ValueError("reset seed must be non-negative")
        if scenario is None:
            scenario_payload: dict[str, Any] = {}
        elif not isinstance(scenario, Mapping):
            raise TypeError("reset scenario must be an object or null")
        else:
            scenario_payload = dict(scenario)

        capabilities = self.capabilities()
        if capabilities.get("battle_reset") is not True:
            raise NotImplementedError(
                "this backend does not support deterministic battle.reset; "
                "open a battle manually or use a scenario-capable backend"
            )

        self._clear_decision_lease()
        result = _require_mapping(
            # Reset is an engine-controller lifecycle RPC.  The bridge invalidates
            # any decision authority internally; controller_session remains confined
            # to the decision facade.
            self.client.call(
                "battle.reset",
                {"seed": seed, "scenario": scenario_payload},
            ),
            "battle.reset result",
        )
        observation = owned_agent_observation(
            _require_mapping(
                _required_field(result, "observation", "battle.reset result"),
                "battle.reset result.observation",
            )
        )
        self._decision_observation = owned_agent_observation(observation)
        self._step_observation_pending_refresh = owned_agent_observation(observation)
        return ResetResult(
            observation=owned_agent_observation(observation),
            info=dict(
                _require_mapping(
                    _required_field(result, "info", "battle.reset result"),
                    "battle.reset result.info",
                )
            ),
        )


def _engine_state_handle_from_raw(
    raw: Any,
    *,
    owner: IsolatedSimulationEnv,
    owner_token: object,
    expected_simulation_id: str,
    expected_operation: str,
    expected_source_state_id: str | None,
    path: str,
) -> EngineState:
    result = _require_mapping(raw, path)
    _require_exact_fields(
        result,
        {
            "schema",
            "operation",
            "simulation_id",
            "state_id",
            "state_hash",
            "source_state_id",
            "opaque",
            "complete",
            "policy_visible",
            "rng_semantics",
        },
        path,
    )
    schema = _required_nonempty_string(result, "schema", path)
    if schema != ENGINE_STATE_HANDLE_SCHEMA:
        raise ValueError(
            f"unsupported EngineState handle schema: {schema!r}; "
            f"expected {ENGINE_STATE_HANDLE_SCHEMA!r}"
        )
    operation = _required_nonempty_string(result, "operation", path)
    if operation != expected_operation:
        raise ValueError(f"{path}.operation does not match the requested operation")
    simulation_id = _required_handle_identifier(result, "simulation_id", path)
    if simulation_id != expected_simulation_id:
        raise ValueError(f"{path}.simulation_id does not match the owned simulation")
    state_id = _required_handle_identifier(result, "state_id", path)
    state_hash = _required_sha256(result, "state_hash", path)
    source_state_id = _required_field(result, "source_state_id", path)
    if source_state_id is not None:
        source_state_id = _validate_handle_identifier(
            source_state_id, f"{path}.source_state_id"
        )
    if source_state_id != expected_source_state_id:
        raise ValueError(f"{path}.source_state_id does not match the requested source")
    _required_bool_value(result, "opaque", path, expected=True)
    _required_bool_value(result, "complete", path, expected=True)
    _required_bool_value(result, "policy_visible", path, expected=False)
    rng_semantics = _required_nonempty_string(result, "rng_semantics", path)
    if rng_semantics != FIXED_HIDDEN_RNG_EXACT_REPLAY:
        raise ValueError(f"{path}.rng_semantics is not the exact-replay contract")
    return EngineState(
        _owner=owner,
        _owner_token=owner_token,
        _state_id=state_id,
        _state_hash=state_hash,
    )


def _require_matching_engine_state_envelope(
    value: Mapping[str, Any],
    *,
    path: str,
    expected_simulation_id: str,
    expected_state_id: str,
    expected_state_hash: str,
) -> None:
    simulation_id = _required_handle_identifier(value, "simulation_id", path)
    if simulation_id != expected_simulation_id:
        raise ValueError(f"{path}.simulation_id does not match the owned simulation")
    state_id = _required_handle_identifier(value, "state_id", path)
    if state_id != expected_state_id:
        raise ValueError(f"{path}.state_id does not match the owned EngineState")
    state_hash = _required_sha256(value, "state_hash", path)
    if state_hash != expected_state_hash:
        raise ValueError(f"{path}.state_hash does not match the owned EngineState")


def _attempt_rollback_cleanup(
    cleanup: Callable[[], Any],
) -> BaseException | None:
    """Try an idempotent, response-validating cleanup twice."""

    last_error: BaseException | None = None
    for _attempt in range(2):
        try:
            cleanup()
            return None
        except BaseException as exc:
            # Caller-selected IDs plus owner-bound already-absent tombstones make
            # this exact retry safe after a lost acknowledgement.
            last_error = exc
    return last_error


def _rollback_or_raise(
    primary_error: BaseException,
    *,
    resource_kind: str,
    resource_id: str,
    cleanup: Callable[[], Any],
) -> NoReturn:
    cleanup_error = _attempt_rollback_cleanup(cleanup)
    if cleanup_error is None:
        raise primary_error.with_traceback(primary_error.__traceback__) from None
    raise RollbackCleanupError(
        resource_kind=resource_kind,
        resource_id=resource_id,
        primary_error=primary_error,
        cleanup_error=cleanup_error,
        cleanup=cleanup,
    ) from None


def _release_engine_state_id_for_rollback(
    owner: IsolatedSimulationEnv,
    state_id: str,
) -> None:
    """Release one caller-selected EngineState ID and validate the acknowledgement."""

    path = "battle.sim.release_engine_state rollback result"
    raw = _require_mapping(
        owner.client.call(
            "battle.sim.release_engine_state",
            {"simulation_id": owner.simulation_id, "state_id": state_id},
        ),
        path,
    )
    schema = _required_nonempty_string(raw, "schema", path)
    if schema != ENGINE_STATE_RELEASE_SCHEMA:
        raise ValueError(
            f"unsupported EngineState release schema: {schema!r}; "
            f"expected {ENGINE_STATE_RELEASE_SCHEMA!r}"
        )
    if _required_handle_identifier(raw, "simulation_id", path) != owner.simulation_id:
        raise ValueError(f"{path}.simulation_id does not match rollback owner")
    if _required_handle_identifier(raw, "state_id", path) != state_id:
        raise ValueError(f"{path}.state_id does not match rollback target")
    released = _required_bool(raw, "released", path)
    if released:
        _require_exact_fields(
            raw, {"schema", "simulation_id", "state_id", "released"}, path
        )
        return
    _require_exact_fields(
        raw,
        {"schema", "simulation_id", "state_id", "released", "reason"},
        path,
    )
    reason = _required_nonempty_string(raw, "reason", path)
    if reason not in {"already_absent", "not_found"}:
        raise ValueError(f"{path}.reason is unsupported: {reason!r}")

def _status_from_raw(raw: Any) -> BattleStatus:
    """Parse one versioned battle-status response without truthiness coercion."""

    result = _require_mapping(raw, "battle status")
    schema = _required_nonempty_string(result, "schema", "battle status")
    if schema != "soc-battle-status/1":
        raise ValueError(
            f"unsupported battle status schema: {schema!r}; "
            "expected 'soc-battle-status/1'"
        )
    _require_exact_fields(
        result,
        {
            "schema",
            "battle_identifier",
            "state_hash",
            "is_active",
            "is_finalized",
            "round",
            "turn",
            "actor",
            "board",
        },
        "battle status",
    )

    battle_identifier = _required_nonempty_string(
        result, "battle_identifier", "battle status"
    )
    state_hash = _required_nonempty_string(result, "state_hash", "battle status")
    active = _required_bool(result, "is_active", "battle status")
    finalized = _required_bool(result, "is_finalized", "battle status")
    if active and finalized:
        raise ValueError("battle status cannot be both active and finalized")

    if "actor" not in result:
        raise ValueError("battle status is missing required field 'actor'")
    actor_raw = result["actor"]
    actor = _require_mapping(actor_raw, "battle status.actor")
    _require_exact_fields(
        actor,
        {"troop_ref", "team_ref", "commander_ref"},
        "battle status.actor",
    )
    current_troop_ref = _optional_troop_ref(actor["troop_ref"])
    current_team_ref = _optional_team_ref(actor["team_ref"])
    current_commander_ref = _optional_commander_ref(actor["commander_ref"])
    if (current_troop_ref is None) != (current_team_ref is None) or (
        current_troop_ref is None and current_commander_ref is not None
    ):
        raise ValueError("battle status actor refs have inconsistent nullability")

    round_index = _optional_non_bool_int_field(result, "round", "battle status")
    turn_index = _optional_non_bool_int_field(result, "turn", "battle status")

    board = _require_mapping(
        _required_field(result, "board", "battle status"), "battle status.board"
    )
    width = _required_non_bool_int(board, "width", "battle status.board")
    height = _required_non_bool_int(board, "height", "battle status.board")
    if width <= 0 or height <= 0:
        raise ValueError("battle status.board dimensions must be positive")

    return BattleStatus(
        battle_identifier=battle_identifier,
        state_hash=state_hash,
        active=active,
        finalized=finalized,
        current_troop_ref=current_troop_ref,
        current_team_ref=current_team_ref,
        current_commander_ref=current_commander_ref,
        round=round_index,
        turn=turn_index,
        raw=dict(result),
    )


def _step_result_from_raw(
    raw: Any,
) -> StepResult:
    """Parse the closed token-free sanitized transition transport."""

    result = _require_mapping(raw, "battle step result")
    _require_exact_fields(
        result,
        {
            "schema",
            "observation",
            "reward",
            "reward_perspective_team_ref",
            "reward_perspective_role",
            "terminated",
            "truncated",
            "accepted",
            "stale_action",
            "stale_reason",
        },
        "battle step result",
    )
    schema = _required_nonempty_string(result, "schema", "battle step result")
    if schema != "soc-sanitized-transition-outcome/3":
        raise ValueError(
            "unsupported battle step schema; expected "
            "'soc-sanitized-transition-outcome/3'"
        )
    observation_raw = _required_field(result, "observation", "battle step result")
    observation_mapping = _require_mapping(
        observation_raw, "battle step result.observation"
    )
    observation = owned_agent_observation(observation_mapping)

    reward_raw = _required_field(result, "reward", "battle step result")
    if isinstance(reward_raw, bool) or not isinstance(reward_raw, (int, float)):
        raise TypeError("battle step result.reward must be a real number")
    try:
        reward = float(reward_raw)
    except OverflowError as exc:
        raise ValueError("battle step result.reward must be finite") from exc
    if not math.isfinite(reward):
        raise ValueError("battle step result.reward must be finite")

    terminated = _required_bool(result, "terminated", "battle step result")
    truncated = _required_bool(result, "truncated", "battle step result")
    return StepResult(
        observation=observation,
        reward=reward,
        reward_perspective_team_ref=validate_team_ref(
            result["reward_perspective_team_ref"]
        ),
        reward_perspective_role=validate_battle_role(
            result["reward_perspective_role"]
        ),
        terminated=terminated,
        truncated=truncated,
        accepted=_required_bool(result, "accepted", "battle step result"),
        stale_action=_required_bool(
            result, "stale_action", "battle step result"
        ),
        stale_reason=_optional_nonempty_string_field(
            result, "stale_reason", "battle step result"
        ),
    )


def _isolated_branch_step_from_raw(
    raw: Any,
    *,
    expected_simulation_id: str,
    include_debug_state: bool,
    expected_entry_state_hash: str | None = None,
    expected_branch_base_state_hash: str | None = None,
    path: str = "battle.sim.branch_step result",
) -> StepResult:
    result = _require_mapping(raw, path)
    response_simulation_id = _required_handle_identifier(
        result, "simulation_id", path
    )
    if response_simulation_id != expected_simulation_id:
        raise ValueError(f"{path}.simulation_id does not match the owned simulation_id")
    entry_state_hash = _required_nonempty_string(result, "entry_state_hash", path)
    branch_base_state_hash = _required_nonempty_string(
        result, "branch_base_state_hash", path
    )
    if (
        expected_entry_state_hash is not None
        and entry_state_hash != expected_entry_state_hash
    ):
        raise ValueError(f"{path}.entry_state_hash disagrees with the batch entry")
    if (
        expected_branch_base_state_hash is not None
        and branch_base_state_hash != expected_branch_base_state_hash
    ):
        raise ValueError(f"{path}.branch_base_state_hash disagrees with the batch base")

    proof_fields = (
        "base_restored",
        "rng_state_restored",
        "presentation_suppressed",
        "source_live_unchanged",
        "source_live_json_unchanged",
        "source_live_bacteria_unchanged",
        "source_live_rng_unchanged",
    )
    for field in proof_fields:
        _required_bool_value(result, field, path, expected=True)
    rng_semantics = _required_nonempty_string(result, "rng_semantics", path)
    if rng_semantics != "fixed_hidden_rng_exact_replay":
        raise ValueError(f"{path}.rng_semantics is not the exact-replay contract")
    if include_debug_state:
        _required_field(result, "debug_state", path)
        _required_field(result, "debug_runtime", path)
    return _step_result_from_raw(_required_field(result, "step", path))


def _require_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    return value


def _required_field(value: Mapping[str, Any], field: str, path: str) -> Any:
    if field not in value:
        raise ValueError(f"{path} is missing required field {field!r}")
    return value[field]


def _require_exact_fields(
    value: Mapping[str, Any], expected: set[str], path: str
) -> None:
    actual = set(value)
    missing = sorted(expected - actual)
    unexpected = sorted(actual - expected)
    if missing:
        raise ValueError(f"{path} is missing required fields: {missing}")
    if unexpected:
        raise ValueError(f"{path} has unsupported fields: {unexpected}")


def _required_nonempty_string(
    value: Mapping[str, Any], field: str, path: str
) -> str:
    raw = _required_field(value, field, path)
    if not isinstance(raw, str):
        raise TypeError(f"{path}.{field} must be a string")
    if not raw.strip():
        raise ValueError(f"{path}.{field} must be non-empty")
    return raw


def _required_sha256(value: Mapping[str, Any], field: str, path: str) -> str:
    raw = _required_nonempty_string(value, field, path)
    if len(raw) != 64 or any(character not in "0123456789abcdef" for character in raw):
        raise ValueError(f"{path}.{field} must be a lowercase SHA-256 digest")
    return raw


def _required_bool(value: Mapping[str, Any], field: str, path: str) -> bool:
    raw = _required_field(value, field, path)
    if not isinstance(raw, bool):
        raise TypeError(f"{path}.{field} must be a boolean")
    return raw


def _required_bool_value(
    value: Mapping[str, Any],
    field: str,
    path: str,
    *,
    expected: bool,
) -> bool:
    raw = _required_bool(value, field, path)
    if raw is not expected:
        expected_text = str(expected).lower()
        raise ValueError(f"{path}.{field} must be {expected_text}")
    return raw


def _validate_handle_identifier(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    if not value.strip():
        raise ValueError(f"{label} must be non-empty")
    if any(character.isspace() for character in value):
        raise ValueError(f"{label} must not contain whitespace")
    return value


def _new_client_simulation_id() -> str:
    # ``socrl-sim-`` is reserved by the server.  This caller-owned namespace gives
    # Python an unambiguous rollback target even if the success response is lost.
    return "socrl-client-sim-" + uuid.uuid4().hex


def _new_simulation_creation_token() -> str:
    """Return a private capability binding one create attempt to its cleanup.

    A caller-selected simulation identifier is only an address; it is not proof
    that this caller created the active container under that address.  The token
    lets lost-ack rollback target the exact create/fork attempt without ever
    deleting an older container after an identifier collision.
    """

    return _SIMULATION_CREATION_TOKEN_PREFIX + secrets.token_hex(32)


def _validate_simulation_creation_token(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    if not value.startswith(_SIMULATION_CREATION_TOKEN_PREFIX):
        raise ValueError(f"{label} has an unsupported namespace")
    suffix = value[len(_SIMULATION_CREATION_TOKEN_PREFIX) :]
    if len(suffix) != _SIMULATION_CREATION_TOKEN_HEX_LENGTH or any(
        character not in "0123456789abcdef" for character in suffix
    ):
        raise ValueError(f"{label} must contain exactly 256 bits of lowercase hex")
    return value


def _new_client_engine_state_id() -> str:
    # ``engine-`` remains the bridge-reserved legacy namespace.  Preselecting this
    # ID makes rollback addressable even if a successful response is lost or cannot
    # be parsed.
    return "socrl-client-state-" + uuid.uuid4().hex


def _new_client_snapshot_id() -> str:
    return "socrl-client-snapshot-" + uuid.uuid4().hex


def _validated_stochastic_sampling_mode(value: Any) -> StochasticSamplingMode:
    if value == SEALED_COMPETITIVE:
        return SEALED_COMPETITIVE
    if value == CONTROLLER_REPRODUCIBLE:
        return CONTROLLER_REPRODUCIBLE
    if not isinstance(value, str):
        raise TypeError("fair stochastic sampling mode must be a string")
    raise ValueError("unsupported fair stochastic sampling mode")


def _stochastic_seed_transport_copies(
    mode: StochasticSamplingMode,
    controller_seed: bytes | bytearray | memoryview | None,
) -> tuple[bytearray | None, list[int] | None]:
    if mode == SEALED_COMPETITIVE:
        if controller_seed is not None:
            raise ValueError("sealed_competitive forbids a controller seed")
        return None, None
    if isinstance(controller_seed, (bytes, bytearray)):
        seed_buffer = bytearray(controller_seed)
    elif isinstance(controller_seed, memoryview):
        if (
            controller_seed.ndim != 1
            or controller_seed.itemsize != 1
            or not controller_seed.contiguous
        ):
            raise TypeError("controller seed memoryview must be contiguous bytes")
        seed_buffer = bytearray(controller_seed.cast("B"))
    else:
        raise TypeError(
            "controller_reproducible requires bytes-like controller_seed"
        )
    if len(seed_buffer) != CONTROLLER_REPRODUCIBILITY_SEED_BYTES:
        scrub_controller_seed_material(seed_buffer)
        raise ValueError("controller seed must contain exactly 32 bytes")
    return seed_buffer, list(seed_buffer)


def _scrub_stochastic_seed_copies(
    seed_buffer: bytearray | None, seed_wire: list[int] | None
) -> None:
    if seed_wire is not None:
        scrub_controller_seed_material(seed_wire)
    if seed_buffer is not None:
        scrub_controller_seed_material(seed_buffer)


def _required_handle_identifier(
    value: Mapping[str, Any], field: str, path: str
) -> str:
    return _validate_handle_identifier(
        _required_field(value, field, path), f"{path}.{field}"
    )


def _snapshot_from_raw(
    raw: Any,
    *,
    path: str,
    expected_simulation_id: str | None = None,
) -> BattleSnapshot:
    result = _require_mapping(raw, path)
    snapshot_id = _required_handle_identifier(result, "snapshot_id", path)
    state_hash = _required_nonempty_string(result, "state_hash", path)
    battle_identifier = _required_handle_identifier(
        result, "battle_identifier", path
    )
    if expected_simulation_id is not None:
        simulation_id = _required_handle_identifier(
            result, "simulation_id", path
        )
        if simulation_id != expected_simulation_id:
            raise ValueError(
                f"{path}.simulation_id does not match the owned simulation_id"
            )
        if battle_identifier != expected_simulation_id:
            raise ValueError(
                f"{path}.battle_identifier does not match the owned simulation_id"
            )
    return BattleSnapshot(
        snapshot_id=snapshot_id,
        state_hash=state_hash,
        battle_identifier=battle_identifier,
        payload=result.get("payload"),
    )


def _destroy_simulation_for_rollback(
    client: BridgeClient,
    simulation_id: str,
    *,
    creation_token: str,
) -> None:
    """Destroy one caller-selected simulation and validate the absence proof."""

    token = _validate_simulation_creation_token(
        creation_token, "simulation creation token"
    )
    path = "battle.sim.destroy rollback result"
    raw = _require_mapping(
        client.call(
            "battle.sim.destroy",
            {
                "simulation_id": simulation_id,
                "expected_creation_token": token,
            },
        ),
        path,
    )
    schema = _required_nonempty_string(raw, "schema", path)
    if schema != SIMULATION_DESTROY_SCHEMA:
        raise ValueError(
            f"unsupported battle.sim.destroy schema: {schema!r}; "
            f"expected {SIMULATION_DESTROY_SCHEMA!r}"
        )
    if _required_handle_identifier(raw, "simulation_id", path) != simulation_id:
        raise ValueError(f"{path}.simulation_id does not match rollback target")
    destroyed = _required_bool(raw, "destroyed", path)
    reason = _lifecycle_reason(raw, path)
    if destroyed:
        if reason is not None:
            raise ValueError(f"successful {path} must not include reason")
        _require_exact_fields(
            raw,
            {
                "schema",
                "simulation_id",
                "destroyed",
                "released_snapshots",
                "source_unchanged",
                "source_json_unchanged",
                "source_bacteria_unchanged",
                "source_rng_unchanged",
            },
            path,
        )
        _required_non_bool_int(raw, "released_snapshots", path, minimum=0)
        for field in (
            "source_unchanged",
            "source_json_unchanged",
            "source_bacteria_unchanged",
            "source_rng_unchanged",
        ):
            _required_bool_value(raw, field, path, expected=True)
        return
    _require_exact_fields(
        raw, {"schema", "simulation_id", "destroyed", "reason"}, path
    )
    # During create/fork collision rollback, ownership_mismatch proves that the
    # caller's fresh creation capability owns no resource under this ID; the
    # pre-existing resource remains protected and must not be destroyed.
    if reason not in {"already_absent", "not_found", "ownership_mismatch"}:
        raise RuntimeError(
            "could not roll back isolated simulation: " + (reason or "unknown")
        )


def _lifecycle_reason(value: Mapping[str, Any], path: str) -> str | None:
    if "reason" not in value:
        return None
    return _optional_nonempty_string_field(value, "reason", path)


def _release_state_result_from_raw(
    raw: Any,
    *,
    expected_snapshot_id: str,
    path: str,
    expected_simulation_id: str | None = None,
) -> bool:
    result = _require_mapping(raw, path)
    response_snapshot_id = _required_handle_identifier(
        result, "snapshot_id", path
    )
    if response_snapshot_id != expected_snapshot_id:
        raise ValueError(
            f"{path}.snapshot_id does not match the requested snapshot_id"
        )
    if expected_simulation_id is not None:
        response_simulation_id = _required_handle_identifier(
            result, "simulation_id", path
        )
        if response_simulation_id != expected_simulation_id:
            raise ValueError(
                f"{path}.simulation_id does not match the owned simulation_id"
            )
    released = _required_bool(result, "released", path)
    base_fields = {"snapshot_id", "released"}
    if expected_simulation_id is not None:
        base_fields.add("simulation_id")
    if released:
        _require_exact_fields(result, base_fields, path)
        return True
    _require_exact_fields(result, base_fields | {"reason"}, path)
    reason = _required_nonempty_string(result, "reason", path)
    if reason == "already_absent":
        return True
    if reason == "not_found":
        return False
    raise ValueError(f"{path}.reason is unsupported: {reason!r}")


def _simulation_list_from_raw(raw: Any) -> dict[str, Any]:
    path = "battle.sim.list result"
    result = _require_mapping(raw, path)
    schema = _required_nonempty_string(result, "schema", path)
    if schema != SIMULATION_LIST_SCHEMA:
        raise ValueError(
            f"unsupported battle.sim.list schema: {schema!r}; "
            f"expected {SIMULATION_LIST_SCHEMA!r}"
        )
    count = _required_non_bool_int(result, "count", path, minimum=0)
    _optional_nonempty_string_field(result, "backend_fault", path)
    simulations_raw = _required_field(result, "simulations", path)
    if not isinstance(simulations_raw, list):
        raise TypeError(f"{path}.simulations must be an array")
    if len(simulations_raw) != count:
        raise ValueError(f"{path}.count must equal the simulations array length")

    seen: set[str] = set()
    for index, item_raw in enumerate(simulations_raw):
        item_path = f"{path}.simulations[{index}]"
        item = _require_mapping(item_raw, item_path)
        simulation_id = _required_handle_identifier(
            item, "simulation_id", item_path
        )
        if simulation_id in seen:
            raise ValueError(f"{path}.simulations contains duplicate simulation_id")
        seen.add(simulation_id)
        _required_nonempty_string(item, "lifecycle_state", item_path)
        _required_nonempty_string(item, "ownership_state", item_path)
        ready = _required_bool(item, "ready", item_path)
        claimed = _required_bool(item, "battlefield_claimed", item_path)
        no_touch = _required_bool(item, "no_touch", item_path)
        faulted = _required_bool(item, "faulted", item_path)
        for field in (
            "state_inspected",
            "context_frozen",
            "topology_was_normalized",
            "claim_attempted",
            "claim_returned_and_ownership_confirmed",
            "clean_release_proven",
            "parent_subcontext_detached",
            "zenject_tick_detached",
            "zenject_late_tick_detached",
        ):
            _required_bool(item, field, item_path)
        for field in ("active", "finalized"):
            _required_nullable_bool(item, field, item_path)
        for field in (
            "fault_reason",
            "last_lifecycle_error",
            "source_battle_identifier",
            "source_state_hash",
            "state_hash",
            "context_topology_error",
        ):
            _optional_nonempty_string_field(item, field, item_path)
        _required_nonempty_string(item, "created_utc", item_path)
        _required_non_bool_int(
            item,
            "suppressed_client_dispatch_messages",
            item_path,
            minimum=0,
        )
        _required_non_bool_int(
            item,
            "last_suppressed_client_dispatch_messages",
            item_path,
            minimum=0,
        )
        if ready and (not claimed or no_touch or faulted):
            raise ValueError(
                f"{item_path} ready simulation must be claimed, touchable, and not faulted"
            )
        if faulted and ready:
            raise ValueError(f"{item_path} faulted simulation cannot be ready")
        if item["clean_release_proven"] and (ready or claimed or not no_touch):
            raise ValueError(
                f"{item_path} clean release proof requires an unclaimed no-touch record"
            )
    return dict(result)


def _simulation_metrics_from_raw(raw: Any) -> dict[str, Any]:
    path = "battle.sim.metrics result"
    result = _require_mapping(raw, path)
    _require_exact_fields(
        result,
        {
            "schema",
            "simulation_count",
            "active_simulation_count",
            "cleanup_pending_simulation_count",
            "faulted_simulation_count",
            "frozen_simulation_count",
            "simulation_backend_fault",
            "snapshot_count",
            "simulation_snapshot_count",
            "live_snapshot_count",
            "active_battle_count",
            "suppressed_client_dispatch_messages_total",
            "opaque_identity_registry",
            "decision_lease_registry",
            "handle_tombstones",
            "managed_heap_bytes",
            "working_set_bytes",
            "private_memory_bytes",
            "gc_collections",
            "timestamp_utc",
        },
        path,
    )
    schema = _required_nonempty_string(result, "schema", path)
    if schema != SIMULATION_METRICS_SCHEMA:
        raise ValueError(
            f"unsupported battle.sim.metrics schema: {schema!r}; "
            f"expected {SIMULATION_METRICS_SCHEMA!r}"
        )
    counts = {
        field: _required_non_bool_int(result, field, path, minimum=0)
        for field in (
            "simulation_count",
            "active_simulation_count",
            "cleanup_pending_simulation_count",
            "faulted_simulation_count",
            "frozen_simulation_count",
            "snapshot_count",
            "simulation_snapshot_count",
            "live_snapshot_count",
            "active_battle_count",
            "suppressed_client_dispatch_messages_total",
        )
    }
    _optional_nonempty_string_field(result, "simulation_backend_fault", path)
    _required_non_bool_int(result, "managed_heap_bytes", path, minimum=0)
    _required_non_bool_int(result, "working_set_bytes", path, minimum=-1)
    _required_non_bool_int(result, "private_memory_bytes", path, minimum=-1)
    _required_nonempty_string(result, "timestamp_utc", path)
    gc = _require_mapping(
        _required_field(result, "gc_collections", path),
        f"{path}.gc_collections",
    )
    _require_exact_fields(gc, {"gen0", "gen1", "gen2"}, f"{path}.gc_collections")
    for generation in ("gen0", "gen1", "gen2"):
        _required_non_bool_int(
            gc, generation, f"{path}.gc_collections", minimum=0
        )

    identity_metrics = _validate_opaque_identity_registry_metrics(
        _required_field(result, "opaque_identity_registry", path),
        path=f"{path}.opaque_identity_registry",
    )
    lease_metrics = _validate_decision_lease_registry_metrics(
        _required_field(result, "decision_lease_registry", path),
        path=f"{path}.decision_lease_registry",
    )

    tombstones_path = f"{path}.handle_tombstones"
    tombstones = _require_mapping(
        _required_field(result, "handle_tombstones", path), tombstones_path
    )
    _require_exact_fields(
        tombstones,
        {
            "sdk_simulation",
            "sdk_engine_state",
            "sdk_legacy_snapshot",
            "custom_simulation_process_lifetime_count",
            "custom_simulation_process_lifetime_capacity",
        },
        tombstones_path,
    )
    aggregate_fields = {
        "count",
        "capacity",
        "insertions",
        "evictions",
        "already_absent_hits",
        "authority_mismatch_rejects",
    }
    for kind in (
        "sdk_simulation",
        "sdk_engine_state",
        "sdk_legacy_snapshot",
    ):
        aggregate_path = f"{tombstones_path}.{kind}"
        aggregate = _require_mapping(
            _required_field(tombstones, kind, tombstones_path), aggregate_path
        )
        _require_exact_fields(aggregate, aggregate_fields, aggregate_path)
        values = {
            field: _required_non_bool_int(
                aggregate, field, aggregate_path, minimum=0
            )
            for field in aggregate_fields
        }
        if values["capacity"] <= 0:
            raise ValueError(f"{aggregate_path}.capacity must be positive")
        if values["count"] > values["capacity"]:
            raise ValueError(f"{aggregate_path}.count cannot exceed capacity")
        if values["evictions"] > values["insertions"]:
            raise ValueError(f"{aggregate_path}.evictions cannot exceed insertions")
    custom_count = _required_non_bool_int(
        tombstones,
        "custom_simulation_process_lifetime_count",
        tombstones_path,
        minimum=0,
    )
    custom_capacity = _required_non_bool_int(
        tombstones,
        "custom_simulation_process_lifetime_capacity",
        tombstones_path,
        minimum=1,
    )
    if custom_count > custom_capacity:
        raise ValueError(
            f"{tombstones_path}.custom_simulation_process_lifetime_count "
            "cannot exceed capacity"
        )

    if counts["simulation_count"] != (
        counts["active_simulation_count"]
        + counts["cleanup_pending_simulation_count"]
    ):
        raise ValueError(
            f"{path} active + cleanup-pending simulations must equal simulation_count"
        )
    if counts["snapshot_count"] != (
        counts["simulation_snapshot_count"] + counts["live_snapshot_count"]
    ):
        raise ValueError(
            f"{path} simulation + live snapshots must equal snapshot_count"
        )
    if counts["faulted_simulation_count"] > counts[
        "cleanup_pending_simulation_count"
    ]:
        raise ValueError(
            f"{path}.faulted_simulation_count cannot exceed cleanup-pending count"
        )
    if counts["frozen_simulation_count"] > counts["simulation_count"]:
        raise ValueError(
            f"{path}.frozen_simulation_count cannot exceed simulation_count"
        )
    if counts["active_battle_count"] < counts["simulation_count"]:
        raise ValueError(
            f"{path}.active_battle_count cannot be smaller than simulation_count"
        )
    if identity_metrics["snapshot_count"] != counts["snapshot_count"]:
        raise ValueError(
            f"{path}.opaque_identity_registry.snapshot_count must equal "
            "snapshot_count"
        )
    simulation_authorities = cast(
        Mapping[str, int], identity_metrics["simulation_authorities"]
    )
    if simulation_authorities["count"] > counts["simulation_count"]:
        raise ValueError(
            f"{path}.opaque_identity_registry.simulation_authorities.count "
            "cannot exceed simulation_count"
        )
    if lease_metrics["active_lease_count"] > identity_metrics["authority_count"]:
        raise ValueError(
            f"{path}.decision_lease_registry.active_lease_count cannot exceed "
            "opaque identity authority_count"
        )
    return dict(result)


def _validate_opaque_identity_registry_metrics(
    raw: Any,
    *,
    path: str,
) -> dict[str, Any]:
    metrics = _require_mapping(raw, path)
    aggregate_fields = {
        "accounting",
        "authority_count",
        "snapshot_count",
        "active_binding_count",
        "retired_binding_count",
        "issued_binding_count",
        "estimated_owned_bytes",
        "live_authorities",
        "simulation_authorities",
        "snapshots",
    }
    _require_exact_fields(metrics, aggregate_fields, path)
    accounting = _required_nonempty_string(metrics, "accounting", path)
    if accounting != "conservative_owned_bytes_v1":
        raise ValueError(
            f"{path}.accounting must be 'conservative_owned_bytes_v1'"
        )

    values = {
        field: _required_non_bool_int(metrics, field, path, minimum=0)
        for field in (
            "authority_count",
            "snapshot_count",
            "active_binding_count",
            "retired_binding_count",
            "issued_binding_count",
            "estimated_owned_bytes",
        )
    }
    bucket_values: dict[str, dict[str, int]] = {}
    bucket_fields = {
        "count",
        "active_binding_count",
        "retired_binding_count",
        "issued_binding_count",
        "estimated_owned_bytes",
    }
    for bucket_name in ("live_authorities", "simulation_authorities", "snapshots"):
        bucket_path = f"{path}.{bucket_name}"
        bucket = _require_mapping(
            _required_field(metrics, bucket_name, path), bucket_path
        )
        _require_exact_fields(bucket, bucket_fields, bucket_path)
        bucket_values[bucket_name] = {
            field: _required_non_bool_int(bucket, field, bucket_path, minimum=0)
            for field in bucket_fields
        }
        _validate_opaque_identity_metric_row(
            bucket_values[bucket_name], path=bucket_path
        )

    if values["authority_count"] != (
        bucket_values["live_authorities"]["count"]
        + bucket_values["simulation_authorities"]["count"]
    ):
        raise ValueError(
            f"{path}.authority_count must equal live + simulation authorities"
        )
    if values["snapshot_count"] != bucket_values["snapshots"]["count"]:
        raise ValueError(f"{path}.snapshot_count must equal snapshots.count")
    for field in (
        "active_binding_count",
        "retired_binding_count",
        "issued_binding_count",
        "estimated_owned_bytes",
    ):
        expected = sum(bucket[field] for bucket in bucket_values.values())
        if values[field] != expected:
            raise ValueError(
                f"{path}.{field} must equal its three ownership aggregates"
            )
    _validate_opaque_identity_metric_row(
        {
            "count": values["authority_count"] + values["snapshot_count"],
            "active_binding_count": values["active_binding_count"],
            "retired_binding_count": values["retired_binding_count"],
            "issued_binding_count": values["issued_binding_count"],
            "estimated_owned_bytes": values["estimated_owned_bytes"],
        },
        path=path,
    )
    return dict(metrics)


def _validate_opaque_identity_metric_row(
    row: Mapping[str, int],
    *,
    path: str,
) -> None:
    if row["issued_binding_count"] != (
        row["active_binding_count"] + row["retired_binding_count"]
    ):
        raise ValueError(
            f"{path}.issued_binding_count must equal active + retired bindings"
        )
    maximum_issued = (
        row["count"] * _OPAQUE_IDENTITY_MAX_BINDINGS_PER_REGISTRY
    )
    if row["issued_binding_count"] > maximum_issued:
        raise ValueError(
            f"{path}.issued_binding_count exceeds the bounded registry capacity"
        )
    expected_bytes = (
        row["count"] * _OPAQUE_IDENTITY_REGISTRY_BASE_BYTES
        + row["issued_binding_count"] * _OPAQUE_IDENTITY_BINDING_BYTES
    )
    if row["estimated_owned_bytes"] != expected_bytes:
        raise ValueError(
            f"{path}.estimated_owned_bytes disagrees with conservative accounting"
        )


def _validate_decision_lease_registry_metrics(
    raw: Any,
    *,
    path: str,
) -> dict[str, int]:
    metrics = _require_mapping(raw, path)
    fields = {
        "active_lease_count",
        "active_lease_capacity",
        "terminal_entry_count",
        "terminal_entry_capacity",
        "bound_member_count",
        "bound_member_capacity",
        "maximum_members_per_lease",
        "high_water_active_lease_count",
        "high_water_terminal_entry_count",
        "high_water_bound_member_count",
        "issued_lease_count",
        "bound_action_set_count",
        "consumed_lease_count",
        "completed_execution_count",
        "replayed_result_count",
        "invalidated_lease_count",
        "terminal_eviction_count",
        "generic_rejection_count",
        "resource_limit_rejection_count",
        "identifier_collision_retry_count",
        "execution_failure_count",
        "payload_clone_failure_count",
        "payload_cleanup_failure_count",
    }
    _require_exact_fields(metrics, fields, path)
    values = {
        field: _required_non_bool_int(metrics, field, path, minimum=0)
        for field in fields
    }
    for capacity in (
        "active_lease_capacity",
        "terminal_entry_capacity",
        "bound_member_capacity",
        "maximum_members_per_lease",
    ):
        if values[capacity] <= 0:
            raise ValueError(f"{path}.{capacity} must be positive")

    bounded_counts = (
        ("active_lease_count", "active_lease_capacity"),
        ("terminal_entry_count", "terminal_entry_capacity"),
        ("bound_member_count", "bound_member_capacity"),
        ("high_water_active_lease_count", "active_lease_capacity"),
        ("high_water_terminal_entry_count", "terminal_entry_capacity"),
        ("high_water_bound_member_count", "bound_member_capacity"),
    )
    for count, capacity in bounded_counts:
        if values[count] > values[capacity]:
            raise ValueError(f"{path}.{count} cannot exceed {capacity}")
    for current, high_water in (
        ("active_lease_count", "high_water_active_lease_count"),
        ("terminal_entry_count", "high_water_terminal_entry_count"),
        ("bound_member_count", "high_water_bound_member_count"),
    ):
        if values[current] > values[high_water]:
            raise ValueError(f"{path}.{current} cannot exceed {high_water}")
    if values["bound_member_count"] > (
        values["active_lease_count"] * values["maximum_members_per_lease"]
    ):
        raise ValueError(
            f"{path}.bound_member_count exceeds active leases times the per-lease limit"
        )
    if values["maximum_members_per_lease"] > values["bound_member_capacity"]:
        raise ValueError(
            f"{path}.maximum_members_per_lease cannot exceed bound_member_capacity"
        )
    if values["issued_lease_count"] != (
        values["active_lease_count"]
        + values["consumed_lease_count"]
        + values["invalidated_lease_count"]
    ):
        raise ValueError(
            f"{path}.issued_lease_count must equal active + consumed + invalidated"
        )
    if values["terminal_entry_count"] + values["terminal_eviction_count"] != (
        values["consumed_lease_count"] + values["invalidated_lease_count"]
    ):
        raise ValueError(
            f"{path} terminal entries + evictions must equal consumed + invalidated"
        )
    if values["completed_execution_count"] + values["execution_failure_count"] != (
        values["consumed_lease_count"]
    ):
        raise ValueError(
            f"{path} completed + failed executions must equal consumed leases"
        )
    if values["bound_action_set_count"] > values["issued_lease_count"]:
        raise ValueError(
            f"{path}.bound_action_set_count cannot exceed issued_lease_count"
        )
    if values["resource_limit_rejection_count"] > values["generic_rejection_count"]:
        raise ValueError(
            f"{path}.resource_limit_rejection_count cannot exceed generic rejections"
        )
    return values


def _simulation_drift_from_raw(
    raw: Any, *, expected_simulation_id: str
) -> dict[str, Any]:
    path = "battle.sim.drift_diagnostics result"
    result = _require_mapping(raw, path)
    schema = _required_nonempty_string(result, "schema", path)
    if schema != SIMULATION_DRIFT_SCHEMA:
        raise ValueError(
            f"unsupported drift-diagnostics schema: {schema!r}; "
            f"expected {SIMULATION_DRIFT_SCHEMA!r}"
        )
    simulation_id = _required_handle_identifier(result, "simulation_id", path)
    if simulation_id != expected_simulation_id:
        raise ValueError(f"{path}.simulation_id does not match the owned simulation")
    comparable = _required_bool(result, "comparable", path)
    simulation_faulted = _required_bool(result, "simulation_faulted", path)
    _optional_nonempty_string_field(result, "fault_reason", path)
    immediate_hash = _optional_nonempty_string_field(
        result, "immediate_state_hash", path
    )
    current_hash = _optional_nonempty_string_field(result, "current_state_hash", path)
    drifted = _required_nullable_bool(result, "drifted", path)
    _optional_nonempty_string_field(result, "last_committed_state_hash", path)
    _optional_nonempty_string_field(result, "last_committed_operation", path)
    _optional_nonempty_string_field(result, "last_committed_utc", path)
    _optional_nonempty_string_field(result, "last_step_utc", path)

    if comparable:
        if simulation_faulted:
            raise ValueError(f"{path} comparable diagnostics cannot be faulted")
        if immediate_hash is None or current_hash is None or drifted is None:
            raise ValueError(
                f"{path} comparable diagnostics require both hashes and drifted"
            )
        _require_mapping(
            _required_field(result, "immediate_state", path),
            f"{path}.immediate_state",
        )
        _require_mapping(
            _required_field(result, "current_state", path),
            f"{path}.current_state",
        )
        runtime = _require_mapping(
            _required_field(result, "runtime", path), f"{path}.runtime"
        )
        _required_nonempty_string(runtime, "context_type", f"{path}.runtime")
        for field in (
            "context_detached_from_parent",
            "context_removed_from_tickable_manager",
            "context_removed_from_late_tickable_manager",
            "bacteria_change_set_dirty",
        ):
            _required_bool(runtime, field, f"{path}.runtime")
        for field in (
            "bacteria_modifier_sets",
            "suppressed_client_dispatch_messages",
            "last_suppressed_client_dispatch_messages",
        ):
            _required_non_bool_int(runtime, field, f"{path}.runtime", minimum=0)
        for field in (
            "local_tickables",
            "local_late_tickables",
            "server_response_subscribers",
        ):
            if not isinstance(_required_field(runtime, field, f"{path}.runtime"), list):
                raise TypeError(f"{path}.runtime.{field} must be an array")
    else:
        if drifted is not None or current_hash is not None:
            raise ValueError(
                f"{path} non-comparable diagnostics require null drift/current hash"
            )
        if _required_field(result, "current_state", path) is not None:
            raise ValueError(
                f"{path} non-comparable diagnostics require null current_state"
            )
        if _required_field(result, "runtime", path) is not None:
            raise ValueError(f"{path} non-comparable diagnostics require null runtime")
    return dict(result)


def _optional_bool(
    value: Mapping[str, Any], field: str, path: str, *, default: bool
) -> bool:
    if field not in value:
        return default
    raw = value[field]
    if not isinstance(raw, bool):
        raise TypeError(f"{path}.{field} must be a boolean")
    return raw


def _required_nullable_bool(
    value: Mapping[str, Any], field: str, path: str
) -> bool | None:
    raw = _required_field(value, field, path)
    if raw is not None and not isinstance(raw, bool):
        raise TypeError(f"{path}.{field} must be a boolean or null")
    return raw


def _required_non_bool_int(
    value: Mapping[str, Any],
    field: str,
    path: str,
    *,
    minimum: int | None = None,
) -> int:
    raw = _required_field(value, field, path)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError(f"{path}.{field} must be an integer")
    if minimum is not None and raw < minimum:
        raise ValueError(f"{path}.{field} must be >= {minimum}")
    return int(raw)


def _required_finite_number(
    value: Mapping[str, Any],
    field: str,
    path: str,
    *,
    minimum: float | None = None,
) -> float:
    raw = _required_field(value, field, path)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise TypeError(f"{path}.{field} must be numeric")
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError(f"{path}.{field} must be finite")
    if minimum is not None and number < minimum:
        raise ValueError(f"{path}.{field} must be >= {minimum}")
    return number


def _optional_nonempty_string_field(
    value: Mapping[str, Any], field: str, path: str
) -> str | None:
    raw = _required_field(value, field, path)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise TypeError(f"{path}.{field} must be a string or null")
    if not raw.strip():
        raise ValueError(f"{path}.{field} must be non-empty when present")
    return raw


def _validated_spell_stale_reason(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("stale spell target options require a non-empty stale_reason")
    validate_spell_stale_reason(value)
    return value


def _optional_team_ref(value: Any) -> TeamRef | None:
    return None if value is None else validate_team_ref(value)


def _optional_troop_ref(value: Any) -> TroopRef | None:
    return None if value is None else validate_troop_ref(value)


def _optional_commander_ref(value: Any) -> CommanderRef | None:
    return None if value is None else validate_commander_ref(value)


def _terminal_action_set() -> BattleActionSet:
    raw: dict[str, Any] = {
        "schema": "soc-actions/1",
        "actor": {
            "troop_ref": None,
            "team_ref": None,
            "commander_ref": None,
        },
        "complete": True,
        "incomplete_reasons": [],
        "diagnostics": {
            "spell_definitions_seen": 0,
            "spell_validation_calls": 0,
            "spell_target_candidate_checks": 0,
            "troop_ability_validation_calls": 0,
            "action_set_ms": 0.0,
        },
        "concrete_count": 0,
        "spell_action_count": 0,
        "count": 0,
        "actions": [],
        "spell_actions": [],
    }
    validate_action_set(raw)
    return BattleActionSet(
        troop_ref=None,
        team_ref=None,
        commander_ref=None,
        actions=(),
        spell_actions=(),
        complete=True,
        incomplete_reasons=(),
        raw=raw,
    )


def _validate_action_set_actor(
    observation: Mapping[str, Any], action_set: BattleActionSet
) -> None:
    turn = cast(Mapping[str, Any], observation["turn"])
    if action_set.team_ref != turn["active_team_ref"] or (
        action_set.troop_ref != turn["active_troop_ref"]
    ):
        raise ProtocolError("action set actor disagrees with its observation")
    if action_set.troop_ref is None:
        if action_set.commander_ref is not None:
            raise ProtocolError("action set without active troop has a commander")
        return
    troops = cast(list[Mapping[str, Any]], observation["troops"])
    active = next(
        (troop for troop in troops if troop["troop_ref"] == action_set.troop_ref),
        None,
    )
    if active is None or active["commander_ref"] != action_set.commander_ref:
        raise ProtocolError("action set commander disagrees with its observation")


def _optional_non_bool_int_field(
    value: Mapping[str, Any], field: str, path: str
) -> int | None:
    raw = _required_field(value, field, path)
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError(f"{path}.{field} must be an integer or null")
    if raw < 0:
        raise ValueError(f"{path}.{field} must be non-negative")
    return int(raw)
