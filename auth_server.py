#!/usr/bin/env python3
"""
Authenticated MATE (Multi-Agent Tree Engine) Server
Wraps the ADK web interface with basic HTTP authentication
"""

import asyncio
import gc
import os
import logging
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Union

from dotenv import load_dotenv
load_dotenv()

from shared.utils.logging_config import configure_logging
configure_logging()

# Monkey patch prometheus_fastapi_instrumentator to fix AttributeError on _IncludedRouter in newer FastAPI versions
try:
    import prometheus_fastapi_instrumentator.routing
    from starlette.routing import Match, Mount

    def patched_get_route_name(scope, routes, route_name=None) -> Optional[str]:
        for route in routes:
            try:
                match, child_scope = route.matches(scope)
            except Exception:
                continue

            if match == Match.FULL:
                route_name = getattr(route, "path", "")
                child_scope = {**scope, **child_scope}
                if isinstance(route, Mount) and getattr(route, "routes", None):
                    child_route_name = patched_get_route_name(child_scope, route.routes, route_name)
                    if child_route_name is None:
                        route_name = None
                    else:
                        route_name += child_route_name
                return route_name
            elif match == Match.PARTIAL and route_name is None:
                route_name = getattr(route, "path", "")
        return None

    prometheus_fastapi_instrumentator.routing._get_route_name = patched_get_route_name
    logging.getLogger(__name__).info("Successfully monkey-patched prometheus_fastapi_instrumentator routing for FastAPI compatibility")
except Exception as patch_err:
    logging.getLogger(__name__).warning("Failed to monkey-patch prometheus_fastapi_instrumentator: %s", patch_err)

# Disable OpenTelemetry tracing to avoid TaskGroup errors with ParallelAgent
# Only when OTEL_TRACING_ENABLED is not explicitly enabled
if os.getenv("OTEL_TRACING_ENABLED", "false").lower() not in ("true", "1", "yes"):
    os.environ["OTEL_SDK_DISABLED"] = "true"

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exception_handlers import http_exception_handler
from fastapi import HTTPException
import uvicorn
from dotenv import load_dotenv
from prometheus_fastapi_instrumentator import Instrumentator

logger = logging.getLogger(__name__)

# Configuration
from shared.utils import settings
from shared.utils.utils import get_adk_config, get_database_config
from shared.utils.database_client import get_database_client

adk_config = get_adk_config()
db_config = get_database_config()

ADK_HOST = adk_config["adk_host"]
ADK_PORT = adk_config["adk_port"]
AUTH_USERNAME = settings.auth_username()
AUTH_PASSWORD = settings.auth_password()
SESSION_SERVICE_URI = adk_config["session_service_uri"]

# In production, insecure defaults must fail loudly at startup rather than be
# logged and forgotten. Set MATE_ALLOW_INSECURE_DEFAULTS=true to override.
IS_PRODUCTION = os.getenv("MATE_ENV", "development").lower() == "production"
ALLOW_INSECURE_DEFAULTS = os.getenv("MATE_ALLOW_INSECURE_DEFAULTS", "false").lower() in ("true", "1", "yes")
_ENFORCE_SECURE = IS_PRODUCTION and not ALLOW_INSECURE_DEFAULTS

_SECRET_KEY = os.getenv("SECRET_KEY")
if not _SECRET_KEY:
    if _ENFORCE_SECURE:
        raise RuntimeError(
            "SECRET_KEY is not set. A per-process random key breaks sessions on restart "
            "and breaks multi-worker deployments entirely. Set SECRET_KEY, or set "
            "MATE_ALLOW_INSECURE_DEFAULTS=true to override."
        )
    _SECRET_KEY = secrets.token_urlsafe(32)
    logger.warning(
        "SECRET_KEY not set — using a random key. Sessions will not survive restarts. "
        "Set SECRET_KEY in .env for persistent OAuth sessions."
    )

