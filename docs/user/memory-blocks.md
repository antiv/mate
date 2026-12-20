---
title: Memory blocks
summary: Shared, named notes that agents read and update, with history and restore.
audience: user
order: 40
covers:
  - templates/dashboard/modals/memory_blocks_modal.html
  - static/js/modals/memory-blocks.js
  - shared/utils/memory_blocks_service.py
  - shared/utils/tools/memory_blocks_tools.py
  - shared/utils/dashboard/dashboard_server.py::*memory_block*
---

# Memory blocks

A memory block is a named piece of text that belongs to a project. Every agent in
the project that has the Memory Blocks tool can read it, which makes blocks the
place for anything several agents should share or that should outlive one
conversation: house rules, a product list, facts about a customer, the result of
last night's scheduled run.

## Give an agent access

Open the agent's page from **Studio → Agents**. In the **Tools** section, tick
**Memory Blocks**, then **Save** the agent. The **Memory blocks**
section shows **Manage Blocks** only once the tool is ticked.

## Create and edit blocks

On the agent's page, open **Memory blocks** and click **Manage Blocks**. The dialog lists the project's blocks.

| Field | Meaning |
|---|---|
| **Label** | The block's name. Agents ask for a block by its label, so choose one that says what is inside, such as `returns_policy`. |
| **Value** | The text itself. |
| **Description** | A note about what the block is for. |
| **Character Limit** | The longest value the block accepts. A longer value is refused when it is saved, whoever saves it. Empty means no limit. |
| **Read-only** | The block cannot be changed, deleted or restored to an older version, by you, an agent, a trigger, a template update or the widget admin panel. To change it, open it, untick **Read-only** and click **Update**; your edits in that same save are kept. One exception: importing agents with **Overwrite existing agents with the same name** ticked replaces existing blocks from the file, read-only ones included. |
| **Preserve on migration** | Recorded with the block. |

Use the search row at the top to filter the list; **Add Condition** combines several
filters.

When an agent tries to change a read-only block, or writes a value over the limit,
it gets an error saying why. Over the limit it is told the limit, so it can shorten
the text and try again. A trigger whose answer cannot be written to its block is
recorded as failed, and **Last Run** shows the reason.

The widget admin panel cannot clear **Read-only**, so it cannot change a read-only
block. Unlock the block from the dashboard instead.

## What an agent can do with blocks

| The agent can | When |
|---|---|
| List blocks, optionally filtered by label or content | always |
| Search blocks, by meaning when an embedding model is set, without knowing a label | always |
| Read one block by its label | always |
| Create, change or delete a block | **only while the person it is talking to has the `admin` role** |

So in a conversation with an ordinary user the agent can consult its memory but
cannot rewrite it. The role is the one on the person's user record; see
[Users and roles](users-and-roles.md). The built-in account always has it. This keeps
a visitor from talking an agent into changing its own rules.

Search by meaning uses the embedding model the server's `EMBEDDING_MODEL` names, on
the key of the project's workspace for its provider. It is `off` unless the server's
administrator names one, such as `gemini/gemini-embedding-001` or a local
`ollama/nomic-embed-text`. While it is off, or the workspace has no key for the model,
the agent matches the words of its query in labels and values instead.

### One block per person

In a label, `{user_id}` is replaced by the id of the person the agent is talking to
when the agent lists or creates blocks. An instruction such as "keep what you learn
about the user in the block `human_{user_id}`" gives every person their own block.

## History and restore

Every change to a block is recorded with who made it: a person in the dashboard, an
agent (and whose conversation it was), or a trigger. The last 20 versions of each
block are kept.

- **History** on a block lists its versions and restores any of them.
- **Deleted blocks** lists blocks that were deleted, and brings one back.

## Patterns that work

**Keep long instructions in blocks.** Give the agent a short instruction that tells
it to load its detailed rules from blocks at the start of a conversation, for
example every block whose label starts with `system_instruction_`. You can then
change the rules without touching the agent, and several agents can share them.

**Hand work from one agent to another.** A [trigger](triggers.md) can write an
agent's answer into a block every night; another agent reads that block the next
day.

**Remember people.** Combine a per-person block with an instruction to update it
whenever the agent learns something worth keeping. Remember that the agent can only
write the block while someone with the `admin` role is the one chatting; for ordinary users,
agents with the **User Profile** tool keep facts about the person on their own, listed
on the **Users** page.
