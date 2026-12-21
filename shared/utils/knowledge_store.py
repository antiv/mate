"""
The knowledge store: a project's documents, split into chunks, searched by meaning and
by keyword (#555, 2.0). See docs/dev/knowledge-store.md.

A source's chunks are embedded with the source's model, or KNOWLEDGE_EMBEDDING_MODEL
when it names none. With neither (the default is off), a source is searched by
keyword only; naming a model later embeds its chunks (embed_pending).

A vector is float32 little-endian bytes, normalized, in knowledge_chunks.embedding.
A search compares only chunks of the query's model and size, and goes, by what the
database offers:

- PostgreSQL with pgvector: knowledge_chunk_vectors, a side table MATE makes at run
  time when it finds the extension, with a partial HNSW index per size;
- SQLite with sqlite-vec loaded: vec_distance_cosine over the project's chunks;
- otherwise (MySQL, or the extension missing): a scan that reads the project's vectors
  in batches and scores them with numpy. A project may hold KNOWLEDGE_SCAN_MAX_CHUNKS
  vectors on this way.

Keyword search is the database's own: a tsvector column on PostgreSQL, FTS5 on SQLite,
FULLTEXT on MySQL. Both lists are merged by reciprocal rank fusion.

Every function takes the caller's session and leaves committing to it.
"""

import hashlib
import logging
import os
import re
import threading
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .embedding_service import named_model
from .models import KnowledgeChunk, KnowledgeDocument, KnowledgeSource

logger = logging.getLogger(__name__)

# Asked of a model that lets the caller choose (embedding_service._ASKS_DIMENSIONS)
DIMENSIONS = 768
# Characters of a chunk, at most
CHUNK_CHARS = 1500
# Chunks embedded in one call
EMBED_BATCH = 64
# Rows the scan reads at a time
SCAN_BATCH = 2000
# Reciprocal rank fusion's constant
RRF_K = 60

# A person's own source (kind client) that its owner asked to share, and one an admin
# allowed: the project's to search (KnowledgeSource.sharing)
REQUESTED, SHARED = "requested", "yes"
# Results a search may ask for, at most
MAX_RESULTS = 20
# pgvector's HNSW indexes `vector` up to this many dimensions
HNSW_MAX_DIMENSIONS = 2000

_lock = threading.Lock()
# Per database URL: the pgvector version found, or None
_pgvector: Dict[str, Optional[Tuple[int, ...]]] = {}
# Per database URL: the sizes that have an HNSW index
_hnsw: Dict[str, Set[int]] = {}
# Per database URL: whether sqlite-vec is loaded on its connections
_sqlite_vec: Dict[str, bool] = {}


class KnowledgeLimitError(Exception):
    """A project would hold more vectors than the scan is allowed."""


# ---------------------------------------------------------------- settings


def default_embedding_model() -> Optional[str]:
    """KNOWLEDGE_EMBEDDING_MODEL, or None when it is off (the default)."""
    return named_model(os.getenv("KNOWLEDGE_EMBEDDING_MODEL", "off"))


def embedding_model_of(source: KnowledgeSource) -> Optional[str]:
    """The model a source's chunks are embedded with: its own, else the installation's.
    A source that names `off` is keyword-only whatever the installation's is."""
    if source.embedding_model is not None:
        return named_model(source.embedding_model)
    return default_embedding_model()


def scan_max_chunks() -> int:
    try:
        return int(os.getenv("KNOWLEDGE_SCAN_MAX_CHUNKS", "20000"))
    except ValueError:
        return 20000


# ---------------------------------------------------------------- vectors


def _to_blob(vector: Sequence[float]) -> bytes:
    array = np.asarray(vector, dtype="<f4")
    norm = float(np.linalg.norm(array))
    if norm:
        array = array / norm
    return array.astype("<f4").tobytes()


def _from_blob(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype="<f4")


def _pg_literal(blob: bytes) -> str:
    return "[" + ",".join(repr(float(x)) for x in _from_blob(blob)) + "]"


def _embed(texts: List[str], model: str, workspace_id: int, project_id: int) -> Optional[List[bytes]]:
    from . import embedding_service
    from .utils import ModelContext

    vectors = embedding_service.embed_texts(
        texts, ModelContext(project_id=project_id, workspace_id=workspace_id),
        model=model, dimensions=DIMENSIONS)
    return [_to_blob(v) for v in vectors] if vectors else None


