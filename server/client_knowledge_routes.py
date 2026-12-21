"""
A person's own folder as a knowledge source (#587, 3.1): the routes an app such as MATE
Workroom uses, under /api/client/knowledge (docs/dev/client-contract.md). The work is in
shared/utils/client_knowledge.py.

Every route is the caller's own: a source of anyone else, of another workspace, or of
another kind is a 404. A source is made in the project of a root agent the caller may
chat with, and only the caller's runs search it until an admin allows the owner's
request to share it.

    GET    /api/client/knowledge/sources?agent=   the caller's folders
    POST   /api/client/knowledge/sources           a new one: {"agent", "name"}
    DELETE /api/client/knowledge/sources/{id}
    POST   /api/client/knowledge/sources/{id}/manifest    {"documents": [{"path", "hash"}]}
    PUT    /api/client/knowledge/sources/{id}/documents   {"documents": [{"path", "title", "text", "hash"}]}
    PUT    /api/client/knowledge/sources/{id}/sharing     {"share": true | false}
"""

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from server.member_routes import open_session
from server.request_context import RequestContext, get_api_request_context
from shared.utils import audit_service, client_knowledge, knowledge_store
from shared.utils.models import KnowledgeDocument, KnowledgeSource

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/client/knowledge", tags=["Client"])

MAX_NAME = 255


def _audit(ctx: RequestContext, action: str, source: KnowledgeSource, details: Dict[str, Any],
           request: Request) -> None:
    audit_service.log(ctx.user_id, action, "knowledge_source", resource_id=str(source.id),
                      details={"name": source.name, "kind": source.kind, **details}, request=request,
                      project_id=source.project_id, workspace_id=ctx.workspace_id)


def _chat_agent(request: Request, ctx: RequestContext, agent: Any) -> Dict[str, Any]:
    """A root agent of the workspace the caller may chat with, else 404."""
    dashboard = getattr(request.app.state, "dashboard_server", None)
    if dashboard is None:
        raise HTTPException(status_code=503, detail="The dashboard is not available")
    configs = dashboard._get_all_agent_configs(workspace_id=ctx.workspace_id)
    config = next((c for c in dashboard._chat_agents(ctx, configs) if c["name"] == agent), None)
    if config is None or config.get("project_id") is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return config


def _own(session: Session, ctx: RequestContext, source_id: int) -> KnowledgeSource:
    source = client_knowledge.own_source(session, ctx.workspace_id, ctx.user_id, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Knowledge source not found")
    return source


def _documents(session: Session, source_id: int) -> int:
    return session.query(KnowledgeDocument.id).filter_by(source_id=source_id).count()


def _limit(e: client_knowledge.LimitError, status_code: int = 413) -> JSONResponse:
    return JSONResponse(status_code=status_code,
                        content={"detail": str(e), "limit": e.limit, "limits": client_knowledge.LIMITS})


def _body(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="The body must be a JSON object")
    return raw


@router.get("/sources")
def list_own_sources(request: Request, agent: Optional[str] = Query(None, max_length=255),
                     ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The caller's folders in the workspace, or in the project of one agent, and the limits."""
    project_id = _chat_agent(request, ctx, agent)["project_id"] if agent is not None else None
    session = open_session()
    try:
        sources = client_knowledge.own_sources(session, ctx.workspace_id, ctx.user_id, project_id)
        return {"sources": [client_knowledge.public(s, _documents(session, s.id)) for s in sources],
                "limits": client_knowledge.LIMITS}
    finally:
        session.close()


@router.post("/sources", status_code=201)
def create_own_source(request: Request, raw: Any = Body(...),
                      ctx: RequestContext = Depends(get_api_request_context)) -> Any:
    """A new folder of the caller's in the project of an agent they may chat with. 409,
    with the limits, past sources_per_project."""
    body = _body(raw)
    name = body.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_NAME:
        raise HTTPException(status_code=400, detail=f"name must be text of 1 to {MAX_NAME} characters")
    config = _chat_agent(request, ctx, body.get("agent"))
    session = open_session()
    try:
        try:
            source = client_knowledge.create(session, ctx.workspace_id, config["project_id"], ctx.user_id,
                                             name.strip())
        except client_knowledge.LimitError as e:
            return _limit(e, 409)
        session.commit()
        _audit(ctx, "knowledge_source.create", source, {"agent": config["name"]}, request)
        return client_knowledge.public(source, 0)
    finally:
        session.close()


@router.delete("/sources/{source_id}")
def delete_own_source(source_id: int, request: Request,
                      ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    session = open_session()
    try:
        source = _own(session, ctx, source_id)
        documents = _documents(session, source.id)
        knowledge_store.delete_source(session, source)
        session.commit()
        _audit(ctx, "knowledge_source.delete", source, {"documents": documents}, request)
        return {"deleted": source_id, "documents": documents}
    finally:
        session.close()


@router.post("/sources/{source_id}/manifest")
def own_source_manifest(source_id: int, raw: Any = Body(...),
                        ctx: RequestContext = Depends(get_api_request_context)) -> Any:
    """The folder as it is now: deletes what it no longer has, and answers which paths to
    send. 413, with the limits, past documents."""
    session = open_session()
    try:
        source = _own(session, ctx, source_id)
        body = _body(raw)
        try:
            answer = client_knowledge.manifest(session, source, body.get("documents"))
        except client_knowledge.LimitError as e:
            return _limit(e)
        except client_knowledge.RequestError as e:
            raise HTTPException(status_code=400, detail=str(e))
        session.commit()
        return answer
    finally:
        session.close()


@router.put("/sources/{source_id}/documents")
def put_own_documents(source_id: int, raw: Any = Body(...),
                      ctx: RequestContext = Depends(get_api_request_context)) -> Any:
    """Writes documents' texts, at most LIMITS["batch"]: each split, and embedded when the
    source has a model. 413, with the limits, past one; nothing is written then."""
    session = open_session()
    try:
        source = _own(session, ctx, source_id)
        body = _body(raw)
        try:
            answer = client_knowledge.write(session, source, client_knowledge.checked_documents(body.get("documents")))
        except client_knowledge.LimitError as e:
            session.rollback()
            return _limit(e)
        except client_knowledge.RequestError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except knowledge_store.KnowledgeLimitError as e:
            session.rollback()
            raise HTTPException(status_code=409, detail=str(e))
        session.commit()
        return answer
    finally:
        session.close()


@router.put("/sources/{source_id}/sharing")
def share_own_source(source_id: int, request: Request, raw: Any = Body(...),
                     ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """{"share": true} asks an admin to share the folder with the project; false keeps it,
    or makes it again, the caller's own."""
    session = open_session()
    try:
        source = _own(session, ctx, source_id)
        share = _body(raw).get("share")
        if not isinstance(share, bool):
            raise HTTPException(status_code=400, detail="share must be true or false")
        before = source.sharing
        if not share:
            source.sharing = None
        elif before is None:
            source.sharing = knowledge_store.REQUESTED
        session.commit()
        if source.sharing != before:
            _audit(ctx, "knowledge_source.sharing", source, {"sharing": source.sharing}, request)
        return client_knowledge.public(source, _documents(session, source.id))
    finally:
        session.close()
