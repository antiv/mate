"""
The tools of MCP servers that people sign in to (#672, 1.3), run in the account of the
person a run has (person_stamp.current). Both runtimes use this module: tools/account_toolset.py
on ADK, langgraph/account_tools.py on LangGraph.

- A connected account: the server's tools, listed with that person's token. The list may
  differ per person, so it is kept per connection, for LIST_SECONDS, and never shared. A
  tool the server doesn't mark readOnlyHint asks before each call (asks_first).
- No connection, one whose sign-in expired, or one with too few rights: a single tool,
  connect_<server>, which answers with the link to connect the account (connect_answer).
- No person (a widget's visitor, a trigger, /v1): no tools, nothing is sent to the server,
  and a line in the instruction says why (note).

Every request is checked anew: the SDK asks connected_accounts.usable_server for the
settings first. All addresses are reached through outbound.pinned_async_client.
"""

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, AsyncIterator, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import httpx2
from mcp import ClientSession, types
from mcp.client.oauth import AuthorizationRequiredError, OAuthError
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

from . import connected_accounts
from .account_connections import ConnectionsUnavailable, _now, _session, account_of
from .models import AccountConnection, AgentConfig
from .person_stamp import Person
from .tools.mcp_tools import _parse_json_field, _resolve_env, for_model

logger = logging.getLogger(__name__)

LIST_SECONDS = 300
# A server that didn't answer is asked again after this
FAILED_SECONDS = 30
_LISTS_KEPT = 256
_MAX_PAGES = 100
USED_RECORD = timedelta(minutes=1)

CONNECT_KEY = "mate_connect"
NOT_CONNECTED = "not_connected"
EXPIRED = "expired"
MORE_RIGHTS = "more_rights"


@dataclass(frozen=True)
class AccountServer:
    """One of an agent's own servers with auth, as its settings have it."""
    name: str
    agent_name: str
    url: str
    headers: Dict[str, str] = field(default_factory=dict, hash=False)
    sse: bool = False
    timeout: float = 60
    connect_timeout: float = 5
    without_asking: Tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return connected_accounts.Server(self.name, self.agent_name, self.url, {}).id

    @property
    def host(self) -> str:
        return connected_accounts.Server(self.name, self.agent_name, self.url, {}).host

    @property
    def connect_tool(self) -> str:
        return f"connect_{re.sub(r'[^A-Za-z0-9_]', '_', self.name)}"[:64]

    @property
    def account(self) -> Dict[str, str]:
        """Whose service a call that asks goes to (approval_rules.ask_detail)."""
        return {"host": self.host, "server_id": self.id}


@dataclass(frozen=True)
class Found:
    """What a person's run has of a server: its tools, or the answer of the connect tool, or
    why neither (a problem, for the agent's instruction)."""
    server: AccountServer
    tools: Tuple[types.Tool, ...] = ()
    connect: Optional[Dict[str, Any]] = None
    problem: Optional[str] = None


def names_in(mcp_servers_config: Any) -> List[str]:
    """The names of the servers with auth in an agent's settings."""
    return [name for name, server in connected_accounts._entries(mcp_servers_config).items()
            if connected_accounts._signed_in_to(server)]


def servers_in(mcp_servers_config: Any, agent_name: str) -> List[AccountServer]:
    """The servers with auth in an agent's settings. One whose settings are wrong, or name a
    ${VAR} that isn't set, is left out with a log line, as other servers are."""
    found = []
    for name, server in connected_accounts._entries(mcp_servers_config).items():
        if not connected_accounts._signed_in_to(server):
            continue
        error = connected_accounts.server_error(server)
        if error:
            logger.error("MCP server '%s' of agent '%s' left out: %s", name, agent_name, error)
            continue
        headers = _parse_json_field(server.get("headers", {}), "headers", name, agent_name) or {}
        resolved = _resolve_env({"headers": headers}, name, agent_name)
        if resolved is None:
            continue
        found.append(AccountServer(
            name=name, agent_name=agent_name, url=server["url"], headers=resolved["headers"],
            sse=(server.get("transport") or server.get("type")) == "sse",
            timeout=float(server.get("timeout", 60)), connect_timeout=float(server.get("connect_timeout", 5)),
            without_asking=tuple(server["auth"].get("without_asking") or ())))
    return found


