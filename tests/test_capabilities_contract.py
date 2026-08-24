from __future__ import annotations

from copy import deepcopy
import re
from pathlib import Path
from typing import Any

import pytest

import soc_rl.capabilities as capability_contract
from soc_rl.capabilities import (
    CAPABILITY_PROFILES,
    CAPABILITY_SCHEMA,
    FAKE_CAPABILITY_PROFILE,
    REFLECTION_LIVE_CAPABILITY_PROFILE,
    REFLECTION_NO_BATTLE_CAPABILITY_PROFILE,
    UNBOUND_CAPABILITY_PROFILE,
    validate_capabilities,
)
from soc_rl.env import LiveBattleEnv
from soc_rl.fake_bridge import FakeBridgeState


ROOT = Path(__file__).resolve().parents[1]
REFLECTION_ADAPTER = (
    ROOT / "bridge/SocRlBridge/Game/ReflectionSocGameAdapter.cs"
)
UNBOUND_ADAPTER = ROOT / "bridge/SocRlBridge/Game/UnboundGameAdapter.cs"


class _StaticClient:
    def __init__(self, result: Any) -> None:
        self.result = result

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        assert method == "capabilities"
        assert params is None
        return deepcopy(self.result)


def _profile_payload(profile: str) -> dict[str, Any]:
    fields = capability_contract._CAPABILITY_PROFILE_FIELDS[profile]
    payload: dict[str, Any] = {}
    for field in fields:
        if field == "schema":
            payload[field] = CAPABILITY_SCHEMA
        elif field == "adapter_profile":
            payload[field] = profile
        elif field == "action_surface_complete":
            payload[field] = (
                None if profile == REFLECTION_LIVE_CAPABILITY_PROFILE else False
            )
        elif field in capability_contract._SCHEMA_VALUES:
            payload[field] = capability_contract._SCHEMA_VALUES[field]
        elif field in capability_contract._TEXT_FIELDS:
            payload[field] = (
                "reflection-vtest" if field == "adapter" else "contract-value"
            )
        elif field in capability_contract._OPTIONAL_TEXT_FIELDS:
            payload[field] = None
        elif field in capability_contract._INTEGER_FIELDS:
            payload[field] = 0
        elif field in capability_contract._STRING_LIST_FIELDS:
            payload[field] = list(
                capability_contract._SUPPORTED_ACTION_TYPES_BY_PROFILE[profile]
            )
        else:
            payload[field] = False
    payload.update(capability_contract._PROFILE_DISCRIMINANTS[profile])
    for field, expected in capability_contract._EXACT_CAPABILITY_VALUES.items():
        if field in payload:
            payload[field] = expected
    for field in capability_contract._FRAME_QUALIFICATION_IMPLEMENTATION_FIELDS:
        payload[field] = (
            capability_contract._FRAME_QUALIFICATION_IMPLEMENTED_BY_PROFILE[
                profile
            ]
        )
    for field in capability_contract._FOUNDATION_IMPLEMENTATION_FIELDS:
        payload[field] = capability_contract._FOUNDATION_IMPLEMENTED_BY_PROFILE[
            profile
        ]
    return payload


def _csharp_capability_fields() -> dict[str, frozenset[str]]:
    reflection = REFLECTION_ADAPTER.read_text(encoding="utf-8")
    method_start = reflection.index("public object Capabilities()")
    method_end = reflection.index("public object HandleBattleRequest(", method_start)
    method = reflection[method_start:method_end]
    live_marker = """            return new
            {
                schema = CapabilitySchema,
                adapter_profile = ReflectionLiveCapabilityProfile,"""
    live_start = method.index(live_marker)
    reflection_no_battle = method[:live_start]
    reflection_live = method[live_start:]

    unbound = UNBOUND_ADAPTER.read_text(encoding="utf-8")
    unbound_start = unbound.index("public object Capabilities()")
    unbound_end = unbound.index("public object HandleBattleRequest(", unbound_start)
    unbound_method = unbound[unbound_start:unbound_end]

    return {
        REFLECTION_NO_BATTLE_CAPABILITY_PROFILE: frozenset(
            re.findall(r"^\s{20}([a-z]\w*)\s*=", reflection_no_battle, re.MULTILINE)
        ),
        REFLECTION_LIVE_CAPABILITY_PROFILE: frozenset(
            re.findall(r"^\s{16}([a-z]\w*)\s*=", reflection_live, re.MULTILINE)
        ),
        UNBOUND_CAPABILITY_PROFILE: frozenset(
            re.findall(r"^\s{16}([a-z]\w*)\s*=", unbound_method, re.MULTILINE)
        ),
    }


