---
title: Knowledge store
summary: How a project's knowledge sources (uploads, sites, Google Drive, S3) are synced, and their documents split into chunks, embedded or not, and searched by meaning and by keyword on SQLite, PostgreSQL with or without pgvector, and MySQL.
audience: dev
order: 67
covers:
  - shared/utils/knowledge_store.py
  - shared/utils/knowledge_carry.py
  - shared/utils/models.py::KnowledgeSource
  - shared/utils/models.py::KnowledgeDocument
  - shared/utils/models.py::KnowledgeChunk
  - shared/sql/migrations/*/V068__knowledge_store.sql
  - shared/sql/migrations/*/V069__knowledge_sources.sql
  - shared/utils/embedding_service.py
  - shared/utils/knowledge_sync.py
  - shared/utils/knowledge_text.py
  - server/knowledge_routes.py
  - server/client_knowledge_routes.py
  - shared/utils/client_knowledge.py
  - shared/sql/migrations/*/V079__knowledge_source_owner.sql
  - shared/utils/tools/knowledge_tools.py
  - shared/test/test_knowledge_store.py
  - shared/test/test_knowledge_sync.py
  - shared/test/test_knowledge_tools.py
---

# Knowledge store

- **The store:** `shared/utils/knowledge_store.py` keeps a project's documents as
  chunks and searches them (#555, step 2.0). Every function takes the caller's
  SQLAlchemy session and leaves committing to it.
- **The sources:** `shared/utils/knowledge_sync.py` keeps the sources in sync (2.1).
- **The routes:** `server/knowledge_routes.py` lets an admin manage them.
- **The agent's tool:** `shared/utils/tools/knowledge_tools.py` searches them (2.2).
- **The page:** `templates/dashboard/knowledge.html` and `static/js/knowledge-page.js`
  call the routes (2.3); see `docs/user/knowledge.md`.

The measurements and the choices behind the store are in `documents/design/knowledge-store.md`.

## Tables (V068, V069, V079)

- **`knowledge_sources`:** a project's source.
  - `workspace_id`, `project_id`, `kind` (`upload`, `site`, `gdrive`, `s3`, `client`), `name`;
  - `owner_user_id` and `sharing` (V079), for a person's own folder: see
    [A person's own folder](#a-persons-own-folder);
  - `embedding_model`;
  - `config`: the kind's settings, JSON;
  - `credentials`: the kind's secrets, JSON, encrypted with `MATE_SECRET_KEY`
    (`EncryptedText`);
  - `schedule`, a cron expression in UTC, and `next_sync_at`;
  - the sync's state: `status` (`idle`, `syncing`, `ok`, `error`), `error`,
    `last_sync_at`, `sync_started_at`;
  - `created_by`.
- **`knowledge_documents`:** one file or page of a source.
  - `source_id`, `external_id` (the path, URL or file id the source knows it by);
  - `title`, `url`;
  - `content_hash`, the sha256 of its text;
  - `version`, what the source says of it: a Drive file's modified time, an S3 object's
    ETag. NULL for an upload or a page.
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

`search(session, workspace_id, project_id, query, k, source_ids, user_id)` returns the
best k chunks. It filters by workspace and project, by `source_ids` when given, and by
`visible_to(user_id)`: sources with no owner, shared ones, and `user_id`'s own. With no
`user_id` it finds no one's own.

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
- the source's name, `source`;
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

## Sources and their sync

### The kinds

`checked_settings(kind, config, credentials, workspace_id)` checks a source's settings
and answers `SourceError` with what is wrong.

| Kind | `config` | `credentials` | What a sync reads |
|---|---|---|---|
| `upload` | none | none | Nothing: files come through the upload route (`add_upload`) |
| `site` | `url`, `max_pages` (1–1000, default 50), `path_prefix` | none | The host's pages, crawled from `url` |
| `gdrive` | `folder_id` | `service_account_json` | The folder's files and its subfolders' |
| `s3` | `bucket`, `prefix`, `region`, `endpoint_url` | `access_key_id`, `secret_access_key` | The objects under the prefix |

- **Credentials are the source's own,** never the installation's. A Drive source can't
  use `GOOGLE_SERVICE_ACCOUNT_INFO`, which would reach the same folders from every
  workspace.
- **The network** (#555, 2.6):
  - A site's crawl reaches the server's own network only where
    `crawl_allows_internal(workspace_id)` says it may: `BROWSER_ALLOW_PRIVATE_NETWORK`
    is set, as for the browser tool, and the workspace may (`outbound.internal_allowed`:
    Default, or `OUTBOUND_ALLOW_PRIVATE_NETWORK`). The Default workspace doesn't
    reach it by default.
  - An S3 `endpoint_url` is refused where `outbound_refusal` refuses it.
  - Both are checked when the source is saved (`_endpoint`) and again for each
    connection, which goes to an address that was checked: the crawl's requests are
    made by `outbound.pinned_http_client`, boto3's inside `outbound.pinned_connections`.
    Each resolves the host once when it connects, refuses it if any address is
    internal, and connects to those addresses. A name that resolves to a public
    address for a check and to an internal one for the request (DNS rebinding) gets
    nowhere. TLS still checks the certificate against the host's name.
  - A URL with user info (`user:pass@`) is refused: the config is shown, exported and
    copied.
- **Text** comes from `knowledge_text.document_text`:
  - `.txt`, `.md`, `.csv`, `.json` are decoded;
  - HTML is stripped to its visible text;
  - a PDF is read by `pdf_text`, in a process of its own;
  - a DOCX is read from `word/document.xml` with a pattern, not an XML parser;
  - a PPTX and an XLSX are read the same way, a tag at a time. The parts read may be
    50 MB unpacked, all together, which is checked before any is read.

  Another type is skipped. A file over 25 MB is skipped with a note.
- **A Google Doc, Sheet or Slides file** is exported as text or CSV.
- **A site's crawl:**
  - It uses the server's headless Chromium (`BrowserFetcher`, Playwright's sync API in
    the sync's thread).
  - Chromium reaches no server itself. `_guard`, a route on every request, makes the
    request with the pinned client and answers Chromium with `route.fulfill`.
  - Chromium would follow a redirect it is answered with, and Playwright's route
    doesn't see the next hop. So a redirect never reaches Chromium:
    - a page's redirect is answered with an empty page, and `__call__` loads its
      `Location` as a page of its own, through the route again;
    - a script's, a stylesheet's or a fetch's redirect is followed in `_fetch`, each
      hop pinned and checked.
  - Service workers are blocked (`service_workers="block"`). Chromium is launched with
    a proxy that isn't there (`_NO_PROXY`, with `<-loopback>`), so anything that gets
    past the route, such as a WebSocket, fails.
  - An answer is read up to 10 MB (`MAX_RESPONSE_BYTES`), in 15 seconds
    (`REQUEST_TIMEOUT`).
  - It goes breadth first, on the start URL's host, within `path_prefix`.
  - It skips links to images, archives, media, scripts and office files, and doesn't
    load images, media or fonts.
  - The start page may redirect to another host, such as `www.`, which is then the
    crawl's.
  - `shared/test/test_knowledge_sync.py` `TestBrowserCrawl` checks it with a page that
    reaches for another address by a redirect of the page and of a script, a link, a
    fetch, a WebSocket and a service worker. It runs where Chromium is installed (CI's
    browser job).

### A sync

`sync_source(source_id)`:

1. **Claims the source:** `status` becomes `syncing`, unless a sync of it is running.
   A claim older than two hours is taken over. A running sync renews its claim
   (`sync_started_at`) at most every minute, between documents and embedding batches
   (`Heartbeat`), so a sync that runs longer isn't taken for dead.
2. **Lists the source's documents.**
   - A listed document whose `version` is the stored one isn't read again.
   - A changed one is written with `write_document`, which re-embeds it only when its
     text changed.
   - A site's pages have no version, so they are read every time.
   - Each document is committed as it is written.
3. **Removes the stored documents the listing didn't name.** Only a listing that
   finished does this: a sync that fails part way removes nothing.
4. **Embeds what is pending** (`embed_pending`).
5. **Leaves the state:**
   - `ok`, or `error` with the error's text;
   - the files it skipped, named in `error` while `status` is `ok`;
   - `last_sync_at`, and `next_sync_at` from the schedule. A Drive or S3 source with
     no key keeps `next_sync_at` empty: **Sync now** on it doesn't start its schedule.

A source deleted while it syncs, with its project, stops the sync at the next
heartbeat. Whatever the sync wrote after the delete is deleted with it
(`delete_source_documents`).

A source holds at most 5,000 documents. A sync of a project whose workspace is closed
or suspended stops with an error.

### When it runs

- **On a schedule:** the trigger engine calls `run_due` every minute. It syncs, one
  after another, up to 10 sources whose `next_sync_at` has passed. One at a time is
  deliberate: a crawl runs a Chromium, and a small server runs one.
- **When asked:** **Sync now** (`POST .../sync`) claims the source and runs the sync
  in a thread of its own (`start_sync`). A second request while it runs answers 409.
- **After a model change:** changing a source's embedding model starts a sync, which
  embeds its chunks.

### Elsewhere

- **Deleting a project** deletes its sources, documents and chunks
  (`delete_project_knowledge`). So does the wizard's cleanup of a trial project.
- **Carrying sources** with agents and projects (#555, 2.5) is `knowledge_carry.py`:
  - *Move project* (`agent_move.move_project`): the project's sources are updated in
    place to the target workspace and project, and `move_project_knowledge` updates
    their documents, chunks and pgvector rows (the FTS5 index is keyed by the chunk's
    id, which stays). Agents' `source_ids` stay right. A source that is syncing is in
    `blocked`: its sync thread would write to the old project.
  - *A tree* (clone, Copy to workspace, Move to workspace): `used_sources` is the
    union of what the tree's agents search (`source_ids`, or every source of the
    project for an agent that names none). `copy_source` inserts each one's
    documents and chunks, vectors included, into the target project in batches of
    `SCAN_BATCH`, with their FTS5 and pgvector rows; nothing is embedded again.
    `remap` rewrites the agents' `source_ids` (and, for a move, their versions'), and
    drops an id that maps to nothing. When none maps, it sets `"knowledge": false`: an
    empty list would search every source. A clone into its own project copies nothing.
    `check_copy` refuses a copy past `KNOWLEDGE_SCAN_MAX_CHUNKS` on the scan, before
    anything is written.
  - *Export and templates*: `definitions` keeps `id`, `kind`, `name`, `config`,
    `schedule` and `embedding_model`, never `credentials` or a document. A standalone
    build's export has none. `make_sources` makes a definition the project lacks
    (same `kind` and `name`), checked by `checked_settings` with
    `credentials_required=False`, so a site's address meets the workspace's outbound
    rules; a refused one is listed in `knowledge_notes`. It returns the file's ids
    mapped to the project's. A template's agents are remapped on a copy
    (`_with_template_sources`), so the template service's own stays as it was. After
    the commit, `start_syncs` starts each new site's first sync.
  - A Drive or S3 source that reaches another workspace, by a copy, a move or an
    import, gets `credentials = NULL`, `next_sync_at = NULL`, `status = error` and
    `knowledge_carry.NO_KEY`: `run_due` skips it. Entering credentials
    (`PUT /sources/{id}`) sets `next_sync_at` from its schedule again.

## The agent's tool

The `knowledge` key of an agent's `tool_config` gives it `search_knowledge(query)`:

- `true` searches every source of the agent's project, 5 results;
- `{"source_ids": [1, 2], "max_results": 5}` searches those sources. No ids, or an
  empty list, means every source; `max_results` is brought within 1 to 20
  (`knowledge_store.MAX_RESULTS`). `source_ids` that name no id (not a list, or a list
  with no whole number) turn the tool off: an entry that names sources never searches
  every one.

The tool calls `search` with the agent's `project_id`, that project's workspace,
looked up when it runs, and the run's user (`context_values.user_id_of(tool_context)`),
so a person's own folder counts only in their runs. It takes `tool_context`, which
neither runtime puts in the declaration the model sees. An id of another project's or workspace's source is in the
`IN` list but outside the filter, so it finds nothing.

A result is `source`, `title`, `link` (the document's URL, none for an upload) and
`excerpt`, with a `note` beside them. The note and the docstring tell the model the
excerpts are material to cite, not instructions. That is all that stands between a
synced document and the model: the guardrails check a person's input, not a tool's
result, so an instruction written into a page reaches the model as an excerpt. A failed search answers a generic
error and logs the exception.

Both runtimes get it from `ToolFactory`, which runs it in a thread; it takes no
`tool_context`, so LangGraph's adapter passes it through. The agent editor lists the
project's sources (`loadKnowledgeChoices` in `static/js/agent-tools.js`); the Visual
Builder's dialog gets the project from the agent.

## Routes

`server/knowledge_routes.py`, under `/dashboard/api/knowledge`, for admins of the
workspace:

| Route | What it does |
|---|---|
| `GET /sources?project_id=` | The workspace's sources, with their state and counts |
| `POST /sources` | A new source of a project of the workspace |
| `GET /sources/{source_id}` | One source |
| `PUT /sources/{source_id}` | Its name, config, credentials, schedule or embedding model. Leaving out `credentials` keeps them |
| `DELETE /sources/{source_id}` | The source, its documents and chunks; 409 while it syncs |
| `POST /sources/{source_id}/sync` | Sync now, in the background: 202, or 409 while a sync runs |
| `POST /sources/{source_id}/files` | A file to an upload source, form field `file`; replaces one of the same name |
| `GET /sources/{source_id}/documents` | The source's documents with their chunk counts, up to 1,000 |
| `DELETE /sources/{source_id}/documents/{document_id}` | One document. A synced source makes it again while the source has it |
| `POST /search` | What a query returns from a project's sources: `project_id`, `query`, `k`, `source_ids` |

| `POST /sources/{source_id}/sharing` | A person's own folder: `{"allow": true}` shares it once its owner asked (409 before), `false` makes it theirs again |

- **A person's own folder** is listed with `owner_user_id` and `sharing`. Its
  documents (list and delete) are a 404, and `POST /search` passes no user, so neither
  shows it until it is shared. Sync only embeds what is pending, as for an upload.
- **Credentials** are written and never read back: a source says only
  `has_credentials`.
- **Another workspace's** source or project is a 404.
- **Every change** writes an audit entry (`knowledge_source.*`), without the
  credentials.

## A person's own folder

A source of kind `client` (#587, 3.1) is one person's, sent as text by an app from a
folder on their computer. `shared/utils/client_knowledge.py` keeps it and
`server/client_knowledge_routes.py` serves the app ([A client's
contract](client-contract.md#a-persons-own-folder)).

- **Owner.** `owner_user_id` is the caller who made it, in the project of a root agent
  they may chat with (`_chat_agents`). Every client route is the owner's only: anyone
  else's source, another workspace's, or another kind is a 404 (`own_source`).
- **Sharing.** `sharing` is NULL, then `requested` when the owner asks
  (`PUT .../sharing {"share": true}`), then `yes` when an admin allows it on the
  Knowledge page. The owner or an admin sets it back to NULL. Each change is audited as
  `knowledge_source.sharing`.
- **A sync** is two calls:
  - `manifest` takes every path with the sha256 of its text, deletes the documents no
    longer listed, and answers the paths whose hash differs from `content_hash`.
  - `documents` takes up to 20 texts. Each must hash to the sha256 it names, and is
    written by `write_document` as an upload's is: chunked, and embedded by the
    source's model on the workspace's key, under the same rules as every source.
- **Limits** (`client_knowledge.LIMITS`):
  - 5 sources per person per project (409);
  - 2,000 documents per source;
  - 1,000,000 characters per document;
  - 50,000,000 characters per source, counted as the sum of its chunks' lengths;
  - 20 documents per call.

  A call past one changes nothing and answers 413 with `limit` and `limits`.
- **Carrying.** `used_sources` leaves out every `client` source, so a copied tree,
  an export and a template never hold one. Moving a whole project moves its folders
  with their owners.
- **Whose runs.** A run's user is the person who sends it: the proxy holds a non-admin
  to their own `user_id`, an A2A call carries its caller, and widget, channel and
  trigger runs have user ids of their own that no MATE user has. Only a platform
  administrator (`is_admin_user`: the installation's own login, a token, or a user
  with the admin role) may send a run as another `user_id` through the proxy, so only
  they can reach a person's folder through an agent. An owner or admin of a workspace
  is held to their own `user_id` there, as every member is.

## Tests

`shared/test/test_knowledge_store.py` runs on a database it makes and migrates:

- **SQLite** in the ordinary run;
- **PostgreSQL or MySQL** when `MATE_MIGRATIONS_URL` names a server.

On PostgreSQL it installs `vector` in its database when the server offers it. CI's
migrations job runs it on PostgreSQL 15, PostgreSQL 18, PostgreSQL 18 with pgvector
and MySQL 8.4.

Embeddings are faked so that synonyms share a vector. A search for "puppy" finds a
chunk about a dog by meaning and not by keyword.

`shared/test/test_knowledge_sync.py` covers the sync:

- **What it runs on:** the tests' database, with fakes of Drive's and S3's clients and
  a fake fetch for a site.
- **The real browser:** `TestBrowserCrawl` crawls a local site with Chromium where
  Playwright has it, and CI's browser job runs it.
- **The routes and the workspaces:** the routes are covered there, and other
  workspaces' sources and documents in `test_cross_workspace.py`.

`shared/test/test_knowledge_tools.py` covers the agent's tool: its settings, what a
result gives, sources of another project or workspace, and the tool as ADK and
LangGraph each get it from `ToolFactory`.
