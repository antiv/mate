"""
What a client such as MATE Workroom, the desktop app, polls for (#498, 9.4):
GET /api/client/notifications.

In the request's workspace, for the signed-in person:

- approvals: the requests waiting now for them to decide, as the inbox lists them;
- decisions: the requests of their own runs decided after `since`;
- sessions: their sessions with the agents they may chat with that changed after
  `since`, such as a run that went on after an approval or finished while the app was
  in the background.

It is read from the database on each call, so it works with any number of server
processes. The answer's next_since goes into the next call; it starts a few seconds
back, so an item may come twice and a client keys on its id.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from server.request_context import RequestContext

# How far next_since starts before the answer, for a row written while it was read
OVERLAP_SECONDS = 5
LIMIT = 50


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
    finally:
        session.close()
    sessions = _changed_sessions(dashboard, ctx, since) if since and dashboard is not None else []
    return {"next_since": (now - timedelta(seconds=OVERLAP_SECONDS)).isoformat(),
            "approvals": approvals, "decisions": decisions, "sessions": sessions}