# Fails here, not on the first read, when MATE_SECRET_KEY is set but not a Fernet key,
# and in production when it is not set
from shared.utils import secret_box
secret_box.check_key_at_startup(_ENFORCE_SECURE)

if settings.is_documented_auth_password(AUTH_PASSWORD):
    if _ENFORCE_SECURE:
        raise RuntimeError(
            "AUTH_PASSWORD is the default or a password shown in the docs, which every "
            "installation that copied it shares. Set your own AUTH_PASSWORD, or set "
            "MATE_ALLOW_INSECURE_DEFAULTS=true to override."
        )
    logger.warning(
        "AUTH_PASSWORD is the default or a password shown in the docs. "
        "Set your own AUTH_PASSWORD for production use."
    )

# Database configuration
DB_TYPE = db_config["db_type"]
DB_PATH = db_config["db_path"]
DB_USER = db_config["db_user"]
DB_PASSWORD = db_config["db_password"]
DB_HOST = db_config["db_host"]
DB_PORT = db_config["db_port"]
DB_NAME = db_config["db_name"]

# Configure auth and proxy modules
from server.auth import configure_auth
from server.proxy_routes import configure_proxy

configure_auth(AUTH_USERNAME, AUTH_PASSWORD)
configure_proxy(ADK_HOST, ADK_PORT)

# Tag metadata for Swagger grouping
tags_metadata = [
    {"name": "System", "description": "System health and status endpoints"},
    {"name": "Authentication", "description": "Bearer token generation and management endpoints"},
    {"name": "MCP - Images", "description": "Image generation MCP server endpoints (DALL-E, Stable Diffusion, etc.)"},
    {"name": "MCP - Google Drive", "description": "Google Drive MCP server endpoints for file operations"},
    {"name": "Dashboard - Pages", "description": "Web interface pages for system management"},
    {"name": "Dashboard - Users", "description": "User management API endpoints"},
    {"name": "Dashboard - Agents", "description": "Agent configuration and management API endpoints"},
    {"name": "Dashboard - Templates", "description": "Template library and one-click import API endpoints"},
    {"name": "Dashboard - Migrations", "description": "Database migration management API endpoints"},
    {"name": "Dashboard - Server Control", "description": "ADK server control API endpoints (start, stop, restart)"},
    {"name": "Dashboard - Usage Analytics", "description": "Token usage and analytics API endpoints"},
    {"name": "Dashboard - Rate Limits", "description": "Rate limit and budget configuration API endpoints"},
    {"name": "Proxy - ADK Web", "description": "Proxies to the main ADK web interface"},
    {"name": "Proxy - ADK Documentation", "description": "Proxies to ADK API documentation (Swagger, ReDoc, OpenAPI schema)"},
    {"name": "Proxy - ADK API", "description": "Generic proxy for all ADK API endpoints with streaming support"},
    {"name": "Widget", "description": "Embeddable chat widget endpoints (public, authenticated via widget API key)"},
    {"name": "Widget - Admin API", "description": "Widget admin API for agent, memory blocks, and file management"},
    {"name": "Dashboard - Widget Keys", "description": "Widget API key management endpoints"},
    {"name": "Dashboard - App Keys", "description": "Client apps and the keys they call agents with"},
    {"name": "Dashboard - Triggers", "description": "Trigger management API endpoints (cron, webhook, output routing)"},
    {"name": "Dashboard - Docs", "description": "Documentation pages and search, served from the docs/ folder"},
    {"name": "Examples", "description": "Example endpoints demonstrating authentication patterns"},
]

# Create FastAPI app
app = FastAPI(
    title="MATE - Authenticated",
    version="1.0.0",
    description="Authentication layer for MATE (Multi-Agent Tree Engine) with admin management endpoints",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    openapi_tags=tags_metadata,
)

project_root = Path(__file__).parent

# ---------- MCP Server Integration ----------
image_mcp_server = None
gdrive_mcp_server = None
agent_mcp_manager = None
dashboard_server = None