# ---------------------------------------------------------------- the database's ways


def _dialect(session: Session) -> str:
    return session.get_bind().dialect.name


def _key(engine: Engine) -> str:
    return engine.url.render_as_string(hide_password=True)


def pgvector_version(session: Session) -> Optional[Tuple[int, ...]]:
    """pgvector's version when it is installed in this PostgreSQL database, else None.
    The first time it is found, knowledge_chunk_vectors is made and filled."""
    if _dialect(session) != "postgresql":
        return None
    engine = session.get_bind()
    key = _key(engine)
    if key in _pgvector:
        return _pgvector[key]
    with _lock:
        if key not in _pgvector:
            _pgvector[key] = _prepare_pgvector(engine)
    return _pgvector[key]


def _prepare_pgvector(engine: Engine) -> Optional[Tuple[int, ...]]:
    try:
        with engine.begin() as db:
            found = db.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")).scalar()
            if not found:
                logger.info("Knowledge store: pgvector isn't installed, vectors are searched by scan")
                return None
            db.execute(text(
                "CREATE TABLE IF NOT EXISTS knowledge_chunk_vectors ("
                " chunk_id INTEGER PRIMARY KEY,"
                " project_id INTEGER NOT NULL,"
                " dimensions INTEGER NOT NULL,"
                " embedding vector NOT NULL)"))
            db.execute(text("CREATE INDEX IF NOT EXISTS ix_knowledge_chunk_vectors_project"
                            " ON knowledge_chunk_vectors (project_id, dimensions)"))
        version = tuple(int(p) for p in re.findall(r"\d+", found)[:3])
        filled = _fill_pgvector(engine)
        logger.info(f"Knowledge store: pgvector {found}, knowledge_chunk_vectors ready"
                    f"{f', {filled} vectors copied' if filled else ''}")
        return version
    except Exception as e:
        logger.warning(f"Knowledge store: pgvector found but not usable, vectors are searched by scan: {e}")
        return None


def _fill_pgvector(engine: Engine) -> int:
    """Copies into knowledge_chunk_vectors the vectors it lacks, and makes their indexes."""
    copied, last = 0, 0
    while True:
        with engine.begin() as db:
            rows = db.execute(text(
                "SELECT c.id, c.project_id, c.dimensions, c.embedding FROM knowledge_chunks c"
                " LEFT JOIN knowledge_chunk_vectors v ON v.chunk_id = c.id"
                " WHERE c.embedding IS NOT NULL AND v.chunk_id IS NULL AND c.id > :last"
                " ORDER BY c.id LIMIT :n"), {"last": last, "n": SCAN_BATCH}).all()
            if not rows:
                break
            for chunk_id, project_id, dimensions, blob in rows:
                _ensure_hnsw(db, engine, dimensions)
                db.execute(text("INSERT INTO knowledge_chunk_vectors (chunk_id, project_id, dimensions, embedding)"
                                " VALUES (:c, :p, :d, CAST(:e AS vector))"),
                           {"c": chunk_id, "p": project_id, "d": dimensions, "e": _pg_literal(bytes(blob))})
            copied += len(rows)
            last = rows[-1][0]
    return copied


def _ensure_hnsw(db: Any, engine: Engine, dimensions: int) -> None:
    """A partial HNSW index for vectors of this size, once per size."""
    if dimensions > HNSW_MAX_DIMENSIONS:
        return
    made = _hnsw.setdefault(_key(engine), set())
    if dimensions in made:
        return
    size = int(dimensions)
    db.execute(text(
        f"CREATE INDEX IF NOT EXISTS ix_knowledge_chunk_vectors_hnsw_{size} ON knowledge_chunk_vectors"
        f" USING hnsw ((embedding::vector({size})) vector_cosine_ops) WHERE dimensions = {size}"))
    made.add(dimensions)


def load_sqlite_vec(dbapi_connection: Any) -> bool:
    """Loads sqlite-vec on a new SQLite connection, where this Python can load
    extensions (many macOS builds can't); without it the store scans."""
    try:
        import sqlite_vec
        dbapi_connection.enable_load_extension(True)
        sqlite_vec.load(dbapi_connection)
        dbapi_connection.enable_load_extension(False)
        return True
    except Exception:
        return False


