"""Architecture-neutral benchmark manifests and policy-safe execution.

Benchmark suites name logical agent slots, public policy seeds, immutable fixture
descriptors, exact engine seeds, and attacker/defender assignments.  They deliberately
do not define an observation encoder, action index, reward function, model, or search
algorithm.

The trusted outcome path always routes per-match policies through
:class:`soc_rl.agents.EpisodeRunner`.  Fixture descriptors and their hidden RNG
seeds remain on the match-factory side of that boundary and are never passed to a
``BenchmarkPolicyFactory``, ``DecisionAgent``, or ``TargetSelector``.  The policy
factory request intentionally contains no suite, match, fixture, slot, role, or
team-reference join key either.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from ._agent_boundary import _agent_error_boundary, _invoke_agent_callback
from .agents import DecisionAgent, EpisodeRecord, EpisodeRunner, TargetSelector
from .battle_role import BattleRole, BattleRoleBijection
from .evaluation import ComponentMetadata, RunMetadata
from .fixtures import (
    FIXTURE_SCHEMA,
    fixture_descriptor_digest,
    validate_fixture_descriptor,
)

BENCHMARK_SUITE_SCHEMA = "soc-benchmark-suite/1"
BENCHMARK_RUN_SCHEMA = "soc-benchmark-run/2"
BENCHMARK_EXECUTION_RECEIPT_SCHEMA = "soc-benchmark-execution-receipt/2"
BENCHMARK_POLICY_REQUEST_SCHEMA = "soc-benchmark-policy-request/1"

# This is deliberately literal rather than assembled from imported current-schema
# constants. A future runtime contract bump must introduce a new benchmark-run
# compatibility entry; it must not silently reinterpret stored run/2 artifacts.
_BENCHMARK_RUN_COMPATIBILITY = MappingProxyType(
    {
        BENCHMARK_RUN_SCHEMA: MappingProxyType(
            {
                "action": "soc-actions/1",
                "agent_episode": "soc-agent-episode/1",
                "agent_transition": "soc-agent-transition/1",
                "benchmark_execution_receipt": BENCHMARK_EXECUTION_RECEIPT_SCHEMA,
                "benchmark_policy_request": BENCHMARK_POLICY_REQUEST_SCHEMA,
                "benchmark_run": BENCHMARK_RUN_SCHEMA,
                "benchmark_suite": BENCHMARK_SUITE_SCHEMA,
                "fixture": "soc-battle-fixture/1",
                "legal_actions": "soc-agent-legal-actions/1",
                "legal_targets": "soc-agent-legal-targets/1",
                "observation": "soc-agent-observation/2",
                "opaque_battle_identity": "soc-opaque-battle-identity/1",
                "protocol": "soc-rl/0.1",
                "run_metadata": "soc-run-metadata/1",
                "sanitized_transition": "soc-sanitized-transition-outcome/3",
            }
        )
    }
)

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_SIDES: tuple[BattleRole, BattleRole] = ("attacker", "defender")
_CONTENT_PROFILES = frozenset({"Demo", "Releasable", "Unfinished", "Experimental"})
_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_EPISODE_STOP_REASONS = frozenset(
    {
        "terminated",
        "truncated",
        "step_limit",
        "stale_limit",
        "incomplete_action_set",
        "incomplete_spell_targets",
        "no_legal_decision",
        "no_legal_spell_target",
        "unassigned_agent",
        "unassigned_target_selector",
    }
)
_NOT_COMPLETED_REASONS = frozenset(
    {*_EPISODE_STOP_REASONS - {"terminated"}, "terminal_not_finalized"}
)


@dataclass(frozen=True, slots=True)
class BenchmarkPolicyRequest:
    """Closed policy initialization supplied to one per-match factory.

    The selected assignment already determines which factory is called.  Supplying
    scheduling metadata here would let policy code join a public exact-replay suite
    to its hidden engine RNG schedule.  Consequently the request carries only the
    independent, slot-scoped policy seed; no fixture identifier, suite/match key,
    role, team reference, engine seed, runtime receipt, state hash, or other
    engine-side value is present.
    """

    policy_seed: int
    schema: str = BENCHMARK_POLICY_REQUEST_SCHEMA

    def __post_init__(self) -> None:
        _expect(self.schema, BENCHMARK_POLICY_REQUEST_SCHEMA, "policy_request.schema")
        _int64(self.policy_seed, "policy_request.policy_seed")


@dataclass(slots=True)
class BenchmarkPolicySession:
    """One explicitly owned policy instance scoped to exactly one match."""

    agent: DecisionAgent
    target_selector: TargetSelector | None
    close_callback: Callable[[], None] = field(repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        if not callable(getattr(self.agent, "select_action", None)):
            raise TypeError("policy_session.agent.select_action must be callable")
        if self.target_selector is not None and not callable(
            getattr(self.target_selector, "select_target", None)
        ):
            raise TypeError(
                "policy_session.target_selector.select_target must be callable or None"
            )
        if not callable(self.close_callback):
            raise TypeError("policy_session.close_callback must be callable")

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        self.close_callback()
        self._closed = True


@runtime_checkable
class BenchmarkPolicyFactory(Protocol):
    """Create a fresh owned policy from public scheduling metadata only."""

    def open_policy(
        self, request: BenchmarkPolicyRequest
    ) -> BenchmarkPolicySession: ...


@dataclass(frozen=True, slots=True)
class BenchmarkAgentAssignment:
    """One logical slot's policy factory and immutable public provenance."""

    component: ComponentMetadata
    configuration_sha256: str
    factory: BenchmarkPolicyFactory

    def __post_init__(self) -> None:
        if not isinstance(self.component, ComponentMetadata):
            raise TypeError("assignment.component must be ComponentMetadata")
        _sha256(self.configuration_sha256, "assignment.configuration_sha256")
        if not callable(getattr(self.factory, "open_policy", None)):
            raise TypeError("assignment.factory.open_policy must be callable")


@dataclass(frozen=True, slots=True)
class BenchmarkMatchRequest:
    """Engine-side input given only to the injected match factory."""

    suite_id: str
    match_id: str
    fixture_descriptor: Mapping[str, Any]
    fixture_descriptor_sha256: str
    battle_rng_seed: int
    unity_rng_seed: int

    def __post_init__(self) -> None:
        _identifier(self.suite_id, "match_request.suite_id")
        _identifier(self.match_id, "match_request.match_id")
        descriptor = deepcopy(
            dict(_mapping(self.fixture_descriptor, "match_request.fixture_descriptor"))
        )
        validate_fixture_descriptor(descriptor)
        digest = fixture_descriptor_digest(descriptor)
        if self.fixture_descriptor_sha256 != digest:
            raise ValueError(
                "match_request.fixture_descriptor_sha256 does not match descriptor"
            )
        _int32(self.battle_rng_seed, "match_request.battle_rng_seed")
        _int32(self.unity_rng_seed, "match_request.unity_rng_seed")
        execution = descriptor["execution"]
        if self.battle_rng_seed != execution["battle_rng_seed"]:
            raise ValueError("match request battle RNG seed disagrees with fixture")
        if self.unity_rng_seed != execution["unity_rng_seed"]:
            raise ValueError("match request Unity RNG seed disagrees with fixture")
        object.__setattr__(self, "fixture_descriptor", descriptor)