def initialize_mcp_servers() -> None:
    global image_mcp_server, gdrive_mcp_server, agent_mcp_manager
    try:
        from shared.utils.mcp.image_mcp_server import ImageMCPServer
        image_mcp_server = ImageMCPServer(app, True)
        image_mcp_server.check_image_mcp_availability()

        from shared.utils.mcp.google_drive_mcp_server import GoogleDriveMCPServer
        gdrive_mcp_server = GoogleDriveMCPServer(app, True)
        gdrive_mcp_server.check_gdrive_mcp_availability()

        from shared.utils.mcp.agent_mcp_manager import AgentMCPManager
        agent_mcp_manager = AgentMCPManager(app)
        agent_mcp_manager.initialize_agent_mcp_servers()
    except Exception as e:
        logger.warning("MCP servers initialization error: %s", e, exc_info=True)


def initialize_dashboard_server() -> None:
    global dashboard_server
    try:
        from shared.utils.dashboard.dashboard_server import DashboardServer
        dashboard_server = DashboardServer(app, project_root)
        app.state.dashboard_server = dashboard_server  # used by the wizard provisioning service
        logger.info("Dashboard server initialized successfully")
    except Exception as e:
        logger.warning("Dashboard server initialization error: %s", e)


def initialize_trigger_runner() -> None:
    # Off in the tests (shared/test/__init__.py): the scheduler's jobs would run in a
    # thread of their own, on the database a test is using at that moment
    if os.getenv("TRIGGER_RUNNER_ENABLED", "true").lower() != "true":
        logger.info("TriggerRunner not started (TRIGGER_RUNNER_ENABLED)")
        return
    try:
        from shared.utils.trigger_runner import get_trigger_runner
        get_trigger_runner().start()
        if dashboard_server:
            # Online evals read conversations as the dashboard does, from either runtime
            get_trigger_runner().register_online_evals(dashboard_server._get_session_events)
            # Memory per person reads them the same way
            get_trigger_runner().register_memory_extraction(dashboard_server._get_session_events)
            # And a hand-over's summary for the operator inbox, from the hand-over's own
            # session: its user too, as people in one Slack thread share a session id
            get_trigger_runner().register_handoff_preparation(dashboard_server._get_user_session_events)
            get_trigger_runner().register_conversation_retention(dashboard_server._adk_session_engine,
                                                                 dashboard_server._delete_session)
            get_trigger_runner().register_unstored_deletion(dashboard_server._delete_session)
        logger.info("TriggerRunner initialized successfully")
    except Exception as e:
        logger.warning("TriggerRunner initialization error: %s", e)


def _encrypt_stored_secrets() -> None:
    session = get_database_client().get_session()
    if not session:
        return
    try:
        if secret_box.key_configured():
            for column, count in secret_box.encrypt_stored_secrets(session).items():
                logger.info("Encrypted %s stored value(s) of %s with MATE_SECRET_KEY", count, column)
        else:
            count = secret_box.count_unencrypted_secrets(session)
            if count:
                logger.warning("%s secret(s) are stored in the clear; set MATE_SECRET_KEY "
                               "to encrypt them", count)
    except Exception as e:
        session.rollback()
        logger.error("Could not encrypt stored secrets: %s", e)
    finally:
        session.close()


# ---------- Middleware and Instrumentation ----------
Instrumentator().instrument(app).expose(app)

# Dashboard and widget traffic is same-origin (the widget chat UI runs inside an
# iframe served by this server), so no credentialed cross-origin access is needed.
# The one genuine cross-origin call — GET /widget/public-config — sets its own
# permissive header, and per-key origin control lives in server/widget_routes.py.
_allowed_origins = [
    o.strip() for o in os.getenv(
        "ALLOWED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000"
    ).split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["X-Widget-Key", "Content-Type", "Authorization"],
)