def sqlite_vec_loaded(session: Session) -> bool:
    """Whether sqlite-vec is loaded on this SQLite database's connections
    (database_client loads it where Python allows extensions)."""
    if _dialect(session) != "sqlite":
        return False
    engine = session.get_bind()
    key = _key(engine)
    if key not in _sqlite_vec:
        try:
            with engine.connect() as db:
                db.execute(text("SELECT vec_version()")).scalar()
            _sqlite_vec[key] = True
        except Exception:
            _sqlite_vec[key] = False
        logger.info(f"Knowledge store: sqlite-vec {'loaded' if _sqlite_vec[key] else 'not loadable, vectors are searched by scan'}")
    return _sqlite_vec[key]


def vector_way(session: Session) -> str:
    """How this database searches vectors: pgvector, sqlite-vec or scan."""
    if pgvector_version(session):
        return "pgvector"
    if sqlite_vec_loaded(session):
        return "sqlite-vec"
    return "scan"


# ---------------------------------------------------------------- writing


def split_text(content: str, size: int = CHUNK_CHARS) -> List[str]:
    """Pieces of at most `size` characters, cut at paragraphs, then sentences, then
    words where a piece is longer."""
    pieces: List[str] = []
    for paragraph in re.split(r"\n\s*\n", content or ""):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= size:
            pieces.append(paragraph)
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", paragraph):
            while len(sentence) > size:
                cut = sentence.rfind(" ", 0, size)
                cut = cut if cut > 0 else size
                pieces.append(sentence[:cut].strip())
                sentence = sentence[cut:].strip()
            if sentence:
                pieces.append(sentence)
    chunks: List[str] = []
    for piece in pieces:
        if chunks and len(chunks[-1]) + 2 + len(piece) <= size:
            chunks[-1] += "\n\n" + piece
        else:
            chunks.append(piece)
    return chunks


def _check_scan_limit(session: Session, project_id: int, adding: int, replacing: Optional[int] = None) -> None:
    """Raises KnowledgeLimitError when the project would hold more vectors than the scan
    allows; `replacing` is a document whose chunks go."""
    if vector_way(session) != "scan":
        return
    limit = scan_max_chunks()
    held = session.execute(text("SELECT COUNT(*) FROM knowledge_chunks WHERE project_id = :p"
                                " AND embedding IS NOT NULL AND document_id <> :r"),
                           {"p": project_id, "r": replacing or 0}).scalar()
    if held + adding > limit:
        raise KnowledgeLimitError(
            f"This project would hold {held + adding} embedded chunks, more than the {limit} "
            f"KNOWLEDGE_SCAN_MAX_CHUNKS allows without a vector extension (pgvector or sqlite-vec)")


def write_document(session: Session, source: KnowledgeSource, external_id: str, content: str,
                   title: Optional[str] = None, url: Optional[str] = None) -> Tuple[KnowledgeDocument, bool]:
    """Stores a document of a source: its chunks, and their vectors when the source has a
    model. A document already stored under external_id is replaced, unless its text is
    the same. Returns the document and whether its chunks changed.

    Raises KnowledgeLimitError, before writing, when the scan's limit would be passed.
    A failed embedding leaves the chunks keyword-only; embed_pending retries them."""
    content_hash = hashlib.sha256((content or "").encode("utf-8")).hexdigest()
    document = session.query(KnowledgeDocument).filter_by(
        source_id=source.id, external_id=external_id).one_or_none()
    if document is not None:
        document.title, document.url = title, url
        if document.content_hash == content_hash:
            return document, False

    pieces = split_text(content)
    model = embedding_model_of(source)
    if model and pieces:
        _check_scan_limit(session, source.project_id, len(pieces), document.id if document else None)

    if document is None:
        document = KnowledgeDocument(workspace_id=source.workspace_id, project_id=source.project_id,
                                     source_id=source.id, external_id=external_id, title=title, url=url)
        session.add(document)
        session.flush()
    else:
        _delete_chunks(session, "document_id", document.id)
    document.content_hash = content_hash

    chunks = [KnowledgeChunk(workspace_id=source.workspace_id, project_id=source.project_id,
                             source_id=source.id, document_id=document.id, chunk_index=i, content=piece)
              for i, piece in enumerate(pieces)]
    session.add_all(chunks)
    session.flush()
    if _dialect(session) == "sqlite" and chunks:
        session.execute(text("INSERT INTO knowledge_chunks_fts (rowid, content) VALUES (:id, :content)"),
                        [{"id": c.id, "content": c.content} for c in chunks])
    if model:
        _embed_chunks(session, source, model, chunks)
    return document, True