@dataclass(frozen=True, slots=True)
class BenchmarkExecutionReceipt:
    """Closed engine attestation for the battle that was actually opened.

    The receipt is diagnostic provenance.  It does not claim real-game
    qualification, fair stochastic branching, or competitive search readiness.
    """

    suite_id: str
    match_id: str
    fixture_id: str
    fixture_descriptor_sha256: str
    battle_rng_seed: int
    unity_rng_seed: int
    rng_semantics: str
    runtime: Mapping[str, str]
    execution_backend: str
    backend_component: ComponentMetadata
    server_only: bool
    renderer_created: bool
    role_bindings: BattleRoleBijection
    setup_applied: Mapping[str, str]
    schema: str = BENCHMARK_EXECUTION_RECEIPT_SCHEMA

    def __post_init__(self) -> None:
        _expect(
            self.schema,
            BENCHMARK_EXECUTION_RECEIPT_SCHEMA,
            "execution_receipt.schema",
        )
        _identifier(self.suite_id, "execution_receipt.suite_id")
        _identifier(self.match_id, "execution_receipt.match_id")
        _fixture_identifier(self.fixture_id, "execution_receipt.fixture_id")
        _sha256(
            self.fixture_descriptor_sha256,
            "execution_receipt.fixture_descriptor_sha256",
        )
        _int32(self.battle_rng_seed, "execution_receipt.battle_rng_seed")
        _int32(self.unity_rng_seed, "execution_receipt.unity_rng_seed")
        _expect(
            self.rng_semantics,
            "fixed_hidden_rng_exact_replay",
            "execution_receipt.rng_semantics",
        )
        runtime = dict(_mapping(self.runtime, "execution_receipt.runtime"))
        _exact_keys(
            runtime,
            {"game_version", "unity_version", "runtime_platform", "content_profile"},
            "execution_receipt.runtime",
        )
        for name, value in runtime.items():
            _string(value, f"execution_receipt.runtime.{name}")
        if runtime["content_profile"] not in _CONTENT_PROFILES:
            raise ValueError("execution_receipt.runtime.content_profile is unsupported")
        _expect(
            self.execution_backend,
            "isolated_server_only",
            "execution_receipt.execution_backend",
        )
        if not isinstance(self.backend_component, ComponentMetadata):
            raise TypeError(
                "execution_receipt.backend_component must be ComponentMetadata"
            )
        if self.server_only is not True:
            raise ValueError("execution_receipt.server_only must be true")
        if self.renderer_created is not False:
            raise ValueError("execution_receipt.renderer_created must be false")
        if not isinstance(self.role_bindings, BattleRoleBijection):
            raise TypeError(
                "execution_receipt.role_bindings must be a BattleRoleBijection"
            )
        setup = dict(_mapping(self.setup_applied, "execution_receipt.setup_applied"))
        _exact_keys(
            setup,
            {"ready_state", "initial_essence", "built_in_ai", "debug_cheats"},
            "execution_receipt.setup_applied",
        )
        for name, value in setup.items():
            _string(value, f"execution_receipt.setup_applied.{name}")
        expected_setup = {
            "ready_state": "first_decision",
            "initial_essence": "normal_battle_generation",
            "built_in_ai": "disabled",
            "debug_cheats": "forbidden",
        }
        if setup != expected_setup:
            raise ValueError(
                "execution_receipt.setup_applied disagrees with receipt schema"
            )
        object.__setattr__(self, "runtime", MappingProxyType(runtime))
        object.__setattr__(self, "setup_applied", MappingProxyType(setup))

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> BenchmarkExecutionReceipt:
        raw = _mapping(value, "execution_receipt")
        _exact_keys(
            raw,
            {
                "schema",
                "suite_id",
                "match_id",
                "fixture_id",
                "fixture_descriptor_sha256",
                "battle_rng_seed",
                "unity_rng_seed",
                "rng_semantics",
                "runtime",
                "execution_backend",
                "backend_component",
                "server_only",
                "renderer_created",
                "role_bindings",
                "setup_applied",
            },
            "execution_receipt",
        )
        backend = _component_metadata(
            raw["backend_component"], "execution_receipt.backend_component"
        )
        return cls(
            schema=raw["schema"],
            suite_id=raw["suite_id"],
            match_id=raw["match_id"],
            fixture_id=raw["fixture_id"],
            fixture_descriptor_sha256=raw["fixture_descriptor_sha256"],
            battle_rng_seed=raw["battle_rng_seed"],
            unity_rng_seed=raw["unity_rng_seed"],
            rng_semantics=raw["rng_semantics"],
            runtime=raw["runtime"],
            execution_backend=raw["execution_backend"],
            backend_component=backend,
            server_only=raw["server_only"],
            renderer_created=raw["renderer_created"],
            role_bindings=BattleRoleBijection.from_mapping(raw["role_bindings"]),
            setup_applied=raw["setup_applied"],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "suite_id": self.suite_id,
            "match_id": self.match_id,
            "fixture_id": self.fixture_id,
            "fixture_descriptor_sha256": self.fixture_descriptor_sha256,
            "battle_rng_seed": self.battle_rng_seed,
            "unity_rng_seed": self.unity_rng_seed,
            "rng_semantics": self.rng_semantics,
            "runtime": dict(self.runtime),
            "execution_backend": self.execution_backend,
            "backend_component": self.backend_component.to_dict(),
            "server_only": self.server_only,
            "renderer_created": self.renderer_created,
            "role_bindings": {
                "attacker": self.role_bindings.attacker_team_ref,
                "defender": self.role_bindings.defender_team_ref,
            },
            "setup_applied": dict(self.setup_applied),
        }


@dataclass(slots=True)
class BenchmarkMatchSession:
    """Owned low-level battle session returned by a ``BenchmarkMatchFactory``.

    The runner always calls :meth:`close` in a ``finally`` block after a successful
    ``open_match``.  ``close`` is idempotent so nested ownership guards cannot
    accidentally release the same simulation twice.
    """

    environment: Any
    role_bindings: BattleRoleBijection
    receipt: BenchmarkExecutionReceipt
    close_callback: Callable[[], None] = field(repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.role_bindings, BattleRoleBijection):
            raise TypeError("session.role_bindings must be a BattleRoleBijection")
        if not isinstance(self.receipt, BenchmarkExecutionReceipt):
            raise TypeError("session.receipt must be BenchmarkExecutionReceipt")
        if self.receipt.role_bindings != self.role_bindings:
            raise ValueError("session role bindings disagree with receipt")
        if not callable(self.close_callback):
            raise TypeError("session.close_callback must be callable")

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        self.close_callback()
        # A failed callback may have left the owned runtime resource alive.  Keep
        # the session retryable and transfer the closed state only after success.
        self._closed = True


@runtime_checkable
class BenchmarkMatchFactory(Protocol):
    """Create one isolated, explicitly owned battle from engine-only metadata."""

    component: ComponentMetadata

    def open_match(self, request: BenchmarkMatchRequest) -> BenchmarkMatchSession: ...