# Trust X-Forwarded-Proto/Host headers from the reverse proxy so that
# request.base_url returns https:// when running behind TLS termination.
# Restrict TRUSTED_PROXY_HOSTS in production: with "*", any client can spoof them.
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
_trusted_proxy_hosts = os.getenv("TRUSTED_PROXY_HOSTS", "*")
if _trusted_proxy_hosts != "*":
    _trusted_proxy_hosts = [h.strip() for h in _trusted_proxy_hosts.split(",") if h.strip()]
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=_trusted_proxy_hosts)

# Deny-by-default authorization for mutating /dashboard/api requests.  Added
# BEFORE SessionMiddleware on purpose: add_middleware inserts at the front, so
# the session middleware ends up outside this one and request.session is set.
from server.dashboard_authz import DashboardAuthzMiddleware
app.add_middleware(DashboardAuthzMiddleware)

# Encrypted session cookie required by both OAuth PKCE state and the session-based
# auth check in server/auth.py.  https_only defaults to False so local HTTP dev works;
# set SESSION_SECURE_COOKIE=true behind TLS in production.
from starlette.middleware.sessions import SessionMiddleware
_session_secure = os.getenv("SESSION_SECURE_COOKIE", "false").lower() in ("true", "1", "yes")
if _ENFORCE_SECURE:
    _session_secure = True
app.add_middleware(
    SessionMiddleware,
    secret_key=_SECRET_KEY,
    https_only=_session_secure,
    same_site="lax",
)

# Content-Security-Policy on HTML responses (enforced unless CSP_MODE says otherwise)
from server.csp import add_csp_header, report_router as csp_report_router
app.middleware("http")(add_csp_header)

# Rate limit middleware (optional, enable with RATE_LIMIT_ENABLED=true)
if os.getenv("RATE_LIMIT_ENABLED", "false").lower() in ("true", "1", "yes"):
    from server.rate_limit_middleware import RateLimitMiddleware
    app.add_middleware(RateLimitMiddleware)

# The largest request body taken (MAX_REQUEST_BYTES), before any middleware reads one
from server.body_limit import BodyLimitMiddleware
app.add_middleware(BodyLimitMiddleware)

# Outermost: how long the event loop is held and by which requests (EVENT_LOOP_LAG_WARN_MS)
from server.loop_monitor import LoopMonitorMiddleware
app.add_middleware(LoopMonitorMiddleware)

from shared.utils.server_control_service import ServerControlService

# Initialize servers after app setup
initialize_mcp_servers()
initialize_dashboard_server()
initialize_trigger_runner()

import atexit as _atexit
_atexit.register(lambda: __import__(
    'shared.utils.trigger_runner', fromlist=['get_trigger_runner']
).get_trigger_runner().shutdown())


# ---------- Custom exception handler ----------
@app.exception_handler(HTTPException)
async def custom_http_exception_handler(request: Request, exc: HTTPException) -> Response:
    if exc.status_code == 401 and exc.headers and "WWW-Authenticate" in exc.headers:
        return Response(
            content='{"detail":"' + exc.detail + '"}',
            status_code=401,
            headers={"WWW-Authenticate": exc.headers["WWW-Authenticate"]},
            media_type="application/json",
        )
    return await http_exception_handler(request, exc)


# Handle Chrome DevTools requests
@app.get("/.well-known/appspecific/com.chrome.devtools.json")
def chrome_devtools() -> Response:
    return Response(status_code=404)


# ---------- Health check ----------
@app.get("/health", tags=["System"], response_model=None)
async def health_check() -> Union[Response, Dict[str, Any]]:
    """Health check endpoint (no auth required)."""
    image_status = "available" if image_mcp_server and image_mcp_server.image_mcp_available else "unavailable"
    gdrive_status = "available" if gdrive_mcp_server and gdrive_mcp_server.gdrive_mcp_available else "unavailable"
    dashboard_status = "available" if dashboard_server else "unavailable"
    database_ok = await asyncio.to_thread(get_database_client().is_connected)
    body = {
        "status": "healthy" if database_ok else "unhealthy",
        "service": "mate-auth",
        "database": "available" if database_ok else "unavailable",
        "image_mcp": image_status,
        "gdrive_mcp": gdrive_status,
        "dashboard": dashboard_status,
    }
    if not database_ok:
        return JSONResponse(status_code=503, content=body)
    return body