def asks_first(server: AccountServer, tool: types.Tool) -> bool:
    """Whether each call of the tool asks before it runs: what an agent reads in a mailbox may
    tell it to send mail. Not one that only reads, by the server's word, nor one an
    administrator named in the server's without_asking."""
    only_reads = bool(tool.annotations and tool.annotations.read_only_hint)
    return not only_reads and tool.name not in server.without_asking


# ── The person's connection ───────────────────────────────────────────────

@dataclass(frozen=True)
class _Connection:
    agent_id: int
    row_id: Optional[int]  # None when there is none
    state: Optional[str]
    allow_internal: bool


def _connection(person: Person, url: str) -> _Connection:
    """The person's connection to a server of the agent they talk to. Raises
    ConnectionsUnavailable when it may not be used. Blocking."""
    with _session() as session:
        agent = session.query(AgentConfig.id).filter(AgentConfig.name == person.app_name).first()
    if agent is None:
        raise ConnectionsUnavailable("The agent has no settings in the database")
    connected_accounts.usable_server(person.user_id, agent.id, url)
    allow_internal = connected_accounts._internal_allowed(agent.id)
    with _session() as session:
        row = connected_accounts._tokens_row(session, person.user_id, agent.id, url)
        if row is None or not connected_accounts._has_tokens(row):
            return _Connection(agent.id, None, None, allow_internal)
        return _Connection(agent.id, row.id, connected_accounts._status(row)[0], allow_internal)


def _used(row_id: Optional[int]) -> None:
    """Notes that the connection was used, at most once a minute. Blocking."""
    now = _now()
    with _session() as session:
        session.query(AccountConnection).filter(
            AccountConnection.id == row_id,
            (AccountConnection.last_used_at.is_(None)) | (AccountConnection.last_used_at < now - USED_RECORD),
        ).update({"last_used_at": now}, synchronize_session=False)
        session.commit()


def _http_client(allow_internal: bool, timeout: Any) -> httpx2.AsyncClient:
    from .outbound import pinned_async_client
    return pinned_async_client(allow_internal, timeout)


@asynccontextmanager
async def _open(person: Person, server: AccountServer, connection: _Connection) -> AsyncIterator[ClientSession]:
    """An initialized session with the server, in the person's account."""
    auth = connected_accounts.connections_app().auth(
        server.url, user_id=person.user_id, account=account_of(connection.agent_id))

    def client(headers: Optional[Dict[str, str]] = None, timeout: Any = None, auth: Any = None) -> httpx2.AsyncClient:
        made = _http_client(connection.allow_internal, timeout)
        made.headers.update(headers or {})
        made.auth = auth
        return made

    if server.sse:
        streams = sse_client(server.url, headers=server.headers, timeout=server.connect_timeout,
                             sse_read_timeout=server.timeout, httpx_client_factory=client, auth=auth)
        async with streams as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            yield session
        return
    timeout = httpx2.Timeout(server.connect_timeout, read=server.timeout)
    async with client(server.headers, timeout, auth) as http:
        async with streamable_http_client(server.url, http_client=http) as (read, write), \
                ClientSession(read, write) as session:
            await session.initialize()
            yield session


def _cause(error: BaseException) -> BaseException:
    """The error inside the groups that the SDK's task groups wrap it in: the OAuth one if any."""
    if not isinstance(error, BaseExceptionGroup):
        return error
    causes = [_cause(e) for e in error.exceptions]
    return next((e for e in causes if isinstance(e, OAuthError)), causes[0])