class BenchmarkCleanupError(RuntimeError):
    """Cleanup failed while the runner retains an owned retryable session."""

    def __init__(
        self,
        session: BenchmarkMatchSession | BenchmarkPolicySession,
        cause: BaseException,
    ) -> None:
        if not isinstance(session, (BenchmarkMatchSession, BenchmarkPolicySession)):
            raise TypeError("cleanup error requires an owned benchmark session")
        if session.closed:
            raise ValueError("cleanup error cannot retain an already-closed session")
        if not isinstance(cause, BaseException):
            raise TypeError("cleanup error cause must be an exception")
        self.session = session
        self.cleanup_cause = cause
        self.resource_kind = (
            "match" if isinstance(session, BenchmarkMatchSession) else "policy"
        )
        super().__init__(f"benchmark {self.resource_kind} cleanup failed: {cause}")

    def retry_cleanup(self) -> None:
        """Retry the owned session's idempotent cleanup callback."""

        self.session.close()


class BenchmarkRunner:
    """Execute a validated suite without imposing a learning architecture.

    Runtime battle construction and per-match policy creation are dependencies.
    Outcome-bearing execution itself is fixed to CombatGod's policy-safe
    :class:`EpisodeRunner`.
    """

    def __init__(
        self,
        suite: Mapping[str, Any],
        *,
        fixture_descriptors: Mapping[str, Mapping[str, Any]],
        match_factory: BenchmarkMatchFactory,
        assignments: Mapping[str, BenchmarkAgentAssignment],
        metadata: RunMetadata | Mapping[str, Any],
    ) -> None:
        validate_benchmark_suite(suite)
        self._suite = deepcopy(dict(suite))
        if not callable(getattr(match_factory, "open_match", None)):
            raise TypeError("match_factory.open_match must be callable")
        match_factory_component = getattr(match_factory, "component", None)
        if not isinstance(match_factory_component, ComponentMetadata):
            raise TypeError("match_factory.component must be ComponentMetadata")
        self._match_factory = match_factory
        self._match_factory_component = _component_metadata(
            match_factory_component.to_dict(), "match_factory.component"
        )
        self._metadata = _run_metadata(metadata)
        _validate_metadata_contract_overlap(
            self._metadata.to_dict(), benchmark_contract_versions()
        )
        self._assignments = _assignments(assignments, self._suite["agent_slots"])
        # Keep strong references so a factory cannot silently recycle a stateful
        # agent or selector across matches or repeated runs of this runner.
        self._seen_policy_objects: list[object] = []
        self._fixtures = _resolve_fixtures(self._suite["fixtures"], fixture_descriptors)

        for fixture_id, descriptor in self._fixtures.items():
            runtime = descriptor["runtime"]
            if runtime["game_version"] != self._metadata.game.version:
                raise ValueError(
                    f"fixture {fixture_id!r} game_version disagrees with run metadata"
                )
            if runtime["unity_version"] != self._metadata.game.unity_version:
                raise ValueError(
                    f"fixture {fixture_id!r} unity_version disagrees with run metadata"
                )

        # Seed redundancy is deliberate: the suite makes seeds reviewable while
        # the descriptor digest makes them immutable.  Refuse either disagreement.
        for match in self._suite["matches"]:
            descriptor = self._fixtures[match["fixture_id"]]
            execution = descriptor["execution"]
            if match["seeds"]["battle_rng_seed"] != execution["battle_rng_seed"]:
                raise ValueError(
                    f"match {match['match_id']!r} battle_rng_seed disagrees with "
                    "its fixture descriptor"
                )
            if match["seeds"]["unity_rng_seed"] != execution["unity_rng_seed"]:
                raise ValueError(
                    f"match {match['match_id']!r} unity_rng_seed disagrees with "
                    "its fixture descriptor"
                )

    @_agent_error_boundary
    def run(self) -> dict[str, Any]:
        match_records: list[dict[str, Any]] = []
        limits = self._suite["episode_limits"]
        for match in self._suite["matches"]:
            fixture = self._fixtures[match["fixture_id"]]
            seeds = match["seeds"]
            request = BenchmarkMatchRequest(
                suite_id=self._suite["suite_id"],
                match_id=match["match_id"],
                fixture_descriptor=fixture,
                fixture_descriptor_sha256=fixture_descriptor_digest(fixture),
                battle_rng_seed=seeds["battle_rng_seed"],
                unity_rng_seed=seeds["unity_rng_seed"],
            )
            session = self._match_factory.open_match(request)
            if not isinstance(session, BenchmarkMatchSession):
                raise TypeError(
                    "match_factory.open_match must return BenchmarkMatchSession"
                )
            owned_sessions: list[BenchmarkMatchSession | BenchmarkPolicySession] = [
                session
            ]
            try:
                _validate_returned_match_request(
                    request,
                    suite_id=self._suite["suite_id"],
                    match=match,
                    fixture=fixture,
                )
                _validate_execution_receipt(
                    session.receipt,
                    request=request,
                    session=session,
                    metadata=self._metadata,
                )
                record = self._execute_owned_match(
                    match, session, limits, owned_sessions
                )
            except BaseException as execution_error:
                cleanup_errors = _close_owned_sessions(owned_sessions)
                if cleanup_errors:
                    raise BaseExceptionGroup(
                        "benchmark execution and owned cleanup failed",
                        [execution_error, *cleanup_errors],
                    ) from None
                raise
            else:
                cleanup_errors = _close_owned_sessions(owned_sessions)
                if len(cleanup_errors) == 1:
                    raise cleanup_errors[0] from cleanup_errors[0].cleanup_cause
                if cleanup_errors:
                    raise BaseExceptionGroup(
                        "multiple benchmark owned cleanups failed", cleanup_errors
                    )
                match_records.append(record)

        complete = all(record["status"] == "completed" for record in match_records)
        report = {
            "schema": BENCHMARK_RUN_SCHEMA,
            "run_id": self._metadata.run_id,
            "suite": {
                "schema": BENCHMARK_SUITE_SCHEMA,
                "suite_id": self._suite["suite_id"],
                "digest_sha256": benchmark_suite_digest(self._suite),
            },
            "provenance": {
                "run_metadata": self._metadata.to_dict(),
                "contracts": benchmark_contract_versions(),
                "match_factory": self._match_factory_component.to_dict(),
                "agents": [
                    {
                        "slot": slot,
                        "component": self._assignments[slot].component.to_dict(),
                        "configuration_sha256": self._assignments[
                            slot
                        ].configuration_sha256,
                        "policy_seed": self._suite["policy_seeds"][slot],
                    }
                    for slot in self._suite["agent_slots"]
                ],
                # Execution of a benchmark is not platform qualification and exact
                # fixture RNG is not fair stochastic search evidence.
                "qualification": {
                    "real_game_qualified": False,
                    "competitive_search_ready": False,
                },
            },
            "complete": complete,
            "matches": match_records,
            "summary": _summary(match_records, self._suite["agent_slots"])
            if complete
            else None,
        }
        validate_benchmark_run_report(report, suite=self._suite)
        return report

    def _execute_owned_match(
        self,
        match: Mapping[str, Any],
        session: BenchmarkMatchSession,
        limits: Mapping[str, int],
        owned_sessions: list[BenchmarkMatchSession | BenchmarkPolicySession],
    ) -> dict[str, Any]:
        policy_sessions: dict[BattleRole, BenchmarkPolicySession] = {}
        for role in _SIDES:
            slot = match["sides"][role]
            assignment = self._assignments[slot]
            policy_request = BenchmarkPolicyRequest(
                policy_seed=self._suite["policy_seeds"][slot],
            )
            policy_session = _invoke_agent_callback(
                "benchmark_policy_factory",
                assignment.factory.open_policy,
                policy_request,
            )
            if not isinstance(policy_session, BenchmarkPolicySession):
                raise TypeError(
                    "policy_factory.open_policy must return BenchmarkPolicySession"
                )
            if policy_session.closed:
                raise ValueError("policy_factory returned an already-closed session")
            if any(policy_session is owned for owned in owned_sessions):
                raise ValueError("policy_factory returned a session already owned")
            owned_sessions.append(policy_session)
            policy_objects: list[object] = [policy_session.agent]
            selector_object: object | None = policy_session.target_selector
            if selector_object is not None and all(
                selector_object is not item for item in policy_objects
            ):
                policy_objects.append(selector_object)
            if any(
                candidate is seen
                for candidate in policy_objects
                for seen in self._seen_policy_objects
            ):
                raise ValueError(
                    "policy_factory reused an agent or target selector across sessions"
                )
            self._seen_policy_objects.extend(policy_objects)
            policy_sessions[role] = policy_session

        executor = EpisodeRunner(
            session.environment,
            agents={
                role: policy_session.agent
                for role, policy_session in policy_sessions.items()
            },
            target_selectors={
                role: policy_session.target_selector
                for role, policy_session in policy_sessions.items()
                if policy_session.target_selector is not None
            },
            step_limit=limits["step_limit"],
            stale_limit=limits["stale_limit"],
        )
        episode = executor.run()
        if not isinstance(episode, EpisodeRecord):
            raise TypeError("EpisodeRunner must return EpisodeRecord")
        return _match_record(
            match,
            episode,
            role_bindings=session.role_bindings,
            execution_receipt=session.receipt,
        )


