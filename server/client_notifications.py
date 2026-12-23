"""
What a client such as MATE Workroom, the desktop app, polls for (#498, 9.4):
GET /api/client/notifications.

In the request's workspace, for the signed-in person:

- approvals: the requests waiting now for them to decide, as the inbox lists them;
- decisions: the requests of their own runs decided after `since`;
- sessions: their sessions with the agents they may chat with that changed after
  `since`, such as a run that went on after an approval or finished while the app was
  in the background;
- handoffs: for an operator, the conversations handed over to the team that wait, and
  those they took (#587, 4).

It is read from the database on each call, so it works with any number of server
processes. The answer's next_since goes into the next call; it starts a few seconds
back, so an item may come twice and a client keys on its id.

stream() gives the same answers as server-sent events, so the app hears of them without
waiting for its next poll (GET /api/client/notifications/stream). A person holds at
most MAX_STREAMS of them open at a time in one server process (claim_stream): each
reads the database every CHECK_SECONDS.
"""

import asyncio
import itertools
import json
import threading
import time

from datetime import datetime, timedelta, timezone
from typing import Any, AsyncGenerator, Dict, List, Optional

from server.request_context import RequestContext

# How far next_since starts before the answer, for a row written while it was read
OVERLAP_SECONDS = 5
LIMIT = 50
# The stream reads the database this often, says it is alive this often when nothing
# changed, and ends after STREAM_SECONDS, so the app connects again with a token that
# is still good
CHECK_SECONDS = 3.0
KEEPALIVE_SECONDS = 15.0
STREAM_SECONDS = 600.0
# Streams one person may hold open at a time, such as the app on a computer and a phone
MAX_STREAMS = 3

# The open streams of each person: their keys and when each started (time.monotonic)
_streams: Dict[str, Dict[int, float]] = {}
_streams_lock = threading.Lock()
_stream_keys = itertools.count()


def claim_stream(user_id: str) -> Optional[int]:
    """A key for one more stream of the person, None when they hold MAX_STREAMS. A
    stream that never started, and so never gave its key back, stops counting once it
    would have ended."""
    now = time.monotonic()
    with _streams_lock:
        held = {k: t for k, t in _streams.get(user_id, {}).items() if now - t < STREAM_SECONDS + 60}
        if len(held) >= MAX_STREAMS:
            _streams[user_id] = held
            return None
        key = next(_stream_keys)
        held[key] = now
        _streams[user_id] = held
        return key


def release_stream(user_id: str, key: int) -> None:
    with _streams_lock:
        held = _streams.get(user_id, {})
        held.pop(key, None)
        if not held:
            _streams.pop(user_id, None)


def parse_since(raw: Optional[str]) -> Optional[datetime]:
    """since as naive UTC, as the database keeps times; ValueError for one that isn't
    an ISO 8601 time. A time without a zone is UTC."""
    if raw is None or raw == "":
        return None
    value = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _waiting(session: Any, ctx: RequestContext) -> List[Dict[str, Any]]:
    from shared.utils.approval_service import PENDING, decider_filters, decides_by_role, inbox_clause
    from shared.utils.models import ApprovalRequest
    from shared.utils.workspaces import rows_of
    if ctx.is_admin:
        filters = rows_of(ApprovalRequest, ctx.workspace_id)
    elif decides_by_role(session, ctx.workspace_id, ctx.user_id):
        filters = decider_filters(session, ctx.workspace_id, ctx.user_id, False)
    else:
        filters = None
    if filters is None:
        return []
    rows = (session.query(ApprovalRequest).filter(*filters, ApprovalRequest.status == PENDING, inbox_clause())
            .order_by(ApprovalRequest.requested_at.desc(), ApprovalRequest.id.desc()).limit(LIMIT))
    return [{"id": r.id, "agent_name": r.agent_name, "tool_name": r.tool_name,
             "requested_at": _iso(r.requested_at), "expires_at": _iso(r.expires_at)} for r in rows]


def _decided(session: Any, ctx: RequestContext, since: datetime) -> List[Dict[str, Any]]:
    from shared.utils.approval_service import PENDING
    from shared.utils.models import ApprovalRequest
    from shared.utils.workspaces import rows_of
    rows = (session.query(ApprovalRequest)
            .filter(*rows_of(ApprovalRequest, ctx.workspace_id), ApprovalRequest.user_id == ctx.user_id,
                    ApprovalRequest.status != PENDING, ApprovalRequest.decided_at > since)
            .order_by(ApprovalRequest.decided_at.desc(), ApprovalRequest.id.desc()).limit(LIMIT))
    return [{"id": r.id, "agent_name": r.agent_name, "tool_name": r.tool_name, "session_id": r.session_id,
             "status": r.status, "decided_by": r.decided_by, "decided_at": _iso(r.decided_at),
             "resume_status": r.resume_status} for r in rows]


