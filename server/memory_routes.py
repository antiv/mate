"""
An agent's memories of people (#555, 1.4): what the agent page's Memory tab lists and
deletes.

An admin of the workspace (DashboardAuthzMiddleware) lists the people a root agent of
the workspace remembers and each one's memories, finds one person by what runs know
them by, and deletes one memory, a person's, or all of the agent's. An agent of another
workspace is a 404. A person is their end-user tag (shared/utils/end_users.py): the
value it was made from is not stored, so finding someone makes the tag from what the
admin types, and keeps nothing of it. Every deletion writes an audit entry with the
person's tag and how many were deleted, never the memories' text.

The person's own routes, GET and DELETE /api/client/memories (server/client_routes.py)
and the widget's /widget/api/memories (server/widget_routes.py), use own_memories and
forget_own below.

The work is in shared/utils/person_memory.py.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from server.member_routes import open_session
from server.request_context import RequestContext, get_api_request_context
from shared.utils import audit_service, person_memory
from shared.utils.models import AgentConfig, Project, WidgetApiKey

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/dashboard/api/agents", tags=["Dashboard - Memory"])

MAX_LISTED = 200


class _Agent:
    """The agent's columns the routes need, read before the session closes."""

    def __init__(self, row: AgentConfig) -> None:
        self.name, self.project_id, self.tool_config = row.name, row.project_id, row.tool_config


def _agent(session: Session, ctx: RequestContext, agent_name: str) -> _Agent:
    agent = session.query(AgentConfig).join(Project, Project.id == AgentConfig.project_id).filter(
        AgentConfig.name == agent_name, Project.workspace_id == ctx.workspace_id).first()
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return _Agent(agent)


def _person(person: str) -> str:
    if not person_memory.is_person(person):
        raise HTTPException(status_code=404, detail="Person not found")
    return person


def _when(value: Optional[datetime]) -> Optional[str]:
    """Stored as naive UTC; sent as UTC, so the page shows the reader's time."""
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _found(session: Session, ctx: RequestContext, user_id: Optional[str], widget_key_id: Optional[int],
           visitor_id: Optional[str], app_user_id: Optional[str], end_user: Optional[str]) -> Optional[str]:
    """The tag of the person the admin looks for, or None when nothing was asked."""
    asked = [bool(user_id), widget_key_id is not None or bool(visitor_id), bool(app_user_id) or bool(end_user)]
    if sum(asked) > 1:
        raise HTTPException(status_code=400, detail="Look for a user, a widget visitor or an app's user, one at a time")
    if user_id:
        person = person_memory.person_of_user(user_id)
    elif asked[1]:
        if widget_key_id is None or not visitor_id:
            raise HTTPException(status_code=400, detail="A widget visitor needs widget_key_id and visitor_id")
        key = session.query(WidgetApiKey).join(Project, Project.id == WidgetApiKey.project_id).filter(
            WidgetApiKey.id == widget_key_id, Project.workspace_id == ctx.workspace_id).first()
        if key is None:
            raise HTTPException(status_code=404, detail="Widget key not found")
        person = person_memory.person_of_user(f"widget_{key.id}_{visitor_id}")
    elif asked[2]:
        if not app_user_id or not end_user:
            raise HTTPException(status_code=400, detail="An app's user needs app_user_id and end_user")
        person = person_memory.person_named_by(app_user_id, end_user)
    else:
        return None
    if not person:
        raise HTTPException(status_code=503, detail="The end-user key is not available")
    return person


def _via_labels(session: Session, people: list) -> None:
    """A widget visitor's key, by its label."""
    ids = {int(p["via_id"]) for p in people
           if p["via"] == person_memory.VIA_WIDGET and str(p["via_id"] or "").isdigit()}
    labels = {key.id: key.label for key in session.query(WidgetApiKey).filter(WidgetApiKey.id.in_(ids))} if ids else {}
    for p in people:
        if p["via"] == person_memory.VIA_WIDGET and str(p["via_id"] or "").isdigit():
            p["widget_key_label"] = labels.get(int(p["via_id"]))


def _busy(session: Session, people: list) -> None:
    """An app's person with more conversations in the last day than one person has: the
    app may not name its users, who then share one memory."""
    apps = [p["person"] for p in people if p["via"] == person_memory.VIA_APP]
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
    counts = person_memory.conversations_since(session, apps, since)
    for p in people:
        if p["via"] == person_memory.VIA_APP:
            p["conversations_today"] = counts.get(p["person"], 0)
            p["busy"] = p["conversations_today"] > person_memory.BUSY_CONVERSATIONS


