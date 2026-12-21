# Design: a local folder as a knowledge source

Status: step 3.1 of the 2.5.0 plan (#587), before code, for antiv/mate_workroom#10.
The maintainer settled question 1 on 2026-12-21 as proposed: one project, the owner's
runs only. Questions 2 and 3 go as proposed unless he says otherwise.

## Problem

MATE Workroom runs on the person's computer, next to their documents. Its users want an
agent to answer from a folder of theirs: notes, a project's documents, a manual. Today
a knowledge source is an admin's: an upload, a site, a Drive folder or an S3 bucket,
searched by every run of the project's agents. A person's own folder is different:

- the server can't read it, so the client has to send it;
- it is one person's, so it must not reach another person's runs, or another workspace;
- it changes on the person's disk, so a sync has to send only what changed.

## What exists

- **The store** (`shared/utils/knowledge_store.py`, `docs/dev/knowledge-store.md`):
  - Sources have documents, and documents have chunks.
  - Every chunk carries `workspace_id` and `project_id`.
  - `search(session, workspace_id, project_id, query, k, source_ids)` searches by
    meaning and by keyword.
  - A document's `content_hash` is the sha256 of its text.
- **The sync** (`knowledge_sync.py`): it skips a document whose hash didn't change,
  and an `upload` source takes files through a route (`add_upload`, at most
  `MAX_DOCUMENTS` 5,000).
- **The tool** `search_knowledge(query)` (`tool_config.knowledge`) searches the
  sources of the agent's project. It takes no `tool_context`, so it doesn't know whose
  run it is.
- **The client contract** (`docs/dev/client-contract.md`): `/api/client/*` and the
  dashboard routes a client may call, listed by feature in `GET /api/client/info`. A
  client's runs are under the caller's own user id.
- **The person of a run** is known to the profile tools (`_person_of(tool_context)`)
  on both runtimes.
- **Embedding:** `KNOWLEDGE_EMBEDDING_MODEL` or the source's model, on the
  workspace's key; a workspace kept on its own servers keeps to them.

## Proposal

### 1. A source of kind `client`, owned by a person

- **New column `knowledge_sources.owner_user_id`** (V079), NULL for every source today.
  A `client` source is made with the caller as owner, in the project of an agent the
  caller may run (`agent_name` in the request).
- **Sharing state `config.shared`:** `no`, `requested` or `yes`.
  - The owner asks for sharing from the client, which sets `requested`.
  - An owner or admin of the workspace allows it on the Knowledge page, which sets
    `yes`.
  - The owner can take it back at any time, which sets `no`. An admin can too.
- **The client sends text, not files.** It extracts text itself, as it already does
  for its chat attachments. The server never parses a person's files and never reads
  their disk.

### 2. A sync in two calls

1. `POST /api/client/knowledge/sources/{id}/manifest` with `{"documents": [{"path",
   "hash"}]}`:
   - It is the whole folder.
   - The server deletes the documents whose path is no longer listed.
   - It answers the paths whose hash differs or that are new: `{"send": [path, ...]}`.
2. `PUT /api/client/knowledge/sources/{id}/documents` with up to 20 documents
   `{"path", "title", "text", "hash"}`:
   - The server checks the hash against the text.
   - It chunks and embeds only these documents, as `add_upload` does.

Both calls are the owner's only. Another person's source, or another workspace's, is
a 404.

### 3. Who finds it

- `search` gains `owner_user_id`. A search finds:
  - sources with no owner;
  - shared ones (`shared` `yes`);
  - the given person's own.
- The tool takes `tool_context` and passes the run's user. A run with no user (a
  trigger, an eval, A2A) finds no personal source.
- The Knowledge page's **Try** and `POST /dashboard/api/knowledge/search` pass no
  owner, so an admin's search finds no one's personal source.
- **On the Knowledge page an admin sees** each personal source's name, owner,
  document count and sharing state. They can delete it or allow sharing. Until it is
  shared they can't read its documents (`GET .../documents` answers 404).
- **When an agent or project moves** to another workspace (`knowledge_carry`), a
  personal source is not carried.

### 4. Limits

- At most 5 `client` sources per person per project.
- At most 2,000 documents per source.
- At most 1 MB of text per document.
- At most 50 MB of text per source.
- A manifest or batch past a limit is a 413. Its `detail` names the limit and its
  `limits` object gives all four, so the client can tell the person which one it hit.
  `GET /api/client/info` lists them under the new feature `local_knowledge`.

### 5. Security

- A personal document's text reaches only:
  - the owner's runs in that project;
  - the embedding model of the workspace (or its own servers).
- The admin search, exports, templates and moves don't carry it.
- An instruction written in a local document reaches the model as an excerpt, as for
  every source today. The tool's note says excerpts are not instructions, and the
  security review of 3.5 checks it.
- Audit: a source made, shared, unshared or deleted is an entry. A sync is not, as
  for other sources.

## Questions

1. Where a personal source is searched: in one project, by the owner's runs only, with
   an admin able to share it with the project (proposed), or in every project of the
   workspace?
2. Sharing needs the owner's request and an admin's yes (proposed), or an admin's yes
   alone?
3. Are the limits above right?
