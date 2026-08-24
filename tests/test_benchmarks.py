from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import fields
from types import TracebackType
from typing import Any

import pytest

import soc_rl.benchmarks as benchmark_module
from soc_rl.agents import AgentCallbackError, LegalActionSet
from soc_rl.battle_role import BattleRoleBijection
from soc_rl.benchmarks import (
    BENCHMARK_EXECUTION_RECEIPT_SCHEMA,
    BENCHMARK_POLICY_REQUEST_SCHEMA,
    BENCHMARK_RUN_SCHEMA,
    BENCHMARK_SUITE_SCHEMA,
    BenchmarkAgentAssignment,
    BenchmarkCleanupError,
    BenchmarkExecutionReceipt,
    BenchmarkMatchRequest,
    BenchmarkMatchSession,
    BenchmarkPolicyRequest,
    BenchmarkPolicySession,
    BenchmarkRunner,
    benchmark_contract_versions,
    benchmark_run_digest,
    benchmark_suite_digest,
    load_benchmark_run_report,
    load_benchmark_suite,
    validate_benchmark_run_report,
    validate_benchmark_suite,
)
from soc_rl.env import BattleEnv
from soc_rl.evaluation import ComponentMetadata, RunMetadata
from soc_rl.fake_bridge import FakeBridgeState
from soc_rl.fixtures import (
    FIXTURE_BUILT_IN_AI,
    FIXTURE_CAMPAIGN,
    FIXTURE_DEBUG_CHEATS,
    FIXTURE_EXECUTION_BACKEND,
    FIXTURE_GAME_MODE,
    FIXTURE_INITIAL_ESSENCE,
    FIXTURE_QUICK_BATTLE,
    FIXTURE_READY_STATE,
    FIXTURE_REPLAY,
    FIXTURE_RNG_SEMANTICS,
    FIXTURE_SCHEMA,
    fixture_descriptor_digest,
)

_HOSTILE_BENCHMARK_CALLBACK_SECRET = "benchmark-policy-secret-810b7c"


def _assert_secret_unreachable(error: BaseException) -> None:
    pending: list[Any] = [error]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        if value is None or id(value) in seen:
            continue
        seen.add(id(value))
        assert _HOSTILE_BENCHMARK_CALLBACK_SECRET not in repr(value)
        if isinstance(value, str):
            assert _HOSTILE_BENCHMARK_CALLBACK_SECRET not in value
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


def _fixture() -> dict[str, Any]:
    return {
        "schema": FIXTURE_SCHEMA,
        "fixture_id": "CombatGod_Core",
        "runtime": {
            "game_version": "fake-game/1",
            "unity_version": "fake-unity/1",
            "content_profile": "Releasable",
        },
        "map": {
            "source": "local_editor",
            "level_type": "Battle",
            "relative_path": "CombatGod_Core.bytes",
            "content_sha256": "a" * 64,
        },
        "execution": {
            "backend": FIXTURE_EXECUTION_BACKEND,
            "rng_semantics": FIXTURE_RNG_SEMANTICS,
            "battle_rng_seed": 17,
            "unity_rng_seed": 29,
            "battle_location": {"x": 4, "y": 8},
            "mode": {
                "game_mode": FIXTURE_GAME_MODE,
                "battle_mode": "Battle_vs_Hotseat",
                "quick_battle": FIXTURE_QUICK_BATTLE,
                "replay": FIXTURE_REPLAY,
                "campaign": FIXTURE_CAMPAIGN,
            },
            "setup": {
                "ready_state": FIXTURE_READY_STATE,
                "initial_essence": FIXTURE_INITIAL_ESSENCE,
                "built_in_ai": FIXTURE_BUILT_IN_AI,
                "debug_cheats": FIXTURE_DEBUG_CHEATS,
            },
        },
        "teams": [
            {
                "side": "attacker",
                "name": "Attacker",
                "faction_index": 1,
                "commander": {"name": "Cecilia"},
                "troops": [
                    {
                        "faction_index": 1,
                        "unit_index": 0,
                        "size": 20,
                        "upgrade_type": "vanilla",
                        "spawnpoint_id": 0,
                    }
                ],
            },
            {
                "side": "defender",
                "name": "Defender",
                "faction_index": 2,
                "commander": {"name": "Roderick"},
                "troops": [
                    {
                        "faction_index": 2,
                        "unit_index": 0,
                        "size": 15,
                        "upgrade_type": "vanilla",
                        "spawnpoint_id": 0,
                    }
                ],
            },
        ],
    }


