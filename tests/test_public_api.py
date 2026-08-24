from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import soc_rl
from soc_rl import benchmarks, content, fixtures, stochastic_qualification
from soc_rl.env import BattleEnv
from soc_rl.fake_bridge import FakeBridgeState


ROOT = Path(__file__).resolve().parents[1]


class _DirectClient:
    def __init__(self) -> None:
        self.state = FakeBridgeState()

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return self.state.call(method, dict(params or {}))


def test_public_contract_modules_are_stable_top_level_exports() -> None:
    expected = {
        *fixtures.__all__,
        *benchmarks.__all__,
        *content.__all__,
        *stochastic_qualification.__all__,
    }

    assert expected <= set(soc_rl.__all__)
    assert len(soc_rl.__all__) == len(set(soc_rl.__all__))
    for name in expected:
        if name in fixtures.__all__:
            source = fixtures
        elif name in benchmarks.__all__:
            source = benchmarks
        elif name in content.__all__:
            source = content
        else:
            source = stochastic_qualification
        assert getattr(soc_rl, name) is getattr(source, name)

    assert soc_rl.RollbackCleanupError.__module__ == "soc_rl.env"


def test_core_import_does_not_import_or_require_gymnasium() -> None:
    code = """
import builtins
import sys

real_import = builtins.__import__
def without_gym(name, *args, **kwargs):
    if name == 'gymnasium' or name.startswith('gymnasium.'):
        raise ModuleNotFoundError('gymnasium intentionally unavailable')
    return real_import(name, *args, **kwargs)

builtins.__import__ = without_gym
import soc_rl
assert 'soc_rl.gymnasium_env' not in sys.modules
assert hasattr(soc_rl, 'BenchmarkRunner')
assert hasattr(soc_rl, 'validate_fixture_descriptor')
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(ROOT / "src")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr


def test_runtime_protocols_keep_policy_engine_and_fair_capabilities_separate() -> None:
    client = _DirectClient()
    policy = soc_rl.AgentEnvironment(
        BattleEnv(client),  # type: ignore[arg-type]
        target_selectors={},
    )
    engine = soc_rl.IsolatedSimulationEnv(client, "sim-protocol")  # type: ignore[arg-type]
    continuation = soc_rl.StochasticContinuation(
        _session=object(),  # type: ignore[arg-type]
        _owner_token=object(),
        _continuation_id="continuation-protocol",
        _request_id="request-protocol",
        _depth=0,
    )

    assert isinstance(policy, soc_rl.PolicyEnvironment)
    assert not isinstance(policy, soc_rl.EngineController)
    assert not isinstance(policy, soc_rl.FairSearchNode)
    assert isinstance(engine, soc_rl.EngineController)
    assert callable(engine.clone)
    assert callable(engine.fork)
    assert not isinstance(engine, soc_rl.PolicyEnvironment)
    assert not isinstance(engine, soc_rl.FairSearchNode)
    assert isinstance(continuation, soc_rl.FairSearchNode)
    assert not isinstance(continuation, soc_rl.PolicyEnvironment)
    assert not isinstance(continuation, soc_rl.EngineController)


def test_v1_capability_method_surfaces_are_closed() -> None:
    def public_methods(contract: type[object]) -> set[str]:
        return {
            name
            for name, value in contract.__dict__.items()
            if not name.startswith("_") and callable(value)
        }

    assert public_methods(soc_rl.PolicyEnvironment) == {
        "observe",
        "legal_actions",
        "step",
    }
    assert public_methods(soc_rl.EngineController) == {
        "snapshot",
        "restore",
        "clone",
        "fork",
        "state_hash",
        "simulate",
    }
    assert public_methods(soc_rl.FairSearchNode) == {
        "observe",
        "legal_actions",
        "fair_branch",
    }

    # The concrete policy facade may carry private race-control state, but it must
    # not grow a public controller/diagnostic method without a contract decision.
    assert {
        name
        for name, value in soc_rl.AgentEnvironment.__dict__.items()
        if not name.startswith("_") and callable(value)
    } == {"observe", "legal_actions", "step"}
