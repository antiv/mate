---
title: Templates
summary: Start from a ready-made set of agents, keep it in sync, and turn your own agents into a template.
audience: user
order: 70
covers:
  - templates/dashboard/templates.html
  - static/js/template-gallery.js
  - templates/dashboard/modals/save_template_modal.html
  - templates/dashboard/modals/template_sync_modal.html
  - templates/dashboard/modals/import_agents_modal.html
  - static/js/modals/template-sync.js
  - shared/utils/template_service.py
  - shared/utils/dashboard/dashboard_server.py::*template*
---

# Templates

A template is a complete, working set of agents: a root agent, its sub-agents and
the memory blocks they rely on. Importing one gives you something to run and adapt
instead of an empty page.

## Import a template

1. Go to **Studio → Template Library**.
2. Find a template with the search box or the category filter (Support, Research,
   Code, Content, Demo).
3. Import it.

The import creates a new project in the current workspace, with the template's
agents, memory blocks and knowledge sources. A knowledge source comes with its
settings only: a site starts its first sync, an upload source is empty until you
upload its files on the [Knowledge](knowledge.md) page, and a Drive or S3 source waits
for its key there. The template's channel integrations come switched off, without a
token, and wait for one on [Integrations](integrations.md#carried-without-their-tokens).
The result says which.
Agent names are derived from the project name, so the same template can be imported
more than once without the copies colliding. Agent names are unique across the whole
installation, while project names are unique only within a workspace. If another
workspace already has agents with those names, the import stops before it creates
anything and asks you to choose another project name.

After the import, open the project on the **Agents** page. Three things usually need
your attention:

- **Models.** A template names the models its authors used. If your server has no
  key for that provider, change **Model Name** on each agent. A template whose agents
  name a [model group](model-groups.md) that your server doesn't have isn't imported.
- **Keys.** A template holds none. Where its agents used one in an MCP server or a
  tool, the imported agent's is empty: enter it on the agent's page.
- **Roles.** Check **Allowed Roles** on the root agent so that the right people can
  use it.

## Keep an imported project up to date

When a template is improved later, a project that came from it can take the changes.
On the **Agents** page, select the project and click **Check for Updates**. The
dialog shows what would change:

- agents that are new in the template
- agents whose configuration changed
- memory blocks

**Apply Updates** also makes the template's knowledge sources the project doesn't have,
matched by kind and name. A source the project has stays as it is.

Click **Apply Updates** to take them. Your own model choices and role settings on
existing agents are kept.

If you are an owner or admin of the workspace but not a platform administrator,
agents the update would give something that runs on the server (see
[What only a platform administrator can set](agents.md#what-only-a-platform-administrator-can-set))
are left as they are, and a warning names them. Importing a template with such an
agent is refused the same way.

A memory block marked **Read-only** in your project keeps its value; so does one whose
**Character Limit** the template's new value exceeds. After the update a warning names
the blocks that were not updated and why. To take the template's value, unlock the
block (see [Memory blocks](memory-blocks.md)) and apply the updates again.

## Make your own template

1. On the **Agents** page, select the project and the root agent of the tree you
   want to reuse.
2. Click **Save as Template**.
3. Enter a **Template ID** (letters, numbers, hyphens and underscores; it becomes the
   file name), a display name, a description and a category.

The template then appears in the Template Library on this installation, for every
workspace. It is saved as a file in the server's `templates/agent_templates/`
folder, so it can be copied to another installation or contributed to the project.
Because the library is shared, only a platform administrator can save or delete a
template.

## Templates or export?

Both move agents around; they answer different needs.

| | Template | Export / Import |
|---|---|---|
| Purpose | A reusable starting point | A copy of what you have |
| Result of importing | A **new** project, with renamed agents | Agents added to an existing installation, optionally overwriting agents with the same name |
| Carries | Agents, memory blocks, [skills](skills.md#skills-go-with-their-agents), knowledge sources' settings and channel integrations without tokens | Agents, memory blocks, triggers, skills, knowledge sources' settings and channel integrations without tokens |
| Updates later | Yes, with **Check for Updates** | No |

Use a template to give other people a starting point. Use **Export** and **Import**
on the Agents page to move your own project between a test and a production
installation.
