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
# ... when the team hands it back, and when no one came in time
NOTICE_BACK = "The assistant is back and answers here again."
NOTICE_EXPIRED = "No one from the team is available now. The assistant will go on helping you."
# The value of the notices' mark (MARKER): passed on (True), handed back, ran out
KIND_BACK, KIND_EXPIRED = "back", "expired"


@dataclass
class Settings:
    wait_minutes: int = DEFAULT_WAIT_MINUTES
    team_name: str = DEFAULT_TEAM_NAME
    operators: List[str] = field(default_factory=list)
    words: List[str] = field(default_factory=list)
    # Input guardrails whose block hands the conversation over: their types, or "*" for
    # any (true in the settings)
    guardrails: List[str] = field(default_factory=list)
    show_operator_name: bool = False
    # Where the team is told of a new hand-over (approval_config's destinations); None:
    # the agent's approvals' destination, else the default workspace's
    notify: Optional[Dict[str, Any]] = None
    # The summary for the inbox: on, by summary_model or the agent's own
    summary: bool = True
    summary_model: Optional[str] = None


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
    guardrails = raw.get("guardrails")
    if guardrails is True:
        settings.guardrails = ["*"]
    elif isinstance(guardrails, list):
        settings.guardrails = [v.strip() for v in guardrails if isinstance(v, str) and v.strip()]
    settings.show_operator_name = raw.get("show_operator_name") is True
    from .approval_config import NOTIFY_TYPES
    notify = raw.get("notify")
    if isinstance(notify, dict) and notify.get("type") in NOTIFY_TYPES:
        settings.notify = notify
    settings.summary = raw.get("summary") is not False
    model = raw.get("summary_model")
    if isinstance(model, str) and model.strip():
        settings.summary_model = model.strip()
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


