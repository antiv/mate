"""
Rate limit middleware for auth server.

Intercepts run_sse and widget chat requests, checks limits, returns 429 when blocked.
"""

import json
import logging
from typing import Optional, Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import Message

from server.run_body import ConflictingFieldError, run_field
from shared.utils.rate_limit_service import get_rate_limit_service, RateLimitResult

logger = logging.getLogger(__name__)


async def _extract_user_agent_from_body(body: bytes) -> tuple[Optional[str], Optional[str]]:
    """Parse run_sse JSON body for user_id and app_name (agent). Supports camelCase and snake_case.

    Not the project: a caller could name any project and have its request counted
    against that project's budget instead of the agent's own. The rate limit
    service looks the project up from the agent.
    """
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return (None, None)
    if not isinstance(data, dict):
        return (None, None)
    # The values the runtime will use; a body whose spellings disagree raises
    return (run_field(data, "user_id"), run_field(data, "app_name"))


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Middleware that checks rate limits before proxying to ADK."""

    def __init__(self, app, skip_paths: Optional[list] = None) -> None:
        super().__init__(app)
        self.skip_paths = set(skip_paths or ["/health", "/login", "/static", "/sw.js", "/docs", "/redoc", "/admin-docs", "/admin-redoc", "/admin-openapi.json"])

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        path = request.url.path
        if any(path.startswith(p) for p in self.skip_paths):
            return await call_next(request)

        # Only rate limit run_sse and the public widget endpoints. Feedback is included
        # because it is unauthenticated beyond the widget's public key, so a visitor
        # could otherwise hammer it freely.
        if path != "/run_sse" and not path.startswith("/widget/api/chat") \
                and not path.startswith("/widget/api/feedback"):
            return await call_next(request)

        user_id = "anonymous"
        agent_name = None
        auth_username = None

        # Get auth user for fallback
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Basic "):
            try:
                import base64
                decoded = base64.b64decode(auth_header[6:]).decode("utf-8")
                auth_username = decoded.split(":", 1)[0]
            except Exception:
                pass

        if path == "/run_sse" and request.method == "POST":
            body = await request.body()
            try:
                user_id, agent_name = await _extract_user_agent_from_body(body)
            except ConflictingFieldError as e:
                # Otherwise the limits would be checked for one agent or user and
                # the runtime would run another
                return Response(content=json.dumps({"detail": str(e)}), status_code=400,
                                media_type="application/json")
            user_id = user_id or auth_username or "anonymous"
            # Re-create request with body for downstream
            async def receive() -> Message:
                return {"type": "http.request", "body": body, "more_body": False}
            request = Request(request.scope, receive=receive)
        elif path.startswith("/widget/api/chat") and request.method == "POST":
            body = await request.body()
            try:
                data = json.loads(body.decode("utf-8"))
                user_id = data.get("user_id", "anonymous")
            except Exception:
                user_id = "anonymous"
            agent_name = None
            async def receive() -> Message:
                return {"type": "http.request", "body": body, "more_body": False}
            request = Request(request.scope, receive=receive)

        svc = get_rate_limit_service()
        logger.info("[RATE_LIMIT] Checking path=%s user_id=%s agent=%s", path, user_id, agent_name)
        result, usage = await svc.check_request_limit(
            user_id=user_id,
            agent_name=agent_name,
            auth_username=auth_username,
        )

        if not result.allowed:
            retry_after = int(result.retry_after_seconds or 60)
            return Response(
                content=json.dumps({
                    "detail": result.message,
                    "retry_after": retry_after,
                }),
                status_code=429,
                media_type="application/json",
                headers={"Retry-After": str(retry_after)},
            )

        response = await call_next(request)

        # The user id is the body's, which the proxy only checks downstream. A request
        # it refuses (401, 403, or 400 for a malformed body) did not run, and counting
        # it would let a caller use up another user's allowance by naming them.
        if result.allowed and response.status_code < 400:
            await svc.record_request(user_id=user_id, agent_name=agent_name)

        return response