def benchmark_contract_versions() -> dict[str, str]:
    """Return the immutable compatibility matrix entry for run schema 2."""

    return dict(_BENCHMARK_RUN_COMPATIBILITY[BENCHMARK_RUN_SCHEMA])


def validate_benchmark_suite(value: Any) -> None:
    """Validate the closed ``soc-benchmark-suite/1`` JSON contract."""

    root = _mapping(value, "suite")
    _exact_keys(
        root,
        {
            "schema",
            "suite_id",
            "agent_slots",
            "policy_seeds",
            "fixtures",
            "matches",
            "episode_limits",
        },
        "suite",
    )
    _expect(root["schema"], BENCHMARK_SUITE_SCHEMA, "suite.schema")
    _identifier(root["suite_id"], "suite.suite_id")

    raw_slots = _list(root["agent_slots"], "suite.agent_slots")
    slots = [
        _identifier(slot, f"suite.agent_slots[{index}]")
        for index, slot in enumerate(raw_slots)
    ]
    if len(slots) < 2:
        raise ValueError("suite.agent_slots must contain at least two slots")
    _sorted_unique(slots, "suite.agent_slots")
    slot_set = set(slots)

    policy_seeds = _mapping(root["policy_seeds"], "suite.policy_seeds")
    _exact_keys(policy_seeds, slot_set, "suite.policy_seeds")
    for slot in slots:
        _int64(policy_seeds[slot], f"suite.policy_seeds[{slot!r}]")

    raw_fixtures = _list(root["fixtures"], "suite.fixtures")
    if not raw_fixtures:
        raise ValueError("suite.fixtures must not be empty")
    fixture_ids: list[str] = []
    for index, fixture_value in enumerate(raw_fixtures):
        path = f"suite.fixtures[{index}]"
        fixture = _mapping(fixture_value, path)
        _exact_keys(
            fixture,
            {"schema", "fixture_id", "descriptor_sha256"},
            path,
        )
        _expect(fixture["schema"], FIXTURE_SCHEMA, f"{path}.schema")
        fixture_ids.append(
            _fixture_identifier(fixture["fixture_id"], f"{path}.fixture_id")
        )
        _sha256(fixture["descriptor_sha256"], f"{path}.descriptor_sha256")
    _sorted_unique(fixture_ids, "suite.fixtures fixture_id values")
    fixture_id_set = set(fixture_ids)

    raw_matches = _list(root["matches"], "suite.matches")
    if not raw_matches:
        raise ValueError("suite.matches must not be empty")
    match_ids: list[str] = []
    used_fixtures: set[str] = set()
    for index, match_value in enumerate(raw_matches):
        path = f"suite.matches[{index}]"
        match = _mapping(match_value, path)
        _exact_keys(match, {"match_id", "fixture_id", "seeds", "sides"}, path)
        match_ids.append(_identifier(match["match_id"], f"{path}.match_id"))
        fixture_id = _fixture_identifier(match["fixture_id"], f"{path}.fixture_id")
        if fixture_id not in fixture_id_set:
            raise ValueError(f"{path}.fixture_id references an unknown fixture")
        used_fixtures.add(fixture_id)
        seeds = _mapping(match["seeds"], f"{path}.seeds")
        _exact_keys(seeds, {"battle_rng_seed", "unity_rng_seed"}, f"{path}.seeds")
        _int32(seeds["battle_rng_seed"], f"{path}.seeds.battle_rng_seed")
        _int32(seeds["unity_rng_seed"], f"{path}.seeds.unity_rng_seed")
        sides = _mapping(match["sides"], f"{path}.sides")
        _exact_keys(sides, set(_SIDES), f"{path}.sides")
        attacker = _identifier(sides["attacker"], f"{path}.sides.attacker")
        defender = _identifier(sides["defender"], f"{path}.sides.defender")
        if attacker not in slot_set or defender not in slot_set:
            raise ValueError(f"{path}.sides references an unknown agent slot")
        if attacker == defender:
            raise ValueError(f"{path}.sides must assign different agent slots")
    _sorted_unique(match_ids, "suite.matches match_id values")
    if used_fixtures != fixture_id_set:
        unused = sorted(fixture_id_set - used_fixtures)
        raise ValueError(f"suite.fixtures contains unused descriptors: {unused!r}")

    limits = _mapping(root["episode_limits"], "suite.episode_limits")
    _exact_keys(limits, {"step_limit", "stale_limit"}, "suite.episode_limits")
    _positive_int(limits["step_limit"], "suite.episode_limits.step_limit")
    _nonnegative_int(limits["stale_limit"], "suite.episode_limits.stale_limit")


def benchmark_suite_digest(value: Any) -> str:
    validate_benchmark_suite(value)
    return _canonical_digest(value)