def _suite(*, matches: int = 2, step_limit: int = 20) -> dict[str, Any]:
    fixture = _fixture()
    declared_matches = [
        {
            "match_id": "match-01",
            "fixture_id": fixture["fixture_id"],
            "seeds": {"battle_rng_seed": 17, "unity_rng_seed": 29},
            "sides": {"attacker": "candidate", "defender": "reference"},
        }
    ]
    if matches == 2:
        declared_matches.append(
            {
                "match_id": "match-02",
                "fixture_id": fixture["fixture_id"],
                "seeds": {"battle_rng_seed": 17, "unity_rng_seed": 29},
                "sides": {"attacker": "reference", "defender": "candidate"},
            }
        )
    return {
        "schema": BENCHMARK_SUITE_SCHEMA,
        "suite_id": "core-v1",
        "agent_slots": ["candidate", "reference"],
        "policy_seeds": {"candidate": 101, "reference": 202},
        "fixtures": [
            {
                "schema": FIXTURE_SCHEMA,
                "fixture_id": fixture["fixture_id"],
                "descriptor_sha256": fixture_descriptor_digest(fixture),
            }
        ],
        "matches": declared_matches,
        "episode_limits": {"step_limit": step_limit, "stale_limit": 0},
    }


class _DirectClient:
    def __init__(self, state: FakeBridgeState) -> None:
        self.state = state

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return self.state.call(method, dict(params or {}))

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        assert sensitive_fields.issubset(params)
        return self.state.call(method, dict(params))


class _AttackAgent:
    def __init__(self) -> None:
        self.calls = 0

    def select_action(self, observation, legal_actions):
        assert "control" not in observation
        assert "rng_state" not in observation
        assert isinstance(legal_actions, LegalActionSet)
        assert not hasattr(legal_actions, "raw")
        assert not hasattr(legal_actions, "state_hash")
        self.calls += 1
        return next(
            deepcopy(action)
            for action in legal_actions.actions
            if action["type"] == "attack"
        )


class _FakeMatchFactory:
    component = ComponentMetadata("fake-match-factory", "1")

    def __init__(self) -> None:
        self.requests: list[BenchmarkMatchRequest] = []
        self.closed: list[str] = []

    def open_match(self, request: BenchmarkMatchRequest) -> BenchmarkMatchSession:
        self.requests.append(request)
        state = FakeBridgeState()
        # This test-only factory consumes engine metadata without forwarding it to
        # either policy callback.
        state.battle.reset(request.battle_rng_seed)
        descriptor = request.fixture_descriptor
        execution = descriptor["execution"]
        ping = state.call("ping", {})
        environment = BattleEnv(_DirectClient(state))  # type: ignore[arg-type]
        battle = environment.observe()["battle"]
        role_bindings = BattleRoleBijection(
            attacker_team_ref=battle["attacking_team_ref"],
            defender_team_ref=battle["defending_team_ref"],
        )
        receipt = BenchmarkExecutionReceipt(
            suite_id=request.suite_id,
            match_id=request.match_id,
            fixture_id=descriptor["fixture_id"],
            fixture_descriptor_sha256=request.fixture_descriptor_sha256,
            battle_rng_seed=request.battle_rng_seed,
            unity_rng_seed=request.unity_rng_seed,
            rng_semantics=execution["rng_semantics"],
            runtime={
                "game_version": ping["game_version"],
                "unity_version": ping["unity_version"],
                "runtime_platform": ping["runtime_platform"],
                "content_profile": descriptor["runtime"]["content_profile"],
            },
            execution_backend=execution["backend"],
            backend_component=ComponentMetadata(ping["bridge"], ping["bridge_version"]),
            server_only=True,
            renderer_created=False,
            role_bindings=role_bindings,
            setup_applied=execution["setup"],
        )
        return BenchmarkMatchSession(
            environment=environment,
            role_bindings=role_bindings,
            receipt=receipt,
            close_callback=lambda: self.closed.append(request.match_id),
        )


def _metadata(*, run_id: str = "benchmark-run-1") -> RunMetadata:
    state = FakeBridgeState()
    return RunMetadata.from_runtime(
        run_id=run_id,
        environment_name="benchmark-test",
        environment_version="1",
        ping=state.call("ping", {}),
    )


