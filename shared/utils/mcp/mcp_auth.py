"""
Who may use the MCP servers MATE serves at /agents/<name>/mcp, /gdrive/mcp and /images/mcp.

The same callers as the OpenAI-compatible API: a Personal Access Token, the
dashboard's login token, Basic auth or a dashboard session, held by an admin or
by a role in ALLOWED_API_ROLES. An agent's MCP server also checks that the agent
is in the request's workspace (a token's own, server/pat_auth.py) and the agent's
own allowed_for_roles; the run is then the caller's, so its sub-agents' roles are
checked against them too. The Google Drive and Image Generation servers work with
the installation's service account and provider keys, which only a workspace with
the server's credentials may use (shared/utils/platform_only.py): a request of
another workspace needs a platform administrator.
"""

import json
import logging

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)


def require_mcp_user(request: Request) -> str:
    """FastAPI dependency: the caller's user_id, or 401/403 from get_pat_user."""
    from server.pat_auth import get_pat_user
    user = get_pat_user(request)
    return user.user_id


def _server_credentials_user(request: Request, refusal: str) -> str:
    """require_mcp_user, in a workspace that may use the installation's credentials
    (FEATURE_SERVER_CREDENTIALS) unless the caller is a platform administrator; 403 with
    refusal otherwise."""
    from server.pat_auth import get_pat_user, is_platform_admin
    from ..database_client import get_database_client
    from ..platform_only import FEATURE_SERVER_CREDENTIALS
    from ..workspaces import workspace_has_feature
    user = get_pat_user(request)
    if is_platform_admin(user):
        return user.user_id
    session = get_database_client().get_session()
    try:
        allowed = bool(session) and workspace_has_feature(
            session, request.state.workspace_id, FEATURE_SERVER_CREDENTIALS)
    finally:
        if session:
            session.close()
    if not allowed:
        raise HTTPException(status_code=403, detail=refusal)
    return user.user_id


def require_drive_user(request: Request) -> str:
    """FastAPI dependency for /gdrive/mcp: it reads Drive with the installation's account."""
    return _server_credentials_user(
        request, "Google Drive uses the installation's account, which this workspace may not use")


def require_image_user(request: Request) -> str:
    """FastAPI dependency for /images/mcp: it generates with the installation's provider keys."""
    return _server_credentials_user(
        request, "Image Generation uses the installation's provider keys, which this workspace may not use")


def mcp_workspace(request: Request) -> int:
    """The workspace require_mcp_user found for the request."""
    from server.pat_auth import pat_workspace
    return pat_workspace(request)


def agent_allowed(user_id: str, agent_name: str, workspace_id: int) -> bool:
    """True if the agent is in the workspace and the user's roles grant access to it
    (admin-only when it has none)."""
    from ..database_client import get_database_client
    from ..models import AgentConfig
    from ..rbac_middleware import get_rbac_middleware
    from ..workspaces import agent_workspace

    session = get_database_client().get_session()
    if not session:
        return False
    try:
        if agent_workspace(session, agent_name) != workspace_id:
            return False
        config = session.query(AgentConfig).filter_by(name=agent_name).first()
        raw_roles = config.allowed_for_roles if config else None
    finally:
        session.close()
    try:
        roles = json.loads(raw_roles) if raw_roles else []
    except (TypeError, ValueError):
        logger.warning("Invalid JSON in allowed_for_roles for agent %s", agent_name)
        roles = []
    allowed, _ = get_rbac_middleware().check_agent_access(
        user_id, {"name": agent_name, "allowed_for_roles": roles})
    return allowed
