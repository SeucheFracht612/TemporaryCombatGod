"""Compile-only checks for nominal opaque battle-reference types."""

from __future__ import annotations

from typing import assert_type

from soc_rl.opaque_identity import (
    CommanderRef,
    MapEntityRef,
    OpaqueBattleRef,
    OpaqueBattleRefKind,
    TeamRef,
    TroopRef,
    opaque_battle_ref_kind,
    validate_commander_ref,
    validate_map_entity_ref,
    validate_opaque_battle_ref,
    validate_team_ref,
    validate_troop_ref,
)


def identity_surface(value: object) -> None:
    assert_type(validate_team_ref(value), TeamRef)
    assert_type(validate_troop_ref(value), TroopRef)
    assert_type(validate_commander_ref(value), CommanderRef)
    assert_type(validate_map_entity_ref(value), MapEntityRef)
    assert_type(validate_opaque_battle_ref(value), OpaqueBattleRef)
    assert_type(opaque_battle_ref_kind(value), OpaqueBattleRefKind)
