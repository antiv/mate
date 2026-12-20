---
title: The user profile
summary: How the profile tools keep facts about a person per root agent in person_memories, how both runtimes give them to the model, and what is left of the profile text written before 2.5.
audience: dev
order: 69
covers:
  - shared/utils/tools/user_profile_tools.py
  - shared/callbacks/user_profile_callback.py
  - shared/sql/migrations/*/V073__profile_facts.sql
---

# The user profile

An agent with `tool_config.user_profile` (#599) has the profile tools and is given the
person's profile in its prompt, and so are the sub-agents of a root agent that has it.
Since 2.5 the profile is a list of facts in `person_memories`, rows of `kind`
`profile` (V073). The design is `documents/design/profile-facts.md`.

## Whose a fact is

A fact belongs to a workspace, a root agent (`agent_name`) and a person, as a memory
does ([Memory per person](memory-per-person.md#who-the-person-is)). The person is the
run's end-user tag (`person_memory.person_of_run`); a run without an `id:` tag keeps
and is given none, and the tools answer `NOBODY`.

- **ADK:** the root is `tool_context._invocation_context.agent.root_agent`
  (`_root_of`), so a sub-agent keeps facts for its root.
- **LangGraph:** `MateToolContext` names the built graph, which is the root.

Being rows of `person_memories`, facts are embedded, expired, renamed, moved and
deleted with their agent, user, widget key or workspace by the same code as memories.
Long-term memory leaves them be: see `kind` in
[the tables](memory-per-person.md#the-tables-v070).

## The tools

`user_profile_tools.py`, registered by the `user_profile` creator
(`PROFILE_TOOL_NAMES`):

| Tool | Does |
|---|---|
| `remember_about_user(fact)` | Checks the fact (`person_memory.refusal`, `looks_like_secret`, then the calling agent's output guardrails through `memory_extraction.guarded_text`, which may redact it), then `person_memory.remember_fact`. The same text (case and spaces aside) renews the fact instead. Answers its id. |
| `forget_about_user(fact_id)` | `forget_fact`: one of the person's facts of the root agent, by id. |
| `get_user_profile()` | `profile_block` with no query and every fact (`limit=MAX_PER_PERSON`), so the model can find the id of one the prompt left out. |
| `update_user_profile(profile_data)` | Saves nothing; answers that it was replaced, for instructions written before 2.5. |

`remember_fact` keeps a fact `PROFILE_RETENTION_DAYS` (365) after it was last saved,
whatever the agent's long-term memory **Keep for** is, and at most `MAX_PER_PERSON`
(100) per root agent and person: past that the ones saved longest ago go.

## In the prompt

`profile_block` is `PROFILE_HEADER`, then up to `PROFILE_RECALL_LIMIT` (20) facts as
`- [id] fact`, ranked for the person's latest message as memories are
(`person_memory.ranked`), then `LEGACY_PROFILE_HEADER` and `users.profile_data` when the
session's user has one. The ids let the model call `forget_about_user`.

- **ADK:** `user_profile_context_callback`, awaited by `memory_recall_callback` (so
  after RBAC and input guardrails, and before the memories), computes it once per
  invocation with `profile_block_of_run` for the root agent in a thread
  (`asyncio.to_thread`: it queries the database and may embed the query), keeps it by
  invocation id, and adds it with `llm_request.append_instructions` on each call of an
  agent that is given the profile.
- **LangGraph:** `execute_run` reads it once into `RunContext.profile`, and
  `_make_prompt` appends it for agents with the tool or whose root has it.

## The text from before 2.5

`users.profile_data` is read only for agents: they are given it, nothing they call
writes it. The **Users** page edits or clears it (`clear_profile` on the user update
route), and lists the user's facts of every root agent in every workspace:
`GET /dashboard/api/users/{user_id}/profile-facts` and
`DELETE /dashboard/api/users/{user_id}/profile-facts/{id}` in `server/memory_routes.py`
(`profile_router`), platform-admin only. A deletion is an audit entry
`person_memory.delete` on the fact's agent with `scope` `profile`.

## Tests

`shared/test/test_profile_facts.py` and `shared/test/test_user_profile_opt_in.py`.
