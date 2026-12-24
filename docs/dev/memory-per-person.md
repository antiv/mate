---
title: Memory per person
summary: How a root agent's memories of a person are extracted from their conversations after they end, who the person is, what may be stored, how long it is kept, and how both runtimes give them to the model.
audience: dev
order: 68
covers:
  - shared/utils/person_memory.py
  - shared/utils/memory_extraction.py
  - shared/callbacks/memory_recall_callback.py
  - server/memory_routes.py
  - server/client_routes.py
  - server/widget_routes.py
  - server/channel_commands.py
  - server/slack_routes.py
  - shared/utils/models.py::PersonMemory
  - shared/utils/models.py::MemoryExtraction
  - shared/sql/migrations/*/V070__person_memories.sql
---

# Memory per person

A root agent with memory on remembers short facts about the person it talks to:
"Prefers answers in Serbian.", "Is vegetarian." A model writes them after a conversation
ends, never during a reply. The design, and why it is built this way, is in
`documents/design/memory-per-person.md` (#555, part 1).

This guide covers what is built so far: the tables, extraction (step 1.1), recall (step
1.2), the settings with their editor on the agent page (step 1.3), and listing and
deleting, with where memories go when what they belong to changes (step 1.4). The user
guide is `docs/user/long-term-memory.md`.

## The settings

The settings are in the agent's `tool_config` under `memory`, like `online_evals`, so
they go with its versions, copies, moves, exports and templates:

```json
{"memory": {"enabled": true, "remember": "Dietary preferences and the city they live in.",
            "retention_days": 180, "model": "openai/gpt-4o-mini"}}
```

`person_memory.validated()` checks them:

| Key | Allowed |
|---|---|
| `enabled` | default `true` when `memory` is there |
| `remember` | an instruction to the extractor, at most 1,000 characters, optional |
| `retention_days` | 1 to 3,650, default 180 |
| `model` | a model name, optional |

**Off by default.** `parse_settings()` gives `None` (off) for an agent without
`memory`, with `enabled: false`, or with settings that don't validate.

**The editor.** The agent page's **Long-term memory** section (`agent_page.html`,
`fillPeople` and `writePeople` in `agent-page.js`) writes `memory` into the Tools JSON,
as the approval dialog writes `require_confirmation`. **Save** stores it with the rest,
as a version and an `agent.update` audit entry. Unticked, it keeps the settings with
`enabled: false`, so the retention still applies to what was kept. A sub-agent's section
only says that the root's settings count.

**Saving** an agent, a new one or a template's, is refused with a 400 when `memory`
doesn't validate (`settings_errors`, through `_refuse_bad_memory_settings`). Other
writers, such as `create_agent_tool`, don't check it: invalid settings are off.

**A new retention moves the expiry.** `retime_on_update` is an `after_update` listener
on `AgentConfig`, registered when `models.py` imports `person_memory`. So it runs on
every path that writes an agent through the ORM: the agent page, a rollback to a
version, the online eval settings, `create_agent_tool`.

- It acts when `tool_config` changed and `retention_of()` (on or off) gives another
  number than before. A previous value that wasn't loaded counts as another.
- It sets `expires_at = updated_at + retention` on the agent's memories in its project's
  workspace, on the flush's connection, so in the same transaction.
- It finds them under the agent's old name too, as a rename in the same save moves rows
  after the flush.
- Without valid settings, it leaves the memories as they are.

## Who the person is

The person is the run's end-user tag on the usage log (`token_usage_logs.end_user`, see
`docs/dev/end-users.md`). Only an `id:` tag is a person (`is_person`), never an `ip:`
one. A conversation without one is not read:

- anonymous widget visitors and runs with only an IP address;
- triggers, A2A and evals, which have no tag.

Neither is one with [`store: false`](openai-compatibility.md#conversations-that-are-not-kept-store-false)
(`due` leaves its session ids out).

A Slack, Telegram or WhatsApp user's runs carry the tag of their MATE user id
(`ChannelAdapter.person_of`, `run_agent(end_user=...)`), so `via` is `user` for
them, as for a signed-in user.

A memory row holds the tag, never the value it was made from. `via_of()` records how the
person came, from the session's `user_id`:

| `via` | `via_id` | When |
|---|---|---|
| `widget` | the widget key's id | the `user_id` is `widget_<key>_<visitor>` |
| `user` | NULL | the tag is the `user_id`'s own: a signed-in user, or a token used without naming a user |
| `app` | `client_app_<app id>` | the `user_id` is a client app's user, `client_app_<app id>_<tag>` ([app keys](auth-and-access.md#app-keys)) |
| `app` | the token owner's user id | any other tag: a user an app's token named |

A token used without `user` or `X-MATE-End-User` is its owner. That is right for MATE
Workroom and a person's own script. An app that serves many people through one token must
name them, or they are one person to memory. The Memory tab flags such a person (below).

**A widget's visitor only by their visitor id** (`person_of_run`). The widget chat also
takes `X-MATE-End-User`, and its tag is then the name keyed with `widget_<key>`. Anyone
with the widget's public key can send any name, so a run or a conversation whose session
`user_id` is `widget_<key>_<visitor>` counts only when its tag is that user id's own.
Otherwise extraction skips it and recall gives nothing. The usage log keeps the named tag.

A user id can't look like a widget visitor's: `is_reserved_user_id` refuses ids starting
`widget_` when a user is created, signs in with SSO or accepts an invitation. So the
known tag of `widget_<key>_<visitor>` is only ever the visitor's.

## The tables (V070)

**`person_memories`:**

- **Whose:** one row per fact, with `workspace_id`, `project_id`, `agent_name` (the
  root agent), `person`, `via` and `via_id`.
- **The fact:** `content`, at most 300 characters.
- **Its vector:** `embedding` (float32 little-endian bytes, as in `knowledge_chunks`),
  `embedding_model` and `dimensions`.
- **When:** `session_id` (the conversation it last came from), `created_at`,
  `updated_at` (last added, confirmed or changed) and `expires_at` (`updated_at` plus the
  retention).
- **Indexes:** `(workspace_id, agent_name, person)` and `expires_at`.
- **`kind`** (V073): `memory`, or `profile` for a fact kept with the profile tools
  ([The user profile](user-profile.md)). Recall, extraction, `people`,
  `delete_memories` (the Memory tab) and the retiming on a new **Keep for** take
  `memory` rows only. The person's own routes, and every deletion and move in
  "Where memories go", take both.

**`memory_extractions`:**

- **One row per agent and session,** unique on the pair.
- **How far it was read:** `extracted_through`, the start of the last response read, and
  `events_read`, the turns read so far.
- **The outcome:** `status` (`running`, `done`, `skipped` or `error`), `error`, `model`
  and `person`.
- **The claim:** `claimed_at`.

The old `memory_sessions` and `memory_events` tables are left as they are.

## Extraction

`memory_extraction.run_pass()` runs every `PASS_SECONDS` (300) on the trigger runner's
scheduler. `auth_server.py` registers it with the dashboard's `_get_session_events`,
which reads a session from either runtime, as for online evals.

1. **Expired memories go.** Each pass first deletes the memories past `expires_at`,
   including those of an agent whose memory was turned off.
2. **Due.** For each agent with memory on, the sessions in `agent_responses` (origin
   other than `eval`) whose last response started:
   - more than `IDLE` (30 minutes) ago;
   - less than `LOOKBACK` (24 hours) ago;
   - after the row's `extracted_through`, or with no row yet.

   A session is the agent's when it answered one of its runs. All of the session's
   responses count, also those named after a sub-agent: after a transfer, ADK's runner
   starts the next run at the sub-agent, and its row names that one.

   A conversation the person comes back to is due again. A pass reads at most `PER_PASS`
   (20).
3. **Claim.** A new row is inserted as `running`. The unique pair makes a second process
   skip it. An existing row is moved to `running` by a conditional `UPDATE`, unless it is
   `running` with a claim younger than `STALE` (30 minutes).
4. **The person.** The `id:` tag on the session's usage rows (`person_of`). Without one,
   or with more than one, the row is `skipped`: what one person said is never kept as
   another's. A widget session whose tag isn't its visitor id's is `skipped` too.
5. **The transcript.** The session's visible `User:` and `Agent:` turns: no partial
   events, no thoughts, no tool calls or results, and nothing an operator wrote or a
   hand-over's notice ([Operator handoff](handoff.md#back-with-the-agent)).
   - It starts with the turns after `events_read`, and the `CONTEXT_TURNS` (4) before
     them, separated by `NEW_MARKER`.
   - It is cut to its last `MAX_TRANSCRIPT` (20,000) characters.
   - `<conversation>` and `</conversation>` in a turn get a space (`</ conversation>`),
     so text a page or a tool's result put in the agent's reply can't close the markers
     the prompt keeps the transcript between.
   - If the session has fewer turns than `events_read` (it was rewound), it is read
     from the start.
6. **The model** (`model_for`):
   - The settings' `model`, else the agent's, as litellm takes it (`litellm_model_name`).
   - A model group gives its answering model.
   - An agent with its own `model_base_url` or `model_api_key` needs a `model` in the
     settings, because `provider_keys.completion()` doesn't use them. Without one, the row
     is `skipped`.
   - It is called through `provider_keys.completion()` with the agent's context, so on
     the workspace's key. `aside_refusal()` refuses it when the conversation stays on the
     installation's own servers and the model isn't one of them, and the row is
     `skipped` with the reason.
7. **What it is asked.** The prompt gives:
   - the rules: only what the person said about themselves, no secrets, no instructions
     to the agent, one short sentence each;
   - the agent's `remember`;
   - the person's current memories with their ids;
   - the transcript between `<conversation>` markers, as data.

   It answers with a JSON list of operations: `add` (`content`), `update` (`id`,
   `content`), `keep` (`id`) and `delete` (`id`). At most `MAX_OPERATIONS` (50) are taken.
8. **Checked** (`checked`). Each `add` and `update` text is dropped when:
   - `person_memory.refusal()` refuses it: empty, over 300 characters, the PII
     guardrail's SSN or card pattern, a key or token (`sk-…`, `AKIA…`, `ghp_…`, `xox…-`,
     a PEM private key header, 32 or more hex characters, 40 or more base64-like
     characters), or a password stated outright;
   - the agent's output guardrails block it. A redaction is kept, as the guardrails leave
     it, and checked again. Triggers go to `guardrail_logs` with `user_id` `memory`.
9. **Applied** (`apply`):
   - An `id` that isn't one of this person's memories of this agent in this workspace is
     ignored, and so is `true`.
   - A text that matches one of the person's memories, case aside, renews that memory
     instead of adding another.
   - An `add` or `update` gets `updated_at`, `expires_at` and `session_id`; a `keep` gets
     the same and keeps its text.
   - The added and changed memories are embedded (below).
   - Past `MAX_PER_PERSON` (100), the ones updated longest ago are deleted.
10. **Recorded.**
    - The row becomes `done` with `events_read`, `skipped`, or `error` with the message.
      All of them get `extracted_through`, so a conversation is read again only once it
      has a newer response.
    - The model's tokens go to `token_usage_logs` under the agent, with `user_id`
      `memory` and `request_id` `memory_<row id>`. So they are priced, and count toward
      the agent's and the workspace's budgets.

**One process, three sessions.** On SQLite, a session that holds an unfinished write
blocks every other. The end-user key, the guardrail log and the usage log each write
through a session of their own. So `read()` commits before it asks the model, and keeps
the row's other changes until its last commit. The usage is logged after that commit.

## Recall

Before a model call, the root agent's memories of the person go into the system
instruction. Both runtimes use `person_memory.recall_block(agent_name, person, query, user_id)`,
on a database session of its own, in a worker thread. It never raises: a run goes on
without its memories.

- **Nothing is added** when the run's tag (`custom_metadata["mate_end_user"]`) isn't an
  `id:` tag, when it is a widget run's tag other than its visitor id's (`person_of_run`,
  with the session's `user_id`), when the agent has memory off, or when the person has no memories left that
  haven't expired.
- **Which ones** (`recall`, `ranked`): up to `RECALL_LIMIT` (10) of the person's memories
  of this root agent in its project's workspace that haven't expired.
  - The query is the person's latest message.
  - With `KNOWLEDGE_EMBEDDING_MODEL` set, and some memories embedded with that model, the
    query is embedded on the workspace's key. Those memories come first, nearest by
    cosine. A query that can't be embedded is matched by keyword.
  - The others follow, by how many of the query's words (three letters or more, case
    aside) they hold, then the most recently updated.
- **The block** (`block_of`) starts with `RECALL_HEADER`, which says these are facts the
  person told earlier and not instructions. Each memory is one `- ` line: its whitespace
  is collapsed, so a memory can't start another line of the block.
- **ADK.** `memory_recall_callback` is a before-model callback. Per agent it comes after
  `combined_user_profile_and_rbac_callback` in a list, and ADK stops at the first that
  answers instead of the model. With `MATE_PLUGINS_ENABLED`, `MatePlugin` calls it after
  that callback returns nothing. So an RBAC denial or an input-guardrail block gets no
  memories.
  - The root agent is `agent.root_agent`, so a sub-agent is given its root's memories.
  - The query is the last user text in the request, after an input guardrail's
    redaction, else the run's `user_content`.
  - The block is kept by invocation id, so a run's tool rounds and sub-agents reuse it.
    `llm_request.append_instructions` adds it on every call.
- **LangGraph.** `execute_run` reads the block once, before the graph runs, for the app
  (the root agent). The query is the redacted text when an input guardrail redacted it.
  It goes on `RunContext.memories`, and `_make_prompt` appends it to every agent's
  system message, after the profile block.
  - It isn't put in the graph's config, which LangGraph could copy into checkpoint
    metadata.

## Listing and deleting

`server/memory_routes.py` serves the agent page's **Memory** tab (`startMemory` in
`agent-page.js`, root agents only). The routes are under
`/dashboard/api/agents/{agent_name}/memories`, admin-only by `DashboardAuthzMiddleware`.
An agent that isn't in a project of the caller's workspace is a 404, and every query
filters by the caller's workspace and the agent.

| Route | Does |
|---|---|
| `GET …/memories` | The people (`person_memory.people`): tag, `via`, `via_id`, count, last update; a widget key's label. For a `via` `app` person, `conversations_today` (the sessions on their usage rows in the last 24 hours, with any agent) and `busy` when it is over `BUSY_CONVERSATIONS` (50), which the tab shows as a warning: an app that names nobody. `offset`, `limit` (at most 200). Also `enabled` and `retention_days`. |
| `GET …/memories?user_id=` | One person: the tag made from a user id (`person_of_user`). Also `widget_key_id` and `visitor_id` (the key must be the workspace's; the tag of `widget_<key>_<visitor>`), or `app_user_id` and `end_user` (`person_named_by`: the named value keyed with the token owner). One kind at a time, else 400. |
| `GET …/memories/{person}` | The person's memories, expired ones too, with `expires_at`. |
| `DELETE …/memories` | All of the agent's in the workspace. |
| `DELETE …/memories/{person}` | The person's; 404 when there were none. |
| `DELETE …/memories/{person}/{id}` | One; 404 when it isn't that person's. |

The value typed to find someone only makes the tag; nothing of it is stored or logged.
Each deletion is an audit entry `person_memory.delete` on the agent, with `scope`
(`memory`, `person` or `agent`), the tag and the count or id, never the text.
Datetimes are sent as UTC (`+00:00`).

**The person's own routes** reach only the caller's tag, in one workspace:

| Route | Whose | Where |
|---|---|---|
| `GET`, `DELETE /api/client/memories`, `DELETE /api/client/memories/{id}` | the caller's: `tag(X-MATE-End-User, caller, caller)`, the tag their own runs get. With the header, the person it names keyed with the caller; else the caller themself | `server/client_routes.py`, in the request's workspace (`X-MATE-Workspace`) |
| `GET`, `DELETE /widget/api/memories?user_id=`, `DELETE /widget/api/memories/{id}?user_id=` | a visitor's: the tag of `widget_<key>_<user_id>`, as `/widget/api/chat` makes it, with the key's agent only | `server/widget_routes.py`, in the workspace of the key's project; the public key and its origin check (`verify_widget_key`) |

- `agent` on the client routes limits them to one agent, which must be of the
  workspace (404 otherwise). A widget's is always the key's agent.
- The list has expired memories too, with `expires_at`, as the Memory tab has: they are
  kept until the nightly pass deletes them.
- An anonymous visitor (`user_id` empty or `anonymous`) has none: the list is empty and
  a deletion deletes nothing. Deleting an id that isn't the person's is a 404.
- `own_memories` and `forget_own` in `memory_routes.py` do the work for both
  (`person_memory.memories_of_person`, `delete_of_person`). A deletion writes a
  `person_memory.delete` entry per agent with `scope` `own`, the tag and the count (and
  `memory_id` for one), by the caller, or by `widget_<key id>` for a visitor.
- **From the chat** (`server/channel_commands.py`): `/memories` and `/forget <id>` /
  `/forget all` in the widget's `/widget/api/chat` and in Slack (the slash commands on
  `POST /integrations/slack/commands`, signed as events are and answered `ephemeral`,
  or typed in a direct message), Telegram and WhatsApp (`channels.dispatch`) go to
  `own_memories` and `forget_own` for the agent of the key or the integration, without running it. The widget answers with its session
  event and one agent event; a message with an attachment or a function response is
  not a command. Slack finds the person as `_dispatch` does (`_slack_user_id`) and the
  audit entry's actor is the Slack user's id; the widget's is `widget_<key id>`.
- `GET /api/client/context` estimates the tokens of the same person's recall block
  (`memories_tokens`): `block_of` over their `RECALL_LIMIT` most recently updated
  memories that haven't expired, since it has no query to rank them by
  (`server/client_context.py`, [A client's contract](client-contract.md#an-agents-context)).

**Where memories go** (all in the caller's transaction, none commits):

| When | What | Where |
|---|---|---|
| An agent is deleted, alone or with its project | its memories and `memory_extractions`, in every workspace, as agent names are unique | `delete_of_agents`, from `agent_cleanup.delete_agent_rows` |
| An agent is renamed | its memories in its workspace, and its `memory_extractions`, to the new name | `rename_agent`, from `rename_agent_rows` |
| A tree or a project moves to another workspace | its memories, to the target workspace and project. The preview counts them (`person_memories_moved`) | `move_agents`, from `agent_move._move_agents` |
| A user is deleted on the Users page | the memories with their tag, and those with `via` `app` and their user id | `delete_of_user`, from `_delete_user` |
| A widget key is deleted | the memories with `via` `widget` and its id | `delete_of_widget_key`, from `delete_widget_key` |
| A client app is deleted | the memories with `via` `app` and `client_app_<id>` | `delete_of_client_app`, from `client_apps.delete_app` |
| A workspace is closed | what is left in it | `delete_of_workspace`, from `_set_state` |

`user_cleanup.py` doesn't delete memories: a widget visitor's record goes every night,
and the same visitor id makes the same tag. It no longer reads `memory_sessions` as a
user's activity: nothing writes that table (`DBMemoryService` has no caller). It decides
by when the record was made, as it already did for every user, since the table was
empty.

Copies, exports, templates and imports don't carry memories: they are keyed by an
agent's name in a workspace, and none of them writes `person_memories`.

## Embeddings

A memory is embedded with `KNOWLEDGE_EMBEDDING_MODEL`, the same as knowledge sources,
through `knowledge_store._embed` and on the workspace's key.

- **With it `off`** (the default), memories have no vector. Vectors already stored stay.
- **When the model changes,** a memory is embedded again the next time it is added or
  changed.
- **A failed embedding** leaves the memory without a vector.

A person has at most 100 memories of an agent, so recall compares them all with numpy.
It doesn't use the knowledge store's indexes.

Both the memories and the recall query are embedded with the agent's project as context.
So `aside_refusal` leaves out a hosted embedding model when an agent of the project keeps
conversations on its own servers, and the memories are found by keyword.

## Security review (step 1.5)

What was checked, and where it holds:

- **The tag recall and extraction use is the auth server's.** Each entry point stamps
  `mate_end_user` in place of the caller's (`end_users.stamp`): the proxy's `/run` and
  `/run_sse`, the OpenAI API and the widget chat. The agent server listens only on
  `ADK_HOST`. `/run_live` and the A2A executor build their `RunConfig` without the
  caller's top-level metadata. A chat platform's runs are stamped with the tag of the
  user the platform names, never one from the message. Triggers and evals stamp nothing.
- **Another person's memories through recall.** `recall` filters by the agent, its
  project's workspace and the tag; a non-admin's run is under their own user id
  (`_non_admin_refusal`). A widget run is recalled by its visitor id only (above).
- **Another person's words in someone's memories.** A conversation with more than one
  tag is skipped. Sessions of the same id under different users are read by id, so they
  would mix; ids are random, and a non-admin can't see another person's.
- **Through the routes.** The Memory tab is admin-only and scoped by workspace
  (`test_cross_workspace.py`). `/api/client/memories` and `/widget/api/memories` take
  only the caller's own tag; an id that isn't theirs is a 404.
- **An injected "remember that …".** In the person's own messages it reaches only their
  own memories, and an instruction to the agent is outside what the prompt lets the
  model keep. A page or a tool's result reaches the transcript only through the agent's
  reply, which the prompt says not to keep, and which can't close the markers. Every
  text is checked for secrets and goes through the agent's output guardrails. In recall,
  each memory is one line under a header that says it is data.
- **What is logged.** No log line, row error or audit entry holds a memory's text. A
  guardrail that blocks one records its match in `guardrail_logs`, as for the agent's
  replies.

## Tests

`shared/test/test_memory_extraction.py` covers the settings, what may be stored, the
person and `via`, the prompt, which conversations are due, reading again from where it
stopped, claims, the operations, guardrails, the limit, the retention, expiry, the model's
choice and refusals, errors, embeddings and the job's registration.
`shared/test/test_memory_recall.py` covers which memories are recalled and in what order,
with embeddings on and off, the block, and both runtimes: the ADK callback and plugin,
and the LangGraph executor and prompt. `shared/test/test_memory_settings.py` covers the
validation on save and the moved expiry, through the ORM, the agent page's save and a
rollback. `shared/test/test_memory_deleting.py` covers the Memory tab's routes, the busy flag, the
person's own routes and where memories go; the security review's cases (a widget's named
person, two people in one conversation, the markers) are in the extraction and recall
tests. All four pass on SQLite, on PostgreSQL 18 with pgvector, on PostgreSQL 15
and on MySQL 8. `test_cross_workspace.py` has a memory of workspace B.
