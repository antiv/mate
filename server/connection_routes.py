"""
Connecting one's own account to an agent's MCP server (#672, 1.2;
documents/design/tools-as-the-user.md). The browser:

    GET  /auth/mcp/connect?agent=&server=   MATE's page: what the person is about to allow
    POST /auth/mcp/connect                  Continue: to the service's own sign-in
    GET  /auth/mcp/{issuer}/callback        back from there: the account is connected
    GET  /auth/mcp/client.json              MATE's description of itself, for the services

Connected accounts in the user menu, the person's own in every workspace:

    GET    /dashboard/api/connections         list them
    DELETE /dashboard/api/connections/{id}    disconnect one

The agent page, for administrators:

    POST   /dashboard/api/connections/check                what a server's sign-in looks like
    GET    /dashboard/api/connections/agents/{config_id}   how many people are connected
    DELETE /dashboard/api/connections/agents/{config_id}   disconnect them all

Only a dashboard session connects an account, never a token, and the person who starts must
be the one who comes back, in the same browser: otherwise a link sent to a colleague would
connect the colleague's account to the sender.
"""

import json
import logging
import os
import secrets
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from mcp.client.oauth import AuthorizationFailedError, OAuthError, PreRegistrationRequiredError
from starlette.concurrency import run_in_threadpool

from server.auth import _get_session_user
from server.member_routes import open_session
from server.request_body import raw_body
from server.request_context import RequestContext, get_api_request_context
from shared.utils import audit_service, connected_accounts
from shared.utils.account_connections import ConnectionsUnavailable, account_of, agent_of
from shared.utils.connected_accounts import CLIENT_METADATA_PATH, https_or_loopback
from shared.utils.models import AgentConfig, Workspace
from shared.utils.platform_only import features_added
from shared.utils.secret_box import key_configured
from shared.utils.workspaces import config_workspace

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Authentication - Accounts"])
dashboard_router = APIRouter(prefix="/dashboard/api/connections", tags=["Dashboard - Accounts"])

templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))

