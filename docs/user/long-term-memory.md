---
title: Long-term memory
summary: Let an agent remember short facts about each person it talks to, across conversations, and for how long.
audience: user
order: 41
covers:
  - server/memory_routes.py
  - shared/utils/person_memory.py
  - shared/utils/memory_extraction.py
  - shared/callbacks/memory_recall_callback.py
  - server/channel_commands.py
---

# Long-term memory

An agent with long-term memory remembers short facts about each person it talks to,
such as "Prefers answers in Serbian." or "Is vegetarian.", and is given them in that
person's later conversations. Each person's facts are their own: the agent is never
given one person's facts in a conversation with another.

It is off for every agent until you turn it on.

## Turn it on

1. Open the agent's page from **Studio → Agents**.
2. Open the **Long-term memory** section and tick **Remember the people this agent
   talks to**.
3. **Save** the agent.

The settings are part of the agent: they get a version like any other change, and go
with its copies, exports and templates.

| Field | What it does |
|---|---|
| **What to remember** | Optional. Tells the model that picks the facts what matters to this agent, such as "Dietary preferences and the city they live in." At most 1,000 characters. |
| **Keep for (days)** | How long a fact is kept after it was last said or confirmed: 1 to 3,650 days, 180 when empty. |
| **Model** | The model that reads the conversations. Empty: the agent's own model. An agent with its own **Model endpoint** needs one here, or nothing is remembered. |

Set it on the root agent, the one people talk to. Its sub-agents are given the root
agent's memories, and their own section only says so.

## What happens

- **After a conversation.** Once a conversation has been quiet for 30 minutes, a model
  reads it and keeps, changes or removes the person's facts. A conversation the person
  comes back to is read again, from where it was left. One an app sends with
  `"store": false` is never read. The model's tokens are counted
  under the agent in **Usage**, and toward its budgets.
- **What is kept.** Only short facts the person said about themselves. Never a
  password, a card number, a key or anything that looks like a secret, whatever **What
  to remember** says. The agent's output guardrails check each fact too. A person has
  at most 100 facts per agent; past that, the oldest go.
- **In a later conversation.** Before the agent answers, up to 10 of the person's facts
  are added to its instructions: those closest to what the person just wrote first.
  They are marked as facts the person gave, not as instructions.

## Who is remembered

Only people the agent knows by an id:

- users who sign in to MATE, in the Work Room or MATE Workroom;
- the users an app names when it calls the agent with a token (see
  [Personal access tokens](personal-access-tokens.md)). An app's token that names
  nobody is its owner, so an app that serves many people must name each one, or they
  are one person to the agent;
- [widget](widget.md) visitors, by the id their browser keeps. In another browser, or
  after clearing it, they are a new person. A name a site sends with the widget's key
  in `X-MATE-End-User` is not remembered: anyone with the key could send it;
- people who write to the agent on [Slack](slack.md), [Telegram](telegram.md) or
  [WhatsApp](whatsapp.md), each by their id there. The same person on two platforms is
  two people to the agent.

Nobody else is remembered: widget visitors without an id, triggers, A2A calls and evals.

## Change or turn it off

- **A new number of days** applies to the facts already kept: when you save, each one
  expires that many days after it was last said or confirmed. With a shorter time, the
  facts past it are no longer given to the agent, and are deleted within minutes.
- **Turning it off** stops both: nothing new is kept and the agent is given nothing.
  The facts already kept stay until they expire, and come back if you turn it on again
  before then.

## See and delete what is kept

The agent page's **Memory** tab, for a root agent, lists the people the agent
remembers, the most recently updated first: how they came (a signed-in user, a widget
visitor with the key's name, or a user an app names, with the token's owner or `client_app_` and the app's number), how many
facts it keeps of them, and when it last changed. A person is shown by the start of a
code made from who they are, never by a name or an id, which MATE doesn't keep.

- **Find a person** by what they are known by: a user's id; a widget key and the
  visitor's id; or the user id of the app token's owner and the name the app gives its
  user, with `client_app_<number>` in place of the owner for an app with an
  [app key](app-keys.md). What you type makes the code and is not kept. **Show everyone** goes back to
  the list.
- **Memories** shows a person's facts, when each was last said or confirmed, and when
  it expires.
- **Delete** removes one fact, **Delete this person's memories** all of a person's,
  and **Delete all**, at the top, everything the agent keeps. A deletion can't be
  undone. It is written to the audit log as `person_memory.delete`, with the person's
  code and how many, never the facts.

**A warning under a person** an app names means more than 50 conversations in the last
day. That is more than one person has: the app probably calls with one token and names
nobody, so its users are all this person, and each is given what the others said. Have
the app name its users, and delete this person's memories.

The tab shows whether memory is on and for how many days. Turned off, it still lists
what was kept, and **Delete all** removes it before it expires.

**The person themselves** can see and delete what the agent they talk to keeps of
them, its memories and their [profile facts](users-and-roles.md#profiles), from the
chat itself, in the website widget, Slack, Telegram and WhatsApp:

- `/memories` lists them, each with a number.
- `/forget 12` deletes number 12. `/forget all` deletes everything that agent keeps of
  them; `/forget` alone says how.

The command is answered without the agent and doesn't become part of the conversation.
An anonymous visitor is told that nothing is kept about them. In Slack it works as a
slash command, which only the person sees ([Slack](slack.md#what-the-agent-keeps-about-you)),
or typed in a direct message; mentioned in a channel, the bot asks for a direct message
instead of listing them where others can read. In a Telegram group it does the same.

They can also see and delete what every agent of a workspace keeps, through an app that
offers it. The server has the routes
([A client's contract](../dev/client-contract.md#memories)); the dashboard and
the widget's chat don't list every agent's.

- **A signed-in user:** an app signed in as them calls `/api/client/memories`.
- **A user an app names:** that app sends the same request with their name in
  `X-MATE-End-User`.
- **A widget visitor:** an app that gives the widget its own visitor ids calls
  `/widget/api/memories` with the visitor's id. See [Website widget](widget.md).

Each sees only their own facts, the profile facts agents with the **User Profile**
tool kept among them (`"kind": "profile"`). Their deletions are written to the audit
log too.

## What else deletes it

- **Deleting the agent** or its project deletes everything the agent kept.
- **Deleting a user** on the **Users** page deletes what every agent kept of them, and
  of the people their apps' tokens named.
- **Deleting a widget key** deletes what the agent kept of the visitors who came
  through it.
- **Closing a workspace** deletes what is still kept in it.

**Renaming the agent** keeps its memories. **Moving it**, or its project, to another
workspace takes them along. **Copy**, **Export**, templates and imports never take
them.

The nightly cleanup of temporary users doesn't delete them: a visitor or an app's user
who comes back with the same id is the same person.

## Where the conversation goes

The model that picks the facts reads the conversation, so it goes to that model's
provider, as it does for the agent's own replies. When the agent's model is in a
[model group](model-groups.md#own-servers-only) with **Own servers only**, a **Model**
outside the installation's own servers is refused and nothing is remembered. See also
[What leaves your server](what-leaves-your-server.md).
