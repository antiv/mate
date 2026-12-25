---
title: Workspaces
summary: Give another team or customer its own agents, people, budget and logs on the same installation, from creating the workspace to suspending it.
audience: user
order: 112
covers:
  - templates/dashboard/workspaces.html
  - server/platform_workspace_routes.py
  - server/invitation_routes.py::create_invitation
  - server/workspace_routes.py
  - shared/utils/dashboard/dashboard_server.py::dashboard_workspaces
  - shared/utils/dashboard/dashboard_server.py::dashboard_models
  - server/workspace_model_routes.py
  - templates/dashboard/models.html
---

# Workspaces

A workspace holds its own projects, agents, members and logs. Every installation
has one, **Default**, which holds everything a 1.x installation had. Add more when
another team or customer should build and run agents on the same installation
without seeing yours.

## Who does what

| Who | What they do |
|---|---|
| **Platform administrator** (the built-in account, or a user with the `admin` role) | Creates, suspends and closes workspaces on **Workspaces**, decides what each may use, and opens every workspace. |
| **Owner** of a workspace | Its whole dashboard: projects, agents, skills, budgets, alerts, keys and integrations. Invites people and sets their roles on **Members**. |
| **Admin** of a workspace | The same dashboard, except that they can't change members or invite. |
| **Member** | The Work Room, with the agents their agent roles open, and their own usage. An agent role can also let them decide an agent's approval requests (see [Approvals](approvals.md#members-who-decide)). |

A person can belong to several workspaces, with a different role and different agent
roles in each. See [Users and roles](users-and-roles.md) for roles and agent roles.

## Set up a workspace, start to finish

1. **Create it.** A platform administrator opens **Workspaces**, clicks **New
   Workspace**, and enters the name and the owner's email address (below). The owner
   gets an invitation.
2. **The owner joins.** They open the invitation link, sign in with Google or GitHub as
   that address, and click **Join**. Their dashboard opens in the new workspace.