def _handed_over(session: Any, ctx: RequestContext) -> List[Dict[str, Any]]:
    from sqlalchemy import and_, or_
    from shared.utils import handoff
    from shared.utils.models import Handoff
    filters = handoff.operator_filters(session, ctx.workspace_id, ctx.user_id, ctx.is_admin)
    if filters is None:
        return []
    rows = (session.query(Handoff)
            .filter(*filters, or_(Handoff.status == handoff.WAITING,
                                  and_(Handoff.status == handoff.TAKEN, Handoff.operator == ctx.user_id)))
            .order_by(Handoff.started_at.desc(), Handoff.id.desc()).limit(LIMIT))
    return [{"id": r.id, "agent_name": r.agent_name, "status": r.status, "channel": r.channel,
             "new_messages": r.new_messages or 0, "started_at": _iso(r.started_at),
             "expires_at": _iso(r.expires_at), "taken_at": _iso(r.taken_at)} for r in rows]


def _changed_sessions(dashboard: Any, ctx: RequestContext, since: datetime) -> List[Dict[str, Any]]:
    configs = dashboard._get_all_agent_configs(workspace_id=ctx.workspace_id)
    agents = {c["name"] for c in dashboard._chat_agents(ctx, configs)}
    after = since.replace(tzinfo=timezone.utc).timestamp()
    return [{"id": s["id"], "agent": s["app_name"], "title": s["title"], "updated_at": s["updated_at"]}
            for s in dashboard._recent_sessions(ctx.user_id, agents, limit=LIMIT)
            if dashboard._sort_ts(s["updated_at"]) > after]


def notifications(dashboard: Any, ctx: RequestContext, since: Optional[datetime]) -> Dict[str, Any]:
    """The answer of GET /api/client/notifications. Blocking."""
    from shared.utils.database_client import get_database_client
    now = datetime.now(timezone.utc)
    session = get_database_client().get_session()
    try:
        approvals = _waiting(session, ctx)
        decisions = _decided(session, ctx, since) if since else []
        handoffs = _handed_over(session, ctx)
    finally:
        session.close()
    sessions = _changed_sessions(dashboard, ctx, since) if since and dashboard is not None else []
    return {"next_since": (now - timedelta(seconds=OVERLAP_SECONDS)).isoformat(),
            "approvals": approvals, "decisions": decisions, "sessions": sessions, "handoffs": handoffs}


def _waiting_now(answer: Dict[str, Any]) -> Any:
    """What the lists listed while they wait say: a change in it is news."""
    return (tuple(a["id"] for a in answer["approvals"]),
            tuple((h["id"], h["status"], h["new_messages"]) for h in answer["handoffs"]))


def _event(name: str, data: Dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


async def stream(request: Any, dashboard: Any, ctx: RequestContext,
                 since: Optional[datetime]) -> AsyncGenerator[str, None]:
    """Server-sent events of GET /api/client/notifications/stream: a notifications event
    with the poll's answer at once, then each time something waiting changed or a
    decision or a session came that wasn't sent yet; a comment line when nothing did for
    KEEPALIVE_SECONDS; an end event with next_since after STREAM_SECONDS."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    last_sent = started
    seen: Any = None
    sent = set()
    next_since = None
    while loop.time() - started < STREAM_SECONDS:
        if await request.is_disconnected():
            return
        answer = await asyncio.to_thread(notifications, dashboard, ctx, since)
        next_since = answer["next_since"]
        # The overlap of next_since brings an item again: send each once
        answer["decisions"] = [d for d in answer["decisions"] if ("decision", d["id"]) not in sent]
        answer["sessions"] = [s for s in answer["sessions"] if ("session", s["id"], s["updated_at"]) not in sent]
        sent.update(("decision", d["id"]) for d in answer["decisions"])
        sent.update(("session", s["id"], s["updated_at"]) for s in answer["sessions"])
        now_waiting = _waiting_now(answer)
        if seen is None or now_waiting != seen or answer["decisions"] or answer["sessions"]:
            yield _event("notifications", answer)
            last_sent = loop.time()
        elif loop.time() - last_sent >= KEEPALIVE_SECONDS:
            yield ": alive\n\n"
            last_sent = loop.time()
        seen = now_waiting
        since = parse_since(next_since)
        await asyncio.sleep(CHECK_SECONDS)
    yield _event("end", {"next_since": next_since})
