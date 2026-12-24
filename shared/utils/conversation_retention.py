"""
How long conversations are kept (#649, part 3): documents/design/conversation-retention.md.

- An agent's own time is in its tool_config under "conversations": retention_days, 1 to
  MAX_DAYS, or "keep". Without one, its workspace's default counts (workspace_settings),
  and without that everything is kept.
- The time counts from a conversation's last message. The pass deletes the conversation
  whole (conversation_delete.py), oldest first.
- Turning a time on deletes what is older, so a shorter time counts only once a person
  confirmed it in the dashboard: agents_config.conversation_retention_confirmed holds the
  agent's setting as last confirmed, and the longer of the two is in force. One that came
  with an import, a template, an older version or another agent waits for that.
- A conversation waits while something in it does: see held.

An admin can also delete what is older than a number of days once, by hand (delete_older).
"""

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from sqlalchemy import DateTime, String, and_, column, func, inspect, or_, select, table
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .models import AgentConfig, AgentMove, Project, WorkspaceSetting

logger = logging.getLogger(__name__)

SETTINGS_KEY = "conversations"
# The workspace's default, in workspace_settings
WORKSPACE_KEY = "conversation_retention_days"
KEEP = "keep"
MAX_DAYS = 3650

PASS_SECONDS = 3600
# Conversations deleted by one pass, over every agent
PER_PASS = 500
# How long one call of delete_older goes on; the page calls again for the rest
BY_HAND_SECONDS = 10

ADK, LANGGRAPH = "adk", "langgraph"

# An agent's setting: days, KEEP, or None for the workspace's default
Setting = Union[int, str, None]

# ADK's own table; its times are naive UTC
_ADK_SESSIONS = table("sessions", column("id", String), column("app_name", String), column("user_id", String),
                      column("update_time", DateTime))


