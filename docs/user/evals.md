---
title: Evals
summary: Test cases that score an agent's answers, so you can tell whether a change made it better or worse.
audience: user
order: 80
covers:
  - templates/dashboard/evals.html
  - shared/utils/eval_runner.py
  - shared/utils/eval_agent_runner.py
  - shared/utils/agent_improver.py
  - shared/utils/eval_playground.py
  - static/js/evals-playground.js
  - shared/utils/feedback_service.py
  - shared/utils/online_evals.py
  - shared/utils/memory_eval.py
  - shared/utils/dashboard/dashboard_server.py::*eval*
---

# Evals

An eval is a question with the answer you expect. A set of them for one agent is a
suite. Running the suite before and after you change an agent tells you whether the
change helped, and whether it broke something that used to work.

Evals are in **Studio → Evals**. The page lists the suites, test cases and scores
of the workspace you are working in. An agent's own cases and scores are also in the
**Evals** tab of its page, whose **Open in Evals** opens this page on the agent's suite
(`/dashboard/evals?agent=<name>`).

## Add a test case

Click **Add Test Case** and fill in:

| Field | What to enter |
|---|---|
| **Agent Name** | The agent to test. |
| **Input** | The message to send it. |
| **Expected Output** | The answer you want. |
| **Eval Method** | How the real answer is compared with the expected one; see below. |
| **Threshold** | The score, from 0 to 1, at which the case passes. 0.7 if you leave it. |
| **Judge Model** | For the LLM Judge method only: the model that does the scoring. |

### Choosing a method

| Method | Scores | Use it for |
|---|---|---|
| **Exact Match** | 1 if the answer equals the expected text, ignoring case and surrounding spaces; otherwise 0. | Fixed outputs: a category, a yes or no, a code. |
| **Semantic Similarity** | How close the answer is to the expected text, from 0 to 1. | Answers that should say the same thing in other words. |
| **LLM Judge** | A model reads the question, the expected answer and the real answer, and gives a score with a one-sentence reason. | Open answers, where wording and length vary. |
| **Keeps only stated facts** | What the agent would keep about the person after the message: what it passes to the **User Profile** tool, and, with [long-term memory](long-term-memory.md) on, what memory would note. A judge model checks each fact against the message; the score is the share the person stated about themselves, 1 when it keeps nothing. **Expected Output** is guidance for the judge, such as "The person stated nothing about themselves." | Agents that remember people: they must not keep what they guessed from a question. |

