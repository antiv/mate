"""
What a chat shows of its requests that the inbox decides (approver inbox or either), so
the decision and the agent's reply appear without a reload.

The chat asks every few seconds while such a card waits (documents/design/approvals-inbox.md,
open question 2: polling, not an event stream). chat_view() answers from the request rows,
one indexed query on (session_id, confirmation_call_id). Once the decided runs have
resumed, it reads the session from the agent server once and gives the events after the
answer, which the chat draws as it draws a streamed reply.

Routes: GET /dashboard/api/approvals/chat (the Work Room, the caller's own sessions) and
GET /widget/api/approvals (the widget, its key's agent and visitor).
"""

import asyncio
import logging
from typing import Any, Dict, Iterable, List, Optional, Set
from urllib.parse import quote

import httpx

from . import approval_service

logger = logging.getLogger(__name__)

# Cards one poll may ask about
MAX_CALLS = 20


def parse_calls(value: Optional[str]) -> List[str]:
    """The confirmation call ids of a poll: comma-separated, at most MAX_CALLS."""
    calls = [c.strip() for c in (value or "").split(",") if c.strip()]
    return list(dict.fromkeys(calls))[:MAX_CALLS]


def requests_of(app_name: str, user_id: str, session_id: str, calls: List[str]) -> List[Dict[str, Any]]:
    """The requests of these confirmation calls in the session, as the chat sees them:
    {"id": the call id, "status", "resuming", "failed"}. A call of another user, agent or
    session is not among them."""
    from .models import ApprovalRequest
    if not calls:
        return []
    session = approval_service._session()
    if session is None:
        return []
    try:
        rows = session.query(ApprovalRequest.confirmation_call_id, ApprovalRequest.status,
                             ApprovalRequest.resume_status).filter(
            ApprovalRequest.session_id == session_id,
            ApprovalRequest.confirmation_call_id.in_(calls),
            ApprovalRequest.user_id == user_id,
            ApprovalRequest.app_name == app_name).all()
    finally:
        session.close()
    return [{"id": call_id, "status": status,
             "resuming": resume_status == approval_service.RESUMING,
             "failed": resume_status == approval_service.RESUME_ERROR}
            for call_id, status, resume_status in rows]


def _answers(event: Dict[str, Any]) -> Iterable[str]:
    """The confirmation calls an event answers."""
    for part in ((event.get("content") or {}).get("parts") or []):
        response = part.get("functionResponse") or part.get("function_response") or {}
        if response.get("name") == approval_service.CONFIRMATION_CALL_NAME and response.get("id"):
            yield response["id"]


def events_after(events: List[Dict[str, Any]], calls: Set[str]) -> List[Dict[str, Any]]:
    """The events after the first answer to one of the calls, without the user's own:
    what the agent did and said once it was decided. [] when none was answered."""
    for index, event in enumerate(events):
        if calls & set(_answers(event)):
            return [e for e in events[index + 1:] if e.get("author") != "user"]
    return []


async def _session_events(app_name: str, user_id: str, session_id: str) -> List[Dict[str, Any]]:
    from .utils import get_adk_config
    config = get_adk_config()
    # Each part escaped whole, so '..' in one can't name another agent's session
    url = (f"http://{config['adk_host']}:{config['adk_port']}/apps/{quote(app_name, safe='')}"
           f"/users/{quote(user_id, safe='')}/sessions/{quote(session_id, safe='')}")
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(url)
    response.raise_for_status()
    return response.json().get("events") or []


async def chat_view(app_name: str, user_id: str, session_id: str, calls: List[str]) -> Dict[str, Any]:
    """{"requests": requests_of(), "events": ...}. events is null while a call waits or a
    run is still resuming; once the decided calls have resumed, it is the session's events
    after their answer, read once from the agent server."""
    requests = await asyncio.to_thread(requests_of, app_name, user_id, session_id, calls)
    finished = {r["id"] for r in requests if r["status"] != approval_service.PENDING and not r["resuming"]}
    if not finished or any(r["resuming"] for r in requests):
        return {"requests": requests, "events": None}
    try:
        events = events_after(await _session_events(app_name, user_id, session_id), finished)
    except (httpx.HTTPError, ValueError) as e:
        logger.warning("Reading session %s for its approvals failed: %s", session_id, e)
        return {"requests": requests, "events": None}
    return {"requests": requests, "events": events}
