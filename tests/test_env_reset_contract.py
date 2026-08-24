from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from soc_rl.env import BattleEnv
from soc_rl.fake_bridge import FakeBattle, FakeBridgeState
from soc_rl.observation import policy_view


class ResetClient:
    def __init__(self, *, reset_supported: bool) -> None:
        self.reset_supported = reset_supported
        self.calls: list[tuple[str, dict[str, Any] | None]] = []
        self.capability_payload = FakeBridgeState().call("capabilities", {})
        self.capability_payload["battle_reset"] = reset_supported

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, params))
        if method == "capabilities":
            return deepcopy(self.capability_payload)
        if method == "battle.reset":
            return {
                "observation": policy_view(FakeBattle().observe()),
                "info": {"effective_seed": params["seed"] if params else None},
            }
        raise AssertionError(f"unexpected method {method}")


def test_reset_is_capability_gated_before_calling_unsupported_real_backend():
    client = ResetClient(reset_supported=False)
    env = BattleEnv(client)  # type: ignore[arg-type]

    with pytest.raises(NotImplementedError, match="does not support"):
        env.reset(seed=7)

    assert client.calls == [("capabilities", None)]


@pytest.mark.parametrize("seed", [True, 1.0, "1"])
def test_reset_rejects_coercible_seed_types_before_rpc(seed):
    client = ResetClient(reset_supported=True)
    env = BattleEnv(client)  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="seed must be an integer"):
        env.reset(seed=seed)

    assert client.calls == []


def test_reset_rejects_negative_seed_and_non_mapping_scenario_before_rpc():
    client = ResetClient(reset_supported=True)
    env = BattleEnv(client)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="non-negative"):
        env.reset(seed=-1)
    with pytest.raises(TypeError, match="scenario must be an object"):
        env.reset(scenario=[])  # type: ignore[arg-type]

    assert client.calls == []


def test_reset_preserves_explicit_scenario_mapping_and_validates_response():
    client = ResetClient(reset_supported=True)
    env = BattleEnv(client)  # type: ignore[arg-type]

    result = env.reset(seed=11, scenario={})

    assert result.info == {"effective_seed": 11}
    assert client.calls == [
        ("capabilities", None),
        ("battle.reset", {"seed": 11, "scenario": {}}),
    ]
