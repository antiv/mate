"""
The operator inbox (#587, step 2): the conversations agents handed to a person of the
team (documents/design/operator-handoff.md, shared/utils/handoff.py).

An owner or admin of the workspace sees every hand-over of the workspace; a member sees
those of the agents whose settings name one of their agent roles as operators
(tool_config.handoff.operators), not of their own conversations
(handoff.operator_filters). Another workspace's hand-over, or one the filters hide, is a
404. DashboardAuthzMiddleware lets members through to these routes; the filters keep
them to their own.

Take claims a waiting conversation (the first operator wins), Answer writes the
operator's text into the session through the agent server, and Hand back gives the
conversation back to the agent. Each is audited, by the operator; an answer without its
text. An answer passes the agent's output guardrails first.
"""

import asyncio
import json
import logging
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from server.request_body import raw_body
from server.request_context import RequestContext, get_api_request_context
from shared.utils import handoff

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/dashboard/api/handoffs", tags=["Dashboard - Handoffs"])


def _filters(ctx: RequestContext) -> Tuple[Optional[Tuple], bool]:
    """The caller's filters (None when they operate nothing) and whether they are an
    admin of the workspace. Blocking."""
    from server.member_routes import open_session
    is_admin = ctx.is_admin
    session = open_session()
    try:
        return handoff.operator_filters(session, ctx.workspace_id, ctx.user_id, is_admin), is_admin
    finally:
        session.close()


def _require(ctx: RequestContext) -> Tuple[Tuple, bool]:
    filters, is_admin = _filters(ctx)
    if filters is None:
        raise HTTPException(status_code=404, detail="Hand-over not found")
    return filters, is_admin


def _outcome(status: int, outcome: Any) -> Dict[str, Any]:
    if status != 200:
        raise HTTPException(status_code=status, detail=outcome)
    return outcome


def _agent_server_url(path: str) -> str:
    from shared.utils.utils import get_adk_config
    config = get_adk_config()
    return f"http://{config['adk_host']}:{config['adk_port']}/{path}"


def _session_path(found: Dict[str, Any]) -> str:
    # Each part escaped whole, so '..' in one can't name another session
    return "/".join(quote(found[k], safe="") for k in ("app_name", "user_id", "session_id"))


@router.get("")
def list_handoffs(ctx: RequestContext = Depends(get_api_request_context),
                  open: bool = True, agent_name: Optional[str] = None,
                  project_id: Optional[int] = None, limit: int = 100, offset: int = 0) -> Dict[str, Any]:
    """The hand-overs the caller operates: open=true the waiting and taken ones, oldest
    first; open=false all of them, newest first. can_operate says whether there are any."""
    filters, _ = _filters(ctx)
    if filters is None:
        return {"handoffs": [], "total": 0, "can_operate": False}
    rows, total = handoff.listed(filters, open_only=open, agent_name=agent_name,
                                 project_id=project_id, limit=limit, offset=offset)
    return {"handoffs": rows, "total": total, "can_operate": True}