class _AttackPolicyFactory:
    def __init__(self, *, agent_factory=_AttackAgent) -> None:
        self.agent_factory = agent_factory
        self.requests: list[BenchmarkPolicyRequest] = []
        self.sessions: list[BenchmarkPolicySession] = []
        self.agents: list[Any] = []
        self.closed: list[str] = []

    def open_policy(self, request: BenchmarkPolicyRequest) -> BenchmarkPolicySession:
        self.requests.append(request)
        session_number = len(self.requests)
        agent = self.agent_factory()
        self.agents.append(agent)
        session = BenchmarkPolicySession(
            agent=agent,
            target_selector=None,
            close_callback=lambda: self.closed.append(f"session-{session_number}"),
        )
        self.sessions.append(session)
        return session


def _assignments(*, candidate_factory=None, reference_factory=None):
    candidate_factory = candidate_factory or _AttackPolicyFactory()
    reference_factory = reference_factory or _AttackPolicyFactory()
    return {
        "candidate": BenchmarkAgentAssignment(
            component=ComponentMetadata("candidate-test", "1"),
            configuration_sha256="c" * 64,
            factory=candidate_factory,
        ),
        "reference": BenchmarkAgentAssignment(
            component=ComponentMetadata("reference-test", "1"),
            configuration_sha256="d" * 64,
            factory=reference_factory,
        ),
    }


def _runner(*, suite=None, factory=None, assignments=None, metadata=None):
    return BenchmarkRunner(
        suite or _suite(),
        fixture_descriptors={"CombatGod_Core": _fixture()},
        match_factory=factory or _FakeMatchFactory(),
        assignments=assignments or _assignments(),
        metadata=metadata or _metadata(),
    )


def test_suite_is_closed_ordered_and_deterministically_identified():
    suite = _suite()

    validate_benchmark_suite(suite)
    digest = benchmark_suite_digest(suite)
    reordered_keys = json.loads(json.dumps(suite, sort_keys=True))

    assert benchmark_suite_digest(reordered_keys) == digest
    assert len(digest) == 64

    unknown = deepcopy(suite)
    unknown["reward"] = {"win": 1}
    with pytest.raises(ValueError, match="unknown 'reward'"):
        validate_benchmark_suite(unknown)

    unsorted = deepcopy(suite)
    unsorted["matches"].reverse()
    with pytest.raises(ValueError, match="sorted and unique"):
        validate_benchmark_suite(unsorted)

    missing_seed = deepcopy(suite)
    missing_seed["policy_seeds"].pop("reference")
    with pytest.raises(ValueError, match="policy_seeds.*missing 'reference'"):
        validate_benchmark_suite(missing_seed)


def test_suite_loader_rejects_duplicate_json_keys(tmp_path):
    path = tmp_path / "suite.json"
    path.write_text('{"schema":"soc-benchmark-suite/1","schema":"x"}', encoding="utf-8")

    with pytest.raises(ValueError, match="duplicate JSON object key"):
        load_benchmark_suite(path)


def test_runner_uses_policy_safe_episode_runner_and_cleans_every_match():
    factory = _FakeMatchFactory()
    report = _runner(factory=factory).run()

    assert report["schema"] == BENCHMARK_RUN_SCHEMA
    assert report["complete"] is True
    assert [record["match_id"] for record in report["matches"]] == [
        "match-01",
        "match-02",
    ]
    assert factory.closed == ["match-01", "match-02"]
    assert [request.battle_rng_seed for request in factory.requests] == [17, 17]
    assert all(record["outcome"] is not None for record in report["matches"])
    assert report["provenance"]["qualification"] == {
        "real_game_qualified": False,
        "competitive_search_ready": False,
    }
    assert report["provenance"]["match_factory"] == factory.component.to_dict()
    assert report["provenance"]["agents"] == [
        {
            "slot": "candidate",
            "component": {"name": "candidate-test", "version": "1"},
            "configuration_sha256": "c" * 64,
            "policy_seed": 101,
        },
        {
            "slot": "reference",
            "component": {"name": "reference-test", "version": "1"},
            "configuration_sha256": "d" * 64,
            "policy_seed": 202,
        },
    ]
    assert all(
        record["execution_receipt"]["schema"] == BENCHMARK_EXECUTION_RECEIPT_SCHEMA
        for record in report["matches"]
    )
    for record in report["matches"]:
        receipt = record["execution_receipt"]
        assert set(receipt["role_bindings"]) == {"attacker", "defender"}
        assert all(
            team_ref.startswith("tm_") for team_ref in receipt["role_bindings"].values()
        )
        assert "attacker_team_id" not in receipt
        assert "defender_team_id" not in receipt
    scores = {score["agent_slot"]: score for score in report["summary"]["scores"]}
    assert scores["candidate"]["wins"] == 1
    assert scores["candidate"]["losses"] == 1
    assert scores["reference"]["wins"] == 1
    assert scores["reference"]["losses"] == 1
    validate_benchmark_run_report(report, suite=_suite())
    assert benchmark_run_digest(report) == benchmark_run_digest(deepcopy(report))


