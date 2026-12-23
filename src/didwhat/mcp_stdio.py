from __future__ import annotations

import json
import re
import sys
import threading
from contextlib import redirect_stdout

import anyio
import mcp_types as types
from mcp.server.stdio import stdio_server


MAX_BODY = 4 * 1024 * 1024


def envelope_error(msg) -> str | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return "Expected a JSON-RPC 2.0 object"
    if "id" in msg and (type(msg["id"]) not in (str, int)):
        return "Request ID must be a string or integer"
    if "method" in msg:
        if not isinstance(msg["method"], str):
            return "Method must be a string"
        if msg["method"].startswith("notifications/") and "id" in msg:
            return "Notifications must not have an ID"
    elif "id" not in msg or ("result" in msg) == ("error" in msg):
        return "Invalid JSON-RPC envelope"
    return None


class _FrameError(ValueError):
    def __init__(self, message: str, framed: bool = False):
        super().__init__(message)
        self.framed = framed


class _Output:
    def __init__(self, wire):
        self.wire = wire
        self.frames: dict[str | int, bool] = {}
        self.lock = threading.Lock()

    def emit(self, message: dict, framed: bool = False) -> None:
        payload = json.dumps(message, ensure_ascii=False).encode("utf-8")
        with self.lock:
            self.wire.write((f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload) if framed else payload + b"\n")
            self.wire.flush()

    def write(self, text: str) -> int:
        for line in text.splitlines():
            if line.strip():
                msg = json.loads(line)
                self.emit(msg, self.frames.pop(msg.get("id"), False))
        return len(text)

    def flush(self):
        with self.lock:
            self.wire.flush()

    def close(self):
        pass  # The process owns its standard streams.


class _Input:
    def __init__(self, wire, output: _Output):
        self.wire, self.output = wire, output
        self.pending: bytes | None = None

    def _frame(self) -> tuple[bytes | None, bool]:
        line = self.pending if self.pending is not None else self.wire.readline(MAX_BODY + 1)
        self.pending = None
        if not line:
            return None, False
        if len(line) > MAX_BODY:
            raise _FrameError("NDJSON message exceeds 4 MiB")
        if not line.strip().lower().startswith(b"content-length:"):
            return line, False
        raw_length = line.strip().partition(b":")[2].strip()
        digits = raw_length.lstrip(b"0") or b"0"
        length = int(digits) if raw_length.isdigit() and len(digits) <= len(str(MAX_BODY)) else -1
        header_size = len(line)
        while True:
            header = self.wire.readline(8193)
            header_size += len(header)
            if header_size > 8192:
                raise _FrameError("Frame headers exceed 8 KiB", True)
            if not header or header in (b"\n", b"\r\n"):
                break
            if not re.match(rb"[A-Za-z0-9-]+:", header):
                self.pending = header
                raise _FrameError("Missing frame header separator", True)
        if not 0 <= length <= MAX_BODY:
            raise _FrameError("Content-Length must be between 0 and 4 MiB", True)
        body = self.wire.read(length)
        if len(body) != length:
            raise _FrameError("Incomplete frame body", True)
        return body, True

    def readline(self) -> str:
        while True:
            framed = False
            try:
                body, framed = self._frame()
            except _FrameError as exc:
                self.output.emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}, exc.framed)
                continue
            if body is None:
                return ""
            if body.strip() == b"" and not framed:
                continue
            try:
                msg = json.loads(body)
            except (ValueError, RecursionError):
                self.output.emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}, framed)
                continue
            error = envelope_error(msg)
            if error:
                request_id = msg.get("id") if isinstance(msg, dict) and type(msg.get("id")) in (str, int) else None
                self.output.emit({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32600, "message": error}}, framed)
                continue
            if "method" in msg and "params" in msg and not isinstance(msg["params"], dict):
                if "id" in msg:
                    self.output.emit({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32602, "message": "MCP parameters must be an object"}}, framed)
                continue
            try:
                types.jsonrpc_message_adapter.validate_json(body, by_name=False)
            except ValueError:
                self.output.emit({"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32600, "message": "Invalid JSON-RPC envelope"}}, framed)
                continue
            if "method" in msg and "id" in msg:
                self.output.frames[msg["id"]] = framed
            return body.decode("utf-8").strip() + "\n"

    def close(self):
        pass


def run_stdio(server) -> None:
    """Official lifecycle/dispatch with a bounded legacy framing bridge."""
    output = _Output(sys.stdout.buffer)
    input = _Input(sys.stdin.buffer, output)

    async def serve():
        async with stdio_server(stdin=anyio.wrap_file(input), stdout=anyio.wrap_file(output)) as (read, write):
            await server.run(read, write, server.create_initialization_options())

    with redirect_stdout(sys.stderr):
        anyio.run(serve)
