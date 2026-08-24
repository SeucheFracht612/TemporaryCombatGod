from __future__ import annotations

import json
import socketserver
import threading
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

import pytest

from soc_rl.client import BridgeClient
from soc_rl.protocol import PROTOCOL_VERSION, ProtocolError, RemoteError, RpcRequest


ResponseFactory = Callable[[dict[str, Any]], Any]


@contextmanager
def _response_server(
    response: Any | ResponseFactory,
    *,
    raw: bool = False,
    terminate: bool = True,
):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            request = json.loads(self.rfile.readline())
            payload = response(request) if callable(response) else response
            wire = payload if raw else json.dumps(payload, separators=(",", ":"))
            if isinstance(wire, str):
                wire = wire.encode("utf-8")
            self.wfile.write(wire.rstrip(b"\n") + (b"\n" if terminate else b""))
            self.wfile.flush()

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = Server(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _success(request: dict[str, Any], result: Any = None) -> dict[str, Any]:
    return {
        "protocol": PROTOCOL_VERSION,
        "id": request["id"],
        "ok": True,
        "result": result,
    }


def _failure(
    request: dict[str, Any],
    *,
    code: Any = "bad_request",
    message: Any = "request failed",
    include_data: bool = False,
    data: Any = None,
) -> dict[str, Any]:
    error = {"code": code, "message": message}
    if include_data:
        error["data"] = data
    return {
        "protocol": PROTOCOL_VERSION,
        "id": request["id"],
        "ok": False,
        "error": error,
    }


def _call(
    response: Any | ResponseFactory,
    *,
    raw: bool = False,
    terminate: bool = True,
) -> Any:
    with _response_server(response, raw=raw, terminate=terminate) as port:
        with BridgeClient(port=port) as client:
            return client.call("ping")


def test_exact_success_envelope_requires_but_preserves_null_result() -> None:
    assert _call(lambda request: _success(request, None)) is None


def test_exact_failure_envelope_preserves_structured_remote_error() -> None:
    with pytest.raises(RemoteError) as caught:
        _call(
            lambda request: _failure(
                request,
                code="stale_action",
                message="battle advanced",
                include_data=True,
                data={"state_hash": "next"},
            )
        )

    assert caught.value.code == "stale_action"
    assert caught.value.message == "battle advanced"
    assert caught.value.data == {"state_hash": "next"}


@pytest.mark.parametrize("response", (None, [], "response", 1, True))
def test_non_object_json_response_is_always_a_protocol_error(response: Any) -> None:
    with pytest.raises(ProtocolError, match="must be a JSON object"):
        _call(response)


@pytest.mark.parametrize("wire", (b"{", b"not-json", b'"unterminated'))
def test_malformed_json_response_is_a_protocol_error(wire: bytes) -> None:
    with pytest.raises(ProtocolError, match="invalid JSON response"):
        _call(wire, raw=True)


@pytest.mark.parametrize("ok", ("false", "true", 0, 1, None, [], {}))
def test_ok_must_be_an_exact_json_boolean(ok: Any) -> None:
    def response(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _success(request, {})
        envelope["ok"] = ok
        return envelope

    with pytest.raises(ProtocolError, match="ok must be a boolean"):
        _call(response)


@pytest.mark.parametrize(
    ("field", "message"),
    (
        ("protocol", "missing required fields"),
        ("id", "missing required fields"),
        ("ok", "missing required fields"),
        ("result", "success response is missing required fields"),
    ),
)
def test_success_requires_every_envelope_field(field: str, message: str) -> None:
    def response(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _success(request, {})
        del envelope[field]
        return envelope

    with pytest.raises(ProtocolError, match=message):
        _call(response)


def test_failure_requires_error_field() -> None:
    def response(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _failure(request)
        del envelope["error"]
        return envelope

    with pytest.raises(ProtocolError, match="failure response is missing required fields"):
        _call(response)


@pytest.mark.parametrize(
    "mutate",
    (
        lambda envelope: envelope.update(error={"code": "x", "message": "x"}),
        lambda envelope: envelope.update(extra=True),
    ),
)
def test_success_forbids_error_and_unknown_envelope_fields(mutate) -> None:
    def response(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _success(request, {})
        mutate(envelope)
        return envelope

    with pytest.raises(ProtocolError, match="unsupported fields"):
        _call(response)


@pytest.mark.parametrize(
    "mutate",
    (
        lambda envelope: envelope.update(result={}),
        lambda envelope: envelope.update(extra=True),
    ),
)
def test_failure_forbids_result_and_unknown_envelope_fields(mutate) -> None:
    def response(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _failure(request)
        mutate(envelope)
        return envelope

    with pytest.raises(ProtocolError, match="unsupported fields"):
        _call(response)


@pytest.mark.parametrize("error", (None, [], "error", 1, True))
def test_failure_error_must_be_an_object(error: Any) -> None:
    def response(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _failure(request)
        envelope["error"] = error
        return envelope

    with pytest.raises(ProtocolError, match="error must be a JSON object"):
        _call(response)


@pytest.mark.parametrize("field", ("code", "message"))
def test_failure_error_requires_code_and_message(field: str) -> None:
    def response(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _failure(request)
        del envelope["error"][field]
        return envelope

    with pytest.raises(ProtocolError, match="error is missing required fields"):
        _call(response)


@pytest.mark.parametrize("field", ("code", "message"))
@pytest.mark.parametrize("value", (None, 1, True, [], {}, "", "   "))
def test_failure_code_and_message_are_nonempty_strings(
    field: str,
    value: Any,
) -> None:
    def response(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _failure(request)
        envelope["error"][field] = value
        return envelope

    with pytest.raises(ProtocolError, match=rf"error {field} must be"):
        _call(response)


def test_failure_error_rejects_unknown_fields() -> None:
    def response(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _failure(request)
        envelope["error"]["traceback"] = "hidden implementation detail"
        return envelope

    with pytest.raises(ProtocolError, match="error contains unsupported fields"):
        _call(response)


def test_protocol_and_response_id_require_exact_strings_and_values() -> None:
    def bad_protocol(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _success(request, {})
        envelope["protocol"] = 1
        return envelope

    with pytest.raises(ProtocolError, match="protocol must be a string"):
        _call(bad_protocol)

    def bad_id(request: dict[str, Any]) -> dict[str, Any]:
        envelope = _success(request, {})
        envelope["id"] = request["id"] + "-other"
        return envelope

    with pytest.raises(ProtocolError, match="response id mismatch"):
        _call(bad_id)


def test_protocol_error_closes_the_desynchronized_connection() -> None:
    with _response_server(lambda request: [request["id"]]) as port:
        client = BridgeClient(port=port)
        with pytest.raises(ProtocolError):
            client.call("ping")
        assert client._socket is None


def test_transport_rejects_duplicate_keys_and_nonfinite_numbers() -> None:
    def duplicate(request: dict[str, Any]) -> str:
        return (
            '{"protocol":'
            + json.dumps(PROTOCOL_VERSION)
            + ',"id":'
            + json.dumps(request["id"])
            + ',"ok":true,"ok":true,"result":{}}'
        )

    with pytest.raises(ProtocolError, match="invalid JSON response"):
        _call(duplicate, raw=True)

    def nonfinite(request: dict[str, Any]) -> str:
        return (
            '{"protocol":'
            + json.dumps(PROTOCOL_VERSION)
            + ',"id":'
            + json.dumps(request["id"])
            + ',"ok":true,"result":NaN}'
        )

    with pytest.raises(ProtocolError, match="invalid JSON response"):
        _call(nonfinite, raw=True)

    def overflowing_finite_literal(request: dict[str, Any]) -> str:
        return (
            '{"protocol":'
            + json.dumps(PROTOCOL_VERSION)
            + ',"id":'
            + json.dumps(request["id"])
            + ',"ok":true,"result":1e10000}'
        )

    with pytest.raises(ProtocolError, match="invalid JSON response"):
        _call(overflowing_finite_literal, raw=True)


def test_transport_bounds_response_before_utf8_or_json_parsing(monkeypatch) -> None:
    monkeypatch.setattr("soc_rl.client.MAX_BRIDGE_RESPONSE_BYTES", 128)

    with _response_server(b"{" + (b"x" * 256), raw=True) as port:
        client = BridgeClient(port=port)
        with pytest.raises(ProtocolError, match="transport byte limit"):
            client.call("ping")
        assert client._socket is None


def test_transport_requires_newline_and_strict_utf8() -> None:
    with pytest.raises(ProtocolError, match="newline-terminated"):
        _call(b"{}", raw=True, terminate=False)
    with pytest.raises(ProtocolError, match="invalid JSON response"):
        _call(b"\xff", raw=True)


def test_transport_rejects_non_lossless_json_integers() -> None:
    with pytest.raises(ProtocolError, match="invalid JSON response"):
        _call(lambda request: _success(request, 2**53))


def test_private_call_redacts_remote_seed_echo_and_exception_chain() -> None:
    secret = "controller-seed-must-not-escape"

    def response(request: dict[str, Any]) -> dict[str, Any]:
        assert request["params"]["controller_seed"] == secret
        return _failure(request, message=f"remote echoed {secret}")

    with _response_server(response) as port:
        with BridgeClient(port=port) as client:
            with pytest.raises(ProtocolError) as caught:
                client.call_private(
                    "battle.sim.fair_stochastic_session_open",
                    {"controller_seed": secret},
                    sensitive_fields=frozenset({"controller_seed"}),
                )

    rendered = f"{caught.value!r} {caught.value}"
    assert secret not in rendered
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert "details redacted" in rendered


def test_private_call_redacts_request_construction_and_json_failures() -> None:
    secret = "serialization-secret"
    client = BridgeClient()

    class UnusedWriter:
        def write(self, _value: str) -> None:
            raise AssertionError("JSON serialization should fail before writer use")

    # Mark a synthetic connected state so this test reaches json.dumps without a
    # real socket. The exploding value must remain absent from the replacement.
    client._socket = object()  # type: ignore[assignment]
    client._reader = object()
    client._writer = UnusedWriter()

    class ExplodingValue:
        def __repr__(self) -> str:
            return secret

    with pytest.raises(ProtocolError) as caught:
        client.call_private(
            "battle.sim.fair_stochastic_session_open",
            {"controller_seed": ExplodingValue()},
            sensitive_fields=frozenset({"controller_seed"}),
        )
    assert secret not in f"{caught.value!r} {caught.value}"
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    ("request_id", "method", "params", "error", "message"),
    (
        (1, "ping", {}, TypeError, "request id must be a string"),
        ("", "ping", {}, ValueError, "request id must be non-empty"),
        ("id", None, {}, TypeError, "request method must be a string"),
        ("id", "   ", {}, ValueError, "request method must be non-empty"),
        ("id", "ping", [], TypeError, "request params must be an object"),
        ("id", "ping", {1: "value"}, TypeError, "params keys must be strings"),
    ),
)
def test_rpc_request_rejects_coercible_or_ambiguous_wire_values(
    request_id: Any,
    method: Any,
    params: Any,
    error: type[Exception],
    message: str,
) -> None:
    with pytest.raises(error, match=message):
        RpcRequest(request_id, method, params)
