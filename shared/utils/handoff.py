"""
Handing a conversation to a person (#587, part 1): documents/design/operator-handoff.md.

An agent with `tool_config.handoff` can hand the conversation it is in to an operator
of its workspace: by its tool handoff_to_human, or by a rule (words in the person's
message). From then on the agent doesn't answer in that conversation: where a run
starts, on both runtimes, open_for() finds the open hand-over and the run ends with
a notice instead (shared/callbacks/handoff_plugin.py, langgraph/executor.py).

    "handoff": true
    "handoff": {"wait_minutes": 15, "team_name": "Support team", "operators": ["support"],
                "words": ["human", "operator"], "show_operator_name": false}

A waiting hand-over no one takes within wait_minutes expires (expire_due, from the
scheduler's approval pass) and the conversation goes back to the agent. Only a run
with a person (an id: end-user tag) can be handed over: no one else would see the
operator's answer.
"""

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SETTINGS_KEY = "handoff"
TOOL_NAME = "handoff_to_human"

WAITING, TAKEN, CLOSED, EXPIRED, CANCELLED = "waiting", "taken", "closed", "expired", "cancelled"
OPEN = (WAITING, TAKEN)
REASON_TOOL, REASON_RULE, REASON_OPERATOR = "tool", "rule", "operator"

DEFAULT_WAIT_MINUTES = 15
MAX_WAIT_MINUTES = 7 * 24 * 60
DEFAULT_TEAM_NAME = "Support team"
MAX_NOTE = 500

# What the person is told when a message reaches a conversation that is with the team
NOTICE = "Your message was passed on to {team}. A person will answer here."


@dataclass
class Settings:
    wait_minutes: int = DEFAULT_WAIT_MINUTES
    team_name: str = DEFAULT_TEAM_NAME
    operators: List[str] = field(default_factory=list)
    words: List[str] = field(default_factory=list)
    show_operator_name: bool = False


def _as_dict(tool_config: Any) -> Dict[str, Any]:
    if isinstance(tool_config, dict):
        return tool_config
    if isinstance(tool_config, str) and tool_config.strip():
        try:
            parsed = json.loads(tool_config)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def parse_settings(tool_config: Any) -> Optional[Settings]:
    """The agent's hand-over settings, or None when it has none or turned them off.
    Values of the wrong kind take their defaults."""
    raw = _as_dict(tool_config).get(SETTINGS_KEY)
    if raw is True:
        return Settings()
    if not isinstance(raw, dict) or raw.get("enabled") is False:
        return None
    settings = Settings()
    wait = raw.get("wait_minutes")
    if isinstance(wait, int) and not isinstance(wait, bool) and 1 <= wait <= MAX_WAIT_MINUTES:
        settings.wait_minutes = wait
    team = raw.get("team_name")
    if isinstance(team, str) and team.strip():
        settings.team_name = team.strip()[:100]
    for key in ("operators", "words"):
        values = raw.get(key)
        if isinstance(values, list):
            setattr(settings, key, [v.strip() for v in values if isinstance(v, str) and v.strip()])
    settings.show_operator_name = raw.get("show_operator_name") is True
    return settings


def notice(settings: Optional[Settings]) -> str:
    return NOTICE.format(team=(settings or Settings()).team_name)


def asks_for_a_person(settings: Optional[Settings], text: Any) -> bool:
    """Whether the person's message holds one of the agent's words (whole words, case
    aside)."""
    if settings is None or not settings.words or not isinstance(text, str):
        return False
    return any(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.I) for word in settings.words)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _session() -> Optional[Any]:
    from .database_client import get_database_client
    db = get_database_client()
    if not db or not db.is_connected():
        return None
    return db.get_session()


def settings_of_agent(agent_name: Optional[str]) -> Optional[Settings]:
    """The settings on the agent's row; None for an agent without them, or only in code.
    Blocking."""
    from .models import AgentConfig
    if not agent_name:
        return None
    session = _session()
    if session is None:
        return None
    try:
        tool_config = session.query(AgentConfig.tool_config).filter(
            AgentConfig.name == agent_name).scalar()
    finally:
        session.close()
    return parse_settings(tool_config)


