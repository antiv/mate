"""
Knowledge sources of a project (#555, 2.1): the routes the Knowledge page (2.3) uses.

An admin of the workspace (DashboardAuthzMiddleware) lists, creates, edits and
deletes the sources of the workspace's projects, uploads files to an upload source,
asks for a sync, lists a source's documents and tries a search. A source of another
workspace's project is a 404. Credentials are written, never read back: a source
says only whether it has them. Every change writes an audit entry, without the
credentials.

The work is in shared/utils/knowledge_sync.py and knowledge_store.py.

A person's own folder (kind client, #587 3.1, server/client_knowledge_routes.py) is
listed with its owner, and deleted, renamed or synced like any source. Its documents
are not shown, and Try doesn't search it, until an admin allows the owner's request to
share it (sharing).
"""

import json
import logging
from typing import Any, Dict, List, Optional, Union

from fastapi import APIRouter, Body, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session

from server.member_routes import open_session
from server.request_context import RequestContext, get_api_request_context
from shared.utils import audit_service, knowledge_store, knowledge_sync
from shared.utils.knowledge_text import MAX_FILE_BYTES, TextError
from shared.utils.models import KnowledgeDocument, KnowledgeSource
from shared.utils.workspaces import project_in_workspace

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/dashboard/api/knowledge", tags=["Dashboard - Knowledge"])

MAX_NAME = 255
MAX_DOCUMENTS_LISTED = 1000
MAX_RESULTS = knowledge_store.MAX_RESULTS


def _audit(ctx: RequestContext, action: str, source: KnowledgeSource, details: Dict[str, Any],
           request: Request) -> None:
    audit_service.log(ctx.user_id, action, "knowledge_source", resource_id=str(source.id),
                      details={"name": source.name, "kind": source.kind, **details}, request=request,
                      project_id=source.project_id, workspace_id=ctx.workspace_id)


def _source(session: Session, ctx: RequestContext, source_id: int) -> KnowledgeSource:
    source = session.query(KnowledgeSource).filter(KnowledgeSource.id == source_id,
                                                   KnowledgeSource.workspace_id == ctx.workspace_id).first()
    if source is None:
        raise HTTPException(status_code=404, detail="Knowledge source not found")
    return source


def _readable(source: KnowledgeSource) -> KnowledgeSource:
    """A person's own folder's documents are theirs until it is shared: 404."""
    if source.owner_user_id is not None and source.sharing != knowledge_store.SHARED:
        raise HTTPException(status_code=404, detail="Knowledge source not found")
    return source


