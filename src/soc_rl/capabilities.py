"""Closed, versioned bridge capability negotiation.

Capabilities are controller metadata, not policy input.  The four adapter profiles
have deliberately distinct field sets because an unbound transport cannot make the
same claims as a reflection adapter or the deterministic fake.  Within one profile,
``soc-capabilities/4`` is closed: adding or removing a top-level field requires a
new capability schema.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, TypeAlias

from .actions import (
    ACTION_SCHEMA,
    ACTION_SET_INCOMPLETE_REASON_SCHEMA,
    ACTION_TYPES,
    STALE_REASON_SCHEMA,
)
from .agents.contracts import LEGAL_ACTION_SET_SCHEMA
from .decision_binding import CONTROLLER_SESSION_SCHEMA, DECISION_BINDING_SCHEMA
from .content import (
    CONTENT_DESCRIBE_REQUEST_SCHEMA,
    CONTENT_DESCRIBE_SCHEMA,
    CONTENT_LIST_REQUEST_SCHEMA,
    CONTENT_LIST_SCHEMA,
    CONTENT_PROBE_REQUEST_SCHEMA,
    CONTENT_PROBE_SCHEMA,
)
from .engine_state import (
    ENGINE_STATE_FORK_SCHEMA,
    ENGINE_STATE_HANDLE_SCHEMA,
    ENGINE_STATE_HASH_SCHEMA,
    ENGINE_STATE_STEP_SCHEMA,
    EXACT_REPLAY_TRANSITION_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_SCHEMA,
    FIXED_HIDDEN_RNG_EXACT_REPLAY,
    SANITIZED_TRANSITION_SCHEMA,
    SIMULATION_METRICS_SCHEMA,
)
from .fixtures import FIXTURE_EXECUTION_SCHEMA, FIXTURE_PROBE_SCHEMA
from .observation import (
    AGENT_OBSERVATION_SCHEMA,
    OBSERVATION_SCHEMA,
    RAW_OBSERVATION_SCHEMA,
    SPELL_CATALOG_SCHEMA,
    TROOP_ABILITY_CATALOG_SCHEMA,
)
from .opaque_identity import OPAQUE_BATTLE_IDENTITY_SCHEMA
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
from .stochastic import (
    FAIR_STOCHASTIC_BRANCH_COMMIT_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_BRANCH_COMMIT_SCHEMA,
    FAIR_STOCHASTIC_LIFECYCLE_METRICS_SCHEMA,
    FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_PROBE_SCHEMA,
    FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA,
    FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA,
    FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
    STOCHASTIC_CONTINUATION_REFERENCE_REQUEST_SCHEMA,
    STOCHASTIC_CONTINUATION_SCHEMA,
)


CAPABILITY_SCHEMA = "soc-capabilities/4"
REFLECTION_NO_BATTLE_CAPABILITY_PROFILE = "reflection_no_battle"
REFLECTION_LIVE_CAPABILITY_PROFILE = "reflection_live"
UNBOUND_CAPABILITY_PROFILE = "unbound"
FAKE_CAPABILITY_PROFILE = "fake"

CapabilityProfile: TypeAlias = Literal[
    "reflection_no_battle",
    "reflection_live",
    "unbound",
    "fake",
]
CAPABILITY_PROFILES = frozenset(
    {
        REFLECTION_NO_BATTLE_CAPABILITY_PROFILE,
        REFLECTION_LIVE_CAPABILITY_PROFILE,
        UNBOUND_CAPABILITY_PROFILE,
        FAKE_CAPABILITY_PROFILE,
    }
)


_COMMON_CAPABILITY_FIELDS = frozenset(
    """
    schema
    adapter_profile
    action_incomplete_reason_schema
    action_schema
    action_set_wire_schema
    action_surface_complete
    agent_observation_hidden_rng
    agent_observation_schema
    battle_fixture_create
    battle_fixture_execution_schema
    battle_fixture_probe
    battle_fixture_probe_schema
    battle_fixture_status
    battle_legal_actions
    battle_observe
    battle_reset
    battle_sim_batch_branch_step
    battle_sim_batch_branch_step_max
    battle_sim_clone_state
    battle_sim_engine_state_hash
    battle_sim_engine_state_step
    battle_sim_engine_state_step_schema
    battle_sim_fair_stochastic_branch
    battle_sim_fair_stochastic_branch_commit_implemented
    battle_sim_fair_stochastic_branch_implemented
    battle_sim_fair_stochastic_branch_rollback_implemented
    battle_sim_fair_stochastic_continuations
    battle_sim_fair_stochastic_continuations_implemented
    battle_sim_fair_stochastic_metrics_implemented
    battle_sim_fair_stochastic_probe
    battle_sim_fair_stochastic_probe_implemented
    battle_sim_fair_stochastic_qualification_frame_abort_implemented
    battle_sim_fair_stochastic_qualification_frame_begin_implemented
    battle_sim_fair_stochastic_qualification_frame_check_implemented
    battle_sim_fair_stochastic_qualification_frame_finalize_implemented
    battle_sim_fair_stochastic_qualification_run
    battle_sim_fair_stochastic_qualification_run_implemented
    battle_sim_fair_stochastic_runtime_cache_metrics_implemented
    battle_sim_fair_stochastic_runtime_preflight
    battle_sim_fair_stochastic_runtime_preflight_implemented
    battle_sim_fair_stochastic_session_open
    battle_sim_fair_stochastic_session_open_implemented
    battle_sim_fair_stochastic_session_release_implemented
    battle_sim_fork
    battle_sim_fork_schema
    battle_sim_fork_status
    battle_sim_metrics_schema
    battle_sim_release_engine_state
    battle_sim_restore_state
    battle_sim_snapshot
    battle_state_restore
    battle_step
    chance_outcome_model
    competitive_search_ready
    controller_session_policy_exposed
    controller_session_schema
    decision_binding_policy_exposed
    decision_binding_required_for_policy_actions
    decision_binding_schema
    decision_lease_registry_implemented
    deterministic_replay
    engine_state_access
    engine_state_hash_schema
    engine_state_policy_exposed
    engine_state_schema
    engine_state_status
    exact_replay_policy_exposed
    exact_replay_rng_mode
    exact_replay_transition_schema
    fair_stochastic_branch_commit_request_schema
    fair_stochastic_branch_commit_schema
    fair_stochastic_branch_schema
    fair_stochastic_branch_status
    fair_stochastic_probe_qualified
    fair_stochastic_probe_request_schema
    fair_stochastic_probe_schema
    fair_stochastic_qualification_frame_abort_request_schema
    fair_stochastic_qualification_frame_abort_response_schema
    fair_stochastic_qualification_frame_begin_request_schema
    fair_stochastic_qualification_frame_begin_response_schema
    fair_stochastic_qualification_frame_check_request_schema
    fair_stochastic_qualification_frame_check_response_schema
    fair_stochastic_qualification_frame_finalize_request_schema
    fair_stochastic_qualification_frame_finalize_response_schema
    fair_stochastic_runtime_preflight_request_schema
    fair_stochastic_runtime_preflight_schema
    fair_stochastic_session_open_request_schema
    fair_stochastic_session_open_schema
    fair_stochastic_session_open_status
    game_bound
    legal_action_set_authority
    legal_action_set_schema
    observation_schema
    opaque_battle_identity_schema
    opaque_dynamic_identity_only
    opaque_identity_registry_implemented
    policy_facade_engine_controller_separated
    raw_observation_schema
    sanitized_transition_schema
    spell_catalog_schema
    stale_reason_schema
    stochastic_branch_sampling
    supported_action_types
    troop_ability_catalog_schema
    """.split()
)

_REFLECTION_NO_BATTLE_FIELDS = _COMMON_CAPABILITY_FIELDS | frozenset(
    """
    adapter
    atomic_branch_step
    attached_branching_safe
    bacteria_runtime_rebuild_on_restore
    battle_action_set
    battle_content_controller_only
    battle_content_describe
    battle_content_describe_request_schema
    battle_content_describe_schema
    battle_content_list
    battle_content_list_request_schema
    battle_content_list_schema
    battle_content_policy_exposed
    battle_content_probe
    battle_content_probe_request_schema
    battle_content_probe_schema
    battle_content_status
    battle_observation_profile
    battle_observe_raw
    battle_resolve_spell_choice
    battle_sim_branch_step
    battle_sim_create
    battle_sim_destroy
    battle_sim_metrics
    battle_sim_observation_profile
    battle_sim_spell_catalog
    battle_sim_step
    battle_sim_step_profile
    battle_sim_troop_ability_catalog
    battle_spell_catalog
    battle_spell_target_options
    battle_state_release
    battle_status
    battle_troop_ability_catalog
    binding_error
    branch_determinism_test
    branch_state_diff_diagnostics
    competitive_search_status
    fair_stochastic_agent_observation_schema
    fair_stochastic_continuation_reference_request_schema
    fair_stochastic_continuation_schema
    fair_stochastic_legal_action_schema
    fair_stochastic_lifecycle_metrics_schema
    fair_stochastic_qualification_core_report_schema
    fair_stochastic_qualification_run_request_schema
    fair_stochastic_qualification_run_status
    fair_stochastic_runtime_preflight_status
    isolated_simulation
    isolated_simulation_available
    isolated_simulation_client_dispatch_suppression
    isolated_simulation_drift_diagnostics
    isolated_simulation_probe
    isolated_simulation_status
    live_battle
    live_restore_renderer_safe
    rng_state_restore
    search_ready
    simulation_qualification
    spell_action_encoding
    """.split()
)

_REFLECTION_LIVE_FIELDS = _COMMON_CAPABILITY_FIELDS | frozenset(
    """
    action_surface_completeness
    adapter
    atomic_branch_step
    attached_branch_presentation_suppression
    attached_branching_safe
    attached_branching_scope
    bacteria_runtime_rebuild_on_restore
    battle_action_set
    battle_content_controller_only
    battle_content_describe
    battle_content_describe_request_schema
    battle_content_describe_schema
    battle_content_list
    battle_content_list_request_schema
    battle_content_list_schema
    battle_content_policy_exposed
    battle_content_probe
    battle_content_probe_request_schema
    battle_content_probe_schema
    battle_content_status
    battle_identifier
    battle_observation_profile
    battle_observe_raw
    battle_resolve_spell_choice
    battle_sim_branch_step
    battle_sim_create
    battle_sim_destroy
    battle_sim_metrics
    battle_sim_observation_profile
    battle_sim_spell_catalog
    battle_sim_step
    battle_sim_step_profile
    battle_sim_troop_ability_catalog
    battle_spell_catalog
    battle_spell_target_options
    battle_state_release
    battle_status
    battle_troop_ability_catalog
    branch_determinism_test
    branch_state_diff_diagnostics
    competitive_search_status
    deterministic_replay_status
    fair_stochastic_agent_observation_schema
    fair_stochastic_continuation_reference_request_schema
    fair_stochastic_continuation_schema
    fair_stochastic_legal_action_schema
    fair_stochastic_lifecycle_metrics_schema
    fair_stochastic_qualification_core_report_schema
    fair_stochastic_qualification_run_request_schema
    fair_stochastic_qualification_run_status
    fair_stochastic_runtime_preflight_status
    isolated_simulation
    isolated_simulation_available
    isolated_simulation_client_dispatch_suppression
    isolated_simulation_client_dispatch_suppression_scope
    isolated_simulation_context_freezing
    isolated_simulation_context_freezing_scope
    isolated_simulation_drift_diagnostics
    isolated_simulation_probe
    isolated_simulation_status
    isolated_simulation_step_settling
    isolated_simulation_step_settling_scope
    legal_action_set_authority
    live_battle
    live_restore_renderer_safe
    rng_state_restore
    search_ready
    search_ready_status
    simulation_backend
    simulation_qualification
    simulation_qualification_command
    spell_action_encoding
    """.split()
)

_UNBOUND_FIELDS = _COMMON_CAPABILITY_FIELDS | frozenset(
    """
    battle_content_controller_only
    battle_content_describe
    battle_content_describe_request_schema
    battle_content_describe_schema
    battle_content_list
    battle_content_list_request_schema
    battle_content_list_schema
    battle_content_policy_exposed
    battle_content_probe
    battle_content_probe_request_schema
    battle_content_probe_schema
    battle_content_status
    fair_stochastic_agent_observation_schema
    fair_stochastic_continuation_reference_request_schema
    fair_stochastic_continuation_schema
    fair_stochastic_legal_action_schema
    fair_stochastic_lifecycle_metrics_schema
    fair_stochastic_qualification_core_report_schema
    fair_stochastic_qualification_run_request_schema
    fair_stochastic_qualification_run_status
    fair_stochastic_runtime_preflight_status
    note
    """.split()
)

_FAKE_FIELDS = _COMMON_CAPABILITY_FIELDS | frozenset(
    """
    atomic_branch_step
    battle_action_set
    battle_observation_profile
    battle_observe_raw
    battle_resolve_spell_choice
    battle_sim_branch_step
    battle_sim_create
    battle_sim_destroy
    battle_sim_metrics
    battle_sim_observation_profile
    battle_sim_spell_catalog
    battle_sim_step
    battle_sim_step_profile
    battle_sim_troop_ability_catalog
    battle_spell_catalog
    battle_spell_target_options
    battle_state_release
    battle_status
    battle_troop_ability_catalog
    branch_determinism_test
    competitive_search_status
    fair_stochastic_runtime_preflight_qualification_authoritative
    fake_battle
    isolated_simulation
    isolated_simulation_available
    isolated_simulation_context_freezing
    isolated_simulation_status
    isolated_simulation_step_settling
    live_restore_renderer_safe
    qualification_fixture
    rng_state_restore
    search_readiness_requires_real_game_qualification
    search_ready
    simulation_backend
    simulation_qualification
    """.split()
)

_CAPABILITY_PROFILE_FIELDS: dict[str, frozenset[str]] = {
    REFLECTION_NO_BATTLE_CAPABILITY_PROFILE: _REFLECTION_NO_BATTLE_FIELDS,
    REFLECTION_LIVE_CAPABILITY_PROFILE: _REFLECTION_LIVE_FIELDS,
    UNBOUND_CAPABILITY_PROFILE: _UNBOUND_FIELDS,
    FAKE_CAPABILITY_PROFILE: _FAKE_FIELDS,
}

_SCHEMA_VALUES = {
    "action_incomplete_reason_schema": ACTION_SET_INCOMPLETE_REASON_SCHEMA,
    "action_schema": ACTION_SCHEMA,
    "action_set_wire_schema": ACTION_SCHEMA,
    "agent_observation_schema": AGENT_OBSERVATION_SCHEMA,
    "battle_content_describe_request_schema": CONTENT_DESCRIBE_REQUEST_SCHEMA,
    "battle_content_describe_schema": CONTENT_DESCRIBE_SCHEMA,
    "battle_content_list_request_schema": CONTENT_LIST_REQUEST_SCHEMA,
    "battle_content_list_schema": CONTENT_LIST_SCHEMA,
    "battle_content_probe_request_schema": CONTENT_PROBE_REQUEST_SCHEMA,
    "battle_content_probe_schema": CONTENT_PROBE_SCHEMA,
    "battle_fixture_execution_schema": FIXTURE_EXECUTION_SCHEMA,
    "battle_fixture_probe_schema": FIXTURE_PROBE_SCHEMA,
    "battle_sim_engine_state_step_schema": ENGINE_STATE_STEP_SCHEMA,
    "battle_sim_fork_schema": ENGINE_STATE_FORK_SCHEMA,
    "battle_sim_metrics_schema": SIMULATION_METRICS_SCHEMA,
    "controller_session_schema": CONTROLLER_SESSION_SCHEMA,
    "decision_binding_schema": DECISION_BINDING_SCHEMA,
    "engine_state_hash_schema": ENGINE_STATE_HASH_SCHEMA,
    "engine_state_schema": ENGINE_STATE_HANDLE_SCHEMA,
    "exact_replay_transition_schema": EXACT_REPLAY_TRANSITION_SCHEMA,
    "fair_stochastic_agent_observation_schema": AGENT_OBSERVATION_SCHEMA,
    "fair_stochastic_branch_commit_request_schema": (
        FAIR_STOCHASTIC_BRANCH_COMMIT_REQUEST_SCHEMA
    ),
    "fair_stochastic_branch_commit_schema": FAIR_STOCHASTIC_BRANCH_COMMIT_SCHEMA,
    "fair_stochastic_branch_schema": FAIR_STOCHASTIC_BRANCH_SCHEMA,
    "fair_stochastic_continuation_reference_request_schema": (
        STOCHASTIC_CONTINUATION_REFERENCE_REQUEST_SCHEMA
    ),
    "fair_stochastic_continuation_schema": STOCHASTIC_CONTINUATION_SCHEMA,
    "fair_stochastic_legal_action_schema": LEGAL_ACTION_SET_SCHEMA,
    "fair_stochastic_lifecycle_metrics_schema": (
        FAIR_STOCHASTIC_LIFECYCLE_METRICS_SCHEMA
    ),
    "fair_stochastic_probe_request_schema": FAIR_STOCHASTIC_PROBE_REQUEST_SCHEMA,
    "fair_stochastic_probe_schema": FAIR_STOCHASTIC_PROBE_SCHEMA,
    "fair_stochastic_qualification_frame_abort_request_schema": (
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_REQUEST_SCHEMA
    ),
    "fair_stochastic_qualification_frame_abort_response_schema": (
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_ABORT_SCHEMA
    ),
    "fair_stochastic_qualification_frame_begin_request_schema": (
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_REQUEST_SCHEMA
    ),
    "fair_stochastic_qualification_frame_begin_response_schema": (
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_BEGIN_SCHEMA
    ),
    "fair_stochastic_qualification_frame_check_request_schema": (
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_REQUEST_SCHEMA
    ),
    "fair_stochastic_qualification_frame_check_response_schema": (
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_CHECK_SCHEMA
    ),
    "fair_stochastic_qualification_frame_finalize_request_schema": (
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_REQUEST_SCHEMA
    ),
    "fair_stochastic_qualification_frame_finalize_response_schema": (
        FAIR_STOCHASTIC_FRAME_QUALIFICATION_LEASE_FINALIZE_SCHEMA
    ),
    "fair_stochastic_qualification_core_report_schema": (
        "soc-fair-stochastic-qualification-core-report/4"
    ),
    "fair_stochastic_qualification_run_request_schema": (
        "soc-fair-stochastic-qualification-run-request/2"
    ),
    "fair_stochastic_runtime_preflight_request_schema": (
        FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_REQUEST_SCHEMA
    ),
    "fair_stochastic_runtime_preflight_schema": (
        FAIR_STOCHASTIC_RUNTIME_PREFLIGHT_SCHEMA
    ),
    "fair_stochastic_session_open_request_schema": (
        FAIR_STOCHASTIC_SESSION_OPEN_REQUEST_SCHEMA
    ),
    "fair_stochastic_session_open_schema": FAIR_STOCHASTIC_SESSION_OPEN_SCHEMA,
    "legal_action_set_schema": LEGAL_ACTION_SET_SCHEMA,
    "observation_schema": OBSERVATION_SCHEMA,
    "opaque_battle_identity_schema": OPAQUE_BATTLE_IDENTITY_SCHEMA,
    "raw_observation_schema": RAW_OBSERVATION_SCHEMA,
    "sanitized_transition_schema": SANITIZED_TRANSITION_SCHEMA,
    "spell_catalog_schema": SPELL_CATALOG_SCHEMA,
    "stale_reason_schema": STALE_REASON_SCHEMA,
    "troop_ability_catalog_schema": TROOP_ABILITY_CATALOG_SCHEMA,
}

_TEXT_FIELDS = frozenset(
    {
        "action_surface_completeness",
        "adapter",
        "attached_branch_presentation_suppression",
        "attached_branching_scope",
        "battle_content_status",
        "battle_fixture_status",
        "battle_identifier",
        "battle_sim_fork_status",
        "competitive_search_status",
        "deterministic_replay_status",
        "engine_state_access",
        "engine_state_status",
        "exact_replay_rng_mode",
        "fair_stochastic_branch_status",
        "fair_stochastic_qualification_run_status",
        "fair_stochastic_runtime_preflight_status",
        "fair_stochastic_session_open_status",
        "isolated_simulation_client_dispatch_suppression_scope",
        "isolated_simulation_context_freezing_scope",
        "isolated_simulation_status",
        "isolated_simulation_step_settling_scope",
        "legal_action_set_authority",
        "note",
        "search_ready_status",
        "simulation_backend",
        "simulation_qualification_command",
        "spell_action_encoding",
    }
)
_OPTIONAL_TEXT_FIELDS = frozenset({"binding_error"})
_INTEGER_FIELDS = frozenset({"battle_sim_batch_branch_step_max"})
_STRING_LIST_FIELDS = frozenset({"supported_action_types"})

_FRAME_QUALIFICATION_IMPLEMENTATION_FIELDS = frozenset(
    {
        "battle_sim_fair_stochastic_qualification_frame_abort_implemented",
        "battle_sim_fair_stochastic_qualification_frame_begin_implemented",
        "battle_sim_fair_stochastic_qualification_frame_check_implemented",
        "battle_sim_fair_stochastic_qualification_frame_finalize_implemented",
    }
)
_FRAME_QUALIFICATION_IMPLEMENTED_BY_PROFILE = {
    REFLECTION_NO_BATTLE_CAPABILITY_PROFILE: True,
    REFLECTION_LIVE_CAPABILITY_PROFILE: True,
    UNBOUND_CAPABILITY_PROFILE: False,
    FAKE_CAPABILITY_PROFILE: False,
}

_FOUNDATION_IMPLEMENTATION_FIELDS = frozenset(
    {
        "decision_lease_registry_implemented",
        "opaque_identity_registry_implemented",
    }
)
_FOUNDATION_IMPLEMENTED_BY_PROFILE = {
    REFLECTION_NO_BATTLE_CAPABILITY_PROFILE: True,
    REFLECTION_LIVE_CAPABILITY_PROFILE: True,
    UNBOUND_CAPABILITY_PROFILE: False,
    FAKE_CAPABILITY_PROFILE: True,
}

# These values are safety semantics of capabilities/4 rather than merely the
# current implementation defaults.  Accepting a more permissive value under the
# same schema could expose hidden state or turn installed-but-unqualified plumbing
# into a public search-readiness claim.
_EXACT_CAPABILITY_VALUES: dict[str, object] = {
    "agent_observation_hidden_rng": False,
    "attached_branching_safe": False,
    "battle_content_policy_exposed": False,
    "battle_sim_fair_stochastic_branch": False,
    "battle_sim_fair_stochastic_continuations": False,
    "battle_sim_fair_stochastic_qualification_run": False,
    "battle_sim_fair_stochastic_runtime_preflight": False,
    "battle_sim_fair_stochastic_session_open": False,
    "chance_outcome_model": False,
    "competitive_search_ready": False,
    "controller_session_policy_exposed": False,
    "decision_binding_policy_exposed": False,
    "decision_binding_required_for_policy_actions": True,
    "engine_state_access": "bridge_internal_only",
    "engine_state_policy_exposed": False,
    "exact_replay_policy_exposed": False,
    "exact_replay_rng_mode": FIXED_HIDDEN_RNG_EXACT_REPLAY,
    "fair_stochastic_probe_qualified": False,
    "fair_stochastic_runtime_preflight_qualification_authoritative": False,
    "legal_action_set_authority": "soc_runtime_validators",
    "live_restore_renderer_safe": False,
    "opaque_dynamic_identity_only": True,
    "policy_facade_engine_controller_separated": True,
    "search_readiness_requires_real_game_qualification": True,
    "search_ready": False,
    "stochastic_branch_sampling": False,
}

_PROFILE_DISCRIMINANTS: dict[str, dict[str, bool]] = {
    REFLECTION_NO_BATTLE_CAPABILITY_PROFILE: {
        "game_bound": False,
        "live_battle": False,
    },
    REFLECTION_LIVE_CAPABILITY_PROFILE: {
        "game_bound": True,
        "live_battle": True,
    },
    UNBOUND_CAPABILITY_PROFILE: {"game_bound": False},
    FAKE_CAPABILITY_PROFILE: {
        "game_bound": False,
        "fake_battle": True,
        "qualification_fixture": True,
    },
}

_SUPPORTED_ACTION_TYPES_BY_PROFILE = {
    REFLECTION_NO_BATTLE_CAPABILITY_PROFILE: (),
    REFLECTION_LIVE_CAPABILITY_PROFILE: (
        "move",
        "attack",
        "wait",
        "end_turn",
        "cast_spell",
        "use_troop_ability",
    ),
    UNBOUND_CAPABILITY_PROFILE: (),
    FAKE_CAPABILITY_PROFILE: (
        "attack",
        "end_turn",
        "cast_spell",
        "use_troop_ability",
    ),
}


def validate_capabilities(capabilities: Mapping[str, Any]) -> None:
    """Validate one complete ``soc-capabilities/4`` adapter payload."""

    if not isinstance(capabilities, Mapping):
        raise TypeError("capabilities must be an object")
    if any(not isinstance(key, str) for key in capabilities):
        raise TypeError("capabilities field names must be strings")
    if capabilities.get("schema") != CAPABILITY_SCHEMA:
        raise ValueError(
            f"unsupported capability schema: {capabilities.get('schema')!r}; "
            f"expected {CAPABILITY_SCHEMA!r}"
        )
    profile = capabilities.get("adapter_profile")
    if not isinstance(profile, str):
        raise TypeError("capabilities adapter_profile must be a string")
    if profile not in CAPABILITY_PROFILES:
        raise ValueError(f"unsupported capability adapter_profile: {profile!r}")

    expected_fields = _CAPABILITY_PROFILE_FIELDS[profile]
    missing = sorted(expected_fields - set(capabilities))
    unknown = sorted(set(capabilities) - expected_fields)
    if missing or unknown:
        raise ValueError(
            f"capabilities fields do not match {CAPABILITY_SCHEMA} profile "
            f"{profile!r} (missing={missing}, unknown={unknown})"
        )

    for field, expected in _SCHEMA_VALUES.items():
        if field in capabilities and capabilities[field] != expected:
            raise ValueError(
                f"capabilities {field} must be {expected!r}, got "
                f"{capabilities[field]!r}"
            )

    for field, expected_value in _EXACT_CAPABILITY_VALUES.items():
        if field in capabilities and capabilities[field] != expected_value:
            raise ValueError(
                f"capabilities {field} must remain {expected_value!r} under "
                f"{CAPABILITY_SCHEMA}, got {capabilities[field]!r}"
            )

    for field in _TEXT_FIELDS & expected_fields:
        _require_nonempty_text(capabilities[field], f"capabilities {field}")
    for field in _OPTIONAL_TEXT_FIELDS & expected_fields:
        value = capabilities[field]
        if value is not None:
            _require_nonempty_text(value, f"capabilities {field}")

    for field in _INTEGER_FIELDS & expected_fields:
        value = capabilities[field]
        if type(value) is not int:
            raise TypeError(f"capabilities {field} must be an integer")
        if value < 0:
            raise ValueError(f"capabilities {field} must be nonnegative")

    _validate_supported_action_types(capabilities, profile)

    non_boolean_fields = {
        "schema",
        "adapter_profile",
        "action_surface_complete",
        *_SCHEMA_VALUES,
        *_TEXT_FIELDS,
        *_OPTIONAL_TEXT_FIELDS,
        *_INTEGER_FIELDS,
        *_STRING_LIST_FIELDS,
    }
    for field in expected_fields - non_boolean_fields:
        if type(capabilities[field]) is not bool:
            raise TypeError(f"capabilities {field} must be a boolean")

    action_surface_complete = capabilities["action_surface_complete"]
    if profile == REFLECTION_LIVE_CAPABILITY_PROFILE:
        if action_surface_complete is not None:
            raise ValueError(
                "reflection_live capabilities action_surface_complete must be null; "
                "completeness is reported per decision state"
            )
    elif type(action_surface_complete) is not bool:
        raise TypeError("capabilities action_surface_complete must be a boolean")

    for field, expected_bool in _PROFILE_DISCRIMINANTS[profile].items():
        if capabilities[field] is not expected_bool:
            raise ValueError(
                f"capabilities {field} disagrees with adapter_profile {profile!r}"
            )

    frame_qualification_implemented = (
        _FRAME_QUALIFICATION_IMPLEMENTED_BY_PROFILE[profile]
    )
    for field in _FRAME_QUALIFICATION_IMPLEMENTATION_FIELDS:
        if capabilities[field] is not frame_qualification_implemented:
            raise ValueError(
                f"capabilities {field} disagrees with adapter_profile {profile!r}"
            )

    foundation_implemented = _FOUNDATION_IMPLEMENTED_BY_PROFILE[profile]
    for field in _FOUNDATION_IMPLEMENTATION_FIELDS:
        if capabilities[field] is not foundation_implemented:
            raise ValueError(
                f"capabilities {field} disagrees with adapter_profile {profile!r}"
            )

    if profile.startswith("reflection_"):
        adapter = capabilities["adapter"]
        if not isinstance(adapter, str) or not adapter.startswith("reflection-v"):
            raise ValueError(
                "reflection capability profiles require an adapter identifier "
                "beginning with 'reflection-v'"
            )

    batch_enabled = capabilities["battle_sim_batch_branch_step"]
    batch_max = capabilities["battle_sim_batch_branch_step_max"]
    if batch_enabled and batch_max <= 0:
        raise ValueError(
            "battle_sim_batch_branch_step=true requires a positive maximum"
        )
    if not batch_enabled and batch_max != 0:
        raise ValueError(
            "battle_sim_batch_branch_step=false requires a zero maximum"
        )


def _validate_supported_action_types(
    capabilities: Mapping[str, Any], profile: str
) -> None:
    value = capabilities["supported_action_types"]
    if not isinstance(value, list):
        raise TypeError("capabilities supported_action_types must be a list")
    if any(not isinstance(item, str) or not item for item in value):
        raise TypeError(
            "capabilities supported_action_types must contain non-empty strings"
        )
    if len(value) != len(set(value)):
        raise ValueError("capabilities supported_action_types must be unique")
    unknown = sorted(set(value) - ACTION_TYPES)
    if unknown:
        raise ValueError(
            f"capabilities supported_action_types contains unknown actions: {unknown}"
        )
    expected = _SUPPORTED_ACTION_TYPES_BY_PROFILE[profile]
    if tuple(value) != expected:
        raise ValueError(
            "capabilities supported_action_types disagrees with adapter_profile "
            f"{profile!r}: expected {list(expected)!r}"
        )


def _require_nonempty_text(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    if not value.strip() or value != value.strip():
        raise ValueError(f"{label} must be non-empty without surrounding whitespace")
    return value


__all__ = [
    "CAPABILITY_PROFILES",
    "CAPABILITY_SCHEMA",
    "CapabilityProfile",
    "FAKE_CAPABILITY_PROFILE",
    "REFLECTION_LIVE_CAPABILITY_PROFILE",
    "REFLECTION_NO_BATTLE_CAPABILITY_PROFILE",
    "UNBOUND_CAPABILITY_PROFILE",
    "validate_capabilities",
]