def valid_days(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_DAYS


def _entry(tool_config: Any) -> Any:
    if isinstance(tool_config, str):
        try:
            tool_config = json.loads(tool_config or "{}")
        except (json.JSONDecodeError, TypeError):
            return None
    return tool_config.get(SETTINGS_KEY) if isinstance(tool_config, dict) else None


def settings_errors(tool_config: Any) -> List[str]:
    """What is wrong with the conversation settings of an agent being saved; [] when fine."""
    raw = _entry(tool_config)
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ["conversations: Settings must be an object"]
    days = raw.get("retention_days")
    if days is None or days == KEEP or valid_days(days):
        return []
    return [f'conversations: retention_days must be between 1 and {MAX_DAYS}, or "{KEEP}"']


def setting_of(tool_config: Any) -> Setting:
    """The agent's own setting. One that isn't valid keeps the conversations."""
    raw = _entry(tool_config)
    if raw is None:
        return None
    if settings_errors({SETTINGS_KEY: raw}):
        return KEEP
    return raw.get("retention_days")


def days_of(setting: Setting, workspace_days: Optional[int]) -> Optional[int]:
    """The days a setting gives, or None for no end."""
    if setting is None:
        return workspace_days
    return None if setting == KEEP else int(setting)


def is_shorter(days: Optional[int], than: Optional[int]) -> bool:
    return days is not None and (than is None or days < than)


def days_in_force(agent: AgentConfig, workspace_days: Optional[int]) -> Optional[int]:
    """The longer of the agent's setting and the one last confirmed."""
    saved = days_of(setting_of(agent.tool_config), workspace_days)
    confirmed = days_of(agent.conversation_retention_confirmed, workspace_days)
    return confirmed if is_shorter(saved, confirmed) else saved


def workspace_default(session: Session, workspace_id: Optional[int]) -> Optional[int]:
    row = session.get(WorkspaceSetting, (workspace_id, WORKSPACE_KEY)) if workspace_id is not None else None
    return int(row.value) if row and row.value and row.value.isdigit() else None


@dataclass(frozen=True)
class Kept:
    """How long one agent's conversations are kept; no days, no end."""
    app_name: str
    days: Optional[int]
    workspace_id: int


def kept_in(session: Session, workspace_id: int, workspace_days: Optional[int]) -> List[Kept]:
    """What is in force for the workspace's agents, and for the conversations that agents
    moved elsewhere left in it, given the workspace's default."""
    # Read whole: tool_config's secrets are encrypted, so it isn't searched in SQL
    agents = (session.query(AgentConfig).join(Project, Project.id == AgentConfig.project_id)
              .filter(Project.workspace_id == workspace_id).all())
    kept = [Kept(agent.name, days_in_force(agent, workspace_days), workspace_id) for agent in agents]
    archives = session.query(AgentMove.archive_name).filter(
        AgentMove.from_workspace_id == workspace_id, AgentMove.archive_name.isnot(None))
    return kept + [Kept(name, workspace_days, workspace_id) for (name,) in archives]


@dataclass(frozen=True)
class Conversation:
    runtime: str
    app_name: str
    user_id: str
    session_id: str
    last_message: datetime


def held(session: Session, now: datetime) -> Set[str]:
    """The ids of conversations that wait for something: a request in the approvals inbox,
    or its answer on the way to the agent; an open hand-over; a model reading the
    conversation for long-term memory. A request only the chat answers never expires, so
    it holds nothing."""
    from .approval_service import PENDING, RESUMING, inbox_clause
    from .handoff import OPEN
    from .memory_extraction import RUNNING, STALE
    from .models import ApprovalRequest, Handoff, MemoryExtraction
    held = session.query(ApprovalRequest.session_id).filter(or_(
        and_(ApprovalRequest.status == PENDING, inbox_clause()),
        # One resuming for longer belongs to a process that stopped
        and_(ApprovalRequest.resume_status == RESUMING, ApprovalRequest.decided_at >= now - timedelta(days=1))))
    handed = session.query(Handoff.session_id).filter(Handoff.status.in_(OPEN))
    read = session.query(MemoryExtraction.session_id).filter(
        MemoryExtraction.status == RUNNING, MemoryExtraction.claimed_at > now.replace(tzinfo=None) - STALE)
    return {session_id for query in (held, handed, read) for (session_id,) in query if session_id}


class Store:
    """The conversations of both runtimes. A runtime whose table was never made has none;
    a database that doesn't answer raises."""

    def __init__(self, session: Session, adk_engine: Engine, now: datetime) -> None:
        self.session, self.adk_engine, self.now = session, adk_engine, now
        self.held = held(session, now)
        self.has_adk = inspect(adk_engine).has_table("sessions")

    def app_names(self) -> List[str]:
        """The agents that have conversations."""
        from .models import LangGraphSession as LG
        names = {name for (name,) in self.session.query(LG.app_name).distinct()}
        if self.has_adk:
            with self.adk_engine.connect() as db:
                names.update(db.execute(select(_ADK_SESSIONS.c.app_name).distinct()).scalars())
        return sorted(names)

    def _lg(self, app_name: str, days: int) -> List[Any]:
        from .models import LangGraphSession as LG
        return [LG.app_name == app_name, LG.updated_at < self.now - timedelta(days=days),
                LG.id.notin_(self.held)]

    def _adk(self, app_name: str, days: int) -> List[Any]:
        columns = _ADK_SESSIONS.c
        before = (self.now - timedelta(days=days)).replace(tzinfo=None)
        return [columns.app_name == app_name, columns.update_time < before, columns.id.notin_(self.held)]

    def count(self, app_name: str, days: int) -> int:
        """How many of the agent's conversations are due."""
        from .models import LangGraphSession as LG
        found = self.session.query(func.count(LG.id)).filter(*self._lg(app_name, days)).scalar() or 0
        if self.has_adk:
            with self.adk_engine.connect() as db:
                found += db.execute(select(func.count()).select_from(_ADK_SESSIONS)
                                    .where(*self._adk(app_name, days))).scalar() or 0
        return found

    def due(self, app_name: str, days: int, limit: int) -> List[Conversation]:
        """The agent's conversations that are due, oldest first."""
        from .models import LangGraphSession as LG
        rows = (self.session.query(LG.user_id, LG.id, LG.updated_at).filter(*self._lg(app_name, days))
                .order_by(LG.updated_at).limit(limit).all())
        found = [Conversation(LANGGRAPH, app_name, *row) for row in rows]
        if self.has_adk:
            columns = _ADK_SESSIONS.c
            with self.adk_engine.connect() as db:
                rows = db.execute(select(columns.user_id, columns.id, columns.update_time)
                                  .where(*self._adk(app_name, days))
                                  .order_by(columns.update_time).limit(limit)).all()
            found += [Conversation(ADK, app_name, *row) for row in rows]
        return sorted(found, key=lambda c: c.last_message)[:limit]

    def still_due(self, conversation: Conversation, days: int) -> bool:
        """Read again: the person may have come back since, or a colleague taken over."""
        from .models import LangGraphSession as LG
        self.held = held(self.session, self.now)
        if conversation.runtime == LANGGRAPH:
            return self.session.query(LG.id).filter(
                LG.id == conversation.session_id, LG.user_id == conversation.user_id,
                *self._lg(conversation.app_name, days)).first() is not None
        columns = _ADK_SESSIONS.c
        with self.adk_engine.connect() as db:
            return db.execute(select(columns.id).where(
                columns.id == conversation.session_id, columns.user_id == conversation.user_id,
                *self._adk(conversation.app_name, days))).first() is not None


def _session() -> Session:
    from .database_client import get_database_client
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        raise RuntimeError("The database is not available")
    return session


# delete(runtime, app_name, user_id, session_id) deletes one conversation whole, raises when it can't
Delete = Callable[[str, str, str, str], bool]


def run_pass(adk_engine: Callable[[], Engine], delete: Delete, now: Optional[datetime] = None) -> int:
    """Deletes the conversations whose time is up, PER_PASS at most, and returns how many.
    Never raises. What isn't deleted now is due again in the next pass."""
    try:
        return _run_pass(adk_engine(), delete, now or datetime.now(timezone.utc))
    except Exception as e:
        logger.error("Conversation retention: the pass failed: %s", e)
        return 0


def _delete_due(store: Store, due: List[Conversation], days: Dict[str, int], delete: Delete,
                until: float = float("inf")) -> Tuple[Dict[str, int], Dict[str, int], bool]:
    """Deletes these conversations, each when it is still due, until the time (of
    time.monotonic). Returns how many of each agent were deleted, how many failed, and
    False when it stopped because the agent server doesn't answer."""
    import httpx
    deleted: Dict[str, int] = {}
    failed: Dict[str, int] = {}
    for conversation in due:
        if time.monotonic() >= until:
            break
        app_name = conversation.app_name
        # A new snapshot of the database for each: this may take minutes
        store.session.rollback()
        if not store.still_due(conversation, days[app_name]):
            continue
        store.session.rollback()
        try:
            if delete(conversation.runtime, app_name, conversation.user_id, conversation.session_id):
                deleted[app_name] = deleted.get(app_name, 0) + 1
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            logger.warning("Conversation retention: the agent server doesn't answer (%s); "
                           "the rest waits", type(e).__name__)
            return deleted, failed, False
        except Exception as e:
            # The type alone: the message may name the person
            logger.debug("Conversation retention: %s", type(e).__name__)
            failed[app_name] = failed.get(app_name, 0) + 1
    return deleted, failed, True


def delete_older(store: Store, app_names: List[str], days: int, delete: Delete
                 ) -> Tuple[Dict[str, int], Dict[str, int], bool]:
    """Deletes the agents' conversations older than the days, oldest first, for
    BY_HAND_SECONDS. Returns what _delete_due does."""
    until = time.monotonic() + BY_HAND_SECONDS
    due = [c for name in app_names for c in store.due(name, days, PER_PASS)]
    due = sorted(due, key=lambda c: c.last_message)[:PER_PASS]
    return _delete_due(store, due, dict.fromkeys(app_names, days), delete, until)


def _run_pass(adk_engine: Engine, delete: Delete, now: datetime) -> int:
    from . import audit_service
    session = _session()
    try:
        workspaces = [workspace_id for (workspace_id,) in session.query(Project.workspace_id).distinct()]
        # An agent's archive may be all that a workspace holds
        workspaces += [w for (w,) in session.query(AgentMove.from_workspace_id).distinct() if w not in workspaces]
        timed: Dict[str, Kept] = {
            kept.app_name: kept for workspace_id in workspaces
            for kept in kept_in(session, workspace_id, workspace_default(session, workspace_id)) if kept.days}
        if not timed:
            return 0
        store = Store(session, adk_engine, now)
        due = [c for kept in timed.values() for c in store.due(kept.app_name, kept.days, PER_PASS)]
        due = sorted(due, key=lambda c: c.last_message)[:PER_PASS]
        deleted, failed, _ = _delete_due(store, due, {name: kept.days for name, kept in timed.items()}, delete)
    finally:
        session.close()
    for app_name, count in failed.items():
        logger.warning("Conversation retention: %d conversations of %s could not be deleted", count, app_name)
    for app_name, count in deleted.items():
        kept = timed[app_name]
        logger.info("Conversation retention: deleted %d conversations of %s older than %d days",
                    count, app_name, kept.days)
        audit_service.log("system", audit_service.ACTION_CONVERSATIONS_EXPIRE, audit_service.RESOURCE_AGENT,
                          resource_id=app_name, details={"deleted": count, "retention_days": kept.days},
                          workspace_id=kept.workspace_id)
    return sum(deleted.values())
