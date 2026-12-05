"""
What a client such as MATE Desktop asks a server first (#498, 9.3). The routes it uses
after that are its contract: docs/dev/client-contract.md.

    GET /api/client/info   the server's version and what it supports; no sign-in
    GET /api/client/me     who the caller is, and in which workspace
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends

from server.request_context import RequestContext, get_api_request_context
from shared.version import VERSION

router = APIRouter(prefix="/api/client", tags=["Client"])

# Raised when a route of docs/dev/client-contract.md changes in a way a client of the
# previous one would break on. Adding a route or a field doesn't raise it.
CONTRACT = 1

# What a client can't assume of every server of this contract. A server older than a
# feature doesn't list it.
FEATURES = ("app_sign_in", "client_tools")


@router.get("/info")
def client_info() -> Dict[str, Any]:
    """The server's version and what it supports, for a client to tell an older server
    before it signs in. A server without this route predates the contract."""
    return {"server": "mate", "version": VERSION, "contract": CONTRACT, "features": list(FEATURES)}


@router.get("/me")
def client_me(ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The caller's user id, which their sessions are under (/apps/{agent}/users/{user_id}),
    and the workspace the request works in: X-MATE-Workspace's, else their default."""
    return {"user_id": ctx.user_id, "workspace_id": ctx.workspace_id,
            "workspace_role": ctx.workspace_role, "is_admin": ctx.is_admin,
            "is_platform_admin": ctx.is_platform_admin}