def load_benchmark_suite(path: str | Path) -> dict[str, Any]:
    result = _load_json(path, "benchmark suite")
    validate_benchmark_suite(result)
    return result


def benchmark_run_digest(value: Any) -> str:
    validate_benchmark_run_report(value)
    return _canonical_digest(value)


def load_benchmark_run_report(path: str | Path) -> dict[str, Any]:
    result = _load_json(path, "benchmark run report")
    validate_benchmark_run_report(result)
    return result


def validate_benchmark_run_report(
    value: Any,
    *,
    suite: Mapping[str, Any] | None = None,
) -> None:
    """Validate a result report and optionally bind it to its suite manifest."""

    root = _mapping(value, "benchmark_run")
    _exact_keys(
        root,
        {"schema", "run_id", "suite", "provenance", "complete", "matches", "summary"},
        "benchmark_run",
    )
    _expect(root["schema"], BENCHMARK_RUN_SCHEMA, "benchmark_run.schema")
    run_id = _string(root["run_id"], "benchmark_run.run_id")
    suite_ref = _mapping(root["suite"], "benchmark_run.suite")
    _exact_keys(
        suite_ref,
        {"schema", "suite_id", "digest_sha256"},
        "benchmark_run.suite",
    )
    _expect(suite_ref["schema"], BENCHMARK_SUITE_SCHEMA, "benchmark_run.suite.schema")
    _identifier(suite_ref["suite_id"], "benchmark_run.suite.suite_id")
    _sha256(suite_ref["digest_sha256"], "benchmark_run.suite.digest_sha256")

    provenance = _mapping(root["provenance"], "benchmark_run.provenance")
    _exact_keys(
        provenance,
        {"run_metadata", "contracts", "match_factory", "agents", "qualification"},
        "benchmark_run.provenance",
    )
    contracts = _mapping(provenance["contracts"], "benchmark_run.provenance.contracts")
    expected_contracts = dict(_BENCHMARK_RUN_COMPATIBILITY[root["schema"]])
    _exact_keys(
        contracts,
        set(expected_contracts),
        "benchmark_run.provenance.contracts",
    )
    for name, version in contracts.items():
        _string(name, "benchmark_run.provenance.contracts key")
        _string(version, f"benchmark_run.provenance.contracts.{name}")
    if dict(contracts) != expected_contracts:
        raise ValueError("benchmark run contract provenance disagrees with its schema")
    metadata = _validate_embedded_run_metadata(
        provenance["run_metadata"], expected_schema=contracts["run_metadata"]
    )
    if metadata["run_id"] != run_id:
        raise ValueError("benchmark run_id disagrees with run metadata")
    _validate_metadata_contract_overlap(metadata, contracts)
    _component_metadata(
        provenance["match_factory"], "benchmark_run.provenance.match_factory"
    )
    agents = _list(provenance["agents"], "benchmark_run.provenance.agents")
    agent_slots: list[str] = []
    agent_policy_seeds: dict[str, int] = {}
    for index, agent_value in enumerate(agents):
        path = f"benchmark_run.provenance.agents[{index}]"
        agent = _mapping(agent_value, path)
        _exact_keys(
            agent,
            {"slot", "component", "configuration_sha256", "policy_seed"},
            path,
        )
        slot = _identifier(agent["slot"], f"{path}.slot")
        agent_slots.append(slot)
        _component_metadata(agent["component"], f"{path}.component")
        _sha256(agent["configuration_sha256"], f"{path}.configuration_sha256")
        agent_policy_seeds[slot] = _int64(agent["policy_seed"], f"{path}.policy_seed")
    _sorted_unique(agent_slots, "benchmark_run.provenance.agents slots")
    qualification = _mapping(
        provenance["qualification"], "benchmark_run.provenance.qualification"
    )
    _exact_keys(
        qualification,
        {"real_game_qualified", "competitive_search_ready"},
        "benchmark_run.provenance.qualification",
    )
    if qualification != {
        "real_game_qualified": False,
        "competitive_search_ready": False,
    }:
        raise ValueError(
            "benchmark execution cannot claim real-game or competitive-search qualification"
        )

    if type(root["complete"]) is not bool:
        raise TypeError("benchmark_run.complete must be a boolean")
    raw_matches = _list(root["matches"], "benchmark_run.matches")
    if not raw_matches:
        raise ValueError("benchmark_run.matches must not be empty")
    match_ids: list[str] = []
    normalized_matches: list[Mapping[str, Any]] = []
    for index, match_value in enumerate(raw_matches):
        match = _validate_match_record(
            match_value,
            index=index,
            agent_slots=set(agent_slots),
            suite_id=suite_ref["suite_id"],
            metadata=metadata,
            contracts=contracts,
        )
        match_ids.append(match["match_id"])
        normalized_matches.append(match)
    _sorted_unique(match_ids, "benchmark_run.matches match_id values")
    expected_complete = all(
        match["status"] == "completed" for match in normalized_matches
    )
    if root["complete"] != expected_complete:
        raise ValueError("benchmark_run.complete disagrees with match statuses")
    if expected_complete:
        expected_summary = _summary(normalized_matches, agent_slots)
        if root["summary"] != expected_summary:
            raise ValueError(
                "benchmark_run.summary is noncanonical or disagrees with outcomes"
            )
    elif root["summary"] is not None:
        raise ValueError("incomplete benchmark runs must not publish aggregate results")

    if suite is not None:
        validate_benchmark_suite(suite)
        if suite_ref["suite_id"] != suite["suite_id"]:
            raise ValueError("benchmark run references the wrong suite_id")
        if suite_ref["digest_sha256"] != benchmark_suite_digest(suite):
            raise ValueError("benchmark run references the wrong suite digest")
        if agent_slots != list(suite["agent_slots"]):
            raise ValueError("benchmark run agent slots disagree with suite")
        if agent_policy_seeds != dict(suite["policy_seeds"]):
            raise ValueError("benchmark run policy seeds disagree with suite")
        if len(normalized_matches) != len(suite["matches"]):
            raise ValueError("benchmark run match count disagrees with suite")
        fixture_digests = {
            fixture["fixture_id"]: fixture["descriptor_sha256"]
            for fixture in suite["fixtures"]
        }
        for record, declared in zip(normalized_matches, suite["matches"], strict=True):
            for field_name in ("match_id", "fixture_id", "seeds", "sides"):
                if record[field_name] != declared[field_name]:
                    raise ValueError(
                        f"benchmark match {record['match_id']!r} {field_name} "
                        "disagrees with suite"
                    )
            if (
                record["execution_receipt"]["fixture_descriptor_sha256"]
                != fixture_digests[record["fixture_id"]]
            ):
                raise ValueError(
                    f"benchmark match {record['match_id']!r} receipt fixture digest "
                    "disagrees with suite"
                )


