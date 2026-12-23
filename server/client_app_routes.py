"""
Client apps and their keys, on the App keys page (#649, part 1; shared/utils/client_apps.py):

    GET    /dashboard/api/client-apps                                     apps, and the agents they may be given
    POST   /dashboard/api/client-apps                                     a new app
    PUT    /dashboard/api/client-apps/{client_app_id}                     its name and agents
    DELETE /dashboard/api/client-apps/{client_app_id}                     the app with its keys
    POST   /dashboard/api/client-apps/{client_app_id}/keys                a new key, shown once
    DELETE /dashboard/api/client-apps/{client_app_id}/keys/{app_key_id}   revoke a key

For the workspace's admins (server/dashboard_authz.py). Each route keeps to the
current workspace's apps and agents.
"""

from typing import Any, Dict, Iterator, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from server.request_context import RequestContext, get_api_request_context
from shared.utils import audit_service, client_apps
from shared.utils.database_client import get_database_client
from shared.utils.models import ClientApp, ClientAppAgent, ClientAppKey

router = APIRouter(prefix="/dashboard/api/client-apps", tags=["Dashboard - App Keys"])

# Generous for versions of one app in use at once; a list that grows past it is a leak
MAX_KEYS = 50


class AppBody(BaseModel):
    name: str = Field("", max_length=255)
    agents: List[str] = []


class KeyBody(BaseModel):
    name: str = Field("", max_length=255)


def _db() -> Iterator[Session]:
    session = get_database_client().get_session()
    if not session:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        yield session
    finally:
        session.close()


def _app(session: Session, ctx: RequestContext, client_app_id: int) -> ClientApp:
    app = session.query(ClientApp).filter(
        ClientApp.id == client_app_id, ClientApp.workspace_id == ctx.workspace_id).first()
    if app is None:
        raise HTTPException(status_code=404, detail="App not found")
    return app


def _named(name: str) -> str:
    if not name.strip():
        raise HTTPException(status_code=400, detail="A name is required")
    return name.strip()


def _checked_agents(session: Session, ctx: RequestContext, names: List[str]) -> List[str]:
    """The agents an app is to be given: 404 for one that isn't an exposed root agent of
    the workspace, 400 for one whose tree runs code."""
    if not names:
        raise HTTPException(status_code=400, detail="Choose at least one agent")
    known = {agent["name"]: agent for agent in client_apps.callable_agents(session, ctx.workspace_id)}
    for name in names:
        if name not in known:
            raise HTTPException(status_code=404,
                                detail=f"'{name}' is not a root agent of this workspace exposed as a model")
        if known[name]["runs_code"]:
            raise HTTPException(status_code=400, detail=(
                f"'{name}' can't be given to an app: {', '.join(known[name]['runs_code'])} runs code on the "
                "server, and anyone can take a key out of an app"))
    return names


def _iso(value: Any) -> Any:
    """Stored as naive UTC; sent as UTC, so the page shows the reader's time."""
    return f"{value.isoformat()}Z" if value else None


def _key_view(key: ClientAppKey) -> Dict[str, Any]:
    return {"id": key.id, "name": key.name, "key_prefix": key.key_prefix, "created_by": key.created_by,
            "created_at": _iso(key.created_at), "last_used_at": _iso(key.last_used_at)}


def _app_view(session: Session, app: ClientApp) -> Dict[str, Any]:
    return {
        "id": app.id, "name": app.name, "created_at": _iso(app.created_at),
        # What its users' ids in Usage and Session Tracking start with
        "user_prefix": client_apps.user_prefix(app.id),
        "agents": [name for (name,) in session.query(ClientAppAgent.agent_name).filter(
            ClientAppAgent.app_id == app.id).order_by(ClientAppAgent.agent_name)],
        "keys": [_key_view(key) for key in session.query(ClientAppKey).filter(
            ClientAppKey.app_id == app.id).order_by(ClientAppKey.id.desc())],
    }


def _audit(ctx: RequestContext, action: str, app: Dict[str, Any], details: Dict[str, Any], request: Request) -> None:
    audit_service.log(ctx.user_id, action, audit_service.RESOURCE_CLIENT_APP, resource_id=str(app["id"]),
                      details={"name": app["name"], **details}, request=request, workspace_id=ctx.workspace_id)


