from __future__ import annotations

import json
import math
import socket
import threading
import uuid
from typing import Any, BinaryIO, Mapping, TextIO

from .protocol import DEFAULT_HOST, DEFAULT_PORT, PROTOCOL_VERSION, ProtocolError, RemoteError, RpcRequest


# Public result contracts currently permit at most 64 MiB before the RPC
# envelope is added.  Keep a small, fixed allowance for that envelope while
# bounding the read before UTF-8 decoding or JSON parsing.
MAX_BRIDGE_RESPONSE_BYTES = 65 * 1024 * 1024
_MAX_JSON_INTEGER_TOKEN_LENGTH = 128
_MAX_JSON_SAFE_INTEGER = 2**53 - 1


class BridgeClient:
    """Synchronous JSON-lines client for the in-game bridge.

    One request is in flight at a time by design for protocol v0.1. The simple
    transport keeps early reverse-engineering inspectable; batching can be added
    later without changing the environment API.
    """

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._socket: socket.socket | None = None
        self._reader: BinaryIO | None = None
        self._writer: TextIO | None = None
        self._lock = threading.Lock()

    def connect(self) -> None:
        if self._socket is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        self._socket = sock
        self._reader = sock.makefile("rb")
        self._writer = sock.makefile("w", encoding="utf-8", newline="\n")

    def close(self) -> None:
        reader, writer, sock = self._reader, self._writer, self._socket
        self._reader = self._writer = self._socket = None
        for item in (reader, writer, sock):
            if item is not None:
                try:
                    item.close()
                except OSError:
                    pass

    def __enter__(self) -> "BridgeClient":
        self.connect()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def call(self, method: str, params: Mapping[str, Any] | None = None) -> Any:
        return self._call(method, params)

    def call_private(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        sensitive_fields: frozenset[str],
    ) -> Any:
        """Send a sensitive request without exposing its values in failures.

        This transport intentionally has no request logging or callback hook.  It
        redacts all transport/remote exceptions because an untrusted bridge error
        could otherwise echo a controller seed.  Callers must wipe mutable values
        immediately after this synchronous method returns or raises.
        """

        if not isinstance(sensitive_fields, frozenset) or not sensitive_fields:
            raise TypeError("sensitive_fields must be a non-empty frozenset")
        if any(not isinstance(field, str) or not field for field in sensitive_fields):
            raise TypeError("sensitive_fields must contain non-empty strings")
        if not sensitive_fields.issubset(params):
            raise ValueError("private request is missing a declared sensitive field")
        try:
            result = self._call(method, params)
        except Exception:
            # Leave the ``except`` suite before constructing the replacement.  A
            # direct ``raise ... from None`` suppresses display of the original but
            # still leaves it programmatically reachable through ``__context__``.
            # Request construction, mapping validation, JSON serialization, socket
            # I/O and response parsing all occur inside this redaction boundary.
            pass
        else:
            return result
        raise ProtocolError("private bridge call failed; details redacted")

    def _call(
        self, method: str, params: Mapping[str, Any] | None = None
    ) -> Any:
        request = RpcRequest(
            uuid.uuid4().hex,
            method,
            {} if params is None else params,
        )
        with self._lock:
            self.connect()
            assert self._reader is not None and self._writer is not None

            self._writer.write(json.dumps(request.to_wire(), separators=(",", ":")) + "\n")
            self._writer.flush()

            line_bytes = self._reader.readline(MAX_BRIDGE_RESPONSE_BYTES + 1)
            if not line_bytes:
                self.close()
                raise ProtocolError("bridge closed the connection")
            if (
                len(line_bytes) > MAX_BRIDGE_RESPONSE_BYTES
                or not line_bytes.endswith(b"\n")
            ):
                self.close()
                raise ProtocolError(
                    "bridge response line exceeds the transport byte limit "
                    "or is not newline-terminated"
                )

            try:
                try:
                    line = line_bytes.decode("utf-8", "strict")
                    response = _load_response_json(line)
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
                    # Do not include the raw line: private RPC peers are not trusted
                    # to avoid echoing controller-only seed material in a malformed
                    # response.
                    raise ProtocolError("invalid JSON response") from exc
                return _response_result(response, request_id=request.request_id)
            except ProtocolError:
                # A malformed envelope or mismatched id can no longer be associated
                # safely with the next request on this stream. Reconnect instead of
                # risking a permanently shifted request/response sequence.
                self.close()
                raise