def test_all_four_capability_profiles_are_closed_and_accepted() -> None:
    assert set(capability_contract._CAPABILITY_PROFILE_FIELDS) == set(
        CAPABILITY_PROFILES
    )
    for profile in CAPABILITY_PROFILES:
        payload = _profile_payload(profile)
        validate_capabilities(payload)


def test_all_csharp_producers_emit_the_exact_profile_field_sets() -> None:
    producer_fields = _csharp_capability_fields()
    for profile, fields in producer_fields.items():
        assert fields == capability_contract._CAPABILITY_PROFILE_FIELDS[profile]

    reflection = REFLECTION_ADAPTER.read_text(encoding="utf-8")
    unbound = UNBOUND_ADAPTER.read_text(encoding="utf-8")
    assert 'CapabilitySchema = "soc-capabilities/4"' in reflection
    assert reflection.count(
        'fair_stochastic_qualification_core_report_schema = '
        '"soc-fair-stochastic-qualification-core-report/4"'
    ) == 2
    for operation in ("begin", "check", "finalize", "abort"):
        assert reflection.count(
            "battle_sim_fair_stochastic_qualification_frame_"
            f"{operation}_implemented = true"
        ) == 2
    assert '"reflection_no_battle"' in reflection
    assert 'ReflectionLiveCapabilityProfile = "reflection_live"' in reflection
    assert 'CapabilitySchema = "soc-capabilities/4"' in unbound
    assert (
        'fair_stochastic_qualification_core_report_schema = '
        '"soc-fair-stochastic-qualification-core-report/4"'
    ) in unbound
    for operation in ("begin", "check", "finalize", "abort"):
        assert (
            "battle_sim_fair_stochastic_qualification_frame_"
            f"{operation}_implemented = false"
        ) in unbound
    assert 'CapabilityProfile = "unbound"' in unbound


def test_fake_producer_emits_and_validates_its_complete_profile() -> None:
    capabilities = FakeBridgeState().call("capabilities", {})

    assert CAPABILITY_SCHEMA == "soc-capabilities/4"
    assert capabilities["schema"] == CAPABILITY_SCHEMA
    assert capabilities["adapter_profile"] == FAKE_CAPABILITY_PROFILE
    assert set(capabilities) == capability_contract._CAPABILITY_PROFILE_FIELDS[
        FAKE_CAPABILITY_PROFILE
    ]
    validate_capabilities(capabilities)

    # Implementation, productive availability, and qualification are independent.
    assert capabilities["battle_sim_fair_stochastic_runtime_preflight"] is False
    assert (
        capabilities["battle_sim_fair_stochastic_runtime_preflight_implemented"]
        is True
    )
    assert capabilities["fair_stochastic_probe_qualified"] is False
    for field in capability_contract._FRAME_QUALIFICATION_IMPLEMENTATION_FIELDS:
        assert capabilities[field] is False


def test_capability_v4_pins_the_fair_qualification_core_report_v4() -> None:
    assert capability_contract._SCHEMA_VALUES[
        "fair_stochastic_qualification_core_report_schema"
    ] == "soc-fair-stochastic-qualification-core-report/4"


