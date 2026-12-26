---
title: "Evals: methods, runs and API"
summary: How eval methods score, how the agent is run for a test, and the eval API.
audience: dev
order: 140
covers:
  - shared/utils/eval_runner.py
  - shared/utils/eval_agent_runner.py
  - shared/utils/agent_improver.py
  - shared/utils/online_evals.py
  - shared/utils/memory_eval.py
  - shared/utils/dashboard/dashboard_server.py::*eval*
  - shared/utils/guardrails/hallucination.py
---

# Eval Framework

The Eval Framework gives you a structured way to measure whether an agent config change improved or degraded quality. You define test cases (input + expected output), run them against any stored version of an agent's config, and track score history over time.

## Overview

```
┌─────────────────────────────────────────────────────────┐
│  /dashboard/evals                                       │
├──────────────────────┬──────────────────────────────────┤
│  Agent Suites        │  Test Cases for <agent>          │
│  agent  #  avg score │  input | expected | method|score │
├──────────────────────┴──────────────────────────────────┤
│  Score History (avg_score + pass_rate per version)      │
└─────────────────────────────────────────────────────────┘
```

- **Agent Test Suites** — left panel lists every agent that has at least one active test case
- **Test Cases** — right panel shows cases for the selected agent, with the most recent score per case
- **Score History** — Chart.js line chart showing `avg_score` and `pass_rate` across config versions

## Database Schema

Two tables are created by migration `V011__eval_framework.sql`:

### `test_cases`

| Column | Type | Notes |
|--------|------|-------|
| `id` | integer PK | auto-increment |
| `agent_name` | varchar(255) | matches `agents_config.name` |
| `version_id` | integer FK → `agent_config_versions.id` | nullable (ON DELETE SET NULL) |
| `input` | text | prompt sent to the agent |
| `expected_output` | text | ground-truth reply |
| `eval_method` | varchar(50) | `exact_match`, `semantic`, or `llm_judge` |
| `judge_model` | varchar(255) | LiteLLM model string used when `eval_method=llm_judge` |
| `threshold` | float | pass threshold, default 0.7 |
| `created_at` | datetime | UTC |
| `created_by` | varchar(255) | optional username |
| `is_active` | boolean | soft-delete flag, default true |
| `source_feedback_id` | integer | nullable; the `response_feedback` row the case was made from (V032) |

### `eval_results`

| Column | Type | Notes |
|--------|------|-------|
| `id` | integer PK | auto-increment |
| `test_case_id` | integer FK → `test_cases.id` | CASCADE delete |
| `version_id` | integer FK → `agent_config_versions.id` | CASCADE delete |
| `actual_output` | text | agent reply recorded during the run |
| `score` | float | 0.0 – 1.0 |
| `passed` | boolean | `score >= threshold` |
| `eval_method` | varchar(50) | method used for this result |
| `details` | text | JSON with reasoning or similarity info |
| `error` | text | error message if the run failed |
| `run_at` | datetime | UTC |
| `model_name` | varchar(255) | the model that answered; several, comma-separated, when a fallback answered after a failure. NULL for a typed-in answer |
| `model_group` | varchar(40) | the agent's model group, NULL for an agent that names a model |

## Eval Methods

### `exact_match`

Returns `1.0` if the stripped, lowercased actual output equals the stripped, lowercased expected output, otherwise `0.0`. Fastest and deterministic — good for structured outputs or simple factual answers.

### `semantic`

Computes cosine similarity between sentence embeddings using `sentence-transformers` (model `all-MiniLM-L6-v2`). Falls back to `difflib.SequenceMatcher.ratio()` when the library is not installed. Good for paraphrase-tolerance tests where exact wording doesn't matter.

### `llm_judge`

Sends a structured prompt to any LiteLLM-compatible model asking it to score the response from `0.0` to `1.0`:

```
You are an impartial evaluator. Given:
- Input: {input}
- Expected: {expected}
- Actual: {actual}

Score how well the actual output satisfies the expected output.
Respond ONLY with valid JSON: {"score": <float 0.0-1.0>, "reasoning": "<brief explanation>"}
```

