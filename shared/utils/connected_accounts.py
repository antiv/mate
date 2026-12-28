"""
Accounts people connect to an agent's MCP servers (#672, 1.2): the server's settings, the
sign-in, and every way a connection ends. documents/design/tools-as-the-user.md; where the
tokens are kept is account_connections.py.

A server of mcp_servers_config with "auth" is one each person signs in to:

    {"url": "https://calendar.example.com/mcp", "auth": {"type": "oauth"}}

auth may also have scopes (a list), without_asking (the names of tools that run without
asking the person first, account_tools.asks_first) and, for a client registered by hand,
issuer, client_id and client_secret.

A connection may be used only while the server is in the agent's tree, at the same address
and in the same workspace, and the person may be there: usable_server() asks at every use.
end_unusable() ends those that may not, after a change and once an hour.

Ending has two steps, so that it survives a restart and no transaction waits for another
company's server: end() makes the row an "ended" one, in the caller's transaction, which
nothing finds as a connection any more; revoke_ended() then revokes the tokens at the
service, writes the audit entry and deletes the row.
"""

import asyncio
import hashlib
import json
import logging
import threading
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

import httpx2
from mcp.client.oauth import (
    AuthContext, InMemoryOAuthStore, OAuthApp, OAuthError, OAuthStore, RegisteredClient, ServerSettings,
    StoredTokens, StoreKey, issuer_hash,
)
from sqlalchemy.orm import Session

from . import sandbox
from .account_connections import (
    TOKENS, ConnectionsUnavailable, DatabaseOAuthStore, _now, _session, account_of, agent_of,
)
from .config_secrets import ENV_PLACEHOLDER
from .models import AccountConnection, AgentConfig, User
from .settings import auth_username
from .tools.mcp_tools import has_auth
from .utils import resolve_env_placeholders

logger = logging.getLogger(__name__)

PASS_SECONDS = 3600
CLIENT_METADATA_PATH = "/auth/mcp/client.json"
CALLBACK_PATH = "/auth/mcp/{issuer_hash}/callback"

# Rows of account_connections besides the SDK's: the secret of a client registered by hand,
# kept to revoke with after the server left the agent's settings; and what is being ended
CLIENT = "client"
ENDED = "ended"
ENDED_KEPT = timedelta(days=1)

# Why a connection ended, in the audit log
DISCONNECTED = "disconnected"
DISCONNECTED_BY_ADMIN = "disconnected_by_admin"
AGENT_DELETED = "agent_deleted"
AGENT_MOVED = "agent_moved"
SERVER_REMOVED = "server_removed"
PERSON_LEFT = "person_left"
REPLACED = "replaced"

_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_AUTH_FIELDS = {"type", "scopes", "without_asking", "issuer", "client_id", "client_secret"}


# ── Settings ──────────────────────────────────────────────────────────────

def server_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Server:
    """One of an agent tree's servers that people sign in to."""
    name: str
    agent_name: str  # whose settings it is in: the root agent or one below it
    url: str
    auth: Dict[str, Any]

    @property
    def id(self) -> str:
        """Names the server in a link; two agents of a tree may call theirs the same."""
        return server_id(self.url)

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc


def _signed_in_to(server: Any) -> bool:
    return isinstance(server, dict) and has_auth(server)


def https_or_loopback(url: Any) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and bool(parts.hostname) or (
            parts.scheme == "http" and parts.hostname in _LOOPBACK)
    except (AttributeError, TypeError, ValueError):
        return False


