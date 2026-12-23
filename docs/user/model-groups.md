---
title: "Model groups"
summary: An agent names a group, such as group/coding, and a platform administrator says which models are in it.
audience: user
order: 166
covers:
  - templates/dashboard/model_groups.html
  - static/js/model-groups-page.js
  - server/model_group_routes.py
  - static/js/model-choice.js
  - shared/utils/model_groups.py
  - shared/utils/group_model.py
  - shared/utils/langgraph/group_model.py
  - static/js/workspace-groups.js
  - server/workspace_model_routes.py::*group*
---

# Model groups

An agent may name a group instead of a model: `group/coding`. Which
models are in the group is decided on **Control Room → Platform → Model groups**, so
changing a model means changing one list instead of every agent. Only platform
administrators can open that page.

## Put an agent on a group

Choose **Group** under **Model**, on the agent's page or in the Visual Builder's side
panel, and pick one. The line under it says which model **answers now** in this
workspace, or why none does. A group without models can't be picked. **Fallback model**
is hidden, as the group's next models take its place, and comes back with **Model**.

The agent's configuration holds `group/<name>` in `model_name`, as its API, versions,
exports and templates do. In the widget's admin page, type it into **Model**.

An agent with the [Create Agent](tools-and-mcp.md) tool sees the groups with
`list_model_groups`, and may put the agents it makes or changes on one.

## Which model answers