def _match_record(
    declared: Mapping[str, Any],
    episode: EpisodeRecord,
    *,
    role_bindings: BattleRoleBijection,
    execution_receipt: BenchmarkExecutionReceipt,
) -> dict[str, Any]:
    observation = episode.final_observation
    battle = observation["battle"]
    observed_bindings = BattleRoleBijection(
        attacker_team_ref=battle["attacking_team_ref"],
        defender_team_ref=battle["defending_team_ref"],
    )
    if observed_bindings != role_bindings:
        raise ValueError("match session role bindings disagree with observation")
    terminal = bool(observation["result"]["terminal"])
    finalized = bool(observation["result"]["finalized"])
    episode_summary = {
        "schema": episode.schema,
        "stop_reason": episode.stop_reason,
        "accepted_transitions": len(episode.transitions),
        "stale_attempts": len(episode.stale_attempts),
        "terminal": terminal,
        "finalized": finalized,
    }
    base = {
        "match_id": declared["match_id"],
        "fixture_id": declared["fixture_id"],
        "seeds": deepcopy(declared["seeds"]),
        "sides": deepcopy(declared["sides"]),
        "execution_receipt": execution_receipt.to_dict(),
        "episode": episode_summary,
    }
    if episode.stop_reason != "terminated":
        return {
            **base,
            "status": "not_completed",
            "not_completed_reason": episode.stop_reason,
            "outcome": None,
        }
    if not finalized:
        return {
            **base,
            "status": "not_completed",
            "not_completed_reason": "terminal_not_finalized",
            "outcome": None,
        }

    result = observation["result"]
    if result["draw"]:
        outcome = {"winner_slot": None, "loser_slot": None, "draw": True}
    else:
        role_to_slot = dict(declared["sides"])
        winner = result["winner_role"]
        loser = result["loser_role"]
        if winner not in role_to_slot or loser not in role_to_slot:
            raise ValueError(
                "terminal observation result references an unknown match role"
            )
        outcome = {
            "winner_slot": role_to_slot[winner],
            "loser_slot": role_to_slot[loser],
            "draw": False,
        }
    return {
        **base,
        "status": "completed",
        "not_completed_reason": None,
        "outcome": outcome,
    }


def _validate_match_record(
    value: Any,
    *,
    index: int,
    agent_slots: set[str],
    suite_id: str,
    metadata: Mapping[str, Any],
    contracts: Mapping[str, Any],
) -> Mapping[str, Any]:
    path = f"benchmark_run.matches[{index}]"
    match = _mapping(value, path)
    _exact_keys(
        match,
        {
            "match_id",
            "fixture_id",
            "seeds",
            "sides",
            "execution_receipt",
            "status",
            "not_completed_reason",
            "episode",
            "outcome",
        },
        path,
    )
    _identifier(match["match_id"], f"{path}.match_id")
    _fixture_identifier(match["fixture_id"], f"{path}.fixture_id")
    seeds = _mapping(match["seeds"], f"{path}.seeds")
    _exact_keys(seeds, {"battle_rng_seed", "unity_rng_seed"}, f"{path}.seeds")
    _int32(seeds["battle_rng_seed"], f"{path}.seeds.battle_rng_seed")
    _int32(seeds["unity_rng_seed"], f"{path}.seeds.unity_rng_seed")
    sides = _mapping(match["sides"], f"{path}.sides")
    _exact_keys(sides, set(_SIDES), f"{path}.sides")
    attacker = _identifier(sides["attacker"], f"{path}.sides.attacker")
    defender = _identifier(sides["defender"], f"{path}.sides.defender")
    if {attacker, defender} - agent_slots:
        raise ValueError(f"{path}.sides references unknown agent slots")
    if attacker == defender:
        raise ValueError(f"{path}.sides must use different slots")
    receipt = BenchmarkExecutionReceipt.from_dict(
        _mapping(match["execution_receipt"], f"{path}.execution_receipt")
    )
    _expect(
        receipt.schema,
        contracts["benchmark_execution_receipt"],
        f"{path}.execution_receipt.schema",
    )
    if receipt.suite_id != suite_id:
        raise ValueError(f"{path}.execution_receipt suite_id disagrees with report")
    if receipt.match_id != match["match_id"]:
        raise ValueError(f"{path}.execution_receipt match_id disagrees with record")
    if receipt.fixture_id != match["fixture_id"]:
        raise ValueError(f"{path}.execution_receipt fixture_id disagrees with record")
    if receipt.battle_rng_seed != seeds["battle_rng_seed"]:
        raise ValueError(f"{path}.execution_receipt battle RNG seed disagrees")
    if receipt.unity_rng_seed != seeds["unity_rng_seed"]:
        raise ValueError(f"{path}.execution_receipt Unity RNG seed disagrees")
    expected_runtime = {
        "game_version": metadata["game"]["version"],
        "unity_version": metadata["game"]["unity_version"],
        "runtime_platform": metadata["game"]["runtime_platform"],
    }
    for name, expected in expected_runtime.items():
        if receipt.runtime[name] != expected:
            raise ValueError(
                f"{path}.execution_receipt runtime {name} disagrees with run metadata"
            )
    if receipt.backend_component.to_dict() != metadata["bridge"]:
        raise ValueError(
            f"{path}.execution_receipt backend component disagrees with run metadata"
        )
    episode = _mapping(match["episode"], f"{path}.episode")
    _exact_keys(
        episode,
        {
            "schema",
            "stop_reason",
            "accepted_transitions",
            "stale_attempts",
            "terminal",
            "finalized",
        },
        f"{path}.episode",
    )
    _expect(episode["schema"], contracts["agent_episode"], f"{path}.episode.schema")
    stop_reason = _string(episode["stop_reason"], f"{path}.episode.stop_reason")
    if stop_reason not in _EPISODE_STOP_REASONS:
        raise ValueError(f"unsupported {path}.episode.stop_reason")
    _nonnegative_int(
        episode["accepted_transitions"], f"{path}.episode.accepted_transitions"
    )
    _nonnegative_int(episode["stale_attempts"], f"{path}.episode.stale_attempts")
    if type(episode["terminal"]) is not bool or type(episode["finalized"]) is not bool:
        raise TypeError(f"{path}.episode terminal/finalized must be booleans")
    if (stop_reason == "terminated") != episode["terminal"]:
        raise ValueError(f"{path}.episode stop reason disagrees with terminal flag")
    if episode["finalized"] and not episode["terminal"]:
        raise ValueError(f"{path}.episode finalized requires terminal")

    status = match["status"]
    if status == "completed":
        if match["not_completed_reason"] is not None:
            raise ValueError(f"{path} completed record cannot have a failure reason")
        if (
            stop_reason != "terminated"
            or not episode["terminal"]
            or not episode["finalized"]
        ):
            raise ValueError(
                f"{path} completed record requires a finalized terminal episode"
            )
        outcome = _mapping(match["outcome"], f"{path}.outcome")
        _exact_keys(outcome, {"winner_slot", "loser_slot", "draw"}, f"{path}.outcome")
        if type(outcome["draw"]) is not bool:
            raise TypeError(f"{path}.outcome.draw must be a boolean")
        if outcome["draw"]:
            if outcome["winner_slot"] is not None or outcome["loser_slot"] is not None:
                raise ValueError(f"{path} draw cannot name winner or loser")
        else:
            winner = _identifier(outcome["winner_slot"], f"{path}.outcome.winner_slot")
            loser = _identifier(outcome["loser_slot"], f"{path}.outcome.loser_slot")
            if {winner, loser} != {attacker, defender}:
                raise ValueError(f"{path} winner/loser must match assigned sides")
    elif status == "not_completed":
        reason = _string(match["not_completed_reason"], f"{path}.not_completed_reason")
        if reason not in _NOT_COMPLETED_REASONS:
            raise ValueError(f"unsupported {path}.not_completed_reason")
        if match["outcome"] is not None:
            raise ValueError(f"{path} incomplete record must not contain an outcome")
        if reason == "terminal_not_finalized":
            if (
                stop_reason != "terminated"
                or not episode["terminal"]
                or episode["finalized"]
            ):
                raise ValueError(f"{path} terminal_not_finalized flags disagree")
        elif reason != stop_reason:
            raise ValueError(f"{path} failure reason must equal episode stop reason")
    else:
        raise ValueError(f"unsupported {path}.status: {status!r}")
    return match


