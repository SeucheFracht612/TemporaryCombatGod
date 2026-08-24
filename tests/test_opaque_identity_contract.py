from __future__ import annotations

import base64
from collections.abc import Callable

import pytest

import soc_rl
import soc_rl.opaque_identity as identity
from soc_rl.opaque_identity import (
    COMMANDER_REF_PREFIX,
    MAP_ENTITY_REF_PREFIX,
    OPAQUE_BATTLE_IDENTITY_SCHEMA,
    OPAQUE_BATTLE_REF_KINDS,
    OPAQUE_BATTLE_REF_PAYLOAD_BYTES,
    OPAQUE_BATTLE_REF_PAYLOAD_BITS,
    OPAQUE_BATTLE_REF_PAYLOAD_LENGTH,
    TEAM_REF_PREFIX,
    TROOP_REF_PREFIX,
    opaque_battle_ref_kind,
    validate_commander_ref,
    validate_map_entity_ref,
    validate_opaque_battle_ref,
    validate_team_ref,
    validate_troop_ref,
)


_RAW_REFERENCE_BITS = bytes(range(OPAQUE_BATTLE_REF_PAYLOAD_BYTES))
_CANONICAL_PAYLOAD = "AAECAwQFBgcICQoLDA0ODw"


def _ref(prefix: str, raw: bytes = _RAW_REFERENCE_BITS) -> str:
    payload = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    assert len(payload) == OPAQUE_BATTLE_REF_PAYLOAD_LENGTH
    return prefix + payload


_KINDS: tuple[
    tuple[str, str, Callable[[object], str]],
    ...,
] = (
    ("team_ref", TEAM_REF_PREFIX, validate_team_ref),
    ("troop_ref", TROOP_REF_PREFIX, validate_troop_ref),
    ("commander_ref", COMMANDER_REF_PREFIX, validate_commander_ref),
    ("map_entity_ref", MAP_ENTITY_REF_PREFIX, validate_map_entity_ref),
)


def test_contract_kind_prefix_and_payload_parameters_are_closed() -> None:
    assert OPAQUE_BATTLE_IDENTITY_SCHEMA == "soc-opaque-battle-identity/1"
    assert OPAQUE_BATTLE_REF_PAYLOAD_BITS == 128
    assert OPAQUE_BATTLE_REF_PAYLOAD_BYTES == 16
    assert OPAQUE_BATTLE_REF_PAYLOAD_LENGTH == 22
    assert OPAQUE_BATTLE_REF_KINDS == tuple(kind for kind, _, _ in _KINDS)
    assert _CANONICAL_PAYLOAD == base64.urlsafe_b64encode(
        _RAW_REFERENCE_BITS
    ).decode("ascii").rstrip("=")


@pytest.mark.parametrize(("kind", "prefix", "validator"), _KINDS)
def test_every_reference_kind_accepts_only_its_canonical_scalar_syntax(
    kind: str,
    prefix: str,
    validator: Callable[[object], str],
) -> None:
    value = _ref(prefix)

    validated = validator(value)

    assert type(validated) is str
    assert validated == value
    assert opaque_battle_ref_kind(value) == kind
    assert validate_opaque_battle_ref(value) == value
    assert validate_opaque_battle_ref(value, expected_kind=kind) == value


@pytest.mark.parametrize("value", (0, 1, True, False, b"ref", None, 1.0))
def test_reference_validators_reject_non_strings_without_coercion(value: object) -> None:
    for _, _, validator in _KINDS:
        with pytest.raises(TypeError, match="exact string"):
            validator(value)
    with pytest.raises(TypeError, match="exact string"):
        validate_opaque_battle_ref(value)


def test_reference_validators_reject_string_subclasses() -> None:
    class StringSubclass(str):
        pass

    value = StringSubclass(_ref(TEAM_REF_PREFIX))

    with pytest.raises(TypeError, match="exact string"):
        validate_team_ref(value)
    with pytest.raises(TypeError, match="exact string"):
        validate_opaque_battle_ref(value)


@pytest.mark.parametrize(("kind", "prefix", "validator"), _KINDS)
def test_each_typed_validator_rejects_other_closed_kinds(
    kind: str,
    prefix: str,
    validator: Callable[[object], str],
) -> None:
    other_prefix = next(
        candidate_prefix
        for candidate_kind, candidate_prefix, _ in _KINDS
        if candidate_kind != kind
    )

    with pytest.raises(ValueError, match="canonical.*prefix"):
        validator(_ref(other_prefix))
    with pytest.raises(ValueError, match="reference kind must be"):
        validate_opaque_battle_ref(
            _ref(prefix),
            expected_kind=(
                "team_ref" if kind != "team_ref" else "troop_ref"
            ),
        )


@pytest.mark.parametrize(
    "value",
    (
        TEAM_REF_PREFIX + "A" * 21,
        TEAM_REF_PREFIX + "A" * 23,
        TEAM_REF_PREFIX + _CANONICAL_PAYLOAD + "==",
        TEAM_REF_PREFIX + "+" + _CANONICAL_PAYLOAD[1:],
        TEAM_REF_PREFIX + "/" + _CANONICAL_PAYLOAD[1:],
        TEAM_REF_PREFIX + "é" + _CANONICAL_PAYLOAD[1:],
        TEAM_REF_PREFIX + "\n" + _CANONICAL_PAYLOAD[1:],
    ),
)
def test_payload_length_padding_and_alphabet_are_strict(value: str) -> None:
    with pytest.raises(ValueError):
        validate_team_ref(value)


def test_nonzero_base64_padding_bits_are_rejected_by_roundtrip() -> None:
    canonical = _ref(TEAM_REF_PREFIX, bytes(16))
    assert canonical.endswith("A")
    noncanonical = canonical[:-1] + "B"

    with pytest.raises(ValueError, match="not canonical"):
        validate_team_ref(noncanonical)


def test_unknown_prefix_and_expected_kind_are_rejected() -> None:
    with pytest.raises(ValueError, match="unsupported prefix"):
        validate_opaque_battle_ref("xx_" + _CANONICAL_PAYLOAD)
    with pytest.raises(ValueError, match="unsupported opaque battle reference kind"):
        validate_opaque_battle_ref(
            _ref(TEAM_REF_PREFIX),
            expected_kind="spell_ref",  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError, match="kind must be a string"):
        validate_opaque_battle_ref(
            _ref(TEAM_REF_PREFIX),
            expected_kind=1,  # type: ignore[arg-type]
        )


def test_public_exports_match_the_identity_module_without_generation_api() -> None:
    assert set(identity.__all__) <= set(soc_rl.__all__)
    for name in identity.__all__:
        assert getattr(soc_rl, name) is getattr(identity, name)
    assert not any(
        name.startswith(("generate_", "new_")) for name in identity.__all__
    )