# ---------- Admin documentation ----------
from server.auth import get_auth_user
from fastapi import Depends
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.openapi.docs import get_swagger_ui_html, get_redoc_html


@app.get("/admin-openapi.json", include_in_schema=False)
def get_admin_openapi_schema(username: str = Depends(get_auth_user)) -> JSONResponse:
    return JSONResponse(app.openapi())


@app.get("/admin-docs", include_in_schema=False)
def get_admin_documentation(request: Request, username: str = Depends(get_auth_user)) -> HTMLResponse:
    page = get_swagger_ui_html(
        openapi_url="/admin-openapi.json",
        title=f"{app.title} - Admin API Documentation",
        swagger_favicon_url="/static/favicon.svg",
        swagger_ui_parameters={"persistAuthorization": True, "displayRequestDuration": True, "filter": True},
    )
    # Swagger UI starts from an inline script, which the policy runs only with the nonce
    from server.csp import nonce_inline_scripts
    return HTMLResponse(nonce_inline_scripts(page.body.decode(), request.state.csp_nonce))


@app.get("/admin-redoc", include_in_schema=False)
def get_admin_redoc(username: str = Depends(get_auth_user)) -> HTMLResponse:
    return get_redoc_html(
        openapi_url="/admin-openapi.json",
        title=f"{app.title} - Admin API Documentation",
        redoc_favicon_url="/static/favicon.svg",
    )


# ---------- Service Worker (PWA) - must be at root for scope ----------
from fastapi.responses import FileResponse

@app.get("/sw.js", include_in_schema=False)
def service_worker() -> Response:
    """Serve service worker at root for PWA scope."""
    sw_path = project_root / "static" / "sw.js"
    if sw_path.exists():
        return FileResponse(sw_path, media_type="application/javascript")
    return Response(status_code=404)


# ---------- Include routers ----------
from server.auth_routes import router as auth_router
from server.app_auth_routes import router as app_auth_router, dashboard_router as connected_apps_router
from server.connection_routes import router as connection_router, dashboard_router as connected_accounts_router
from server.client_routes import router as client_router
from server.client_knowledge_routes import router as client_knowledge_router
from server.oauth_routes import router as oauth_router
from server.proxy_routes import router as proxy_router
from server.browser_routes import router as browser_router
from server.knowledge_routes import router as knowledge_router
from server.memory_routes import router as memory_router, profile_router as profile_facts_router
from server.handoff_routes import router as handoff_router
from server.client_app_routes import router as client_app_router
from server.openai_routes import router as openai_router
from server.widget_routes import (
    router as widget_router,
    admin_api_router as widget_admin_api_router,
    dashboard_widget_router,
    configure_widget_proxy,
    public_artifacts_router,
)
from server.wizard_routes import router as wizard_router
from server.slack_routes import router as slack_router, dashboard_router as slack_dashboard_router
from server.telegram_routes import router as telegram_router
from server.whatsapp_routes import router as whatsapp_router
from server.channel_link_routes import router as channel_link_router
from server.docs_routes import router as docs_router
from server.workspace_routes import router as workspace_router
from server.model_group_routes import router as model_group_router
from server.platform_workspace_routes import router as platform_workspace_router
from server.member_routes import router as member_router
from server.invitation_routes import router as invitation_router
from server.workspace_model_routes import router as workspace_model_router

configure_widget_proxy(ADK_HOST, ADK_PORT)

