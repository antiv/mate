"""
Keys for client apps (#649, part 1; V080): an app calls the workspace's agents on /v1
with a key that may be inside the app, where anyone can take it out.

A client app belongs to a workspace and names the agents it may call (client_app_agents),
each a root agent exposed as a model. It has any number of keys (client_app_keys), so a
new version ships a new key while the versions already installed keep theirs. A key
opens /v1/models and /v1/chat/completions only (server/pat_auth.get_api_caller); every
other route reads it as an unknown token.

An app isn't a person. A run it asks for has a user of its own:

- client_app_<app id>_<tag> for a user the app names (`user`, X-MATE-End-User), the tag
  being the digest of their end-user tag (end_users.py), so two of them never share a
  session, a memory or a stored sign-in;
- client_app_<app id>_anonymous when the app names none. Such a request gets a session
  of its own, unless the app names the conversation (X-MATE-Conversation-Id): in an app
  with many users, two who open with the same words would otherwise share one.

These users hold the role client_app and no other, so an agent, or a sub-agent, answers
an app only when its allowed_for_roles has client_app. An agent that an app reaches
never gets the code executor (ToolFactory.code_executor_allowed).
"""

import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Set

from sqlalchemy.orm import Session

from .database_client import get_database_client
from .models import AgentConfig, ClientApp, ClientAppAgent, ClientAppKey, Project

logger = logging.getLogger(__name__)

KEY_PREFIX = "mate_app_"
# What is kept of a key to tell it by: the prefix and 6 characters more
SHOWN_CHARS = len(KEY_PREFIX) + 6
ROLE = "client_app"
# last_used_at is written at most this often for a key
USED_RECORD_SECONDS = 60


class AppCaller(NamedTuple):
    """The client app a key belongs to."""
    app_id: int
    workspace_id: int
    agents: FrozenSet[str]


def user_prefix(app_id: int) -> str:
    """What every user id of the app's runs starts with."""
    return f"{app_owner(app_id)}_"


def app_owner(app_id: int) -> str:
    """The app as the caller its users' tags are keyed with, and via_id of their memories."""
    return f"client_app_{app_id}"


def run_user(app_id: int, end_user: Optional[str]) -> Optional[str]:
    """The user id of a run for the user the app names, or None when it names none, or
    the end-user key can't be read. Blocking: the key is read from the database once."""
    from .end_users import tag
    named = tag(end_user, app_owner(app_id), None, None)
    return f"{user_prefix(app_id)}{named.split(':', 1)[1]}" if named else None


def anonymous_user(app_id: int) -> str:
    return f"{user_prefix(app_id)}anonymous"


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_key(session: Session, app_id: int, name: str, created_by: str) -> tuple:
    """A new key for the app: (its row, the key itself, which is kept nowhere). Does not
    commit."""
    key = f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"
    row = ClientAppKey(app_id=app_id, name=name, key_hash=hash_key(key), key_prefix=key[:SHOWN_CHARS],
                       created_by=created_by)
    session.add(row)
    return row, key


def app_of_key(key: str) -> Optional[AppCaller]:
    """The app a key belongs to, or None when it is no key, or its workspace is closed or
    suspended. Notes that the key was used. Raises RuntimeError without a database.
    Blocking."""
    from .workspaces import workspace_is_open
    session = get_database_client().get_session()
    if not session:
        raise RuntimeError("Database unavailable")
    try:
        found = session.query(ClientAppKey, ClientApp).join(
            ClientApp, ClientApp.id == ClientAppKey.app_id).filter(
            ClientAppKey.key_hash == hash_key(key)).first()
        if found is None:
            return None
        row, app = found
        if not workspace_is_open(session, app.workspace_id):
            return None
        caller = AppCaller(app.id, app.workspace_id, frozenset(
            name for (name,) in session.query(ClientAppAgent.agent_name).filter(
                ClientAppAgent.app_id == app.id)))
        _note_used(session, row)
        return caller
    finally:
        session.close()


