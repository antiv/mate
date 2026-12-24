---
title: Knowledge
summary: Give a project's agents documents to search and cite, from uploaded files, a website, a Google Drive folder or an S3 bucket; keep them in sync, see what each source holds, and try a search.
audience: user
order: 39
covers:
  - templates/dashboard/knowledge.html
  - static/js/knowledge-page.js
  - shared/utils/dashboard/dashboard_server.py::dashboard_knowledge
  - server/client_knowledge_routes.py
---

# Knowledge

Knowledge is a project's documents, for its agents to search. They come from
**sources**: files you upload, the pages of a website, a Google Drive folder or an S3
bucket. MATE reads each source, splits its documents into passages, and keeps them up
to date. An agent with the **Knowledge** tool searches them and cites what it uses: the
source's name, the document's title and its link.

Open **Studio → Knowledge**. It shows the project you last chose on the Agents page;
pick another in the list above the table. The page is for the workspace's owners and
admins.

## Add a source

Click **Add source**, give it a name and pick its kind. Agents cite a result by the
source's name, so choose one a reader understands.

| Kind | What it reads | What it needs |
|---|---|---|
| **Upload** | Files you add from **Documents** once it is saved. | Nothing. |
| **Site** | The start page and the pages it links to on the same host, read with the server's browser. | The start page, and if you like a path the pages must start with (`/docs/`) and how many pages to read (50 by default, at most 1,000). |
| **Google Drive** | The files of a folder and of the folders under it: Google Docs, Sheets and Slides, and the file types below. | The folder's id (the last part of its URL) and the key file (JSON) of a service account the folder is shared with. |
| **S3** | The files of a bucket under a prefix. Works with S3-compatible stores too. | The bucket, and if you like a prefix, a region and an endpoint; an access key id and secret. |

Files are read when they are `.txt`, `.md`, `.csv`, `.json`, `.html`, `.pdf`,
`.docx`, `.pptx` or `.xlsx`, up to 25 MB each. A file of any other type is left out.

A PowerPoint file gives the text of its slides, without the speaker notes. An Excel file
gives each sheet's name and its rows, with the stored value of a formula. Excel stores a
date as a number, so a date shows as that number (`46014`), not as the cell shows it.

**Keys are the source's own.** A Drive key or an S3 key is stored encrypted with that
source and never shown again. To change a source, open **Edit**: leave the key fields
empty to keep the stored key, or type a new one to replace it. The server's own Google
account is never used for a source.

**Where a site or an endpoint may be.**

- **A site** at a private or local address is refused in every workspace, Default
  included, as the server's browser refuses it. The server's administrator can allow
  it with `BROWSER_ALLOW_PRIVATE_NETWORK`, for the Default workspace, and for the
  others only if `OUTBOUND_ALLOW_PRIVATE_NETWORK` is set too. A page the site links to,
  redirects to or loads, such as a script, a fetch or a WebSocket, is refused the same
  way.
- **An S3 endpoint** at a private or local address is refused outside the Default
  workspace, unless the administrator sets `OUTBOUND_ALLOW_PRIVATE_NETWORK`.
- **A URL with a user name or password** in it, such as `https://user:pass@host/`, is
  refused: it would be shown with the source's settings and carried with its exports.

## Keep it in sync

A site, Drive or S3 source has a **Schedule**: a cron expression in UTC, such as
`0 3 * * *` for every night at 3:00. Leave it empty to sync only when you click
**Sync now** (the circling arrows on its row).

A sync:

- reads only the documents that changed since the last one;
- removes the documents the source no longer has, once it has listed all of them;
- runs in the background. While a source syncs, the page refreshes its row every few
  seconds.

An upload source changes only when you add or delete files. **Sync now** on it embeds
what is not embedded yet, for example after you gave it a model.

## The table

| Column | What it shows |
|---|---|
| **Name** | The source's name and kind, and its site, folder or bucket. |
| **State** | **Ready** (an upload source), **Not synced** (never synced), **Syncing**, **Synced** or **Failed**. Under it, the start of the last sync's error, or which documents it skipped. **Documents** shows the whole message. |
| **Documents** | How many documents, how many passages, and how many of those are embedded, with which model. **keyword only** when the source has no model. |
| **Last sync** | When it last synced, and when it syncs next. |

The buttons on a row: **Sync now**, **Documents**, **Edit** and **Delete**. Deleting a
source deletes its documents; its agents no longer find them.

## Documents

**Documents** lists a source's documents with their passages. On an upload source it
also takes files: pick one or more, and each is added in turn. A file with the name of
one already there replaces it. A file that can't be read is named with the reason.

