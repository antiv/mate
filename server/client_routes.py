"""
What a client such as MATE Workroom, the desktop app, asks a server first (#498, 9.3).
The routes it uses after that are its contract: docs/dev/client-contract.md.

    GET /api/client/info   the server's version and what it supports; no sign-in
    GET /api/client/me              who the caller is, and in which workspace
    GET /api/client/notifications   what to tell the person (server/client_notifications.py)
    GET /api/client/notifications/stream   the same, as server-sent events (#587, 4)
    GET, DELETE /api/client/memories   what the agents remember about the person (#555, 1.4)
    GET, DELETE /api/client/connections   the accounts the person connected (#672, 1.4)
    GET /api/client/context   what an agent's model calls hold before the conversation
    GET /api/client/skills    an agent's skills, for a client's /skill (#587, 3.2)
"""

from typing import Any, AsyncGenerator, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from server.request_context import RequestContext, get_api_request_context
from shared.version import VERSION

router = APIRouter(prefix="/api/client", tags=["Client"])

# Raised when a route of docs/dev/client-contract.md changes in a way a client of the
# previous one would break on. Adding a route or a field doesn't raise it.
CONTRACT = 1

# What a client can't assume of every server of this contract. A server older than a
# feature doesn't list it.
# client_tool_rules: the agent's require_confirmation applies to client tools (#555, 3.2), and
# a card says why it asks (toolConfirmation.payload.mateAsk)
# session_context: GET /api/client/context
# operator_inbox: the hand-over routes of /dashboard/api/handoffs, handoffs in the
# notifications, and GET /api/client/notifications/stream (#587, 4)
# local_knowledge: a person's own folder as a knowledge source, /api/client/knowledge
# (server/client_knowledge_routes.py, #587, 3.1)
# skills: GET /api/client/skills (#587, 3.2)
# connections: "unattended" on /run_sse, the mate_connect answer and /api/client/connections (#672, 1)
FEATURES = ("app_sign_in", "client_tool_rules", "client_tools", "connections", "local_knowledge",
            "memories", "notifications", "operator_inbox", "session_context", "skills")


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


