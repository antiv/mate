"""
ADK proxy routes for MATE auth server.

Handles proxying requests to the ADK backend server, including:
- Root page proxy
- Documentation proxy (Swagger, ReDoc, OpenAPI)
- Admin documentation endpoints
- WebSocket proxy for /run_live
- Generic catch-all proxy for all ADK API routes
"""

import json
import logging
import os
import posixpath
import re
import asyncio
from typing import Any, AsyncGenerator, Dict, Optional, Tuple
from pathlib import Path
from urllib.parse import unquote, urlencode

import httpx
import websockets
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect, Query, status
from fastapi.responses import StreamingResponse, Response, FileResponse, JSONResponse, RedirectResponse
from fastapi.openapi.docs import get_swagger_ui_html, get_redoc_html

from shared.utils.auth_utils import verify_token
from server.auth import get_auth_user
from server.run_body import ConflictingFieldError, run_field

logger = logging.getLogger(__name__)


def _inject_trace_headers(headers: Dict[str, str]) -> Dict[str, str]:
    """Inject W3C trace context into headers for propagation to ADK."""
    try:
        from shared.utils.tracing.tracing_config import is_tracing_enabled
        if not is_tracing_enabled():
            return headers
        from opentelemetry import trace
        from opentelemetry.propagate import inject
        carrier: Dict[str, str] = dict(headers)
        inject(carrier)
        return carrier
    except Exception:
        return headers

router = APIRouter()


# What a signed-in user who is not an admin may reach on the agent server. ADK
# takes the user id from the URL and the request body, and RBAC, session history
# and the user profile all key on it, so it has to be theirs, not whatever the
# browser sends. Everything else ADK serves is for admins.
_USER_PATH = re.compile(r"^apps/[^/]+/users/([^/]+)(/.*)?$")
_RUN_PATHS = ("run", "run_sse")
# An agent's A2A endpoint and card (shared/utils/a2a_routes.py). The agent runs under an
# id A2A makes up, so the caller's own roles are checked here, as for MCP.
_A2A_PATH = re.compile(r"^a2a/([^/]+)(/.*)?$")
# The agent server's routes that only the auth server calls: an operator's answer is
# written there after the take, the output guardrails and the audit (server/handoff_routes.py)
_INTERNAL_PREFIXES = ("api/operator-event",)


def _is_internal(path: str) -> bool:
    """Whether the path, as the agent server will read it (percent-decoded, dot segments
    resolved, slashes collapsed), is one of its internal routes. Refused to everyone,
    admins too."""
    resolved = _as_read(path)
    return any(resolved == p or resolved.startswith(p + "/") for p in _INTERNAL_PREFIXES)


def _as_read(path: str) -> str:
    """The path as the agent server will read it."""
    return posixpath.normpath("/" + unquote(re.split("[?#]", path, maxsplit=1)[0])).lstrip("/")


def _skips_the_checks(path: str) -> bool:
    """Whether the path is a run or an A2A message for the agent server, but written so that
    proxy_adk wouldn't know it (./run_sse, %72un_sse, run_sse?x) and would forward the body as
    it came: with somebody's person stamp in it, for one. Refused to admins too."""
    resolved = _as_read(path)
    return (resolved in _RUN_PATHS and path not in _RUN_PATHS
            or bool(_A2A_PATH.match(resolved)) and not _A2A_PATH.match(path))


def _has_dot_segment(path: str) -> bool:
    """Whether a path has a . or .. segment, plain or percent-encoded.

    The checks below read the path as sent, but httpx resolves dot segments
    before forwarding it: apps/bot/users/me/../alice/sessions would pass as
    "me" and reach alice's sessions.
    """
    return any(seg in (".", "..") for seg in unquote(path).split("/"))