app.include_router(auth_router)
app.include_router(app_auth_router)
app.include_router(connected_apps_router)
app.include_router(connection_router)
app.include_router(connected_accounts_router)
app.include_router(client_router)
app.include_router(client_knowledge_router)
app.include_router(oauth_router)
app.include_router(openai_router)
app.include_router(widget_router)
app.include_router(widget_admin_api_router)
app.include_router(dashboard_widget_router)
app.include_router(client_app_router)
app.include_router(wizard_router)
app.include_router(slack_router)
app.include_router(telegram_router)
app.include_router(whatsapp_router)
app.include_router(channel_link_router)
app.include_router(slack_dashboard_router)
app.include_router(docs_router)
app.include_router(workspace_router)
app.include_router(platform_workspace_router)
app.include_router(model_group_router)
app.include_router(member_router)
app.include_router(invitation_router)
app.include_router(workspace_model_router)
app.include_router(knowledge_router)
app.include_router(memory_router)
app.include_router(profile_facts_router)
app.include_router(handoff_router)
app.include_router(public_artifacts_router)
app.include_router(csp_report_router)
app.include_router(proxy_router)
app.include_router(browser_router)


# ---------- Shutdown Hooks ----------
@app.on_event("shutdown")
def shutdown_event() -> None:
    logger.info("Shutdown event triggered: stopping ADK server...")
    try:
        from shared.utils.server_control_service import ServerControlService
        sc = ServerControlService(
            adk_host=ADK_HOST,
            adk_port=ADK_PORT,
            session_service_uri=SESSION_SERVICE_URI,
        )
        sc.stop_adk_server()
    except Exception as e:
        logger.warning("Error stopping ADK server during shutdown event: %s", e)


# ---------- Entry point ----------
if __name__ == "__main__":
    # In production, a deploy that cannot reach its database must fail rather
    # than serve an empty dashboard. DatabaseClient retries before giving up.
    if IS_PRODUCTION and not get_database_client().is_connected():
        logger.error("Database is unavailable; refusing to start with MATE_ENV=production.")
        sys.exit(1)

    server_control = ServerControlService(
        adk_host=ADK_HOST,
        adk_port=ADK_PORT,
        session_service_uri=SESSION_SERVICE_URI,
    )

    # Register Python atexit shutdown hook for standard termination
    import atexit as _atexit
    _atexit.register(lambda: server_control.stop_adk_server())

    # Users' agent roles to their memberships, once, and no membership for a pending
    # user (shared/utils/workspaces.py); before the agent server starts, so neither
    # process adds the same member at once
    from shared.utils.workspaces import run_member_sync
    run_member_sync(get_database_client())

    def start_adk_in_thread() -> None:
        result = server_control.start_adk_server()
        if not result.get("success", True):
            logger.warning("ADK server startup: %s", result.get("message", "Unknown error"))

    adk_thread = threading.Thread(target=start_adk_in_thread, daemon=True)
    adk_thread.start()

    # Secrets stored before MATE_SECRET_KEY was set; small tables, so before serving
    _encrypt_stored_secrets()

    # project_id and workspace_id on log rows written before V044 and V046; once,
    # beside the server
    from shared.utils.log_projects import start_backfill_thread
    start_backfill_thread()

    time.sleep(3)

    logger.info("Starting authenticated server on port 8000")
    logger.info("ADK server will be available on port %s", ADK_PORT)
    logger.info("Username: %s", AUTH_USERNAME)

    log_level = os.getenv("LOG_LEVEL", "info").lower()
    if log_level not in ["critical", "error", "warning", "info", "debug", "trace"]:
        log_level = "info"
    access_log = os.getenv("ACCESS_LOG", "true").lower() != "false"
    # What is loaded by now lives as long as the process. Frozen, it is out of the collector's
    # full passes, which otherwise scan it all and hold the event loop for hundreds of ms
    gc.collect()
    gc.freeze()
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level=log_level, access_log=access_log)