def _parsed(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _entries(mcp_servers_config: Any) -> Dict[str, Any]:
    config = _parsed(mcp_servers_config)
    servers = config.get("mcpServers") if isinstance(config, dict) else None
    return servers if isinstance(servers, dict) else {}


def server_error(server: Dict[str, Any]) -> Optional[str]:
    """What is wrong with the settings of a server with auth, or None."""
    auth = server["auth"]
    url = server.get("url")
    if not isinstance(auth, dict) or auth.get("type") != "oauth":
        return 'auth must be {"type": "oauth"}'
    if unknown := sorted(set(auth) - _AUTH_FIELDS):
        return f"auth has no field {', '.join(unknown)}"
    if server.get("command"):
        return "auth is for a server with a url, not for a command"
    if not https_or_loopback(url):
        return "auth needs a url with https"
    if "@" in urlsplit(url).netloc:
        # The page where people connect shows the host, and this would lead with another's name
        return "with auth the url can't hold a user name or password"
    if ENV_PLACEHOLDER.search(url):
        return "with auth the url can't hold a ${VAR}: a person's connection belongs to the exact address"
    headers = _parsed(server.get("headers"))
    if isinstance(headers, dict) and any(str(name).lower() == "authorization" for name in headers):
        return "auth and an Authorization header can't be used together: with auth, each person's own token is sent"
    scopes = auth.get("scopes")
    if scopes is not None and not (isinstance(scopes, list) and all(
            isinstance(s, str) and s and not any(c.isspace() for c in s) for s in scopes)):
        return "auth.scopes must be a list of scopes"
    unasked = auth.get("without_asking")
    if unasked is not None and not (isinstance(unasked, list) and all(isinstance(t, str) and t for t in unasked)):
        return "auth.without_asking must be a list of tool names"
    if any(auth.get(field) for field in ("issuer", "client_id", "client_secret")):
        if not (isinstance(auth.get("issuer"), str) and isinstance(auth.get("client_id"), str)
                and auth["issuer"] and auth["client_id"]):
            return "a client registered by hand needs both auth.issuer and auth.client_id"
        if not https_or_loopback(auth["issuer"]):
            return "auth.issuer must be an https address"
        if not isinstance(auth.get("client_secret") or "", str):
            return "auth.client_secret must be a text"
    return None


def settings_errors(mcp_servers_config: Any) -> List[str]:
    """What is wrong with the auth of an agent's MCP servers, for whoever saves them."""
    found = ((name, server_error(server)) for name, server in _entries(mcp_servers_config).items()
             if _signed_in_to(server))
    return [f"MCP server {name}: {error}" for name, error in found if error]


def newly_unasked(mcp_servers_config: Any, before: Any) -> List[str]:
    """The tools that run without asking in these settings and didn't in the earlier ones."""
    def unasked(config: Any) -> set:
        return {(server.get("url"), tool) for server in _entries(config).values()
                if _signed_in_to(server) and isinstance(server["auth"], dict)
                for tool in server["auth"].get("without_asking") or ()}
    return sorted({tool for _, tool in unasked(mcp_servers_config) - unasked(before)})


def _resolved(auth: Dict[str, Any]) -> Dict[str, Any]:
    """auth with its ${VAR} references read; OAuthError when one isn't set."""
    resolved, missing = resolve_env_placeholders(auth)
    if missing:
        raise OAuthError(f"{', '.join(sorted(missing))} is not set in the server's environment",
                         reason="invalid_settings")
    return resolved


def oauth_settings(auth: Dict[str, Any]) -> ServerSettings:
    """The SDK's settings for a server's auth."""
    auth = _resolved(auth)
    client = None
    params: Dict[str, Optional[str]] = {}
    if auth.get("client_id"):
        client = RegisteredClient(issuer=auth["issuer"], client_id=auth["client_id"],
                                  client_secret=auth.get("client_secret") or None)
        if urlsplit(auth["issuer"]).hostname == "accounts.google.com":
            # Google gives a refresh token only when asked this way; without one the
            # connection would end after an hour
            params = {"access_type": "offline", "prompt": "consent"}
    return ServerSettings(client=client, scopes=auth.get("scopes"), authorization_params=params)


# ── Whose, and where ──────────────────────────────────────────────────────

def _tree(session: Session, agent: AgentConfig) -> List[AgentConfig]:
    """The agent and those below it in its workspace, the agent first. A graph's nodes are
    below it too, also those it isn't the parent of."""
    from .agent_move import agent_tree
    from .workspaces import config_workspace, graph_node_names, in_projects_of
    everyone = session.query(AgentConfig).filter(
        *in_projects_of(AgentConfig.project_id, config_workspace(session, agent.id))).all()
    by_name = {a.name: a for a in everyone}
    found: Dict[str, AgentConfig] = {}
    todo = [agent.name]
    while todo:
        for name in agent_tree(everyone, todo.pop(0)):
            if name in by_name and name not in found:
                found[name] = by_name[name]
                if by_name[name].type == "graph":
                    todo += [n for n in graph_node_names(by_name[name].planner_config) if n in by_name]
    return list(found.values())


def servers_of(session: Session, agent_config_id: int) -> List[Server]:
    """The servers people sign in to, of the agent and those below it. Where two agents have
    the same address, the settings nearer the root count."""
    agent = session.get(AgentConfig, agent_config_id)
    found: Dict[str, Server] = {}
    for member in _tree(session, agent) if agent is not None else []:
        for name, server in _entries(member.mcp_servers_config).items():
            if _signed_in_to(server) and server_error(server) is None:
                found.setdefault(server["url"], Server(name, member.name, server["url"], server["auth"]))
    return list(found.values())


def runs_code(session: Session, agent_config_id: int) -> bool:
    """Whether an agent of the tree runs code on the server: that code can read
    MATE_SECRET_KEY, and with it everyone's accounts, so the tree gets none. Code in the
    sandbox can't."""
    agent = session.get(AgentConfig, agent_config_id)
    return any(sandbox.run_in(member.tool_config) == sandbox.SERVER
               for member in (_tree(session, agent) if agent is not None else []))


def _is_there(session: Session, user_id: str, workspace_id: Optional[int]) -> bool:
    """Whether the person still has an account, and a place in the workspace. A suspended
    workspace opens again, so its people are still there."""
    from .workspaces import member_role
    if user_id == auth_username():
        return True
    user = session.query(User).filter(User.user_id == user_id).first()
    return user is not None and ("admin" in user.get_roles()
                                 or member_role(session, workspace_id, user_id) is not None)


def may_use_agent(session: Session, user_id: str, agent: AgentConfig) -> bool:
    """Whether the person may talk to the agent."""
    from .workspaces import caller_access, config_workspace, roles_allow
    if agent.disabled:
        return False
    if user_id == auth_username():
        return True
    user = session.query(User).filter(User.user_id == user_id).first()
    return user is not None and roles_allow(
        caller_access(session, user, config_workspace(session, agent.id)), agent.allowed_for_roles)


def usable_server(user_id: str, agent_config_id: int, url: str) -> Server:
    """The server a person's connection is for; ConnectionsUnavailable when it may not be used."""
    with _session() as session:
        agent = session.get(AgentConfig, agent_config_id)
        server = next((s for s in servers_of(session, agent_config_id) if s.url == url), None)
        if agent is None or server is None:
            raise ConnectionsUnavailable("The agent no longer has this server")
        if not may_use_agent(session, user_id, agent):
            raise ConnectionsUnavailable("The person can't use this agent")
        if runs_code(session, agent_config_id):
            raise ConnectionsUnavailable("An agent that runs code on the server can't act in people's accounts")
        return server


# ── Signing in ────────────────────────────────────────────────────────────

def _http_client(allow_internal: bool) -> httpx2.AsyncClient:
    """Discovery and token requests go where the MCP server says: to checked addresses only."""
    from .outbound import pinned_async_client
    return pinned_async_client(allow_internal)


def _oauth_app(store: OAuthStore, server_settings: Any, http_client: Callable[[], httpx2.AsyncClient],
               base: Optional[str] = None) -> OAuthApp:
    """The SDK's client. base is MATE's own address, needed to sign in and not to use, refresh
    or revoke; without https, no server can read MATE's description of itself there."""
    return OAuthApp(
        "MATE", store=store, server_settings=server_settings,
        redirect_uri=base + CALLBACK_PATH if base else None,
        client_metadata_url=base + CLIENT_METADATA_PATH if base and base.startswith("https://") else None,
        http_client_factory=http_client)


def _client_for(workspace_id: Optional[int]) -> Callable[[], httpx2.AsyncClient]:
    from .outbound import internal_allowed
    allow_internal = internal_allowed(workspace_id)
    return lambda: _http_client(allow_internal)


def connections_app(base: Optional[str] = None) -> OAuthApp:
    """The client for the servers in agents' settings, on MATE's store. Make one for each
    agent it is used with: the addresses it may reach are those of the agent's workspace.

    The SDK asks for the settings before every request, so what may no longer be used stops
    working at once."""
    allow_internal = False

    async def settings(context: AuthContext) -> ServerSettings:
        nonlocal allow_internal
        agent_config_id = agent_of(context.account)
        server = await asyncio.to_thread(usable_server, context.user_id, agent_config_id, context.server_url)
        allow_internal = await asyncio.to_thread(_internal_allowed, agent_config_id)
        return oauth_settings(server.auth)

    return _oauth_app(DatabaseOAuthStore(), settings, lambda: _http_client(allow_internal), base)


def _internal_allowed(agent_config_id: int) -> bool:
    from .outbound import internal_allowed
    from .workspaces import config_workspace
    with _session() as session:
        return internal_allowed(config_workspace(session, agent_config_id))


def client_metadata(base: str) -> Dict[str, Any]:
    """MATE's Client ID Metadata Document: its address is the client id."""
    return {"client_id": base + CLIENT_METADATA_PATH, "client_name": "MATE", "client_uri": base,
            "redirect_uris": [base + CALLBACK_PATH.replace("{issuer_hash}", "cimd")],
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": "none"}


async def check(server: Dict[str, Any], workspace_id: int, base: Optional[str]) -> Dict[str, Any]:
    """What the agent editor's Check says of a server with auth: who people will sign in to and
    how MATE identifies itself there. Signs nobody in and registers nothing. "problem" says
    why nobody could sign in."""
    answer: Dict[str, Any] = {"issuer": None, "identifies": None, "redirect_uri": None, "scopes": [],
                              "problem": server_error(server)}
    if answer["problem"]:
        return answer
    try:
        settings = oauth_settings(server["auth"])
        app = _oauth_app(InMemoryOAuthStore(), {server["url"]: settings}, _client_for(workspace_id), base)
        found = await app.auth(server["url"], user_id="check").discover()
    except OAuthError as error:
        answer["problem"] = f"The server's sign-in couldn't be read: {error}"
        return answer
    login = found.authorization_server
    answer.update(issuer=login.issuer, scopes=list(settings.scopes if settings.scopes is not None else found.scopes))
    callback = base + CALLBACK_PATH.replace("{issuer_hash}", issuer_hash(login.issuer)) if base else None
    if settings.client:
        answer.update(identifies="client", redirect_uri=callback)
    elif (base and base.startswith("https://") and login.client_id_metadata_document_supported
            and login.authorization_response_iss_parameter_supported):
        answer["identifies"] = "metadata_document"
    elif login.registration_endpoint:
        answer["identifies"] = "dynamic"
    else:
        answer.update(redirect_uri=callback, problem=(
            "This service wants MATE registered by hand. Register an OAuth app there with the callback "
            "address, and put its issuer, client_id and client_secret in auth."))
    if base is None:
        answer["problem"] = "Set MATE_PUBLIC_URL to MATE's https address: the service sends people back there."
    elif "S256" not in login.code_challenge_methods_supported:
        answer["problem"] = "The service doesn't say it supports PKCE with S256, so MATE won't sign people in there."
    return answer


def remember_client(user_id: str, agent_config_id: int, server: Server) -> None:
    """Keeps the client registered by hand beside a new connection, to revoke it with."""
    client = oauth_settings(server.auth).client
    with _session() as session:
        tokens = _tokens_row(session, user_id, agent_config_id, server.url)
        if tokens is None:
            return
        session.query(AccountConnection).filter(
            AccountConnection.store_key == _client_key(tokens)).delete(synchronize_session=False)
        if client is not None and client.client_secret:
            session.add(AccountConnection(
                store_key=_client_key(tokens), kind=CLIENT, user_id=user_id, workspace_id=tokens.workspace_id,
                agent_config_id=agent_config_id, server_url=server.url, value=client.model_dump_json(),
                revision=uuid.uuid4().hex))
        session.commit()


def _client_key(tokens: AccountConnection) -> str:
    return f"client/{hashlib.sha256(tokens.store_key.encode()).hexdigest()}"


def _tokens_row(session: Session, user_id: str, agent_config_id: int, url: str) -> Optional[AccountConnection]:
    key = StoreKey(kind=TOKENS, context=AuthContext(
        server_url=url, user_id=user_id, account=account_of(agent_config_id)))
    return session.query(AccountConnection).filter(AccountConnection.store_key == str(key)).first()


# ── What is connected ─────────────────────────────────────────────────────

def _status(row: AccountConnection) -> Tuple[str, List[str]]:
    """("connected" or "expired", the rights granted) of a connection's row."""
    try:
        status = StoredTokens.model_validate_json(row.value or "").status
    except ValueError:  # made with another MATE_SECRET_KEY
        return "expired", []
    return "connected" if status.state == "authorized" else "expired", list(status.scopes)


def _has_tokens(row: AccountConnection) -> bool:
    try:
        return StoredTokens.model_validate_json(row.value or "").tokens is not None
    except ValueError:
        return True


def connections_of(user_id: str, agent_name: Optional[str] = None) -> List[Dict[str, Any]]:
    """The person's connections, in every workspace; with agent_name, to that agent."""
    from .models import Workspace
    with _session() as session:
        rows = session.query(AccountConnection).filter(
            AccountConnection.user_id == user_id, AccountConnection.kind == TOKENS).order_by(
            AccountConnection.created_at.desc(), AccountConnection.id.desc()).all()
        found = []
        for row in rows:
            if not _has_tokens(row):
                continue
            agent = session.get(AgentConfig, row.agent_config_id)
            if agent_name is not None and (agent is None or agent.name != agent_name):
                continue
            workspace = session.get(Workspace, row.workspace_id)
            state, scopes = _status(row)
            found.append({
                "id": row.id, "agent": agent.name if agent else None,
                "workspace": workspace.name if workspace else None,
                "server_id": server_id(row.server_url),
                "host": urlsplit(row.server_url).netloc, "url": row.server_url, "status": state, "scopes": scopes,
                "created_at": row.created_at.isoformat(),
                "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None})
        return found


def people_connected(agent_config_id: int) -> Dict[str, int]:
    """{server address: how many people have an account connected} for the agent."""
    counts: Dict[str, int] = {}
    with _session() as session:
        for row in session.query(AccountConnection).filter(
                AccountConnection.agent_config_id == agent_config_id, AccountConnection.kind == TOKENS):
            if _has_tokens(row):
                counts[row.server_url] = counts.get(row.server_url, 0) + 1
    return counts


# ── Ending ────────────────────────────────────────────────────────────────

def end(session: Session, rows: Sequence[AccountConnection], reason: str, actor: str = "system") -> List[int]:
    """Ends connections in the caller's transaction; revoke_ended() does the rest once it is
    committed. Returns the ids of the ended rows. Does not commit."""
    for row in rows:
        agent = session.get(AgentConfig, row.agent_config_id)
        key = _client_key(row)
        client = session.query(AccountConnection).filter(AccountConnection.store_key == key).first()
        row.value = json.dumps({"tokens": row.value, "client": client.value if client else None,
                                "reason": reason, "actor": actor, "agent": agent.name if agent else None,
                                "project_id": agent.project_id if agent else None})
        row.kind, row.store_key = ENDED, f"{ENDED}/{uuid.uuid4().hex}"
        row.revision, row.expires_at = uuid.uuid4().hex, _now() + ENDED_KEPT
        if client is not None:
            session.delete(client)
    session.flush()
    return [row.id for row in rows]


def end_of_agents(session: Session, agent_config_ids: Iterable[int]) -> int:
    """Ends every connection of agents that are being deleted, in the caller's transaction. A
    new agent may get the row id of a deleted one, so none may be left under it."""
    ids = list(agent_config_ids)
    if not ids:
        return 0
    rows = session.query(AccountConnection).filter(
        AccountConnection.agent_config_id.in_(ids), AccountConnection.kind == TOKENS).all()
    end(session, rows, AGENT_DELETED)
    session.query(AccountConnection).filter(
        AccountConnection.agent_config_id.in_(ids), AccountConnection.kind != ENDED).delete(
        synchronize_session=False)
    return len(rows)


def disconnect(user_id: str, connection_id: int) -> Optional[bool]:
    """Ends one of the person's own connections. Whether the service confirmed that the token is
    revoked; None when there is no such connection. Waits for the service."""
    with _session() as session:
        row = session.query(AccountConnection).filter(
            AccountConnection.id == connection_id, AccountConnection.user_id == user_id,
            AccountConnection.kind == TOKENS).first()
        if row is None:
            return None
        end(session, [row], DISCONNECTED, actor=user_id)
        session.commit()
    return revoke_ended([connection_id]).get(connection_id, False)


def is_connected(user_id: str, agent_config_id: int, url: str) -> bool:
    """Whether the person has a connection there, also one whose sign-in has expired."""
    with _session() as session:
        row = _tokens_row(session, user_id, agent_config_id, url)
        return row is not None and _has_tokens(row)


def end_replaced(user_id: str, agent_config_id: int, url: str) -> None:
    """Ends the connection that the person is about to make anew. Before the service is asked
    and not after: some, Google among them, end everything the person allowed MATE when one
    token is revoked, the new one too. Waits for the service."""
    with _session() as session:
        row = _tokens_row(session, user_id, agent_config_id, url)
        if row is None:
            return
        ended = end(session, [row], REPLACED, actor=user_id)
        session.commit()
    revoke_ended(ended)


def disconnect_all(agent_config_id: int, actor: str) -> int:
    """An administrator ends every connection of an agent. The tokens are revoked afterwards."""
    with _session() as session:
        rows = session.query(AccountConnection).filter(
            AccountConnection.agent_config_id == agent_config_id, AccountConnection.kind == TOKENS).all()
        end(session, rows, DISCONNECTED_BY_ADMIN, actor=actor)
        session.commit()
    _revoke_later()
    return len(rows)


def _why_unusable(session: Session, row: AccountConnection, servers: Dict[int, List[str]]) -> Optional[str]:
    from .workspaces import config_workspace
    agent_id = row.agent_config_id
    workspace_id = config_workspace(session, agent_id)
    if workspace_id is None:
        return AGENT_DELETED
    if workspace_id != row.workspace_id:
        return AGENT_MOVED
    if agent_id not in servers:
        servers[agent_id] = [server.url for server in servers_of(session, agent_id)]
    if row.server_url not in servers[agent_id]:
        return SERVER_REMOVED
    return None if _is_there(session, row.user_id, workspace_id) else PERSON_LEFT


def end_unusable() -> int:
    """Ends the connections whose agent, server or person is no longer there."""
    with _session() as session:
        rows = session.query(AccountConnection).filter(AccountConnection.kind == TOKENS).all()
        servers: Dict[int, List[str]] = {}
        ended = 0
        for row in rows:
            reason = _why_unusable(session, row, servers)
            if reason:
                ended += len(end(session, [row], reason))
        session.commit()
        return ended


def after_change() -> None:
    """To call when an agent, a member or a user was changed or deleted, after the commit:
    ends what the change left unusable. Never raises; the hourly pass catches what it missed."""
    try:
        end_unusable()
        _revoke_later()
    except Exception as e:
        logger.error("Connected accounts not checked after a change: %s", e)


def run_pass() -> None:
    """The hourly job."""
    try:
        end_unusable()
        revoke_ended()
    except Exception as e:
        logger.error("Connected accounts not checked: %s", e)


def _revoke_later() -> None:
    """revoke_ended() in a thread of its own, if there is anything to revoke."""
    with _session() as session:
        if session.query(AccountConnection.id).filter(AccountConnection.kind == ENDED).first() is None:
            return
    threading.Thread(target=revoke_ended, name="revoke-connections", daemon=True).start()


def revoke_ended(ids: Optional[List[int]] = None) -> Dict[int, bool]:
    """Revokes the tokens of ended connections, all or these, at their services. {row id: whether
    the service confirmed}. A service that can't is asked once: the token is gone from here."""
    with _session() as session:
        query = session.query(AccountConnection).filter(AccountConnection.kind == ENDED)
        if ids is not None:
            query = query.filter(AccountConnection.id.in_(ids))
        rows = [(row.id, row.user_id, row.workspace_id, row.server_url, row.value) for row in query]
    done: Dict[int, bool] = {}
    for row_id, user_id, workspace_id, url, value in rows:
        ended = json.loads(value) if value else {}
        try:
            done[row_id] = asyncio.run(_revoke(ended, workspace_id))
        except Exception as e:
            logger.warning("A connection to %s was ended here but not revoked there: %s",
                           urlsplit(url).netloc, type(e).__name__)
            done[row_id] = False
        with _session() as session:
            first = session.query(AccountConnection).filter(AccountConnection.id == row_id).delete(
                synchronize_session=False)
            session.commit()
        if first:  # and no other process has done it
            _audit_end(ended, user_id, workspace_id, url, done[row_id])
    return done


async def _revoke(ended: Dict[str, Any], workspace_id: Optional[int]) -> bool:
    if not ended.get("tokens"):
        return False
    stored = StoredTokens.model_validate_json(ended["tokens"])
    client = RegisteredClient.model_validate_json(ended["client"]) if ended.get("client") else None
    store = InMemoryOAuthStore()
    await store.compare_and_set(StoreKey(kind=TOKENS, context=stored.context), None, ended["tokens"], None)
    app = _oauth_app(store, {stored.context.server_url: ServerSettings(client=client)}, _client_for(workspace_id))
    return await app.auth(stored.context.server_url, user_id=stored.context.user_id,
                          account=stored.context.account).delete_tokens()


def _audit_end(ended: Dict[str, Any], user_id: str, workspace_id: Optional[int], url: str, revoked: bool) -> None:
    from . import audit_service
    audit_service.log(ended.get("actor") or "system", audit_service.ACTION_ACCOUNT_DISCONNECT,
                      audit_service.RESOURCE_AGENT, resource_id=ended.get("agent"),
                      details={"user_id": user_id, "server": urlsplit(url).netloc,
                               "reason": ended.get("reason"), "revoked": revoked},
                      project_id=ended.get("project_id"), workspace_id=workspace_id)