def _audit(ctx: RequestContext, agent: _Agent, request: Request, details: Dict[str, Any]) -> None:
    audit_service.log(ctx.user_id, audit_service.ACTION_PERSON_MEMORY_DELETE, audit_service.RESOURCE_AGENT,
                      resource_id=agent.name, details=details, request=request,
                      project_id=agent.project_id, workspace_id=ctx.workspace_id)


@router.get("/{agent_name}/memories")
def list_people(agent_name: str, ctx: RequestContext = Depends(get_api_request_context),
                offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=MAX_LISTED),
                user_id: Optional[str] = Query(None, max_length=255),
                widget_key_id: Optional[int] = Query(None),
                visitor_id: Optional[str] = Query(None, max_length=255),
                app_user_id: Optional[str] = Query(None, max_length=255),
                end_user: Optional[str] = Query(None, max_length=255)) -> Dict[str, Any]:
    """The people the agent remembers, the most recently updated first, with the agent's
    memory settings. With user_id, widget_key_id and visitor_id, or app_user_id and
    end_user: that person only."""
    session = open_session()
    try:
        agent = _agent(session, ctx, agent_name)
        person = _found(session, ctx, user_id, widget_key_id, visitor_id, app_user_id, end_user)
        people, total = person_memory.people(session, ctx.workspace_id, agent.name, person, offset, limit)
        _via_labels(session, people)
        _busy(session, people)
        settings = person_memory.parse_settings(agent.tool_config)
        retention = person_memory.retention_of(agent.tool_config)
    finally:
        session.close()
    for p in people:
        p["updated_at"] = _when(p["updated_at"])
    return {"people": people, "total": total, "searched": person is not None,
            "enabled": settings is not None, "retention_days": retention}


