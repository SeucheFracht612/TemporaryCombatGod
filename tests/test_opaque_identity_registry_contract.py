from __future__ import annotations

import re
from pathlib import Path

import pytest

from soc_rl.opaque_identity import (
    COMMANDER_REF_PREFIX,
    MAP_ENTITY_REF_PREFIX,
    OPAQUE_BATTLE_REF_PAYLOAD_BYTES,
    OPAQUE_BATTLE_REF_PAYLOAD_LENGTH,
    TEAM_REF_PREFIX,
    TROOP_REF_PREFIX,
)


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "bridge/SocRlBridge/Game/OpaqueBattleIdentityRegistry.cs"
DOC = ROOT / "docs/OPAQUE_IDENTITY_REGISTRY.md"


def _source() -> str:
    return SOURCE.read_text(encoding="utf-8")


def _string_constant(source: str, name: str) -> str:
    match = re.search(
        rf'internal const string {re.escape(name)} = "([^"]+)";', source
    )
    assert match is not None
    return match.group(1)


def _integer_constant(source: str, name: str) -> int:
    match = re.search(
        rf"internal const int {re.escape(name)} = ([0-9]+);", source
    )
    assert match is not None
    return int(match.group(1))


@pytest.mark.parametrize(
    ("constant", "expected"),
    (
        ("TeamPrefix", TEAM_REF_PREFIX),
        ("TroopPrefix", TROOP_REF_PREFIX),
        ("CommanderPrefix", COMMANDER_REF_PREFIX),
        ("MapEntityPrefix", MAP_ENTITY_REF_PREFIX),
    ),
)
def test_csharp_prefixes_exactly_match_the_python_identity_contract(
    constant: str,
    expected: str,
) -> None:
    assert _string_constant(_source(), constant) == expected


def test_csharp_widths_and_fail_closed_limits_are_pinned() -> None:
    source = _source()

    assert _integer_constant(source, "SecretKeyBytes") == 32
    assert _integer_constant(source, "DescendantContextBytes") == 32
    assert _integer_constant(source, "BirthFingerprintBytes") == 32
    assert (
        _integer_constant(source, "ReferencePayloadBytes")
        == OPAQUE_BATTLE_REF_PAYLOAD_BYTES
    )
    assert (
        _integer_constant(source, "ReferencePayloadCharacters")
        == OPAQUE_BATTLE_REF_PAYLOAD_LENGTH
    )
    assert _integer_constant(source, "MaxCollisionAttempts") == 32
    assert _integer_constant(source, "MaxActiveBindingsPerKind") == 65_536
    assert _integer_constant(source, "MaxRetiredBindingsPerKind") == 262_144
    assert _integer_constant(source, "MaxTotalIssuedBindings") == 524_288
    assert "EstimatedRegistryBaseBytes = 4096L" in source
    assert "EstimatedBytesPerIssuedBinding = 2048L" in source


def test_registry_is_assembly_private_and_does_not_change_wire_contracts() -> None:
    source = _source()

    assert "internal sealed class OpaqueBattleIdentityRegistry" in source
    assert "public sealed class OpaqueBattleIdentityRegistry" not in source
    for forbidden in (
        "AgentObservation",
        "LegalActionSet",
        "TransitionRecord",
        "JObject",
        "JToken",
        "Newtonsoft.Json",
    ):
        assert forbidden not in source


def test_contract_document_pins_private_nonsemantic_and_bounded_use() -> None:
    text = DOC.read_text(encoding="utf-8")

    for expected in (
        "operating-system CSPRNG",
        "independent of Songs of Conquest",
        "at most 65,536 active bindings per kind",
        "at most 262,144 retired tombstones per kind",
        "at most 524,288 active plus retired bindings",
        "Tombstone eviction is forbidden",
        "ActiveBindingCount",
        "RetiredBindingCount",
        "IssuedBindingCount",
        "EstimatedOwnedBytes",
        "high-water dictionary capacity",
        "must never be serialized",
        "must not be logged",
    ):
        assert expected in text