def _project(session: Session, ctx: RequestContext, project_id: Any) -> int:
    if isinstance(project_id, bool) or not isinstance(project_id, int):
        raise HTTPException(status_code=400, detail="project_id must be a project's id")
    if project_in_workspace(session, ctx.workspace_id, project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project_id


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_NAME:
        raise HTTPException(status_code=400, detail=f"name must be text of 1 to {MAX_NAME} characters")
    return value.strip()


def _model(value: Any) -> Optional[str]:
    """A source's own embedding model: None follows KNOWLEDGE_EMBEDDING_MODEL, `off` is none."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 255:
        raise HTTPException(status_code=400, detail="embedding_model must be a model's name, or off")
    return value.strip() or None


def _body(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="The body must be a JSON object")
    return raw


@router.get("/sources")
def list_sources(project_id: Optional[int] = None,
                 ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """The workspace's sources, of one project when project_id is given."""
    session = open_session()
    try:
        found = session.query(KnowledgeSource).filter(KnowledgeSource.workspace_id == ctx.workspace_id)
        if project_id is not None:
            found = found.filter(KnowledgeSource.project_id == project_id)
        return {"sources": [knowledge_sync.public(session, s) for s in found.order_by(KnowledgeSource.name)],
                "kinds": list(knowledge_sync.KINDS),
                "default_embedding_model": knowledge_store.default_embedding_model()}
    finally:
        session.close()


@router.post("/sources", status_code=201)
def create_source(request: Request, raw: Any = Body(...),
                  ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """A new source of a project of the workspace. A source with a schedule syncs on it;
    another syncs when asked."""
    body = _body(raw)
    session = open_session()
    try:
        project_id = _project(session, ctx, body.get("project_id"))
        kind = body.get("kind")
        try:
            config, credentials = knowledge_sync.checked_settings(
                kind, body.get("config"), body.get("credentials"), ctx.workspace_id)
            schedule = knowledge_sync.checked_schedule(body.get("schedule"))
        except knowledge_sync.SourceError as e:
            raise HTTPException(status_code=400, detail=str(e))
        source = KnowledgeSource(
            workspace_id=ctx.workspace_id, project_id=project_id, kind=kind, name=_name(body.get("name")),
            embedding_model=_model(body.get("embedding_model")), config=json.dumps(config),
            credentials=json.dumps(credentials) if credentials else None, schedule=schedule,
            next_sync_at=knowledge_sync.next_run(schedule), status="idle", created_by=ctx.user_id)
        session.add(source)
        session.commit()
        _audit(ctx, "knowledge_source.create", source,
               {"config": config, "schedule": schedule, "embedding_model": source.embedding_model}, request)
        return knowledge_sync.public(session, source)
    finally:
        session.close()


@router.get("/sources/{source_id}")
def get_source(source_id: int, ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    session = open_session()
    try:
        return knowledge_sync.public(session, _source(session, ctx, source_id))
    finally:
        session.close()


@router.put("/sources/{source_id}")
def update_source(source_id: int, request: Request, raw: Any = Body(...),
                  ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Changes a source's name, config, credentials, schedule or embedding model. Leaving
    out credentials keeps them. A new embedding model embeds the chunks in a sync."""
    body = _body(raw)
    session = open_session()
    try:
        source = _source(session, ctx, source_id)
        changed: Dict[str, Any] = {}
        if "name" in body:
            source.name = _name(body["name"])
            changed["name"] = source.name
        if "config" in body or body.get("credentials") is not None:
            try:
                config, credentials = knowledge_sync.checked_settings(
                    source.kind, body.get("config", knowledge_sync.config_of(source)), body.get("credentials"),
                    ctx.workspace_id, stored_credentials=knowledge_sync.credentials_of(source))
            except knowledge_sync.SourceError as e:
                raise HTTPException(status_code=400, detail=str(e))
            source.config = json.dumps(config)
            source.credentials = json.dumps(credentials) if credentials else None
            changed["config"] = config
            if body.get("credentials") is not None:
                changed["credentials"] = "replaced"
                # A carried source waits for its key with no next sync (knowledge_carry)
                if source.next_sync_at is None:
                    source.next_sync_at = knowledge_sync.next_run(source.schedule)
        if "schedule" in body:
            try:
                source.schedule = knowledge_sync.checked_schedule(body["schedule"])
            except knowledge_sync.SourceError as e:
                raise HTTPException(status_code=400, detail=str(e))
            source.next_sync_at = knowledge_sync.next_run(source.schedule)
            changed["schedule"] = source.schedule
        model_changed = False
        if "embedding_model" in body:
            model = _model(body["embedding_model"])
            model_changed = model != source.embedding_model
            source.embedding_model = model
            changed["embedding_model"] = model
        session.commit()
        if changed:
            _audit(ctx, "knowledge_source.update", source, changed, request)
        if model_changed and knowledge_sync.claim(session, source.id):
            knowledge_sync.start_sync(source.id)
        return knowledge_sync.public(session, _source(session, ctx, source_id))
    finally:
        session.close()


@router.delete("/sources/{source_id}")
def delete_source(source_id: int, request: Request,
                  ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Deletes a source with its documents and chunks."""
    session = open_session()
    try:
        source = _source(session, ctx, source_id)
        if source.status == "syncing" and not _stale(source):
            raise HTTPException(status_code=409, detail="The source is syncing; delete it when the sync ends")
        documents = session.query(KnowledgeDocument.id).filter_by(source_id=source.id).count()
        knowledge_store.delete_source(session, source)
        session.commit()
        _audit(ctx, "knowledge_source.delete", source, {"documents": documents}, request)
        return {"deleted": source_id, "documents": documents}
    finally:
        session.close()


def _stale(source: KnowledgeSource) -> bool:
    return knowledge_sync.claim_is_stale(source)


@router.post("/sources/{source_id}/sync", status_code=202)
def sync_source(source_id: int, request: Request,
                ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Starts a sync of the source in the background (Sync now); 409 while one runs."""
    session = open_session()
    try:
        source = _source(session, ctx, source_id)
        if not knowledge_sync.claim(session, source.id):
            raise HTTPException(status_code=409, detail="The source is syncing already")
        _audit(ctx, "knowledge_source.sync", source, {}, request)
        knowledge_sync.start_sync(source.id)
        return {"id": source.id, "status": "syncing"}
    finally:
        session.close()


@router.post("/sources/{source_id}/files", status_code=201)
def upload_file(source_id: int, request: Request, file: Union[UploadFile, str, None] = File(None),
                ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Adds a file to an upload source, or replaces the one of the same name; its text is
    split, and embedded when the source has a model. The form's field is checked here,
    after the source, so another workspace's source is a 404 whatever is sent."""
    session = open_session()
    try:
        source = _source(session, ctx, source_id)
        if source.kind != "upload":
            raise HTTPException(status_code=400, detail="Files are uploaded only to a source of kind upload")
        if not hasattr(file, "file"):
            raise HTTPException(status_code=400, detail="Send the file in the form field file")
        data = file.file.read(MAX_FILE_BYTES + 1)
        try:
            document, changed = knowledge_sync.add_upload(session, source, file.filename or "", data)
        except (knowledge_sync.SourceError, TextError) as e:
            # Most of add_upload's messages name the file already
            message = str(e)
            raise HTTPException(status_code=400, detail=message if file.filename and file.filename in message
                                else f"{file.filename}: {message}")
        except knowledge_store.KnowledgeLimitError as e:
            raise HTTPException(status_code=409, detail=str(e))
        session.commit()
        _audit(ctx, "knowledge_source.upload", source, {"file": document.external_id, "changed": changed},
               request)
        return {"document_id": document.id, "name": document.external_id, "changed": changed}
    finally:
        session.close()


@router.get("/sources/{source_id}/documents")
def list_documents(source_id: int, ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """A source's documents, with their chunks, at most MAX_DOCUMENTS_LISTED."""
    from sqlalchemy import func
    from shared.utils.models import KnowledgeChunk
    session = open_session()
    try:
        source = _readable(_source(session, ctx, source_id))
        counts = dict(session.query(KnowledgeChunk.document_id, func.count(KnowledgeChunk.id)).filter(
            KnowledgeChunk.source_id == source.id).group_by(KnowledgeChunk.document_id).all())
        documents = session.query(KnowledgeDocument).filter_by(source_id=source.id).order_by(
            KnowledgeDocument.title, KnowledgeDocument.id).limit(MAX_DOCUMENTS_LISTED).all()
        return {"documents": [{
            "id": d.id, "external_id": d.external_id, "title": d.title, "url": d.url,
            "chunks": counts.get(d.id, 0), "version": d.version,
            "updated_at": d.updated_at.isoformat() if d.updated_at else None,
        } for d in documents], "total": session.query(KnowledgeDocument.id).filter_by(source_id=source.id).count()}
    finally:
        session.close()


@router.delete("/sources/{source_id}/documents/{document_id}")
def delete_document(source_id: int, document_id: int, request: Request,
                    ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Deletes one document of a source. A synced source makes it again at its next sync
    while the source still has it."""
    session = open_session()
    try:
        source = _readable(_source(session, ctx, source_id))
        document = session.query(KnowledgeDocument).filter_by(id=document_id, source_id=source.id).first()
        if document is None:
            raise HTTPException(status_code=404, detail="Document not found")
        knowledge_store.delete_document(session, document)
        session.commit()
        _audit(ctx, "knowledge_source.delete_document", source, {"document": document.external_id}, request)
        return {"deleted": document_id}
    finally:
        session.close()


@router.post("/sources/{source_id}/sharing")
def allow_sharing(source_id: int, request: Request, raw: Any = Body(...),
                  ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """{"allow": true} shares a person's own folder with its project, once its owner asked
    (409 before); {"allow": false} makes it theirs alone again."""
    session = open_session()
    try:
        source = _source(session, ctx, source_id)
        allow = _body(raw).get("allow")
        if not isinstance(allow, bool):
            raise HTTPException(status_code=400, detail="allow must be true or false")
        if source.owner_user_id is None:
            raise HTTPException(status_code=400, detail="Only a person's own folder is shared this way")
        before = source.sharing
        if allow:
            if before is None:
                raise HTTPException(status_code=409, detail="Its owner hasn't asked to share it")
            source.sharing = knowledge_store.SHARED
        else:
            source.sharing = None
        session.commit()
        if source.sharing != before:
            _audit(ctx, "knowledge_source.sharing", source,
                   {"sharing": source.sharing, "owner": source.owner_user_id}, request)
        return knowledge_sync.public(session, source)
    finally:
        session.close()


@router.post("/search")
def search(raw: Any = Body(...), ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """What a query returns from a project's sources (the page's Try field)."""
    body = _body(raw)
    query = body.get("query")
    if not isinstance(query, str) or not query.strip() or len(query) > 2000:
        raise HTTPException(status_code=400, detail="query must be text of 1 to 2000 characters")
    k = body.get("k", 5)
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= MAX_RESULTS:
        raise HTTPException(status_code=400, detail=f"k must be a whole number from 1 to {MAX_RESULTS}")
    source_ids: Optional[List[int]] = body.get("source_ids")
    if source_ids is not None and (not isinstance(source_ids, list)
                                   or not all(isinstance(i, int) and not isinstance(i, bool) for i in source_ids)):
        raise HTTPException(status_code=400, detail="source_ids must be a list of sources' ids")
    session = open_session()
    try:
        project_id = _project(session, ctx, body.get("project_id"))
        results = knowledge_store.search(session, ctx.workspace_id, project_id, query.strip(), k=k,
                                         source_ids=source_ids)
        return {"results": results, "vector_way": knowledge_store.vector_way(session)}
    finally:
        session.close()
