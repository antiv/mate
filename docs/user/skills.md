---
title: Skills
summary: Keep Agent Skills (a SKILL.md and its folder) for the workspace: paste or upload one, add one from MATE's catalog or have a model draft one, read all of it before saving, edit it, and go back to an earlier version.
audience: user
order: 38
covers:
  - templates/dashboard/skills.html
  - static/js/skills-page.js
  - shared/utils/dashboard/dashboard_server.py::*skill*
---

# Skills

A skill is a folder in the [Agent Skills](https://agentskills.io) format: a `SKILL.md`
with instructions, and the files those instructions point to.

```
pdf-tools/
  SKILL.md            name, description, then the instructions
  references/forms.md more instructions, read when needed
  assets/template.md  templates, schemas, examples
  scripts/fill.py     code
```

`SKILL.md` starts with YAML frontmatter:

```markdown
---
name: pdf-tools
description: Fill and read PDF forms. Use it when the user sends a PDF form.
---

# PDF forms

Read references/forms.md before you fill a form.
```

The **Skills** page is in the Control Room, under **Workspace**. It keeps the workspace's skills.
Owners and admins of the workspace open it; other members don't see it.

One skill can serve many agents of the workspace: see [Give an agent skills](#give-an-agent-skills).

## Add a skill

1. Click **Add skill**.
2. Either paste a `SKILL.md` into the editor, or pick a zip of the skill's folder in
   **Upload a skill's folder as a zip**.
3. To add a file by hand, type its path in **New file** (it starts with `references/`,
   `assets/` or `scripts/`) and click **Add file**. **File** switches the editor
   between `SKILL.md` and the other files; **Remove file** drops the one shown.
4. Click **Review**. A zip goes to the review on its own.
5. Read the review, then click **Save**.

The review shows the whole skill, every file in full, as it will be saved. A skill is
text that steers an agent, so read all of it, above all a skill from elsewhere: a
line in a reference file can tell an agent to do something you didn't mean it to.

The review also lists:

- **Errors**, in red. **Save** stays off until there are none. Click
  **Back to editing** to fix them.
- **Notes**, in yellow: what MATE leaves out or doesn't use. See below.

## Add from the catalog

MATE comes with a few skills of its own:

| Skill | For |
|---|---|
| `writing-style` | Texts in the company's house style. Its `references/style-guide.md` is a starting point: edit it to match your company. |
| `support-replies` | Replies to customers: answer first, every question answered, no promises the agent can't see are allowed, and when to hand it to a person. |
| `meeting-notes` | Minutes from a meeting's text: summary, decisions, action items with owner and date, open questions. |
| `sql-review` | Reviews SQL queries and migrations for correctness, safety and performance, with fixes. |
| `serbian-writing` | Writing and correcting Serbian, in Latin or Cyrillic, by the rules of the Pravopis. |

1. Click **Add from catalog**.
2. Click **Review** on a skill. It opens in the review, whole.
3. Click **Save**. The workspace now has its own copy, at version 1.

Edit the copy as any other skill; MATE's updates to the catalog don't change it. A
skill the workspace already has, by name, shows **In this workspace** in the catalog.
The catalog's skills are under the Apache-2.0 license, as MATE is.

## Generate a skill

A model can draft a skill from what you want it to do.

1. Click **Generate**.
2. Under **What should the skill do?**, describe the task, the rules the agent should
   follow and what it should do when something is missing. The more you say, the
   less you edit afterwards.
3. Click **Generate**. The draft, a `SKILL.md` and any `references/` files, opens in
   the review.
4. Read all of it. Click **Back to editing** to change it, then **Review**; or click
   **Save**.

Nothing is saved until you click **Save**. The draft never has scripts: a script file
the model gives is left out, with a note.

The model is the one set in `SKILL_GENERATOR_MODEL` on the server, else
`EVAL_IMPROVE_MODEL` or `EVAL_JUDGE_MODEL`, and it is called on this workspace's key.
The dialog names it. With none set, **Generate** is off. Only your description goes to
the model.

An app such as MATE Workroom can have the same model draft an agent, which may be given
skills of this workspace. An owner or admin saves the draft; nothing is saved before that.

Agents can't generate skills: it is a button on this page, not a tool. A skill steers
every agent that uses it, so a person writes or accepts each one.

## What a zip may hold

- `SKILL.md` at the top of the zip, or in the zip's one top folder.
- Files under `references/`, `assets/` and `scripts/`.

Anything else is left out, each with a note in the review:

- a file elsewhere, such as `README.md` or `LICENSE` beside `SKILL.md`;
- a file that is not UTF-8 text, such as an image.

The zip is refused when:

- it has no `SKILL.md`, or one in each of several folders;
- a path in it leaves its folder (`../`);
- it is encrypted;
- it goes past a limit below.

## Limits

| What | At most |
|---|---|
| The zip | 2 MB |
| Files besides `SKILL.md` | 50 |
| One file | 256 KB |
| The files together | 1 MB |
| `SKILL.md` | 64 KB |

The frontmatter follows the format:

- `name` is lowercase letters, digits and hyphens (`pdf-tools`), at most 64
  characters, and once in the workspace.
- `description` is required, at most 1024 characters.
- YAML anchors and aliases (`&name`, `*name`) are refused.
- `SKILL.md` needs instructions after its frontmatter.

## What MATE doesn't do with a skill

These are kept in the text, and a note in the review says each is ignored:

- **`allowed-tools`** pre-approves nothing. The agent's own tools and its
  [approval settings](tools-and-mcp.md#ask-before-a-tool-runs) apply.
- **`metadata.adk_additional_tools`** adds no tools to an agent.
- **`metadata.adk_inject_state`** puts no session state into the skill's text.
- **`scripts/`** runs only on an agent that has the code executor. See
  [Scripts](#scripts).

Other frontmatter fields, such as `author`, are kept and not used.

## Give an agent skills

1. Open the agent's page and its **Tools** section, or the agent's tools in the
   Visual Builder.
2. Under **Skills**, tick the skills the agent may use. The list is the workspace's
   skills.
3. **Save** the agent.

The JSON below the checkboxes shows them as `"skills": ["pdf-tools"]`. An agent can
only have skills of its own workspace: a name the workspace has no skill of is
refused when the agent is saved, and shown as *(missing)* under **Skills** until
you untick it.

The agent sees the names and descriptions of its skills, not their text. When a
request fits one, it loads that skill's instructions, and reads the skill's
reference files and assets as it needs them. That keeps the agent's instructions
short. In the chat, these are calls of `list_skills`, `load_skill` and
`load_skill_resource`, and of `run_skill_script` for an agent that may run scripts.
They work the same on both agent runtimes.

## Skills go with their agents

An agent names its skills, and a skill belongs to a workspace. So when agents leave
for another workspace or installation, the skills they name go along:

- **Copy to workspace**, **Move to workspace** and moving a whole project add the
  skills to the target workspace. The source workspace keeps its own.
- **Export** puts the skills in the file, and **Import** adds them to the workspace.
- **Save as Template** puts them in the template, and importing or updating from the
  template adds them.
- **Download Binary** puts them in the standalone agent's database.

Only skills the target lacks are added, each as a new skill at version 1. A skill
the target already has, by name, stays as it is:

- with the same text and files, nothing changes;
- with different ones, the target's own skill wins, and the agents use it. The
  result says so.

The result also lists:

- a skill that doesn't pass the checks of [Add a skill](#add-a-skill); it isn't
  added;
- a name the agents give that the source had no skill of either, such as one
  deleted since. The agents still load without it.

The preview of a move lists the same, before anything changes. A skill added this
way is in the target's audit log as `skill.create`, with how it came.

## Scripts

A skill's `scripts/` hold code: `.py` runs with Python, `.sh` and `.bash` with bash.
Every agent with the skill can read its scripts. An agent runs them only when it also
has the **code executor** tool, and only where it may use that tool:

- a platform administrator enabled code for the agent's workspace (the Default
  workspace has it), and gave the agent the code executor;
- no widget key names the agent or an agent above it, unless
  `MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET` is set;
- no app may call it, or an agent above it, with an [app key](app-keys.md).

Such an agent gets one more tool, `run_skill_script`. It runs a script with the
arguments the agent gives:

- in a new folder holding the skill's files, so a script finds `references/` and
  `assets/` beside it; the folder is removed afterwards;
- where the agent's code executor runs its code: in the
  [sandbox](tools-and-mcp.md#where-an-agents-code-runs), which has no network, or on the
  server, without its environment variables;
- with the code executor's time limit (30 seconds, or the agent's `timeout`, at most
  120) and output limit.

On the server that is no protection: a script runs as the server's user and can read and
write what that user can, as code from the code executor can. In the sandbox a script finds
only [some packages](../dev/sandbox.md#other-packages), and one that needs the network fails.
There it can also be given files the agent made earlier in the conversation, and what it saves
in the folder `out` appears in the conversation.
Read a skill's scripts before you save it. To approve each run, add `run_skill_script` to the agent's
[approval settings](tools-and-mcp.md#ask-before-a-tool-runs).

## Edit a skill

Click the pencil on a skill's row. It opens in the editor; editing, reviewing and
saving work as when adding one. A zip uploaded while editing replaces the skill's
text and files. Each save is a new version.

The `name` in `SKILL.md` may change, as long as no other skill of the workspace has
that name and no agent uses the skill. Agents name their skills, so remove a skill
from its agents before you rename it.

Agents that use the skill pick up the saved text straight away.

## Versions

Click the clock on a skill's row to see its versions: who saved each one, and when.
**Open in editor** puts that version's text and files in the editor. Saving them
makes a new version; the versions in between stay.

## Delete a skill

Click the bin on a skill's row and confirm. The skill and all its versions are
deleted. This can't be undone.

A skill that agents use can't be deleted: the message names them. Remove the skill
from them first.

## The audit log

Adding, saving and deleting a skill are in the [audit log](usage-and-audit.md) as
`skill.create`, `skill.update` and `skill.delete`:

- each entry has the skill's name, its version and the paths of its files;
- an update that renamed it also has the earlier name;
- a skill that came with its agents has `how` in place of the paths: `imported`,
  `copied with its agents`, or `moved with` the agent or project.

Checking a skill and reading a zip save nothing and are not logged.