# ── What a run has ────────────────────────────────────────────────────────

# (user, agent id, address, connection's row) → (until, what was found)
_lists: "OrderedDict[Tuple[Any, ...], Tuple[float, Found]]" = OrderedDict()


def _list_key(person: Person, server: AccountServer, connection: _Connection) -> Tuple[Any, ...]:
    return (person, server, connection.agent_id, connection.row_id)


async def find(person: Person, server: AccountServer) -> Found:
    """What the person's run has of the server. Never raises."""
    try:
        connection = await asyncio.to_thread(_connection, person, server.url)
    except (ConnectionsUnavailable, OAuthError) as e:
        logger.info("MCP server '%s' of agent '%s' not used: %s", server.name, server.agent_name, e)
        return Found(server, problem=str(e))
    except Exception as e:
        logger.error("MCP server '%s' of agent '%s' not used: %s", server.name, server.agent_name, e)
        return Found(server, problem="the connected accounts couldn't be read")
    if connection.state != "connected":
        return Found(server, connect=connect_answer(
            person, server, connection.agent_id, NOT_CONNECTED if connection.state is None else EXPIRED))
    key = _list_key(person, server, connection)
    kept = _lists.get(key)
    if kept is not None and kept[0] > time.monotonic():
        return kept[1]
    try:
        found = Found(server, tools=tuple(await _listed(person, server, connection)))
    except Exception as e:
        cause = _cause(e)
        if isinstance(cause, AuthorizationRequiredError):
            return Found(server, connect=await _connect_for(person, server, connection.agent_id, cause))
        logger.error("Tools of MCP server '%s' of agent '%s' not listed: %s", server.name, server.agent_name,
                     str(cause) or type(cause).__name__)
        found = Found(server, problem=f"{server.host} didn't answer")
    _lists[key] = (time.monotonic() + (FAILED_SECONDS if found.problem else LIST_SECONDS), found)
    _lists.move_to_end(key)
    while len(_lists) > _LISTS_KEPT:
        _lists.popitem(last=False)
    return found


async def _listed(person: Person, server: AccountServer, connection: _Connection) -> List[types.Tool]:
    tools: List[types.Tool] = []
    async with asyncio.timeout(server.timeout), _open(person, server, connection) as session:
        cursor: Optional[str] = None
        for _ in range(_MAX_PAGES):
            page = await session.list_tools(params=types.PaginatedRequestParams(cursor=cursor))
            tools.extend(tool for tool in page.tools if for_model(tool))
            cursor = page.next_cursor
            if not cursor:
                break
    await asyncio.to_thread(_used, connection.row_id)
    return tools


async def call(person: Person, server: AccountServer, tool: str,
               arguments: Dict[str, Any]) -> Union[types.CallToolResult, Dict[str, Any]]:
    """The server's answer to a call in the person's account; connect_answer() when they have
    to sign in again or allow more, and {"error": ...} when the call couldn't be made."""
    agent_id: Optional[int] = None
    try:
        connection = await asyncio.to_thread(_connection, person, server.url)
        agent_id = connection.agent_id
        if connection.row_id is None:
            return connect_answer(person, server, agent_id, NOT_CONNECTED)
        async with asyncio.timeout(server.timeout), _open(person, server, connection) as session:
            result = await session.call_tool(tool, arguments)
        await asyncio.to_thread(_used, connection.row_id)
        return result
    except Exception as e:
        cause = _cause(e)
        if isinstance(cause, AuthorizationRequiredError) and agent_id is not None:
            return await _connect_for(person, server, agent_id, cause)
        logger.warning("Tool '%s' of MCP server '%s' failed: %s", tool, server.name,
                       str(cause) or type(cause).__name__)
        reason = str(cause) if isinstance(cause, ConnectionsUnavailable) else (
            f"{server.host} didn't answer in time" if isinstance(cause, TimeoutError)
            else f"The call to {server.host} failed")
        return {"error": reason}


