# Design: how long conversations are kept

Status: step 3.1 of the 2.6 plan (#649), before code. The two questions at the end were
settled by the maintainer on 2026-12-24, each as proposed.

## Problem

A conversation stays until someone deletes it. An app that sends an invoice to an agent
leaves the invoice on the server for good, and a deployer who promises people "we keep
your messages for 30 days" has no way to keep that promise.

Deleting a session by hand isn't complete today either. The dashboard's
`DELETE /dashboard/api/sessions` removes the session and its events, but not its
attachments, its traces or, on LangGraph, its checkpoint. The runtimes' own `DELETE`
route removes LangGraph's checkpoint, but not the attachments or traces.

## Where a conversation's text is

| Place | What it holds | When the conversation is deleted |
|---|---|---|
| ADK `sessions`, `events` | messages, tool calls and results, the session's state | deleted |
| `lg_sessions`, `lg_events` | the same, on LangGraph | deleted |
| LangGraph checkpoints (`lg_checkpoints.db`) | the graph's messages, a second copy | deleted |
| Artifacts of the session (memory, folder, S3, Supabase) | files and images kept under the session | deleted |
| `trace_spans` | with tracing on, ADK writes the whole model request and answer, and tool arguments and results, into the spans (`ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS`, on by default) | the conversation's traces are deleted |
| `handoffs` | `note`, `summary` | the texts are cleared, the row stays |
| `approval_requests` | `tool_args`, `hint`, `note`, `resume_result` | the texts are cleared, the row stays |
| `guardrail_logs` | `matched_content`, `details` | the texts are cleared, the row stays |
| `response_feedback` | the person's `comment`; `question` and `answer` when a standalone build sent them | the texts are cleared, the rating stays |
| `online_eval_scores` | the judge's reasoning in `details`, which may quote the conversation | the text is cleared, the score stays |

What stays as it is:

- **`token_usage_logs`, `agent_responses`:** tokens, cost, times, and an error's
  description. No messages. Usage pages show the same numbers after a deletion.
- **`audit_logs`:** has its own retention (`AUDIT_RETENTION_DAYS`). An approval's entry
  names a digest of the arguments, not the arguments.
- **`person_memories`:** short facts with their own retention. Their `session_id` then
  names a conversation that is gone. `memory_extractions` holds no text.
- **`user:` artifacts, and `user:` and `app:` state:** they belong to the person or the
  agent, not to one conversation.
- **Memory blocks, and test cases an administrator made from a conversation:** someone
  chose to keep them.
- **`agent_triggers.last_result`:** one result per trigger, replaced by the next run.

Out of MATE's reach, to be said in the guides: the model's provider, LangSmith and an
OTLP collector, Slack, Telegram and WhatsApp, the server's logs and the database's
backups, and the conversations inside a standalone build.

`memory_sessions` and `memory_events` have no writer and are left alone.

## Proposal

### 1. One function deletes a conversation

`delete_conversation(app_name, user_id, session_id)`, always by the whole key. Retention,
`store: false`, the dashboard's delete, and a client's `DELETE
/apps/{app}/users/{user}/sessions/{session}` through the auth server all use it, so a
deletion by hand becomes complete too.

It runs on the agent server, inside each runtime's own `DELETE` of a session, because only
the agent server holds the artifact service (the in-memory one lives nowhere else) and the
open checkpointer. The dashboard and the scheduler ask it to delete.

The order is: checkpoint, artifacts, the traces and the texts beside the conversation, and
the session with its events last. When something before it fails, the conversation is still
there and the next pass tries again. Every step may run twice.

**Session ids alone are not a key.** ADK allows the same id under another agent or user, as
in a Slack thread. The rows are found by the session id alone when no other conversation has
it, since they keep the name an agent had before a rename. When another has it, only the rows
that name this agent and user are cleared, and what names no user (traces, ratings) goes with
the last of the conversations.

**Traces** have no column for their conversation, and searching the JSON of every span is
slow. A migration adds `trace_spans.session_id` with an index, fills it in for the spans
already written, and the exporter writes it from then on. A trace is deleted whole when one
of its spans names the conversation.

### 2. Days per agent

- **The agent's setting:** `tool_config.conversations.retention_days`, 1 to 3650, set on
  the root agent. Being in `tool_config`, it goes with versions, copies, exports and
  templates, as memory's does.
- **The workspace's default:** `workspace_settings.conversation_retention_days`, set by an
  owner or admin.
- **Which one applies:** the agent's own, else the workspace's, else everything is kept,
  as today. `retention_days: "keep"` on an agent keeps its conversations whatever the
  workspace's default is.
- A moved agent's archived conversations follow the default of the workspace they stayed
  in.

**The time counts from the conversation's last message**, and the conversation is deleted
whole.

A pass on the auth server's scheduler, every hour, deletes at most 500 conversations,
oldest first, and logs one line per agent: how many, never whose. It reads the time of the
last message again just before it deletes, so a person who comes back in that moment
keeps the conversation. An audit entry records each pass that deleted something: the
agent, the number and the setting.

**Not deleted while something waits:**

- a request that is pending in the approvals inbox, or being resumed. It expires after
  `APPROVALS_EXPIRE_MINUTES` at the latest, so it can't hold a conversation for good;
- an open hand-over (`waiting` or `taken`).

A request that only the chat may answer never expires. It doesn't hold the conversation:
it is cancelled and the conversation is deleted.

**Long-term memory and online evals** read a conversation 30 minutes after its last
message, within 24 hours. The shortest setting is one day, so they have had their time:
what they haven't read by then, they no longer read. A conversation that memory is reading
at that moment waits for the next pass.

**Turning it on deletes old conversations.** Before saving a shorter time, the dashboard
says how many conversations the next pass will delete and asks to confirm. An import or a
template can't ask, so a time that comes with one starts at the first save in the
dashboard. `agents_config.conversation_retention_confirmed` holds the setting as last
confirmed, outside `tool_config`, so it doesn't travel with versions, exports and templates;
the longer of the two is in force.

### 3. `store: false` on `/v1`

- The run gets **a session of its own**, never the stored conversation that the same
  words or `X-MATE-Conversation-Id` would find. The history the client sends is replayed as
  text, as it is today for an app key that names no user. Every message gets a new one, so
  that the deletion of one can't meet the next request, and two conversations that open
  with the same words can't mix.
- The conversation is deleted **once the answer is sent**, also when the run fails or the
  client disconnects.
- **A row is written before the run** (`conversation_deletions`: the key, `due_at`,
  `attempts`) and removed after the deletion. A server that stops in between finds it on
  the next pass. It is also how a deletion that failed is tried again.
- **Client tools:** when the answer is a tool call, the client comes back with its result.
  Several coding assistants send `store: false` on every request, and without the session
  the agent would lose its own tool calls halfway. So an answer that is a tool call keeps
  its session for the request that brings the result, found by the ids of the calls, at
  most 24 hours.
- **An approval in the inbox or a hand-over** keeps it until that ends.
- **Never read** by long-term memory or online evals, and no summary for the inbox.
- **Traces** are written about a second after a span ends, so a pass deletes them, a
  minute or two later. Guardrail entries are written without the text.
- `store: true`, or no `store`, works as today. The agent's days apply.

`store: false` is about MATE. The provider of the model has rules of its own.

### 4. What people see

- **Agent editor**, beside memory: "Delete conversations after … days", "Keep", or the
  workspace's default, which is shown.
- **Workspace settings:** the default.
- **Session Tracking:** the delete button removes everything in the table above.
- A person who comes back after the deletion starts a new conversation. Slack, Telegram
  and WhatsApp use the same id again, with nothing in it.

## Work, one PR each

1. `delete_conversation`, the route on both runtimes, the trace column, and the
   dashboard's delete using it.
2. Days per agent and workspace, the pass, the confirmation.
3. `store: false`.
4. Tests on SQLite, PostgreSQL and MySQL, a user guide, and the EU AI Act and "what leaves
   your server" guides. A test lists the columns that may hold a conversation's text, so a
   new one can't be forgotten.

## Settled questions

1. **Approvals:** settled by the maintainer on 2026-12-24: the arguments are cleared with
   the conversation. The row still says which tool, who decided and when, and the audit
   log has the arguments' digest.
2. **Chats without an end:** settled by the maintainer on 2026-12-24: the days count from
   the last message. A Telegram or WhatsApp chat is one conversation forever, so for a
   person who writes every week the days never run out. The guide says so.