def open_for(session_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The conversation's open hand-over ({"id", "status", "agent_name"}), or None. A
    database that can't be read counts as none: the agent answers. Blocking."""
    from .models import Handoff
    if not session_id:
        return None
    session = None
    try:
        session = _session()
        if session is None:
            return None
        row = session.query(Handoff.id, Handoff.status, Handoff.agent_name).filter(
            Handoff.open_session == session_id).first()
        return {"id": row[0], "status": row[1], "agent_name": row[2]} if row else None
    except Exception as e:
        logger.warning("Hand-over of %s not read, the agent answers: %s", session_id, e)
        return None
    finally:
        if session is not None:
            session.close()


def count_message(handoff_id: int) -> None:
    """One more message from the person while the conversation is with the team.
    Never raises. Blocking."""
    from sqlalchemy import update
    from .models import Handoff
    session = None
    try:
        session = _session()
        if session is None:
            return
        session.execute(update(Handoff).where(Handoff.id == handoff_id).values(
            new_messages=Handoff.new_messages + 1))
        session.commit()
    except Exception as e:
        logger.warning("Hand-over %s: a message not counted: %s", handoff_id, e)
    finally:
        if session is not None:
            session.close()


def start(*, agent_name: str, app_name: str, user_id: str, session_id: str, person: Optional[str],
          reason: str, started_by: Optional[str] = None, note: Optional[str] = None,
          channel: Optional[str] = None, channel_ref: Optional[str] = None,
          settings: Optional[Settings] = None, now: Optional[datetime] = None) -> Tuple[int, bool]:
    """Hands the conversation over: a waiting row that expires after the agent's
    wait_minutes. Returns its id and whether it is new; a conversation already with the
    team keeps its open row. Raises when the database can't be written. Blocking."""
    from sqlalchemy.exc import IntegrityError
    from .log_projects import scope_of_agent
    from .models import Handoff
    now = now or _now()
    settings = settings or settings_of_agent(agent_name) or Settings()
    session = _session()
    if session is None:
        raise RuntimeError("The database is not available")
    try:
        existing = session.query(Handoff.id).filter(Handoff.open_session == session_id).first()
        if existing:
            return existing[0], False
        scope = scope_of_agent(session, agent_name)
        row = Handoff(status=WAITING, workspace_id=scope["workspace_id"], project_id=scope["project_id"],
                      agent_name=agent_name, app_name=app_name, user_id=user_id, session_id=session_id,
                      open_session=session_id, channel=channel, channel_ref=channel_ref, person=person,
                      reason=reason, started_by=started_by, note=(note or "")[:MAX_NOTE] or None,
                      new_messages=0, started_at=now,
                      expires_at=now + timedelta(minutes=settings.wait_minutes))
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            # Another run handed it over at the same moment
            session.rollback()
            existing = session.query(Handoff.id).filter(Handoff.open_session == session_id).first()
            if existing:
                return existing[0], False
            raise
        handoff_id, workspace_id = row.id, row.workspace_id
    finally:
        session.close()
    from .audit_service import ACTION_HANDOFF_START
    _audit(ACTION_HANDOFF_START, agent_name, workspace_id,
           {"handoff_id": handoff_id, "reason": reason, "session_id": session_id,
            "started_by": started_by})
    return handoff_id, True


def expire_due(now: Optional[datetime] = None) -> List[int]:
    """Ends the waiting hand-overs no one took in time: the conversation goes back to the
    agent. Returns their ids. Blocking."""
    from sqlalchemy import update
    from .models import Handoff
    now = now or _now()
    session = _session()
    if session is None:
        return []
    try:
        due = session.query(Handoff.id, Handoff.agent_name, Handoff.workspace_id).filter(
            Handoff.status == WAITING, Handoff.expires_at <= now).all()
        expired = []
        for handoff_id, agent_name, workspace_id in due:
            # Only if no operator took it meanwhile
            changed = session.execute(update(Handoff).where(
                Handoff.id == handoff_id, Handoff.status == WAITING).values(
                status=EXPIRED, open_session=None, closed_at=now)).rowcount
            session.commit()
            if changed == 1:
                expired.append((handoff_id, agent_name, workspace_id))
    finally:
        session.close()
    from .audit_service import ACTION_HANDOFF_EXPIRE
    for handoff_id, agent_name, workspace_id in expired:
        _audit(ACTION_HANDOFF_EXPIRE, agent_name, workspace_id, {"handoff_id": handoff_id})
    return [e[0] for e in expired]


def _audit(action: str, agent_name: str, workspace_id: Optional[int], details: Dict[str, Any]) -> None:
    from . import audit_service
    audit_service.log("system", action, audit_service.RESOURCE_AGENT, resource_id=agent_name,
                      details={k: v for k, v in details.items() if v is not None},
                      workspace_id=workspace_id)


# ── Where a run starts ───────────────────────────────────────────────────────


def gate(*, agent_name: Optional[str], app_name: str, user_id: Optional[str], session_id: Optional[str],
         person: Optional[str], text: Any, has_tool: bool) -> Optional[str]:
    """The notice that ends a run instead of the agent, or None when the agent answers.

    A conversation with an open hand-over is the team's: the message is counted and the
    notice given. Otherwise, for an agent with the hand-over tool whose settings name
    words, a message with one of them, from a person, starts a hand-over (reason rule).
    Never raises: a failure lets the agent answer. Blocking."""
    try:
        found = open_for(session_id)
        if found:
            count_message(found["id"])
            return notice(settings_of_agent(found["agent_name"]))
        if not has_tool or not person or not session_id or not user_id:
            return None
        settings = settings_of_agent(agent_name)
        if not asks_for_a_person(settings, text):
            return None
        start(agent_name=agent_name, app_name=app_name, user_id=user_id, session_id=session_id,
              person=person, reason=REASON_RULE, started_by="words", settings=settings)
        return notice(settings)
    except Exception as e:
        logger.warning("Hand-over check of %s failed, the agent answers: %s", session_id, e)
        return None
