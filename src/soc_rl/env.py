from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any, Callable

from .actions import validate_action, validate_action_set, validate_spell_choice, validate_spell_target_options
from .client import BridgeClient
from .observation import policy_view, state_hash as observation_state_hash, validate_observation
from .protocol import (
    BattleActionSet,
    BattleSnapshot,
    BattleStatus,
    BranchDeterminismResult,
    BranchOutcome,
    SpellResolutionResult,
    SpellTargetOptions,
    StaleActionError,
    StepResult,
)


@dataclass(slots=True)
class ResetResult:
    observation: dict[str, Any]
    info: dict[str, Any]


class LiveBattleEnv:
    """Renderer-safe interface to an already-open Songs of Conquest battle.

    Live mode deliberately has no restore/reset methods. It is the interface used
    for human-visible matches and for attaching to the normal game client.
    """

    def __init__(self, client: BridgeClient) -> None:
        self.client = client

    def ping(self) -> dict[str, Any]:
        return dict(self.client.call("ping"))

    def capabilities(self) -> dict[str, Any]:
        return dict(self.client.call("capabilities"))

    def status(self) -> BattleStatus:
        result = dict(self.client.call("battle.status"))
        actor = result.get("actor") or {}
        return BattleStatus(
            battle_identifier=str(result.get("battle_identifier", "")),
            state_hash=str(result.get("state_hash", "")),
            active=bool(result.get("is_active", False)),
            finalized=bool(result.get("is_finalized", False)),
            current_troop_id=_optional_int(actor.get("troop_id")),
            current_team_id=_optional_int(actor.get("team_id")),
            round=_optional_int(result.get("round")),
            turn=_optional_int(result.get("turn")),
            raw=result,
        )

    def observe(self) -> dict[str, Any]:
        """Return and validate the stable, normalized observation contract."""
        observation = dict(self.client.call("battle.observe"))
        validate_observation(observation)
        return observation

    def policy_observation(self) -> dict[str, Any]:
        """Return the model-facing observation with RPC control metadata removed."""
        return policy_view(self.observe())

    def observe_raw(self) -> dict[str, Any]:
        """Return SoC's authoritative serializer payload for debugging only."""
        return dict(self.client.call("battle.observe_raw"))

    def action_set(self) -> BattleActionSet:
        result = dict(self.client.call("battle.action_set"))
        validate_action_set(result)
        actor = result.get("actor") or {}
        return BattleActionSet(
            state_hash=str(result.get("state_hash", "")),
            troop_id=_optional_int(actor.get("troop_id")),
            team_id=_optional_int(actor.get("team_id")),
            actions=[dict(action) for action in result.get("actions", [])],
            spell_actions=[dict(action) for action in result.get("spell_actions", [])],
            complete=bool(result.get("complete", False)),
            incomplete_reasons=tuple(str(reason) for reason in result.get("incomplete_reasons", [])),
            raw=result,
        )

    def legal_actions(self) -> list[dict[str, Any]]:
        """Concrete immediately executable actions only. Prefer action_set()."""
        return self.action_set().actions

    def spell_target_options(
        self,
        spell_choice: dict[str, Any],
        selected_targets: list[dict[str, int]] | None = None,
        *,
        expected_state_hash: str | None = None,
    ) -> SpellTargetOptions:
        """Return the legal next target anchors for a factorized spell choice."""
        validate_spell_choice(spell_choice)
        selected_targets = list(selected_targets or [])
        payload: dict[str, Any] = {
            "spell_id": int(spell_choice["spell_id"]),
            "selected_targets": selected_targets,
        }
        if expected_state_hash is not None:
            payload["expected_state_hash"] = expected_state_hash
        result = dict(self.client.call("battle.spell_target_options", payload))
        validate_spell_target_options(result)
        return SpellTargetOptions(
            state_hash=str(result.get("state_hash", "")),
            spell_id=int(result.get("spell_id", spell_choice["spell_id"])),
            target_count=int(result.get("target_count", 0)),
            target_index=int(result.get("target_index", len(selected_targets))),
            selected_targets=[dict(p) for p in result.get("selected_targets", [])],
            options=[dict(p) for p in result.get("options", [])],
            complete=bool(result.get("complete", False)),
            can_cast=bool(result.get("can_cast", False)),
            options_complete=bool(result.get("options_complete", False)),
            stale=bool(result.get("stale", False)),
            raw=result,
        )

    def resolve_spell_choice(
        self,
        spell_choice: dict[str, Any],
        *,
        expected_state_hash: str | None = None,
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
        payload: dict[str, Any] = {
            "spell_id": int(spell_choice["spell_id"]),
            "max_nodes": int(max_nodes),
            "max_ms": float(timeout) * 1000.0,
        }
        if expected_state_hash is not None:
            payload["expected_state_hash"] = expected_state_hash
        raw = dict(self.client.call("battle.resolve_spell_choice", payload))
        return _spell_resolution_from_raw(raw, expected_state_hash)

    def try_resolve_spell_action(
        self,
        spell_choice: dict[str, Any],
        *,
        expected_state_hash: str | None = None,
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
                    state_hash=expected_state_hash,
                    incomplete=False,
                    incomplete_reason=None,
                    resolution_exhausted=True,
                    resolution_nodes=nodes,
                    raw=last_raw,
                )
                return None
            nodes += 1
            result = self.spell_target_options(
                spell_choice, prefix, expected_state_hash=expected_state_hash
            )
            last_raw = dict(result.raw)
            if result.stale:
                abort = SpellResolutionResult(
                    action=None,
                    resolved=False,
                    stale_action=True,
                    stale_reason=str(result.raw.get("stale_reason") or "state_hash_changed"),
                    state_hash=result.state_hash or None,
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
                    state_hash=result.state_hash or None,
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
                state_hash=expected_state_hash,
                incomplete=False,
                incomplete_reason="no_legal_target_completion",
                resolution_nodes=nodes,
                raw=last_raw,
            )

        action = {
            "type": "cast_spell",
            "team_id": int(spell_choice["team_id"]),
            "spell_id": int(spell_choice["spell_id"]),
            "spell": spell_choice.get("spell"),
            "targets": selected,
        }
        return SpellResolutionResult(
            action=action,
            resolved=True,
            stale_action=False,
            stale_reason=None,
            state_hash=expected_state_hash,
            incomplete=False,
            incomplete_reason=None,
            resolution_nodes=nodes,
            raw=last_raw,
        )

    def resolve_spell_action(
        self,
        spell_choice: dict[str, Any],
        *,
        expected_state_hash: str | None = None,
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
            expected_state_hash=expected_state_hash,
            choose=choose,
            max_nodes=max_nodes,
            timeout=timeout,
        )
        if result.resolved and result.action is not None:
            return result.action
        if result.stale_action:
            raise StaleActionError(result.stale_reason, result.state_hash)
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
        *,
        expected_state_hash: str | None = None,
        expected_troop_id: int | None = None,
        expected_team_id: int | None = None,
    ) -> StepResult:
        validate_action(action)
        expected: dict[str, Any] = {}
        if expected_state_hash is not None:
            expected["state_hash"] = expected_state_hash
        if expected_troop_id is not None:
            expected["troop_id"] = expected_troop_id
        if expected_team_id is not None:
            expected["team_id"] = expected_team_id

        result = self.client.call(
            "battle.step",
            {"action": action, "expected": expected},
        )
        observation = dict(result["observation"])
        validate_observation(observation)
        return StepResult(
            observation=observation,
            reward=float(result.get("reward", 0.0)),
            terminated=bool(result.get("terminated", False)),
            truncated=bool(result.get("truncated", False)),
            info=dict(result.get("info", {})),
        )

    def wait_until_actionable(
        self,
        *,
        team_id: int | None = None,
        timeout: float = 30.0,
        poll_interval: float = 0.05,
    ) -> BattleStatus:
        """Poll until a live battle has an actor we are allowed to control.

        This never blocks Unity's game thread; polling happens over small RPCs
        from Python. If team_id is None, any current actor is accepted.
        """
        deadline = time.monotonic() + timeout
        last: BattleStatus | None = None
        while time.monotonic() < deadline:
            last = self.status()
            if last.finalized or not last.active:
                return last
            if last.current_troop_id is not None and (
                team_id is None or last.current_team_id == team_id
            ):
                return last
            time.sleep(poll_interval)
        detail = "" if last is None else f" last_status={last.raw!r}"
        raise TimeoutError(f"battle did not become actionable within {timeout:.1f}s.{detail}")