def test_capability_v4_pins_opaque_policy_foundation_contracts() -> None:
    assert {
        field: capability_contract._SCHEMA_VALUES[field]
        for field in (
            "battle_sim_metrics_schema",
            "controller_session_schema",
            "decision_binding_schema",
            "opaque_battle_identity_schema",
            "raw_observation_schema",
            "spell_catalog_schema",
            "troop_ability_catalog_schema",
        )
    } == {
        "battle_sim_metrics_schema": "soc-sim-metrics/1",
        "controller_session_schema": "soc-controller-session/1",
        "decision_binding_schema": "soc-decision-binding/1",
        "opaque_battle_identity_schema": "soc-opaque-battle-identity/1",
        "raw_observation_schema": "soc-battle-raw/2",
        "spell_catalog_schema": "soc-spell-catalog/1",
        "troop_ability_catalog_schema": "soc-troop-ability-catalog/1",
    }


def test_capability_v4_pins_all_frame_qualification_wire_contracts() -> None:
    assert {
        field: capability_contract._SCHEMA_VALUES[field]
        for field in capability_contract._SCHEMA_VALUES
        if field.startswith("fair_stochastic_qualification_frame_")
    } == {
        "fair_stochastic_qualification_frame_abort_request_schema": (
            "soc-fair-stochastic-frame-qualification-lease-abort-request/1"
        ),
        "fair_stochastic_qualification_frame_abort_response_schema": (
            "soc-fair-stochastic-frame-qualification-lease-abort/1"
        ),
        "fair_stochastic_qualification_frame_begin_request_schema": (
            "soc-fair-stochastic-frame-qualification-lease-begin-request/1"
        ),
        "fair_stochastic_qualification_frame_begin_response_schema": (
            "soc-fair-stochastic-frame-qualification-lease-begin/1"
        ),
        "fair_stochastic_qualification_frame_check_request_schema": (
            "soc-fair-stochastic-frame-qualification-lease-check-request/1"
        ),
        "fair_stochastic_qualification_frame_check_response_schema": (
            "soc-fair-stochastic-frame-qualification-lease-check/1"
        ),
        "fair_stochastic_qualification_frame_finalize_request_schema": (
            "soc-fair-stochastic-frame-qualification-lease-finalize-request/1"
        ),
        "fair_stochastic_qualification_frame_finalize_response_schema": (
            "soc-fair-stochastic-frame-qualification-lease-finalize/1"
        ),
    }


@pytest.mark.parametrize("profile", sorted(CAPABILITY_PROFILES))
def test_frame_qualification_implementation_flags_are_profile_exact(
    profile: str,
) -> None:
    expected = capability_contract._FRAME_QUALIFICATION_IMPLEMENTED_BY_PROFILE[
        profile
    ]
    capabilities = _profile_payload(profile)

    for field in capability_contract._FRAME_QUALIFICATION_IMPLEMENTATION_FIELDS:
        assert capabilities[field] is expected
        hostile = deepcopy(capabilities)
        hostile[field] = not expected
        with pytest.raises(ValueError, match=field):
            validate_capabilities(hostile)


@pytest.mark.parametrize("profile", sorted(CAPABILITY_PROFILES))
def test_opaque_foundation_implementation_flags_are_profile_exact(
    profile: str,
) -> None:
    expected = capability_contract._FOUNDATION_IMPLEMENTED_BY_PROFILE[profile]
    capabilities = _profile_payload(profile)

    for field in capability_contract._FOUNDATION_IMPLEMENTATION_FIELDS:
        assert capabilities[field] is expected
        hostile = deepcopy(capabilities)
        hostile[field] = not expected
        with pytest.raises(ValueError, match=field):
            validate_capabilities(hostile)


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("battle_step", "true"),
        ("battle_step", 1),
        ("game_bound", "false"),
        ("game_bound", 0),
    ),
)
def test_capability_booleans_reject_truthy_and_falsy_coercions(
    field: str, value: object
) -> None:
    capabilities = FakeBridgeState().call("capabilities", {})
    capabilities[field] = value

    with pytest.raises(TypeError, match=rf"{field} must be a boolean"):
        validate_capabilities(capabilities)