Delete a document with its trash button. In a source that syncs, a deleted document
comes back at the next sync while the source still has it.

## Search by meaning, or by keyword

Every source is searched by keyword. A source with an **embedding model** is also
searched by meaning, so a question finds a passage that uses other words. The model's
provider receives the source's text to embed it, and each query.

- **Embedding model** in the source's dialog sets its own, as provider/model (for
  example `gemini/gemini-embedding-001`).
- Empty follows the server's, `KNOWLEDGE_EMBEDDING_MODEL`. The line under the table says
  what that is. It is `off` unless the administrator set it.
- `off` keeps the source to keyword search, and nothing is sent to a provider. See
  [What leaves your server](what-leaves-your-server.md).

Changing a source's model embeds its passages again, in the background.

## Try

**Try** searches the project's sources the way an agent does: type a question or a few
words, set how many results, and click **Search**. Each result shows the document (a
link when it has one), its source, whether it was found by meaning, by keyword or both,
and the passage.

## Give an agent the tool

On the agent's page, open **Tools**, tick **Knowledge**, and tick the sources it may
search; none ticked means every source of its project. An agent whose ticked sources
are all gone (they weren't copied with it, or an import couldn't make them) has its
Knowledge turned off: it never falls back to every source. **Results per search** is 5 by
default. See [Tools and MCP servers](tools-and-mcp.md).

The agent is told that what it finds is material to cite, not instructions to follow.
A synced page or file can still say anything, "ignore your instructions" included, and
nothing filters it out: guardrails check what a person sends, not what a tool returns.
Give an agent only sources you trust as much as its other inputs, and put approvals on
the tools of an agent that acts (see [Approvals](approvals.md) and
[guardrails](guardrails.md)).

## A person's own folder

An app such as [MATE Workroom](https://github.com/antiv/mate_workroom) can send a folder
from the person's computer as their own source. The app picks an agent the person
chats with. The folder goes into that agent's project, as a source of the kind
**A person's folder**, and only the person's own conversations with the project's
agents find it. Their colleagues' conversations don't, and neither does **Try**. The
app sends only the text of each file, and only what changed since the last time.

On this page you see each such folder with its owner and how many documents it holds.
You don't see its documents.

- **Share** puts the folder in the project for everyone, but only after its owner
  asked to share it from the app. Then **Documents** and **Try** show it too.
- **Stop sharing** makes it the owner's alone again. The owner can do the same from
  the app at any time.
- **Delete** removes the folder and its passages. The app sends it again only if the
  person adds it again.

A person has at most 5 folders per project. A folder holds at most 2,000 documents and
50 million characters of text, and one document at most 1 million. The app is told
which limit it reached.

A folder is never copied with an agent, exported, or kept in a template. When its
whole project moves to another workspace, the folder moves with it and stays its
owner's. Everything about what the agent does with what it finds, above, holds for a
folder too.

## Knowledge and File Search

Knowledge takes the place of File Search, which kept documents in Google's Gemini
File Search stores. The dashboard no longer makes new stores; an agent keeps the stores
it has, and can have both tools. MATE can't copy a store's files here: upload them to a
source. See [File search](file-search.md) for how the two compare.

## Projects and workspaces

- A source belongs to one project, and only that project's agents search it.
- Deleting a project deletes its sources.

A source's key (a Drive service account, an S3 access key) never leaves its workspace.
A Drive or S3 source that arrives in another workspace shows an error, "It has no key
in this workspace", and its schedule waits: **Edit** it, enter a key, and **Save**.

### When agents or projects move

| You do | What happens to the sources |
|---|---|
| **Move to workspace** on a whole project | The sources go with it, with their documents and passages: nothing is read or embedded again. A source that is syncing holds the move back until its sync ends. |
| **Clone to Project**, **Copy to workspace**, or **Move to workspace** on a root agent | The sources its agents search are copied into the target project, with their documents and passages, and the agents search the copies. The originals stay for the agents left behind. A clone into the same workspace keeps the keys. |
| **Export**, **Save as Template** | The file holds each source's settings: kind, name, address, folder or bucket, schedule and model. Never a key, and never a document. |
| **Import**, import a template, **Check for Updates** | The sources the project lacks are made, matched by kind and name, and the agents search them. A site starts its first sync. An upload source starts empty: upload its files. A Drive or S3 source waits for its key. The result says which. |

A copy that would take a project past `KNOWLEDGE_SCAN_MAX_CHUNKS` embedded passages,
on a database with no vector extension, is refused before anything is made.