3. **The owner adds the workspace's keys** on **Models and keys**, when it should
   pay for its own model calls (see [Models and keys](#models-and-keys)).
4. **The owner builds.** They create a project and its agents, as in Default. An
   agent's **Allowed Roles** decide which members may use it.
5. **The owner invites people** under **Members → Invitations**, and gives each the
   agent roles that open the agents they need (see
   [Invitations](users-and-roles.md#invitations)).
6. **The owner sets a budget** for the whole workspace on **Rate Limits**, with the
   scope **Whole workspace** (see [Rate limits](rate-limits.md#the-whole-workspace)),
   and an alert on **Alerts** with the scope **Whole workspace** to hear before it
   runs out.
7. **Members use the agents** in the Work Room, through a widget, Slack, triggers or
   the API with their own personal access token.

Nothing in it is visible from another workspace: agents, sessions, logs, budgets,
keys and members stay in their workspace.

## Switch between workspaces

Someone in more than one workspace has a workspace menu in the top bar. The dashboard
works in the workspace chosen there until they choose another; the Work Room follows
it too. **Leave this workspace** in the account menu takes them out of the current
one, unless they are its last owner. A platform administrator's menu lists every open
workspace.

Someone who is an owner or admin of two workspaces can copy or move an agent from one
to the other: **Copy to workspace** or **Move to workspace** on the agent's row on
**Agents**. No key goes along, and a moved agent's conversations stay in the workspace
it left (see [Agents](agents.md#history-copies-and-moving-agents)). **Manage Projects**
moves a whole project the same way.

## The Workspaces page

The **Workspaces** page is for platform administrators. Open it from the Control
Room, under **Platform**. Owners of a workspace don't see it.

### The list

Every workspace is listed, closed ones too, with:

| Column | Meaning |
|---|---|
| **Name** | The name, and under it the slug. Default is marked. |
| **Status** | **open**, **suspended** or **closed**. |
| **Owners** | The members with the owner role, and addresses invited as owner who haven't accepted yet, marked *(invited)*. |
| **Members**, **Projects** | How many of each it has. |
| **Usage (30 days)** | Tokens and cost of its agents' calls over the last 30 days. Calls of agents with no configuration count as Default's. |
| **Platform keys** | Whether it may call models on the installation's provider keys, and under it the providers it has keys of its own for (*own: ...*). |
| **Features** | The platform features it may use (below). |

### Create a workspace

1. Click **New Workspace**.
2. Enter a **Name**. It must differ from every other workspace's, closed ones
   included, ignoring case.
3. Check the **Slug**, which is filled in from the name: lowercase letters, digits
   and hyphens, at most 40. It can't be changed later.
4. Choose the **First owner**: the id of an existing user, as on the **Users** page,
   or the email address of someone who has no user yet. A pending sign-up or a widget
   visitor can't be chosen by id.
   - An address that is no user's id is invited as the owner. The invitation is
     emailed when the server has SMTP set, and its link is shown above the list once,
     to copy. The workspace has no member until they open the link and sign in as
     that address (see [Invitations](users-and-roles.md#invitations)).
5. Set **May use platform keys** and the **Platform features**, and click **Save**.

Once they are a member, the owner can open the workspace from the workspace menu in the top bar, and
has its whole dashboard: they create its projects and agents, and add people on its
**Members** page (see [Users and roles](users-and-roles.md#members)). Their agent
roles there are those they have in the Default workspace, or `user`; an invited
owner's are `user`. You see the workspace menu too, since you may open
every workspace.

### What a workspace may use

**Platform features** are the agent features that use the server itself, so only a
platform administrator enables them, per workspace. A new workspace has none.

| Feature | Lets the workspace's agents use |
|---|---|
| **Code** | The code executor, and MCP servers started as a command. |
| **Server credentials** | Google Drive, Google Calendar, Supabase Storage and CV Tools on the server's credentials, and the shop's `vendor_email` and `partner_key`. |
| **Email** | Email from triggers and alert rules, through the server's SMTP. |

Default keeps all three, as in 1.x; its checkboxes can't be changed. Even with a
feature enabled, only a platform administrator adds it to an agent. An agent picks up
a change to **Code** or **Server credentials** when its tools are next built, for
example after it is saved or **Reload All**.

**May use platform keys** decides what an agent's model call does when the
workspace has no key of its own for the model's provider: on, it uses the
installation's key, as in 1.x; off, the call fails with "This workspace has no key
for" and the provider's name. An agent with its own **Model API Key** or base URL uses that
either way. Default always may, and its checkbox can't be changed. A change applies
to the next call, without reloading agents.

This covers every model call made for the workspace: the agents' models, Gemini's
own backend (`gemini-*`) included, their fallback models, subagents, the
conversation summarizer, File Search, the image tool, image data extraction, memory search, the eval judge
and **Suggest a fix**, Work Room titles and the hallucination guardrail. Memory
search, titles and the hallucination check carry on without a key, as they do when
their model fails: by keywords, with the first words of the message, and letting the
answer through.

On Gemini's own backend and File Search, a workspace's Google key with a base URL of
its own works in Default only; elsewhere use a `gemini/` model name, which goes
through the same checks as any other provider.

File Search stores live in the Google project of the key they were made with. A
workspace that adds a Google key of its own after making stores on the
installation's, or deletes its key, can no longer reach the stores made before. New
stores are no longer made: put their files in a [Knowledge](knowledge.md) source.

A workspace's own keys are set by its owners on **Models and keys** (below).

### Edit, suspend, resume, close

A workspace's row has an icon for each; hover over one for its name.

- **Edit** changes the name, platform keys and features. The slug stays.
- **Suspend** stops the workspace: its dashboard, personal access tokens, agents
  (chat, API, A2A, MCP and the Work Room), widgets, Slack integrations, triggers and
  alert rules. Its data stays. Platform administrators are stopped too.
- **Resume** undoes a suspension.
- **Close** stops the workspace for good. Only a workspace with no projects can be
  closed: its owner deletes them first. A closed workspace stays in the list and
  keeps its name and slug. What its agents remembered of people that is still there
  is deleted.

Default can't be suspended or closed.

Every change is recorded in the audit log of the workspace it changed, as
`workspace.create`, `workspace.update`, `workspace.suspend`, `workspace.resume` or
`workspace.close`.

## When a workspace is suspended

Everything that runs its agents stops at once, for everyone, and starts again when it
is resumed:

- its agents leave its members' Work Room, and the workspace leaves their workspace
  menu; someone who belongs to no other workspace sees no agent at all;
- its dashboard answers as not found, even for a platform administrator who opens it
  by name;
- its personal access tokens are refused, and so are its widgets, Slack
  integrations, A2A and MCP;
- its webhook triggers answer without running, and its scheduled triggers and alert
  rules are skipped;
- its open invitations can't be accepted.

Its projects, agents, members, budgets and logs stay as they were.

## Models and keys

**Control Room → Models and keys** holds the current workspace's own provider keys
and its image model. Owners and admins of the workspace see it, and platform
administrators in every workspace.

### Provider keys

An owner, or a platform administrator, adds a key:

1. Choose the **Provider**: `google`, `openai`, `anthropic`, `openrouter`,
   `deepseek`, `mistral`, `groq`, `xai` or `ollama`.
2. Enter the **API key**. `ollama` needs none.
3. Optionally a **Base URL**, for a proxy or a provider-compatible server; the field
   shows the provider's own when left empty. `ollama` needs one: the server it runs
   on. Outside Default, an address in the server's own network is refused.
4. Click **Save key**. Saving a provider that has a key replaces it.

What happens then:

- Every model call of the workspace for that provider uses the key, from the next
  call on, without reloading agents (see
  [What a workspace may use](#what-a-workspace-may-use)). `google` serves `gemini-*`
  and `gemini/` models, `ollama` both `ollama/` and `ollama_chat/`.
- The key is stored encrypted, and never shown again: the list shows its last four
  characters, and so does an error from a provider that repeats the key it was
  sent. To change the base URL, enter the key again.
- **Delete** removes the key. The provider's models then use the installation's key,
  or fail when the workspace may not use it.
- An admin of the workspace sees the list and changes nothing.
- The server stores keys only when `MATE_SECRET_KEY` is set; without it the page
  says so and the form is hidden.

Each change is written to the workspace's audit log, as `provider_key.set` or
`provider_key.delete`, with the provider and base URL but never the key.

### Image model

An owner or admin of the workspace sets the model its agents' image tool uses when
it names none, for example `openrouter/google/gemini-3.1-flash-lite-image`. Empty uses the
installation's, from the [Settings](settings.md) page. **In use** shows the model
agents get and where it comes from. A change is written to the audit log as
`workspace_setting.update`.

### Model groups

The workspace's own list of models for a [model group](model-groups.md#a-workspaces-own-list),
used by its agents on that group instead of the group's list. **Edit** sets it,
**Use the group's** drops it.

## Usage and logs across workspaces

Each workspace's owners and admins see its own usage, audit, guardrail, trace and
session logs. A platform administrator also has an **All workspaces** box on those
pages, which shows every workspace's entries, each named with its workspace (see
[Usage and audit logs](usage-and-audit.md)), and the 30-day usage of each workspace
in the list above.