class SimulationBattleEnv(LiveBattleEnv):
    """Public save/restore/branching contract for search-capable environments.

    The current real-game implementation is still attached to the rendered battle;
    an isolated backend will implement this same contract later. Branch helpers are
    deliberately non-mutating: the base state is restored in ``finally`` and the
    temporary snapshot is released even when an action or validator fails.
    """

    simulation_backend = "simulation"
    restore_renderer_safe = False

    def save_state(self, *, include_payload: bool = False) -> BattleSnapshot:
        result = self.client.call("battle.save_state", {"include_payload": include_payload})
        return BattleSnapshot(
            snapshot_id=str(result["snapshot_id"]),
            state_hash=str(result["state_hash"]),
            battle_identifier=(
                str(result["battle_identifier"])
                if result.get("battle_identifier") is not None
                else None
            ),
            payload=result.get("payload"),
        )

    def load_state(self, snapshot_id: str) -> dict[str, Any]:
        observation = dict(self.client.call("battle.load_state", {"snapshot_id": snapshot_id}))
        validate_observation(observation)
        return observation

    def release_state(self, snapshot_id: str) -> bool:
        """Release bridge-side storage for a snapshot.

        Search code can create enormous numbers of transient snapshots. Explicit
        release is part of the contract so long training/search runs do not leak the
        serialized state strings inside the bridge process.
        """

        result = dict(self.client.call("battle.release_state", {"snapshot_id": snapshot_id}))
        return bool(result.get("released", False))

    def simulate_step(
        self,
        snapshot_id: str,
        action: dict[str, Any],
        *,
        expected_troop_id: int | None = None,
        expected_team_id: int | None = None,
        include_debug_state: bool = False,
    ) -> StepResult:
        """Evaluate one action from a stored snapshot without changing the caller state.

        Real-game backends implement this atomically on Unity's main thread: restore
        authoritative state + RNG, execute, capture the successor, then restore the
        live state before returning. This is the primitive search code should use; it
        avoids the frame gap inherent in separate load_state()/step() RPCs.
        """

        validate_action(action)
        expected: dict[str, Any] = {}
        if expected_troop_id is not None:
            expected["troop_id"] = expected_troop_id
        if expected_team_id is not None:
            expected["team_id"] = expected_team_id
        result = dict(
            self.client.call(
                "battle.branch_step",
                {
                    "snapshot_id": snapshot_id,
                    "action": action,
                    "expected": expected,
                    "include_debug_state": bool(include_debug_state),
                },
            )
        )
        step = dict(result["step"])
        observation = dict(step["observation"])
        validate_observation(observation)
        info = dict(step.get("info", {}))
        info["branch_base_restored"] = bool(result.get("base_restored", False))
        info["rng_state_restored"] = bool(result.get("rng_state_restored", False))
        info["presentation_suppressed"] = bool(result.get("presentation_suppressed", False))
        if include_debug_state:
            info["_branch_debug_state"] = result.get("debug_state")
            info["_branch_debug_runtime"] = result.get("debug_runtime")
        return StepResult(
            observation=observation,
            reward=float(step.get("reward", 0.0)),
            terminated=bool(step.get("terminated", False)),
            truncated=bool(step.get("truncated", False)),
            info=info,
        )

    def check_branch_determinism(
        self,
        action: dict[str, Any],
        *,
        repeats: int = 3,
        expected_troop_id: int | None = None,
        expected_team_id: int | None = None,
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
                    expected_troop_id=expected_troop_id,
                    expected_team_id=expected_team_id,
                    include_debug_state=diagnostics,
                )
                successor_hash = observation_state_hash(result.observation)
                semantic_hash = _semantic_observation_hash(result.observation)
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
                    debug_states.append(result.info.get("_branch_debug_state"))
                    runtime = result.info.get("_branch_debug_runtime")
                    runtime_diagnostics.append(dict(runtime) if isinstance(runtime, dict) else {})
                if not result.accepted:
                    reason = result.info.get("stale_reason") or "action rejected"
                    raise RuntimeError(f"branch action was not accepted: {reason}")
                if not result.info.get("branch_base_restored", False):
                    raise RuntimeError("branch backend did not restore its base state")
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
                    restored = self.load_state(snapshot.snapshot_id)
                    current_hash = observation_state_hash(restored)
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