def _note_used(session: Session, row: ClientAppKey) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if row.last_used_at and row.last_used_at > now - timedelta(seconds=USED_RECORD_SECONDS):
        return
    try:
        row.last_used_at = now
        session.commit()
    except Exception as e:
        session.rollback()
        logger.warning("Could not record the use of an app key: %s", e)


def lets_apps_in(allowed_for_roles: Optional[str]) -> bool:
    """Whether an agent with these allowed_for_roles answers a client app."""
    from .workspaces import roles_allow
    return roles_allow((False, [ROLE]), allowed_for_roles)


def reached_by_app(session: Session, agent_name: str) -> bool:
    """Whether a client app may call this agent or an agent above it."""
    from .workspaces import agents_above
    return session.query(ClientAppAgent.id).filter(
        ClientAppAgent.agent_name.in_(agents_above(session, agent_name))).first() is not None


def _reached_from(session: Session, root: str, workspace_id: int) -> List[AgentConfig]:
    """The active agents a call to the root can reach: its tree, and the nodes of the
    tree's graphs with theirs. The other way round from workspaces.agents_above."""
    from .token_usage_service import _agent_tree
    from .workspaces import graph_node_names, in_projects_of
    names: Set[str] = set()
    todo = {root}
    while todo:
        new = {name for start in todo for name in _agent_tree(session, start)} - names
        names |= new
        todo = {node for (config,) in session.query(AgentConfig.planner_config).filter(
            AgentConfig.name.in_(new), AgentConfig.type == "graph")
            for node in graph_node_names(config)} - names
    return session.query(AgentConfig).filter(
        AgentConfig.name.in_(names), AgentConfig.disabled.is_(False),
        *in_projects_of(AgentConfig.project_id, workspace_id)).order_by(AgentConfig.name).all()


def _runs_code(agent: AgentConfig) -> bool:
    try:
        tools = json.loads(agent.tool_config) if agent.tool_config else {}
    except (TypeError, ValueError):
        return False
    return isinstance(tools, dict) and tools.get("code_executor") not in (None, False)


def callable_agents(session: Session, workspace_id: int) -> List[Dict[str, Any]]:
    """The workspace's agents an app may be given: active root agents exposed as a model,
    each with its project and, of its tree, the agents that run code (which bar it) and
    those that don't let apps in (whose part of the work an app would be refused)."""
    rows = session.query(AgentConfig, Project.name).join(Project, Project.id == AgentConfig.project_id).filter(
        Project.workspace_id == workspace_id, AgentConfig.disabled.is_(False),
        AgentConfig.expose_as_model.is_(True)).order_by(AgentConfig.name).all()
    found = []
    for agent, project in rows:
        if agent.get_parent_agents():
            continue
        tree = _reached_from(session, agent.name, workspace_id)
        found.append({
            "name": agent.name, "project": project,
            "runs_code": [a.name for a in tree if _runs_code(a)],
            "closed_to_apps": [a.name for a in tree if not lets_apps_in(a.allowed_for_roles)],
        })
    return found


def set_agents(session: Session, app: ClientApp, names: Iterable[str]) -> None:
    """The agents the app may call, in place of those it had. Does not commit."""
    session.query(ClientAppAgent).filter(ClientAppAgent.app_id == app.id).delete(synchronize_session=False)
    session.add_all([ClientAppAgent(app_id=app.id, agent_name=name) for name in sorted(set(names))])


def delete_app(session: Session, app: ClientApp) -> None:
    """The app with its keys, its limit and what agents remember of its users. Does not
    commit."""
    from .models import RateLimitConfig
    from .person_memory import delete_of_client_app
    for model in (ClientAppKey, ClientAppAgent):
        session.query(model).filter(model.app_id == app.id).delete(synchronize_session=False)
    session.query(RateLimitConfig).filter(
        RateLimitConfig.scope == "app", RateLimitConfig.scope_id == str(app.id)).delete(synchronize_session=False)
    delete_of_client_app(session, app_owner(app.id))
    session.delete(app)
