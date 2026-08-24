"""Controller-private decision binding token syntax and generation.

Decision tokens coordinate one public decision state with one action-set lease. They
are deliberately absent from policy observations, legal-action payloads, and
transitions. They contain no state, RNG, identity, ordering, or model semantics.
"""

from __future__ import annotations

import base64
import binascii
import re
import secrets
from typing import NewType


DECISION_BINDING_SCHEMA = "soc-decision-binding/1"
DECISION_TOKEN_PREFIX = "dec_"
DECISION_TOKEN_PAYLOAD_BITS = 128
DECISION_TOKEN_PAYLOAD_BYTES = 16
DECISION_TOKEN_PAYLOAD_LENGTH = 22

CONTROLLER_SESSION_SCHEMA = "soc-controller-session/1"
CONTROLLER_SESSION_PREFIX = "ctl_"
CONTROLLER_SESSION_PAYLOAD_BITS = 256
CONTROLLER_SESSION_PAYLOAD_BYTES = 32
CONTROLLER_SESSION_PAYLOAD_LENGTH = 43

DecisionToken = NewType("DecisionToken", str)
ControllerSession = NewType("ControllerSession", str)

_DECISION_TOKEN_PAYLOAD = re.compile(
    rf"[A-Za-z0-9_-]{{{DECISION_TOKEN_PAYLOAD_LENGTH}}}\Z",
    flags=re.ASCII,
)
_CONTROLLER_SESSION_PAYLOAD = re.compile(
    rf"[A-Za-z0-9_-]{{{CONTROLLER_SESSION_PAYLOAD_LENGTH}}}\Z",
    flags=re.ASCII,
)


def generate_decision_token() -> DecisionToken:
    """Create a fresh controller-private token from the OS CSPRNG."""

    payload = base64.urlsafe_b64encode(
        secrets.token_bytes(DECISION_TOKEN_PAYLOAD_BYTES)
    ).decode("ascii").rstrip("=")
    return DecisionToken(DECISION_TOKEN_PREFIX + payload)


def generate_controller_session() -> ControllerSession:
    """Create stable private controller ownership material from the OS CSPRNG.

    A low-level environment keeps this value across transport reconnects so a
    lost-ack retry remains owner-bound.  It is request-only coordination material,
    never policy input or an EngineState component.
    """

    payload = base64.urlsafe_b64encode(
        secrets.token_bytes(CONTROLLER_SESSION_PAYLOAD_BYTES)
    ).decode("ascii").rstrip("=")
    return ControllerSession(CONTROLLER_SESSION_PREFIX + payload)


def validate_decision_token(value: object) -> DecisionToken:
    """Return one exact canonical decision token without coercion."""

    if type(value) is not str:
        raise TypeError("decision token must be an exact string")
    if not value.startswith(DECISION_TOKEN_PREFIX):
        raise ValueError(
            f"decision token must use the canonical {DECISION_TOKEN_PREFIX!r} prefix"
        )

    payload = value[len(DECISION_TOKEN_PREFIX) :]
    if len(payload) != DECISION_TOKEN_PAYLOAD_LENGTH:
        raise ValueError(
            "decision token payload must contain exactly "
            f"{DECISION_TOKEN_PAYLOAD_LENGTH} base64url characters"
        )
    if _DECISION_TOKEN_PAYLOAD.fullmatch(payload) is None:
        raise ValueError(
            "decision token payload must use the unpadded base64url alphabet"
        )

    try:
        decoded = base64.b64decode(
            payload + "==",
            altchars=b"-_",
            validate=True,
        )
    except (binascii.Error, ValueError) as error:
        raise ValueError("decision token payload is not valid base64url") from error
    if len(decoded) != DECISION_TOKEN_PAYLOAD_BYTES:
        raise ValueError(
            "decision token payload must encode exactly "
            f"{DECISION_TOKEN_PAYLOAD_BYTES} bytes"
        )
    canonical = base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=")
    if canonical != payload:
        raise ValueError(
            "decision token payload is not canonical unpadded base64url"
        )
    return DecisionToken(value)


def validate_controller_session(value: object) -> ControllerSession:
    """Return one exact canonical controller-session value without coercion."""

    if type(value) is not str:
        raise TypeError("controller session must be an exact string")
    if not value.startswith(CONTROLLER_SESSION_PREFIX):
        raise ValueError(
            "controller session must use the canonical "
            f"{CONTROLLER_SESSION_PREFIX!r} prefix"
        )

    payload = value[len(CONTROLLER_SESSION_PREFIX) :]
    if len(payload) != CONTROLLER_SESSION_PAYLOAD_LENGTH:
        raise ValueError(
            "controller session payload must contain exactly "
            f"{CONTROLLER_SESSION_PAYLOAD_LENGTH} base64url characters"
        )
    if _CONTROLLER_SESSION_PAYLOAD.fullmatch(payload) is None:
        raise ValueError(
            "controller session payload must use the unpadded base64url alphabet"
        )

    try:
        decoded = base64.b64decode(
            payload + "=",
            altchars=b"-_",
            validate=True,
        )
    except (binascii.Error, ValueError) as error:
        raise ValueError(
            "controller session payload is not valid base64url"
        ) from error
    if len(decoded) != CONTROLLER_SESSION_PAYLOAD_BYTES:
        raise ValueError(
            "controller session payload must encode exactly "
            f"{CONTROLLER_SESSION_PAYLOAD_BYTES} bytes"
        )
    canonical = base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=")
    if canonical != payload:
        raise ValueError(
            "controller session payload is not canonical unpadded base64url"
        )
    return ControllerSession(value)


__all__ = [
    "CONTROLLER_SESSION_PAYLOAD_BITS",
    "CONTROLLER_SESSION_PAYLOAD_BYTES",
    "CONTROLLER_SESSION_PAYLOAD_LENGTH",
    "CONTROLLER_SESSION_PREFIX",
    "CONTROLLER_SESSION_SCHEMA",
    "ControllerSession",
    "DECISION_BINDING_SCHEMA",
    "DECISION_TOKEN_PAYLOAD_BITS",
    "DECISION_TOKEN_PAYLOAD_BYTES",
    "DECISION_TOKEN_PAYLOAD_LENGTH",
    "DECISION_TOKEN_PREFIX",
    "DecisionToken",
    "generate_controller_session",
    "generate_decision_token",
    "validate_controller_session",
    "validate_decision_token",
]