def _semantic_observation_hash(observation: dict[str, Any]) -> str:
    payload = policy_view(observation)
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
    ) -> None:
        super().__init__(client)
        self.simulation_id = str(simulation_id)
        self.creation_info = dict(creation_info or {})
        self._destroyed = False

    @classmethod
    def create_from_live(
        cls,
        client: BridgeClient,
        *,
        simulation_id: str | None = None,
    ) -> "IsolatedSimulationEnv":
        payload: dict[str, Any] = {}
        if simulation_id is not None:
            payload["simulation_id"] = simulation_id
        raw = dict(client.call("battle.sim.create", payload))
        if not raw.get("created", False):
            raise RuntimeError(
                "could not create isolated simulation: "
                + str(raw.get("reason") or "unknown_reason")
            )
        return cls(
            client,
            str(raw["simulation_id"]),
            creation_info=raw,
        )

    @staticmethod
    def list_simulations(client: BridgeClient) -> dict[str, Any]:
        return dict(client.call("battle.sim.list"))

    @staticmethod
    def metrics(client: BridgeClient) -> dict[str, Any]:
        """Return bridge/process resource counters used by qualification tooling."""
        return dict(client.call("battle.sim.metrics"))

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
        raw = dict(
            self.client.call(
                "battle.sim.destroy",
                {"simulation_id": self.simulation_id},
            )
        )
        self._destroyed = bool(raw.get("destroyed", False)) or raw.get("reason") == "not_found"
        return bool(raw.get("destroyed", False))

    def __enter__(self) -> "IsolatedSimulationEnv":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.destroy()

    def status(self) -> BattleStatus:
        result = dict(self._sim_call("status"))
        actor = result.get("actor") or {}
        return BattleStatus(
            battle_identifier=str(result.get("battle_identifier", "")),
            state_hash=str(result.get("state_hash", "")),
            active=bool(result.get("is_active", False)),
            finalized=bool(result.get("is_finalized", False)),
            current_troop_id=_optional_int(actor.get("troop_id")),
            current_team_id=_optional_int(actor.get("team_id")),
            round=_optional_int(result.get("round")),
            turn=_optional_int(result.get("turn")),
            raw=result,
        )

    def observe(self) -> dict[str, Any]:
        observation = dict(self._sim_call("observe"))
        validate_observation(observation)
        return observation

    def observe_raw(self) -> dict[str, Any]:
        return dict(self._sim_call("observe_raw"))

    def drift_diagnostics(self) -> dict[str, Any]:
        """Return bounded-debug inputs for the most recent simulation step.

        This is a development diagnostic, not a policy-facing API. The bridge keeps
        the exact raw state at the point sim.step returned so we can distinguish
        serializer/runtime drift from a genuinely different tactical position.
        """
        return dict(self._sim_call("drift_diagnostics"))

    def action_set(self) -> BattleActionSet:
        result = dict(self._sim_call("action_set"))
        validate_action_set(result)
        actor = result.get("actor") or {}
        return BattleActionSet(
            state_hash=str(result.get("state_hash", "")),
            troop_id=_optional_int(actor.get("troop_id")),
            team_id=_optional_int(actor.get("team_id")),
            actions=[dict(action) for action in result.get("actions", [])],
            spell_actions=[dict(action) for action in result.get("spell_actions", [])],
            complete=bool(result.get("complete", False)),
            incomplete_reasons=tuple(str(reason) for reason in result.get("incomplete_reasons", [])),
            raw=result,
        )

    def spell_target_options(
        self,
        spell_choice: dict[str, Any],
        selected_targets: list[dict[str, int]] | None = None,
        *,
        expected_state_hash: str | None = None,
    ) -> SpellTargetOptions:
        validate_spell_choice(spell_choice)
        payload: dict[str, Any] = {
            "spell_id": int(spell_choice["spell_id"]),
            "selected_targets": list(selected_targets or []),
        }
        if expected_state_hash is not None:
            payload["expected_state_hash"] = expected_state_hash
        result = dict(self._sim_call("spell_target_options", payload))
        validate_spell_target_options(result)
        return SpellTargetOptions(
            state_hash=str(result.get("state_hash", "")),
            spell_id=int(result.get("spell_id", spell_choice["spell_id"])),
            target_count=int(result.get("target_count", 0)),
            target_index=int(result.get("target_index", len(selected_targets or []))),
            selected_targets=[dict(p) for p in result.get("selected_targets", [])],
            options=[dict(p) for p in result.get("options", [])],
            complete=bool(result.get("complete", False)),
            can_cast=bool(result.get("can_cast", False)),
            options_complete=bool(result.get("options_complete", False)),
            stale=bool(result.get("stale", False)),
            raw=result,
        )

    def resolve_spell_choice(
        self,
        spell_choice: dict[str, Any],
        *,
        expected_state_hash: str | None = None,
        max_nodes: int = 4096,
        timeout: float = 1.5,
    ) -> SpellResolutionResult:
        validate_spell_choice(spell_choice)
        payload: dict[str, Any] = {
            "spell_id": int(spell_choice["spell_id"]),
            "max_nodes": int(max_nodes),
            "max_ms": float(timeout) * 1000.0,
        }
        if expected_state_hash is not None:
            payload["expected_state_hash"] = expected_state_hash
        raw = dict(self._sim_call("resolve_spell_choice", payload))
        return _spell_resolution_from_raw(raw, expected_state_hash)

    def step(
        self,
        action: dict[str, Any],
        *,
        expected_state_hash: str | None = None,
        expected_troop_id: int | None = None,
        expected_team_id: int | None = None,
    ) -> StepResult:
        validate_action(action)
        expected: dict[str, Any] = {}
        if expected_state_hash is not None:
            expected["state_hash"] = expected_state_hash
        if expected_troop_id is not None:
            expected["troop_id"] = expected_troop_id
        if expected_team_id is not None:
            expected["team_id"] = expected_team_id
        result = dict(self._sim_call("step", {"action": action, "expected": expected}))
        observation = dict(result["observation"])
        validate_observation(observation)
        return StepResult(
            observation=observation,
            reward=float(result.get("reward", 0.0)),
            terminated=bool(result.get("terminated", False)),
            truncated=bool(result.get("truncated", False)),
            info=dict(result.get("info", {})),
        )

    def save_state(self, *, include_payload: bool = False) -> BattleSnapshot:
        result = dict(self._sim_call("save_state", {"include_payload": include_payload}))
        return BattleSnapshot(
            snapshot_id=str(result["snapshot_id"]),
            state_hash=str(result["state_hash"]),
            battle_identifier=str(result.get("battle_identifier") or ""),
            payload=result.get("payload"),
        )

    def load_state(self, snapshot_id: str) -> dict[str, Any]:
        observation = dict(self._sim_call("load_state", {"snapshot_id": snapshot_id}))
        validate_observation(observation)
        return observation

    def release_state(self, snapshot_id: str) -> bool:
        result = dict(self._sim_call("release_state", {"snapshot_id": snapshot_id}))
        return bool(result.get("released", False))

    def simulate_step(
        self,
        snapshot_id: str,
        action: dict[str, Any],
        *,
        expected_troop_id: int | None = None,
        expected_team_id: int | None = None,
        include_debug_state: bool = False,
    ) -> StepResult:
        validate_action(action)
        expected: dict[str, Any] = {}
        if expected_troop_id is not None:
            expected["troop_id"] = expected_troop_id
        if expected_team_id is not None:
            expected["team_id"] = expected_team_id
        result = dict(
            self._sim_call(
                "branch_step",
                {
                    "snapshot_id": snapshot_id,
                    "action": action,
                    "expected": expected,
                    "include_debug_state": bool(include_debug_state),
                },
            )
        )
        step = dict(result["step"])
        observation = dict(step["observation"])
        validate_observation(observation)
        info = dict(step.get("info", {}))
        info["branch_base_restored"] = bool(result.get("base_restored", False))
        info["rng_state_restored"] = bool(result.get("rng_state_restored", False))
        info["presentation_suppressed"] = True
        info["source_live_unchanged"] = bool(result.get("source_live_unchanged", False))
        if include_debug_state:
            info["_branch_debug_state"] = result.get("debug_state")
            info["_branch_debug_runtime"] = result.get("debug_runtime")
        return StepResult(
            observation=observation,
            reward=float(step.get("reward", 0.0)),
            terminated=bool(step.get("terminated", False)),
            truncated=bool(step.get("truncated", False)),
            info=info,
        )