@router.get("/{handoff_id}")
async def get_handoff(handoff_id: int,
                      ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """One hand-over and the conversation's events, read from the agent server
    (events is null when it can't be read)."""
    filters, _ = await asyncio.to_thread(_require, ctx)
    found = await asyncio.to_thread(handoff.one, handoff_id, filters)
    if found is None:
        raise HTTPException(status_code=404, detail="Hand-over not found")
    events = None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            app, user, session_id = _session_path(found).split("/")
            response = await client.get(_agent_server_url(f"apps/{app}/users/{user}/sessions/{session_id}"))
        response.raise_for_status()
        events = response.json().get("events") or []
    except (httpx.HTTPError, ValueError) as e:
        logger.warning("Session of hand-over %s not read: %s", handoff_id, e)
    return {"handoff": found, "events": events}


@router.post("/{handoff_id}/take")
def take_handoff(handoff_id: int, ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Take a waiting conversation. 409 when another operator took it first, or it ended."""
    filters, _ = _require(ctx)
    return {"handoff": _outcome(*handoff.take(handoff_id, ctx.user_id, filters))}


@router.post("/take-over")
async def take_over_conversation(ctx: RequestContext = Depends(get_api_request_context),
                                 request_raw: bytes = Depends(raw_body)) -> Dict[str, Any]:
    """Take a conversation over by hand, one the agent still holds or one already handed
    over: the Take over button of Session Tracking. Body: {"app_name", "user_id",
    "session_id"}. The agent stops answering it until the operator hands it back. For an
    owner or admin of the workspace (DashboardAuthzMiddleware: not on a member's
    allowlist). 404 for a conversation of another workspace or none, 400 for their own,
    409 when another operator holds it."""
    try:
        body = json.loads(request_raw or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        body = None
    values = [body.get(k) if isinstance(body, dict) else None
              for k in ("app_name", "user_id", "session_id")]
    if not all(isinstance(v, str) and v for v in values):
        raise HTTPException(status_code=400, detail="Name the conversation: app_name, user_id and session_id")
    app_name, user_id, session_id = values
    if not await asyncio.to_thread(handoff.agent_in_workspace, app_name, ctx.workspace_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    # Only a conversation that exists: the agent server holds it
    app, user, session = _session_path(
        {"app_name": app_name, "user_id": user_id, "session_id": session_id}).split("/")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(_agent_server_url(f"apps/{app}/users/{user}/sessions/{session}"))
    except httpx.HTTPError as e:
        logger.warning("Session %s not read for a take-over: %s", session_id, e)
        raise HTTPException(status_code=502, detail="The conversation could not be read")
    if response.status_code != 200:
        raise HTTPException(status_code=404, detail="Conversation not found")
    outcome = await asyncio.to_thread(
        lambda: handoff.take_over(app_name=app_name, user_id=user_id, session_id=session_id,
                                  operator=ctx.user_id, workspace_id=ctx.workspace_id))
    return {"handoff": _outcome(*outcome)}

@router.post("/{handoff_id}/answer")
async def answer_handoff(handoff_id: int, ctx: RequestContext = Depends(get_api_request_context),
                         request_raw: bytes = Depends(raw_body)) -> Dict[str, Any]:
    """Answer the person in a conversation the caller took. Body: {"text": ...}, at most
    MAX_ANSWER characters. The answer is written to the session as an operator event,
    under the team's name (or the operator's, when the agent shows it), after the agent's
    output guardrails: 422 when one blocks it; the event holds the text as sent, redacted
    when one redacts it."""
    filters, _ = await asyncio.to_thread(_require, ctx)
    found = _outcome(*await asyncio.to_thread(handoff.answerable, handoff_id, ctx.user_id, filters))
    try:
        body = json.loads(request_raw or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        body = None
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=400, detail="Write an answer")
    if len(text) > handoff.MAX_ANSWER:
        raise HTTPException(status_code=400, detail=f"An answer is at most {handoff.MAX_ANSWER} characters")
    # The agent's output guardrails, as on its own answers: a blocked answer is not sent
    sent, blocked, caught = await asyncio.to_thread(handoff.check_answer, found, text.strip())
    if sent is None:
        await asyncio.to_thread(handoff.refused, found, ctx.user_id, caught)
        raise HTTPException(status_code=422, detail="The answer was not sent: " + "; ".join(blocked))
    label = await asyncio.to_thread(handoff.label_of, found, ctx.user_id)
    event = handoff.operator_event(sent, label)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(handoff.event_url(found), json={"event": event})
        response.raise_for_status()
    except httpx.HTTPError as e:
        logger.error("Answer to hand-over %s not written: %s", handoff_id, e)
        raise HTTPException(status_code=502, detail="The answer could not be added to the conversation")
    await asyncio.to_thread(handoff.answered, found, ctx.user_id, caught)
    # A chat platform's conversation, such as a Slack thread, gets it at once; the
    # widget asks for it
    from shared.utils.channels import post_event
    posted, detail = await asyncio.to_thread(post_event, found, event)
    if not posted and detail:
        logger.warning("Answer to hand-over %s not posted to its channel: %s", handoff_id, detail)
        await asyncio.to_thread(handoff.note_undelivered, handoff_id, event["id"], detail)
        # The operator is told, such as for WhatsApp's 24-hour window
        return {"handoff": found, "event": event, "not_delivered": detail}
    return {"handoff": found, "event": event}


@router.post("/{handoff_id}/hand-back")
def hand_back_handoff(handoff_id: int, ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Give the conversation back to the agent. A member hands back one waiting or one
    they took; an admin any open one."""
    filters, is_admin = _require(ctx)
    found = _outcome(*handoff.hand_back(handoff_id, ctx.user_id, filters, is_admin=is_admin))
    # The person is told the agent answers again
    handoff.tell(found, handoff.notice_event(found["app_name"], handoff.NOTICE_BACK, handoff.KIND_BACK))
    return {"handoff": found}
