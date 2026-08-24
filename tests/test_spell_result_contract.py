from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

import pytest

from soc_rl.actions import validate_action, validate_spell_target_options
from soc_rl.env import BattleEnv
from soc_rl.fake_bridge import FakeBattle, FakeBridgeState


class _DirectClient:
    def __init__(self, state: FakeBridgeState | None = None) -> None:
        self.state = state or FakeBridgeState()

    def call(self, method: str, params: Mapping[str, Any] | None = None) -> Any:
        return self.state.call(method, deepcopy(dict(params or {})))

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        assert sensitive_fields
        return self.state.call(method, deepcopy(dict(params)))


def test_public_spell_resolver_returns_structured_opaque_action() -> None:
    environment = BattleEnv(_DirectClient())  # type: ignore[arg-type]
    environment.observe()
    choice = deepcopy(environment.action_set().spell_actions[0])

    result = environment.try_resolve_spell_action(choice)

    assert result.resolved is True
    assert result.stale_action is False
    assert result.incomplete is False
    assert result.resolution_exhausted is False
    assert result.action is not None
    validate_action(result.action)
    assert result.action["team_ref"] == choice["team_ref"]
    assert result.action["commander_ref"] == choice["commander_ref"]
    assert len(result.action["targets"]) == choice["targeting"]["target_count"]
    assert not {
        "team_id",
        "troop_id",
        "state_hash",
        "controller_session",
        "decision_token",
    }.intersection(result.action)


def test_public_spell_resolver_reports_bounded_exhaustion_as_data() -> None:
    environment = BattleEnv(_DirectClient())  # type: ignore[arg-type]
    environment.observe()
    choice = deepcopy(environment.action_set().spell_actions[0])

    result = environment.try_resolve_spell_action(choice, max_nodes=1)

    assert result.resolved is False
    assert result.action is None
    assert result.stale_action is False
    assert result.incomplete is False
    assert result.resolution_exhausted is True
    assert result.resolution_nodes == 1


@pytest.mark.parametrize(
    ("field", "value", "error"),
    (
        ("spell_id", "99", TypeError),
        ("stale", 0, TypeError),
        ("complete", 1, TypeError),
        ("can_cast", "false", TypeError),
        ("options_complete", None, TypeError),
        ("target_count", True, TypeError),
        ("target_index", "0", TypeError),
    ),
)
def test_spell_target_options_reject_coercible_wire_scalars(
    field: str, value: object, error: type[Exception]
) -> None:
    raw = FakeBattle().spell_target_options([])
    raw[field] = value

    with pytest.raises(error):
        validate_spell_target_options(raw)


def test_stale_spell_target_mask_keeps_full_strict_opaque_envelope() -> None:
    raw = FakeBattle().stale_spell_target_options([], "decision_point_stale")

    validate_spell_target_options(raw)
    assert raw["actor"] == {
        "troop_ref": None,
        "team_ref": None,
        "commander_ref": None,
    }
    assert not {
        "state_hash",
        "battle_identifier",
        "controller_session",
        "decision_token",
    }.intersection(raw)

    leaked = deepcopy(raw)
    leaked["stale_reason"] = "ReflectionException: SecretCommander"
    with pytest.raises(ValueError, match="unsupported spell stale reason"):
        validate_spell_target_options(leaked)

    invalid_boolean = deepcopy(raw)
    invalid_boolean["options_complete"] = "false"
    with pytest.raises(TypeError, match="options_complete must be a boolean"):
        validate_spell_target_options(invalid_boolean)
