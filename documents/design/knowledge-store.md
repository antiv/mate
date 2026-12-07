# Design: the knowledge store

Status: step 2.0 of the 2.4.0 plan (#555). Questions 1–4 were settled on 2026-12-07, as
proposed; question 5 is the online instance's. Step 2.0 is built:
`shared/utils/knowledge_store.py`, described in `docs/dev/knowledge-store.md`. Where it
differs from the proposal below, the guide says what was built.

## Problem

2.4 brings knowledge sources that stay in sync: documents from where they already live
(an upload, a site, Google Drive, S3), split into chunks, embedded, and searched by an
agent. Long-term memory per person (part 1 of #555) is searched by embedding too.

On 2026-12-02 it was decided that the vectors live in MATE's own database rather than in
Gemini File Search:

- no Google key is needed, and any embedding model works, local ones included;
- a workspace whose models are limited to its own servers can use it;
- the data is within the installation's backups and retention.

MATE runs on SQLite, PostgreSQL and MySQL. This step settles how each of them stores and
searches the chunks, measured before anything is built.

## What exists

- **Memory blocks' semantic search** (`shared/utils/memory_blocks_service.py`,
  `shared/utils/embedding_service.py`):
  - A block's vector is a JSON list in a `Text` column (`memory_blocks.embedding`), next
    to `embedding_model` and `embedding_hash`.
  - A search loads every block of the project, parses each JSON list, and computes the
    cosine in pure Python.
  - The model is `EMBEDDING_MODEL` (default `gemini/gemini-embedding-001`), one for the
    whole installation. It is called on the workspace's key, and is refused for a
    workspace limited to its own servers when the model isn't one of them
    (`aside_refusal`).
  - No `dimensions` is asked for, so `gemini-embedding-001` returns 3,072 numbers. As
    JSON that is about 60 KB per block.
- **File Search** (`file_search_service.py`): stores in Gemini's File Search,
  `file_search_stores` and `file_search_documents` keep only their names. It keeps
  working (#555, 2.4).
- **Dependencies:**
  - `sqlite-vec` 0.1.9 is already installed, as a dependency of
    `langgraph-checkpoint-sqlite`.
  - `numpy` is not a dependency.
- **Where the extensions load:**
  - The Docker image (`python:3.11-slim`, SQLite 3.46.1) can load SQLite extensions.
  - A Python built without `--enable-loadable-sqlite-extensions` can't: its connections
    have no `enable_load_extension`. The Python of this machine's venv (3.11.11, SQLite
    3.54.0) is one of them, and macOS builds often are. On such a Python, `sqlite-vec`
    can't be used.
  - FTS5 works on both.
- **The online instance** runs on Supabase PostgreSQL 15.8. Supabase offers `pgvector`
  as an extension that the project's owner turns on.

## Measured

`documents/design/knowledge-store-bench.py`, on 2026-12-07.

**The setup:**

- **Hardware:** an Apple M2 Pro, with Docker given 10 CPUs and 8 GB.
- **Databases:** `pgvector/pgvector:pg18` with pgvector 0.8.7, MySQL 8.4, and SQLite
  3.46.1 in `python:3.11-slim`.
- **Data:** clustered unit vectors of 768 dimensions, 120 words of text per chunk, 20
  queries, k = 10.
- **What a time covers:** each is the query's own, from the client, including the
  transfer.
- **Recall** is the share of the exact top 10 found.

An instance with 2 CPUs is slower. The ratios are what matter here.

| | 10,000 chunks | 100,000 chunks |
|---|---|---|
| JSON + pure Python, as memory blocks today | 1,553 ms | not run |
| float32 in memory + numpy | 2 ms | 37 ms |
| SQLite, `sqlite-vec` `vec0` (exact) | 11 ms, recall 1.00 | 195 ms, recall 1.00 |
| PostgreSQL, exact `<=>` without an index | 33 ms | 263 ms |
| PostgreSQL, HNSW (`vector_cosine_ops`) | 28 ms, recall 1.00, built in 4.9 s | 17 ms, recall 0.97, built in 19.8 s |
| MySQL 8.4, fetch the project's vectors + numpy | 87 ms | 976 ms |
| Keyword: SQLite FTS5 | 0.2 ms | 1.4 ms |
| Keyword: PostgreSQL `tsvector` + GIN | 0.7 ms | 20 ms |
| Keyword: MySQL `FULLTEXT` | 0.4 ms | 2.5 ms |

What follows from it:

1. **Today's way doesn't scale.** JSON and pure Python take 1.5 s for 10,000 chunks. That
   suits a project's dozens of memory blocks, not a knowledge base.
2. **A scan with numpy is fast; fetching the vectors is the cost.** The arithmetic for
   100,000 chunks takes 37 ms. MySQL spends almost a second sending 300 MB of vectors,
   which also has to fit in the server's memory if fetched at once.
3. **`sqlite-vec` is exact and fast enough up to about 100,000 chunks,** where it is
   loadable.
4. **On PostgreSQL, HNSW pays off past about 10,000 chunks.** Below that, an exact scan of
   the project's rows is as fast and needs no index.
5. **Keyword search is cheap everywhere** and needs no extension.

## Proposal

### 1. Tables

They are created by migrations on all three databases, with no extension:

- **`knowledge_sources`:** a project's source.
  - `workspace_id`, `project_id`, `kind` (`upload`, `site`, `gdrive`, `s3`), `name`;
  - `config` (JSON) and its credentials, encrypted as other secrets are (`secret_box`);
  - `embedding_model`, `dimensions`;
  - `schedule`, `last_sync_at`, `status`, `error`.

  Step 2.0 built `kind`, `name` and `embedding_model`; the rest come with sources'
  sync (2.1). A chunk keeps its own `dimensions`.
- **`knowledge_documents`:** one file or page of a source.
  - `source_id`, `external_id` (path, URL or file id), `title`, `url`;
  - `content_hash`, so an unchanged document isn't embedded again;
  - `status`, `updated_at`.
- **`knowledge_chunks`:**
  - `workspace_id`, `project_id`, `source_id`, `document_id`, `position`, `text` (built
    as `chunk_index` and `content`);
  - `embedding`: float32, little-endian, as binary (`BYTEA` / `BLOB` / `LONGBLOB`), or
    empty for a source without a model. That is 4 bytes a dimension instead of about 20
    as JSON, and the same on every database;
  - `embedding_model`, `dimensions`.
  - **Index:** `(project_id, embedding_model, dimensions)`.

`workspace_id` is on the chunk itself, so that every search filters by it first, as the
rest of MATE does (`rows_of`).

### 2. The embedding model belongs to the source

- A source keeps the model it was embedded with and the number of dimensions.
- A search compares only chunks of the same model and dimensions as the query.
- Changing a source's model re-embeds its chunks.
- **Without a model, a source is searched by keyword only** (section 4). Its chunks are
  stored without vectors, and naming a model later embeds them.
- **Default:** `KNOWLEDGE_EMBEDDING_MODEL`, apart from memory blocks' `EMBEDDING_MODEL`
  (#555, part 4). Both are `off` by default, so a source has no model until one is named,
  on the source or for the installation. An installation can start with knowledge
  embeddings off and turn them on later: naming a model embeds the chunks stored
  without one.
- **768 dimensions** are asked for where the model lets the caller choose:
  - `gemini-embedding-001` with `output_dimensionality`;
  - OpenAI's `text-embedding-3-*` with `dimensions`.

  768 keeps a chunk at 3 KB and within HNSW's limit of 2,000 dimensions for `vector`. A
  model with a fixed size, such as a local one with 1,024, keeps its own.
- The model is called as memory blocks call theirs: on the workspace's key, and refused when
  the workspace is limited to its own servers and the model isn't one of them.

### 3. Searching, per database

One function, `knowledge_search(project_id, query, k, sources)`, picks the best way the
database offers. Each way is tested to give the same results on the same data.

- **PostgreSQL with `pgvector`:**
  - **When it is used:** only when the extension is installed (`pg_extension`). MATE
    doesn't install it, since that needs rights a hosted database often keeps.
  - **Its table:** MATE keeps a side table, `knowledge_chunk_vectors (chunk_id,
    project_id, dimensions, embedding vector)`, filled beside `knowledge_chunks`. It has
    a partial HNSW index for each size in use:

    ```sql
    CREATE INDEX ... ON knowledge_chunk_vectors
      USING hnsw ((embedding::vector(768)) vector_cosine_ops) WHERE dimensions = 768;
    ```

  - **How it searches:** a project of up to 10,000 chunks is searched exactly. A larger
    one goes through the index with `hnsw.iterative_scan = relaxed_order` (pgvector
    0.8). Without iterative scans, filtering by project after the index can return fewer
    than k, or none, for a project among larger ones.
- **SQLite with `sqlite-vec`:**
  - **When it is used:** when the extension loads on the connection.
  - **As built:** no side table. The search orders the project's chunks by the scalar
    `vec_distance_cosine` in SQL, which reads only that project's rows. A `vec0` table
    per size, with `project_id` as its partition key, stays an option if that is too
    slow.
  - **Where it can't load,** the scan below is used.
- **The scan, on MySQL and wherever the above is missing:**
  - It reads the project's vectors of that model in batches of 2,000 rows, scores each
    batch with numpy and keeps the top k, so memory stays at a batch.
  - A project is limited to a stated number of chunks on this path. The limit is
    20,000 (`KNOWLEDGE_SCAN_MAX_CHUNKS`), about 200 ms on MySQL going by the 87 ms measured for 10,000.
  - A sync that would pass the limit stops with an error that names it. The Knowledge
    page shows it beside the source.

The side tables (`knowledge_chunk_vectors`, `vec0`) need an extension that can come and
go, so migrations don't create them. MATE creates them when it finds the extension, and
fills them from `knowledge_chunks`, which stays the record. Without the extension it
searches by scan, and the result is the same.

### 4. Keyword search beside it

Names, codes and numbers are often found by keyword when an embedding misses them.

- **PostgreSQL:** a generated `tsvector` column with the `simple` configuration (no
  language's stemming, since sources are in any language), with a GIN index.
- **SQLite:** an FTS5 table with `knowledge_chunks` as its external content.
- **MySQL:** a `FULLTEXT` index.
  - InnoDB skips words shorter than `innodb_ft_min_token_size`, which is 3 by default,
    and its stopwords. A code such as `A4` isn't found.
  - The guide says so. It can't be changed per table.

The two lists are merged by reciprocal rank fusion (k = 60). A result names its source,
document, title and URL, so the agent can cite it.

### 5. Kept apart

- **Every search** filters by `workspace_id` and `project_id` before anything else. The
  side tables carry `project_id`.
- **A chunk of another workspace** is never returned: a test on each way of searching
  puts two workspaces' chunks side by side.
- **Deleting a source** deletes its documents, chunks and side-table rows in one
  transaction, and the audit log records it. Deleting a project or a workspace does the
  same for its sources.
- **A source's credentials** are its workspace's. Templates, export and Copy to workspace
  carry a source without them (#555, 2.5).

### 6. Size

A chunk of 768 dimensions takes about 3 KB of vector, plus its text. 100,000 chunks are
about 300 MB of vectors, and an HNSW index of about the same again.

The online instance's database is on Supabase, apart from the 1 GB app server. The scan
reads in batches, so the app server holds one batch at a time.

### 7. Memory per person

Part 1 of #555 is searched with the same function.

A person's memories are few, at most hundreds, so the scan serves them on every
database. Whether they are rows of `knowledge_chunks`, under a source of kind `memory`,
or have a table of their own is settled in step 1.0. They need a person's key, which a
source's chunk doesn't have.

### 8. Memory blocks

Memory blocks keep their JSON vectors for now. Moving them to binary vectors and the
same search is a later change, once the store is in.

## Questions

Settled on 2026-12-07 (1–4, all as proposed): numpy is a dependency, the side tables
are made at run time, 768 dimensions by default, and the scan's limit is 20,000 chunks.

1. **numpy as a dependency.** It is about 20 MB in the image. The scan needs it: the same
   work in pure Python took 1.5 s for 10,000 chunks of 768 dimensions, against 2 ms.
   - **Settled:** yes.
   - **The alternative was** a pure-Python scan limited to about 1,500 chunks a project
     (about 250 ms as measured, more on a smaller server).
2. **Tables created at run time.** The side tables of `pgvector` and `sqlite-vec` are made
   by MATE when it finds the extension, not by a migration. Every other table of MATE
   comes from `shared/sql/migrations/`.
   - **Settled:** yes, idempotent, logged, and only for these side tables.
   - **The alternative was** a migration that creates them only when the extension is there
     at that moment. An extension turned on later would then need a command to run.
3. **768 dimensions by default,** with the model chosen per source.
   - **Settled:** yes.
   - **The alternative was** the model's full size. That is 3,072 for `gemini-embedding-001`,
     which HNSW can't index as `vector`, so it would need `halfvec`.
4. **The scan's limit:** 20,000 chunks a project, set by `KNOWLEDGE_SCAN_MAX_CHUNKS`.
   **Settled.**
5. **`pgvector` on the online instance's Supabase project** (open). It is turned on in Supabase's
   dashboard, under Database → Extensions → `vector`, by the project's owner. Without
   it, the instance searches by scan, within the limit of question 4.

## Next

Step 2.0 is built as its own PR:

- the migrations;
- `knowledge_search` with its three ways and the keyword search;
- a test that gives each way the same data and expects the same top results;
- the workspace tests.

Sources and their sync (2.1) come after it.