CONNECT_PATH = "/auth/mcp/connect"
# Names this browser to the SDK, which lets only it finish what it started
BROWSER_KEY = "mcp_browser"
NONCE_KEY = "mcp_connect_nonce"
PAGE_HEADERS = {"X-Frame-Options": "DENY", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def own_address(request: Request) -> Optional[str]:
    """MATE's own address, as the services are told: MATE_PUBLIC_URL, or the request's on the
    same computer. The Host header is the caller's word, so it counts nowhere else."""
    configured = (os.getenv("MATE_PUBLIC_URL") or "").strip().rstrip("/")
    if configured:
        return configured if https_or_loopback(configured) else None
    own = str(request.base_url).rstrip("/")
    return own if urlsplit(own).scheme == "http" and https_or_loopback(own) else None


def _page(request: Request, status_code: int = 200, **context: Any) -> HTMLResponse:
    return templates.TemplateResponse(request, "connect_account.html", {"request": request, **context},
                                      status_code=status_code, headers=PAGE_HEADERS)


def _error(request: Request, message: str, status_code: int = 400) -> HTMLResponse:
    return _page(request, status_code=status_code, error=message)


def _whose(agent_id: int, url: str) -> Dict[str, str]:
    """The names the page shows."""
    session = open_session()
    try:
        agent = session.get(AgentConfig, agent_id)
        workspace = session.get(Workspace, config_workspace(session, agent_id))
        return {"agent": agent.name, "workspace": workspace.name, "host": urlsplit(url).netloc}
    finally:
        session.close()


def _wanted(request: Request, user_id: str, agent: str, server: str) -> Tuple[int, connected_accounts.Server, str]:
    """(the agent's id, the server, MATE's address) of a link; ValueError says why it doesn't
    work. An agent the person can't use looks like one that isn't there."""
    not_there = "This link doesn't lead to an account you can connect. The agent or its server may have changed."
    if not agent.isdecimal() or len(agent) > 9:
        raise ValueError(not_there)
    agent_id = int(agent)
    session = open_session()
    try:
        config = session.get(AgentConfig, agent_id)
        found = next((s for s in connected_accounts.servers_of(session, agent_id) if s.id == server), None)
        if config is None or found is None or not connected_accounts.may_use_agent(session, user_id, config):
            raise ValueError(not_there)
        if connected_accounts.runs_code(session, agent_id):
            raise ValueError("This agent runs code on the server, so no account can be connected to it.")
    finally:
        session.close()
    if not key_configured():
        raise ValueError("This MATE has no MATE_SECRET_KEY to encrypt accounts with, so none can be connected. "
                         "Its administrator has to set one.")
    base = own_address(request)
    if base is None:
        raise ValueError("This MATE doesn't know its own https address. Its administrator has to set MATE_PUBLIC_URL.")
    return agent_id, found, base


@router.get(CLIENT_METADATA_PATH, include_in_schema=False)
def client_metadata(request: Request) -> JSONResponse:
    """What a service reads to know MATE (OAuth Client ID Metadata Document)."""
    base = own_address(request)
    if base is None:
        raise HTTPException(status_code=404, detail="MATE_PUBLIC_URL is not set")
    return JSONResponse(connected_accounts.client_metadata(base), headers={"Cache-Control": "public, max-age=3600"})


@router.get(CONNECT_PATH, include_in_schema=False)
def connect_page(request: Request, agent: str = "", server: str = "") -> Response:
    """Where a chat's Connect leads: who gets access to what, before the service is asked."""
    user_id = _get_session_user(request)
    if not user_id:
        back = f"{CONNECT_PATH}?{urlencode({'agent': agent, 'server': server})}"
        return RedirectResponse(f"/login?redirect={quote(back, safe='')}", status_code=303, headers=PAGE_HEADERS)
    try:
        agent_id, found, _ = _wanted(request, user_id, agent, server)
    except ValueError as e:
        return _error(request, str(e))
    nonce = request.session.setdefault(NONCE_KEY, secrets.token_urlsafe(24))
    return _page(request, user_id=user_id, nonce=nonce, agent_id=agent_id, server=found,
                 again=connected_accounts.is_connected(user_id, agent_id, found.url),
                 whose=_whose(agent_id, found.url))


@router.post(CONNECT_PATH, include_in_schema=False)
async def connect_continue(request: Request, request_raw: bytes = Depends(raw_body)) -> Response:
    """Continue: off to the service's sign-in."""
    form = {k: v[0] for k, v in parse_qs(request_raw.decode("utf-8", "replace")).items()}
    user_id = _get_session_user(request)
    expected = str(request.session.get(NONCE_KEY, ""))
    if not user_id or not expected or not secrets.compare_digest(form.get("nonce", "").encode(), expected.encode()):
        return _error(request, "This page has expired. Open the link in the chat again.")
    try:
        agent_id, found, base = await run_in_threadpool(
            _wanted, request, user_id, form.get("agent", ""), form.get("server", ""))
    except ValueError as e:
        return _error(request, str(e))
    browser = request.session.setdefault(BROWSER_KEY, secrets.token_urlsafe(24))
    try:
        person = connected_accounts.connections_app(base).auth(
            found.url, user_id=user_id, account=account_of(agent_id))
        started = await person.start_authorization(session_id=browser)
    except PreRegistrationRequiredError:
        return _error(request, f"{found.host} wants MATE registered there first. An administrator can do that "
                               "in the agent's settings, under MCP servers.")
    except OAuthError as e:
        logger.warning("Sign-in to %s couldn't start: %s", found.host, e)
        return _error(request, f"The sign-in of {found.host} couldn't be reached or isn't set up right. "
                               "Try again later, or ask an administrator to use Check in the agent's settings.", 502)
    if not https_or_loopback(started.url):
        return _error(request, f"The sign-in of {found.host} isn't at an https address.", 502)
    await run_in_threadpool(connected_accounts.end_replaced, user_id, agent_id, found.url)
    return RedirectResponse(started.url, status_code=303, headers=PAGE_HEADERS)


def _connected(request: Request, user_id: str, agent_id: int, url: str) -> Dict[str, str]:
    """After a new connection: keeps what revoking it needs, and writes the audit entry."""
    server = connected_accounts.usable_server(user_id, agent_id, url)
    connected_accounts.remember_client(user_id, agent_id, server)
    whose = _whose(agent_id, url)
    session = open_session()
    try:
        audit_service.log(user_id, audit_service.ACTION_ACCOUNT_CONNECT, audit_service.RESOURCE_AGENT,
                          resource_id=whose["agent"], details={"server": whose["host"]}, request=request,
                          workspace_id=config_workspace(session, agent_id))
    finally:
        session.close()
    return whose


@router.get("/auth/mcp/{issuer}/callback", include_in_schema=False)
async def connect_callback(request: Request, issuer: str) -> Response:
    """Where the service sends the person back."""
    user_id = _get_session_user(request)
    browser = request.session.get(BROWSER_KEY)
    if not user_id or not browser:
        return _error(request, "Finish connecting in the browser where you started, signed in to MATE. "
                               "Open the link in the chat again.")
    base = own_address(request)
    if base is None:
        return _error(request, "This MATE doesn't know its own https address.")
    address = f"{base}/auth/mcp/{issuer}/callback?{request.url.query}"
    try:
        result = await connected_accounts.connections_app(base).finish_authorization(address, user_id=user_id, session_id=browser)
        agent_id = agent_of(result.account)
        if result.repeated:  # the page was reloaded
            whose = await run_in_threadpool(_whose, agent_id, result.server_url)
        else:
            whose = await run_in_threadpool(_connected, request, user_id, agent_id, result.server_url)
    except AuthorizationFailedError as e:
        if e.reason == "access_denied":
            return _error(request, "You didn't allow access, so nothing was connected.")
        if e.reason in ("wrong_user", "wrong_session"):
            return _error(request, "Someone else started this, or another browser did, so nothing was connected. "
                                   "Open the link in your own chat.")
        logger.warning("Connecting an account failed: %s", e)
        return _error(request, "The service's answer couldn't be used, so nothing was connected. "
                               "Open the link in the chat again.")
    except (OAuthError, ConnectionsUnavailable) as e:
        logger.warning("Connecting an account failed: %s", e)
        return _error(request, "The account couldn't be connected. Reload this page to try once more, "
                               "or open the link in the chat again.", 502)
    return _page(request, done=True, user_id=user_id, whose=whose)


# ── Connected accounts, in the user menu ──────────────────────────────────

@dashboard_router.get("")
def list_connected_accounts(ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The caller's connected accounts, in every workspace: agent, service, rights, when
    connected and last used. No token is ever in it."""
    return {"connections": connected_accounts.connections_of(ctx.user_id)}


@dashboard_router.delete("/{connection_id}")
def disconnect_account(connection_id: int,
                       ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Ends one of the caller's connections; 404 for an id that is not theirs. `revoked` says
    whether the service confirmed that its token no longer works."""
    revoked = connected_accounts.disconnect(ctx.user_id, connection_id)
    if revoked is None:
        raise HTTPException(status_code=404, detail="Connection not found")
    return {"success": True, "revoked": revoked}


# ── The agent page ────────────────────────────────────────────────────────

@dashboard_router.post("/check")
async def check_server(request: Request, request_raw: bytes = Depends(raw_body),
                       ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """What signing in to an MCP server would look like, from its settings: body `{"server":
    {"url": ..., "auth": ...}}`. Signs nobody in and saves nothing."""
    try:
        server = json.loads(request_raw)["server"]
    except (ValueError, KeyError, TypeError):
        server = None
    if not isinstance(server, dict) or server.get("auth") is None:
        raise HTTPException(status_code=400, detail="server must be an MCP server's settings with auth")
    if not ctx.is_platform_admin and features_added({"mcp_servers_config": {"mcpServers": {"server": server}}}):
        raise HTTPException(status_code=403, detail="Only a platform administrator can check a server whose "
                                                    "settings read the server's environment")
    return await connected_accounts.check(server, ctx.workspace_id, own_address(request))


def _agent_of_workspace(ctx: RequestContext, config_id: int) -> None:
    session = open_session()
    try:
        if config_workspace(session, config_id) != ctx.workspace_id:
            raise HTTPException(status_code=404, detail="Agent not found")
    finally:
        session.close()


@dashboard_router.get("/agents/{config_id}")
def agent_connections(config_id: int, ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """How many people have connected their account to the agent, by server address. Not who."""
    _agent_of_workspace(ctx, config_id)
    return {"people": connected_accounts.people_connected(config_id)}


@dashboard_router.delete("/agents/{config_id}")
def disconnect_agent(config_id: int, ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Disconnects every account connected to the agent."""
    _agent_of_workspace(ctx, config_id)
    return {"success": True, "disconnected": connected_accounts.disconnect_all(config_id, ctx.user_id)}