def _non_admin_refusal(path: str, identity: str, body: Optional[bytes]) -> Optional[str]:
    """Why a non-admin request is refused, or None when it may go through."""
    if _has_dot_segment(path):
        return "dot segment in path"
    if path == "list-apps" or _A2A_PATH.match(path):
        return None
    match = _USER_PATH.match(path)
    if match:
        if match.group(1) != identity:
            return "not your user id"
        # A session made with events would hold tool results and replies no check saw
        return "events in a session request" if _has_events(body) else None
    if path in _RUN_PATHS:
        try:
            payload = json.loads(body or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return "malformed request"
        if not isinstance(payload, dict):
            return "malformed request"
        # Both spellings: ADK runs as userId when a body has both
        try:
            user_id = run_field(payload, "user_id")
        except ConflictingFieldError:
            return "conflicting user ids"
        return None if user_id == identity else "not your user id"
    return "admin only"

def _has_events(body: Optional[bytes]) -> bool:
    try:
        payload = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    return isinstance(payload, dict) and bool(payload.get("events"))


def _app_name(path: str, body: Optional[bytes]) -> Optional[str]:
    """The agent a request _non_admin_refusal let through runs or reads, if any."""
    match = _USER_PATH.match(path)
    if match:
        return path.split("/", 2)[1]
    match = _A2A_PATH.match(path)
    if match:
        return match.group(1)
    if path in _RUN_PATHS:
        return run_field(json.loads(body or b"{}"), "app_name")
    return None


def _workspace_refusal(path: str, identity: str, body: Optional[bytes]) -> Optional[str]:
    """Why a non-admin request is refused for the agent's workspace, or None: they may
    reach an agent of a workspace they are a member of (shared/utils/workspaces.py)."""
    try:
        app_name = _app_name(path, body)
    except ConflictingFieldError:
        return "conflicting app names"
    if app_name is None:
        return None
    return _agent_refusal(app_name, identity, check_roles=bool(_A2A_PATH.match(path)))


def _agent_refusal(app_name: str, identity: str, check_roles: bool) -> Optional[str]:
    """Why a non-admin may not reach this agent, or None. The agent's roles are checked
    here only when the agent will not run as the caller (A2A); otherwise RBAC does it."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import AgentConfig, User
    from shared.utils.workspaces import agent_workspace, caller_access, roles_allow
    session = get_database_client().get_session()
    try:
        user = session.query(User).filter_by(user_id=identity).first()
        access = caller_access(session, user, agent_workspace(session, app_name)) if user else None
        if access is None:
            return "not an agent of the user's workspaces"
        if check_roles:
            roles = session.query(AgentConfig.allowed_for_roles).filter_by(name=app_name).scalar()
            if not roles_allow(access, roles):
                return "the agent's roles don't allow the user"
        return None
    finally:
        session.close()


def _apps_of_workspace(request: Request, identity: str, content: bytes) -> bytes:
    """ADK's /list-apps answer cut down to the agents of the request's workspace
    (server/request_context.py). An app with no agent config is listed to platform
    administrators, in the default workspace. Someone who is no member of the workspace
    the request falls back to (a pending sign-up, or a member of only a suspended or
    closed workspace) gets no agent."""
    from server.auth import is_admin_user
    from server.request_context import resolve_workspace
    from shared.utils.database_client import get_database_client
    from shared.utils.models import DEFAULT_WORKSPACE_ID, AgentConfig, Project

    platform_admin = is_admin_user(request)
    workspace_id, role = resolve_workspace(request, identity, platform_admin)
    answer = json.loads(content)
    # A list of names, or {"apps": [{"name": ...}]} with ?detailed=true
    names = answer if isinstance(answer, list) else [a.get("name") for a in answer.get("apps", [])]
    session = get_database_client().get_session()
    try:
        workspaces = dict(session.query(AgentConfig.name, Project.workspace_id).join(
            Project, Project.id == AgentConfig.project_id).filter(AgentConfig.name.in_(names)).all())
    finally:
        session.close()

    def listed(name: str) -> bool:
        if role is None and not platform_admin:
            return False
        if name in workspaces:
            return workspaces[name] == workspace_id
        return platform_admin and workspace_id == DEFAULT_WORKSPACE_ID

    if isinstance(answer, list):
        answer = [name for name in answer if listed(name)]
    else:
        answer["apps"] = [a for a in answer.get("apps", []) if listed(a.get("name"))]
    return json.dumps(answer).encode()


project_root = Path(__file__).parent.parent

ADK_HOST: str = "localhost"
ADK_PORT: int = 8001


def configure_proxy(adk_host: str, adk_port: int) -> None:
    """Configure the proxy target."""
    global ADK_HOST, ADK_PORT
    ADK_HOST = adk_host
    ADK_PORT = adk_port


@router.get("/", include_in_schema=False)
def root(request: Request) -> RedirectResponse:
    """Root endpoint - redirects to dashboard."""
    return RedirectResponse(url="/dashboard/workroom", status_code=302)


@router.get("/docs", tags=["Proxy - ADK Documentation"])
async def proxy_adk_docs(request: Request, username: str = Depends(get_auth_user)) -> Response:
    """Proxy ADK swagger documentation."""
    target_url = f"http://{ADK_HOST}:{ADK_PORT}/docs"
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(target_url, timeout=30.0)
            content = response.content
            headers = dict(response.headers)
            if "text/html" in headers.get("content-type", ""):
                # Swagger UI starts from an inline script, which the policy runs only with the nonce
                from server.csp import nonce_inline_scripts
                content = nonce_inline_scripts(response.text, request.state.csp_nonce).encode()
                # The body is rewritten and httpx has already decoded it
                for name in ("content-length", "content-encoding"):
                    headers.pop(name, None)
            return Response(
                content=content,
                status_code=response.status_code,
                headers=headers,
                media_type=response.headers.get("content-type"),
            )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"ADK server is not available: {str(e)}",
        )


@router.get("/redoc", tags=["Proxy - ADK Documentation"])
async def proxy_adk_redoc(request: Request, username: str = Depends(get_auth_user)) -> Response:
    """Proxy ADK redoc documentation."""
    target_url = f"http://{ADK_HOST}:{ADK_PORT}/redoc"
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(target_url, timeout=30.0)
            return Response(
                content=response.content,
                status_code=response.status_code,
                headers=dict(response.headers),
                media_type=response.headers.get("content-type"),
            )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"ADK server is not available: {str(e)}",
        )


@router.get("/openapi.json", tags=["Proxy - ADK Documentation"])
def serve_openapi_schema() -> FileResponse:
    """Serve OpenAPI schema from static folder (ADK API)."""
    openapi_path = project_root / "static" / "openapi.json"
    if not openapi_path.exists():
        raise HTTPException(status_code=404, detail="OpenAPI schema file not found")
    return FileResponse(
        path=openapi_path,
        media_type="application/json",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/protected", tags=["Examples"])
def protected_endpoint(request: Request, username: str = Depends(get_auth_user)) -> Dict[str, Any]:
    """Example protected endpoint."""
    return {"message": "Access granted", "username": username}


@router.websocket("/run_live")
async def websocket_run_live(
    websocket: WebSocket,
    app_name: str = Query(...),
    user_id: str = Query(...),
    session_id: str = Query(...),
    token: Optional[str] = Query(None),
) -> None:
    """Proxy WebSocket connection to ADK server's /run_live endpoint."""
    authenticated = False
    is_admin = False

    if token and verify_token(token):
        authenticated = True
        is_admin = True

    # A signed-in dashboard session. A non-admin may only run as themselves.
    if not authenticated:
        try:
            session_user = websocket.session.get("user") if "session" in websocket.scope else None
        except Exception:
            session_user = None
        if session_user:
            from server.auth import _oauth_user_has_admin_role, AUTH_USERNAME as _admin_name
            identity = session_user.get("user_id") or session_user.get("email") or ""
            if session_user.get("provider") in ("google", "github", "microsoft", "gitlab"):
                is_admin = bool(identity) and (identity == _admin_name or _oauth_user_has_admin_role(identity))
            else:
                is_admin = True
            if is_admin or (identity and user_id == identity):
                authenticated = True
            if authenticated and not is_admin:
                refusal = await asyncio.to_thread(_agent_refusal, app_name, identity, False)
                if refusal:
                    logger.warning("run_live refused %s for %s: %s", app_name, identity, refusal)
                    authenticated = False

    if not authenticated:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            if verify_token(auth_header[7:]):
                authenticated = True
        elif auth_header.startswith("Basic "):
            try:
                import base64
                from server.auth import credentials_match
                encoded_credentials = auth_header[6:]
                decoded_credentials = base64.b64decode(encoded_credentials).decode("utf-8")
                username, password = decoded_credentials.split(":", 1)
                if credentials_match(username, password):
                    authenticated = True
            except Exception:
                pass

    if not authenticated:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # Rate limit check (when RATE_LIMIT_ENABLED=true)
    if os.getenv("RATE_LIMIT_ENABLED", "false").lower() in ("true", "1", "yes"):
        try:
            import base64
            auth_username = None
            ah = websocket.headers.get("authorization", "")
            if ah.startswith("Basic "):
                try:
                    decoded = base64.b64decode(ah[6:]).decode("utf-8")
                    auth_username = decoded.split(":", 1)[0]
                except Exception:
                    pass
            from shared.utils.rate_limit_service import get_rate_limit_service
            from fastapi.responses import JSONResponse
            svc = get_rate_limit_service()
            result, _ = await svc.check_request_limit(
                user_id=user_id,
                agent_name=app_name,
                auth_username=auth_username,
            )
            if not result.allowed:
                await websocket.send_denial_response(
                    JSONResponse(
                        status_code=429,
                        content={"detail": result.message, "retry_after": int(result.retry_after_seconds or 60)},
                        headers={"Retry-After": str(int(result.retry_after_seconds or 60))},
                    )
                )
                return
            await svc.record_request(user_id=user_id, agent_name=app_name)
        except Exception as e:
            logger.warning("Rate limit check failed for run_live: %s", e, exc_info=True)

    # Escaped: a session_id of "x&user_id=alice" would otherwise run as alice
    query = urlencode({"app_name": app_name, "user_id": user_id, "session_id": session_id})
    backend_ws_url = f"ws://{ADK_HOST}:{ADK_PORT}/run_live?{query}"

    try:
        await websocket.accept()

        async with websockets.connect(backend_ws_url) as backend_ws:

            async def forward_to_backend() -> None:
                try:
                    while True:
                        data = await websocket.receive_text()
                        await backend_ws.send(data)
                except (WebSocketDisconnect, websockets.exceptions.ConnectionClosed):
                    pass

            async def forward_to_client() -> None:
                try:
                    async for message in backend_ws:
                        await websocket.send_text(message)
                except (WebSocketDisconnect, websockets.exceptions.ConnectionClosed):
                    pass

            await asyncio.gather(
                forward_to_backend(),
                forward_to_client(),
                return_exceptions=True,
            )
    except Exception as e:
        logger.error("WebSocket proxy error: %s", e)
        try:
            await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
        except Exception:
            pass


def _agent_model_and_project(app_name: str) -> Tuple[str, Optional[int]]:
    """The agent's model_name ("" when none) and project_id (None when it has no config,
    or the database fails). Blocking: call it in a thread."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import AgentConfig
    try:
        session = get_database_client().get_session()
        if not session:
            return "", None
        try:
            agent_config = session.query(AgentConfig).filter_by(name=app_name).first()
            if not agent_config:
                return "", None
            return agent_config.model_name or "", agent_config.project_id
        finally:
            session.close()
    except Exception as e:
        logger.error("Failed to load agent model name from DB: %s", e)
        return "", None


@router.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    tags=["Proxy - ADK API"],
)
async def proxy_adk(request: Request, path: str, username: str = Depends(get_auth_user)) -> Response:
    """Proxy all requests to the ADK server, with support for streaming SSE."""
    if path.startswith("dashboard/") or _is_internal(path):
        raise HTTPException(status_code=404, detail="Not found")

    # Builder endpoints read and write files in the agents directory: admins only.
    # Covers both MATE's /builder/* and ADK's own /dev/apps/{app}/builder*.
    if "builder" in path.split("/"):
        from server.auth import is_admin_user
        if not await asyncio.to_thread(is_admin_user, request):
            raise HTTPException(status_code=403, detail="Admin access required")

    target_url = f"http://{ADK_HOST}:{ADK_PORT}/{path}"
    body = await request.body() if request.method in ["POST", "PUT", "PATCH"] else None

    from server.auth import is_admin_user
    # An SSO user's roles are read from the database: off the event loop
    admin = await asyncio.to_thread(is_admin_user, request)
    if not admin:
        # The workspace check reads the database: off the event loop, as run_live does
        refusal = (_non_admin_refusal(path, username, body)
                   or await asyncio.to_thread(_workspace_refusal, path, username, body))
        if refusal:
            logger.warning("Proxy refused %s %s for %s: %s", request.method, path, username, refusal)
            raise HTTPException(status_code=403, detail="Not allowed")
    if _skips_the_checks(path):
        raise HTTPException(status_code=404, detail="Not found")

    if _A2A_PATH.match(path) and body:
        from server.client_tools import a2a_carries_function_response
        if a2a_carries_function_response(body):
            # A tool's result or an approval's answer goes through /run_sse's checks
            raise HTTPException(status_code=400, detail="An A2A message can't carry a function response")

    if path in _RUN_PATHS and request.method == "POST" and body:
        # The only way client tools reach the agent server (server/client_tools.py)
        from server.client_tools import ClientToolsRefused, prepare_run
        from server.end_users import stamp_run
        from server.person_stamp import UnattendedNotBoolean, stamp_person
        from server.run_origin import stamp_run_origin
        try:
            body = await asyncio.to_thread(prepare_run, body, username, request)
            # Who the run is for, on the usage log (shared/utils/end_users.py)
            body = await asyncio.to_thread(stamp_run, body, username, request)
            # And where it came from (shared/utils/response_metrics.py)
            body = await asyncio.to_thread(stamp_run_origin, body, request)
            # And that the person is there, for the accounts they connected (shared/utils/person_stamp.py)
            body = await asyncio.to_thread(stamp_person, body, request)
        except ClientToolsRefused as e:
            raise HTTPException(status_code=e.status_code, detail=e.detail)
        except UnattendedNotBoolean:
            raise HTTPException(status_code=400, detail="unattended must be true or false")
        except ConflictingFieldError:
            raise HTTPException(status_code=400, detail="Conflicting fields in the run request")

    # Intercept run_sse post requests to preprocess attachments and check model capability
    if path == "run_sse" and request.method == "POST" and body:
        try:
            import json
            payload = json.loads(body.decode("utf-8"))
            app_name = payload.get("app_name")
            new_message = payload.get("new_message")
            if app_name and new_message and isinstance(new_message, dict):
                message_parts = new_message.get("parts")
                if message_parts and isinstance(message_parts, list):
                    model_name, project_id = await asyncio.to_thread(_agent_model_and_project, app_name)
                    if not model_name:
                        model_name = os.getenv("MODEL_NAME", "")
                        
                    from server.widget_routes import prepare_attachments
                    from shared.utils.model_groups import answering_model
                    from shared.utils.utils import ModelContext
                    model_name = await asyncio.to_thread(answering_model, model_name,
                                                         ModelContext(app_name, project_id))
                    from server.attached_files import keep_attached
                    kept = await keep_attached(message_parts, f"http://{ADK_HOST}:{ADK_PORT}", app_name,
                                               run_field(payload, "user_id"), run_field(payload, "session_id"))
                    processed_parts = await asyncio.to_thread(prepare_attachments, message_parts, model_name, kept)

                    payload["new_message"]["parts"] = processed_parts
                    body = json.dumps(payload).encode("utf-8")
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Error preprocessing run_sse payload: %s", e, exc_info=True)

    from shared.utils.a2a_routes import A2A_USER_HEADER
    headers = {key: value for key, value in request.headers.items()
               if key.lower() not in ("host", "content-length", A2A_USER_HEADER)}
    if not admin and _A2A_PATH.match(path):
        # A2A runs the agent as A2A_USER_<context id> otherwise, an id the client picks:
        # it would continue anyone's session that has it (shared/utils/a2a_routes.py)
        headers[A2A_USER_HEADER] = username
    headers = _inject_trace_headers(headers)

    client = httpx.AsyncClient(timeout=900.0)
    try:
        if path == "run_sse" or request.headers.get("accept") == "text/event-stream":
            req = client.build_request(
                method=request.method,
                url=target_url,
                params=request.query_params,
                headers=headers,
                content=body,
            )
            r = await client.send(req, stream=True)

            async def streamer() -> AsyncGenerator[bytes, None]:
                try:
                    async for chunk in r.aiter_bytes():
                        yield chunk
                finally:
                    await r.aclose()
                    await client.aclose()

            response_headers = dict(r.headers)
            return StreamingResponse(
                streamer(),
                status_code=r.status_code,
                headers=response_headers,
                media_type=r.headers.get("content-type", "text/event-stream"),
            )
        else:
            req = client.build_request(
                method=request.method,
                url=target_url,
                params=request.query_params,
                headers=headers,
                content=body,
            )
            r = await client.send(req, stream=True)

            if "text/event-stream" in r.headers.get("content-type", ""):

                async def streamer() -> AsyncGenerator[bytes, None]:
                    try:
                        async for chunk in r.aiter_bytes():
                            yield chunk
                    finally:
                        await r.aclose()
                        await client.aclose()

                return StreamingResponse(streamer(), status_code=r.status_code, headers=r.headers)
            else:
                await r.aread()
                await client.aclose()
                if path == "list-apps" and r.status_code == 200:
                    content = await asyncio.to_thread(_apps_of_workspace, request, username, r.content)
                    headers = {k: v for k, v in r.headers.items()
                               if k.lower() not in ("content-length", "content-encoding")}
                    return Response(content=content, status_code=200, headers=headers)
                return Response(content=r.content, status_code=r.status_code, headers=r.headers)

    except httpx.RequestError as e:
        await client.aclose()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"ADK server is not available: {str(e)}",
        )