def test_incomplete_episode_has_no_outcome_or_aggregate_result():
    suite = _suite(matches=1, step_limit=1)
    factory = _FakeMatchFactory()

    report = _runner(suite=suite, factory=factory).run()

    assert report["complete"] is False
    assert report["summary"] is None
    assert report["matches"][0]["status"] == "not_completed"
    assert report["matches"][0]["not_completed_reason"] == "step_limit"
    assert report["matches"][0]["outcome"] is None
    assert factory.closed == ["match-01"]


def test_seed_or_descriptor_disagreement_fails_before_opening_runtime():
    suite = _suite(matches=1)
    suite["matches"][0]["seeds"]["battle_rng_seed"] = 18
    factory = _FakeMatchFactory()

    with pytest.raises(ValueError, match="battle_rng_seed disagrees"):
        _runner(suite=suite, factory=factory)
    assert factory.requests == []

    suite = _suite(matches=1)
    suite["fixtures"][0]["descriptor_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="descriptor digest disagrees"):
        _runner(suite=suite, factory=factory)
    assert factory.requests == []


def test_fixture_runtime_must_match_observed_run_provenance():
    fixture = _fixture()
    fixture["runtime"]["game_version"] = "different-game"
    suite = _suite(matches=1)
    suite["fixtures"][0]["descriptor_sha256"] = fixture_descriptor_digest(fixture)

    with pytest.raises(ValueError, match="game_version disagrees"):
        BenchmarkRunner(
            suite,
            fixture_descriptors={"CombatGod_Core": fixture},
            match_factory=_FakeMatchFactory(),
            assignments=_assignments(),
            metadata=_metadata(),
        )


def test_assignment_slots_are_exact_and_component_versioned():
    suite = _suite(matches=1)
    assignments = _assignments()
    assignments.pop("reference")

    with pytest.raises(ValueError, match="exactly the suite agent slots"):
        BenchmarkRunner(
            suite,
            fixture_descriptors={"CombatGod_Core": _fixture()},
            match_factory=_FakeMatchFactory(),
            assignments=assignments,
            metadata=_metadata(),
        )

    with pytest.raises(ValueError, match="configuration_sha256"):
        BenchmarkAgentAssignment(  # type: ignore[arg-type]
            ComponentMetadata("broken", "1"), "not-a-digest", _AttackPolicyFactory()
        )
    with pytest.raises(TypeError, match="factory.open_policy"):
        BenchmarkAgentAssignment(  # type: ignore[arg-type]
            ComponentMetadata("broken", "1"), "a" * 64, object()
        )


def test_trusted_runner_has_no_episode_factory_injection_point():
    class _FabricatingEpisodeFactory:
        def create_episode(self, **kwargs):
            raise AssertionError("must never be called")

    with pytest.raises(
        TypeError, match="unexpected keyword argument 'episode_factory'"
    ):
        BenchmarkRunner(  # type: ignore[call-arg]
            _suite(matches=1),
            fixture_descriptors={"CombatGod_Core": _fixture()},
            match_factory=_FakeMatchFactory(),
            assignments=_assignments(),
            metadata=_metadata(),
            episode_factory=_FabricatingEpisodeFactory(),
        )


def test_policy_factories_are_per_match_seeded_and_receive_no_schedule_join_key():
    candidate = _AttackPolicyFactory()
    reference = _AttackPolicyFactory()
    assignments = _assignments(candidate_factory=candidate, reference_factory=reference)

    report = _runner(assignments=assignments).run()

    assert report["complete"] is True
    assert len(candidate.sessions) == len(reference.sessions) == 2
    assert len({id(agent) for agent in [*candidate.agents, *reference.agents]}) == 4
    assert all(session.closed for session in [*candidate.sessions, *reference.sessions])
    assert candidate.closed == ["session-1", "session-2"]
    assert reference.closed == ["session-1", "session-2"]
    assert [request.policy_seed for request in candidate.requests] == [101, 101]
    assert [request.policy_seed for request in reference.requests] == [202, 202]
    assert {field.name for field in fields(BenchmarkPolicyRequest)} == {
        "policy_seed",
        "schema",
    }
    assert all(
        request.schema == BENCHMARK_POLICY_REQUEST_SCHEMA
        for request in [
            *candidate.requests,
            *reference.requests,
        ]
    )
    for request in [*candidate.requests, *reference.requests]:
        assert not hasattr(request, "suite_id")
        assert not hasattr(request, "match_id")
        assert not hasattr(request, "slot")
        assert not hasattr(request, "side")
        assert not hasattr(request, "fixture_id")
        assert not hasattr(request, "battle_rng_seed")
        assert not hasattr(request, "unity_rng_seed")
        assert not hasattr(request, "team_id")
        assert not hasattr(request, "team_ref")


def test_policy_factory_failure_scrubs_fixture_frames_and_retained_error() -> None:
    fixture = _fixture()
    fixture["fixture_id"] = _HOSTILE_BENCHMARK_CALLBACK_SECRET
    suite = _suite(matches=1)
    suite["fixtures"][0] = {
        "schema": FIXTURE_SCHEMA,
        "fixture_id": _HOSTILE_BENCHMARK_CALLBACK_SECRET,
        "descriptor_sha256": fixture_descriptor_digest(fixture),
    }
    suite["matches"][0]["fixture_id"] = _HOSTILE_BENCHMARK_CALLBACK_SECRET

    class RetainingFactory:
        retained: BaseException | None = None

        def open_policy(self, request):
            try:
                raise RuntimeError(_HOSTILE_BENCHMARK_CALLBACK_SECRET)
            except BaseException as error:
                self.retained = error
                raise

    policy_factory = RetainingFactory()
    match_factory = _FakeMatchFactory()
    runner = BenchmarkRunner(
        suite,
        fixture_descriptors={_HOSTILE_BENCHMARK_CALLBACK_SECRET: fixture},
        match_factory=match_factory,
        assignments=_assignments(candidate_factory=policy_factory),
        metadata=_metadata(),
    )
    del fixture, suite

    with pytest.raises(AgentCallbackError) as caught:
        runner.run()

    assert caught.value.callback_kind == "benchmark_policy_factory"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert policy_factory.retained is not None
    _assert_secret_unreachable(caught.value)
    _assert_secret_unreachable(policy_factory.retained)
    assert match_factory.closed == ["match-01"]


def test_policy_factory_cannot_reuse_stateful_policy_objects_across_matches():
    class _ReusingPolicyFactory(_AttackPolicyFactory):
        def __init__(self):
            super().__init__()
            self.shared_agent = _AttackAgent()

        def open_policy(self, request):
            self.requests.append(request)
            session = BenchmarkPolicySession(
                agent=self.shared_agent,
                target_selector=None,
                close_callback=lambda: self.closed.append("closed"),
            )
            self.sessions.append(session)
            return session

    candidate = _ReusingPolicyFactory()
    match_factory = _FakeMatchFactory()
    with pytest.raises(ValueError, match="reused an agent or target selector"):
        _runner(
            factory=match_factory,
            assignments=_assignments(candidate_factory=candidate),
        ).run()

    assert len(candidate.sessions) == 2
    assert all(session.closed for session in candidate.sessions)
    assert match_factory.closed == ["match-01", "match-02"]


def test_ignored_request_or_false_receipt_fails_before_policy_and_cleans_match():
    class _FalseReceiptFactory(_FakeMatchFactory):
        def open_match(self, request):
            session = super().open_match(request)
            raw = session.receipt.to_dict()
            raw["match_id"] = "different-match"
            raw["battle_rng_seed"] = 18
            session.receipt = BenchmarkExecutionReceipt.from_dict(raw)
            return session

    policy = _AttackPolicyFactory()
    factory = _FalseReceiptFactory()
    with pytest.raises(ValueError, match="execution receipt match_id disagrees"):
        _runner(
            suite=_suite(matches=1),
            factory=factory,
            assignments=_assignments(candidate_factory=policy),
        ).run()

    assert policy.requests == []
    assert factory.closed == ["match-01"]

    class _MutatingRequestFactory(_FakeMatchFactory):
        def open_match(self, request):
            request.fixture_descriptor["runtime"]["content_profile"] = "Demo"
            return super().open_match(request)

    policy = _AttackPolicyFactory()
    factory = _MutatingRequestFactory()
    with pytest.raises(ValueError, match="mutated its fixture request"):
        _runner(
            suite=_suite(matches=1),
            factory=factory,
            assignments=_assignments(candidate_factory=policy),
        ).run()
    assert policy.requests == []
    assert factory.closed == ["match-01"]


def test_malformed_policy_session_remains_factory_owned_but_prior_owners_close():
    class _MalformedPolicySession:
        def __init__(self):
            self.close_called = False

        def close(self):
            self.close_called = True

    malformed = _MalformedPolicySession()

    class _MalformedPolicyFactory:
        def open_policy(self, request):
            return malformed

    candidate = _AttackPolicyFactory()
    match_factory = _FakeMatchFactory()
    with pytest.raises(TypeError, match="must return BenchmarkPolicySession"):
        _runner(
            suite=_suite(matches=1),
            factory=match_factory,
            assignments=_assignments(
                candidate_factory=candidate,
                reference_factory=_MalformedPolicyFactory(),
            ),
        ).run()

    assert candidate.sessions[0].closed is True
    assert match_factory.closed == ["match-01"]
    assert malformed.close_called is False


def test_session_cleanup_runs_when_policy_execution_raises():
    class _RaisingAgent:
        def select_action(self, observation, legal_actions):
            raise RuntimeError("test episode failure")

    factory = _FakeMatchFactory()
    candidate = _AttackPolicyFactory(agent_factory=_RaisingAgent)
    reference = _AttackPolicyFactory()
    with pytest.raises(AgentCallbackError) as caught:
        _runner(
            suite=_suite(matches=1),
            factory=factory,
            assignments=_assignments(
                candidate_factory=candidate, reference_factory=reference
            ),
        ).run()

    assert caught.value.callback_kind == "decision_agent"

    assert factory.closed == ["match-01"]
    assert all(session.closed for session in [*candidate.sessions, *reference.sessions])


def test_session_cleanup_failure_is_retryable_and_dual_failures_are_preserved():
    close_attempts: list[str] = []

    def flaky_close():
        close_attempts.append("close")
        if len(close_attempts) == 1:
            raise RuntimeError("test cleanup failure")

    session = _FakeMatchFactory().open_match(
        BenchmarkMatchRequest(
            suite_id="core-v1",
            match_id="match-01",
            fixture_descriptor=_fixture(),
            fixture_descriptor_sha256=fixture_descriptor_digest(_fixture()),
            battle_rng_seed=17,
            unity_rng_seed=29,
        )
    )
    session.close_callback = flaky_close
    with pytest.raises(RuntimeError, match="test cleanup failure"):
        session.close()
    assert session.closed is False
    session.close()
    session.close()
    assert session.closed is True
    assert close_attempts == ["close", "close"]

    class _RaisingAgent:
        def select_action(self, observation, legal_actions):
            raise RuntimeError("test episode failure")

    class _FlakyCleanupFactory(_FakeMatchFactory):
        def __init__(self):
            super().__init__()
            self.session = None
            self.attempts = 0

        def open_match(self, request):
            session = super().open_match(request)

            def close():
                self.attempts += 1
                if self.attempts == 1:
                    raise RuntimeError("test cleanup failure")

            session.close_callback = close
            self.session = session
            return self.session

    factory = _FlakyCleanupFactory()
    raising_policy = _AttackPolicyFactory(agent_factory=_RaisingAgent)
    with pytest.raises(BaseExceptionGroup) as caught:
        _runner(
            suite=_suite(matches=1),
            factory=factory,
            assignments=_assignments(candidate_factory=raising_policy),
        ).run()
    assert [str(error) for error in caught.value.exceptions] == [
        "agent callback failed (decision_agent); details redacted",
        "benchmark match cleanup failed: test cleanup failure",
    ]
    cleanup_error = caught.value.exceptions[1]
    assert isinstance(cleanup_error, BenchmarkCleanupError)
    assert cleanup_error.session is factory.session
    cleanup_error.retry_cleanup()
    assert cleanup_error.session.closed is True


def test_successful_episode_cleanup_failure_retains_retryable_session():
    class _FlakySuccessfulFactory(_FakeMatchFactory):
        def __init__(self):
            super().__init__()
            self.attempts = 0

        def open_match(self, request):
            session = super().open_match(request)

            def close():
                self.attempts += 1
                if self.attempts == 1:
                    raise RuntimeError("successful-match cleanup failed")

            session.close_callback = close
            return session

    factory = _FlakySuccessfulFactory()
    with pytest.raises(BenchmarkCleanupError) as caught:
        _runner(suite=_suite(matches=1), factory=factory).run()

    assert caught.value.session.closed is False
    assert isinstance(caught.value.cleanup_cause, RuntimeError)
    caught.value.retry_cleanup()
    assert caught.value.session.closed is True
    assert factory.attempts == 2


def test_execution_and_all_policy_and_match_cleanup_failures_are_preserved():
    class _RaisingAgent:
        def select_action(self, observation, legal_actions):
            raise RuntimeError("policy execution failed")

    class _FlakyPolicyFactory(_AttackPolicyFactory):
        def __init__(self, *, agent_factory=_AttackAgent, label: str):
            super().__init__(agent_factory=agent_factory)
            self.label = label
            self.attempts = 0

        def open_policy(self, request):
            session = super().open_policy(request)

            def close():
                self.attempts += 1
                if self.attempts == 1:
                    raise RuntimeError(f"{self.label} cleanup failed")
                self.closed.append("closed")

            session.close_callback = close
            return session

    class _FlakyMatchFactory(_FakeMatchFactory):
        def __init__(self):
            super().__init__()
            self.attempts = 0

        def open_match(self, request):
            session = super().open_match(request)

            def close():
                self.attempts += 1
                if self.attempts == 1:
                    raise RuntimeError("match cleanup failed")
                self.closed.append(request.match_id)

            session.close_callback = close
            return session

    candidate = _FlakyPolicyFactory(agent_factory=_RaisingAgent, label="candidate")
    reference = _FlakyPolicyFactory(label="reference")
    match_factory = _FlakyMatchFactory()
    with pytest.raises(BaseExceptionGroup) as caught:
        _runner(
            suite=_suite(matches=1),
            factory=match_factory,
            assignments=_assignments(
                candidate_factory=candidate, reference_factory=reference
            ),
        ).run()

    assert str(caught.value.exceptions[0]) == (
        "agent callback failed (decision_agent); details redacted"
    )
    cleanup_errors = caught.value.exceptions[1:]
    assert [error.resource_kind for error in cleanup_errors] == [
        "policy",
        "policy",
        "match",
    ]
    assert [str(error) for error in cleanup_errors] == [
        "benchmark policy cleanup failed: reference cleanup failed",
        "benchmark policy cleanup failed: candidate cleanup failed",
        "benchmark match cleanup failed: match cleanup failed",
    ]
    for error in cleanup_errors:
        error.retry_cleanup()
        assert error.session.closed is True


def test_match_factory_retains_ownership_until_it_returns_a_valid_session():
    class _OpenFailureFactory:
        component = ComponentMetadata("open-failure", "1")

        def __init__(self):
            self.partial_resource_closed = False

        def open_match(self, request):
            try:
                raise RuntimeError("test open failure")
            finally:
                self.partial_resource_closed = True

    opening = _OpenFailureFactory()
    with pytest.raises(RuntimeError, match="test open failure"):
        _runner(suite=_suite(matches=1), factory=opening).run()
    assert opening.partial_resource_closed is True

    class _MalformedSession:
        def __init__(self):
            self.close_called = False

        def close(self):
            self.close_called = True

    malformed = _MalformedSession()

    class _MalformedFactory:
        component = ComponentMetadata("malformed", "1")

        def open_match(self, request):
            return malformed

    with pytest.raises(TypeError, match="must return BenchmarkMatchSession"):
        _runner(suite=_suite(matches=1), factory=_MalformedFactory()).run()
    # The runner does not guess ownership semantics for an object outside the
    # factory contract; the factory remains responsible for it.
    assert malformed.close_called is False


def test_runtime_role_binding_mismatch_fails_closed_after_cleanup():
    class _SwappedTeamFactory(_FakeMatchFactory):
        def open_match(self, request):
            session = super().open_match(request)
            raw_receipt = session.receipt.to_dict()
            bindings = raw_receipt["role_bindings"]
            bindings["attacker"], bindings["defender"] = (
                bindings["defender"],
                bindings["attacker"],
            )
            session.receipt = BenchmarkExecutionReceipt.from_dict(raw_receipt)
            session.role_bindings = BattleRoleBijection(
                attacker_team_ref=session.role_bindings.defender_team_ref,
                defender_team_ref=session.role_bindings.attacker_team_ref,
            )
            return session

    factory = _SwappedTeamFactory()
    with pytest.raises(ValueError, match="role bindings disagree with observation"):
        _runner(suite=_suite(matches=1), factory=factory).run()

    assert factory.closed == ["match-01"]


def test_report_validator_rejects_fabricated_partial_results_and_tampering(tmp_path):
    report = _runner().run()

    tampered = deepcopy(report)
    tampered["matches"][0]["status"] = "not_completed"
    tampered["matches"][0]["not_completed_reason"] = "stale_limit"
    with pytest.raises(
        ValueError, match="incomplete record must not contain an outcome"
    ):
        validate_benchmark_run_report(tampered)

    tampered = deepcopy(report)
    tampered["summary"]["scores"][0]["wins"] += 1
    with pytest.raises(ValueError, match="summary.*disagrees"):
        validate_benchmark_run_report(tampered)

    tampered = deepcopy(report)
    tampered["provenance"]["contracts"]["observation"] = "fabricated/1"
    with pytest.raises(ValueError, match="contract provenance disagrees"):
        validate_benchmark_run_report(tampered)

    tampered = deepcopy(report)
    tampered["matches"][0]["execution_receipt"]["fixture_descriptor_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="receipt fixture digest disagrees"):
        validate_benchmark_run_report(tampered, suite=_suite())

    tampered = deepcopy(report)
    tampered["matches"][0]["execution_receipt"]["role_bindings"]["attacker"] = 0
    with pytest.raises(TypeError, match="opaque battle reference"):
        validate_benchmark_run_report(tampered)

    path = tmp_path / "run.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    assert load_benchmark_run_report(path) == report


def test_existing_run_metadata_ids_are_not_narrowed_by_benchmark_contract():
    report = _runner(metadata=_metadata(run_id="benchmark run 1")).run()

    assert report["run_id"] == "benchmark run 1"
    validate_benchmark_run_report(report)


def test_run_metadata_schema_overlap_is_exact_for_runner_and_loader():
    metadata = _metadata().to_dict()
    metadata["schemas"]["observation"] = "fabricated-observation/999"
    with pytest.raises(ValueError, match="schema 'observation' disagrees"):
        _runner(suite=_suite(matches=1), metadata=metadata)

    report = _runner(suite=_suite(matches=1)).run()
    report["provenance"]["run_metadata"]["schemas"]["observation"] = (
        "fabricated-observation/999"
    )
    with pytest.raises(ValueError, match="schema 'observation' disagrees"):
        validate_benchmark_run_report(report)


def test_run_v2_compatibility_matrix_is_literal_and_stable(monkeypatch, tmp_path):
    expected = {
        "action": "soc-actions/1",
        "agent_episode": "soc-agent-episode/1",
        "agent_transition": "soc-agent-transition/1",
        "benchmark_execution_receipt": "soc-benchmark-execution-receipt/2",
        "benchmark_policy_request": "soc-benchmark-policy-request/1",
        "benchmark_run": "soc-benchmark-run/2",
        "benchmark_suite": "soc-benchmark-suite/1",
        "fixture": "soc-battle-fixture/1",
        "legal_actions": "soc-agent-legal-actions/1",
        "legal_targets": "soc-agent-legal-targets/1",
        "observation": "soc-agent-observation/2",
        "opaque_battle_identity": "soc-opaque-battle-identity/1",
        "protocol": "soc-rl/0.1",
        "run_metadata": "soc-run-metadata/1",
        "sanitized_transition": "soc-sanitized-transition-outcome/3",
    }
    report = _runner(suite=_suite(matches=1)).run()
    stored = tmp_path / "stable-run-v2.json"
    stored.write_text(json.dumps(report), encoding="utf-8")
    assert benchmark_contract_versions() == expected

    # Simulate later imported runtime constants changing. Stored run/2
    # validation must continue to use its frozen matrix.
    monkeypatch.setattr(
        benchmark_module, "ACTION_SCHEMA", "future-action/9", raising=False
    )
    monkeypatch.setattr(
        benchmark_module, "AGENT_EPISODE_SCHEMA", "future-episode/9", raising=False
    )
    monkeypatch.setattr(
        benchmark_module, "OBSERVATION_SCHEMA", "future-observation/9", raising=False
    )
    monkeypatch.setattr(
        benchmark_module, "RUN_METADATA_SCHEMA", "future-metadata/9", raising=False
    )
    assert benchmark_contract_versions() == expected
    validate_benchmark_run_report(report, suite=_suite(matches=1))
    assert load_benchmark_run_report(stored) == report
