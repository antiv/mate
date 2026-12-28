---
title: "OpenAI-compatible API: clients and details"
summary: Configure coding assistants against MATE, with personal access tokens and tool calling in detail.
audience: dev
order: 51
covers:
  - server/openai_routes.py
  - server/openai_translate.py
  - server/response_format.py
  - shared/utils/run_options.py
  - shared/utils/unstored_conversations.py
  - shared/callbacks/run_options_plugin.py
  - server/pat_auth.py
---

# OpenAI Compatibility & Personal Access Tokens (PATs)

MATE provides an OpenAI-compatible API bridge, allowing external coding agents, IDE extensions, and tools to interact with MATE agents as if they were standard LLM models. 

This lets you use the full agentic reasoning, memory blocks, and local tools of your MATE agents inside interfaces like **OpenCode**, **Continue**, and **Cline (Roo Code)** — including tools the client runs on your machine.

---

## How It Works

1. **Model Discovery (`GET /v1/models`)**: External clients query this endpoint to populate their model dropdown list. MATE returns the list of active root agents that have the `expose_as_model` attribute enabled.
2. **Chat Completions (`POST /v1/chat/completions`)**: Requests are routed to the specified agent. MATE creates or resumes a persistent chat session for the conversation, executes the agent loop on the backend, and streams/returns the response in the standard OpenAI JSON/SSE structure.
3. **Tool calling**: if the request carries a `tools` array, those tools are offered to the agent's model *alongside* the agent's own MATE tools. See [Tool calling](#tool-calling) below.

---

## Tool calling

A coding agent's usefulness is its tools — reading and writing files, running commands — and those only work on the machine the client is running on. MATE therefore accepts the client's tool declarations and hands the model a merged tool set.

The round trip:

1. The client sends `tools` (and optionally `tool_choice`) with the request.
2. MATE declares them to the agent's model in addition to the agent's configured tools.
3. If the model calls one, MATE **does not execute it**. The agent turn pauses and the response comes back with `tool_calls` and `finish_reason: "tool_calls"`.
4. The client runs the tool and sends the result back as a `role: "tool"` message.
5. MATE resumes the paused turn with that result and the agent continues.

Details worth knowing:

* **Both tool sets are live.** The model may call the client's `read` and MATE's `memory_blocks` in the same conversation. MATE's own tool calls execute server-side and are never shown to the client — it cannot run them, and offering them would deadlock the conversation.
* **Only the exposed root agent gets client tools.** Sub-agents keep exactly the tools their configuration gives them; a sub-agent must never hold more than its parent.
* **Name collisions go to the agent.** If the client declares a tool whose name the agent already has, an MCP server's included, the agent's own tool wins and the client's is not declared. Rename the tool on the client side if you need both. A tool named with `adk_` in front, or `transfer_to_agent`, is not declared either: those are the runtime's own calls.
* **`tool_choice`**: `"none"` withdraws the client's tools for that request, and `{"type": "function", "function": {"name": "..."}}` narrows to that one. `"auto"` and `"required"` pass everything through — MATE cannot force the model to call a tool.
* **Parallel calls** are supported: the model may request several tools in one turn, and the client returns all the results in one follow-up request.
* **Requests without `tools` behave exactly as before** — plain chat against the agent, with the agent using only its own tools.

### Conversation identity

MATE maps each conversation onto a persistent agent session, keyed by default on the agent and the first user message: deliberately not from the system prompt, because clients like Cline and Roo rewrite it when toggling modes (such as Plan and Act), and changing it would hand the agent a blank session mid-task.

A client that tracks its own conversations can pin the session explicitly with the `X-MATE-Conversation-Id` header; when present, it alone decides the session. Each request sends only what the runtime has not seen yet; the client's history is not replayed.

With an [app key](../user/app-keys.md), a named user is a user of their own to the runtime, and a request that names neither a user nor a conversation gets a fresh session each time, with the history it sends replayed as text: two of the app's users who open with the same words must not share one.

An app that calls with one token for all its users should name the user each request is for: in OpenAI's `user` field, or in the `X-MATE-End-User` header when it can't change the request body (the field wins when both are sent). Each of its users then has their own sessions, with or without `X-MATE-Conversation-Id`. The value is hashed into the session id, and into an HMAC tag on the usage log that counts the agent's users (see [Counting end users](end-users.md)). It is never stored itself, and the token's owner is still the user that roles, usage and rate limits apply to. A request without it keeps the session id it always had.

The client's system prompt is passed as context with the opening message without replacing the agent's configured instruction.

A request with `store: false` has a session of its own instead: see
[Conversations that are not kept](#conversations-that-are-not-kept-store-false).

Three consequences worth knowing:

* Two conversations with the same agent that open with an identical first message share a session, unless they name different users. Send `X-MATE-Conversation-Id` or `user` if that matters.
* If a client compacts history by replacing the opening message, MATE sees a new conversation. The agent keeps its old session while you start a fresh one, keeping behavior predictable rather than silently interleaving.
* When the runtime holds nothing for a conversation that already has history (e.g. switching models to MATE mid-conversation, or an expired session), the history is replayed once as text with the first turn so the agent joins with context. A tool result for a call never made in the agent's session is likewise passed as text rather than as a function response.

---

## JSON answers: `response_format`

An app that reads the answer with code asks for its format, as with OpenAI:

```json
{
  "model": "invoice_agent",
  "messages": [{"role": "user", "content": "Acme, 1200 EUR, due Friday"}],
  "response_format": {
    "type": "json_schema",
    "json_schema": {
      "name": "invoice",
      "schema": {
        "type": "object",
        "properties": {"payee": {"type": "string"}, "amount": {"type": "number"}},
        "required": ["payee", "amount"]
      }
    }
  }
}
```

`json_object` asks for any JSON object, and `text`, or no `response_format`, for text as
before. The agent still uses its tools and sub-agents. What it says on the way is left
out: `content` is its final answer alone, as JSON text.

**MATE checks the answer** against the schema, whatever the model. One that doesn't
match, or isn't JSON, is never sent as an answer. It is a `502`, told from any other by
its `code`:

```json
{
  "detail": "The agent's answer doesn't match response_format: amount: 'a lot' is not of type 'number'",
  "error": {
    "message": "The agent's answer doesn't match response_format: amount: 'a lot' is not of type 'number'",
    "type": "invalid_response",
    "code": "response_format_mismatch",
    "answer": "{\"payee\": \"Acme\", \"amount\": \"a lot\"}"
  }
}
```

`answer` is what the agent said instead: also a refusal, a guardrail's notice, or the
notice that a person has taken over the conversation. MATE doesn't ask the model again.
The response carries `x-should-retry: false`, so OpenAI's own libraries don't repeat the
request, which would be another message in the same conversation.

With `stream: true` the answer comes in one piece, once it is checked, and a mismatch is
an `error` event with the same fields before `[DONE]`. A response that calls the client's
tools (`finish_reason: "tool_calls"`) is not an answer and is not checked.

What a request may ask for (anything else is a `400` that says why):

* The schema's `type` is `object`, at most 64 KB, 2000 parts and 20 levels deep.
  `$ref` works within the schema, but not recursively, and all of them together may stand
  for at most 256 KB. `patternProperties` is not taken.
* `pattern`, `format`, `unevaluatedProperties` and `unevaluatedItems` reach the model but
  are not checked in the answer.
* **An agent with an output schema of its own** answers with that one. A request may
  send the same schema or `json_object`. Another schema is refused.
* An agent of the type `graph` or `loop` is refused: it has no one answer to format.

How the format reaches the model, on both runtimes: when LiteLLM knows that the model
takes a schema and the agent has no tools, as the provider's own structured output, which
is the most reliable. Otherwise through a `set_model_response` tool, or for `json_object`
an instruction. On ADK, a model that takes a schema beside tools gets it that way too.
An agent that only extracts data does best with no tools and such a model.

## `max_tokens` and `temperature`

Both apply to every model call of the request, a sub-agent's included.

* **`max_tokens`** (or `max_completion_tokens`, which wins): the lowest of the request's,
  the agent's own `max_output_tokens` and the most the model can give. So an app can't
  raise the agent's limit, and a client's fixed large value does no harm. An answer that was
  cut off has `finish_reason: "length"`. A model that thinks before it answers may count
  its thinking too.
* **`temperature`**, from 0 to 2, replaces the agent's own. When LiteLLM knows that the
  agent's model refuses the value, as OpenAI's reasoning models refuse all but 1, the
  request is a `400`: leave it out. A sub-agent on such a model runs without it.

---

## Conversations that are not kept: `store: false`

With `"store": false` in the request, MATE deletes the conversation once it has answered.
Without the field, or with `true`, it is kept as before, and the agent's
[number of days](../user/conversation-retention.md) applies.

* **Each message has a session of its own.** The history the client sends is replayed to
  the agent as text. `X-MATE-Conversation-Id` doesn't matter, and nothing is read from or
  written to a stored conversation. Images and PDFs of earlier messages are not replayed:
  send them again with the message that needs them.
* **The whole conversation is deleted** right after the answer, also when the run fails:
  messages, files and what stands beside them. The traces, which are written a moment
  after the run, go within about two minutes. So does the conversation of a client that
  disconnected.
* **Usage and cost stay,** with the user and without the text, as for any deleted
  conversation.
* **The client's tools work as usual.** An answer with `tool_calls` keeps the session for
  the request that brings the results, at most 24 hours. A result that comes later is
  passed to the agent as text, with the history.
* **Long-term memory and online evals don't read it,** the inbox gets no summary of it, and
  the guardrail log has the hit without the text.
* **What the agent does with its own tools stays:** a file it saved elsewhere, a memory
  block, or a fact it wrote to the person's profile.
* **A request in the approvals inbox or a hand-over** keeps the conversation until that
  ends. The answer that follows can't be asked for: the next message has a new session. An
  approval that only the chat can give is cancelled with the conversation. An agent that
  needs either is better called with conversations stored.
* **When MATE can't note that the conversation must be deleted,** nothing runs and the
  request is a `503`.

This is about MATE. The model's provider, LangSmith or an OpenTelemetry collector keep what
their own settings say ([What leaves your server](../user/what-leaves-your-server.md)).

How it works (`shared/utils/unstored_conversations.py`): the session's id starts with
`openai_once_`, by which the readers above leave it out; the guardrail log also wants the row below. A row in `conversation_deletions`
(the session, when it is due, the attempts, no text) is written before the run. After the
answer the auth server asks the agent server to delete the session. The job
`unstored_conversations` runs every minute, deletes once more what is due, and removes the
row. If the server stops during a run, the job deletes the conversation an hour after the run
began. A deletion that fails is tried again, at most an hour apart.

---

## Authentication & Authorization

All requests to the `/v1` endpoints are authenticated and authorized using:
1. **Personal Access Tokens (PATs)**: Individual users generate PATs in the MATE dashboard. The PAT is sent as a bearer token (`Authorization: Bearer mate_pat_...`). MATE stores only the SHA-256 hash of the token for security.
   An app signed in as a person (`Authorization: Bearer mate_at_...`, see [Signing in from an app](app-sign-in.md)) is accepted too, in the workspace `X-MATE-Workspace` names, with the same role check.
   An **app key** (`Authorization: Bearer mate_app_...`, see [App keys](../user/app-keys.md)) is the one to put inside an app: it reaches only the agents the app was given, and works on `/v1` only. The role check below doesn't apply to it; the agent's `allowed_for_roles` must have `client_app`.
2. **Role Restrictions**: For a person, access to the OpenAI compatible endpoints is restricted by roles. By default, only users with the `admin` role, or the `developer` agent role in the token's workspace, are authorized to verify a PAT and call the API.
   * *Note: Permitted roles can be custom configured in the MATE `.env` file via `ALLOWED_API_ROLES=admin,developer`.*
3. **Rate limits and token budgets**: with `RATE_LIMIT_ENABLED=true`, the per-user, per-agent and per-project limits from [Rate limits](../user/rate-limits.md) apply to `/v1/chat/completions` too, and before them the app's own for an app key. A blocked request gets `429` with a `Retry-After` header.

---

## Step-by-Step Configuration Guide

### 1. Enable Model Exposure
An agent must be a **root agent** (it cannot have parent agents) to be exposed.
* **Via Dashboard UI**: Check the `Expose as Model` checkbox in the agent's configuration panel.
* **Via API**: Send a `PUT` request to `/dashboard/api/agents/{config_id}/expose` with a JSON payload of `{"expose": true}`.

### 2. Generate a Personal Access Token
* **Via Dashboard UI**: 
  1. Click on the user profile dropdown icon in the top right corner of the dashboard navbar.
  2. Select **Personal Tokens** from the menu. It is there for admins and users with a role in `ALLOWED_API_ROLES` (default `admin`, `developer`).
  3. Enter a descriptive token name (e.g. "VS Code Continue") and select an expiration period, then click **Generate Token**.
  4. Copy the generated token immediately. **For security, it is only shown once.**
* **Via API**: Send a `POST` request to `/dashboard/api/tokens` with a JSON payload:
  ```json
  {
    "name": "My VS Code Token",
    "expires_in_days": 30
  }
  ```
  Save the returned raw token (`mate_pat_...`). **It will only be shown once.**

### 3. Configure External Clients

#### OpenCode (`opencode.json`)
OpenCode is an open-source terminal-native coding agent. Register MATE as a custom provider. Use the `@ai-sdk/openai-compatible` package — the plain `openai` package targets `/v1/responses`, which MATE does not serve:

```json
{
  "provider": {
    "mate": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "MATE",
      "options": {
        "baseURL": "http://localhost:8000/v1",
        "apiKey": "mate_pat_your_generated_token"
      },
      "models": {
        "your-exposed-agent-name": {
          "name": "MATE Coder Agent",
          "tool_call": true
        }
      }
    }
  }
}
```

`tool_call: true` is what lets OpenCode hand the agent its own file and shell tools. MATE reports no context window of its own (see the note under `GET /v1/models`), so set OpenCode's per-model `limit` yourself if the defaults do not match the model your agent runs on.

#### Continue (config.json)
Continue is a popular VS Code and JetBrains extension. Add MATE under the `models` list:

```json
{
  "models": [
    {
      "title": "MATE Coder Agent",
      "provider": "openai",
      "model": "your-exposed-agent-name",
      "apiBase": "http://localhost:8000/v1",
      "apiKey": "mate_pat_your_generated_token"
    }
  ]
}
```

#### Cline / Roo Code
In your VS Code Cline/Roo Code settings panel:
1. Select **OpenAI Compatible** under the Model Provider.
2. Set **Base URL** to `http://localhost:8000/v1`.
3. Set **API Key** to `mate_pat_your_generated_token`.
4. Set **Model ID** to your MATE agent's name (e.g., `chess_mate_root`).
5. Enable the provider's function-calling / tool-use option if it is not on by default — without it the extension will not offer the agent its editor tools.

---

## Using it from VS Code

Everything above works from VS Code; the difference is only which extension carries the conversation.

* **opencode** ships a VS Code extension that runs the same agent as the terminal client and reads the same `opencode.json`, so the provider block above is all the configuration there is. This is the closest thing to the terminal experience.
* **Continue** uses `config.yaml` in recent versions. Declare MATE as an OpenAI-compatible model and say that it can call tools, otherwise Continue keeps it in plain chat:

```yaml
models:
  - name: MATE Coder Agent
    provider: openai
    model: your-exposed-agent-name
    apiBase: http://localhost:8000/v1
    apiKey: mate_pat_your_generated_token
    roles:
      - chat
    capabilities:
      - tool_use
```

* **Cline / Roo Code** work through the settings panel described above.

### Screenshots and image attachments

A client that attaches a screenshot sends it as an `image_url` content part; MATE forwards it to the agent as image data, so you can paste a failing screen into Cline or Continue and ask about it.

Two rules the bridge enforces:

* **Only inline data.** `data:image/png;base64,...` is accepted; an `https://` URL is not. Fetching an address the caller chooses would make the server issue requests on its behalf, which is an SSRF the bridge has no reason to offer. Coding agents send inline data anyway.
* **Images larger than 5 MB are not forwarded.** Base64 inflates a screenshot by a third, and past that the image costs more context than it is worth.

When an image cannot be forwarded — it was a URL, it was too large, or the agent's model has no vision support — the agent is told so in place of the image, rather than the attachment vanishing silently. An agent that never learns an image was dropped will happily answer about a screenshot it cannot see.

Vision support is read from LiteLLM's model capability map, and an image is held back only when that map positively says the agent's model is text-only. A model LiteLLM does not know — a custom or self-hosted endpoint — is allowed through, and the provider answers for itself; MATE does not guess from the model's name.

### PDF files

A PDF goes in a `file` part, as with OpenAI:

```json
{"role": "user", "content": [
  {"type": "text", "text": "What is the total?"},
  {"type": "file", "file": {"filename": "invoice.pdf", "file_data": "data:application/pdf;base64,JVBERi0..."}}
]}
```

At most **5 files of 10 MB** in a request, PDF only and inline only: a `file_id` or a URL is
refused for the reason an image's is. Base64 adds a third, and the whole request must stay
under `MAX_REQUEST_BYTES` (64 MiB unless set) and under the limit of a proxy in front of MATE.

A Gemini model, and one LiteLLM knows to read PDFs, gets the file itself, scans included.
OpenAI's and Azure's own models are the exception, since ADK would upload the file to the
provider's storage. They, and all other models, get the PDF's text. A scan has no text:
use a model that reads the file, or send its pages as images.

Unlike an image, a file that can't be used is a `400` that says why, not a note to the
agent: too large, not a PDF, unreadable, or without text for a model that needs it. A
`503` with `Retry-After` means that too many PDFs are being read at that moment.

A PDF in an `image_url` part, as some apps send it, still goes to the model as it is,
within the image limit of 5 MB. Files of earlier messages are not sent again: the
agent's session holds them.

### The model map

LiteLLM fetches that map from upstream when it is imported and falls back to a copy bundled in the package, so nothing here needs periodic updating. A deployment that does not want the startup fetch to `raw.githubusercontent.com` can set `LITELLM_LOCAL_MODEL_COST_MAP=True` and use the bundled copy, which is sufficient for these decisions.

### What MATE does not serve

The bridge implements chat completions only. That is enough for an agent conversation and not enough for everything an IDE extension might ask of a model:

* **No autocomplete.** Inline completion uses a different endpoint and a fill-in-the-middle model. Give Continue a separate `autocomplete` model; do not point that role at MATE.
* **No embeddings or reranking.** `/v1/embeddings` does not exist, so codebase indexing has to use another provider.
* **No `/v1/responses`.** Anything configured against the newer OpenAI Responses API will not find it.

---

## Example: Coding Agent Template (`coding-agent`)

MATE includes a pre-configured multi-agent template specifically optimized for software development. This template uses the code generation model `openrouter/qwen/qwen3-coder-next` (Qwen3 Coder Next) and connects three specialized agents:

1. **`coding_root`**: The Lead Coder (exposed as an OpenAI compatible model). It receives instructions, coordinates subagents, and generates core structures.
2. **`coding_tester`**: The Test Engineer subagent. It writes unit/integration tests and executes them using MATE's `code_executor` tool.
3. **`coding_security`**: The Security Auditor subagent. It scans code for OWASP Top 10 vulnerabilities, insecure dependency patterns, and secret leaks.

### Using the Coding Agent in External Tools

When you import the `Coding Agent` template in the MATE dashboard, the root agent is created with `expose_as_model` enabled, named `<project_slug>_root` (the template's prefix `coding_` is replaced with your project slug).

To use it in your external tools (like **OpenCode** or **Continue**), reference the generated model name (e.g., `<project_slug>_root`):

#### OpenCode Example Config
```json
{
  "provider": {
    "mate": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "MATE",
      "options": {
        "baseURL": "http://localhost:8000/v1",
        "apiKey": "mate_pat_your_generated_token"
      },
      "models": {
        "<project_slug>_root": {
          "name": "MATE Coding Team (Qwen Coder)",
          "tool_call": true
        }
      }
    }
  }
}
```

#### Continue Example Config
```json
{
  "models": [
    {
      "title": "MATE Coding Team (Qwen Coder)",
      "provider": "openai",
      "model": "<project_slug>_root",
      "apiBase": "http://localhost:8000/v1",
      "apiKey": "mate_pat_your_generated_token"
    }
  ]
}
```

---

## Example: Desktop Assistant Template (`desktop-assistant`)

A single agent for a client that brings its own tools. The client's tools are its local tools: files on the person's computer, or local MCP servers. The agent has web search (`google_search`) and nothing else that runs on the server, so a workspace owner who isn't a platform administrator can import it. Its instruction tells it to use only the tools it was given, to say what a write, move or delete will change and wait for a yes, and to treat what a tool returns as data. Its `require_confirmation` names `local_run_code`, MATE Workroom's tool that runs code, so that call asks in the chat first ([Approvals](client-contract.md#approvals)).

Imported as project "Desktop Assistant", the agent is `desktop_assistant_root`, with `expose_as_model` and `client_tools` on, so a client's tools reach it here and on `/run_sse` (see [A client's contract](client-contract.md#client-tools)), and the model `openrouter/google/gemini-3.5-flash-lite`. Change the model on the agent's page if your server has no OpenRouter key. A model group is not named, because the six default groups start empty and an agent naming an empty group isn't imported.

---

## Developer API endpoints reference

### Personal Access Tokens
* **`GET /dashboard/api/tokens`**: Lists all active PATs for the currently logged-in user.
* **`POST /dashboard/api/tokens`**: Generates a new PAT.
* **`DELETE /dashboard/api/tokens/{token_id}`**: Revokes and deletes a PAT.

### OpenAI Compatibility
* **`GET /v1/models`**: Lists exposed MATE models. `agents_config` carries no timestamps, so `created` is a fixed placeholder rather than a real creation date, and no context-window metadata is reported — configure limits on the client side.
* **`POST /v1/chat/completions`**: Executes chat completions (supports `stream: true` and `stream: false`, `tools`, `tool_choice`, and `role: "tool"` messages). `usage` counts only the turn being answered.