def embed_pending(session: Session, source: KnowledgeSource,
                  heartbeat: Optional[Callable[[], None]] = None) -> int:
    """Embeds a source's chunks that have no vector of its model: after the model was
    named or changed, or an embedding failed. Returns how many were embedded. A sync
    passes its heartbeat, called after each batch."""
    model = embedding_model_of(source)
    if not model:
        return 0
    pending = session.query(KnowledgeChunk).filter(
        KnowledgeChunk.source_id == source.id,
        (KnowledgeChunk.embedding.is_(None)) | (KnowledgeChunk.embedding_model != model)
        | (KnowledgeChunk.embedding_model.is_(None))).order_by(KnowledgeChunk.id).all()
    if not pending:
        return 0
    unembedded = sum(1 for c in pending if c.embedding is None)
    _check_scan_limit(session, source.project_id, unembedded)
    return _embed_chunks(session, source, model, pending, heartbeat)


def _embed_chunks(session: Session, source: KnowledgeSource, model: str, chunks: List[KnowledgeChunk],
                  heartbeat: Optional[Callable[[], None]] = None) -> int:
    pgvector = pgvector_version(session) is not None
    done = 0
    for start in range(0, len(chunks), EMBED_BATCH):
        batch = chunks[start:start + EMBED_BATCH]
        blobs = _embed([c.content for c in batch], model, source.workspace_id, source.project_id)
        if not blobs:
            logger.warning(f"Knowledge source {source.id}: embedding with {model} failed, "
                           f"{len(chunks) - done} chunks stay keyword-only")
            break
        for chunk, blob in zip(batch, blobs):
            chunk.embedding = blob
            chunk.embedding_model = model
            chunk.dimensions = len(blob) // 4
        session.flush()
        if pgvector:
            for chunk in batch:
                _put_vector(session, chunk)
        done += len(batch)
        if heartbeat:
            heartbeat()
    return done


def _put_vector(session: Session, chunk: KnowledgeChunk) -> None:
    """A chunk's vector in knowledge_chunk_vectors, where pgvector is in use."""
    _ensure_hnsw(session, session.get_bind(), chunk.dimensions)
    session.execute(text(
        "INSERT INTO knowledge_chunk_vectors (chunk_id, project_id, dimensions, embedding)"
        " VALUES (:c, :p, :d, CAST(:e AS vector)) ON CONFLICT (chunk_id) DO UPDATE"
        " SET dimensions = EXCLUDED.dimensions, embedding = EXCLUDED.embedding"),
        {"c": chunk.id, "p": chunk.project_id, "d": chunk.dimensions, "e": _pg_literal(chunk.embedding)})


def _delete_chunks(session: Session, column: str, value: int) -> None:
    """Deletes the chunks whose `column` is `value`, with their keyword and vector rows."""
    where = f"SELECT id FROM knowledge_chunks WHERE {column} = :v"
    if _dialect(session) == "sqlite":
        session.execute(text(f"DELETE FROM knowledge_chunks_fts WHERE rowid IN ({where})"), {"v": value})
    if pgvector_version(session):
        session.execute(text(f"DELETE FROM knowledge_chunk_vectors WHERE chunk_id IN ({where})"), {"v": value})
    session.execute(text(f"DELETE FROM knowledge_chunks WHERE {column} = :v"), {"v": value})


def delete_document(session: Session, document: KnowledgeDocument) -> None:
    _delete_chunks(session, "document_id", document.id)
    session.delete(document)


def delete_project_knowledge(session: Session, project_id: int) -> None:
    """Deletes a project's sources with their documents and chunks, in the caller's
    transaction: the project is being deleted."""
    if session.query(KnowledgeSource.id).filter(KnowledgeSource.project_id == project_id).first() is None:
        return
    _delete_chunks(session, "project_id", project_id)
    session.execute(text("DELETE FROM knowledge_documents WHERE project_id = :p"), {"p": project_id})
    session.execute(text("DELETE FROM knowledge_sources WHERE project_id = :p"), {"p": project_id})


