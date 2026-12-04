---
title: Skills
summary: How a workspace's skills are checked against the Agent Skills format and MATE's limits, read from a zip, stored with their versions, and served to the Skills page.
audience: dev
order: 66
covers:
  - shared/utils/skills.py
  - shared/utils/models.py::Skill
  - shared/utils/models.py::SkillVersion
  - shared/sql/migrations/*/V062__skills.sql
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