def _summary(
    matches: Sequence[Mapping[str, Any]], agent_slots: Sequence[str]
) -> dict[str, Any]:
    scores = {slot: {"wins": 0, "draws": 0, "losses": 0} for slot in agent_slots}
    for match in matches:
        outcome = match["outcome"]
        if outcome["draw"]:
            scores[match["sides"]["attacker"]]["draws"] += 1
            scores[match["sides"]["defender"]]["draws"] += 1
        else:
            scores[outcome["winner_slot"]]["wins"] += 1
            scores[outcome["loser_slot"]]["losses"] += 1
    return {
        "completed_matches": len(matches),
        "scores": [
            {
                "agent_slot": slot,
                **scores[slot],
                "points_half_units": 2 * scores[slot]["wins"] + scores[slot]["draws"],
            }
            for slot in agent_slots
        ],
    }


def _validate_execution_receipt(
    receipt: BenchmarkExecutionReceipt,
    *,
    request: BenchmarkMatchRequest,
    session: BenchmarkMatchSession,
    metadata: RunMetadata,
) -> None:
    """Bind an engine attestation to the exact requested and observed runtime."""

    descriptor = request.fixture_descriptor
    execution = descriptor["execution"]
    expected = BenchmarkExecutionReceipt(
        suite_id=request.suite_id,
        match_id=request.match_id,
        fixture_id=descriptor["fixture_id"],
        fixture_descriptor_sha256=request.fixture_descriptor_sha256,
        battle_rng_seed=request.battle_rng_seed,
        unity_rng_seed=request.unity_rng_seed,
        rng_semantics=execution["rng_semantics"],
        runtime={
            "game_version": metadata.game.version,
            "unity_version": metadata.game.unity_version,
            "runtime_platform": metadata.game.runtime_platform,
            "content_profile": descriptor["runtime"]["content_profile"],
        },
        execution_backend=execution["backend"],
        backend_component=metadata.bridge,
        server_only=True,
        renderer_created=False,
        role_bindings=session.role_bindings,
        setup_applied=execution["setup"],
    )
    actual_fields = receipt.to_dict()
    for name, expected_value in expected.to_dict().items():
        if actual_fields[name] != expected_value:
            raise ValueError(f"execution receipt {name} disagrees with match request")


def _validate_returned_match_request(
    request: BenchmarkMatchRequest,
    *,
    suite_id: str,
    match: Mapping[str, Any],
    fixture: Mapping[str, Any],
) -> None:
    """Detect mutation of the privileged request while the factory owned it."""

    try:
        digest = fixture_descriptor_digest(request.fixture_descriptor)
    except (TypeError, ValueError) as exc:
        raise ValueError("match factory mutated its fixture request") from exc
    expected_digest = fixture_descriptor_digest(fixture)
    if request.suite_id != suite_id or request.match_id != match["match_id"]:
        raise ValueError("match factory mutated its scheduling request")
    if request.fixture_descriptor != fixture:
        raise ValueError("match factory mutated its fixture request")
    if digest != request.fixture_descriptor_sha256 or digest != expected_digest:
        raise ValueError("match factory mutated its fixture request digest")
    if request.battle_rng_seed != match["seeds"]["battle_rng_seed"]:
        raise ValueError("match factory mutated its battle RNG request")
    if request.unity_rng_seed != match["seeds"]["unity_rng_seed"]:
        raise ValueError("match factory mutated its Unity RNG request")


def _close_owned_sessions(
    sessions: Sequence[BenchmarkMatchSession | BenchmarkPolicySession],
) -> list[BenchmarkCleanupError]:
    """Close every owned resource in reverse order without hiding later failures."""

    cleanup_errors: list[BenchmarkCleanupError] = []
    for session in reversed(sessions):
        try:
            session.close()
        except BaseException as cleanup_error:  # noqa: BLE001 - close every owner
            cleanup_errors.append(BenchmarkCleanupError(session, cleanup_error))
    return cleanup_errors


def _validate_embedded_run_metadata(
    value: Any, *, expected_schema: str
) -> dict[str, Any]:
    """Validate the frozen run-metadata shape embedded by benchmark-run/2.

    This intentionally does not call ``RunMetadata.from_dict``: that class follows
    the current runtime schema, while stored benchmark-run/2 reports remain bound to
    their literal compatibility entry.
    """

    raw = _mapping(value, "benchmark_run.provenance.run_metadata")
    _exact_keys(
        raw,
        {"schema", "run_id", "environment", "game", "bridge", "schemas", "seed"},
        "benchmark_run.provenance.run_metadata",
    )
    _expect(
        raw["schema"], expected_schema, "benchmark_run.provenance.run_metadata.schema"
    )
    environment = _component_metadata(
        raw["environment"], "benchmark_run.provenance.run_metadata.environment"
    )
    bridge = _component_metadata(
        raw["bridge"], "benchmark_run.provenance.run_metadata.bridge"
    )
    game = _mapping(raw["game"], "benchmark_run.provenance.run_metadata.game")
    _exact_keys(
        game,
        {"name", "version", "unity_version", "runtime_platform"},
        "benchmark_run.provenance.run_metadata.game",
    )
    normalized_game = {
        name: _string(value, f"benchmark_run.provenance.run_metadata.game.{name}")
        for name, value in game.items()
    }
    schemas = _mapping(raw["schemas"], "benchmark_run.provenance.run_metadata.schemas")
    if not schemas:
        raise ValueError(
            "benchmark_run.provenance.run_metadata.schemas must not be empty"
        )
    normalized_schemas: dict[str, str] = {}
    for name, version in schemas.items():
        normalized_name = _string(
            name, "benchmark_run.provenance.run_metadata.schemas key"
        )
        normalized_schemas[normalized_name] = _string(
            version,
            f"benchmark_run.provenance.run_metadata.schemas[{normalized_name!r}]",
        )
    seed = raw["seed"]
    if seed is not None:
        _integer(seed, "benchmark_run.provenance.run_metadata.seed")
    return {
        "schema": expected_schema,
        "run_id": _string(
            raw["run_id"], "benchmark_run.provenance.run_metadata.run_id"
        ),
        "environment": environment.to_dict(),
        "game": normalized_game,
        "bridge": bridge.to_dict(),
        "schemas": dict(sorted(normalized_schemas.items())),
        "seed": seed,
    }