def delete_source_documents(session: Session, source_id: int) -> None:
    """Deletes a source's documents and chunks, in the caller's transaction."""
    _delete_chunks(session, "source_id", source_id)
    session.execute(text("DELETE FROM knowledge_documents WHERE source_id = :s"), {"s": source_id})


def delete_source(session: Session, source: KnowledgeSource) -> None:
    """Deletes a source with its documents and chunks, in the caller's transaction."""
    delete_source_documents(session, source.id)
    session.delete(source)


def embedded_chunks(session: Session, source_ids: List[int]) -> int:
    """How many chunks of these sources have a vector."""
    if not source_ids:
        return 0
    return session.query(KnowledgeChunk.id).filter(
        KnowledgeChunk.source_id.in_(source_ids), KnowledgeChunk.embedding.isnot(None)).count()


def check_room(session: Session, project_id: int, adding: int) -> None:
    """Raises KnowledgeLimitError when the project can't take `adding` more vectors on the
    scan (KNOWLEDGE_SCAN_MAX_CHUNKS)."""
    if adding:
        _check_scan_limit(session, project_id, adding)


def copy_source(session: Session, source: KnowledgeSource, project_id: int, workspace_id: int,
                **fields: Any) -> KnowledgeSource:
    """A copy of a source in another project, with its documents, chunks and vectors, in
    the caller's transaction (#555, 2.5): nothing is read or embedded again. `fields`
    sets the copy's own (credentials, status, error, next_sync_at, created_by); the
    rest are the source's. The caller checks the target's room first (check_room)."""
    copy = KnowledgeSource(
        workspace_id=workspace_id, project_id=project_id, kind=source.kind, name=source.name,
        embedding_model=source.embedding_model, config=source.config, credentials=source.credentials,
        schedule=source.schedule, next_sync_at=source.next_sync_at, last_sync_at=source.last_sync_at,
        status="idle" if source.status == "syncing" else source.status, error=source.error,
        created_by=source.created_by)
    for name, value in fields.items():
        setattr(copy, name, value)
    session.add(copy)
    session.flush()

    documents = session.query(KnowledgeDocument).filter(
        KnowledgeDocument.source_id == source.id).order_by(KnowledgeDocument.id).all()
    copies = [KnowledgeDocument(workspace_id=workspace_id, project_id=project_id, source_id=copy.id,
                                external_id=d.external_id, title=d.title, url=d.url,
                                content_hash=d.content_hash, version=d.version) for d in documents]
    session.add_all(copies)
    session.flush()
    document_ids = {d.id: c.id for d, c in zip(documents, copies)}

    sqlite = _dialect(session) == "sqlite"
    pgvector = pgvector_version(session) is not None
    last = 0
    while True:
        rows = session.query(KnowledgeChunk).filter(
            KnowledgeChunk.source_id == source.id, KnowledgeChunk.id > last).order_by(
            KnowledgeChunk.id).limit(SCAN_BATCH).all()
        if not rows:
            break
        chunks = [KnowledgeChunk(workspace_id=workspace_id, project_id=project_id, source_id=copy.id,
                                 document_id=document_ids[r.document_id], chunk_index=r.chunk_index,
                                 content=r.content, embedding=r.embedding, embedding_model=r.embedding_model,
                                 dimensions=r.dimensions) for r in rows]
        session.add_all(chunks)
        session.flush()
        if sqlite:
            session.execute(text("INSERT INTO knowledge_chunks_fts (rowid, content) VALUES (:id, :content)"),
                            [{"id": c.id, "content": c.content} for c in chunks])
        if pgvector:
            for chunk in chunks:
                if chunk.embedding is not None:
                    _put_vector(session, chunk)
        last = rows[-1].id
    return copy


def move_project_knowledge(session: Session, project_id: int, target_project_id: int,
                           workspace_id: int) -> None:
    """Puts a project's documents and chunks, and their vectors, in another project, in the
    caller's transaction (#555, 2.5): its sources are moved by the caller. The keyword
    index is keyed by the chunk's id, which stays."""
    params = {"p": project_id, "t": target_project_id, "w": workspace_id}
    for table in ("knowledge_documents", "knowledge_chunks"):
        session.execute(text(f"UPDATE {table} SET workspace_id = :w, project_id = :t WHERE project_id = :p"),
                        params)
    if pgvector_version(session):
        session.execute(text("UPDATE knowledge_chunk_vectors SET project_id = :t WHERE project_id = :p"), params)


