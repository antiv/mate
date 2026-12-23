"""
The workspace switcher (documents/design/workspaces.md, "Dashboard"): the workspaces a
dashboard user may open, and the one their session works in.

GET /dashboard/api/workspaces lists them. PUT /dashboard/api/workspaces/current keeps
the choice in the session, which server/request_context.py reads on every later
request without an X-MATE-Workspace header. Members may call both
(server/dashboard_authz.py allowlists them), since the Work Room follows the workspace
too. base.html shows the switcher only to a user with more than one workspace.
"""

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from server.request_context import (
    SESSION_WORKSPACE_KEY, RequestContext, get_api_request_context, resolve_workspace,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/dashboard/api/workspaces", tags=["Dashboard - Workspaces"])


def workspaces_for(user_id: str, is_platform_admin: bool) -> List[Dict[str, Any]]:
    """The open workspaces (neither closed nor suspended) the user may open, lowest id
    first, each with the user's role in it: every workspace for a platform
    administrator (role None where they are no member), else their memberships."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import Workspace, WorkspaceMember
    from shared.utils.workspaces import open_filters

    session = get_database_client().get_session()
    if not session:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        query = session.query(Workspace.id, Workspace.name, WorkspaceMember.role).outerjoin(
            WorkspaceMember, (WorkspaceMember.workspace_id == Workspace.id)
            & (WorkspaceMember.user_id == user_id)).filter(*open_filters())
        if not is_platform_admin:
            query = query.filter(WorkspaceMember.user_id.isnot(None))
        return [{"id": workspace_id, "name": name, "role": role}
                for workspace_id, name, role in query.order_by(Workspace.id)]
    finally:
        session.close()


def workspace_targets(user_id: str, is_platform_admin: bool, current: int) -> List[Dict[str, Any]]:
    """The workspaces other than the current one that the user may copy or move an agent
    or a project into: those where they are an owner or admin, and every one for a
    platform administrator (#495, #498)."""
    from shared.utils.workspaces import ROLE_ADMIN, ROLE_OWNER

    return [{"id": w["id"], "name": w["name"]}
            for w in workspaces_for(user_id, is_platform_admin)
            if w["id"] != current and (is_platform_admin or w["role"] in (ROLE_OWNER, ROLE_ADMIN))]


def copy_targets(user_id: str, is_platform_admin: bool, current: int) -> List[Dict[str, Any]]:
    """workspace_targets() that have a project, each with its projects: where an agent
    may be copied or moved to."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import Project

    targets = [{**w, "projects": []} for w in workspace_targets(user_id, is_platform_admin, current)]
    if not targets:
        return []
    session = get_database_client().get_session()
    if not session:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        by_id = {t["id"]: t for t in targets}
        for project_id, name, workspace_id in session.query(
                Project.id, Project.name, Project.workspace_id).filter(
                Project.workspace_id.in_(list(by_id))).order_by(Project.name):
            by_id[workspace_id]["projects"].append({"id": project_id, "name": name})
    finally:
        session.close()
    return [t for t in targets if t["projects"]]


def switcher_for(request: Request) -> Optional[Dict[str, Any]]:
    """For base.html: {"current", "workspaces"} when the signed-in user may open more
    than one workspace, else None. Never raises: the page renders without it."""
    from server.auth import get_dashboard_auth_user, is_admin_user
    try:
        user_id = get_dashboard_auth_user(request)
        if not user_id:
            return None
        platform_admin = is_admin_user(request)
        workspaces = workspaces_for(user_id, platform_admin)
        if len(workspaces) < 2:
            return None
        return {"current": resolve_workspace(request, user_id, platform_admin)[0],
                "workspaces": workspaces}
    except Exception as e:
        logger.debug("Workspace switcher left out: %s", e)
        return None


def decides_approvals(request: Request) -> bool:
    """For base.html: whether a signed-in member who is no admin decides some approval
    requests of the workspace by an agent role (approval_service.decides_by_role), so
    the sidebar and the palette offer Approvals. Never raises. Answered once a request:
    the sidebar and the palette both ask, and an async route asks first off the event
    loop (asyncio.to_thread), so the template reads it from request.state."""
    cached = getattr(request.state, "decides_approvals", None)
    if cached is not None:
        return cached
    request.state.decides_approvals = _decides_approvals(request)
    return request.state.decides_approvals


def operates_handoffs(request: Request) -> bool:
    """For base.html: whether a signed-in member who is no admin is an operator of some
    agent of the workspace (handoff.operates), so the sidebar and the palette offer
    Handed over. Never raises; answered once a request, as decides_approvals."""
    cached = getattr(request.state, "operates_handoffs", None)
    if cached is not None:
        return cached
    request.state.operates_handoffs = _operates_handoffs(request)
    return request.state.operates_handoffs


def _operates_handoffs(request: Request) -> bool:
    from server.auth import get_dashboard_auth_user, is_admin_user
    from shared.utils.database_client import get_database_client
    from shared.utils.handoff import operates
    try:
        user_id = get_dashboard_auth_user(request)
        if not user_id or is_admin_user(request):
            return False
        workspace_id = resolve_workspace(request, user_id, False)[0]
        db = get_database_client()
        session = db.get_session() if db else None
        if session is None:
            return False
        try:
            return operates(session, workspace_id, user_id)
        finally:
            session.close()
    except Exception as e:
        logger.debug("Handed over left out of the member's navigation: %s", e)
        return False


def _decides_approvals(request: Request) -> bool:
    from server.auth import get_dashboard_auth_user, is_admin_user
    from shared.utils.approval_service import decides_by_role
    from shared.utils.database_client import get_database_client
    try:
        user_id = get_dashboard_auth_user(request)
        if not user_id or is_admin_user(request):
            return False
        workspace_id = resolve_workspace(request, user_id, False)[0]
        db = get_database_client()
        session = db.get_session() if db else None
        if session is None:
            return False
        try:
            return decides_by_role(session, workspace_id, user_id)
        finally:
            session.close()
    except Exception as e:
        logger.debug("Approvals left out of the member's navigation: %s", e)
        return False


@router.get("")
def list_workspaces(ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The workspaces the caller may open, and the current one."""
    return {"current": ctx.workspace_id,
            "workspaces": workspaces_for(ctx.user_id, ctx.is_platform_admin)}


@router.put("/current")
def switch_workspace(request: Request, body: Dict[str, Any] = Body(...),
                           ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Work in another workspace for the rest of this dashboard session."""
    workspace_id = body.get("workspace_id")
    if not isinstance(workspace_id, int) or isinstance(workspace_id, bool):
        raise HTTPException(status_code=400, detail="workspace_id must be an integer")
    if workspace_id not in {w["id"] for w in workspaces_for(ctx.user_id, ctx.is_platform_admin)}:
        raise HTTPException(status_code=404, detail="Workspace not found")
    request.session[SESSION_WORKSPACE_KEY] = workspace_id
    return {"current": workspace_id}
