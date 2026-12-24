"""
Deleting a conversation, whole (#649, part 3): documents/design/conversation-retention.md.

A conversation's text is in more places than its session: the artifacts kept under it,
its traces, and texts beside it (a hand-over's summary, an approval's arguments, what a
guardrail matched, a rating's comment, a judge's reasoning). Usage, cost, ratings, scores
and who decided what stay: a row is kept and its texts are cleared.

Both runtimes' DELETE of a session comes here before the session itself goes, so what
fails leaves a conversation that can be deleted again, and every step may run twice:

- ADK: the session service's delete_session (adk_main.py);
- LangGraph: the DELETE route (langgraph/api.py), after the checkpoint.

The dashboard asks the agent server (ask_agent_server), which holds the artifact service
and the open checkpointer.
"""

import asyncio
import logging
from typing import Any, List, Optional, Tuple
from urllib.parse import quote

from sqlalchemy import text, update
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


async def delete_beside_session(artifact_service: Any, app_name: str, user_id: str, session_id: str,
                                *, shared_id: bool = False) -> None:
    """Deletes what a conversation keeps outside its session. Raises when it can't."""
    from .artifacts.delete import delete_session_artifacts
    await asyncio.to_thread(delete_session_artifacts, artifact_service, app_name, user_id, session_id)
    await asyncio.to_thread(clear_records, app_name, user_id, session_id, shared_id=shared_id)


def clear_records(app_name: str, user_id: str, session_id: str, *, shared_id: bool = False) -> None:
    """The database's half: deletes the conversation's traces and clears its texts from
    the rows that stay. Its waiting approvals and its open hand-over are cancelled.

    The rows are found by the session id alone: they keep the name an agent had before a
    rename or a move, and not all of them name the user. shared_id: another conversation,
    of another agent or user, has the same id, which ADK allows. Then only the rows that
    name this agent and user are cleared, and the rest stay until the last of the
    conversations is deleted."""
    from .approval_service import cancel_in_session
    from .database_client import get_database_client
    from .models import ApprovalRequest, GuardrailLog, Handoff, OnlineEvalScore, ResponseFeedback
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        raise RuntimeError("The database is not available")

    def rows_of(model: Any) -> List[Any]:
        rows = [model.session_id == session_id]
        if shared_id:
            agent = model.app_name if hasattr(model, "app_name") else model.agent_name
            rows += [agent == app_name, model.user_id == user_id]
        return rows

    def clear(model: Any, *columns: str) -> None:
        session.execute(update(model).where(*rows_of(model)).values({c: None for c in columns})
                        .execution_options(synchronize_session=False))

    try:
        # Its audit entries hold a digest of the arguments, so before those are cleared
        cancel_in_session(session, rows_of(ApprovalRequest))
        cancelled = _cancel_handoffs(session, rows_of(Handoff))
        session.commit()
        clear(Handoff, "note", "summary")
        clear(ApprovalRequest, "tool_args", "hint", "note", "resume_result")
        clear(GuardrailLog, "matched_content", "details")
        clear(OnlineEvalScore, "details")
        if not shared_id:
            # Neither names the user
            clear(ResponseFeedback, "comment", "question", "answer")
            _delete_traces(session, session_id)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    from .audit_service import ACTION_HANDOFF_CLOSE
    from .handoff import _audit
    for handoff_id, agent_name, workspace_id in cancelled:
        _audit(ACTION_HANDOFF_CLOSE, agent_name, workspace_id,
               {"handoff_id": handoff_id, "reason": "conversation deleted"})


def _cancel_handoffs(session: Session, rows: List[Any]) -> List[Tuple[int, str, Optional[int]]]:
    """Cancels the open hand-overs among these rows, and names them."""
    from .handoff import CANCELLED, OPEN, _now
    from .models import Handoff
    cancelled = []
    for row in session.query(Handoff).filter(*rows, Handoff.status.in_(OPEN)).all():
        row.status, row.open_session, row.closed_at = CANCELLED, None, _now()
        cancelled.append((row.id, row.agent_name, row.workspace_id))
    return cancelled


def _delete_traces(session: Session, session_id: str) -> None:
    """Deletes, whole, the traces with a span of the conversation: with tracing on, ADK
    writes the model's requests and answers into them."""
    traces = session.execute(text("SELECT DISTINCT trace_id FROM trace_spans WHERE session_id = :sid"),
                             {"sid": session_id}).scalars().all()
    for trace_id in traces:
        session.execute(text("DELETE FROM trace_spans WHERE trace_id = :tid"), {"tid": trace_id})


def ask_agent_server(app_name: str, user_id: str, session_id: str) -> bool:
    """Has the agent server delete a conversation. False when its runtime doesn't have it;
    raises when it can't be reached or fails. Blocking."""
    import httpx
    from .utils import get_adk_config
    config = get_adk_config()
    # Each part escaped whole, so '..' in one can't name another session
    app, user, sid = (quote(part, safe="") for part in (app_name, user_id, session_id))
    with httpx.Client(timeout=120.0) as client:
        response = client.delete(
            f"http://{config['adk_host']}:{config['adk_port']}/apps/{app}/users/{user}/sessions/{sid}")
    if response.status_code == 404:
        return False
    response.raise_for_status()
    return True
