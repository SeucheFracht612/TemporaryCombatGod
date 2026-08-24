"""Semantic controller roles bound to opaque battle-local team references.

Roles let controllers select a participant before opaque ``TeamRef`` values exist.
They are labels, not ordinals, scalar features, turn order, or team identifiers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, TypeAlias

from .opaque_identity import TeamRef, validate_team_ref


BattleRole: TypeAlias = Literal["attacker", "defender"]

_BATTLE_ROLES: frozenset[BattleRole] = frozenset(("attacker", "defender"))


def validate_battle_role(value: object) -> BattleRole:
    """Return one exact, closed semantic battle role without coercion."""

    if type(value) is not str:
        raise TypeError("battle role must be an exact string")
    if value == "attacker":
        return "attacker"
    if value == "defender":
        return "defender"
    raise ValueError("battle role must be exactly 'attacker' or 'defender'")


@dataclass(frozen=True, slots=True, kw_only=True)
class BattleRoleBijection:
    """One closed attacker/defender bijection over opaque ``TeamRef`` values."""

    attacker_team_ref: TeamRef
    defender_team_ref: TeamRef

    def __post_init__(self) -> None:
        attacker = validate_team_ref(self.attacker_team_ref)
        defender = validate_team_ref(self.defender_team_ref)
        if attacker == defender:
            raise ValueError("attacker and defender must bind to distinct team refs")
        object.__setattr__(self, "attacker_team_ref", attacker)
        object.__setattr__(self, "defender_team_ref", defender)

    @classmethod
    def from_mapping(cls, value: object) -> BattleRoleBijection:
        """Validate an exact two-role mapping and return its immutable bijection."""

        if not isinstance(value, Mapping):
            raise TypeError("battle role bindings must be a mapping")

        bindings: dict[BattleRole, TeamRef] = {}
        for raw_role, raw_team_ref in value.items():
            role = validate_battle_role(raw_role)
            bindings[role] = validate_team_ref(raw_team_ref)
        if frozenset(bindings) != _BATTLE_ROLES:
            raise ValueError(
                "battle role bindings must contain exactly attacker and defender"
            )
        return cls(
            attacker_team_ref=bindings["attacker"],
            defender_team_ref=bindings["defender"],
        )

    def team_ref_for_role(self, role: object) -> TeamRef:
        """Resolve a semantic role to its opaque team reference."""

        validated = validate_battle_role(role)
        if validated == "attacker":
            return self.attacker_team_ref
        return self.defender_team_ref

    def role_for_team_ref(self, team_ref: object) -> BattleRole:
        """Resolve a bound opaque team reference to its semantic role."""

        validated = validate_team_ref(team_ref)
        if validated == self.attacker_team_ref:
            return "attacker"
        if validated == self.defender_team_ref:
            return "defender"
        raise ValueError("team ref is not present in this battle role bijection")


__all__ = [
    "BattleRole",
    "BattleRoleBijection",
    "validate_battle_role",
]
