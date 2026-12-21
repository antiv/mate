"""
A person's own knowledge source (#587, 3.1): a folder on their computer that an app,
such as MATE Workroom, sends as text. The routes are server/client_knowledge_routes.py.

A source of kind client has an owner (owner_user_id). It is in the project of an agent
the person may chat with, and only their own runs search it (knowledge_store.visible_to),
until the owner asks to share it (sharing 'requested') and an admin of the workspace
allows it ('yes'). The app extracts each file's text itself; the server never reads the
person's files or disk.

A sync is two calls:

- manifest: the whole folder as paths and the sha256 of each text. Documents no longer
  listed are deleted; the answer names the paths whose text is new or changed.
- documents: those texts, at most LIMITS["batch"] at a time, written and embedded as
  an upload's are.

Past a limit (LIMITS) the call changes nothing and raises LimitError, naming it.
"""

import hashlib
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import knowledge_store
from .models import KnowledgeChunk, KnowledgeDocument, KnowledgeSource

KIND = "client"
LIMITS = {
    "sources_per_project": 5,     # a person's own sources in one project
    "documents": 2000,            # documents of a source
    "document_chars": 1_000_000,  # text of a document
    "source_chars": 50_000_000,   # text of a source, its documents together
    "batch": 20,                  # documents in one call
}
MAX_PATH = 1000
MAX_TITLE = 500
_HEX = set("0123456789abcdef")


class LimitError(ValueError):
    """A request past one of LIMITS; `limit` names it."""

    def __init__(self, limit: str, message: str):
        super().__init__(message)
        self.limit = limit


class RequestError(ValueError):
    """A request of the wrong form."""


def _hash(value: Any) -> str:
    if not isinstance(value, str) or len(value) != 64 or not set(value) <= _HEX:
        raise RequestError("hash must be the sha256 of the text, 64 lowercase hex digits")
    return value


def _path(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_PATH:
        raise RequestError(f"path must be text of 1 to {MAX_PATH} characters")
    return value.strip()


def own_sources(session: Session, workspace_id: int, user_id: str,
                project_id: Optional[int] = None) -> List[KnowledgeSource]:
    found = session.query(KnowledgeSource).filter(
        KnowledgeSource.workspace_id == workspace_id, KnowledgeSource.kind == KIND,
        KnowledgeSource.owner_user_id == user_id)
    if project_id is not None:
        found = found.filter(KnowledgeSource.project_id == project_id)
    return found.order_by(KnowledgeSource.id).all()


def own_source(session: Session, workspace_id: int, user_id: str, source_id: int) -> Optional[KnowledgeSource]:
    """The person's own source of this id; None for anyone else's, or another workspace's."""
    return session.query(KnowledgeSource).filter(
        KnowledgeSource.id == source_id, KnowledgeSource.workspace_id == workspace_id,
        KnowledgeSource.kind == KIND, KnowledgeSource.owner_user_id == user_id).first()


def create(session: Session, workspace_id: int, project_id: int, user_id: str, name: str) -> KnowledgeSource:
    """A new source of the person's in the project. LimitError past sources_per_project."""
    if len(own_sources(session, workspace_id, user_id, project_id)) >= LIMITS["sources_per_project"]:
        raise LimitError("sources_per_project",
                         f"You have {LIMITS['sources_per_project']} folders in this project already")
    source = KnowledgeSource(workspace_id=workspace_id, project_id=project_id, kind=KIND, name=name,
                             config="{}", status="ok", owner_user_id=user_id, created_by=user_id)
    session.add(source)
    session.flush()
    return source


def manifest(session: Session, source: KnowledgeSource, entries: Any) -> Dict[str, Any]:
    """Deletes the documents the folder no longer has and answers the paths whose text
    the server needs: {"send": [...], "deleted": n, "kept": n}. The caller commits."""
    if not isinstance(entries, list):
        raise RequestError("documents must be a list of {path, hash}")
    if len(entries) > LIMITS["documents"]:
        raise LimitError("documents", f"A folder may hold at most {LIMITS['documents']} documents")
    wanted: Dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise RequestError("each document must be {path, hash}")
        wanted[_path(entry.get("path"))] = _hash(entry.get("hash"))
    stored = session.query(KnowledgeDocument).filter_by(source_id=source.id).all()
    deleted = 0
    have: Dict[str, str] = {}
    for document in stored:
        if document.external_id not in wanted:
            knowledge_store.delete_document(session, document)
            deleted += 1
        else:
            have[document.external_id] = document.content_hash
    send = [path for path, digest in wanted.items() if have.get(path) != digest]
    return {"send": send, "deleted": deleted, "kept": len(wanted) - len(send)}


def _chars(session: Session, source_id: int, leaving_out: List[str]) -> int:
    query = session.query(func.coalesce(func.sum(func.length(KnowledgeChunk.content)), 0)).join(
        KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id).filter(
        KnowledgeChunk.source_id == source_id)
    if leaving_out:
        query = query.filter(KnowledgeDocument.external_id.notin_(leaving_out))
    return int(query.scalar() or 0)


def checked_documents(items: Any) -> List[Tuple[str, str, str]]:
    """A batch's (path, title, text), each checked against its hash and the limits."""
    if not isinstance(items, list) or not items:
        raise RequestError("documents must be a list of {path, title, text, hash}")
    if len(items) > LIMITS["batch"]:
        raise LimitError("batch", f"Send at most {LIMITS['batch']} documents at a time")
    checked = []
    for item in items:
        if not isinstance(item, dict):
            raise RequestError("each document must be {path, title, text, hash}")
        path, text = _path(item.get("path")), item.get("text")
        if not isinstance(text, str):
            raise RequestError(f"{path}: text must be the document's text")
        if len(text) > LIMITS["document_chars"]:
            raise LimitError("document_chars",
                             f"{path}: a document may hold at most {LIMITS['document_chars']} characters")
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != _hash(item.get("hash")):
            raise RequestError(f"{path}: hash is not the sha256 of the text")
        title = item.get("title")
        title = title.strip()[:MAX_TITLE] if isinstance(title, str) and title.strip() else path[-MAX_TITLE:]
        checked.append((path, title, text))
    return checked


def write(session: Session, source: KnowledgeSource, documents: List[Tuple[str, str, str]]) -> Dict[str, Any]:
    """Writes the checked documents, chunked and embedded as an upload's. LimitError
    past documents or source_chars; KnowledgeLimitError past the project's scan. The
    caller commits."""
    paths = [path for path, _, _ in documents]
    existing = {r[0] for r in session.query(KnowledgeDocument.external_id).filter(
        KnowledgeDocument.source_id == source.id, KnowledgeDocument.external_id.in_(paths))}
    count = session.query(KnowledgeDocument.id).filter_by(source_id=source.id).count()
    if count + len(set(paths) - existing) > LIMITS["documents"]:
        raise LimitError("documents", f"A folder may hold at most {LIMITS['documents']} documents")
    if _chars(session, source.id, paths) + sum(len(t) for _, _, t in documents) > LIMITS["source_chars"]:
        raise LimitError("source_chars", f"A folder may hold at most {LIMITS['source_chars']} characters of text")
    written = 0
    for path, title, text in documents:
        _, changed = knowledge_store.write_document(session, source, path, text, title=title)
        written += int(changed)
    return {"written": written, "unchanged": len(documents) - written}


def public(source: KnowledgeSource, documents: int) -> Dict[str, Any]:
    """A source as the owner's app sees it."""
    return {"id": source.id, "project_id": source.project_id, "name": source.name,
            "sharing": source.sharing, "documents": documents,
            "created_at": source.created_at.isoformat() if source.created_at else None}