- **The list is the group's, or the workspace's own** when it keeps one for the group (see
  [A workspace's own list](#a-workspaces-own-list)).
- **The first model of the list that the agent's workspace has a key for**: its own, under
  [Models and keys](workspaces.md#models-and-keys), or the server's where the workspace
  may use it. A model on a local server needs no key.
- **The next one only when the provider is unavailable**, by the rules of the
  [fallback model](fallback-model.md#when-it-fires). If that one is unavailable too, the
  next, to the end of the list. The list takes the fallback model's place: an agent on
  a group doesn't use its **Fallback Model**.
- **It is looked up on every call.** A changed group or key applies to the next message,
  without reloading anything.

[Usage](usage-and-audit.md) and [traces](sessions-and-traces.md) name the model that
answered, with the group beside it, and cost is that model's. A call fails, and says why, when:

- the workspace has no key for any model of the group;
- there is no such group, or it has no models. It never goes to another model.

Saving an agent is refused when its group doesn't exist or has no models, and when it
also has a **Model Base URL** or **Model API Key**, which belong to one model. So are a
rollback, an import and a template that bring such an agent. A
[subtask](subagent-delegation.md) may be given a group as its model too. Image
generation, memory search and the eval judge keep their own settings.

## A workspace's own list

A workspace can keep its own list of models for a group, for example when it has a key
for one provider only, or wants its agents on other models than the installation's. On
**Control Room → Models and keys**, under **Model groups**, each group shows the list in
use (the group's, or **This workspace's**) and the model that answers now.

1. Click **Edit** on the group. The list starts as a copy of the group's.
2. Add, remove and order its models, as on the group's own page: a model must do what
   the group needs (call tools, read images), confirmed by you where LiteLLM doesn't say,
   and with **Own servers only** it must run on the installation's own servers.
3. Click **Save**. The workspace's agents on the group use it from their next message.

**Use the group's** drops the workspace's list, and its agents go by the group's again.
Owners and admins of the workspace change it. A platform administrator's change to the
group's list doesn't reach a workspace with its own: the group's page names those
workspaces under its models, and doesn't offer their agents when it tries a change on
their evals. Deleting the group deletes the workspaces' lists of it. Each change is in the
workspace's audit log as `workspace_model_group.update`, with the list before and after.

## The groups

A new installation has six groups without models: `standard`, `fast`, `reasoning`,
`coding`, `vision` and `local`. Rename their labels, change them or delete them as you
like; a deleted one doesn't come back. A group without models can't be used.

## A group

| Field | What it is |
|---|---|
| **Name** | What agents name it by. Lowercase letters, digits and hyphens. It can't be changed later |
| **Label**, **Description** | How people see it |
| **Its models must** | **Call tools** and **Read images**. Every model in the group has to do what is ticked |
| **Own servers only** | Every model runs on an endpoint in this server's own network |
| **Models, in order** | At most ten, written as in an agent's Model Name. The arrows change the order |

**Save** checks the whole group and says what is wrong:

- **A name LiteLLM can't place** is refused, as is a name without a provider that isn't
  a Gemini model (`gpt-4o`; write `openai/gpt-4o`).
- **A model LiteLLM knows can't do it** is refused: one without images in a group
  that reads images.
- **A model LiteLLM says nothing about** (many on OpenRouter, anything new on Ollama)
  gets a checkbox on its row. Tick it if you know that the model can.

## Own servers only

A model is accepted when both hold:

- **Its provider's endpoint is yours to name:** `ollama`, `ollama_chat`
  (`OLLAMA_API_BASE`), `lm_studio`, `llamacpp`, `localai`, `llamafile` (their
  `..._BASE_URL`), `hosted_vllm` (`HOSTED_VLLM_API_BASE`), or `openai`, when
  `OPENAI_BASE_URL` or `OPENAI_API_BASE` is set. Without a variable, the local servers
  are at `localhost`.
- **Every address that endpoint resolves to** is private or the machine itself. A host
  that doesn't resolve is refused.

An Ollama model whose tag is `cloud` or ends in `-cloud` runs on Ollama's servers, and
is refused. Ollama can also give such a model another name, which MATE can't see: keep
those off the Ollama server of such a group.

Both are checked again on every call, on the address the call would go to. A workspace
whose own entry for the provider has an address elsewhere doesn't use that model. A
subtask of such an agent stays in its group, or in another one with Own servers only.

### The agent's tree

The agents of one tree (a root and its sub-agents, linked by **Parent agents**) see one
conversation. When one of them is on a group with Own servers only, each of them that has
a model is on such a group too; a Loop or Graph agent has none of its own.

- **Saving** an agent that breaks this is refused, wherever it is saved: the agent page,
  the Visual Builder, an import, a rollback to an older version, and an agent that
  creates or changes another one. The message names the two agents.
- **Own servers only** can't be turned on for a group while one of its agents is in a
  tree with an agent elsewhere.
- **An agent that breaks it anyway** (stored before, or changed in the database) is not
  built, and the server's log says why. On ADK its tree runs without it and its
  sub-agents, or not at all when it is the root; on LangGraph the tree doesn't run.

### What else MATE sends a conversation to

What MATE does with a conversation beside the agent's own model goes to that feature's
model. For an agent whose tree keeps to its own servers, each of them is asked first, on
the key and address the call would go with, and is left out when it would leave:

| Feature | Its model | Left out, then |
|---|---|---|
| A conversation's title in the Work Room | `TITLE_GEN_MODEL` | The title is its first words |
| The summary of a long conversation | `CONTEXT_COMPACTION_SUMMARIZER_MODEL` | The root agent's own model summarizes |
| Memory search | `EMBEDDING_MODEL` | Keyword search. Memory blocks are the project's, so this holds for every agent of a project that has such an agent |
| Knowledge search | the source's model, or `KNOWLEDGE_EMBEDDING_MODEL` | Keyword search, for the same reason |
| [Long-term memory](long-term-memory.md): what to remember | the memory settings' model, else the agent's | Nothing is remembered from the conversation |
| Long-term memory: finding the closest facts | `KNOWLEDGE_EMBEDDING_MODEL` | Keyword search, for the same reason as memory search |
| [Hand-over](handoff.md): the summary for the team | the hand-over settings' `summary_model`, else the agent's | No summary is written |
| The hallucination guardrail | the guardrail's model | The check is skipped, and its log says why |
| An eval judged by a model | the case's judge, or `EVAL_JUDGE_MODEL` | The case is skipped, and its result says why |
| Suggesting a fix to the instruction | `EVAL_IMPROVE_MODEL` | Refused, with the reason |

Not covered:

- **Tools** send what the agent gives them where they go: image generation, File Search
  (Google's), web search, MCP servers, webhooks. Give such an agent only tools that stay
  on your servers.
- **Memory blocks are shared** by the agents of a project. An agent elsewhere in the same
  project reads what such an agent wrote; keep it in a project of its own.
- **Tracing** goes where it is set: LangSmith (`LANGSMITH_TRACING`) or an OpenTelemetry
  collector (`OTEL_EXPORTER_OTLP_ENDPOINT`) gets the prompts of every agent.
- **Hardcoded agents** (the `agents/` folder) are on the model their code names.
- **An address is checked when the call is made**, not held for it: a host whose name
  resolves elsewhere a moment later, by whoever controls its DNS, isn't caught. Name your
  own servers by an address, or by a name only you control.

## Groups that agents use

**Agents** counts the agents of every workspace that name the group. Click the number to
see them. While there are any:

- **the last model** can't be removed;
- **Own servers only** can't be turned off, and is turned on only for whole trees (see
  [The agent's tree](#the-agent-s-tree));
- **Delete** lists them, and moves them to another group in the same step. Agents of a
  group with Own servers only can move to another such group and no other. Each agent
  gets a new version and an audit entry in its workspace.

## Try a change on the agents' evals first

Saving a group's list changes every agent that uses it at once, and none of them gets a
new version. Before you save, you can see what the change does to their
[eval](evals.md) scores:

1. Click **Edit** on the group and change its models.
2. Under **Try it on their evals first**, the agents that use the group and have test
   cases are listed with their workspace, how many cases they have, and their last
   saved result: score, how many passed, and on which model.
3. Tick the agents to run. Only the Default workspace's agents are ticked to start
   with, as the others run on their own workspace's keys.
4. Click **Run their evals on this list**.

Each agent runs its active test cases with its current configuration, on the list as it
stands in the dialog, its flags included. The table shows each agent's last saved result
beside the new one, with the model that answered and what the run cost.

- **Nothing is saved:** not the results and not the group. Click **Save** when you are
  happy with the list; **Cancel** leaves the group as it was.
- **The calls are real.** They cost tokens on each agent's workspace keys and show on
  Usage under `eval_runner`.
- The list is checked as it would be on **Save**: a model that LiteLLM doesn't know
  needs its abilities confirmed, and Own servers only refuses models elsewhere.
- A run takes at most 50 test cases in all; choose fewer agents for more.

## The audit log

`model_group.create`, `model_group.update` and `model_group.delete`, with the group and
its list before and after the change. A delete names the agents it moved and where.
`model_group.evals_run` records a run of the agents' evals: the list, the agents and the
number of cases.
