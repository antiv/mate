---
title: "What leaves your server"
summary: Every connection MATE makes to another server, what it sends, and how to turn it off.
audience: user
order: 168
covers:
  - shared/utils/embedding_service.py
  - shared/utils/memory_extraction.py
  - shared/utils/handoff_prepare.py
  - shared/utils/model_pricing.py
  - shared/utils/tools/google_tools.py::google_search
  - shared/utils/template_service.py
  - shared/utils/standalone_feedback.py
  - server/csp.py
  - templates/base.html
  - static/css/redesign.css
---

# What leaves your server

MATE has no telemetry. It doesn't report usage or errors to anyone, and doesn't check
for updates. Every connection on this page is one you configure, or a default of a
library MATE uses, and each can be turned off. [Keep everything on your
servers](#keep-everything-on-your-servers) lists the settings in one place.

## When the server starts

LiteLLM, the library MATE calls most models through, downloads two files from GitHub
(`raw.githubusercontent.com`) on its own:

- **Its price table**, when the server starts. MATE prices model calls with it.
- **Anthropic's beta headers**, the first time an Anthropic model is called.

Both are plain downloads: nothing of yours is sent. To use the copies bundled with
LiteLLM instead, set:

```bash
LITELLM_LOCAL_MODEL_COST_MAP=True
LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS=True
```

The bundled price table is as old as the installed LiteLLM. A model it doesn't price
gets its price from [Settings](settings.md#model-prices).

**OpenRouter's price list** (`openrouter.ai/api/v1/models`) is downloaded once a day,
only when a call to an `openrouter/` model is priced. Nothing is sent with it either.

## Conversations: the models

**The agent's model gets the conversation:** the instruction, the messages, files the
user attached and what the tools returned. It goes where the model runs:

- **A provider's model** (`gemini-*`, `openai/`, `anthropic/`, `openrouter/`, ...) goes to
  that provider, on the workspace's key or the server's. See
  [Workspaces](workspaces.md#models-and-keys).
- **A model on your own server** (`ollama_chat/`, `lm_studio/`, `llamacpp/`, `localai/`,
  `llamafile/`, `hosted_vllm/`, or `openai/` with `OPENAI_BASE_URL`) stays there.
- **A [model group](model-groups.md)** with **Own servers only** accepts only models on
  your own network. It also checks every call's address and refuses calls that would
  leave.

**Deleting a conversation in MATE doesn't delete it there.** That holds for a
[time you set](conversation-retention.md), and for an app that sends `"store": false`. The
model still gets the conversation, and its provider keeps it as long as your contract or
account settings there say. The same goes for the traces and messages sent to the
[integrations](#integrations-you-set-up) below.

**An agent without a model** is on `GEMINI_MODEL`, which is `gemini-3.5-flash-lite` unless you
set it.

**Features beside the agent's model** send parts of a conversation to their own model:

| Feature | Its model | Unset |
|---|---|---|
| Memory search | `EMBEDDING_MODEL` | `off`: keyword search, and nothing is sent |
| Knowledge search | the source's model, or `KNOWLEDGE_EMBEDDING_MODEL` | `off`: keyword search, and nothing is sent |
| [Long-term memory](long-term-memory.md): what to remember about a person | the memory settings' model, else the agent's own | Nothing is remembered. Off unless turned on for the agent |
| Long-term memory: the facts kept, and the person's latest message, to find the closest | `KNOWLEDGE_EMBEDDING_MODEL` | `off`: found by keyword, and nothing is sent |
| A conversation's title in the Work Room | `TITLE_GEN_MODEL` | The title is its first words |
| Summary of a long conversation | `CONTEXT_COMPACTION_SUMMARIZER_MODEL` | The root agent's own model |
| An eval judged by a model | the case's judge, or `EVAL_JUDGE_MODEL` | The case is skipped |
| Online evals: real conversations scored | the agent's judge model, or `EVAL_JUDGE_MODEL` | Nothing is scored. Off unless turned on for the agent ([Evals](evals.md#score-real-conversations)) |
| Suggesting a fix to the instruction | `EVAL_IMPROVE_MODEL` | Refused |
| The hallucination guardrail | the guardrail's model | See [Guardrails](guardrails.md) |
| [Hand-over](handoff.md): the summary of a conversation for the team's inbox | the hand-over settings' `summary_model`, else the agent's own | No summary. Only for an agent with hand-over on; `"summary": false` turns it off |

Memory and knowledge search are the ones to look at: once `EMBEDDING_MODEL` or
`KNOWLEDGE_EMBEDDING_MODEL` names a hosted model, **memory blocks or documents go to its
provider to be embedded**, whatever model the agents are on. Name a local one, such as
`ollama/nomic-embed-text`, to keep them on your server. Before 2.4, `EMBEDDING_MODEL`
was `gemini/gemini-embedding-001` when unset, so a server with a Google key sent memory
blocks to Google.

**Long-term memory** sends a finished conversation's text, without tool calls or
results, to the model that picks the facts, on the workspace's key. What it keeps are
those short facts, on your server, never the conversation. Before each reply, up to ten
of them go to the agent's own model with the conversation.

For an agent on a group with **Own servers only**, MATE leaves out each of these features
when its model would leave. See [What else MATE sends a conversation
to](model-groups.md#what-else-mate-sends-a-conversation-to).

**Generate** on the [Skills](skills.md#generate-a-skill) page sends the description you
type, and nothing else, to `SKILL_GENERATOR_MODEL`, else `EVAL_IMPROVE_MODEL` or
`EVAL_JUDGE_MODEL`, on the workspace's key. With none of them set, it is off. An app that
drafts an agent from a description sends that description, and the names and descriptions
of the workspace's skills, to the same model.

## Tools

A tool sends what the agent gives it to where the tool works. An agent without the tool
doesn't send anything there.

| Tool | Where it goes | What it sends |
|---|---|---|
| `google_search` | Tavily with `TAVILY_API_KEY`, DuckDuckGo without | The search query |
| `file_search` | Google's File Search (the Gemini API) | The uploaded files, and the queries |
| `google_drive`, `cv_tools` | Google Drive, on the service account | The file and folder ids it reads |
| `google_calendar` | Google Calendar, on the service account | The events it reads and creates |
| `image_tools` | The image model's provider (`IMAGE_MODEL`, unset: OpenAI's `dall-e-3`) | The prompt |
| `image_editing` | The image model's provider, as for `image_tools`; and the site of an image given by its URL | The prompt and the image to edit |
| `image_data_extraction` | Ollama at `OLLAMA_HOST`, or OpenRouter or OpenAI | The image |
| `browser` | Any page the agent opens | What a browser sends: the address, what the agent types |
| `mcp` | Wherever the MCP server is | The tool's arguments. A server started with `npx` or `uvx` downloads its package from npm or PyPI the first time. Connecting or ending an [account](connected-accounts.md) also reaches the service people sign in at |
| `supabase_storage` | Your Supabase project | The files it stores |
| `code_executor` | Runs in the [sandbox](../dev/sandbox.md), or on the server | Nothing from the sandbox, which has no network. From the server nothing, unless the code itself connects somewhere. See [Code executor](../dev/code-executor.md) |

`memory_blocks`, `docs`, `user_profile`, `shop`, the mystery game's tools and the
Create Agent tool stay on your server. Subagent delegation runs a model, as above.

The wizard reads a business's website with the same browser, and sends its text to
`WIZARD_ANALYSIS_MODEL`. See [Agent Builder Wizard](wizard.md).

## Integrations you set up

Each of these is off until you configure it:

| Integration | Where it goes | What it sends |
|---|---|---|
| Sign-in with Google or GitHub | The provider | The sign-in, and a request for the user's email. See [SSO](../dev/sso-setup.md) |
| [Slack](slack.md) | `slack.com` | The messages the agent answers, and approval requests |
| [Telegram](telegram.md) | `api.telegram.org` | The messages the agent answers, operators' answers, and approval requests |
| [WhatsApp](whatsapp.md) | `graph.facebook.com` | The messages the agent answers, and operators' answers |
| Notifications: alerts, approvals, triggers, new users, hand-overs | Your webhook, Slack, Discord or SMTP server | What the notification says. An approval request names the tool and its arguments, never their values; a hand-over names the agent and links to it, never the conversation |
| [Triggers](triggers.md) | The URL or email address you name | The agent's answer |
| [External agents](external-agents.md) | The agent's address | The message the agent passes on |
| Artifacts (`ARTIFACT_SERVICE`) | Supabase or S3 | Files the agents save |
| Tracing | LangSmith (`LANGSMITH_TRACING`) or your OpenTelemetry collector (`OTEL_EXPORTER_OTLP_ENDPOINT`) | Every agent's prompts and answers |
| Remote templates (`TEMPLATES_REMOTE_URL`) | That address | Nothing. The gallery is downloaded from it |
| Feedback from a standalone build (`MATE_FEEDBACK_URL`) | Your central MATE | The feedback users give |

Workspaces other than Default can't reach addresses on your private network (webhooks, MCP
servers, model endpoints) unless `OUTBOUND_ALLOW_PRIVATE_NETWORK` is on. See [Requests to the server's own
network](../dev/auth-and-access.md#requests-to-the-server-s-own-network).

## The browser of whoever opens the dashboard

The dashboard's pages load some libraries from public CDNs. The request comes from the
viewer's browser, not from the server, and the CDN sees the viewer's address:

| Host | What |
|---|---|
| `cdn.jsdelivr.net` | Chart.js, Monaco, React and React Flow (Visual Builder), markdown-it, Pyodide |
| `cdnjs.cloudflare.com` | Font Awesome icons, the Ace editor |
| `fonts.googleapis.com`, `fonts.gstatic.com` | The dashboard's font |

The Work Room's canvas runs **Dart code on `dartpad.dev`** (Google): the code is sent
there. Python code runs in the browser, with Pyodide.

There is no setting yet to serve these libraries from your own server. The
[widget](widget.md) and the standalone chat page load nothing from elsewhere.

## Installing and upgrading

Installing downloads MATE and its dependencies: the image from `ghcr.io`, or packages
from PyPI, Chromium for the browser tool, and the models you pull into Ollama. That
happens once per version, or per model. A running
server doesn't download any code, except an MCP server started with `npx` or `uvx`.

## Keep everything on your servers

| Setting | Value |
|---|---|
| Models | Agents on a group with **Own servers only**, such as `local`, filled with Ollama models |
| `GEMINI_MODEL` | A local model, such as `ollama_chat/qwen3:8b` |
| `EMBEDDING_MODEL` | `off`, or a local embedding model, such as `ollama/nomic-embed-text` |
| `KNOWLEDGE_EMBEDDING_MODEL` | `off`, or a local embedding model |
| `TITLE_GEN_MODEL`, `EVAL_JUDGE_MODEL`, `CONTEXT_COMPACTION_SUMMARIZER_MODEL` | Unset, or local models |
| `LITELLM_LOCAL_MODEL_COST_MAP`, `LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS` | `True` |
| `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `TAVILY_API_KEY`, ... | Unset |
| Tools | None of `google_search`, `file_search`, `google_drive`, `google_calendar`, `cv_tools`, `image_tools`, `image_editing`. `mcp` only for servers on your network |
| Tracing | `LANGSMITH_TRACING` off. An OpenTelemetry collector only on your network |

With these, the server connects only to your own machines. The dashboard's CDNs remain,
in the viewer's browser.

`docker-compose.local.yml` runs MATE with Ollama and sets the models, LiteLLM and keys
of this table for you. See [Fully local, with
Ollama](../dev/deployment.md#fully-local-with-ollama).