def _load_response_json(document: str) -> Any:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON response key")
            result[key] = value
        return result

    def reject_constant(_value: str) -> None:
        raise ValueError("non-finite JSON response number")

    def finite_float(value: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite JSON response number")
        # JSON has no signed-zero distinction. Canonicalize it at the transport
        # boundary so semantically equal payloads cannot diverge downstream.
        return 0.0 if number == 0.0 else number

    def safe_integer(value: str) -> int:
        if len(value) > _MAX_JSON_INTEGER_TOKEN_LENGTH:
            raise ValueError("JSON response integer token exceeds the limit")
        number = int(value, 10)
        if not -_MAX_JSON_SAFE_INTEGER <= number <= _MAX_JSON_SAFE_INTEGER:
            raise ValueError("JSON response integer is outside the lossless range")
        return number

    return json.loads(
        document,
        object_pairs_hook=unique_object,
        parse_constant=reject_constant,
        parse_float=finite_float,
        parse_int=safe_integer,
    )


def _response_result(response: Any, *, request_id: str) -> Any:
    if not isinstance(response, dict):
        raise ProtocolError("bridge response must be a JSON object")

    base_fields = {"protocol", "id", "ok"}
    missing_base = sorted(base_fields - set(response))
    if missing_base:
        raise ProtocolError(
            f"bridge response is missing required fields: {missing_base}"
        )

    protocol = response["protocol"]
    if not isinstance(protocol, str):
        raise ProtocolError("bridge response protocol must be a string")
    if protocol != PROTOCOL_VERSION:
        raise ProtocolError(
            f"protocol mismatch: expected {PROTOCOL_VERSION!r}, got {protocol!r}"
        )

    response_id = response["id"]
    if not isinstance(response_id, str):
        raise ProtocolError("bridge response id must be a string")
    if response_id != request_id:
        raise ProtocolError(
            f"response id mismatch: expected {request_id!r}, got {response_id!r}"
        )

    ok = response["ok"]
    if not isinstance(ok, bool):
        raise ProtocolError("bridge response ok must be a boolean")

    if ok:
        expected_fields = base_fields | {"result"}
        _require_exact_response_fields(response, expected_fields, branch="success")
        return response["result"]

    expected_fields = base_fields | {"error"}
    _require_exact_response_fields(response, expected_fields, branch="failure")
    error = response["error"]
    if not isinstance(error, dict):
        raise ProtocolError("bridge failure error must be a JSON object")
    required_error_fields = {"code", "message"}
    allowed_error_fields = required_error_fields | {"data"}
    missing_error = sorted(required_error_fields - set(error))
    extra_error = sorted(set(error) - allowed_error_fields)
    if missing_error:
        raise ProtocolError(
            f"bridge failure error is missing required fields: {missing_error}"
        )
    if extra_error:
        raise ProtocolError(
            f"bridge failure error contains unsupported fields: {extra_error}"
        )
    for field in ("code", "message"):
        value = error[field]
        if not isinstance(value, str):
            raise ProtocolError(f"bridge failure error {field} must be a string")
        if not value.strip():
            raise ProtocolError(f"bridge failure error {field} must be non-empty")
    raise RemoteError(error["code"], error["message"], error.get("data"))


def _require_exact_response_fields(
    response: dict[str, Any],
    expected: set[str],
    *,
    branch: str,
) -> None:
    missing = sorted(expected - set(response))
    extra = sorted(set(response) - expected)
    if missing:
        raise ProtocolError(
            f"bridge {branch} response is missing required fields: {missing}"
        )
    if extra:
        raise ProtocolError(
            f"bridge {branch} response contains unsupported fields: {extra}"
        )