async def _connect_for(person: Person, server: AccountServer, agent_id: int,
                       error: AuthorizationRequiredError) -> Dict[str, Any]:
    """What to answer when the service refused the person's token."""
    if error.reason != "insufficient_scope":
        return connect_answer(person, server, agent_id, EXPIRED)
    scopes = list(error.challenge.scopes) if error.challenge else []
    settings = await asyncio.to_thread(connected_accounts.usable_server, person.user_id, agent_id, server.url)
    asked = settings.auth.get("scopes")
    if asked is not None and not set(scopes) <= set(asked):
        # Signing in again would ask for the same rights
        missing = ", ".join(s for s in scopes if s not in asked)
        return {"error": f"{server.host} wants rights that this agent doesn't ask people for: {missing}. "
                         "An administrator can add them to the server's scopes in the agent's settings."}
    return connect_answer(person, server, agent_id, MORE_RIGHTS, scopes)


def connect_answer(person: Person, server: AccountServer, agent_id: int, reason: str,
                   scopes: Sequence[str] = ()) -> Dict[str, Any]:
    """The answer that leads the person to connect their account, the same on both runtimes:
    `message` for the model, `mate_connect` for a chat to draw a card from."""
    url = f"{person.base}/auth/mcp/connect?agent={agent_id}&server={server.id}" if person.base else None
    what = {NOT_CONNECTED: f"The person has to connect their {server.host} account",
            EXPIRED: f"The person has to connect their {server.host} account again, since the sign-in has expired",
            MORE_RIGHTS: f"The person has to connect their {server.host} account again and allow more"}[reason]
    message = f"{what}: {url}" if url else (
        f"{what}, but this MATE doesn't know its own address. Its administrator has to set MATE_PUBLIC_URL.")
    return {"message": message, CONNECT_KEY: {
        "server": server.name, "server_id": server.id, "host": server.host, "reason": reason,
        "scopes": list(scopes), "url": url}}


def is_connect_answer(result: Any) -> bool:
    return isinstance(result, dict) and CONNECT_KEY in result


def connect_description(server: AccountServer) -> str:
    return (f"Gives the link with which the person connects their own {server.host} account. Call it when what "
            f"they ask for needs {server.name}, and give them the link. The tools of {server.name} come with "
            "their next message after that.")


def note(servers: Iterable[AccountServer], found: Optional[Iterable[Found]] = None) -> Optional[str]:
    """The line for an agent's instruction about servers whose tools it doesn't have: found
    is None for a run without a person."""
    if found is None:
        names = ", ".join(s.name for s in servers)
        return (f"{_nobody(names)} When something needs them, say so instead of making an answer up."
                if names else None)
    lines = [f"The tools of {f.server.name} can't be used now: {f.problem}. When something needs them, say so "
             "instead of making an answer up." for f in found if f.problem]
    return "\n".join(lines) or None


def _nobody(names: str) -> str:
    return (f"The tools of {names} work in a person's own account, and only for a person signed in to MATE. "
            "Nobody is signed in here, so you don't have them.")


def gone_answer(server: AccountServer, found: Optional[Found]) -> Dict[str, Any]:
    """What a call answers that was approved when the run no longer has its tool; found is
    None for a run without a person."""
    if found is not None and found.connect:
        return found.connect
    return {"error": "Nothing was run. " + (
        _nobody(server.name) if found is None else found.problem or f"{server.host} no longer has this tool")}


def digest(person: Person, found: Iterable[Found]) -> str:
    """What a graph built for this person depends on."""
    parts = [[f.server.agent_name, f.server.name, f.server.url, f.connect, f.problem,
              [t.model_dump(mode="json") for t in f.tools]] for f in found]
    return hashlib.sha256(json.dumps([person.user_id, person.base, parts], sort_keys=True).encode()).hexdigest()
