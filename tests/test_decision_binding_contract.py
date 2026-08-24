from __future__ import annotations

import base64

import pytest

import soc_rl.decision_binding as decision_binding
from soc_rl.decision_binding import (
    CONTROLLER_SESSION_PAYLOAD_BITS,
    CONTROLLER_SESSION_PAYLOAD_BYTES,
    CONTROLLER_SESSION_PAYLOAD_LENGTH,
    CONTROLLER_SESSION_PREFIX,
    CONTROLLER_SESSION_SCHEMA,
    DECISION_BINDING_SCHEMA,
    DECISION_TOKEN_PAYLOAD_BITS,
    DECISION_TOKEN_PAYLOAD_BYTES,
    DECISION_TOKEN_PAYLOAD_LENGTH,
    DECISION_TOKEN_PREFIX,
    generate_controller_session,
    generate_decision_token,
    validate_controller_session,
    validate_decision_token,
)


_RAW_TOKEN_BITS = bytes(range(DECISION_TOKEN_PAYLOAD_BYTES))
_CANONICAL_PAYLOAD = "AAECAwQFBgcICQoLDA0ODw"
_RAW_CONTROLLER_SESSION_BITS = bytes(range(CONTROLLER_SESSION_PAYLOAD_BYTES))


def _token(raw: bytes = _RAW_TOKEN_BITS) -> str:
    payload = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return DECISION_TOKEN_PREFIX + payload


def _controller_session(raw: bytes = _RAW_CONTROLLER_SESSION_BITS) -> str:
    payload = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return CONTROLLER_SESSION_PREFIX + payload


def test_decision_binding_schema_and_width_are_pinned() -> None:
    assert DECISION_BINDING_SCHEMA == "soc-decision-binding/1"
    assert DECISION_TOKEN_PREFIX == "dec_"
    assert DECISION_TOKEN_PAYLOAD_BITS == 128
    assert DECISION_TOKEN_PAYLOAD_BYTES == 16
    assert DECISION_TOKEN_PAYLOAD_LENGTH == 22
    assert _token() == DECISION_TOKEN_PREFIX + _CANONICAL_PAYLOAD


def test_controller_session_schema_and_width_are_pinned() -> None:
    assert CONTROLLER_SESSION_SCHEMA == "soc-controller-session/1"
    assert CONTROLLER_SESSION_PREFIX == "ctl_"
    assert CONTROLLER_SESSION_PAYLOAD_BITS == 256
    assert CONTROLLER_SESSION_PAYLOAD_BYTES == 32
    assert CONTROLLER_SESSION_PAYLOAD_LENGTH == 43
    assert len(_controller_session()) == len(CONTROLLER_SESSION_PREFIX) + 43


def test_validator_accepts_only_the_exact_canonical_token_syntax() -> None:
    value = _token()

    validated = validate_decision_token(value)

    assert type(validated) is str
    assert validated == value


@pytest.mark.parametrize("value", (0, 1, True, False, None, b"token", 1.0))
def test_validator_rejects_non_strings_without_coercion(value: object) -> None:
    with pytest.raises(TypeError, match="exact string"):
        validate_decision_token(value)


def test_validator_rejects_string_subclasses() -> None:
    class StringSubclass(str):
        pass

    with pytest.raises(TypeError, match="exact string"):
        validate_decision_token(StringSubclass(_token()))


def test_controller_session_validator_accepts_only_exact_canonical_strings() -> None:
    value = _controller_session()

    validated = validate_controller_session(value)

    assert type(validated) is str
    assert validated == value


@pytest.mark.parametrize("value", (0, 1, True, False, None, b"session", 1.0))
def test_controller_session_validator_rejects_non_strings(value: object) -> None:
    with pytest.raises(TypeError, match="exact string"):
        validate_controller_session(value)


def test_controller_session_validator_rejects_string_subclasses() -> None:
    class StringSubclass(str):
        pass

    with pytest.raises(TypeError, match="exact string"):
        validate_controller_session(StringSubclass(_controller_session()))


@pytest.mark.parametrize(
    "value",
    (
        "token_" + _CANONICAL_PAYLOAD,
        DECISION_TOKEN_PREFIX + "A" * 21,
        DECISION_TOKEN_PREFIX + "A" * 23,
        DECISION_TOKEN_PREFIX + _CANONICAL_PAYLOAD + "==",
        DECISION_TOKEN_PREFIX + "+" + _CANONICAL_PAYLOAD[1:],
        DECISION_TOKEN_PREFIX + "/" + _CANONICAL_PAYLOAD[1:],
        DECISION_TOKEN_PREFIX + "é" + _CANONICAL_PAYLOAD[1:],
        DECISION_TOKEN_PREFIX + "\n" + _CANONICAL_PAYLOAD[1:],
    ),
)
def test_validator_rejects_wrong_prefix_length_padding_or_alphabet(
    value: str,
) -> None:
    with pytest.raises(ValueError):
        validate_decision_token(value)


def test_nonzero_base64_padding_bits_are_rejected_by_roundtrip() -> None:
    canonical = _token(bytes(16))
    assert canonical.endswith("A")
    noncanonical = canonical[:-1] + "B"

    with pytest.raises(ValueError, match="not canonical"):
        validate_decision_token(noncanonical)


@pytest.mark.parametrize(
    "value",
    (
        "session_" + "A" * 43,
        CONTROLLER_SESSION_PREFIX + "A" * 42,
        CONTROLLER_SESSION_PREFIX + "A" * 44,
        CONTROLLER_SESSION_PREFIX + "A" * 43 + "=",
        CONTROLLER_SESSION_PREFIX + "+" + "A" * 42,
        CONTROLLER_SESSION_PREFIX + "/" + "A" * 42,
        CONTROLLER_SESSION_PREFIX + "é" + "A" * 42,
        CONTROLLER_SESSION_PREFIX + "\n" + "A" * 42,
    ),
)
def test_controller_session_rejects_wrong_prefix_length_padding_or_alphabet(
    value: str,
) -> None:
    with pytest.raises(ValueError):
        validate_controller_session(value)


def test_controller_session_nonzero_padding_bits_are_rejected() -> None:
    canonical = _controller_session(bytes(CONTROLLER_SESSION_PAYLOAD_BYTES))
    assert canonical.endswith("A")
    noncanonical = canonical[:-1] + "B"

    with pytest.raises(ValueError, match="not canonical"):
        validate_controller_session(noncanonical)


def test_generator_uses_canonical_tokens_and_has_no_derivation_inputs() -> None:
    generated = {generate_decision_token() for _ in range(512)}

    assert len(generated) == 512
    assert all(validate_decision_token(value) == value for value in generated)
    assert generate_decision_token.__annotations__ == {
        "return": "DecisionToken"
    }


def test_controller_session_generator_is_canonical_and_independent() -> None:
    generated = {generate_controller_session() for _ in range(512)}

    assert len(generated) == 512
    assert all(validate_controller_session(value) == value for value in generated)
    assert generate_controller_session.__annotations__ == {
        "return": "ControllerSession"
    }
    with pytest.raises(ValueError):
        validate_decision_token(next(iter(generated)))
    with pytest.raises(ValueError):
        validate_controller_session(generate_decision_token())


def test_contract_exposes_no_state_rng_identity_or_scalar_derivation_api() -> None:
    forbidden_fragments = (
        "state",
        "rng",
        "seed",
        "team",
        "troop",
        "commander",
        "entity",
        "index",
        "ordinal",
        "scalar",
        "encode",
        "sort",
    )

    assert not any(
        fragment in exported.lower()
        for exported in decision_binding.__all__
        for fragment in forbidden_fragments
    )
