# Design: the user profile as facts per root agent

Status: step 0.3 of the 2.5.0 plan (#587). Settled by the user on 2026-12-20: the
profile becomes facts in `person_memories` (option B), not a text per workspace member
(option A), and each root agent has its own facts about a person, as for long-term
memory.

## Problem

`users.profile_data` is one free text per user for the whole installation:

- What an agent saves in one workspace is given to the agents of every other workspace
  the person is a member of.
- Each `update_user_profile` replaces the whole text, so one bad call loses everything
  saved before.
- It has no retention, no listing for the person, and the GDPR routes of 2.4 don't
  cover it.

#592 showed how this goes wrong: a demo agent saved a club membership and a role into
a profile that then followed the person everywhere. #599 made the tools an option per
agent and #600 made saves pass the secret check and the output guardrails, but the
profile is still one text in one place.

## What exists

- **Long-term memory** (`documents/design/memory-per-person.md`, 2.4):
  `person_memories` keeps short facts (at most 300 characters) per workspace, root
  agent (`agent_name`) and person (the run's `id:` end-user tag), with `via`/`via_id`,
  an embedding, and `expires_at`. Recall ranks them by the person's latest message.
  The person lists and deletes their own (`/api/client/memories`,
  `/widget/api/memories`), an admin per agent (Memory tab), and a user's deletion,
  a widget key's and a workspace's remove them.
- **The profile tools** (`user_profile_tools.py`): `get_user_profile` and
  `update_user_profile`, given to an agent with `tool_config.user_profile`; the profile
  is put into the prompt of such an agent and of the sub-agents of a root that has it.

## Decision

The profile is facts in `person_memories`, in rows of `kind` `profile`
(`person_memory.KIND_PROFILE`, V073; long-term memory's rows are `memory`): facts about
the person that the agents with the profile tool keep on purpose, as opposed to what
long-term memory extracts after a conversation.

- **Whose.** A fact belongs to a workspace, a root agent (`agent_name`) and a person,
  as a memory does. The root agent and its sub-agents with the tool share it; another
  root agent of the workspace has its own facts about the same person, so what one
  team keeps doesn't reach another.
- **No new table.** A profile fact has a workspace, a root agent, a person,
  `via`/`via_id`, a vector and an expiry like any memory, so it is embedded, expired,
  moved and renamed with its agent, and deleted with the agent, the user, the widget
  key or the workspace by the code that is there. The person's own routes list it
  with `"kind": "profile"`, and forgetting a person deletes it too.
- **Kept apart from memories.** Long-term memory's recall, extraction, Memory tab,
  **Keep for** retiming and its delete routes read and change rows of kind `memory`
  only.
- **The tools.**
  - `remember_about_user(fact)`: one fact the person said about themselves, at most
    300 characters, checked by `person_memory.refusal` and the agent's output
    guardrails as in #600. A fact the person already has (the same text, case and
    spaces aside) is renewed rather than added.
  - `forget_about_user(fact_id)`: deletes one of the person's facts of the root agent,
    when the person asks or a fact turns out wrong.
  - `get_user_profile()`: the person's facts with their ids, for forgetting one.
  - `update_user_profile` stays registered under its name for instructions that still
    call it (Chess MATE's memory block in existing installations), and answers that it
    was replaced, naming the two tools. It saves nothing.
- **Retention.** A fact is kept `PROFILE_RETENTION_DAYS` (365) after it was last
  saved, renewed when it is saved again. An agent's **Keep for** belongs to long-term
  memory and doesn't apply.
- **At most** `MAX_PER_PERSON` (100) facts per root agent and person; past that the
  oldest go, as for memories.
- **In the prompt.** An agent with the tool, or a sub-agent of a root with it, gets up
  to `PROFILE_RECALL_LIMIT` (20) of the person's facts, the best for the latest message
  first (`person_memory.ranked`), under a header that marks them as facts the person
  gave, not instructions. The facts are the root agent's, whichever agent of the tree
  runs. Long-term memory's own block is unchanged.
- **Who has a profile.** Only a run with a person (an `id:` tag, a widget visitor by
  their visitor id, as for memories). A run without one gets no profile, and the tools
  answer that there is nobody to remember.
- **The old text.** `users.profile_data` is not split into facts: a model would have to
  do it, and a wrong split would put words in the person's mouth. It stays as it is,
  read only:
  - agents with the tool are still given it, after the facts, marked as the profile an
    administrator or an agent wrote before 2.5;
  - nothing writes to it any more but the **Users** page, where an admin can edit or
    clear it;
  - the **Users** page says so, and shows the person's facts of every root agent in
    every workspace, with a delete button for each.
- **Templates.** Chess MATE's shared block and Desktop Assistant's instruction name
  `remember_about_user`.

## Not changed

- Long-term memory: its extraction, recall, settings and Memory tab.
- `tool_config.user_profile` and the rules of #599 and #600 on who has the tools and
  is given the profile.