class AttachedSimulationEnv(SimulationBattleEnv):
    """Development simulation backed by the attached rendered battle.

    Restore is logically deterministic but does not rebuild all presentation state.
    Use this for explicit diagnostic branch tests only. CombatGod Think will target
    a future isolated ``SimulationBattleEnv`` backend with the same public methods.
    """

    simulation_backend = "attached-state-restore"
    restore_renderer_safe = False


class BattleEnv(AttachedSimulationEnv):
    """Backward-compatible v0.x environment.

    New code should choose LiveBattleEnv or a SimulationBattleEnv explicitly.
    """

    def reset(self, *, seed: int | None = None, scenario: dict[str, Any] | None = None) -> ResetResult:
        result = self.client.call(
            "battle.reset",
            {"seed": seed, "scenario": scenario or {}},
        )
        observation = dict(result["observation"])
        validate_observation(observation)
        return ResetResult(
            observation=observation,
            info=dict(result.get("info", {})),
        )



def _spell_resolution_from_raw(
    raw: dict[str, Any], fallback_state_hash: str | None = None
) -> SpellResolutionResult:
    action = raw.get("action")
    if action is not None:
        action = dict(action)
        validate_action(action)
    return SpellResolutionResult(
        action=action,
        resolved=bool(raw.get("resolved", False)),
        stale_action=bool(raw.get("stale_action", False)),
        stale_reason=(str(raw["stale_reason"]) if raw.get("stale_reason") is not None else None),
        state_hash=(str(raw["state_hash"]) if raw.get("state_hash") else fallback_state_hash),
        incomplete=bool(raw.get("incomplete", False)),
        incomplete_reason=(
            str(raw["incomplete_reason"])
            if raw.get("incomplete_reason") is not None
            else None
        ),
        resolution_exhausted=bool(raw.get("resolution_exhausted", False)),
        resolution_nodes=int(raw.get("resolution_nodes", 0)),
        raw=raw,
    )

def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    return int(value)