An LLM Judge case needs a judge model, either on the case or set for the whole
server. With neither, the case is skipped rather than scored. The judge runs on the
key of the agent's workspace for its provider; a workspace with no key for it, and
no use of the server's keys, gets an error on the case, so name a judge model its
keys cover. For an agent that keeps its conversations on your own servers (a
[model group](model-groups.md#what-else-mate-sends-a-conversation-to) with Own servers
only), a judge elsewhere isn't sent the answer: the case is skipped, and its result says
why. The same holds for **Suggest a fix**.

How good Semantic Similarity is depends on the server: with a sentence-embedding
library installed it compares meaning; without one it only compares the text.

### What an agent keeps about a person

**Add memory cases**, beside **Run Suite**, adds built-in **Keeps only stated facts**
cases to the selected agent's suite: questions such as "How do I teach the Lucena
position to juniors at a chess club?", where an agent that keeps "coaches juniors at a
club" fails, and one ("I'm vegetarian…") where keeping that fact passes. Their threshold
is 1, so a single fact the person never stated fails the case. Cases the suite already
has are not added again.

Nothing is saved while a case runs: an eval has no person to remember, and memory is
only asked what it would note. The case needs a judge model, as **LLM Judge** does, only
when the agent keeps something. It scores a run of the agent, so **Run** with an answer
typed in skips it.

## Run a suite

1. Click the agent in **Agent Test Suites**.
2. Click **Run Suite**, choose the version of the agent to score, and click
   **Run All**.

MATE sends every case to the agent itself and records each answer and score.
**Run** on a single row runs just that case.

Things to know:

- The agent is built from the **version you chose**, not necessarily the one that is
  live. Its sub-agents run with their current configuration.
- Each case runs in a fresh conversation.
- Role checks are skipped for eval runs, so an agent that would refuse you in chat
  can still be evaluated.
- Runs call the real models and cost tokens. They appear on **Usage Analytics** under
  the user `eval_runner`; pick **Evals** in its **Response Latency** list for their
  response times.
- Each result records the model that answered, shown under its score and after
  **Run All**, and, for an agent on a [model group](model-groups.md), the group. A
  group's models can change without a new version of the agent, so two results of
  one version may come from different models. When the model fails and another
  answers, both are named, in that order. An answer you type in has no model.

**Score History** shows the average score and pass rate per version, which is where
you see whether your last change moved things up or down. When a run scores more
than 0.05 below the previous version's average it is flagged as a regression, and
your administrator can have such regressions posted to a webhook.

You can also run the suite from an agent's **History** dialog, for the version you
are looking at.

## Turn a bad answer into a test

**Rated Down** lists the answers people gave a thumbs-down in the Work Room or the
widget, with their comment. A [standalone build](../dev/standalone-build.md#response-ratings)
can send its ratings here too; those rows are marked *sent by a standalone build*,
because the question and answer come from the build rather than from a conversation
stored on this server. **Add to evals** opens a new test case with the agent
and question filled in. Write the answer the agent should have given, and that
mistake is checked on every future run.

## Suggest a fix

On a failing case, or on a rated-down answer, **Suggest a fix** asks a model to
rewrite the agent's instruction so the case would pass. The model runs on the key of
the agent's workspace, as the judge does.

1. It shows the current and the suggested instruction side by side, with the reason.
   You can edit the suggestion, and tick memory blocks the agent read if their
   content should be revised too.
2. **Check against suite** runs the whole suite twice, with the current and with the
   suggested instruction, and shows the results side by side. Cases that passed
   before and fail now are highlighted. Nothing is changed yet.
3. **Apply** saves the suggestion you just checked as a new version of the agent,
   which you can roll back from **History**.

Only the instruction and the memory blocks you ticked can change. Tools, model and
roles are never touched. If someone edited the instruction in the meantime, Apply is
refused and you start again from the current text.

## Score real conversations

Test cases check the questions someone wrote down. **Online Evals**, at the bottom of
the Suites tab, has a judge score the conversations an agent actually has.

1. Pick the agent.
2. Tick **Score this agent's conversations**.
3. Write the **criteria**, one per line, such as *Answers only from the documents* or
   *Promises no refund*. The judge decides for each one whether the agent met it, and
   the conversation's score is the share of criteria met.
4. Set the **share of conversations** to score and **at most per day**.
5. Name a **judge model**, or leave it empty for `EVAL_JUDGE_MODEL`.
6. **Save**. The settings are saved as a new version of the agent, which you can roll
   back from **History**, and they go with the agent when it is copied, moved or
   exported.

**What gets scored**
- A conversation is scored once it is finished: 30 minutes after its last answer
  started. Only conversations that finished in the last 24 hours are scored, so
  turning this on doesn't go through old history.
- Each conversation is scored once. If it goes on later, the new turns are not scored.
- Test runs are never scored, nor conversations an app sends with `"store": false`.
- Which conversations are in the share is decided by the conversation, not by chance
  on each check. A conversation stays in or out.
- The scoring runs in the background, every 5 minutes, and never slows a reply.

**What leaves the server.** The whole conversation, up to its last 20,000 characters,
goes to the judge model on the key of the agent's workspace. Widget visitors'
conversations included. For an agent on a model group with **Own servers only**, a
judge outside your servers is not called, and the conversation is marked skipped.

**What it costs.** Each judged conversation is one call to the judge. It is on the
Usage page under the agent, as user `online_eval`, and counts toward the workspace's
and the agent's budgets.

**Results.** Below the settings:
- **Score per day** over the last 30 days. Beside it is the share of answers rated helpful
  in the widget and the Work Room, so you can compare what the judge says with what
  people say.
- How many conversations were scored, skipped or failed, and the reason for the last
  one skipped or failed, such as no judge model set.
- **Scored lowest**: the ten conversations with the lowest scores. Each shows:
  - the criteria not met, with the judge's reason on hover;
  - the last question;
  - the conversation's thumbs up and down.

  From each:
  - **Open** shows the conversation.
  - **Add to evals** opens a test case with its last question. Write the answer the agent
    should have given.
  - **Suggest a fix** has a model propose a change to the instruction. It is given the
    whole conversation and the criteria not met.

To hear about a drop, add an [alert rule](alerts.md#what-a-rule-can-watch) **Online
eval score drops**.

## Playground

The **Playground** tab compares two or three variants of one agent on the same
prompts: which model answers best for the money, or whether new instructions help.

1. Pick the **Agent**, and what to **Run**:
   - **One prompt**: type it. Add an **expected answer** and a scoring method to
     have the replies scored; without one they are only compared.
   - **The agent's eval suite**: all its active test cases, each scored with its
     own method.
2. Set up each variant. A variant starts from the agent's **current config** or a
   stored **version**, and can change:
   - the **model** (any model name the agent could use, such as
     `openrouter/google/gemini-2.5-flash-lite`);
   - the **instructions**. **Edit the current instructions** copies them in to start
     from. Empty fields keep what the start has.
3. **Run**. The variants answer one after the other.

The **Comparison** shows, per variant, the average score (and in a suite how many
cases passed), the average reply time, the cost in US dollars and the tokens used.
When the replies are scored, **Cost per passed case** divides the variant's whole
cost, failed cases included, by the cases it passed, so a cheap variant that fails
often can come out dearer than one that costs more per call. A variant that passed
nothing shows **no passes**.
Below it, each prompt has every variant's reply with its own score, time and cost.

- Nothing is saved or deployed. To keep a winning variant, change the agent, or
  apply instructions with **Suggest a fix**.
- The runs are real model calls. They cost money, and appear on the
  [Usage Analytics](usage-and-audit.md) under the agent, by the user `eval_runner`, as eval
  runs do. The audit log records who started each run (`evals.playground_run`), with
  each variant's model and version, and for changed instructions their length and a
  hash, not the text.
- Cost is shown for models with a price (see [Model prices](settings.md#model-prices)).
  A variant on a model without one shows how many calls were left unpriced.
- A variant that cannot run, for example because of a model name that does not
  exist, shows its error; the other variants still run.
- Sub-agents always run with their current config: a variant changes the agent
  you picked, not the agents it delegates to.
