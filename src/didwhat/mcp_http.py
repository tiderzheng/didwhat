from __future__ import annotations

import json

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from didwhat.mcp_stdio import MAX_BODY, envelope_error


class MCPEnvelopeMiddleware:
    """Normalize invalid HTTP envelopes before SDK transport/lifecycle dispatch."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["path"] != "/mcp" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        content_type = dict(scope["headers"]).get(b"content-type", b"").split(b";", 1)[0].strip().lower()
        if content_type != b"application/json":
            await self.app(scope, receive, send)
            return
        body = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            body.extend(event.get("body", b""))
            if len(body) > MAX_BODY:
                await self._error(scope, receive, send, -32600, "MCP request exceeds 4 MiB", 413)
                return
            if not event.get("more_body", False):
                break
        try:
            message = json.loads(body)
        except (ValueError, RecursionError):
            await self._error(scope, receive, send, -32700, "Invalid JSON")
            return
        error = envelope_error(message)
        if not error and "method" not in message:
            error = "HTTP MCP expects a request or notification"
        if error:
            request_id = message.get("id") if isinstance(message, dict) and type(message.get("id")) in (str, int) else None
            await self._error(scope, receive, send, -32600, error, request_id=request_id)
            return
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    @staticmethod
    async def _error(scope, receive, send, code, message, status=400, request_id=None):
        response = JSONResponse({"jsonrpc": "2.0", "id": request_id,
            "error": {"code": code, "message": message}}, status_code=status)
        await response(scope, receive, send)