@pytest.mark.parametrize(
    ("field", "hostile_value"),
    tuple(
        (
            field,
            not expected if isinstance(expected, bool) else "attacker_controlled",
        )
        for field, expected in sorted(
            capability_contract._EXACT_CAPABILITY_VALUES.items()
        )
    ),
)
def test_capability_v4_rejects_safety_claim_escalation(
    field: str, hostile_value: object
) -> None:
    profile = next(
        profile
        for profile, fields in capability_contract._CAPABILITY_PROFILE_FIELDS.items()
        if field in fields
    )
    capabilities = _profile_payload(profile)
    capabilities[field] = hostile_value

    with pytest.raises(ValueError, match=field):
        validate_capabilities(capabilities)


@pytest.mark.parametrize(
    "field",
    (
        "agent_observation_hidden_rng",
        "engine_state_policy_exposed",
        "battle_sim_fair_stochastic_branch",
        "fair_stochastic_probe_qualified",
        "competitive_search_ready",
        "search_ready",
    ),
)
def test_live_environment_blocks_hostile_capability_producer_claims(
    field: str,
) -> None:
    capabilities = FakeBridgeState().call("capabilities", {})
    capabilities[field] = True
    environment = LiveBattleEnv(  # type: ignore[arg-type]
        _StaticClient(capabilities)
    )

    with pytest.raises(ValueError, match=field):
        environment.capabilities()


@pytest.mark.parametrize(
    "field",
    sorted(capability_contract._SCHEMA_VALUES),
)
def test_every_advertised_contract_schema_is_exact(field: str) -> None:
    profile = next(
        profile
        for profile, fields in capability_contract._CAPABILITY_PROFILE_FIELDS.items()
        if field in fields
    )
    capabilities = _profile_payload(profile)
    capabilities[field] = "soc-stale-or-unknown/999"

    with pytest.raises(ValueError, match=field):
        validate_capabilities(capabilities)


@pytest.mark.parametrize(
    "stale_schema",
    ("soc-capabilities/1", "soc-capabilities/2", "soc-capabilities/3"),
)
def test_capability_v4_rejects_closed_predecessor_schemas(
    stale_schema: str,
) -> None:
    capabilities = FakeBridgeState().call("capabilities", {})
    capabilities["schema"] = stale_schema

    with pytest.raises(ValueError, match="unsupported capability schema"):
        validate_capabilities(capabilities)


def test_capability_schema_unknown_and_missing_fields_fail_closed() -> None:
    capabilities = FakeBridgeState().call("capabilities", {})

    wrong_schema = deepcopy(capabilities)
    wrong_schema["schema"] = "soc-capabilities/0"
    with pytest.raises(ValueError, match="unsupported capability schema"):
        validate_capabilities(wrong_schema)

    unknown = deepcopy(capabilities)
    unknown["future_claim"] = True
    with pytest.raises(ValueError, match=r"unknown=\['future_claim'\]"):
        validate_capabilities(unknown)

    missing = deepcopy(capabilities)
    missing.pop("battle_step")
    with pytest.raises(ValueError, match=r"missing=\['battle_step'\]"):
        validate_capabilities(missing)


@pytest.mark.parametrize(
    "result",
    (
        [],
        {"schema": CAPABILITY_SCHEMA},
        {
            **FakeBridgeState().call("capabilities", {}),
            "adapter_profile": "unknown",
        },
        {
            **FakeBridgeState().call("capabilities", {}),
            "battle_sim_batch_branch_step_max": True,
        },
    ),
)
def test_live_environment_never_returns_unvalidated_capabilities(result: Any) -> None:
    environment = LiveBattleEnv(_StaticClient(result))  # type: ignore[arg-type]

    with pytest.raises((TypeError, ValueError)):
        environment.capabilities()


def test_live_environment_returns_a_validated_owned_mapping() -> None:
    source = FakeBridgeState().call("capabilities", {})
    environment = LiveBattleEnv(_StaticClient(source))  # type: ignore[arg-type]

    result = environment.capabilities()

    assert result == source
    assert result is not source
    validate_capabilities(result)