# ---------------------------------------------------------------- searching


def _in_sources(column: str, ids: List[int]) -> Tuple[str, Dict[str, Any]]:
    names = [f"s{i}" for i in range(len(ids))]
    return f"{column} IN ({', '.join(':' + n for n in names)})", dict(zip(names, ids))


def _vector_ids(session: Session, way: str, workspace_id: int, project_id: int, source_ids: List[int],
                model: str, query: bytes, n: int) -> List[int]:
    """The ids of the n chunks nearest the query, nearest first."""
    dimensions = len(query) // 4
    sources, params = _in_sources("c.source_id", source_ids)
    params.update({"w": workspace_id, "p": project_id, "m": model, "d": dimensions, "n": n})
    if way == "pgvector":
        if pgvector_version(session) >= (0, 8):
            # Without it, filtering after the index can return fewer than n
            session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        params["q"] = _pg_literal(query)
        rows = session.execute(text(
            f"SELECT v.chunk_id, v.embedding::vector({dimensions}) <=> CAST(:q AS vector({dimensions})) AS distance"
            " FROM knowledge_chunk_vectors v JOIN knowledge_chunks c ON c.id = v.chunk_id"
            f" WHERE v.project_id = :p AND v.dimensions = :d AND c.workspace_id = :w AND c.embedding_model = :m"
            f" AND {sources} ORDER BY distance LIMIT :n"), params).all()
        # relaxed_order may return them slightly out of order
        return [r[0] for r in sorted(rows, key=lambda r: r[1])]
    if way == "sqlite-vec":
        params["q"] = query
        rows = session.execute(text(
            "SELECT c.id FROM knowledge_chunks c WHERE c.workspace_id = :w AND c.project_id = :p"
            f" AND c.embedding_model = :m AND c.dimensions = :d AND c.embedding IS NOT NULL AND {sources}"
            " ORDER BY vec_distance_cosine(c.embedding, :q) LIMIT :n"), params).all()
        return [r[0] for r in rows]

    # The scan: batches of the project's vectors, scored with numpy
    target = _from_blob(query)
    best_ids = np.empty(0, dtype=np.int64)
    best_scores = np.empty(0, dtype=np.float32)
    last = 0
    while True:
        params["last"] = last
        params["batch"] = SCAN_BATCH
        rows = session.execute(text(
            "SELECT c.id, c.embedding FROM knowledge_chunks c WHERE c.workspace_id = :w AND c.project_id = :p"
            f" AND c.embedding_model = :m AND c.dimensions = :d AND c.embedding IS NOT NULL AND {sources}"
            " AND c.id > :last ORDER BY c.id LIMIT :batch"), params).all()
        if not rows:
            break
        ids = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
        matrix = np.frombuffer(b"".join(bytes(r[1]) for r in rows), dtype="<f4").reshape(len(rows), dimensions)
        best_ids = np.concatenate([best_ids, ids])
        best_scores = np.concatenate([best_scores, matrix @ target])
        if len(best_ids) > n:
            keep = np.argpartition(-best_scores, n)[:n]
            best_ids, best_scores = best_ids[keep], best_scores[keep]
        last = int(ids[-1])
    return [int(i) for i in best_ids[np.argsort(-best_scores, kind="stable")]]


def _terms(query: str) -> List[str]:
    return list(dict.fromkeys(re.findall(r"\w+", (query or "").lower())))[:32]


