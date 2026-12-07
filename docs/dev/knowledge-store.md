---
title: Knowledge store
summary: How a project's documents are split into chunks, embedded or not, and searched by meaning and by keyword on SQLite, PostgreSQL with or without pgvector, and MySQL.
audience: dev
order: 67
covers:
  - shared/utils/knowledge_store.py
  - shared/utils/models.py::KnowledgeSource
  - shared/utils/models.py::KnowledgeDocument
  - shared/utils/models.py::KnowledgeChunk
  - shared/sql/migrations/*/V068__knowledge_store.sql
  - shared/utils/embedding_service.py
  - shared/test/test_knowledge_store.py
---

# Knowledge store

`shared/utils/knowledge_store.py` keeps a project's documents as chunks and searches
them (#555, step 2.0). There are no sources to sync yet, no page and no agent tool:
those build on it. The measurements and the choices behind it are in
`documents/design/knowledge-store.md`.

Every function takes the caller's SQLAlchemy session and leaves committing to it.

## Tables (V068)

- **`knowledge_sources`:** a project's source.
  - `workspace_id`, `project_id`, `kind` (`upload`, `site`, `gdrive`, `s3`), `name`;
  - `embedding_model`.
- **`knowledge_documents`:** one file or page of a source.
  - `source_id`, `external_id` (the path, URL or file id the source knows it by);
  - `title`, `url`;
  - `content_hash`, the sha256 of its text.
- **`knowledge_chunks`:**
  - `workspace_id`, `project_id`, `source_id`, `document_id`, `chunk_index`, `content`;
  - `embedding`: the vector as float32 little-endian bytes, normalized, or NULL;
  - `embedding_model`, `dimensions`.
  - **Index:** `(project_id, embedding_model, dimensions)`.

The tables have no foreign keys. `delete_source` and `delete_document` delete what
belongs to them.

Each database keeps a keyword index of `content`, made by the migration and not in the
models:

- **PostgreSQL:** a generated column `content_search`, `to_tsvector('simple', content)`,
  with a GIN index. `simple` has no language's stemming.
- **SQLite:** the FTS5 table `knowledge_chunks_fts`, `unicode61 remove_diacritics 2`. Its
  `rowid` is the chunk's id, and the store writes and deletes its rows with the chunks.
- **MySQL:** a `FULLTEXT` index. InnoDB skips words shorter than
  `innodb_ft_min_token_size` (3 by default) and its stopwords, so a code such as `A4`
  isn't found by keyword.

## The embedding model

- **Which model:** a chunk is embedded with its source's model.
  - `embedding_model_of(source)` is the source's `embedding_model` when it names one.
  - Otherwise it is `KNOWLEDGE_EMBEDDING_MODEL`.
  - `off`, `none`, `false`, `0` and empty all mean no model.
  - A source that names `off` is keyword-only whatever the installation's model is.
- **Default:** `KNOWLEDGE_EMBEDDING_MODEL` is `off` by default, so a source is searched
  by keyword until a model is named. It is apart from `EMBEDDING_MODEL`, which memory
  blocks use.
- **The call:** `embedding_service.embed_texts` makes it, with the model and
  `dimensions=768`.
  - The size is passed only to a model that lets the caller choose: `gemini-embedding-*`,
    `text-embedding-3-*`, `text-embedding-004` and `-005`. Another model keeps its own
    size.
  - It runs on the workspace's key.
  - It is refused, and returns None, when the workspace is limited to its own servers
    and the model isn't one of them.

## Writing

- **`write_document(session, source, external_id, content, title, url)`:**
  - **Replacing:** a document already stored under the same `external_id` is
    replaced. When its `content_hash` is the same, only its title and URL change, and
    nothing is embedded.
  - **Splitting:** `split_text` cuts the text into chunks of at most 1,500 characters:
    at paragraphs, then sentences, then words. Small paragraphs share a chunk.
  - **Embedding:** with a model, the chunks are embedded 64 at a time. When a call
    fails, the remaining chunks are stored without vectors and stay keyword-only.
  - **Returns** the document and whether its chunks changed.
- **`embed_pending(session, source)`** embeds the chunks of a source that have no vector
  of its current model:
  - after a model is named on the source or for the installation;
  - after it is changed;
  - after an embedding failed.

## Searching

`search(session, workspace_id, project_id, query, k, source_ids)` returns the best k
chunks. It filters by workspace and project, and by `source_ids` when given.

1. **By meaning:**
   - The project's sources are grouped by model.
   - For each model the query is embedded once.
   - The nearest chunks of that model and size are found, `max(4k, 20)` of them.
   - A failed query embedding skips that model.
2. **By keyword:** the chunks of all the sources that match any word of the query, with
   the database's own ranking:
   - `ts_rank` on PostgreSQL;
   - `bm25` on SQLite;
   - `MATCH … AGAINST` in natural language mode on MySQL.
3. **Merging:** the lists are merged by reciprocal rank fusion with k = 60.

A result has:

- `chunk_id`, `source_id`, `document_id`;
- the document's `title` and `url`;
- `content`;
- the fused `score`;
- `found_by`, `vector`, `keyword` or both.

A search by meaning always returns the nearest chunks, however far they are.

### Finding the nearest, per database

`vector_way(session)` names the way the database offers. Each is tested to return the
same top 10 as the scan.

- **`pgvector`:** PostgreSQL with the `vector` extension installed. MATE doesn't
  install it.
  - **The side table:** the first time the store finds the extension in a process, it
    makes `knowledge_chunk_vectors (chunk_id, project_id, dimensions, embedding vector)`
    and copies into it the vectors it lacks.
  - **Indexes:** a partial HNSW index is made for each size in use, up to 2,000
    dimensions: `ix_knowledge_chunk_vectors_hnsw_<size>`, on
    `(embedding::vector(<size>)) vector_cosine_ops WHERE dimensions = <size>`.
  - **Writing and deleting** chunks writes and deletes their rows there.
  - **Searching:** a search joins the chunks for the workspace, model and sources. On
    pgvector 0.8 or later it sets `hnsw.iterative_scan = relaxed_order` for its
    transaction, so filtering after the index can't return fewer than asked, and it
    sorts the result again.
  - **When the extension is added:** the store looks for it once per process. A server
    that gets the extension later uses it after a restart, which copies the vectors
    in.
- **`sqlite-vec`:** SQLite with `sqlite-vec` loaded.
  - `database_client` loads it on each new connection (`load_sqlite_vec`) where Python
    can load extensions. The Docker image can. Many macOS builds of Python can't.
  - The search orders the project's chunks by `vec_distance_cosine` in SQL. There is no
    side table.
- **`scan`:** MySQL, PostgreSQL without pgvector, and SQLite without sqlite-vec.
  - It reads the project's vectors of that model and size 2,000 rows at a time, and
    scores each batch with numpy.
  - It keeps the best `n`, so memory stays at a batch.
  - **The limit:** a project may hold `KNOWLEDGE_SCAN_MAX_CHUNKS` embedded chunks this
    way, 20,000 by default.
    - `write_document` and `embed_pending` raise `KnowledgeLimitError`, which names
      the setting, before writing anything that would pass it.
    - A replaced document's own chunks aren't counted.
    - Chunks without vectors aren't counted.

## Tests

`shared/test/test_knowledge_store.py` runs on a database it makes and migrates:

- **SQLite** in the ordinary run;
- **PostgreSQL or MySQL** when `MATE_MIGRATIONS_URL` names a server.

On PostgreSQL it installs `vector` in its database when the server offers it. CI's
migrations job runs it on PostgreSQL 15, PostgreSQL 18, PostgreSQL 18 with pgvector
and MySQL 8.4.

Embeddings are faked so that synonyms share a vector. A search for "puppy" finds a
chunk about a dog by meaning and not by keyword.