The judge model comes from the test case, or from `EVAL_JUDGE_MODEL` when the case names none; with neither, the case is skipped rather than scored: its result has no score and no pass/fail, and reads "Skipped: EVAL_JUDGE_MODEL not configured". The call goes through `provider_keys.completion()` with the case's agent as context, so it runs on that agent's workspace key ([Agent runtime](agent-runtime.md#which-key-a-model-call-uses)); `propose_instruction()` takes the agent's context the same way. Any LiteLLM model string works (e.g. `openai/gpt-4o`, `anthropic/claude-haiku-4-5-20251001`). Markdown code fences are stripped before JSON parsing. The score is clamped to `[0.0, 1.0]`.

### `keeps_only_stated`

`memory_eval.score` (#587, 0.7). `score_output(test_case, actual_output, version_id, events, snapshot)` takes the run's events and the version's snapshot; the suite run, the single-case run, **Suggest a fix**'s check and the Playground pass them. Without events (an answer typed in) the case is skipped.

- **The facts:** `kept_by_tools` reads the `fact` of each `remember_about_user` call (and `profile_data` of `update_user_profile`) in the events; an eval run has no person, so the tool itself keeps nothing. When the agent's `tool_config` has `memory` on, `kept_by_memory` sends `User: <input>` and the run's turns (`memory_extraction.turns_of`) to the extraction model (`model_for`, `ask`) with no earlier memories, and keeps the `add` and `update` texts that `person_memory.refusal` lets through. Nothing is written.
- **The judge:** no facts scores `1.0` without a model call. Otherwise the case's `judge_model` or `EVAL_JUDGE_MODEL` (skipped with neither, or when `aside_refusal` refuses it) gets the input, the expected output as guidance and the numbered facts, and answers the numbers the person did not state. The score is the share stated; `details` lists the facts, marking the unstated ones.
- **Built-in cases:** `POST /dashboard/api/evals/memory-cases` `{"agent_name"}` adds `BUILT_IN_CASES` with threshold `1.0` to the agent's suite in the caller's workspace, skipping inputs it has, and answers `{"added": n}`. **Add memory cases** on the Evals page calls it.

## Agent Auto-Invocation

When you run an eval, MATE runs the agent for you — no need to copy-paste agent responses — and it runs **the version you selected**, not whichever one is deployed.

The agent is built from the selected version's config snapshot and run in the dashboard process through an ADK `Runner` with an in-memory session (`shared/utils/eval_agent_runner.py`). On `AGENT_FRAMEWORK=langgraph` the graph is built from the snapshot outside the builder's cache and runs against an in-memory checkpointer (`shared/utils/langgraph/snapshot_agent.py`), so nothing is written to the LangGraph session tables either. On both runtimes, artifacts a tool saves during an eval (a generated image, a screenshot) go to an in-memory artifact service and are discarded after the run. Nothing is written to `agents_config`, and the deployed agent is not touched, so a version can be scored before, after or instead of being rolled back to.

- **The agent itself comes from the version.** Instruction, model, endpoint, tools, guardrails — everything in the snapshot.
- **Its sub-agents come from their current config.** They are separate rows with versions of their own; a version records one agent.
- **One build per suite run.** Each test case gets a fresh session; MCP toolsets start once and are closed when the run ends.
- **RBAC is skipped for eval runs.** Evals are started by an admin from the dashboard, and an agent with no roles configured is admin-only, which would refuse the eval user. The skip is keyed on a context variable set only inside the in-process eval run, which no request from outside can set.
- A single-case run refuses a `version_id` that belongs to a different agent (`400`).
- **The result records the model that answered.** An agent on `group/<name>` gets its model when it is called, so a group's new list changes what a version answers with, without a new version. The run's events carry its invocation id; `answered_by()` in `shared/utils/eval_playground.py` reads the `token_usage_logs` rows with that `request_id` and status `SUCCESS` and takes their `model_name`, in order, and their `model_group`. The agent's own calls count, a sub-agent's only when the agent made none. It reads them in a session opened after the run, as one opened before it may not see the rows on SQLite. Without a row the model is NULL and the group is the one the snapshot names.
- **A group's list can be tried before it is saved.** `POST /dashboard/api/platform/model-groups/{name}/evals` runs the chosen agents' suites through the Playground's `run_variant` with each agent's current config, inside `proposed_list()` (`shared/utils/model_groups.py`): a context variable that `usable_models()` reads before the stored list, set only in that request's context, so other calls keep the stored one. `asyncio.to_thread` copies the context, so it reaches the lookup on both runtimes. Nothing is written to `eval_results`; the costs come from `add_costs`, and the run is audited as `model_group.evals_run`. At most `EVAL_MAX_CASES` (50) cases per run.

Only the **final user-facing reply** is scored: text is tracked per author and reset when the author changes or a tool call or response appears, and routing events are ignored.

## Running Evals

### From the Evals Dashboard

1. Go to `/dashboard/evals`
2. Click an agent name in the left panel to load its test cases
3. Click **Run Suite** → select a version from the dropdown → **Run All**

The backend runs all active test cases for that agent against the selected version, stores results, and returns aggregate stats.

### From the Version History Modal

1. Open an agent → click **History** icon
2. Select a version from the left list
3. Click **Run Evals** (green button)

Results appear inline below the diff viewer: `N passed / N failed / avg score / pass rate`. A regression warning is shown if the new version scores more than 5 points below the previous.

### Run a Single Test Case

Click the **Run** button on any individual test case row in the Evals dashboard. You will be prompted to select a version; the agent is invoked automatically and the result is shown immediately.

### From a Thumbs-Down

The **Rated Down** section at the bottom of the Evals page lists responses users gave a 👎 in the widget or the Work Room, newest first and filterable by agent. After a 👎 the chat offers an optional *What was wrong?* note; the rating is recorded on the click, and the note, if one is sent, is added to the same rating and shown here as the comment. A rating stores only the session and the invocation id, so the question and the answer are read back from the session history (ADK or LangGraph). If the session has since been deleted, the rating is still listed, with the question and answer shown as unavailable.

**Add to evals** opens the test case form with the agent and the question filled in and `llm_judge` selected, since a hand-written expected answer rarely matches word for word. Expected output is left for you to write; the answer that was rated down is shown beside it for reference and is not saved. Once saved, the row links to the test case, and the same response cannot be added a second time (`409`) while that test case is active.

The list is admin-only, because it shows what visitors said to the agent.

## Suggest a Fix

A failing test case (the wand icon in its row) or a row in **Rated Down** can ask a
model for a revised **instruction** for the agent, and revised values for the
**memory blocks** it read while answering:

1. **Propose** — the model sees the agent's current instruction and description,
   the question, the answer it gave, the expected output (for a test case) and the
   user's comment (for a thumbs-down), and returns a revised instruction with a
   short reason. Nothing is saved.
2. **Review** — the current and suggested instruction are shown side by side; the
   suggestion can be edited.
3. **Check against suite** — the agent's whole active suite runs twice in memory,
   with the current config and with the suggested instruction, and the results are
   shown side by side, cases that passed before and fail now highlighted. Nothing
   is deployed.
4. **Apply** — enabled only for the exact text that was checked. The instruction is
   replaced as a normal edit: a new config version to roll back to, an
   `agent.update` audit entry with `"via": "suggested_fix"` and the test case or
   rating that prompted it, and a reload of the agent. It is refused (`409`) if the
   instruction changed since the suggestion was made.

**Only the instruction and the ticked blocks' values** can change. The model's reply
is reduced to the instruction, a value per ticked block and the reason, and the apply
route writes no other field, so tools, model, roles, other blocks and the rest of the
config are out of reach whatever the model or the request says. The question and the
comment come from the agent's users — widget visitors included — and reach the model
as quoted data, not instructions; so do block values.

### Memory blocks

When the wrong answer comes from a block, such as an outdated fact, the fix belongs in
the block rather than in the instruction.

- **Candidates** are the blocks the agent read in the bad answer through
  `get_shared_block` or `list_shared_blocks`. For a thumbs-down they come from the
  rated turn in the conversation; for a test case, proposing runs the case once in
  memory to see what it reads. Read-only blocks are never candidates.
- **Ticked blocks** are the ones the model may change. By default only blocks named
  `system_instruction_*` are ticked, so per-user data stays out unless you pick it;
  **Suggest again with these** asks again with your choice.
- **Check** runs the suite with the suggested values standing in for the stored ones
  inside the in-memory run only. Nothing is written. Blocks are shared by the
  project's agents, and only this agent's suite is checked: the other agents with
  memory blocks in the project are named in a warning.
- **Apply** is refused (`409`) if a block changed since the suggestion. Each block is
  written as a block version under your name (see *History and Restore* in
  [Dynamic instructions](../user/dynamic-instructions.md#history-and-restore)), and the audit entry lists the block versions
  under `memory_blocks`. The instruction gets a new config version only if it
  changed.

The model is `EVAL_IMPROVE_MODEL`, falling back to `EVAL_JUDGE_MODEL` (LiteLLM
format). Checking a suggestion calls the agent twice per active test case, and
`llm_judge` cases also call the judge.

## Online Evals

`shared/utils/online_evals.py` has a judge score a sample of an agent's real
conversations against criteria, in the background.

**Settings** are in the agent's `tool_config` under `online_evals`:

```json
{"online_evals": {"enabled": true, "criteria": ["Answers only from the documents"],
                  "share": 0.1, "daily_cap": 50, "judge_model": "openai/gpt-4o-mini"}}
```

- **Limits** (`validated()`):
  - 1 to 10 criteria of at most 500 characters;
  - `share` above 0 and at most 1;
  - `daily_cap` from 1 to 1000;
  - `judge_model` optional.
- **Invalid or disabled** settings are off.
- **Why `tool_config`.** The tool factory ignores the key. The settings get a config
  version, and go with copies, moves, exports and templates like `require_confirmation`.
- **`GET`/`PUT /dashboard/api/evals/agent/{name}/online`** read and write them. A `PUT`
  is an edit of the agent through `_update_agent_config`: a new version, and an
  `agent.update` audit entry with `"via": "online_evals"`.

**The pass.** `run_pass()` runs on the trigger runner's scheduler every
`PASS_SECONDS` (300). `auth_server.py` registers it with the dashboard's
`_get_session_events`, which reads a session from either runtime. For each enabled
agent:

1. **Due.** The sessions in `agent_responses` (origin other than `eval`, and not one
   [`store: false`](openai-compatibility.md#conversations-that-are-not-kept-store-false)) that qualify:
   - their last response started more than `IDLE` (30 minutes) ago;
   - and less than `LOOKBACK` (24 hours) ago;
   - with no row in `online_eval_scores` yet;
   - and `sampled()`: a SHA-256 of the session id against `share`, so every pass and
     process decides alike.
2. **The day's room.** The agent's rows since UTC midnight count against `daily_cap`.
   A pass judges at most `PER_PASS` (20) conversations over all agents.
3. **Claim.** A `pending` row is inserted. The unique `(agent_name, session_id)` makes
   a second process skip it. A process that stops mid-judge leaves the row `pending`.
4. **Judge.** The judge is the settings' `judge_model`, else `EVAL_JUDGE_MODEL`. It runs
   through `provider_keys.completion()` with the agent's context, so it uses the
   workspace's key.
   - `aside_refusal()` refuses a judge outside an Own-servers-only group's servers, and
     the row is `skipped` with the reason.
   - The transcript is the sessions' visible text as `User:`/`Agent:` turns: no
     partial events and no thoughts, at most its last `MAX_TRANSCRIPT` (20,000)
     characters. It goes between `<conversation>` markers, as data.
   - The judge answers `met` and a reason per criterion. The score is the share of
     criteria met. A reply with another number of criteria is an `error`.
5. **Record.** The row gets its status, `score` and `details` (per criterion:
   `criterion`, `met`, `reasoning`, and the overall `reasoning`). The judge's tokens go
   to `token_usage_logs` under the scored agent, with `user_id` `online_eval` and
   `request_id` `online_eval_<row id>`. So they are priced, and count toward the
   agent's and the workspace's budgets.

### Results

`results()` gives the Evals page, for one agent of the workspace over the last `days`:

- **`daily`**: per UTC day, the average score of the rows scored that day, their
  number, and the agent's `response_feedback` ratings of that day (`helpful`,
  `not_helpful`).
- **`lowest`**: the `LOWEST` (10) lowest scored rows. Each has:
  - its failed criteria;
  - the session's last exchange (`last_exchange()` over the events
    `_get_session_events` reads; `available: false` once the session is gone);
  - the session's ratings.
- **`counts`** per status, and the last row skipped or failed (`last_problem`).

**Suggest a fix** takes `{"online_eval_id": id}` for a scored row of the workspace. The
model gets the whole transcript as the question and the last answer. The comment
lists the criteria not met with the judge's reasons. The blocks the session read are
candidates. Apply records `online_eval_id` in the audit entry.

### `online_eval_scores` (V066)

| Column | Notes |
|---|---|
| `agent_name`, `session_id` | unique together |
| `user_id` | the session's user, from `agent_responses` |
| `status` | `pending`, `scored`, `skipped` or `error` |
| `score` | share of criteria met, NULL unless scored |
| `details` | JSON verdict per criterion |
| `error` | why it was skipped or failed |
| `judge_model`, `conversation_ended_at`, `created_at`, `scored_at` | |
| `project_id`, `workspace_id` | the agent's, when the row was written |

## Regression Alerts

After each full suite run (`POST /dashboard/api/evals/version/{version_id}/run`), the server:

1. Takes the run's average score.
2. Averages every stored result of the agent's previous version (the highest lower
   `version_number`), in this workspace, over all its runs → the previous average.
3. If the run's average is more than 0.05 below it, the response has
   `regression_alert: true`, and when `EVAL_REGRESSION_WEBHOOK_URL` is set the server
   POSTs, with a 10 s timeout; a failed POST is only logged:

```json
{
  "type": "eval_regression_alert",
  "timestamp": "2026-04-27T12:00:00+00:00",
  "agent_name": "my_agent",
  "version_id": 42,
  "new_avg_score": 0.61,
  "prev_avg_score": 0.78,
  "regression": 0.17
}
```

`regression` is the drop, previous average minus the new one.

Set the env var to any webhook URL (Slack incoming webhook, n8n, Make, custom endpoint):

```bash
EVAL_REGRESSION_WEBHOOK_URL=https://hooks.slack.com/services/xxx/yyy/zzz
```

## API Reference

All endpoints take the dashboard's sign-in (the session cookie, a bearer token or HTTP Basic Auth) and act on the current workspace's test cases.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/dashboard/evals` | Serve the Evals dashboard page |
| `GET` | `/dashboard/api/evals` | List agent suites (name, count, last_run, avg_score) |
| `GET` | `/dashboard/api/evals/agent/{name}` | Test cases for agent + each case's latest result |
| `GET` | `/dashboard/api/evals/agent/{name}/history` | Score history for chart (avg_score + pass_rate per version) |
| `GET` | `/dashboard/api/evals/agent/{name}/versions-list` | Real version records for the version dropdown |
| `GET` | `/dashboard/api/evals/feedback` | Rated-down responses with question and answer (admin only); `?agent_name=` filters; `reported: true` when the exchange is the one a standalone build sent, used only without a session |
| `POST` | `/dashboard/api/evals` | Create a test case; optional `source_feedback_id` links it to a rating |
| `PUT` | `/dashboard/api/evals/{id}` | Update a test case |
| `DELETE` | `/dashboard/api/evals/{id}` | Soft-delete (sets `is_active=False`) |
| `POST` | `/dashboard/api/evals/{id}/run` | Run one test case; body: `{version_id}` |
| `POST` | `/dashboard/api/evals/version/{version_id}/run` | Run all active cases for the agent; body: `{results: []}`, or `{results: [{test_case_id, actual_output}]}` to score given answers instead of running the agent for those cases |
| `POST` | `/dashboard/api/evals/improve/propose` | Suggest an instruction and block values; body: `{test_case_id}`, `{feedback_id}` or `{online_eval_id}`, optional `block_labels` |
| `POST` | `/dashboard/api/evals/improve/check` | Run the suite with the current and a proposed version; body: `{agent_name, instruction}`, optional `blocks: {label: value}` |
| `GET` | `/dashboard/api/evals/playground/agents` | Agents the Playground can compare |
| `GET` | `/dashboard/api/evals/playground/agent/{name}` | An agent's versions and settings for the Playground |
| `POST` | `/dashboard/api/evals/playground/run` | Run one prompt on two or three variants ([user guide](../user/evals.md#playground)) |
| `GET` | `/dashboard/api/evals/agent/{name}/online` | The agent's online eval settings, and whether `EVAL_JUDGE_MODEL` is set |
| `PUT` | `/dashboard/api/evals/agent/{name}/online` | Store them: a new config version and an audit entry |
| `GET` | `/dashboard/api/evals/agent/{name}/online/results` | `?days=` (30): `daily` average and ratings, the `lowest` 10 with their last exchange, `counts`, `last_problem` |
| `POST` | `/dashboard/api/evals/improve/apply` | Replace the instruction and block values; body: `{agent_name, instruction, base_instruction}`, optional `blocks` / `base_blocks` and `test_case_id` / `feedback_id` / `online_eval_id` |

### Create Test Case

```bash
curl -u admin:mate -X POST http://localhost:8000/dashboard/api/evals \
  -H 'Content-Type: application/json' \
  -d '{
    "agent_name": "my_agent",
    "input": "What is the capital of France?",
    "expected_output": "Paris",
    "eval_method": "exact_match",
    "threshold": 0.9
  }'
```

### Run Suite for a Version

```bash
curl -u admin:mate -X POST http://localhost:8000/dashboard/api/evals/version/32/run \
  -H 'Content-Type: application/json' \
  -d '{"results": []}'
```

Response:

```json
{
  "passed": 3,
  "failed": 1,
  "avg_score": 0.81,
  "pass_rate": 0.75,
  "regression_alert": false,
  "models": ["gemini/gemini-3.5-flash-lite"],
  "results": [...]
}
```

`models` lists every model that answered a case; each item of `results` has its `model_name` and `model_group`.

### Score History

```bash
curl -u admin:mate http://localhost:8000/dashboard/api/evals/agent/my_agent/history
```

Response:

```json
{
  "history": [
    {"version_id": 30, "version_number": 1, "avg_score": 0.72, "pass_rate": 0.5, "run_at": "2026-04-20T10:00:00Z"},
    {"version_id": 32, "version_number": 2, "avg_score": 0.81, "pass_rate": 0.75, "run_at": "2026-04-27T12:00:00Z"}
  ]
}
```

## Hallucination Guardrail

The `hallucination_check` guardrail uses the same LLM-as-judge infrastructure as `llm_judge` evals. Configure it as an entry in an agent's guardrail configuration; it checks output only:

```json
{
  "guardrails": [
    {
      "type": "hallucination_check",
      "enabled": true,
      "action": "block",
      "config": {"model": "gemini/gemini-2.0-flash", "threshold": 0.7}
    }
  ]
}
```

Without a `model` the check is skipped. `threshold` defaults to 0.7. So is it when
`model_groups.aside_refusal()` refuses the judge for the agent's context, as the eval
judge (the case's result reads "Skipped: not judged by ...") and `propose_instruction()`
(an `ImproveError`) are ([Agent runtime](agent-runtime.md#model-groups)).

The guardrail scores the agent's response for factual consistency on a `0.0–1.0` scale. If `score < threshold`, the response is flagged (`triggered=True`) and can be blocked or logged depending on your guardrail action setting.

**Fail-open**: any LLM call error results in `triggered=False` with a warning log — the guardrail never blocks on infrastructure failure.

## Score Colour Legend

| Colour | Range | Meaning |
|--------|-------|---------|
| Green | ≥ 0.8 | Passing |
| Yellow | 0.5 – 0.8 | Borderline |
| Red | < 0.5 | Failing |

These thresholds apply to the badge colours in both the Evals dashboard and the Version History modal result display.

## Environment Variables

| Variable | Purpose |
|----------|---------|
| `EVAL_REGRESSION_WEBHOOK_URL` | Webhook URL for regression alerts (optional) |
| `EVAL_JUDGE_MODEL` | Default judge for `llm_judge` test cases without their own |
| `EVAL_IMPROVE_MODEL` | Model that suggests fixes; falls back to `EVAL_JUDGE_MODEL` |

The `judge_model` and `threshold` are configured per test case in the database, not via env vars.
