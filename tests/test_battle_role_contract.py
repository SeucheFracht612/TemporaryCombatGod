from __future__ import annotations

import base64

import pytest

import soc_rl.battle_role as battle_role
from soc_rl.battle_role import (
    BattleRoleBijection,
    validate_battle_role,
)
from soc_rl.opaque_identity import TEAM_REF_PREFIX, TeamRef


def _team_ref(seed: int) -> TeamRef:
    raw = seed.to_bytes(16, byteorder="big")
    payload = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return TeamRef(TEAM_REF_PREFIX + payload)


@pytest.mark.parametrize("role", ("attacker", "defender"))
def test_battle_role_is_an_exact_closed_semantic_label(role: str) -> None:
    assert validate_battle_role(role) == role


@pytest.mark.parametrize(
    "value",
    (0, 1, True, False, None, b"attacker", 0.0),
)
def test_battle_role_rejects_non_strings_without_coercion(value: object) -> None:
    with pytest.raises(TypeError, match="exact string"):
        validate_battle_role(value)


def test_battle_role_rejects_string_subclasses_and_unknown_labels() -> None:
    class StringSubclass(str):
        pass

    with pytest.raises(TypeError, match="exact string"):
        validate_battle_role(StringSubclass("attacker"))
    for value in ("ATTACKER", "attack", "spectator", "0", ""):
        with pytest.raises(ValueError, match="exactly"):
            validate_battle_role(value)


def test_bijection_is_closed_distinct_and_bidirectional() -> None:
    attacker = _team_ref(1)
    defender = _team_ref(2)

    binding = BattleRoleBijection.from_mapping(
        {"attacker": attacker, "defender": defender}
    )

    assert binding.team_ref_for_role("attacker") == attacker
    assert binding.team_ref_for_role("defender") == defender
    assert binding.role_for_team_ref(attacker) == "attacker"
    assert binding.role_for_team_ref(defender) == "defender"


@pytest.mark.parametrize(
    "value",
    (
        {},
        {"attacker": _team_ref(1)},
        {"defender": _team_ref(2)},
        {
            "attacker": _team_ref(1),
            "defender": _team_ref(2),
            "spectator": _team_ref(3),
        },
    ),
)
def test_bijection_rejects_missing_or_unknown_roles(value: object) -> None:
    with pytest.raises(ValueError):
        BattleRoleBijection.from_mapping(value)


def test_bijection_rejects_nonmapping_ordinals_and_non_team_refs() -> None:
    with pytest.raises(TypeError, match="mapping"):
        BattleRoleBijection.from_mapping((0, 1))
    with pytest.raises(TypeError, match="exact string"):
        BattleRoleBijection.from_mapping({"attacker": 0, "defender": 1})
    with pytest.raises(ValueError, match="canonical.*prefix"):
        BattleRoleBijection.from_mapping(
            {
                "attacker": "tr_AAAAAAAAAAAAAAAAAAAAAA",
                "defender": _team_ref(2),
            }
        )


def test_bijection_rejects_one_team_bound_to_both_roles() -> None:
    shared = _team_ref(1)

    with pytest.raises(ValueError, match="distinct team refs"):
        BattleRoleBijection.from_mapping(
            {"attacker": shared, "defender": shared}
        )


def test_swapped_and_new_refs_have_no_ordinal_or_cross_binding_meaning() -> None:
    first_attacker = _team_ref(1)
    first_defender = _team_ref(2)
    first = BattleRoleBijection.from_mapping(
        {"attacker": first_attacker, "defender": first_defender}
    )
    swapped = BattleRoleBijection.from_mapping(
        {"attacker": first_defender, "defender": first_attacker}
    )
    next_battle = BattleRoleBijection.from_mapping(
        {"attacker": _team_ref(101), "defender": _team_ref(102)}
    )

    assert first.role_for_team_ref(first_attacker) == "attacker"
    assert swapped.role_for_team_ref(first_attacker) == "defender"
    with pytest.raises(ValueError, match="not present"):
        next_battle.role_for_team_ref(first_attacker)


def test_contract_exports_no_scalar_encoding_or_order_api() -> None:
    forbidden_fragments = ("index", "ordinal", "scalar", "encode", "sort")

    assert not any(
        fragment in exported.lower()
        for exported in battle_role.__all__
        for fragment in forbidden_fragments
    )
    assert "__iter__" not in BattleRoleBijection.__dict__
    assert "__getitem__" not in BattleRoleBijection.__dict__
    assert "__lt__" not in BattleRoleBijection.__dict__