@router.get("/{agent_name}/memories/{person}")
def list_memories(agent_name: str, person: str,
                  ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The person's memories of the agent, the most recently updated first."""
    person = _person(person)
    session = open_session()
    try:
        agent = _agent(session, ctx, agent_name)
        memories = person_memory.memories_of(session, ctx.workspace_id, agent.name, person)
        listed = [{"id": m.id, "content": m.content, "via": m.via, "session_id": m.session_id,
                   "created_at": _when(m.created_at), "updated_at": _when(m.updated_at),
                   "expires_at": _when(m.expires_at)} for m in memories]
    finally:
        session.close()
    return {"person": person, "memories": listed}


@router.delete("/{agent_name}/memories")
def delete_all(agent_name: str, request: Request,
               ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Deletes every memory the agent has in the workspace."""
    session = open_session()
    try:
        agent = _agent(session, ctx, agent_name)
        deleted = person_memory.delete_memories(session, ctx.workspace_id, agent.name)
        session.commit()
    finally:
        session.close()
    _audit(ctx, agent, request, {"scope": "agent", "deleted": deleted})
    return {"success": True, "deleted": deleted}


@router.delete("/{agent_name}/memories/{person}")
def delete_person(agent_name: str, person: str, request: Request,
                  ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Deletes the person's memories of the agent."""
    person = _person(person)
    session = open_session()
    try:
        agent = _agent(session, ctx, agent_name)
        deleted = person_memory.delete_memories(session, ctx.workspace_id, agent.name, person)
        session.commit()
    finally:
        session.close()
    if not deleted:
        raise HTTPException(status_code=404, detail="Person not found")
    _audit(ctx, agent, request, {"scope": "person", "person": person, "deleted": deleted})
    return {"success": True, "deleted": deleted}


@router.delete("/{agent_name}/memories/{person}/{memory_id}")
def delete_memory(agent_name: str, person: str, memory_id: int, request: Request,
                  ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Deletes one of the person's memories of the agent."""
    person = _person(person)
    session = open_session()
    try:
        agent = _agent(session, ctx, agent_name)
        deleted = person_memory.delete_memories(session, ctx.workspace_id, agent.name, person, memory_id)
        session.commit()
    finally:
        session.close()
    if not deleted:
        raise HTTPException(status_code=404, detail="Memory not found")
    _audit(ctx, agent, request, {"scope": "memory", "person": person, "memory_id": memory_id})
    return {"success": True, "deleted": deleted}


# The person's own memories: /api/client/memories and /widget/api/memories


def own_memories(workspace_id: int, person: str, agent_name: Optional[str] = None) -> list:
    """A person's memories in the workspace, of every agent or of one, as the person's
    own routes answer them. Blocking."""
    session = open_session()
    try:
        memories = person_memory.memories_of_person(session, workspace_id, person, agent_name)
        return [{"id": m.id, "agent": m.agent_name, "kind": m.kind, "content": m.content,
                 "created_at": _when(m.created_at), "updated_at": _when(m.updated_at),
                 "expires_at": _when(m.expires_at)} for m in memories]
    finally:
        session.close()


def forget_own(actor: str, workspace_id: int, person: str, request: Request,
               agent_name: Optional[str] = None, memory_id: Optional[int] = None) -> int:
    """Deletes a person's memories in the workspace, of every agent, of one, or one
    memory, at their own request, with an audit entry for each agent. Returns how many.
    Blocking."""
    session = open_session()
    try:
        counts = person_memory.delete_of_person(session, workspace_id, person, agent_name, memory_id)
        session.commit()
    finally:
        session.close()
    for name, deleted in counts.items():
        details: Dict[str, Any] = {"scope": "own", "person": person, "deleted": deleted}
        if memory_id is not None:
            details["memory_id"] = memory_id
        audit_service.log(actor, audit_service.ACTION_PERSON_MEMORY_DELETE, audit_service.RESOURCE_AGENT,
                          resource_id=name, details=details, request=request, workspace_id=workspace_id)
    return sum(counts.values())


# The user profile as facts (#587, 0.3): what the Users page, which is a platform
# administrator's (dashboard_authz.PLATFORM_ONLY_PATHS), lists and deletes of a user, in
# every workspace. documents/design/profile-facts.md.

profile_router = APIRouter(prefix="/dashboard/api/users", tags=["Dashboard - Memory"])


def _person_of_user(user_id: str) -> str:
    person = person_memory.person_of_user(user_id)
    if not person_memory.is_person(person):
        raise HTTPException(status_code=404, detail="User not found")
    return person


def _profile_facts(session: Session, person: str) -> Any:
    from shared.utils.models import PersonMemory
    return session.query(PersonMemory).filter(PersonMemory.person == person,
                                              PersonMemory.kind == person_memory.KIND_PROFILE)


@profile_router.get("/{user_id}/profile-facts")
def list_profile_facts(user_id: str, ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The user's profile facts of every root agent in every workspace, the most recently
    saved first, expired ones too, with the agent's and the workspace's name."""
    from shared.utils.models import PersonMemory, Workspace
    person = _person_of_user(user_id)
    session = open_session()
    try:
        facts = _profile_facts(session, person).order_by(PersonMemory.updated_at.desc(),
                                                         PersonMemory.id.desc()).all()
        names = dict(session.query(Workspace.id, Workspace.name).filter(
            Workspace.id.in_({f.workspace_id for f in facts})).all()) if facts else {}
        listed = [{"id": f.id, "content": f.content, "via": f.via, "agent": f.agent_name,
                   "workspace_id": f.workspace_id,
                   "workspace": names.get(f.workspace_id), "created_at": _when(f.created_at),
                   "updated_at": _when(f.updated_at), "expires_at": _when(f.expires_at)} for f in facts]
    finally:
        session.close()
    return {"facts": listed, "retention_days": person_memory.PROFILE_RETENTION_DAYS}


@profile_router.delete("/{user_id}/profile-facts/{fact_id}")
def delete_profile_fact(user_id: str, fact_id: int, request: Request,
                        ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Deletes one of the user's profile facts."""
    from shared.utils.models import PersonMemory
    person = _person_of_user(user_id)
    session = open_session()
    try:
        fact = _profile_facts(session, person).filter(PersonMemory.id == fact_id).first()
        if fact is None:
            raise HTTPException(status_code=404, detail="Fact not found")
        workspace_id, agent_name = fact.workspace_id, fact.agent_name
        session.delete(fact)
        session.commit()
    finally:
        session.close()
    audit_service.log(ctx.user_id, audit_service.ACTION_PERSON_MEMORY_DELETE, audit_service.RESOURCE_AGENT,
                      resource_id=agent_name, request=request, workspace_id=workspace_id,
                      details={"scope": "profile", "person": person, "memory_id": fact_id})
    return {"success": True, "deleted": 1}
