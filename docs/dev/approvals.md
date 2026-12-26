---
title: Approval requests
summary: How a require_confirmation pause is recorded, answered once by whoever may answer it, resumed, announced, expired and cancelled, on both runtimes.
audience: dev
order: 65
covers:
  - shared/utils/approval_service.py
  - shared/utils/approval_resume.py
  - shared/utils/approval_chat.py
  - shared/utils/slack_approvals.py
  - shared/utils/telegram_approvals.py
  - shared/utils/channel_links.py
  - server/channel_link_routes.py
  - shared/sql/migrations/*/V077__channel_links.sql
  - shared/sql/migrations/*/V078__channel_links_per_workspace.sql
  - shared/utils/run_surface.py
  - shared/callbacks/approval_plugin.py
  - shared/utils/approval_config.py
  - shared/utils/approval_rules.py
  - static/js/approval-settings.js
  - templates/dashboard/modals/approval_settings_modal.html
  - shared/utils/approval_notify.py
  - shared/utils/notify.py
  - shared/sql/migrations/*/V050__approval_requests.sql
  - shared/sql/migrations/*/V051__approval_approver.sql
  - shared/sql/migrations/*/V060__approval_a2a_task.sql
  - shared/sql/migrations/*/V061__approval_matched_rule.sql
  - shared/sql/migrations/*/V084__approval_delivery_error.sql
  - shared/utils/tools/confirmation.py
  - templates/dashboard/approvals.html
  - static/js/approvals-page.js
---

# Approval requests

An agent with `require_confirmation` on a tool pauses before the tool runs and
emits an `adk_request_confirmation` function call. The run continues when a
function response with the same id comes back on the same session. The user guide
explains what the person chatting sees ([Tools and MCP servers](../user/tools-and-mcp.md)).

Each pause is recorded as a row of `approval_requests` (migrations V050 and V051)
(`documents/design/approvals-inbox.md`). Who answers depends on where the run came
from and on the agent's `approver` setting (below):

- **A chat** (`source` `chat`), with `approver` `chat` (the default): the person
  chatting answers on the card; the row records the answer.
- **A chat with `approver` `inbox`:** the card has no buttons, and only an admin
  answers, in the inbox. With `either`, both may, and the first answer wins.
- **Any other run** (a trigger, the OpenAI-compatible API, Slack, Telegram, WhatsApp, an eval,
  A2A, MCP):
  nobody is there to answer, so the request waits in the inbox, whatever `approver` says.

An admin decides an inbox request on the Approvals page or with
`POST /dashboard/api/approvals/{id}/decide`. The auth server then sends the answer
to the paused run, and a trigger's output goes out once it has finished. A request
nobody decides expires. A request the inbox answers is announced to the agent's
`notify` destination.

## The agent's settings

`require_confirmation` in the agent's `tool_config` is a list of tool names, or an
object (`shared/utils/approval_config.py`):

```json
{"require_confirmation": {
    "tools": ["issue_refund"],
    "rules": {"wire_money": [{"when": "amount > 100", "then": "ask"}]},
    "approver": "inbox",
    "notify": {"type": "slack", "url": "https://hooks.slack.com/..."},
    "expires_after_minutes": 1440
}}
```

| Field | Meaning |
|---|---|
| `tools` | the tools that ask first; the list form is this alone |
| `rules` | per tool, rules on a call's arguments ([Rules on arguments](#rules-on-arguments)); `tools` may then be empty |
| `approver` | `chat` (default), `inbox` or `either`: who answers a chat's request |
| `notify` | `{"type": "http" \| "email" \| "slack" \| "discord", "url" or "to", ...}`, as an alert rule's destination; shown masked, as that is |
| `expires_after_minutes` | 1 to 129,600; else `APPROVALS_EXPIRE_MINUTES` |

- **Both runtimes read `tools` and `rules` through `approval_config.parse`:** `ToolFactory._apply_confirmation_wrapping` on ADK, and `AgentBuilder._local_tools` (for `_build_tools`) on LangGraph ([Which tools ask](#which-tools-ask)). A value that doesn't validate is read with defaults, so an older agent still loads.
- **Saving checks it.** Creating, updating and importing an agent answer 400 with `approval_config.validate`'s messages (`_refuse_bad_approval_config`).
- **The editor** is `static/js/approval-settings.js` with its dialog in `templates/dashboard/modals/approval_settings_modal.html`, opened from the Visual Builder's agent panel (**Approvals → Configure**).
  - `mateApprovalSettings.open(agent, onSave)` reads the agent's `tool_config`, and `write` puts the settings back into it, keeping its other keys.
  - It writes the list when only tools are set, and the object otherwise.
  - `rules` is edited as rows, one per rule with its tool: `ruleRows` turns the object into rows, and `rulesOf` turns the rows back. An empty row is left out; a row without a tool or a condition stops the save. With rules, no tools typed keeps the entry, as the object.
  - **Try a call** (`tryRules`) posts the dialog's tools and rules, the tool and its arguments to `POST /dashboard/api/approval-rules/try`, which reads no agent. It answers 400 with `validate`'s messages, or `{outcome, rule, why, message}` from `decide`: `message` is `refusal()` for refuse and `ask_hint()` for ask. A tool only in `tools` asks, and one in neither runs. `tried` is the line the dialog shows.
  - **Client tools:** for a `tool_config` with `"client_tools": true`, `clientTools` gives MATE Workroom's tool names (`CLIENT_TOOLS`: `local_run_code`, `local_write_file`, `local_read_file`, `local_list_directory`, `get_local_time`). The dialog shows them as buttons that add the name to the tools (`addTool`, `withTool`), and in the `approvalSettingsToolNames` datalist of the rule and Try tool fields. Workroom declares more names for the MCP servers the person connects; those aren't known here and are typed. The Desktop Assistant and MATE Workroom Showcase templates list `local_run_code` in `require_confirmation`.
  - No tools and no rules removes the entry.
  - It checks what `validate` checks before calling `onSave`, which saves the agent and resolves to `true`. On anything else the dialog stays open.
  - `summary` is the line the panel shows.
  - A notify destination keeps the fields the dialog doesn't show (`headers`, `timeout`, `subject`) while its type stays the same.
- **The row keeps the settings of its time.** `record_request` copies `approver`, and sets `expires_at` from `expires_after_minutes`. It reads the agent that asked, else the run's root, as for the scope. A later change of the agent doesn't move requests already waiting.
- **Agents the database doesn't know:**
  - A hardcoded sub-agent takes its root's settings.
  - A sub-agent built by `subagent_delegation` runs in a `Runner` of its own, without the plugin, and its events never reach the chat. A tool it may only run with approval is never approved there. `_run_single_subagent` sees the `adk_request_confirmation` call (`parse_confirmation_call`) and stops the subtask with `approval_needed`. The delegation then asks for its parent (below).

### Rules on arguments

`rules` maps a tool's name to a list of rules (`shared/utils/approval_rules.py`):

```json
"rules": {"issue_refund": [
    {"when": "amount > 100", "then": "ask"},
    {"when": "currency not in ['EUR', 'RSD']", "then": "refuse", "reason": "Only EUR and RSD refunds"}
]}
```

- **The condition** is parsed with `ast.parse(mode="eval")` and turned into a tree of tuples (`parse_condition`). Only these nodes are taken:
  - a field (`amount`, or `customer.country` for a key of an object);
  - a literal: a number, a string, `true`/`false`/`null` or Python's spelling, and a list of literals;
  - the comparisons `==`, `!=`, `<`, `<=`, `>`, `>=`, `in` and `not in`, chained comparisons included;
  - `and`, `or`, `not`.

  Anything else is refused with a message naming it: a call, a subscript, arithmetic, `is`, a comprehension. The tree is evaluated by `evaluate`, which looks fields up as dictionary keys. Nothing is run as code, and `a.__class__` is the key `__class__` of `a`. A condition is at most 500 characters and 32 levels deep.
- **Fails closed.** A rule that can't be told true or false asks, whatever its `then`: a field it names is missing, a value has another type than what it is compared with, `<` on something that isn't a number or a string, a field alone that isn't `true` or `false`. Every part of a condition is evaluated, so `a or b` with `b` missing asks even when `a` is true. A bool is not a number, nor is NaN or infinity (`_kind`): a model on LiteLLM can send them, as Python's `json.loads` reads the bare tokens.
- **Text** is compared through `_text()`: NFKC, Unicode format characters (category `Cf`, such as a zero-width space) dropped, `casefold()`, `strip()`. That holds for `==`, `!=`, `in` and `not in`, not for `<` and `>`. When the right of `in` is a field whose value is a list of strings, and no item equals the text but one contains it, the rule is undecided: many tools take a string or a list for the same argument, and a rule written for a string would otherwise not match.
- **The outcome** of a call is the strictest its tool's rules give (`decide`): refuse, then ask, then run, so the order of the rules doesn't matter. A tool also in `tools` asks when no rule matches; otherwise it runs. `Decision` names the rule that gave the outcome, and, for an undecided one, why.
- **A saved rule that doesn't validate** (written to the database directly, or before validation) asks on every call (`read_rule`).
- **Saving checks every rule:** the condition, `then` (`ask` or `refuse`), `reason` (text of at most 300 characters), no other fields, at most 50 rules per tool. `validate`'s messages name the rule, such as `require_confirmation.rules.issue_refund[1].when: ...`.
- **Applied per call** on both runtimes, to the arguments as the model sent them ([Which tools ask](#which-tools-ask)):
  - **refuse:** the tool doesn't run. The agent gets `refusal()`: the rule's `reason`, or "a rule on its arguments refuses it", never the condition. `approval_service.log_refusal` writes an `approval.refused_by_rule` audit entry (below). Nothing is recorded in `approval_requests`, as nothing waits.
  - **ask:** the call pauses as any confirmation does, with `ask_hint()` as its hint: the rule's `reason`, or that a rule asks, or that an argument a rule needs is missing or of another type. The condition is not in the hint either, so the person chatting doesn't learn the threshold from the card. The confirmation's payload has `mateAsk` from `ask_detail()` (`ASK_DETAIL_KEY`): `{"by": "rule"}` with the rule's `reason`, or with `undecided: true`, and `{"by": "tool"}` for a tool in `tools` no rule matched; a client shows it without parsing the hint. It is set where MATE asks: `_ruled` in `confirmation.py`, `ClientTool.run_async`, and `_decided` in `langgraph/hitl.py`. ADK's own `require_confirmation=True` on a tool with no rules sends no payload.
  - **run:** the tool runs without asking.
- **The request records the rule** in `matched_rule` (V061): `record_request` decides the call again with the agent's settings (`_matched_rule`) and keeps the condition of the rule that asked. `NULL` for a tool in `tools` that no rule matched, and for a delegation's several calls. The inbox's dialog shows it as **Asked by rule**.

### A sub-agent's request

`delegate_subtasks` (`shared/utils/tools/subagent_delegation_tool.py`) asks once for
every call its subtasks stopped at, as a confirmation of its own call:

- **The request:** the confirmation's payload has `mateDelegated`: each call's subtask, tool, arguments and the tools the subtask asked for. The hint names the subtasks that ask, followed by `ask_hint()` of each call a rule of the parent's `require_confirmation` asked for. `_hint` decides those again from the parent's settings; it doesn't take the subtask's confirmation hint, which comes from the subtask's events. The chat cards (`_confirmationCardHtml` in `static/js/widget/chat.js` and `static/js/standalone/chat.js`) show those calls in place of the delegation's own, as the inbox does. `parse_confirmation_call` records the row under the subtasks' tool and arguments, not the delegation's; a single call's arguments as they are, several as a list. It reads `mateDelegated` only for `delegate_subtasks`, so another tool's payload can't name calls it doesn't run.
- **The wait:** the results of the subtasks, the calls and how many subtasks ran are kept in the parent's session state under `mate_delegation:<hash>`, so the decision doesn't run them again. The hash is of the model's call id and the tasks: on LangGraph, `tool_adapter` gives every adapted tool the model's call id as `function_call_id`, as ADK does, and some models give two calls one id.
  - On ADK, the tool calls `tool_context.request_confirmation` and returns `awaiting_approval`. ADK calls it again with `tool_confirmation` once answered. It takes that as the decision only when the confirmation answered is its own (its payload has `mateDelegated`). When `delegate_subtasks` is itself in `require_confirmation`, ADK asks first and calls it again approved, and the subtasks run as on a first call.
  - On the LangGraph runtime, it pauses through `hitl.wait_for_decision`. The tool node runs again from its start when resumed, and finds the results in the state, which the executor saved with the pause.
- **What runs:** the session's user can write its state (a `PATCH` of the session, or `state_delta` on a run).
  - The entry is sealed with an HMAC (`_keep`, `_cached`), keyed from `MATE_SECRET_KEY`, or from a key of the process's own when it is unset. An entry whose seal doesn't match is not read, and the subtasks run as on a first call. Without `MATE_SECRET_KEY`, a restart while a delegation waits loses its entry: on ADK the approved calls still run, but the other subtasks' results are missing from the summary; on LangGraph the subtasks run again and ask again.
  - On ADK, the calls come from the confirmation event the agent made (`_asked_calls`), not from the entry.
  - On LangGraph, the confirmation id is made from the key, a nonce kept in the entry and the calls (`confirmation_call_id`). An answer given for other calls is not this one's, and the run pauses again. The nonce is new each time the delegation asks, so a repeated delegation is a new request, not one decided already.
- **Approved:** each subtask's calls run with its tools, built once as the subtask's were from what the parent holds (`_build_subagent_tools`), told not to ask again, and closed afterwards (an MCP server's toolset, `_run_approved`). Each result becomes the subtask's `output`.
  - On ADK each call gets a tool context of its own, with a call id of its own (`_call_context`). Its state and artifact changes are passed on to the delegation's call. A call that asks for another confirmation or a credential gets an error as its result, and nothing it asked for is sent.
- **Rejected or expired:** nothing runs, and the subtask is `rejected`.
- **No tool context:** a delegation called without one can't ask. It returns the subtasks with `approval_needed`, as before 2.3.

## Which tools ask

`require_confirmation` is applied by name to everything an agent is given:

- **ADK** (`shared/utils/tools/confirmation.py`, from `ToolFactory`): a function becomes a
  `FunctionTool` that asks; a tool object, and each tool a toolset lists, is told to ask
  (`_require_confirmation`, which `FunctionTool` and `McpTool` read).
  - A tool with `rules` is decided per call instead (`_ruled`). Its `run_async` is replaced on the instance, and `_require_confirmation` is off. The new `run_async` decides from `args`, then refuses, asks the way `FunctionTool` and `McpTool` do (`request_confirmation`, `skip_summarization`, then the rejection when answered no), or calls the original. A function becomes a `FunctionTool` for this, and an MCP tool is wrapped each time its toolset lists it.
  - The original stays as `_mate_run_unasked` (`UNASKED_RUN`). A delegated call approved for its parent runs it, so it isn't decided again (`subagent_delegation_tool._run_call`).
  - A toolset that lists the same objects each time, as ADK's `SkillToolset` does, gets `_ruled` again on each listing. `_ruled` wraps the tool's `UNASKED_RUN` when it has one, so the rules apply once, not once per listing.
  - Another tool object that runs here (its class has its own `run_async`, as `run_skill_script` does) and has no `_require_confirmation` asks through `_ruled` with no rules.
- **LangGraph** (`shared/utils/langgraph/hitl.py`): a function and a LangChain tool, such as
  an MCP server's, pause with `interrupt()` before they run. With `rules`, `_decided`
  refuses, pauses with the rule's hint, or lets the call run.
- **A tool in a person's connected account** asks without being named, unless it only reads or the
  server's settings let it run ([Connected accounts](connected-accounts.md#changes-ask-first)).
- **A named tool that can't ask is left out,** so it never runs without asking: one run by the model's provider, with no `run_async` of its own, such as ADK's built-in Google Search.
- **Client tools** run in the caller's program, and the rules apply to them by the
  declared name. The client runs only a call in its event's `longRunningToolIds`
  ([A client's contract](client-contract.md#client-tools)), so a call is marked only
  once it may run:
  - **ADK** (`tools/client_toolset.py`): `ClientToolset` takes the agent's approvals.
    `ApprovalCapturePlugin.on_event_callback` keeps a call in the model event's
    `longRunningToolIds` only when the rules let it run (`long_running_ids`); when that
    raises, every call of a client tool with rules is left out. `ClientTool.run_async`
    decides the call as `_ruled` does: refused, asked, or let through. An approved call
    is kept by invocation id (`_approved`), and the plugin's `before_model_callback`
    answers the next model step with the call itself (`take_approved`), which ADK marks
    long-running; the tool lets it through without asking again (`_handed`), and
    `after_run_callback` drops what is left.
  - **LangGraph**: `_build_react_agent` wraps the client's tools with
    `apply_confirmation_wrapping`, so a call pauses on the card before the client tool's
    own pause, which is what hands the call to the client.
  - A request for a client tool is answered in the chat (`record_request(chat_only=True)`):
    the inbox resumes a run on the server, without the client's tools. On LangGraph the
    tools that count are the ones the agent got (`BuiltAgent.client_tool_names`): a
    client that declares the agent's own tool's name doesn't move its card to the chat.
    On ADK, `ClientToolset.is_client_tool` checks the agent's own names, its toolsets'
    included (`own_names`), and says no when they can't be listed.

`shared/test/test_confirmation_every_tool.py` runs a real MCP server on both runtimes,
and `shared/test/test_approval_rules_runtime.py` applies rules to it and to a function.

### Client tools: security review (step 3.5)

What was checked, and where it holds:

- **A client tool that takes the name of the agent's own.** ADK keeps the last tool of
  a name, in the model request and when it resumes a run after an approval
  (`_confirmation.py` builds its tools from `canonical_tools`). The `ClientToolset` comes
  last, so a client tool named like an MCP or skills tool took that tool's calls: the
  client was handed them and could answer for the agent's own tool. `get_tools` now
  leaves out a declared name that the agent's tools or toolsets have (`own_names`, listed
  once an invocation, the last 256 kept); when a toolset can't be listed, the client
  gets no tools for that call. LangGraph builds the agent's tools, MCP ones included,
  before the client's (`reserved_names`).
- **A client tool named like the runtime's own call.** A tool named
  `adk_request_confirmation` let the model make an approval card up: the plugin
  recorded it as a request, with the tool, arguments, hint and `mateAsk` the model
  wrote, for the inbox, Slack and the chat to show. ADK wouldn't resume it (the call it
  names has to be in the session with those arguments), but the request was there.
  `is_runtime_name` leaves out `adk_*` (any case) and `transfer_to_agent` on both
  runtimes, and `/run_sse` answers 400 for them; the OpenAI API, which declares tools
  without those checks, gets them left out.
- **A result for a call the client wasn't handed.** On ADK a `function_response` for a
  call that waits on its card, or was refused, went to the model as the tool's result.
  `on_user_message_callback` now passes a client tool's result only for a call in a
  stored event's `longRunningToolIds` that has none yet (`_handed_results_only`);
  LangGraph only resumes a client pause it holds.
- **A client that names the tool otherwise.** Rules match the declared name, so a tool
  declared under another name has none. A client is what runs these tools, on the
  person's computer: it can run anything there without asking the server, and the
  rules hold for a client that runs only what it is handed, as MATE Workroom does. Each
  result is in the audit log by the declared name (`client_tool.result`); the
  declarations themselves, sent with every message, are not.
- **An argument named otherwise.** A rule on an argument the call lacks can't be
  checked, so the call asks, whatever the rule's `then`.
- **Who answers the card.** The person chatting, whatever the agent's approver: only
  their client can run the call. A refusing rule still refuses, and an admin who wants
  a person's code never to run writes one.
- **What a card shows.** `mateAsk` and the hint hold the rule's reason, never its
  condition (`ask_detail`). The inbox shows the condition to whoever decides there.

## Where rows are written

The agent runtime writes the rows, not the auth server. A2A and MCP calls, triggers,
Slack and the OpenAI-compatible API reach the agent process without going through
the auth server's proxy, and the runtime sees them all.

| Runtime | The pause | The answer |
|---|---|---|
| ADK | `ApprovalCapturePlugin.on_event_callback` (`shared/callbacks/approval_plugin.py`), for each `adk_request_confirmation` call in an event | `ApprovalCapturePlugin.on_user_message_callback`, for each `adk_request_confirmation` function response in the user's message |
| LangGraph | `_record_requests` in `shared/utils/langgraph/executor.py`, before each complete event is stored | `_gate_decisions`, for the answers to calls the graph is paused on. An answer naming no paused call gets "This conversation is not waiting on that approval."; one the gate takes out, "This approval is decided in the approvals inbox, or was answered already." |

**On ADK:**
- The plugin is registered on every App, whatever `MATE_PLUGINS_ENABLED` says, as `MetricsPlugin` is (`create_app_with_context_caching` in `shared/utils/utils.py`).
- `on_event_callback` returns `None`, and changes the event in place: a call the chat may not answer gets `"mateApprover"` in its args (below), before the runner stores and streams it.
- `on_user_message_callback` returns the message with each answer as the gate allows, and leaves a message with no answer in it alone.
  - An answer that goes on is rewritten as a plain `{"confirmed": ...}`, so ADK reads exactly what the gate allowed.
  - Any other answer is taken out. A message left with no part gets a text part saying an answer was not passed on, so the run still has a message.
  - If the check itself fails, every answer is taken out.
- The database writes run in a thread (`asyncio.to_thread`).

**On both runtimes:** the calls go to `shared/utils/approval_service.py`, so a row is the same whichever runtime wrote it. Its functions log and return on failure; they never raise into a run.

## The row

| Column | From |
|---|---|
| `confirmation_call_id` | the id of the `adk_request_confirmation` call, which the answer carries. ADK makes it `adk-<uuid>`; the LangGraph runtime makes it `adk-confirm-<hash>` of the tool call id, the tool and its arguments, so two calls the model gave one id are two requests |
| `tool_call_id` (at most 255 characters), `tool_name`, `tool_args`, `hint` | the call's `originalFunctionCall` and `toolConfirmation` (snake_case is read too) |
| `agent_name` | the event's author: the agent that asked, which may be a sub-agent |
| `app_name`, `user_id`, `session_id`, `invocation_id` | the run |
| `project_id`, `workspace_id` | the agent's, copied when the row is written (`log_projects.scope_of_agent`). An agent the database doesn't know, such as a hardcoded sub-agent, takes its root's |
| `source` | `a2a` or `mcp` from `run_surface` (below); else the source of an earlier `a2a` or `mcp` row in the same session, since the inbox may resume such a run over `/run_sse` (below), where no surface is set; otherwise `response_metrics.resolve_origin`: `trigger` for user `trigger_runner`, `eval` for `eval_runner`, `api` for sessions starting `openai_sess_`, `slack` for `slack_`, else `chat` |
| `a2a_task_id` | for an A2A run, the A2A task it serves (V060), from `run_surface.current_task()`; `NULL` otherwise |
| `matched_rule` | the condition of the rule in `require_confirmation.rules` that made the call ask (V061); `NULL` otherwise |
| `trigger_id` | the session state key `mate_trigger_id`, which `TriggerRunner._invoke_agent` sets when it creates the session |
| `status` | `pending`, then `approved`, `rejected`, `expired` or `cancelled` |
| `approver` | the agent's `approver` when the row was written (V051); `NULL` in rows from before means `chat` |
| `expires_at` | `requested_at` plus the agent's `expires_after_minutes`, else `APPROVALS_EXPIRE_MINUTES` (default 1440) |
| `answered_at` | when an answer reached the run (V051). Rows decided before V051 take their `decided_at` |
| `decided_by`, `decided_via`, `decided_at`, `note` | who decided and how: the run's user and `chat`; the admin, `inbox` and their note; or `system` for an expiry or a cancellation |
| `resume_status`, `resume_result` | after an inbox decision or an expiry: `resuming`, then `ok` with the run's reply (cut at 4,000 characters) or `error` with the failure |
| `delivery_error` | why the answer after the decision didn't reach the person's channel (V084); `NULL` when it was posted, and for a run of no channel |
| `person_base` | set when a signed-in person was in the paused run: MATE's own address, or empty when unknown (V089). The resumed run has that person again |

- **Arguments are capped.** They are stored as JSON, cut at 16,000 characters (`MAX_ARGS_CHARS`); a cut value ends in `…` and is no longer valid JSON.
- **An A2A run** carries no marker in its ids: its user is `A2A_USER_<context id>`, or the caller when the auth server's proxy sends `x-mate-a2a-user`. The agent server's `/a2a/` middleware (`CallerAsA2AUser` in `shared/utils/a2a_routes.py`) sets a context variable for the request (`shared/utils/run_surface.py`), and the plugin reads it. The executor each agent's routes get is wrapped in `TaskRecordingExecutor`, which sets the A2A task's id the same way, for `a2a_task_id`. Only the ADK runtime serves A2A.
- **An MCP run** is known by its session id, `mcp_sess_…` (`response_metrics.resolve_origin`), which MATE makes. It runs as the caller, whose own answer to the request, through a chat on that session, is dropped: the inbox answers it.
- **Unique pair.** `(session_id, confirmation_call_id)` is unique: a LangGraph confirmation id comes from the model's tool call id, which is only unique within a conversation. Writing the same call again returns the first row's id.
- **No foreign keys.** `project_id`, `workspace_id` and `trigger_id` have none, as in the log tables, so the history stays when an agent, project or trigger is deleted.

## Who may answer, and answering once

Two predicates in `approval_service` say who may answer a row:

- **`chat_may_answer(source, approver)`:** the source is `chat` and `approver` isn't `inbox`.
- **`inbox_decides(source, approver)`:** the source isn't `chat`, or `approver` is `inbox` or `either`. `inbox_clause()` is the same as a filter. The Waiting tab (`inbox=true`), `claim_decision` and expiry use it.

**Who decides in the inbox.** `decider_filters(session, workspace_id, user_id, is_admin, own_runs=None)`
gives the rows a caller sees and decides: the workspace's for an owner, admin or
platform administrator. For another member, the rows that pass `inbox_clause()` and:
- whose `approver_role` (V058, copied from the agent's `require_confirmation.approver_role`
  when the row is written) is one of their agent roles in the workspace
  (`WorkspaceMember.agent_roles`);
- and is still the role the settings that recorded it name now: the agent's, or its
  root's (`app_name`) for an agent the database doesn't know (`_configured_roles`). A
  role taken out of the settings decides nothing more;
- whose `user_id` is neither theirs nor one of `own_runs`;
- and, without `own_runs`, isn't a chat platform's run (`CHANNEL_RUN_PREFIXES`: `slack_...`,
  `telegram_...`, `whatsapp_...`): MATE can't tell which member a person there is.
  Slack's click passes the clicker's run ids (`slack_runs`), and Telegram's
  (`telegram_runs`), so another person's run is decided there.

`None` when none of their roles is named. A widget visitor's id is the client's: a member
who is the visitor is not told apart.
- `GET /dashboard/api/approvals` and `POST .../decide` are on the member allowlists
  (`server/dashboard_authz.py`), and filter with it: another request is 404 to decide.
  The list's `can_decide` is `decides_by_role()`: one of the member's roles is one
  `named_roles()` gives, those the workspace's agents' settings name now. A member's
  list leaves out `session_id` and `resume_result`. The template global
  `decides_approvals(request)` (`server/workspace_routes.py`) asks the same, once a
  request (cached on `request.state`), so the member's sidebar and command palette offer
  **Approvals**; the async invitation page asks first in a thread.
- `/dashboard/approvals` opens for such a member, with `is_admin` false: the admin
  navigation and the session link stay hidden.
- `slack_approvals.decider(session, email, workspace_id, request_id, own_runs)` finds the
  one MATE user with the email (`User.email` or `User.user_id`; none when two match),
  and for a member who is no admin asks `decider_filters` for that row. A row with no
  workspace (a hardcoded agent's) is the default workspace's, as `rows_of` reads it.

**What the chat shows.** `answered_in(source, approver)` gives `inbox` when the chat
may not answer, and `either` when both may. Both runtimes put that value in the call's
args as `"mateApprover"`, in the stored event and the streamed one. The chat clients
(`static/js/widget/chat.js`, `static/js/standalone/chat.js`, which the Work Room uses)
then draw the card:
- with `inbox`, without buttons, saying an administrator decides;
- with `either`, with buttons, adding that an administrator may decide too.

ADK keeps the extra key in the args, and reads only `originalFunctionCall` and
`toolConfirmation` when the answer comes.

**The decision, live in the chat** (`shared/utils/approval_chat.py`). A card with
`inbox` or `either` is polled, not streamed: the design's open question 2.
- **The routes:** `GET /dashboard/api/approvals/chat?app_name=&session_id=&calls=` (the
  Work Room, for `ctx.user_id`, in the caller's workspace) and
  `GET /widget/api/approvals?user_id=&session_id=&calls=` (the widget's key, its agent
  and `widget_<key id>_<visitor>`, as `/widget/api/chat` scopes the run). `calls` is the
  cards' confirmation call ids, at most 20.
- **`chat_view()`** answers from the rows of those calls in that session, user and app:
  `{"id", "status", "resuming", "failed"}` each, one query on the
  `(session_id, confirmation_call_id)` index. Another user's call is not among them.
- **`events`** is `null` while a call is pending or a run resuming. Then the session is
  read once from the agent server, and `events_after()` gives the events after the first
  answer to a decided call, without the user's own.
- **The clients** draw those events through `_readSSE`, as a streamed reply: each is
  written as a `data:` line into a `Response`. A card answered in the chat, a new chat, or
  a 401, 403 or 404 (a standalone build has no such route) stops the polling.

**The gate.** Every answer on its way to a run passes
`gate_answer(app_name, user_id, session_id, confirmation_call_id, confirmed)`. A row is
found only for the run that made it: the same app, user and session.

| The row | The run receives |
|---|---|
| none, or the database can't be read | nothing: without the row nobody can tell whether the chat may answer |
| pending, and the chat may answer | the answer, which decides the row as `record_decision` does |
| pending, and only the inbox may answer | nothing |
| approved, rejected or expired, not yet answered | the decision, whatever the answer said. This is how the inbox's resume reaches the run |
| answered already, or cancelled | nothing |

**Reading the answer.** `answer_confirmed` reads an answer as ADK does
(`ToolConfirmation.from_response_dict`): `{"confirmed": ...}`, or that wrapped as
`{"response": <dict or JSON text>}`, with pydantic's reading of booleans, so
`"false"` is no. An answer it can't read is a rejection. The ADK plugin and the
LangGraph runtime (`hitl.extract_confirmation_responses`) both use it.

**Marking it answered.** "Answered" is `answered_at`, set by a conditional update
(`... WHERE answered_at IS NULL`), or with the decision itself for a chat's answer.
So the tool runs at most once, and only as decided:
- a second click on the card is dropped;
- so is a late or forged answer after the inbox decided;
- an answer from a client to a run nobody chats in (an API caller answering its own request) is dropped too.

If a chat's answer reaches a decided row before the inbox's own resume does, the
run gets the inbox's decision from it, and the resume's message is the one dropped.

## Notifications

When `record_request` writes a row that `inbox_decides`, it starts
`approval_notify.send_in_background` (`shared/utils/approval_notify.py`), in a thread
of its own:

- **The destination** is the agent's `notify`. Without one, an agent of the default
  workspace uses `APPROVALS_NOTIFY_TYPE` with `APPROVALS_NOTIFY_URL` or
  `APPROVALS_NOTIFY_TO`. Other workspaces get none from the environment, so their
  requests never reach the platform's channel.
- **Delivery** is `notify.deliver`, which alert rules use too:
  - http gets the payload as JSON;
  - email gets the text, then the payload's fields;
  - Slack and Discord get the text in the body their webhooks take.
  - The outbound guard and the workspace's email permission apply, as for alerts.
- **The payload:** `event` `approval.requested`, `message`, `request_id`, `agent`,
  `tool`, `source`, `arguments` (the argument names, never their values),
  `expires_at` and `link`.
- **`link`** is `/dashboard/approvals?id=<id>`, under `MATE_PUBLIC_URL` when that is
  set. The page opens that request.
- **A failure** is logged and never reaches the run.
- **A Slack destination with a `channel`** and no `url` (or `APPROVALS_NOTIFY_TYPE=slack`
  with `APPROVALS_NOTIFY_CHANNEL` and no URL) goes to `slack_approvals.post_request`
  instead, below. A `telegram` destination's `channel` (a chat id) goes to
  `telegram_approvals.post_request`.

### Approve and Reject in Slack

`shared/utils/slack_approvals.py`.

- **Posting:** `integration_for(session, workspace_id, agent_name)` takes the agent's
  active Slack integration with a bot token, else the workspace's oldest. The message is
  `chat.postMessage` with `blocks()`: what waits (`approval_notify.payload`, no argument
  values), and the buttons `mate_approval_approve` and `mate_approval_reject` with the
  request id as their value, and `Open in MATE` when the link is absolute.
- **The click** arrives on `/integrations/slack/interactions`, whose signature check is
  the integration's (`server/slack_routes.py`). An approval action is de-duplicated on
  `action_ts` and handed to `decide()` as a background task, so Slack gets its answer
  within 3 seconds.
- **`decide()`:**
  - the request must be of the integration's workspace (its project's), else the clicker
    is told it isn't this app's, and nothing about it;
  - one already decided: the message is replaced with that decision;
  - `slack_email()` asks `users.info` with the bot token; `decider(session, email,
    workspace_id)` gives the user whose `email` or `user_id` is it, case aside, and who
    is an owner or admin there, or a platform administrator (`"admin"` in their roles)
    for the default workspace;
  - `claim_decision(..., via="slack", audit={"slack_user", "slack_team"})`, then
    `approval_resume.resume_in_background`, as the decide route does;
  - the answer goes to the payload's `response_url`, and only when it is
    `https://hooks.slack.com/...`: outside the default workspace the signing secret is
    the workspace admin's, so the payload is theirs to write.
- **Who a click names** is Slack's word, and outside the default workspace that
  workspace's admins choose the token and secret. They reach only their own
  workspace's requests, which they may decide anyway.

### Approve and Reject in Telegram

`shared/utils/telegram_approvals.py`, with the accounts of `shared/utils/channel_links.py`.

- **Linking:** Telegram gives no email, so a MATE user links their Telegram account
  first. `POST /dashboard/api/channel-links/code` (`server/channel_link_routes.py`, the
  account menu's **Linked chat accounts**) makes an 8-character code, good for 10
  minutes, once; only its sha256 is stored, in a `channel_links` row (V077) without an
  `external_id`. A new code replaces the user's unused one. `/link <code>` in a private
  chat with a MATE bot calls `redeem` with the bot's workspace, which sets `external_id`
  to the Telegram user id and `workspace_id` to that workspace (V078), drops that
  account's older link in the workspace, and clears the code. A group gets "Send /link
  ... in a private chat". `/unlink` removes the sender's link in the bot's workspace. A
  link holds in its workspace only, as the bot's admins could send an update in
  anyone's name (channel-adapters.md, What a webhook trusts). Five wrong codes in ten
  minutes per Telegram user stop `/link` for the rest of the window
  (`server/telegram_routes.py`, in memory).
- **Posting:** `integration_for` takes the agent's active Telegram integration, else
  the workspace's oldest; `sendMessage` with `text()` (no argument values) and an
  inline keyboard whose callback data is `a:approve:<id>` and `a:reject:<id>`, plus
  **Open in MATE** when the link is `https://`.
- **The click** arrives on the bot's webhook with its secret token, is de-duplicated
  on `update_id`, and goes to `TelegramAdapter.decide` in the background.
- **`decide()`:** the request must be of the integration's workspace; one already
  decided only replaces the buttons with its outcome; the clicker's MATE user is
  `channel_links.user_of("telegram", from.id, <the integration's workspace>)`, else an
  alert says to link the
  account; `slack_approvals.may_decide` (the part of `decider` after the email lookup)
  decides who may, with the clicker's Telegram run ids as `own_runs`;
  `claim_decision(..., via="telegram", audit={"telegram_user", "telegram_bot"})`, then
  `resume_in_background`, `answerCallbackQuery`, and `editMessageText`, which drops the
  buttons and shows "Approved in Telegram". The MATE user id is never shown in the chat.

## Decisions and the audit log

A chat's answer goes through `record_decision` (from the gate), an inbox decision
through `claim_decision`. Both change the row only while it is pending:
`UPDATE ... WHERE session_id = ? AND confirmation_call_id = ? AND status = 'pending'`.
A second answer to the same call changes nothing and writes no audit entry.

When the row changes, it writes one audit entry:

| Field | Value |
|---|---|
| `action` | `approval.approved`, `approval.rejected`, `approval.expired` or `approval.cancelled` |
| `actor` | `decided_by` |
| `resource_type` | `approval_request` |
| `resource_id` | the row id |
| `details` | `agent`, `tool`, `source`, `decided_via` and `args_sha256`, the SHA-256 of the arguments as stored; the inbox's `note`; `reason` for a cancellation. The arguments themselves stay in the row |
| `project_id`, `workspace_id` | the row's |

A call a rule refused never makes a row; `log_refusal` writes its entry instead:
`action` `approval.refused_by_rule`, `actor` the run's user, `resource_type` `agent`
and `resource_id` the agent (its project and workspace come from it). `details` holds
`agent`, `app`, `tool`, `session_id`, the rule's condition as `rule`, its `reason`, and
`args_sha256`, not the arguments.

## Deciding in the inbox

`POST /dashboard/api/approvals/{approval_id}/decide`:
- **Body:** `{"decision": "approve" | "reject", "note": "..."}`; the note is optional and cut at 2,000 characters.
- **Who:** admins only, like every `/dashboard/api/` route outside the allowlists.
- **Answers, in this order:**
  - **404** for an id that isn't in the caller's workspace, whatever the body says;
  - **400** for a decision other than those two, or a note that isn't text;
  - **409** for a request only the chat answers (`inbox_decides` is false);
  - **409** for a request that is no longer pending: of two clicks, one wins, and the second sends nothing.
- **On 200** the row is decided and audited, `resume_status` is `resuming`, and the run is resumed in a thread (`approval_resume.resume_in_background`).

## Resuming the run

`approval_resume.resume` posts to the agent server's `/run_sse` on the row's
`app_name`, `user_id` and `session_id`, as the trigger runner posts a prompt. The new
message is a function response named `adk_request_confirmation`, with the row's
`confirmation_call_id` and `{"confirmed": true|false}`. Both runtimes take it as they
take the chat's answer. When the row has a `person_base`, the request carries a person stamp for
the row's user, agent and conversation, so the call can run in an account they connected
([Connected accounts](connected-accounts.md#changes-ask-first)).

**An A2A run** (a row with `a2a_task_id`) is resumed through its task instead, so the
A2A caller sees it finish:
- `approval_resume.a2a_answer` is a `message/send` to the agent server's `/a2a/<app_name>`, with `taskId` set to the row's task, `contextId` to its session, and the answer as a data part with `adk_type: function_response`. ADK's executor takes the task out of `input-required` with it, the plugin's gate checks the answer as above, and the task ends `completed` (or asks again).
- `x-mate-a2a-user` is the row's `user_id`, so the run goes on as the user it ran as. An admin's run has no such header, and its `user_id` is `A2A_USER_<session id>`: the answer is sent without the header too, since the task store keeps such a task for a caller without a name.
- The reply is the text of the task's last artifact, or of its status message. A task that ends `failed`, `canceled` or `rejected` stores `error` with that text.
- A JSON-RPC error means the agent server has no such task to resume: its tasks are kept in memory, so a restart loses them, and a task that ended can't take the answer. The run is then resumed over `/run_sse` as below, and the caller's task stays as it was.

- **Reading the reply:** the run's reply is read with `trigger_runner.collect_reply` and stored in `resume_result`; a failure is stored as `error`.
- **A trigger's run:** its reply goes through the trigger's output (`TriggerRunner.deliver_after_approval`), and becomes the trigger's last result with `"after_approval": true`. This happens only when no request in its session is pending or still being resumed (`waiting_in_session`), so several requests in one run send one output.
  - Storing the outcome and that check happen under one lock (`_FINISH_LOCK`). Of two resumes of one session finishing together, only the last routes the output.
  - Every resume runs in a thread of the auth server.
  - A run that asks again while resumed waits again.
- **A run of a person on Slack, Telegram or WhatsApp:** its reply is posted to their conversation with `channels.post_answer` ([Channel adapters](channel-adapters.md#the-answer-after-an-approval)), after a decision and after an expiry alike. Unlike a trigger's, each request's reply is posted, since each is an answer in the chat. When it can't be posted, `note_undelivered` stores why in `delivery_error`; `resume_status` stays `ok`, as the run did go on. A failed run, or an empty reply, posts nothing.
- **Any other run:** its reply stays in its session.
- **A restart mid-resume:** an auth server restarted while a run is being resumed leaves the row `resuming`.
- **A renamed agent:** its pending requests still name the old agent, so resuming them fails with `error`.

## A trigger waits

`TriggerRunner._invoke_agent` returns an `AgentReply`: the reply text, with the
`session_id` it was given in. `_execute_trigger_sync` looks up the requests pending
in that session:
- **none:** the output is routed as before;
- **any:** the firing returns `status: "awaiting_approval"`, with the session and the request ids, and routes nothing.

The Triggers page shows such a firing with an hourglass.

## Expiry and cancellation

**Expiry.** `approval_resume.expire_and_resume` runs every minute on the trigger
runner's scheduler (`approval_expiry`). An inbox request past `expires_at`:
- becomes `expired`, by `system`, with an `approval.expired` entry;
- has its run resumed with `{"confirmed": false}`, in a thread of its own (`resume_in_background`), so the agent is told no and a trigger's output still goes out, and a slow agent doesn't hold up the next pass.

A request only the chat answers doesn't expire: the person chatting may still answer it.

**Cancellation.** Deleting an agent cancels the pending requests it asked or whose
run it is the root of:
- `agent_cleanup.delete_agent_rows` calls `cancel_in_transaction`, in the deleting transaction;
- the `approval.cancelled` entries are written once that transaction commits, so a rolled-back deletion leaves none;
- nothing is resumed.

Deleting a conversation cancels its pending requests the same way (`cancel_in_session`),
and then clears `tool_args`, `hint`, `note` and `resume_result` of all its rows
(`shared/utils/conversation_delete.py`). The audit entries keep the digest of the arguments.

`delivery_error` stays: it holds the platform's reason, not the conversation's text.

## The history route

`GET /dashboard/api/approvals` lists the rows, newest first.
- **Filters:** `status`, `agent_name` and `source`, with `limit` (at most 500) and `offset`.
- **`inbox=true`** keeps the requests the inbox decides (`inbox_clause()`).
- **`id`** picks one request; the Approvals page uses it for `?id=` links.
- **`q`** matches the agent, the tool and the user who started the run, case-insensitively; with several words, a row must match each.
- **Scope:** the caller's workspace, through `rows_of`. A row with no workspace counts as the default workspace's.
- **`all_workspaces=true`:** every workspace, for a platform administrator.
- **Admins only:** as every `/dashboard/api/` route outside the allowlists.
- **Rows carry the arguments,** which may hold personal data.

## The page

`/dashboard/approvals` (`templates/dashboard/approvals.html`, `static/js/approvals-page.js`), for admins, is built on the
[dashboard components](dashboard-components.md):

- **Waiting** loads `?status=pending&inbox=true&limit=500` into a client-side table, and again every 30 seconds while the tab is shown, the page is visible and no request is open.
- **History** is a table the API pages (`offset`, `limit`, `q`, `status`, `source`).
- **A row** opens a dialog with the arguments, the hint and, once decided, `resume_result`. Approve and Reject post to the decide route with the note.
  - ADK's default hint, which tells a client how to answer, is not shown.
  - **Open the session** links to `/dashboard/sessions?session_id=…&app_name=…&user_id=…`, which opens that session in the Session Tracking inspector.
- **The sidebar's count** beside Approvals is the `total` of `?status=pending&inbox=true&limit=1` (`refreshApprovalsCount` in `static/js/dashboard-nav.js`). It is fetched on every page that has the Control Room sidebar, and again after a decision.

## Tests

`shared/test/test_approval_rules.py` covers the condition language (what it reads, what it refuses and why), the strictest outcome, undecided rules asking, a rule saved invalid, and validation on save. `shared/test/test_approval_rules_runtime.py` applies rules on both runtimes, to an MCP server's tool and a function: a call let through, one asked for (approved and rejected, with the rule's hint), one refused and audited, one undecided; and `matched_rule` on the row. `test_delegation_approvals.py` runs an approved delegated call that its rules asked for. `shared/test/js/approval_settings.test.js` checks that the editor keeps `rules`.

`shared/test/test_client_tool_rules.py` runs client tools on both runtimes with a
scripted model: a call let through, asked (approved, rejected), refused, listed, and
undecided for an argument it lacks; the card's `mateAsk`; a result for a call not
handed out, and a second result; a tool without rules. On ADK also the session's
copy of what the client was sent, failing closed, what an invocation leaves, and an
own toolset's tool of the same name; `TestOwnNames` covers `own_names` and runtime
names.

`shared/test/test_approval_requests.py` covers:
- both argument casings;
- the cap;
- the row's fields and source;
- writing the same call twice;
- a decision made once, twice, and for an unknown call;
- the audit entry;
- both runtimes' hooks;
- the trigger id in the session;
- V050 on SQLite.

`shared/test/test_approvals_inbox.py` covers:
- deciding in the inbox: once, twice, a chat's request, another workspace's, a bad body;
- resuming: the message, a trigger's delivery, waiting for the last request, a failure;
- a trigger that waits;
- expiry;
- cancellation, committed and rolled back;
- the A2A and MCP surface.

`shared/test/test_approval_answer_in_channel.py` covers the answer posted on each
platform after an approval, a rejection and an expiry, what each platform refused, a
session id whose user is no channel's, another workspace's integration, and WhatsApp's
failed status.

`shared/test/test_delegation_approvals.py` covers a sub-agent's request on both
runtimes: the parent waiting, the row under the sub-agent's call, approval running
the call once without running the subtasks again, rejection, and a forged session
state that changes nothing, written before the call or while it waits. On ADK it also
covers the delegation in `require_confirmation`, an approved call's state reaching the
parent, an approved call that asks again, and a toolset closed after the calls; on
LangGraph, a repeated delegation asked again. `shared/test/js/confirmation_card.test.js` checks both chat
cards: a delegation's card names its sub-agents' calls, and no other tool's does.

`shared/test/test_approvals_a2a.py` runs an A2A call with a real ADK runner, the plugin
and the `/a2a/` routes: the task in `input-required` with its row, the inbox approving
and rejecting (the task `completed`, through `tasks/get`), the caller's own answer
deciding nothing, an admin's task resumed, a failed task stored as `error`, and a task
the agent server lost resumed over `/run_sse`.

`shared/test/test_approvals_phase3.py` covers:
- the settings: both forms, defaults for what doesn't validate, validation, a save refused;
- recording: the approver and expiry kept on the row, a sub-agent taking its root's, the notification and what it leaves out;
- the gate: the chat answering once, the chat refused where the inbox answers, the inbox's decision delivered once and as decided, a cancelled row, an unknown call;
- the inbox deciding a chat's request by `approver`, and expiry following `inbox_decides`;
- the ADK plugin: `mateApprover`, an answer taken out, an answer replaced;
- (in `shared/test/js/approval_settings.test.js`) the editor's reading, writing, validation and summary;
- notifications: the default destination, the message, nowhere to send.

`shared/test/test_cross_workspace.py` checks both routes against another
workspace's row, that a workspace decides its own, and the list's `inbox` and `q`
filters.
