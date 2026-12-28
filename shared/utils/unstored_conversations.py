"""
Conversations the caller asked not to store: `store: false` on /v1 (#649, part 3;
documents/design/conversation-retention.md).

- Such a conversation has a session of its own, which its id says (PREFIX). By that id
  long-term memory, online evals and the inbox's summary leave it alone, and the guardrail
  log keeps no text of it.
- A conversation_deletions row is written before the run, so that a server that stops in
  between, or a deletion that fails, is caught by the pass. It holds no text.
- After the answer the conversation is deleted whole (conversation_delete.py), and once
  more by the pass a minute later: traces are written a moment after their run.
- An answer that calls the client's tools keeps it, at most TOOLS_WAIT, for the request
  that brings the results. One that waits for the approvals inbox or an operator is kept
  until that ends.
"""

import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, List, Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

from .models import ConversationDeletion

logger = logging.getLogger(__name__)

PREFIX = "openai_once_"

PASS_SECONDS = 60
# Conversations deleted by one pass
PER_PASS = 200
# Longer than a run may take: only a server that stopped leaves a row this long
RUN_LIMIT = timedelta(hours=1)
TOOLS_WAIT = timedelta(hours=24)
AGAIN = timedelta(minutes=1)
# How long the pass has for one deletion before the row is due again
CLAIM = timedelta(minutes=5)

# How a request left the conversation
ANSWERED = "answered"
CALLED_TOOLS = "called_tools"
# The client went away: the run may still be ending
ABANDONED = "abandoned"


def is_unstored(session_id: Any) -> bool:
    return isinstance(session_id, str) and session_id.startswith(PREFIX)


def keeps_no_text(session: Session, session_id: Any) -> bool:
    """is_unstored, and /v1 made the conversation: whoever starts a session elsewhere picks
    its id, and with this prefix would keep their own text out of the guardrail log."""
    return is_unstored(session_id) and session.query(ConversationDeletion.id).filter_by(
        session_id=session_id).first() is not None


def new_session_id(user_id: str) -> str:
    return f"{PREFIX}{user_id}_{secrets.token_hex(8)}"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _session() -> Session:
    from .database_client import get_database_client
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        raise RuntimeError("The database is not available")
    return session


def begin(app_name: str, user_id: str, session_id: str, conversation_key: str) -> None:
    """Before a run. Raises when it can't be written down: the caller must not run then."""
    session = _session()
    try:
        row = session.query(ConversationDeletion).filter_by(session_id=session_id).one_or_none()
        if row is None:
            row = ConversationDeletion(app_name=app_name, user_id=user_id, session_id=session_id,
                                       conversation_key=conversation_key, attempts=0)
            session.add(row)
        row.due_at = _now() + RUN_LIMIT
        session.commit()
    finally:
        session.close()


def waiting_for_tools(app_name: str, user_id: str, conversation_key: str) -> List[str]:
    """The sessions that may have made the tool calls whose results a request brings, the
    newest first. Conversations that open with the same words share a key."""
    session = _session()
    try:
        rows = session.query(ConversationDeletion.session_id).filter_by(
            app_name=app_name, user_id=user_id, conversation_key=conversation_key).order_by(
            ConversationDeletion.id.desc()).limit(5)
        return [session_id for (session_id,) in rows]
    finally:
        session.close()


def _put_off(session_id: str, wait: timedelta, failed: bool = False) -> None:
    session = _session()
    try:
        values = {"due_at": _now() + wait}
        if failed:
            values["attempts"] = ConversationDeletion.attempts + 1
        session.execute(update(ConversationDeletion).where(
            ConversationDeletion.session_id == session_id).values(values))
        session.commit()
    finally:
        session.close()


def _is_held(session_id: str) -> bool:
    from .conversation_retention import held
    session = _session()
    try:
        return session_id in held(session, datetime.now(timezone.utc))
    finally:
        session.close()


def end(app_name: str, user_id: str, session_id: str, how: str) -> None:
    """After a request: deletes the conversation, unless it has to wait. Never raises:
    what fails here is the pass's. Blocking."""
    from .conversation_delete import ask_agent_server
    try:
        if how == CALLED_TOOLS:
            _put_off(session_id, TOOLS_WAIT)
            return
        if how == ANSWERED and not _is_held(session_id):
            ask_agent_server(app_name, user_id, session_id)
        _put_off(session_id, AGAIN)
    except Exception as e:
        logger.warning("An unstored conversation of %s was not deleted yet: %s", app_name, type(e).__name__)
        try:
            _put_off(session_id, AGAIN, failed=True)
        except Exception as again:
            # The row is still due after RUN_LIMIT
            logger.warning("Its deletion could not be put off: %s", type(again).__name__)


# delete(runtime, app_name, user_id, session_id), as for conversation_retention
Delete = Callable[[str, str, str, str], bool]


def run_pass(delete: Delete, now: Optional[datetime] = None) -> int:
    """Deletes the conversations that are due, and what was written after the first
    deletion. Returns how many. Never raises: it runs on the scheduler."""
    now = now or _now()
    try:
        session = _session()
    except Exception as e:
        logger.warning("Unstored conversations: the pass failed: %s", type(e).__name__)
        return 0
    done = 0
    try:
        ids = [i for (i,) in session.query(ConversationDeletion.id).filter(
            ConversationDeletion.due_at <= now).order_by(ConversationDeletion.due_at).limit(PER_PASS)]
        for row_id in ids:
            # A request may have come back to it since
            claimed = session.execute(update(ConversationDeletion).where(
                ConversationDeletion.id == row_id, ConversationDeletion.due_at <= now)
                .values(due_at=now + CLAIM)).rowcount
            session.commit()
            if claimed == 1:
                done += _delete_one(session, row_id, delete, now)
    except Exception as e:
        logger.warning("Unstored conversations: the pass failed: %s", type(e).__name__)
    finally:
        session.close()
    return done


def _delete_one(session: Session, row_id: int, delete: Delete, now: datetime) -> int:
    from .conversation_delete import clear_records
    row = session.get(ConversationDeletion, row_id, populate_existing=True)
    if _is_held(row.session_id):
        row.due_at = now + AGAIN
        session.commit()
        return 0
    try:
        # Whichever runtime holds it: AGENT_FRAMEWORK may have changed since
        for runtime in ("adk", "langgraph"):
            delete(runtime, row.app_name, row.user_id, row.session_id)
        # Beside a session that is gone already, the runtimes delete nothing
        clear_records(row.app_name, row.user_id, row.session_id)
    except Exception as e:
        row.attempts += 1
        row.due_at = now + min(AGAIN * 2 ** min(row.attempts, 6), timedelta(hours=1))
        logger.warning("An unstored conversation of %s could not be deleted (attempt %d): %s",
                       row.app_name, row.attempts, type(e).__name__)
        session.commit()
        return 0
    session.delete(row)
    session.commit()
    return 1