@router.get("")
def list_client_apps(ctx: RequestContext = Depends(get_api_request_context),
                     session: Session = Depends(_db)) -> Dict[str, Any]:
    apps = session.query(ClientApp).filter(
        ClientApp.workspace_id == ctx.workspace_id).order_by(ClientApp.name, ClientApp.id).all()
    return {"apps": [_app_view(session, app) for app in apps],
            "agents": client_apps.callable_agents(session, ctx.workspace_id), "role": client_apps.ROLE}


@router.post("")
def create_client_app(body: AppBody, request: Request, ctx: RequestContext = Depends(get_api_request_context),
                      session: Session = Depends(_db)) -> Dict[str, Any]:
    name = _named(body.name)
    agents = _checked_agents(session, ctx, body.agents)
    app = ClientApp(workspace_id=ctx.workspace_id, name=name, created_by=ctx.user_id)
    session.add(app)
    session.flush()
    client_apps.set_agents(session, app, agents)
    session.commit()
    view = _app_view(session, app)
    _audit(ctx, audit_service.ACTION_CLIENT_APP_CREATE, view, {"agents": view["agents"]}, request)
    return {"app": view}


@router.put("/{client_app_id}")
def update_client_app(client_app_id: int, body: AppBody, request: Request,
                      ctx: RequestContext = Depends(get_api_request_context),
                      session: Session = Depends(_db)) -> Dict[str, Any]:
    app = _app(session, ctx, client_app_id)
    app.name = _named(body.name)
    client_apps.set_agents(session, app, _checked_agents(session, ctx, body.agents))
    session.commit()
    view = _app_view(session, app)
    _audit(ctx, audit_service.ACTION_CLIENT_APP_UPDATE, view, {"agents": view["agents"]}, request)
    return {"app": view}


@router.delete("/{client_app_id}")
def delete_client_app(client_app_id: int, request: Request, ctx: RequestContext = Depends(get_api_request_context),
                      session: Session = Depends(_db)) -> Dict[str, Any]:
    app = _app(session, ctx, client_app_id)
    view = _app_view(session, app)
    client_apps.delete_app(session, app)
    session.commit()
    _audit(ctx, audit_service.ACTION_CLIENT_APP_DELETE, view, {"keys": len(view["keys"])}, request)
    return {"success": True}


@router.post("/{client_app_id}/keys")
def create_app_key(client_app_id: int, body: KeyBody, request: Request,
                   ctx: RequestContext = Depends(get_api_request_context),
                   session: Session = Depends(_db)) -> Dict[str, Any]:
    """A new key beside the app's others. Its text is in this answer only."""
    app = _app(session, ctx, client_app_id)
    name = _named(body.name)
    if session.query(ClientAppKey).filter(ClientAppKey.app_id == app.id).count() >= MAX_KEYS:
        raise HTTPException(status_code=409, detail=f"An app has at most {MAX_KEYS} keys. Revoke one no version uses.")
    row, key = client_apps.new_key(session, app.id, name, ctx.user_id)
    session.commit()
    _audit(ctx, audit_service.ACTION_CLIENT_APP_KEY_CREATE, {"id": app.id, "name": app.name},
           {"key": name, "key_prefix": row.key_prefix}, request)
    return {"key": _key_view(row), "secret": key}


@router.delete("/{client_app_id}/keys/{app_key_id}")
def revoke_app_key(client_app_id: int, app_key_id: int, request: Request,
                   ctx: RequestContext = Depends(get_api_request_context),
                   session: Session = Depends(_db)) -> Dict[str, Any]:
    app = _app(session, ctx, client_app_id)
    row = session.query(ClientAppKey).filter(ClientAppKey.id == app_key_id, ClientAppKey.app_id == app.id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Key not found")
    details = {"key": row.name, "key_prefix": row.key_prefix}
    session.delete(row)
    session.commit()
    _audit(ctx, audit_service.ACTION_CLIENT_APP_KEY_REVOKE, {"id": app.id, "name": app.name}, details, request)
    return {"success": True}