def _validate_metadata_contract_overlap(
    metadata: Mapping[str, Any], contracts: Mapping[str, Any]
) -> None:
    schemas = _mapping(
        metadata["schemas"], "benchmark_run.provenance.run_metadata.schemas"
    )
    for name in sorted(set(schemas) & set(contracts)):
        if schemas[name] != contracts[name]:
            raise ValueError(
                f"run metadata schema {name!r} disagrees with benchmark contract"
            )


def _resolve_fixtures(
    references: Sequence[Mapping[str, Any]],
    descriptors: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    if not isinstance(descriptors, Mapping):
        raise TypeError("fixture_descriptors must be a mapping")
    result: dict[str, dict[str, Any]] = {}
    for reference in references:
        fixture_id = reference["fixture_id"]
        if fixture_id not in descriptors:
            raise ValueError(f"fixture descriptor {fixture_id!r} was not supplied")
        descriptor = deepcopy(
            dict(
                _mapping(
                    descriptors[fixture_id], f"fixture_descriptors[{fixture_id!r}]"
                )
            )
        )
        validate_fixture_descriptor(descriptor)
        if descriptor["schema"] != reference["schema"]:
            raise ValueError(f"fixture {fixture_id!r} schema disagrees with suite")
        if descriptor["fixture_id"] != fixture_id:
            raise ValueError(
                f"fixture {fixture_id!r} descriptor identity disagrees with key"
            )
        if fixture_descriptor_digest(descriptor) != reference["descriptor_sha256"]:
            raise ValueError(
                f"fixture {fixture_id!r} descriptor digest disagrees with suite"
            )
        result[fixture_id] = descriptor
    return result


def _assignments(
    value: Mapping[str, BenchmarkAgentAssignment], slots: Sequence[str]
) -> dict[str, BenchmarkAgentAssignment]:
    if not isinstance(value, Mapping):
        raise TypeError("assignments must be a mapping")
    if set(value) != set(slots):
        raise ValueError("assignments must contain exactly the suite agent slots")
    result: dict[str, BenchmarkAgentAssignment] = {}
    for slot in slots:
        assignment = value[slot]
        if not isinstance(assignment, BenchmarkAgentAssignment):
            raise TypeError(f"assignment for {slot!r} must be BenchmarkAgentAssignment")
        result[slot] = assignment
    return result


def _run_metadata(value: RunMetadata | Mapping[str, Any]) -> RunMetadata:
    if isinstance(value, RunMetadata):
        # Round-trip to detach the runner from caller-owned schema mappings.
        return RunMetadata.from_dict(value.to_dict())
    return RunMetadata.from_dict(_mapping(value, "metadata"))


def _component_metadata(value: Any, path: str) -> ComponentMetadata:
    component = _mapping(value, path)
    _exact_keys(component, {"name", "version"}, path)
    return ComponentMetadata(
        _string(component["name"], f"{path}.name"),
        _string(component["version"], f"{path}.version"),
    )


def _load_json(path: str | Path, label: str) -> dict[str, Any]:
    source = Path(path)
    try:
        value = json.loads(
            source.read_text(encoding="utf-8"), object_pairs_hook=_unique_object
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"could not load {label} {source}: {exc}") from exc
    return dict(_mapping(value, f"{label} {source}"))


def _canonical_digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be an object")
    if any(not isinstance(key, str) for key in value):
        raise TypeError(f"{path} keys must be strings")
    return value


def _list(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{path} must be a list")
    return value


def _string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{path} must be a non-empty trimmed string")
    return value


def _identifier(value: Any, path: str) -> str:
    result = _string(value, path)
    if _IDENTIFIER.fullmatch(result) is None:
        raise ValueError(f"{path} must be a portable identifier")
    return result


def _fixture_identifier(value: Any, path: str) -> str:
    """Mirror the fixture contract instead of inventing a narrower identifier."""

    result = _string(value, path)
    if len(result) > 128:
        raise ValueError(f"{path} must be at most 128 characters")
    if any(character.isspace() or ord(character) < 32 for character in result):
        raise ValueError(f"{path} must not contain whitespace or control characters")
    return result


def _sha256(value: Any, path: str) -> str:
    result = _string(value, path)
    if _SHA256.fullmatch(result) is None:
        raise ValueError(f"{path} must be a lowercase SHA-256 digest")
    return result


def _integer(value: Any, path: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{path} must be an integer")
    return value


def _int32(value: Any, path: str) -> int:
    result = _integer(value, path)
    if not _INT32_MIN <= result <= _INT32_MAX:
        raise ValueError(f"{path} must fit a signed 32-bit integer")
    return result


def _int64(value: Any, path: str) -> int:
    result = _integer(value, path)
    if not _INT64_MIN <= result <= _INT64_MAX:
        raise ValueError(f"{path} must fit a signed 64-bit integer")
    return result


def _positive_int(value: Any, path: str) -> int:
    result = _integer(value, path)
    if result <= 0:
        raise ValueError(f"{path} must be positive")
    return result


def _nonnegative_int(value: Any, path: str) -> int:
    result = _integer(value, path)
    if result < 0:
        raise ValueError(f"{path} must be nonnegative")
    return result


def _sorted_unique(values: Sequence[str], path: str) -> None:
    if list(values) != sorted(set(values)):
        raise ValueError(f"{path} must be sorted and unique")


def _exact_keys(value: Mapping[str, Any], required: set[str], path: str) -> None:
    actual = set(value)
    missing = sorted(required - actual)
    unknown = sorted(actual - required)
    if missing or unknown:
        detail: list[str] = []
        if missing:
            detail.append(f"missing {', '.join(repr(key) for key in missing)}")
        if unknown:
            detail.append(f"unknown {', '.join(repr(key) for key in unknown)}")
        raise ValueError(f"{path} has " + "; ".join(detail))


def _expect(actual: Any, expected: Any, path: str) -> None:
    if actual != expected:
        raise ValueError(f"{path} must be {expected!r}, got {actual!r}")


__all__ = [
    "BENCHMARK_EXECUTION_RECEIPT_SCHEMA",
    "BENCHMARK_POLICY_REQUEST_SCHEMA",
    "BENCHMARK_RUN_SCHEMA",
    "BENCHMARK_SUITE_SCHEMA",
    "BenchmarkAgentAssignment",
    "BenchmarkCleanupError",
    "BenchmarkExecutionReceipt",
    "BenchmarkMatchFactory",
    "BenchmarkMatchRequest",
    "BenchmarkMatchSession",
    "BenchmarkPolicyFactory",
    "BenchmarkPolicyRequest",
    "BenchmarkPolicySession",
    "BenchmarkRunner",
    "benchmark_contract_versions",
    "benchmark_run_digest",
    "benchmark_suite_digest",
    "load_benchmark_run_report",
    "load_benchmark_suite",
    "validate_benchmark_run_report",
    "validate_benchmark_suite",
]