def _keyword_ids(session: Session, workspace_id: int, project_id: int, source_ids: List[int],
                 query: str, n: int) -> List[int]:
    """The ids of the n chunks that best match the query's words, best first. A chunk
    matches any of the words."""
    terms = _terms(query)
    if not terms:
        return []
    sources, params = _in_sources("c.source_id", source_ids)
    params.update({"w": workspace_id, "p": project_id, "n": n})
    scope = f"c.workspace_id = :w AND c.project_id = :p AND {sources}"
    dialect = _dialect(session)
    if dialect == "postgresql":
        names = [f"t{i}" for i in range(len(terms))]
        params.update(dict(zip(names, terms)))
        tsquery = " || ".join(f"plainto_tsquery('simple', :{name})" for name in names)
        rows = session.execute(text(
            f"SELECT c.id FROM knowledge_chunks c, (SELECT {tsquery} AS query) q"
            f" WHERE c.content_search @@ q.query AND {scope}"
            " ORDER BY ts_rank(c.content_search, q.query) DESC, c.id LIMIT :n"), params).all()
    elif dialect == "mysql":
        params["q"] = " ".join(terms)
        rows = session.execute(text(
            "SELECT c.id FROM knowledge_chunks c"
            f" WHERE MATCH(c.content) AGAINST (:q IN NATURAL LANGUAGE MODE) AND {scope}"
            " ORDER BY MATCH(c.content) AGAINST (:q IN NATURAL LANGUAGE MODE) DESC, c.id LIMIT :n"), params).all()
    else:
        params["q"] = " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)
        rows = session.execute(text(
            "SELECT c.id FROM knowledge_chunks_fts f JOIN knowledge_chunks c ON c.id = f.rowid"
            f" WHERE knowledge_chunks_fts MATCH :q AND {scope}"
            " ORDER BY bm25(knowledge_chunks_fts), c.id LIMIT :n"), params).all()
    return [r[0] for r in rows]


def visible_to(user_id: Optional[str]) -> Any:
    """The filter of the sources a run of this user searches: the project's, the shared
    ones, and the user's own (#587, 3.1). None, as for an admin's search or a run with
    no user, finds no one's own."""
    from sqlalchemy import or_
    shown = or_(KnowledgeSource.owner_user_id.is_(None), KnowledgeSource.sharing == SHARED)
    return or_(shown, KnowledgeSource.owner_user_id == user_id) if user_id else shown


def search(session: Session, workspace_id: int, project_id: int, query: str, k: int = 5,
           source_ids: Optional[Iterable[int]] = None, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The k chunks of a project's sources that best answer the query, best first. A
    source someone owns is searched only for them (user_id), unless it is shared.

    Each source's chunks are compared with the query embedded by the source's model, and
    all of them are matched by keyword; the lists are merged by reciprocal rank fusion.
    A result names its source (id and name), document, title and URL, and how it was found."""
    k = max(1, int(k))
    found = session.query(KnowledgeSource).filter(KnowledgeSource.workspace_id == workspace_id,
                                                  KnowledgeSource.project_id == project_id,
                                                  visible_to(user_id))
    if source_ids is not None:
        found = found.filter(KnowledgeSource.id.in_(list(source_ids)))
    sources = found.all()
    if not sources:
        return []
    n = max(k * 4, 20)

    lists: List[Tuple[str, List[int]]] = []
    by_model: Dict[str, List[KnowledgeSource]] = {}
    for source in sources:
        model = embedding_model_of(source)
        if model:
            by_model.setdefault(model, []).append(source)
    if by_model:
        way = vector_way(session)
        for model, of_model in by_model.items():
            vectors = _embed([query], model, workspace_id, project_id)
            if vectors:
                lists.append(("vector", _vector_ids(session, way, workspace_id, project_id,
                                                     [s.id for s in of_model], model, vectors[0], n)))
    lists.append(("keyword", _keyword_ids(session, workspace_id, project_id, [s.id for s in sources], query, n)))

    scores: Dict[int, float] = {}
    how: Dict[int, List[str]] = {}
    for name, ids in lists:
        for rank, chunk_id in enumerate(ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
            how.setdefault(chunk_id, [])
            if name not in how[chunk_id]:
                how[chunk_id].append(name)
    top = sorted(scores, key=lambda i: (-scores[i], i))[:k]
    if not top:
        return []

    rows = session.query(KnowledgeChunk, KnowledgeDocument).join(
        KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id).filter(
        KnowledgeChunk.id.in_(top), KnowledgeChunk.workspace_id == workspace_id).all()
    by_id = {chunk.id: (chunk, document) for chunk, document in rows}
    names = {s.id: s.name for s in sources}
    results = []
    for chunk_id in top:
        if chunk_id not in by_id:
            continue
        chunk, document = by_id[chunk_id]
        results.append({
            "chunk_id": chunk.id,
            "source_id": chunk.source_id,
            "source": names.get(chunk.source_id),
            "document_id": chunk.document_id,
            "title": document.title,
            "url": document.url,
            "content": chunk.content,
            "score": round(scores[chunk_id], 6),
            "found_by": how[chunk_id],
        })
    return results
