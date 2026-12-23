"""
The largest request body the auth server takes: MAX_REQUEST_BYTES, 64 MiB by default
(0 turns the limit off).

A JSON body is read into memory whole before a route sees it, so without a limit one
request could hold as much memory as its sender wished. A request whose Content-Length
says more is answered 413 before it is read; one that sends more than it said, or names
no length (chunked), is cut off with a 413 when it passes the limit.

The limit is above every body the server takes on purpose: a knowledge file (25 MB), a
chat's attachments, a client's folder documents (20 at a time), an import.
"""

import json
import logging
import os

from starlette.exceptions import HTTPException
from starlette.types import Message

logger = logging.getLogger(__name__)

DEFAULT_MAX_BYTES = 64 * 1024 * 1024


def max_bytes() -> int:
    """MAX_REQUEST_BYTES, or the default when it is unset or not a whole number."""
    try:
        return max(0, int(os.getenv("MAX_REQUEST_BYTES", str(DEFAULT_MAX_BYTES))))
    except ValueError:
        return DEFAULT_MAX_BYTES


class RequestTooLarge(HTTPException):
    def __init__(self, limit: int) -> None:
        super().__init__(status_code=413, detail=f"The request is larger than {limit} bytes")


class BodyLimitMiddleware:
    """Pure ASGI middleware: refuses a body larger than max_bytes() with a 413."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        limit = max_bytes() if scope["type"] == "http" else 0
        if not limit:
            await self.app(scope, receive, send)
            return
        declared = dict(scope.get("headers") or []).get(b"content-length")
        try:
            too_large = declared is not None and int(declared) > limit
        except ValueError:
            too_large = False
        if too_large:
            await _refuse(send, limit)
            return

        received = 0
        started = False

        async def counted_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise RequestTooLarge(limit)
            return message

        async def watched_send(message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, watched_send)
        except RequestTooLarge:
            # Read outside a route (a middleware), so no handler answered it
            if started:
                raise
            await _refuse(send, limit)


async def _refuse(send, limit: int) -> None:
    logger.warning("Request body over MAX_REQUEST_BYTES (%s) refused", limit)
    body = json.dumps({"detail": f"The request is larger than {limit} bytes"}).encode()
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