def open_key(app_name: Optional[str], user_id: Optional[str], session_id: Optional[str]) -> str:
    """What open_session holds for a conversation: a session id alone is not one, as a
    Slack channel's thread is one session id for each person in it, and an app may name
    its sessions. A hash of the agent, the user and the session, so it fits the column."""
    import hashlib
    joined = "\x1f".join(v or "" for v in (app_name, user_id, session_id))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def open_for(app_name: Optional[str], user_id: Optional[str],
             session_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The conversation's open hand-over ({"id", "status", "agent_name"}), or None. A
    database that can't be read counts as none: the agent answers. Blocking."""
    from .models import Handoff
    if not session_id or not user_id:
        return None
    session = None
    try:
        session = _session()
        if session is None:
            return None
        row = session.query(Handoff.id, Handoff.status, Handoff.agent_name).filter(
            Handoff.open_session == open_key(app_name, user_id, session_id)).first()
        return {"id": row[0], "status": row[1], "agent_name": row[2]} if row else None
    except Exception as e:
        logger.warning("Hand-over of %s not read, the agent answers: %s", session_id, e)
        return None
    finally:
        if session is not None:
            session.close()


def is_open(app_name: str, user_id: str, session_id: str) -> bool:
    """Whether this user's conversation with the agent is with the team now. Blocking."""
    from .models import Handoff
    session = _session()
    if session is None:
        return False
    try:
        return session.query(Handoff.id).filter(
            Handoff.open_session == open_key(app_name, user_id, session_id)).first() is not None
    finally:
        session.close()


def for_the_person(events: List[Dict[str, Any]], since: float = 0.0) -> List[Dict[str, Any]]:
    """What a chat draws of a hand-over after `since` (a timestamp): the operators'
    answers, and the notices that the team handed it back or no one came. The notice
    that passed it on came with the run that the gate ended."""
    found = []
    for event in events or []:
        if (event.get("timestamp") or 0) <= since:
            continue
        mark = (event.get("customMetadata") or event.get("custom_metadata") or {}).get("mate_handoff")
        if event.get("author") == "operator" or mark in ("back", "expired"):
            found.append(event)
    return found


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


def channel_of(user_id: Optional[str], session_id: Optional[str]) -> Tuple[str, Optional[str]]:
    """Where a conversation is, from its user: a chat platform with an adapter, such as
    slack (the session names the channel and thread; shared/utils/channels), widget (the
    key's id), else client (the Work Room, an app, the API)."""
    from .channels import adapter_of_user
    user_id = user_id or ""
    adapter = adapter_of_user(user_id)
    if adapter is not None:
        return adapter.platform, session_id
    match = re.match(r"widget_(\d+)_", user_id)
    if match:
        return "widget", match.group(1)
    return "client", None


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
    if channel is None:
        channel, channel_ref = channel_of(user_id, session_id)
    key = open_key(app_name, user_id, session_id)
    session = _session()
    if session is None:
        raise RuntimeError("The database is not available")
    try:
        existing = session.query(Handoff.id).filter(Handoff.open_session == key).first()
        if existing:
            return existing[0], False
        scope = scope_of_agent(session, agent_name)
        row = Handoff(status=WAITING, workspace_id=scope["workspace_id"], project_id=scope["project_id"],
                      agent_name=agent_name, app_name=app_name, user_id=user_id, session_id=session_id,
                      open_session=key, channel=channel, channel_ref=channel_ref, person=person,
                      reason=reason, started_by=started_by, note=(note or "")[:MAX_NOTE] or None,
                      new_messages=0, started_at=now,
                      expires_at=now + timedelta(minutes=settings.wait_minutes))
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            # Another run handed it over at the same moment
            session.rollback()
            existing = session.query(Handoff.id).filter(Handoff.open_session == key).first()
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
        due = session.query(Handoff).filter(Handoff.status == WAITING, Handoff.expires_at <= now).all()
        expired = []
        for row in due:
            # Only if no operator took it meanwhile
            changed = session.execute(update(Handoff).where(
                Handoff.id == row.id, Handoff.status == WAITING).values(
                status=EXPIRED, open_session=None, closed_at=now)).rowcount
            session.commit()
            if changed == 1:
                expired.append(to_dict(row))
    finally:
        session.close()
    from .audit_service import ACTION_HANDOFF_EXPIRE
    for found in expired:
        _audit(ACTION_HANDOFF_EXPIRE, found["agent_name"], found["workspace_id"], {"handoff_id": found["id"]})
        # The person is told the agent goes on
        tell(found, notice_event(found["app_name"], NOTICE_EXPIRED, KIND_EXPIRED))
    return [found["id"] for found in expired]


def _audit(action: str, agent_name: str, workspace_id: Optional[int], details: Dict[str, Any],
           actor: str = "system") -> None:
    """An audit entry: by the operator who acted, else by the system (a start by the
    agent or a rule, an expiry)."""
    from . import audit_service
    audit_service.log(actor, action, audit_service.RESOURCE_AGENT, resource_id=agent_name,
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
        found = open_for(app_name, user_id, session_id)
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


def on_input_blocked(*, app_name: str, user_id: Optional[str], session_id: Optional[str],
                     person: Optional[str], guardrail_types: List[str]) -> Optional[str]:
    """The notice that replaces an input guardrail's block when the root agent's
    settings hand such a block over (guardrails): a hand-over with reason rule, started
    by "guardrail:<type>". None when they don't, for a run without a person, or on a
    failure: the person gets the block's own message. Blocking."""
    try:
        if not person or not session_id or not user_id:
            return None
        settings = settings_of_agent(app_name)
        if settings is None or not settings.guardrails:
            return None
        matched = [t for t in guardrail_types if "*" in settings.guardrails or t in settings.guardrails]
        if not matched:
            return None
        start(agent_name=app_name, app_name=app_name, user_id=user_id, session_id=session_id,
              person=person, reason=REASON_RULE, started_by=f"guardrail:{matched[0]}"[:100],
              settings=settings)
        return notice(settings)
    except Exception as e:
        logger.warning("Hand-over on a guardrail's block of %s failed: %s", session_id, e)
        return None


# ── The operator inbox (#587, step 2) ────────────────────────────────────────

# The mark on the notice that ends a run while the team holds the conversation
MARKER = "mate_handoff"
# Author of an operator's answer in the session, and the key of its label
OPERATOR_AUTHOR = "operator"
OPERATOR_MARKER = "mate_operator"
MAX_ANSWER = 4000
MAX_WHY = 500  # of the reason an answer did not reach the person


def _operated_agents(session: Any, workspace_id: int, user_id: str) -> List[str]:
    """The workspace's agents whose hand-over settings name an agent role the member has."""
    from .models import AgentConfig, Project
    from .workspaces import agent_roles_in
    roles = set(agent_roles_in(session, workspace_id, user_id))
    if not roles:
        return []
    names = []
    for name, tool_config in session.query(AgentConfig.name, AgentConfig.tool_config).join(
            Project, Project.id == AgentConfig.project_id).filter(
            Project.workspace_id == workspace_id, AgentConfig.tool_config.like(f'%"{SETTINGS_KEY}"%')):
        settings = parse_settings(tool_config)
        if settings and roles & set(settings.operators):
            names.append(name)
    return names


def operator_filters(session: Any, workspace_id: int, user_id: str, is_admin: bool) -> Optional[Tuple]:
    """The filters of the hand-overs this caller sees and acts on: the workspace's, for
    one of its owners or admins (or a platform administrator); for any other member,
    those of the agents whose settings name one of their agent roles as operators, not
    of their own conversations. None when that is none."""
    from .models import Handoff
    from .workspaces import rows_of
    rows = rows_of(Handoff, workspace_id)
    if is_admin:
        return rows
    names = _operated_agents(session, workspace_id, user_id)
    if not names:
        return None
    return rows + (Handoff.agent_name.in_(names), Handoff.user_id != user_id)


def operates(session: Any, workspace_id: int, user_id: str) -> bool:
    """Whether a member who is no admin is an operator of some agent of the workspace."""
    return bool(_operated_agents(session, workspace_id, user_id))


def _when(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def to_dict(row: Any) -> Dict[str, Any]:
    return {
        "id": row.id, "status": row.status, "workspace_id": row.workspace_id,
        "project_id": row.project_id, "agent_name": row.agent_name, "app_name": row.app_name,
        "user_id": row.user_id, "session_id": row.session_id, "channel": row.channel,
        "person": row.person, "reason": row.reason, "started_by": row.started_by,
        "note": row.note, "summary": row.summary, "operator": row.operator,
        "new_messages": row.new_messages or 0, "started_at": _when(row.started_at),
        "expires_at": _when(row.expires_at), "taken_at": _when(row.taken_at),
        "closed_at": _when(row.closed_at), "prepared_at": _when(row.prepared_at),
        "undelivered": json.loads(row.undelivered or "{}"),
    }


def listed(filters: Tuple, *, open_only: bool, agent_name: Optional[str] = None,
           project_id: Optional[int] = None, limit: int = 100, offset: int = 0) -> Tuple[List[Dict[str, Any]], int]:
    """The hand-overs under the filters: the open ones oldest first, or all of them newest
    first. Blocking."""
    from .models import Handoff
    session = _session()
    if session is None:
        return [], 0
    try:
        query = session.query(Handoff).filter(*filters)
        if open_only:
            query = query.filter(Handoff.status.in_(OPEN))
        if agent_name:
            query = query.filter(Handoff.agent_name == agent_name)
        if project_id is not None:
            query = query.filter(Handoff.project_id == project_id)
        total = query.count()
        order = ((Handoff.started_at.asc(), Handoff.id.asc()) if open_only
                 else (Handoff.started_at.desc(), Handoff.id.desc()))
        rows = query.order_by(*order).offset(max(offset, 0)).limit(min(max(limit, 1), 500)).all()
        return [to_dict(r) for r in rows], total
    finally:
        session.close()


def one(handoff_id: int, filters: Tuple) -> Optional[Dict[str, Any]]:
    """The hand-over, when the filters let the caller see it. Blocking."""
    from .models import Handoff
    session = _session()
    if session is None:
        return None
    try:
        row = session.query(Handoff).filter(Handoff.id == handoff_id, *filters).first()
        return to_dict(row) if row else None
    finally:
        session.close()


def take(handoff_id: int, operator: str, filters: Tuple,
         now: Optional[datetime] = None) -> Tuple[int, Any]:
    """The operator takes a waiting hand-over: the first one wins. (200, the row), or
    404 for one the filters hide, 409 for one another operator took or that ended.
    Taking one the operator already holds is a 200. Blocking."""
    from sqlalchemy import update
    from .audit_service import ACTION_HANDOFF_TAKE
    from .models import Handoff
    now = now or _now()
    session = _session()
    if session is None:
        return 503, "The database is not available"
    try:
        row = session.query(Handoff).filter(Handoff.id == handoff_id, *filters).first()
        if row is None:
            return 404, "Hand-over not found"
        changed = session.execute(update(Handoff).where(
            Handoff.id == handoff_id, Handoff.status == WAITING).values(
            status=TAKEN, operator=operator, taken_at=now, expires_at=None)).rowcount
        session.commit()
        session.refresh(row)
        found = to_dict(row)
    finally:
        session.close()
    if changed != 1:
        if found["status"] == TAKEN and found["operator"] == operator:
            return 200, found
        return 409, ("Another operator took it" if found["status"] == TAKEN
                     else "The conversation is no longer with the team")
    _audit(ACTION_HANDOFF_TAKE, found["agent_name"], found["workspace_id"],
           {"handoff_id": handoff_id, "operator": operator}, actor=operator)
    return 200, found


def _in_workspace(scope: Dict[str, Optional[int]], workspace_id: int) -> bool:
    # An agent only in code counts as the default workspace's
    from .models import DEFAULT_WORKSPACE_ID
    return (scope["workspace_id"] or DEFAULT_WORKSPACE_ID) == workspace_id


def agent_in_workspace(app_name: str, workspace_id: int) -> bool:
    """Whether the agent is one of the workspace's. Blocking."""
    from .log_projects import scope_of_agent
    session = _session()
    if session is None:
        return False
    try:
        return _in_workspace(scope_of_agent(session, app_name), workspace_id)
    finally:
        session.close()


def take_over(*, app_name: str, user_id: str, session_id: str, operator: str, workspace_id: int,
              now: Optional[datetime] = None) -> Tuple[int, Any]:
    """An owner or admin of the workspace takes a conversation the agent still holds, by
    hand: a hand-over with reason operator, taken by them at once (no wait, no expiry).
    One already with the team is taken as take() does. (200, the row); 404 for an agent
    of another workspace; 400 for the caller's own conversation; 409 for one another
    operator holds. Blocking."""
    from sqlalchemy.exc import IntegrityError
    from .audit_service import ACTION_HANDOFF_START, ACTION_HANDOFF_TAKE
    from .log_projects import scope_of_agent
    from .models import Handoff
    from .workspaces import rows_of
    if user_id == operator:
        return 400, "This is your own conversation"
    now = now or _now()
    key = open_key(app_name, user_id, session_id)
    session = _session()
    if session is None:
        return 503, "The database is not available"
    try:
        scope = scope_of_agent(session, app_name)
        if not _in_workspace(scope, workspace_id):
            return 404, "Conversation not found"
        existing = session.query(Handoff.id).filter(Handoff.open_session == key).first()
        if existing is None:
            channel, channel_ref = channel_of(user_id, session_id)
            row = Handoff(status=TAKEN, workspace_id=workspace_id, project_id=scope["project_id"],
                          agent_name=app_name, app_name=app_name, user_id=user_id,
                          session_id=session_id, open_session=key, channel=channel,
                          channel_ref=channel_ref, reason=REASON_OPERATOR, started_by=operator,
                          operator=operator, new_messages=0, started_at=now, taken_at=now,
                          expires_at=None,
                          # The operator is the team that would be told: no notice, no summary
                          prepared_at=now)
            session.add(row)
            try:
                session.commit()
            except IntegrityError:
                # Handed over at the same moment: taken below like any other
                session.rollback()
                existing = session.query(Handoff.id).filter(Handoff.open_session == key).first()
                if existing is None:
                    raise
            else:
                found = to_dict(row)
    finally:
        session.close()
    if existing is not None:
        return take(existing[0], operator, rows_of(Handoff, workspace_id), now=now)
    details = {"handoff_id": found["id"], "reason": REASON_OPERATOR, "session_id": session_id,
               "started_by": operator}
    _audit(ACTION_HANDOFF_START, app_name, workspace_id, details, actor=operator)
    _audit(ACTION_HANDOFF_TAKE, app_name, workspace_id,
           {"handoff_id": found["id"], "operator": operator}, actor=operator)
    return 200, found


def answerable(handoff_id: int, operator: str, filters: Tuple) -> Tuple[int, Any]:
    """The hand-over an operator may answer in: one they took and that is still open.
    (200, the row), 404 or 409. Blocking."""
    found = one(handoff_id, filters)
    if found is None:
        return 404, "Hand-over not found"
    if found["status"] != TAKEN:
        return 409, "Take the conversation before you answer"
    if found["operator"] != operator:
        return 409, "Another operator took it"
    return 200, found


def label_of(found: Dict[str, Any], operator: str) -> str:
    """The name the person sees on an operator's answer: the team's, or the operator's
    display name when the agent's settings show it. Blocking."""
    settings = settings_of_agent(found["agent_name"]) or Settings()
    if not settings.show_operator_name:
        return settings.team_name
    from .models import User
    session = _session()
    if session is None:
        return settings.team_name
    try:
        name = session.query(User.display_name).filter(User.user_id == operator).scalar()
    finally:
        session.close()
    return name or operator


def operator_event(text: str, label: str) -> Dict[str, Any]:
    """An operator's answer as a session event (ADK's JSON shape, which the langgraph
    runtime stores as it is): author operator, the label in custom metadata."""
    import time
    import uuid
    return {
        "id": str(uuid.uuid4()),
        "author": OPERATOR_AUTHOR,
        "invocationId": f"e-operator-{uuid.uuid4()}",
        "content": {"role": "model", "parts": [{"text": text}]},
        "customMetadata": {OPERATOR_MARKER: label},
        "timestamp": time.time(),
    }


def answered(found: Dict[str, Any], operator: str, guardrails: Optional[List[str]] = None) -> None:
    """Audits an answer that reached the session, without its text, with the output
    guardrails it triggered. Blocking."""
    from .audit_service import ACTION_HANDOFF_ANSWER
    _audit(ACTION_HANDOFF_ANSWER, found["agent_name"], found["workspace_id"],
           {"handoff_id": found["id"], "operator": operator, "guardrails": guardrails or None},
           actor=operator)


def refused(found: Dict[str, Any], operator: str, guardrails: List[str]) -> None:
    """Audits an answer the output guardrails blocked, without its text. Blocking."""
    from .audit_service import ACTION_HANDOFF_ANSWER_BLOCKED
    _audit(ACTION_HANDOFF_ANSWER_BLOCKED, found["agent_name"], found["workspace_id"],
           {"handoff_id": found["id"], "operator": operator, "guardrails": guardrails or None},
           actor=operator)


# Guardrails that judge a model's answer, not a person's: not run on an operator's
CHECKS_OF_A_MODEL = ("hallucination_check",)


def _log_triggered(found: Dict[str, Any], triggered: List[Any]) -> None:
    """On the guardrail log, as an agent's own answer is (guardrail_callback.py)."""
    import uuid
    try:
        from .guardrail_log_service import get_guardrail_log_service
        service = get_guardrail_log_service()
        request_id = str(uuid.uuid4())
        for r in triggered:
            service.log_trigger(request_id=request_id, session_id=found["session_id"],
                                user_id=found["user_id"], agent_name=found["agent_name"],
                                guardrail_type=r.guardrail_type, phase=r.phase.value,
                                action_taken=r.action.value, matched_content=r.matched_content,
                                details=r.details)
    except Exception as e:
        logger.warning("Hand-over %s: guardrail results not logged: %s", found.get("id"), e)


def check_answer(found: Dict[str, Any], text: str) -> Tuple[Optional[str], List[str], List[str]]:
    """Runs the agent's output guardrails on an operator's answer, as on the agent's own
    (shared/callbacks/guardrail_callback.py), and logs what they caught. Returns the text
    to send (None when a guardrail blocks it, redacted when one redacts), why it was
    blocked, and the guardrails it triggered. Blocking."""
    from .models import AgentConfig
    session = _session()
    if session is None:
        return text, [], []
    try:
        row = session.query(AgentConfig.guardrail_config, AgentConfig.project_id).filter(
            AgentConfig.name == found["agent_name"]).first()
    finally:
        session.close()
    raw = _as_dict(row[0]) if row else {}
    guardrails = [g for g in raw.get("guardrails") or []
                  if isinstance(g, dict) and g.get("type") not in CHECKS_OF_A_MODEL]
    if not guardrails:
        return text, [], []
    from .guardrails.base import GuardrailAction
    from .guardrails.engine import GuardrailEngine
    from .utils import ModelContext
    engine = GuardrailEngine({**raw, "guardrails": guardrails},
                             ModelContext(agent_name=found["agent_name"], project_id=row[1]))
    summary = engine.check_output(text)
    triggered = summary.triggered_results
    if not triggered:
        return text, [], []
    _log_triggered(found, triggered)
    names = sorted({r.guardrail_type for r in triggered})
    if summary.should_block:
        return None, list(summary.block_reasons), names
    for result in triggered:
        if result.action == GuardrailAction.REDACT and result.redacted_text:
            return result.redacted_text, [], names
    return text, [], names


def note_undelivered(handoff_id: int, event_id: str, why: str, session_prefix: str = "") -> None:
    """Store why an answer or a notice, an event of the session, didn't reach the person's
    chat platform. session_prefix: only for a session that starts with it. Never raises.
    Blocking."""
    from .models import Handoff
    session = _session()
    if session is None:
        return
    try:
        row = session.query(Handoff).filter(
            Handoff.id == handoff_id,
            Handoff.session_id.startswith(session_prefix, autoescape=True)).with_for_update().first()
        if row:
            row.undelivered = json.dumps({**json.loads(row.undelivered or "{}"), event_id: why[:MAX_WHY]})
            session.commit()
    except Exception as e:
        logger.warning("Undelivered answer not stored for hand-over %s: %s", handoff_id, e)
    finally:
        session.close()


def hand_back(handoff_id: int, operator: str, filters: Tuple, *, is_admin: bool,
              now: Optional[datetime] = None) -> Tuple[int, Any]:
    """Ends an open hand-over: the conversation goes back to the agent. A member hands
    back one waiting or one they took; an admin any open one. (200, the row), 404 or
    409. Blocking."""
    from sqlalchemy import update
    from .audit_service import ACTION_HANDOFF_CLOSE
    from .models import Handoff
    now = now or _now()
    session = _session()
    if session is None:
        return 503, "The database is not available"
    try:
        row = session.query(Handoff).filter(Handoff.id == handoff_id, *filters).first()
        if row is None:
            return 404, "Hand-over not found"
        if row.status not in OPEN:
            return 409, "The conversation is no longer with the team"
        if row.status == TAKEN and row.operator != operator and not is_admin:
            return 409, "Another operator took it"
        changed = session.execute(update(Handoff).where(
            Handoff.id == handoff_id, Handoff.status == row.status).values(
            status=CLOSED, open_session=None, closed_at=now)).rowcount
        session.commit()
        session.refresh(row)
        found = to_dict(row)
    finally:
        session.close()
    if changed != 1:
        return 409, "The conversation changed meanwhile; reload it"
    _audit(ACTION_HANDOFF_CLOSE, found["agent_name"], found["workspace_id"],
           {"handoff_id": handoff_id, "operator": operator}, actor=operator)
    return 200, found


# ── Writing into the conversation ────────────────────────────────────────────


def notice_event(app_name: str, text: str, kind: Any) -> Dict[str, Any]:
    """A notice to the person in the session, by the agent, marked with its kind."""
    import time
    import uuid
    return {
        "id": str(uuid.uuid4()),
        "author": app_name,
        "invocationId": f"e-handoff-{uuid.uuid4()}",
        "content": {"role": "model", "parts": [{"text": text}]},
        "customMetadata": {MARKER: kind},
        "timestamp": time.time(),
    }


def event_url(found: Dict[str, Any]) -> str:
    """The agent server's route that appends an event to the hand-over's session."""
    from urllib.parse import quote
    from .utils import get_adk_config
    config = get_adk_config()
    # Each part escaped whole, so '..' in one can't name another session
    path = "/".join(quote(found[k], safe="") for k in ("app_name", "user_id", "session_id"))
    return f"http://{config['adk_host']}:{config['adk_port']}/api/operator-event/{path}"


def write_event(found: Dict[str, Any], event: Dict[str, Any]) -> bool:
    """Appends the event to the hand-over's session through the agent server. Never
    raises. Blocking."""
    import httpx
    try:
        with httpx.Client(timeout=10.0) as client:
            client.post(event_url(found), json={"event": event}).raise_for_status()
        return True
    except Exception as e:
        logger.warning("Hand-over %s: event not written to the conversation: %s", found.get("id"), e)
        return False


def tell(found: Dict[str, Any], event: Dict[str, Any]) -> bool:
    """Writes the event into the conversation, and posts it to the conversation on its
    chat platform when it is on one, such as a Slack thread (channels.post_event).
    Returns whether it was written. Never raises. Blocking."""
    written = write_event(found, event)
    if written:
        from .channels import post_event
        ok, detail = post_event(found, event)
        if not ok and detail:
            logger.warning("Hand-over %s: not posted to its channel: %s", found.get("id"), detail)
            note_undelivered(found["id"], event["id"], detail)
    return written