@router.get("/notifications")
def client_notifications(request: Request, since: Optional[str] = None,
                         ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The approvals waiting on the caller, the decisions on their own runs and their
    sessions that changed after since (ISO 8601), in the request's workspace. Pass the
    answer's next_since as the next since."""
    from server.client_notifications import notifications, parse_since
    try:
        after = parse_since(since)
    except ValueError:
        raise HTTPException(status_code=400, detail="since must be an ISO 8601 time")
    return notifications(getattr(request.app.state, "dashboard_server", None), ctx, after)


@router.get("/notifications/stream")
def client_notifications_stream(request: Request, since: Optional[str] = None,
                                ctx: RequestContext = Depends(get_api_request_context)) -> StreamingResponse:
    """The notifications as server-sent events: the answer at once, then each time there
    is something new, until the stream ends after a few minutes with its next_since.
    429 while the caller holds MAX_STREAMS open."""
    from server.client_notifications import MAX_STREAMS, claim_stream, parse_since, release_stream, stream
    try:
        after = parse_since(since)
    except ValueError:
        raise HTTPException(status_code=400, detail="since must be an ISO 8601 time")
    key = claim_stream(ctx.user_id)
    if key is None:
        raise HTTPException(status_code=429, detail=f"At most {MAX_STREAMS} notification streams at a time; "
                                                    "close one, or poll /api/client/notifications")

    async def events() -> AsyncGenerator[str, None]:
        try:
            async for event in stream(request, getattr(request.app.state, "dashboard_server", None), ctx, after):
                yield event
        finally:
            release_stream(ctx.user_id, key)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _own_person(request: Request, ctx: RequestContext) -> str:
    """The caller's tag, as their own runs get it: the person X-MATE-End-User names,
    keyed with the caller, else the caller. Blocking."""
    from server.openai_translate import END_USER_HEADER
    from shared.utils.end_users import tag
    person = tag(request.headers.get(END_USER_HEADER), ctx.user_id, ctx.user_id, None)
    if not person:
        raise HTTPException(status_code=503, detail="The end-user key is not available")
    return person


def _workspace_agent(ctx: RequestContext, agent: Optional[str]) -> Optional[str]:
    """The agent named, which must be of the request's workspace. Blocking."""
    if agent is None:
        return None
    from server.member_routes import open_session
    from shared.utils.models import AgentConfig, Project
    session = open_session()
    try:
        found = session.query(AgentConfig.name).join(Project, Project.id == AgentConfig.project_id).filter(
            AgentConfig.name == agent, Project.workspace_id == ctx.workspace_id).first()
    finally:
        session.close()
    if found is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return found[0]


@router.get("/memories")
def client_memories(request: Request, agent: Optional[str] = Query(None, max_length=255),
                    ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """What the agents of the request's workspace remember about the caller, or about
    the person X-MATE-End-User names, the most recently updated first. With agent, that
    agent's only."""
    from server.memory_routes import own_memories
    agent_name = _workspace_agent(ctx, agent)
    return {"memories": own_memories(ctx.workspace_id, _own_person(request, ctx), agent_name)}


@router.delete("/memories")
def client_forget(request: Request, agent: Optional[str] = Query(None, max_length=255),
                  ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Deletes what the agents of the request's workspace remember about the caller, or
    about the person X-MATE-End-User names. With agent, that agent's only."""
    from server.memory_routes import forget_own
    agent_name = _workspace_agent(ctx, agent)
    deleted = forget_own(ctx.user_id, ctx.workspace_id, _own_person(request, ctx), request, agent_name)
    return {"deleted": deleted}


@router.delete("/memories/{memory_id}")
def client_forget_one(memory_id: int, request: Request,
                      ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Deletes one memory about the caller, or about the person X-MATE-End-User names.
    Another person's is a 404."""
    from server.memory_routes import forget_own
    if not forget_own(ctx.user_id, ctx.workspace_id, _own_person(request, ctx), request, memory_id=memory_id):
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"deleted": 1}


@router.get("/connections")
def client_connections(agent: Optional[str] = Query(None, max_length=255),
                       ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The accounts the caller connected, in every workspace, the newest first. With agent,
    those connected to that agent, which must be of the request's workspace. No token is
    ever in it."""
    from shared.utils.connected_accounts import connections_of
    return {"connections": connections_of(ctx.user_id, _workspace_agent(ctx, agent))}


@router.delete("/connections/{connection_id}")
def client_disconnect(connection_id: int,
                      ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Ends one of the caller's connections; 404 for an id that is not theirs. `revoked` says
    whether the service confirmed that its token no longer works."""
    from server.connection_routes import disconnect_account
    return disconnect_account(connection_id, ctx)


@router.get("/context")
def client_context(request: Request, agent: str = Query(..., max_length=255),
                   ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """What one of the root agents the caller may chat with holds in each model call
    before the conversation, estimated in tokens, and how the server keeps its context:
    its model and window, compaction and caching (server/client_context.py). Memories
    are the caller's, or those of the person X-MATE-End-User names."""
    from server.client_context import AgentNotFound, context
    dashboard = getattr(request.app.state, "dashboard_server", None)
    if dashboard is None:
        raise HTTPException(status_code=503, detail="The dashboard is not available")
    try:
        person = _own_person(request, ctx)
    except HTTPException:
        person = ""
    try:
        return context(dashboard, ctx, agent, person)
    except AgentNotFound:
        raise HTTPException(status_code=404, detail="Agent not found")


@router.get("/skills")
def client_skills(request: Request, agent: str = Query(..., max_length=255),
                  ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The skills of one of the root agents the caller may chat with, in the order its
    tool_config.skills names them, each with its name and description. A name the
    workspace has no skill of is left out, as the agent's runs leave it out."""
    from shared.utils.models import Skill
    from shared.utils.tools.skill_tools import skill_names
    dashboard = getattr(request.app.state, "dashboard_server", None)
    if dashboard is None:
        raise HTTPException(status_code=503, detail="The dashboard is not available")
    configs = dashboard._get_all_agent_configs(workspace_id=ctx.workspace_id)
    config = next((c for c in dashboard._chat_agents(ctx, configs) if c["name"] == agent), None)
    if config is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    names = skill_names(config.get("tool_config"))
    if not names:
        return {"agent": agent, "skills": []}
    from server.member_routes import open_session
    session = open_session()
    try:
        rows = {name: description for name, description in session.query(Skill.name, Skill.description).filter(
            Skill.workspace_id == ctx.workspace_id, Skill.name.in_(names))}
    finally:
        session.close()
    return {"agent": agent, "skills": [{"name": n, "description": rows[n]} for n in names if n in rows]}
