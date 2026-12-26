---
title: Skills
summary: How a workspace's skills are checked against the Agent Skills format and MATE's limits, read from a zip or the catalog or drafted by a model, stored with their versions, and given to agents on both runtimes.
audience: dev
order: 66
covers:
  - shared/utils/skills.py
  - shared/utils/models.py::Skill
  - shared/utils/models.py::SkillVersion
  - shared/sql/migrations/*/V062__skills.sql
  - shared/utils/tools/skill_tools.py
  - shared/utils/agent_move.py::_move_agents
  - templates/skill_catalog/**
  - shared/utils/skill_generator.py
  - shared/utils/agent_generator.py
---

# Skills

`shared/utils/skills.py` keeps a workspace's skills (#498, Agent Skills). A skill is
what ADK's `google.adk.skills` loads from a folder:

- a `SKILL.md`, its YAML frontmatter and instructions;
- the files of its `references/`, `assets/` and `scripts/`.

MATE keeps it as text in the database, not in a folder.

## Tables (V062)

- **`skills`**:
  - `workspace_id` and `name`, unique together;
  - `description`, copied from the frontmatter for the list;
  - `skill_md`;
  - `files`, JSON of `{path: text}` with paths such as `references/forms.md`;
  - `version`, then `created_by/at` and `updated_by/at`.
- **`skill_versions`**: one row per save, version 1 included: the name, description,
  `skill_md` and `files` as that save left them.
  - `(skill_id, version)` is unique.
  - The foreign key cascades, but `delete_skill` deletes the versions itself, since
    SQLite enforces foreign keys only when told to.

MySQL has `MEDIUMTEXT` for `skill_md` and `files`, since 1 MB of files is past
`TEXT`'s 64 KB.

## check

`check(skill_md, files)` returns a `Checked`: the frontmatter's fields, the files
normalized, `errors` and `notes`. Nothing is saved with an error.

- **Frontmatter.** It is parsed with ADK's own `_parse_skill_md_content` and validated
  with its `Frontmatter` model, so the rules are ADK's:
  - `name` is kebab-case, at most 64 characters after NFKC;
  - `description` is at most 1024 characters.

  Before parsing, `yaml.scan` refuses anchors and aliases. `safe_load` keeps an alias as
  a reference, but anything that walks the value later (`json.dumps`, a template)
  expands it.
- **Paths.** Each goes through ADK's `_validate_relative_resource_path`: no absolute
  path, no drive, no `..`. The path must then be under one of `FOLDERS`, with a file
  name.
- **Text.** Every value is a `str` without NUL. Sizes are UTF-8 bytes.
- **Notes.** A note says what MATE ignores, rather than refusing the skill, since
  skills from elsewhere carry these fields:
  - `allowed-tools`;
  - `metadata.adk_additional_tools`;
  - `metadata.adk_inject_state`;
  - frontmatter fields outside the spec;
  - `scripts/`.

  The agent side (6.2, 6.3) is where they are ignored in fact. The notes only say so.

## read_zip

`read_zip(bytes)` returns `(skill_md, files, notes)`, or raises `SkillError`.

Refused:

- a zip past `MAX_ZIP_BYTES`;
- more than `MAX_ZIP_ENTRIES` entries, after `__MACOSX/`, `.DS_Store`, `__pycache__/`
  and `._*` are dropped;
- a path that `_validate_relative_resource_path` refuses;
- an encrypted member.

How `SKILL.md` is found:

- It is at the top, or in the zip's one top folder, which is then stripped.
- Several top folders are refused, even when each has a `SKILL.md`: a zip is one skill.

How a member is read:

- Its declared size is checked against its limit first.
- Then at most `limit + 1` bytes are read, since the header can lie. `zipfile` also
  refuses a member longer than its header says.
- A running total stops a zip whose small members add up past the limit.

Left out, each with a note:

- a file outside the skill's folders;
- a file that doesn't decode as UTF-8, or holds NUL.

A `SKILL.md` that is not text refuses the zip. The result goes through `check` like a
pasted skill.

## Routes

These are in `dashboard_server.py`, under "Dashboard - Skills". Every one:

- refuses a caller who isn't `ctx.is_admin` (owner or admin of the workspace, or a
  platform admin) with 403;
- reads and writes only `ctx.workspace_id`'s rows, and answers 404 for another
  workspace's id.

| Route | Does |
|---|---|
| `GET /dashboard/skills` | The page; others are redirected to the Work Room |
| `GET /dashboard/api/skills` | The list, without text (`summary`) |
| `GET /dashboard/api/skills/{id}` | One skill whole |
| `POST /dashboard/api/skills/check` | `check` on `{skill_md, files}`; saves nothing |
| `POST /dashboard/api/skills/read-zip` | `read_zip` then `check` on an uploaded `file`; saves nothing |
| `POST /dashboard/api/skills` | `create_skill`; 400 with the errors when it doesn't check |
| `PUT /dashboard/api/skills/{id}` | `update_skill`: version + 1 |
| `DELETE /dashboard/api/skills/{id}` | `delete_skill`, versions included |
| `GET /dashboard/api/skills/{id}/versions` | Up to 50 saves, newest first, each whole |

Saving checks again on the server: the page's review is for the person, not a
guarantee.

`audit_service.log` gets the following after the commit, with `workspace_id`:

- `skill.create`, `skill.update` and `skill.delete`;
- `resource_type` `skill`;
- the skill's name, version and file paths, plus `renamed_from` on a rename.

In `test_cross_workspace.py`:

- B has a skill in `b_ops` (`skill_id`).
- The three POSTs that name no row are in `COVERED_BY_TEST`.

## Skills on an agent

An agent's `tool_config` names its skills:

```json
{"skills": ["pdf-tools", "support-replies"]}
```

`shared/utils/tools/skill_tools.py` turns the names into skills when the agent is
built:

- `skill_names` reads the list. Anything else, and blank names, count as none.
- `load_agent_skills(names, project_id)` reads the rows of the workspace of the
  agent's project, and only that workspace's. A name it has no skill of is left out
  with a warning, so an agent saved before the skill was deleted still loads.
- `_adk_skill` builds ADK's `Skill` from a row:
  - The frontmatter keeps name, description, license and compatibility only. With
    `allowed_tools` and `metadata` gone, `allowed-tools`, `adk_additional_tools` and
    `adk_inject_state` do nothing.
  - The files go to `Resources` by folder, keyed by the path inside it, as ADK's
    loader keys them. Scripts become `Script` objects, readable as text.

On each runtime:

| Runtime | Gets |
|---|---|
| ADK | `ToolFactory` has a `skills` creator. It returns `_MateSkills`, a `SkillToolset` subclass in lazy discovery, with `tool_filter` set to `list_skills`, `load_skill` and `load_skill_resource`, plus `run_skill_script` when the agent may run scripts. `_offers_script_tool` answers that, not ADK's test of an ADK code executor on the agent, so the system instruction says whether scripts run. ADK's `RunSkillScriptTool` is swapped for `_RunScript`, which keeps its declaration and runs the script with `run_script`. |
| LangGraph | `adapt_tools` skips ADK toolsets, so `AgentBuilder._local_tools` (for `_build_tools`) pops `skills` from the `tool_config`, as it does `require_confirmation`, and adds `langgraph_skill_tools(skills, config)`. These are three plain functions of the same names over the same `Skill` objects, and `run_skill_script(skill_name, file_path, args)` when the agent may run scripts. |

### Scripts

`scripts_allowed(config)` is true when the agent's `tool_config` has `code_executor`
(not `false`) and `ToolFactory.code_executor_allowed(config)` lets it run code: its
workspace has `FEATURE_CODE` (`may_use`), no widget key names it or an agent above it,
unless `MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET` is set, no client app reaches it, and there is a
sandbox if its code runs there. The code executor's own creator asks the
same method, so the two can't drift apart. Giving an agent the code executor is a
platform-only change (`platform_only.features_added`). A skill with no scripts
offers no `run_skill_script`.

A script is found in `skill.resources.scripts`, with or without `scripts/`. When the agent's
code runs in [the sandbox](sandbox.md) (`sandbox.run_in`), `run_script_in_sandbox` sends the
skill's files there and runs the script beside them with `python` or `bash`. The tool then has
one more parameter, `files`, and returns files, as [the code executor](code-executor.md) does;
on ADK it is added to the declaration of ADK's own tool. On the server `run_script`:

- picks the interpreter by extension: `.py` is `sys.executable`, `.sh` and `.bash`
  are `bash`; anything else is an error;
- writes the skill's references, assets and scripts into a new
  `TemporaryDirectory`, refusing a path that resolves outside it, and runs
  `[interpreter, "scripts/<name>", *argv]` there with no shell;
- gives the process `PATH`, `LANG`, `LC_ALL`, a `HOME` and `TMPDIR` in that folder,
  and nothing else of the server's environment;
- runs it with `code_executor_tools.run_capped`: the agent's `configured_timeout`
  and the executor's output cap.

On the server a script runs as the server's user, with its filesystem and network. `run_skill_script` is an ordinary tool name
for `require_confirmation` and its rules on both runtimes.

Saving and changing:

- `DashboardServer._refuse_unknown_skills` answers 400 on agent create and update
  when `skills` is not a list of names, or names a skill the caller's workspace
  doesn't have. A rollback, or an agent written by `create_agent_tool`, is not
  checked: the runtime leaves an unknown name out.
- `skills.agents_using(session, workspace_id, name)` parses each agent's
  `tool_config` in Python, since the column is encrypted.
  - `update_skill` refuses a rename while agents use the skill.
  - The DELETE route answers 409 while they do.
- After an update, the route posts `/api/reload-agent/{name}` for each agent using
  the skill. Both agent servers have the route, and the next request builds the
  agent with the new text.

## Carried with agents

A skill belongs to a workspace and an agent names it, so agents that leave a workspace
take the skills along. In `skills.py`:

- `bundle(session, workspace_id, tool_configs)` returns the workspace's skills these
  configs name, whole: `[{"name", "skill_md", "files"}]`.
- `carry(session, workspace_id, bundled, user_id, apply=True)` checks each with
  `check`, then sorts it by name:
  - **added**: the workspace has no skill of the name. With `apply`, `_add` writes it
    at version 1, flushed, not committed. `added_ids` maps the name to the new id.
  - **same**: the workspace's skill has the same `SKILL.md` and files.
  - **kept**: it has different ones. It stays, and the agents use it.
  - **refused**: it doesn't check.
- `carry_between(session, source, target, tool_configs, user_id, apply)` is
  `carry(bundle(...))` plus `missing`: names the source has no skill of. It returns
  None when the configs name no skill.
- `carried_notes` turns kept, refused and missing into the notes a result shows.

Who calls them:

| Path | Does |
|---|---|
| `_export_agent_configs` | `export_data["skills"] = bundle(...)`, from the workspace of the first agent's project |
| `_create_template_from_agents` | Copies the export's `skills` into the template |
| `_import_agent_configs`, `_import_template`, `_sync_template` | `_carry_imported_skills`: `carry` of the file's `skills`, a commit, then `missing` from `skills.missing` on the names its agents give. It answers `{"error"}` and rolls back the skills alone when that fails: the agents are already in |
| `_copy_across_workspaces` | `carry_between` before its commit |
| `agent_move._move_agents` | `carry_between(apply=False)` in the preview, for the notes; with `apply` after the test cases move |
| `build_standalone_agent.create_database` | `carry` into the Default workspace |

`_audit_skills_added` logs `skill.create` with `{name, version: 1, how}` for each
added id, after the commit, and takes `added_ids` out of the result. The tests are in
`shared/test/test_skill_carry.py`.

## The catalog

`templates/skill_catalog/<name>/` holds the skills MATE ships, each a folder as the
format has it: `SKILL.md`, and `references/`, `assets/` or `scripts/`.

- `skills.catalog(root=CATALOG_DIR)` reads each folder with a `SKILL.md`, runs
  `check` on it, and returns it whole: `{name, description, license, skill_md,
  files}`. A folder that doesn't check is left out, with an error logged.
- `GET /dashboard/api/skills/catalog` returns the list, each with `in_workspace`:
  whether the caller's workspace has a skill of that name. It saves nothing.
- The page puts a skill into the editor as a new skill and runs the review, so it is
  saved by `POST /dashboard/api/skills` and `create_skill`, checked again, as any
  other skill.

To add a skill to the catalog, add its folder. `test_skills.TestCatalog` fails on a
skill that has an error or a note from `check`, isn't `Apache-2.0`, or names a
`references/` or `assets/` file in backticks that it doesn't have. Ship only skills
we wrote or whose license lets us.

## The generator

`shared/utils/skill_generator.py` drafts a skill from a person's description (6.6).

- `generator_model()` is `SKILL_GENERATOR_MODEL`, else `agent_improver.improve_model()`
  (`EVAL_IMPROVE_MODEL`, `EVAL_JUDGE_MODEL`), else None.
- `generate(request, workspace_id)` puts the request, at most 4000 characters, between
  `<request>` markers in `PROMPT`. It calls `provider_keys.completion` with
  `ModelContext(workspace_id=...)`, so the workspace's key is used, and parses the
  JSON reply. It keeps `skill_md` and the text files under `references/`, and lists
  any other path in `left_out`.
- A failing call raises `GenerateError` with the exception's type only, not its
  text, which can hold a key or an address.

`POST /dashboard/api/skills/generate` is admin-only and saves nothing. It runs `check`
on the draft and answers like `/check`, with two kinds of note first: who wrote it,
and each path left out. The page opens the draft as a new skill in the review. Saving
it is `create_skill`, as for any skill.

The model's own-servers check (`aside_refusal`) doesn't apply: no conversation goes
to the model, only the admin's text. No agent tool calls `generate`, so a
conversation can't make a skill.

### Drafting an agent

`POST /dashboard/api/agents/generate` is the same for an agent, for an app such as MATE
Workroom; the dashboard has no button for it. It is admin-only and saves nothing.

```json
{"prompt": "Review Flutter code against our style", "project_id": 1}
```

`prompt` is at most 4000 characters. `project_id` may be left out; one that isn't the
workspace's answers 404 before the model is called. The answer:

```json
{"name": "flutter_reviewer", "type": "llm", "description": "...", "instruction": "...",
 "model_name": "gemini-3.5-flash-lite", "skills": ["dart-style"],
 "tool_config": {"skills": ["dart-style"]},
 "generator_model": "openai/gpt-4o", "notes": ["Written by openai/gpt-4o ..."]}
```

`shared/utils/agent_generator.py` takes only the name, description, instruction and
skills from the model's reply:

- **name** is made into one an agent can have (`agent_name`), and `_free_agent_name` adds
  `_2`, `_3` and so on while an agent has it, `agents/` has a folder of it, or rows of an
  old agent are left under it. The last two hold for every caller, unlike on a save,
  since nobody chose the name.
- **instruction**: a `{placeholder}` becomes `<placeholder>`, since ADK looks a name in
  braces, or an artifact in `{artifact.<file name>}`, up in the session and fails the run
  when it isn't there.
- **skills** are picked from the workspace's, whose names and descriptions the prompt
  lists. Any other name is left out, with a note.
- **type** is always `llm`, **model_name** the installation's default (`GEMINI_MODEL`),
  and **tool_config** holds the skills and no other tool.

The model is `generator_model()`, on the workspace's key. To save the draft, the app
sends the fields to `POST /dashboard/api/agents` as a form, with `project_id` and
`tool_config` as JSON text. That route checks them as any agent's.

## The page

`templates/dashboard/skills.html` and `static/js/skills-page.js`. The dialog has two
steps:

1. **Edit.** A `draft` holds `{id, skill_md, files}`, with one textarea for the file
   picked.
2. **Review.** It calls `/check`, or shows `/read-zip`'s answer, and renders every
   file in full in a `<pre>`.

**Save** sends the content the review showed (`reviewed`), not the editor's, so a
change after the review needs another review. **Open in editor** on a version loads
that version into the draft of the same skill id.
