from __future__ import annotations

import json
import socket
import threading
import uuid
from typing import Any, Mapping

from .protocol import DEFAULT_HOST, DEFAULT_PORT, PROTOCOL_VERSION, ProtocolError, RemoteError, RpcRequest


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
        self._reader = None
        self._writer = None
        self._lock = threading.Lock()

    def connect(self) -> None:
        if self._socket is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        self._socket = sock
        self._reader = sock.makefile("r", encoding="utf-8", newline="\n")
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
        with self._lock:
            self.connect()
            assert self._reader is not None and self._writer is not None

            request = RpcRequest(uuid.uuid4().hex, method, params or {})
            self._writer.write(json.dumps(request.to_wire(), separators=(",", ":")) + "\n")
            self._writer.flush()

            line = self._reader.readline()
            if not line:
                self.close()
                raise ProtocolError("bridge closed the connection")

            try:
                response = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ProtocolError(f"invalid JSON response: {line!r}") from exc

            if response.get("protocol") != PROTOCOL_VERSION:
                raise ProtocolError(
                    f"protocol mismatch: expected {PROTOCOL_VERSION!r}, "
                    f"got {response.get('protocol')!r}"
                )
            if response.get("id") != request.request_id:
                raise ProtocolError(
                    f"response id mismatch: expected {request.request_id!r}, "
                    f"got {response.get('id')!r}"
                )

            if not response.get("ok", False):
                error = response.get("error") or {}
                raise RemoteError(
                    str(error.get("code", "remote_error")),
                    str(error.get("message", "unknown remote error")),
                    error.get("data"),
                )
            return response.get("result")
