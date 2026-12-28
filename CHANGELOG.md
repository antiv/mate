# Changelog

All notable changes to MATE (Multi-Agent Tree Engine) will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.7.0] - 2026-12-28

2.7 lets agents work in people's own accounts, such as a calendar or a mailbox, with each person's consent, and runs agents' code in a sandbox (#672).

**Before upgrading,** back up the database, and afterwards reinstall the dependencies (`pip install -r requirements.lock`) or pull the image. The first start adds V086 to V090: a table for connected accounts, two columns, where each agent's code runs, and another image model for the creative agent if it still has its first one.

- **Agents that run code go on running it on the server,** as before, until a platform administrator moves them to the sandbox on their page. An agent that gets the code executor from now on needs the sandbox: `docker-compose.yml` starts it, and a MATE started another way needs it set up (`docs/dev/sandbox.md`).
- **Connecting accounts needs `MATE_SECRET_KEY` and `MATE_PUBLIC_URL`,** and an agent that runs code on the server can't have any.
- **An agent without a model answers with `gemini-3.5-flash-lite`,** unless `GEMINI_MODEL` names another.
- **The usage log is kept whole,** as before, until you set `USAGE_RETENTION_DAYS`.

### Added

- **Connected accounts** (#672, 1.2): an MCP server with `"auth": {"type": "oauth"}` is one each person signs in to with their own account. The agent page has **Check** for it, a page of MATE's asks the person before the service does, and **Connected accounts** in the user menu lists and ends their connections. A connection also ends with the agent, the server or the person's membership, and its token is revoked at the service. It needs `MATE_SECRET_KEY` and `MATE_PUBLIC_URL`. See `docs/user/connected-accounts.md`
- **Agents use the accounts people connected** (#672, 1.3), on both runtimes, when a person signed in to MATE talks to them. An agent that needs an account which isn't connected answers with the link to connect it. In a widget, a channel, a trigger or the API it has none of the server's tools and says so. An app says with `"unattended": false` on `/run_sse` that the person is there. See `docs/dev/client-contract.md`
- **Changes in a connected account ask first** (#672, 1.4): a tool that the server doesn't mark as read-only asks the person in the chat before each call, on both runtimes, with the existing approval card and rules. An administrator can let named tools run without it (`without_asking` in the server's `auth`). When an administrator decides in the inbox, the approved call runs in the account of the person who asked. The Work Room shows a card to connect an account, which turns to **Connected**, and apps have `GET` and `DELETE /api/client/connections`. Migration V089. See `docs/user/connected-accounts.md`
- **Connected accounts were reviewed against their design** (#672, 1.5): what was tried is in `docs/dev/connected-accounts.md`
- **A sandbox for code** (#672, 2.2): `docker-compose.yml` starts a second service, `sandbox`, four small containers without a network, MATE's keys or its files. `docker-compose.sandbox.yml` starts it alone, for a MATE started another way, such as an application in Dokploy, and `MATE_SANDBOX=docker` uses the developer's own Docker for a MATE started outside it. See `docs/dev/sandbox.md`
- **The release check runs code in the sandbox** (#672, 2.5), on both runtimes, and looks at the file it leaves. The sandbox was reviewed against its design: what was tried is in `docs/dev/sandbox.md`
- **The release check uses a tool in a person's account** (#672, 5.1), on both runtimes, against a small service of its own: connecting, reading, a change that asks first, and disconnecting
- **Files from an agent's code** (#672, 2.4), in the sandbox, on both runtimes: what the code or a skill's script saves in the folder `out`, such as a chart or a spreadsheet, appears in the conversation, up to 10 files and 20 MB from one run. The agent can name the conversation's files for a later run to use. See `docs/dev/sandbox.md`
- **Attached files for an agent's code** (#672, 2.4): when an agent runs code in the sandbox, its code can open the files a person attaches in the Work Room, the standalone chat or the widget. Such an agent also takes Excel files (`.xlsx`), and of a long text file the model reads only the start.
- **Files to download in the chats** (#672, 2.4): the Work Room, the standalone chat and the widget show a file that isn't an image as a button that downloads it. Before, only images appeared.
- **The client contract covers what MATE Workroom does for an admin** (#672, 3.6): agents, projects, memory blocks, skills and limits, and also the paged list of conversations and one conversation in parts. `shared/test/test_client_contract.py` calls each, so a release can't change one unnoticed. See `docs/dev/client-contract.md`
- **How long usage is kept** (#672, 3.2): `USAGE_RETENTION_DAYS` deletes the usage log's rows older than a number of days, at least 31, since budgets count up to 30. Unset keeps everything, as before. See `docs/user/usage-and-audit.md`

### Changed

- **JPEG and WebP images an agent makes are marked as AI-generated too** (#672, 3.3), as PNG images are. The picture isn't compressed again. See `docs/user/eu-ai-act.md`
- **What a subagent's tools make appears in the conversation,** images too. It was lost when the subtask ended.
- **Images an agent made stay in the widget and the standalone chat after the page is reloaded.**
- **The Work Room opens a long conversation at its end** (#672, 3.4) without reading all of it, and **Show earlier messages** brings the rest a part at a time.
- **The code executor and skills' scripts run in the sandbox** (#672, 2.3), on both runtimes, for agents that get the tool from now on. **Agents that have it today go on running on the server** (V088) until a platform administrator chooses **Code runs: In the sandbox** on their page. In the sandbox the code has no network, none of the server's packages or files, and nothing is kept for the next run but the files it saves. An agent set to the sandbox on an installation without one doesn't get the tool; its page and the log say so. An imported agent, one made from a template and an older version restored count as set to the sandbox. An agent whose code runs in the sandbox can have servers with connected accounts.
- **`"code_executor": false` turns the code executor off.** An agent with it written that way still had the tool.
- **The default model is `gemini-3.5-flash-lite`** (#672, 3.1), where it was `gemini-2.5-flash`: Google limits the 2.5 models to those who used them before, so a new installation with a new Google key could fail on its first question. It answers for an agent without a model, for File Search and for subtasks. `GEMINI_MODEL` still wins, except for File Search, whose model is in the tool's own settings.
- **Nano Banana is `gemini-3.1-flash-lite-image`** (#672, 3.1), where it was `gemini-2.5-flash-image`, which Google ends on 2027-03-15 at the earliest. This covers the choices in the dashboard, two templates, the image MCP server, agents saved with `nano-banana`, and the creative agent if it still has its first image model (V086). An agent you gave `gemini-2.5-flash-image` keeps it: give it another model before that date.
- **mcp 2.3.0 → 2.4.0, google-adk 2.17.0 → 2.17.1, google-genai 3.11.1 → 3.12.0, openai 3.72.0 → 3.74.1, LangGraph 1.3.4 → 1.3.5, litellm 1.108.32 → 1.108.33** (#672, 5.2): the newest releases at least a week old on 2026-12-28, litellm still below 1.109. ADK now sends the conversation's id to a LiteLLM proxy, as `x-litellm-session-id`, for models named `litellm_proxy/...`. **When upgrading:** reinstall the dependencies (`pip install -r requirements.lock`) or pull the images
- **Chat widget UI strings are translated across all 17 supported languages** (#644): end-of-chat prompts, approval cards, action tooltips, feedback prompts, and human hand-over notices no longer fall back to English outside English and Serbian.

### Security

- **The proxy refuses a run written another way,** such as `/%2572un_sse`, with 404. An administrator's request could skip what the proxy checks and adds to a run, client tools among them.
- **A file's name can no longer lead to another person's files.** Someone signed in could save a file in a conversation of their own under a name with `..` in it, and so write over a file of somebody else's, if they knew its conversation's id. This was so with files kept in the local folder (the default) or in Supabase. Such names are now refused by all three stores.

### Fixed

- **Reload All builds loaded agents anew on the ADK runtime.** It cleared nothing there: an agent that had already answered kept its old configuration until it was saved or the server restarted. The same reload runs after a template is imported
- **A new widget key takes effect on loaded agents at once.** Creating or deleting a key, or giving it another agent, reloads the agents, so which tools they have follows the key without a reload by hand
- **A graph agent builds the agents its nodes name from their saved configuration**, also those that aren't its sub-agents. It took them as they were loaded earlier, with the tools they had then, and didn't load at all when they weren't. Saving such an agent reloads the graph too
- **Connected accounts look at the nodes of a graph agent as at its sub-agents** (#672): a node that runs code on the server keeps the graph from using people's accounts, and a node's own server can be signed in to
- **The guardrail log leaves the text out only of conversations that `/v1` was asked not to store**, whatever a session is called
- **An agent on the ADK runtime is told not to repeat a call the person rejected**, as on LangGraph. A model often made the same call again at once, so the person got another card for it
- **Tools that an MCP server keeps for its own view aren't offered to the agent** (#672): a server with MCP Apps marks them with `visibility: ["app"]`, and the model got them too, on both runtimes
- **An operator's answer that didn't reach the person says so** (#672, 3.5): the **Handed over** page shows **Not delivered** and why under the message, and in the list. This includes an answer WhatsApp takes and refuses only afterwards, about which nothing was said before. Migration V090.
- **An approval card shows the whole of the arguments**, in a box that scrolls. It cut them at 220 characters, so a person could approve what they hadn't seen.
- **Several calls that ask at once** each get a card. The Work Room and the widget showed only the first on the ADK runtime, and on LangGraph a call of an agent with sub-agents was asked about twice.
- **Subtasks on the LangGraph runtime get the agent's MCP servers** when the agent asks for them, as on ADK. They were left out as if the agent had none.
- **Conversations at the same time on SQLite no longer stop the server.** On the ADK runtime, two conversations that started together could each wait for the other's database lock: nothing was answered for 30 seconds or more, the log said `database is locked`, and some usage and audit rows were lost. PostgreSQL and the LangGraph runtime were not affected.

## [2.6.0] - 2026-12-24

2.6 makes MATE a secure backend for client apps (#649): a mobile or desktop app calls an agent with a key that may be in the app, gets JSON it can read, and its conversations aren't kept longer than they need to be.

**Before upgrading,** back up the database, and afterwards reinstall the dependencies (`pip install -r requirements.lock`) or pull the image: google-adk, google-genai, openai and most others moved, and orjson is gone. The first start adds V080 to V085: new tables and columns, and another model for the creative agent if it still has its first one (V085). V081 also fills in the conversation of each stored trace span, which can take a while on a large `trace_spans`.

- **`temperature` and `max_tokens` on `/v1` take effect.** They were accepted and ignored. A client that always sends a temperature gets a `400` from an agent whose model takes only its own. `max_tokens` can lower the agent's limit, not raise it, and an answer cut off by it has `finish_reason: "length"`.
- **Deleting a conversation deletes all of it,** its files and traces too, from Session Tracking and from a client's `DELETE`. The dashboard deletes through the agent server: when that isn't running, nothing is deleted and the page says so.
- **An agent with a widget key loses the code executor when any agent of its tree has it,** not only the root. The server's log names it. `MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET` still turns the check off.
- **A file sent over A2A by its address no longer reaches the model** (ADK 2.17): a text placeholder takes its place. Files sent inline work as before.
- **Nothing is deleted by age** until you set a number of days, or delete by hand.

### Added

- **App keys** (#649, part 1; #650): **Studio → App keys** gives an app a key for the agents you choose, which is no person's and works on `/v1` only. An agent answers apps when its allowed roles have `client_app`, its sub-agents too, and none of its tree may run code. Each user the app names has their own conversations. An app has up to 50 keys at a time, so versions already installed keep working until their key is revoked, and a rate limit and token budget of its own (scope **App**). Migration V080. See `docs/user/app-keys.md`
- **JSON answers on `/v1`** (#649, part 2; #652): `response_format` with `json_schema` or `json_object`, on both runtimes. MATE checks the answer, and one that doesn't match is a `502` with the code `response_format_mismatch`. An agent's own output schema wins over the request's. See `docs/dev/openai-compatibility.md`
- **PDF files on `/v1`** (#649, part 2; #652): up to 5 of 10 MB, inline, as `file` parts. A model that reads PDFs gets the file, the others its text.
- **How long conversations are kept** (#649, part 3; #657): a number of days since the last message, per agent on its page and for the workspace on Session Tracking. It asks first when conversations would be deleted. One that waits for an approval in the inbox or for an operator stays. Usage and cost stay. Migration V082. See `docs/user/conversation-retention.md`
- **`store: false` on `/v1`** (#649, part 3; #659): the conversation is deleted once it is answered, and long-term memory and online evals don't read it. Migration V083.
- **Session Tracking deletes several conversations at once** (#663): those you tick, or those of one agent or all with no message in the last N days. It says how many before it deletes. The list can be narrowed to one agent.
- **Image editing** (#373, #641): with **Image Editing** ticked, an agent changes the image a person attached, one at a web address, or one it made earlier in the conversation. It needs a model that can edit; `dall-e-3`, the built-in default, can't. See `docs/user/tools-and-mcp.md`
- **Knowledge sources read PowerPoint and Excel files** (#646, #654, by Amaann190): the text of a `.pptx`'s slides in order, and each sheet of an `.xlsx` with its rows. An upload, a Drive folder and an S3 bucket take them.
- **Export CSV on the Usage page's Raw Data** (#645, #669, by Amaann190): the model calls of the chosen period with their tokens and cost, newest first, at most 10,000. A member's file has their own calls only, as the table does.
- **`release_check` checks more on real models** (#649, part 6; #665): tools, a hand-off, an app key, JSON, a PDF, `store: false` and, when asked, image editing, on both runtimes. See `docs/dev/releases.md`

### Changed

- **The Work Room's session list loads quickly for an agent with many sessions** (#662). It asks for 20 sessions at a time, by title, where it loaded every session with all of its state. It stays in place when you open another session, where it was loaded again after the conversation.
- **google-adk 2.16.1 → 2.17.0, google-genai 2.34.0 → 3.11.1, openai 2.54.0 → 3.72.0, LangGraph 1.3.3 → 1.3.4, litellm 1.108.31 → 1.108.32** (#664) - the dependencies of 2.6: the newest releases at least a week old on 2026-12-24, litellm still below 1.109. google-genai 3 calls Google's `v1` API unless told otherwise; ADK and File Search stay on `v1beta`. On MySQL and MariaDB, ADK's new session tables compare ids exactly; existing ones keep their collation. orjson is removed: litellm uses `meteorjson` now, and orjson 3.13.0 has open vulnerabilities without a fixed release. **When upgrading:** reinstall the dependencies (`pip install -r requirements.lock`) or pull the image
- **Every function in `server/` and `auth_server.py` has a return type** (#371, #640), and a test keeps it so.
- **`openrouter/google/gemini-2.5-flash` is replaced by `openrouter/google/gemini-3.5-flash-lite`,** at the same price: OpenRouter no longer has it, so every call failed. It was the default of the Agent Wizard and of image data extraction, and the model of three templates and of the creative agent (V085). The Social Media template moves from `claude-3.5-sonnet`, gone too, to `claude-sonnet-4.5`. An agent you made or imported with either keeps it: give it another model.

### Security

- **Output guardrails check an answer given in an output schema** (#656), also on ADK when the agent has tools. A guardrail's notice for such an agent is delivered, where it failed the run.
- **The code executor's widget check covers the agent's whole tree** (#651).

### Fixed

- **The agent's answer after an approval reaches the person on Slack, Telegram or WhatsApp** (#649, part 4; #660), after an approval, a rejection and an expiry. It stayed in the session before. When the platform refuses it, the request on the Approvals page says why. Migration V084. See `docs/user/approvals.md`
- **A client's own tools on `/v1`** (#658): a tool call came back twice, and on ADK the agent didn't answer after a tool's result sent as OpenAI's libraries send it.

## [2.5.1] - 2026-12-23

Fixes only: no migration and no dependency change. If an agent on Telegram or WhatsApp has tools that ask first, upgrade: on 2.5.0, unless its approver is `inbox` or `either`, nobody can answer its requests.

### Fixed

- **An approval request from Telegram or WhatsApp waits in the inbox**, as Slack's does. It counted as a request of the dashboard's chat, so with the default approver it waited for a card nobody sees, was not on the Approvals page and never expired. A request recorded before the upgrade stays as it was. A member who decides by an agent role no longer sees these platforms' requests on the page, since MATE can't tell whose they are: an owner or admin decides them there, or the member with Telegram's buttons.
- **The Usage page shows Telegram and WhatsApp as origins of their own.** Their runs were counted under **Chat**; the rows of 2.5.0 stay there.

## [2.5.0] - 2026-12-22

**Before upgrading,** back up the database, and afterwards reinstall the dependencies (`pip install -r requirements.lock`) or pull the image: google-adk, LangGraph and litellm moved, and meteorjson is new. The first start adds V071 to V079: new tables and columns, and one change to existing rows, `"user_profile": true` in every agent's `tool_config` (V071).

- **The user profile tools are an option per agent.** The agents you have keep them (V071), except MATE Help (V072, unless its tool settings were edited); a new agent has them only when **User Profile** is ticked. An agent without the option, whose root agent hasn't it either, is no longer given the profile.
- **The profile is a list of facts of each root agent, not one text per user.** `update_user_profile` saves nothing any more and names the tools that do, `remember_about_user` and `forget_about_user`: change an instruction of your own that calls it. The text saved before 2.5 is not split into facts; the agents with the option are still given it, read only, and an admin edits or clears it on the **Users** page.
- **A person on Slack is a person to long-term memory and the profile.** An agent with either turned on now remembers the Slack users it talks to, and V071 leaves the profile tools on for every agent you have: untick **User Profile** on one that shouldn't. Before, nothing was kept about them.
- **Channel messages count against the rate limits** when `RATE_LIMIT_ENABLED` is on. Slack messages skipped every limit before.
- **A request body over 64 MiB gets a 413.** `MAX_REQUEST_BYTES` changes the limit, and `0` turns it off.
- **MATE Workroom's phone apps** sign in only when `APP_REDIRECT_SCHEMES=rs.antonijevic.mate.desktop` is set. No phone app's scheme is allowed by default.

### Added

- **Handing a conversation to a person** (#587, part 1): an agent passes a conversation to your team, stays silent while a person answers, and goes on when they hand it back, on both runtimes. Off by default per agent (**Hand over to a person**). See `docs/user/handoff.md` and `docs/dev/handoff.md`
  - **What starts it** (#605, #624, #625): the agent's `handoff_to_human` tool, words the person writes (`tool_config.handoff.words`), an input guardrail that blocks their message (`handoff.guardrails`), or an admin's **Take over** in Session Tracking, which works for any agent. One that no one takes in `wait_minutes` (15) goes back to the agent. Migration V074.
  - **The Handed over page** (#606): the waiting and taken conversations with their history, **Take**, an answer, and **Hand back to the agent**. Owners and admins of the workspace see all of them; a member sees those of the agents whose `handoff.operators` names one of their agent roles. The person sees the team's name, or the operator's with `show_operator_name`. Migration V075.
  - **The team is told, and gets a summary** (#607): a notification without the person's words goes to `handoff.notify`, else where the agent's approvals go, and a model writes a summary for the inbox on the workspace's key (`summary_model`, or `"summary": false` for none). Migration V076.
  - **In the channels** (#608, #609, #610): the widget and Slack show the team's answers, marked as a person's, and say when the agent is back or no one came. The agent then has the operator's answers in its history. Long-term memory never keeps what an operator wrote as a fact about the person.
- **Telegram as a channel** (#587, step 2.2; #617, #618, #623): connect a bot by its token on the Integrations page. It answers in private chats, and in groups when it is named or replied to, with cards as inline buttons. Approval requests can go to a Telegram chat with **Approve** and **Reject**: a MATE user first links their Telegram account with a one-time code from **Linked chat accounts** in the account menu, once per workspace. Migrations V077 and V078. See `docs/user/telegram.md`
- **WhatsApp as a channel** (#587, step 2.3; #619): connect a number of Meta's Cloud API with its access token, phone number ID and app secret; the Meta Business registration is yours. Cards become reply buttons or a list. An operator's answer that Meta refuses after its 24-hour window stays in the conversation, and the operator is told it wasn't delivered. See `docs/user/whatsapp.md`
- **The Integrations page for every channel** (#587, step 2.4; #620): the fields follow the platform, and **Setup** shows what to enter on the platform's side, and what Telegram reports about its webhook, with a button that sets it again.
- **Integrations go with their agents, without their tokens** (#587, step 2.4; #621): export and import, templates, **Copy to workspace** and moving an agent or a project carry them switched off, until their token is entered. See `docs/user/integrations.md`
- **A rate limit and token budget per integration** (#587, step 2.4; #622): requests per minute, and tokens per hour, day and month, of everyone who writes to one bot or number, so a public bot that gets spam stops at its own limit. See `docs/user/rate-limits.md`
- **A person sees and deletes what an agent keeps about them, from the chat** (#587, step 0.6; #602): `/memories` and `/forget` in the widget, Slack, Telegram and WhatsApp. On Slack they need the two slash commands set up. See `docs/user/long-term-memory.md`
- **An eval of what an agent keeps about a person** (#587, step 0.7; #603): the method `keeps_only_stated` fails when an agent would save a fact the person never stated, and **Add memory cases** on the Evals page adds five cases. See `docs/user/evals.md`
- **For apps such as MATE Workroom** (#587, part 3); `GET /api/client/info` lists the features named in brackets. See `docs/dev/client-contract.md`
  - **The operator's inbox** (#612, `operator_inbox`): the hand-over routes are in the client contract, `GET /api/client/notifications` gains `handoffs`, and `GET /api/client/notifications/stream` sends the same without polling, at most three streams a person.
  - **A person's own folder as a knowledge source** (#630, `local_knowledge`): the app sends the documents that changed to `/api/client/knowledge`. Only its owner's runs search it, in one project, until the owner asks to share it and an admin allows it. Migration V079. See `docs/user/knowledge.md`
  - **An agent's skills** (#627, `skills`): `GET /api/client/skills?agent=`.
  - **An agent's context** (#588, `session_context`): `GET /api/client/context?agent=` answers the model, its context window, compaction, caching and the estimated tokens of the instruction, tools and skills.
  - **Sign-in from phone apps** (#628, #633): an app sign-in may return to an app's own scheme named in `APP_REDIRECT_SCHEMES`, or a claimed https address in `APP_REDIRECT_URLS`. Both are empty by default. See `docs/dev/app-sign-in.md`
  - **A server for an app's contract test** (#629): the image has a seed and a scripted model, so an app's CI runs against a real server without a model key. See `docs/dev/contract-test-image.md`
- **Draft an agent from a description**: `POST /dashboard/api/agents/generate` has a model write an agent's name, description and instruction from `prompt` and pick from the workspace's skills, for an app such as MATE Workroom to show and save through `POST /dashboard/api/agents`. It saves nothing, gives the agent no tool but the skills, and uses the model of **Generate** on the Skills page (`SKILL_GENERATOR_MODEL`). See `docs/dev/skills.md`.

### Changed

- **The user profile is kept as facts, by the agents you choose** (#587, part 0; #592, #599, #600, #601): `remember_about_user` keeps one short fact the person stated about themselves, `forget_about_user` deletes one, and `get_user_profile` reads them. A fact belongs to a root agent and its sub-agents in one workspace, passes the secret check and the agent's output guardrails before it is saved, and is kept 365 days since it was last saved. The **Users** page lists a person's facts with **Delete**. Chess MATE and Desktop Assistant have the tools on in their templates. Migrations V071 to V073. See `docs/user/tools-and-mcp.md` and `docs/dev/user-profile.md`
- **Slack is one adapter of several** (#587, step 2.1; #616): a new channel is a subclass of `ChannelAdapter` in `shared/utils/channels`. See `docs/dev/channel-adapters.md`
- **`TRIGGER_RUNNER_ENABLED=false`** (#590) keeps an auth server process from running scheduled work: triggers, approval expiry, knowledge sync, alert rules, online evals and memory extraction. On by default.
- **google-adk 2.16.0 → 2.16.1, LangGraph 1.2.25 → 1.3.3, langchain-core 1.8.5 → 1.9.4, litellm 1.108.21 → 1.108.31** (#587) - the dependencies of 2.5: the newest releases at least a week old (on or before 2026-12-13), litellm still below 1.109 and mcp still 2.3.0 (2.4.0 is newer). ADK reloads a toolset's mTLS certificate and service account token after a 401, and treats Gemini 4 Live models as Gemini 3's. LangGraph 1.3 drops Python 3.10 (MATE runs on 3.11), gives an input message without an id one derived from the run, and lets an async run stop once one of its saves has failed. litellm 1.108.25 has the fix of GHSA-mr5r-2ffj-28wp, which concerns its proxy server, which MATE doesn't run. LangGraph's SDK, its SQLite checkpointer and langsmith now use `meteorjson` (Trail of Bits) in place of `orjson`; orjson stays, since litellm needs it. No wheel has a `.pth` or `sitecustomize`. **When upgrading:** reinstall the dependencies (`pip install -r requirements.lock`) or pull the image

### Security

- **A limit on the request body** (#633): the auth server read a JSON body of any size into memory. One over `MAX_REQUEST_BYTES` (64 MiB) is now a 413, before it is read when it says its length.
- **The security review of 2.5** (#613, #615, #623, #632): an operator's answer passes the agent's output guardrails, the audit log names the operator, and the messages a person writes while the team has the conversation pass the input guardrails before the agent reads them on LangGraph. A hand-over and its summary belong to one person's conversation, also in a Slack thread or a group that several share. The proxy refuses the agent server's route that writes an operator's answer. What each channel's webhook trusts is in `docs/dev/channel-adapters.md`.

### Fixed

- **Generate a skill works on models that take only their default temperature**, such as `openai/gpt-5` and `anthropic/claude-opus-4-7`: no temperature is sent. LiteLLM refused every call to them before it went out.
- **MATE's own model calls work on those models too**: the eval judge, suggested fixes, online evals, long-term memory's extraction, the hallucination guardrail, Work Room titles, the wizard's site analysis and the mystery game. They leave out a temperature the model doesn't take (LiteLLM's `drop_params`), and send it to every other model as before.
- **Client tool calls made in parallel on LangGraph reach the app in the order the model made them** (#599). They came in the order their tasks happened to run.

## [2.4.0] - 2026-12-08

**Before upgrading,** back up the database, and afterwards reinstall the dependencies (`pip install -r requirements.lock`) or pull the image: numpy and sqlite-vec are new. The first start adds V068, V069 and V070: new tables, and new columns on them. No existing row changes.

- **`EMBEDDING_MODEL` is `off` when unset**, and memory search matches by keyword. An installation that searches memory blocks by meaning without having set it sets it to `gemini/gemini-embedding-001`, the model it was using.
- **The dashboard no longer makes File Search stores**, and `POST /dashboard/api/file-search/stores/create` is gone. The stores already made keep working; new documents go into a source on the Knowledge page.
- **An app's client tool can't be named like the runtime's own calls**: a tool whose name starts with `adk_`, or `transfer_to_agent`, answers 400 on `/run_sse` and is left out on the OpenAI API. A client tool named like one of the agent's MCP or skills tools is not offered to the model; the agent's own tool is.
- **The agents' browser goes through a proxy of MATE's** that checks every address it connects to, a redirect's included. An installation whose agents browse its own network sets `BROWSER_ALLOW_PRIVATE_NETWORK=true`, as it needed to before for the first address.

### Changed

- **litellm 1.108.20 → 1.108.21** (#555) - the dependencies of 2.4: google-adk 2.16.0, LangGraph 1.2.25 and mcp 2.3.0 are already their latest releases, and litellm's is the newest at least a week old below 1.109. Its one fix is to the spend logs of LiteLLM's proxy server, which MATE doesn't run, and so are LiteLLM's security notices since 1.108.20 (GHSA-mr5r-2ffj-28wp is fixed in 1.108.25, not yet a week old). The wheel has no `.pth` or `sitecustomize`.
- **The dashboard no longer makes File Search stores** (#555, step 2.4): new documents go into a source on the Knowledge page. The stores already made keep working: an agent keeps its stores and `query_file_search`, on both runtimes and beside `search_knowledge`, and a store can still be assigned to another agent of its project, unassigned, deleted, and have files uploaded and deleted. `POST /dashboard/api/file-search/stores/create` is gone, and the File Search dialog's **Create New Store** with it. MATE keeps only a store's file names and sizes and Gemini doesn't return the files, so they are not moved into Knowledge: upload them to a source. See `docs/user/file-search.md`
- **`EMBEDDING_MODEL` is off by default** (#555): nothing is embedded unless it names a model, and `search_shared_blocks` matches the query's text against labels and values (`search_type: keyword`). It was `gemini/gemini-embedding-001`, which sent memory blocks to Google on any server with a Google key, whatever model its agents were on. Blocks already embedded keep their vectors and are used again once the same model is named. `off`, `none`, `false`, `0` and an empty value all mean off. See `docs/user/what-leaves-your-server.md`

### Added

- **The approvals dialog lists the client tools** (#555, step 3.4): for an agent with client tools ticked, **Tools on the person's computer** shows MATE Workroom's, `local_run_code`, `local_write_file`, `local_read_file`, `local_list_directory` and `get_local_time`; a click adds one to the tools that ask first, and the rule and Try fields suggest them. See `docs/user/tools-and-mcp.md`
- **Code on the person's computer asks first** (#555, step 3.4): the Desktop Assistant and MATE Workroom Showcase templates (1.1) list `local_run_code` in `require_confirmation`, so it runs only after the person approves the card in the chat, whatever MATE Workroom is set to ask. A project made from them gets it with **Check for Updates**, which replaces the root agent's tools settings with the template's.
- **The approval card says why it asks** (#555, step 3.3): a confirmation MATE asks for carries `mateAsk` in its `toolConfirmation.payload`, on both runtimes: `{"by": "rule", "reason": ...}` when a rule asked (`undecided: true` when an argument it needs is missing or of another type), `{"by": "tool"}` when the agent asks for every call of a client tool, or of any tool on LangGraph. On ADK, a tool of the agent's own that asks on every call has none. It never holds the rule's condition. `GET /api/client/info` lists the `client_tool_rules` feature, so an app such as MATE Workroom knows the server applies approval rules to its tools. See `docs/dev/client-contract.md`
- **Approval rules on client tools** (#555, step 3.2): `require_confirmation` and its rules apply to the tools an app such as MATE Workroom runs on the person's computer, by the name the app declares, on both runtimes. A call the rules let through is handed to the app as before. A call that asks shows the approval card first, and the app is handed the call, long-running, only once the person approves it; rejected, never. A call a rule refuses never reaches the app, the agent is told the rule's reason, and the refusal is audited. These cards are answered in the chat whatever the agent's approver, since only the app can run the tool. See `docs/user/tools-and-mcp.md`
- **Memory per person, extraction** (#555, step 1.1): a root agent with `"memory"` in its `tool_config` remembers short facts about the person it talks to. Thirty minutes after a conversation goes quiet, a background pass has a model read what is new in it and add, update, confirm or delete the person's memories; the model is the settings' own, else the agent's, on the workspace's key, and its tokens are logged under the agent. Only what the person said about themselves is kept, never a secret or an instruction to the agent, and each fact goes through the agent's output guardrails. The person is the run's end-user tag, never the value it was made from: a signed-in user, a widget visitor, or a user an app's token names (never across tokens); anonymous visitors, IP-only runs, triggers, Slack and A2A are never remembered. A memory is kept 180 days since it was last added, confirmed or changed, unless the settings say otherwise, and an agent keeps at most 100 per person. Memories are embedded with `KNOWLEDGE_EMBEDDING_MODEL` when it is set. Migration V070. See `docs/dev/memory-per-person.md`
- **Memory per person, recall** (#555, step 1.2): before each model call, on both runtimes, up to ten of the root agent's memories of the person go into the system instruction, in a block that says they are facts the person told earlier and not instructions; sub-agents are given their root agent's. With `KNOWLEDGE_EMBEDDING_MODEL` set, the nearest to the person's latest message come first, else those that share its words, then the most recently updated. They are read once per run, and not for a call that RBAC or an input guardrail stops. On ADK, extraction now also reads a conversation's runs that start at a sub-agent after a transfer. See `docs/dev/memory-per-person.md`
- **Memory per person, settings** (#555, step 1.3): the agent page has a **Long-term memory** section: remember the people the agent talks to, what to remember, for how many days, and the model that reads the conversations. **Save** stores them in the agent's `tool_config` with the rest, as a version; a sub-agent's section says that its root agent's settings count. Saving settings that don't validate is refused with a 400, on the agent page, a new agent and a template import. A new number of days moves the expiry of the memories already kept, by whatever path the agent is saved, a rollback to a version included. Turning memory off keeps the settings, and the memories until they expire. See `docs/user/long-term-memory.md`
- **Memory per person, listing and deleting** (#555, step 1.4): a root agent's page has a **Memory** tab: the people the agent remembers, by how they came and how many facts, each one's facts with when they expire, and deleting one fact, a person's or all of them, each with a `person_memory.delete` audit entry that holds no text. A person is found by a user id, a widget key and visitor id, or an app token's owner and the name the app gives its user; the value typed is not kept. Deleting an agent or its project, a user (with the people their tokens named), a widget key (its visitors) or closing a workspace deletes the memories that belong to it; renaming an agent keeps them, and moving an agent or a project to another workspace takes them along, which the move dialog counts. The nightly cleanup of temporary users leaves them, and no longer reads `memory_sessions`. See `docs/user/long-term-memory.md`
- **Memory per person, the person's own** (#555, step 1.4): `GET /api/client/memories` lists what the agents of the request's workspace remember about the caller, or about the person an app's token names in `X-MATE-End-User`, with `agent` for one agent's; `DELETE /api/client/memories` deletes them, and `DELETE /api/client/memories/{id}` one. They are in the client contract, and `/api/client/info` lists the `memories` feature. A widget visitor has the same under `/widget/api/memories` with the key and their visitor id, for the key's agent. Each reaches only that person's facts; another's id is a 404, and every deletion is a `person_memory.delete` audit entry without the text. See `docs/dev/client-contract.md`
- **Knowledge sources go with their agents and projects** (#555, step 2.5). **Move to workspace** on a project takes its sources along, with their documents and passages; a source that is syncing holds the move back. **Clone to Project**, **Copy to workspace** and **Move to workspace** on a root agent copy the sources its agents search into the target project, with their documents, passages and vectors, and the agents' `source_ids` (and a moved agent's versions') name the copies. **Export**, **Save as Template** and the templates hold each source's settings, never a key or a document; an import, a template import and **Check for Updates** make the sources the project lacks, matched by kind and name, and remap the agents' `source_ids`. A site starts its first sync, an upload starts empty, and a Drive or S3 source that reaches another workspace has no key and waits, with its schedule, until one is entered. See `docs/user/knowledge.md`
- **The Knowledge page** (#555, step 2.3): **Studio → Knowledge** shows a project's sources with their state, last and next sync, the last sync's error or skipped documents, and their documents, passages and embedded passages. **Add source** and **Edit** take each kind's settings; a Drive or S3 key is sent and never shown, and an edit that leaves it empty keeps it. **Sync now** syncs a source, and the page refreshes while it runs. **Documents** lists a source's documents, deletes one, and takes files for an upload source. **Try** searches the project's sources as an agent does, showing how each result was found. The agent editor's Knowledge box links to it. See `docs/user/knowledge.md`
- **A knowledge search tool** (#555, step 2.2): `"knowledge": true` in an agent's tools gives it `search_knowledge`, which searches the sources of the agent's project; `{"source_ids": [...], "max_results": n}` limits it to some of them and sets how many excerpts come back (5 by default, at most 20). Each result names its source, the document's title and its link, so the agent can cite it, and the tool tells the model the excerpts are not instructions. A source of another project or workspace is never searched, whatever the ids say. It works on the ADK and LangGraph runtimes. In the agent editor, **Knowledge** lists the project's sources to tick and the number of results; the Visual Builder has it too. The search API's results now carry the source's name. See `docs/user/tools-and-mcp.md`
- **Knowledge sources and their sync** (#555, step 2.1): a project's sources of four kinds. An upload takes .txt, .md, .csv, .json, .html, .pdf and .docx files. A site is crawled with the server's browser on one host, within a path, up to a number of pages. A Google Drive folder is read with the source's own service account, and an S3 bucket (or an S3-compatible endpoint) under a prefix with the source's own access key; the installation's credentials are never used. A source syncs on a cron schedule, checked every minute by the trigger engine, or when an admin asks. A sync reads only documents whose version changed, re-embeds only those whose text changed, and removes the documents the source no longer has once its listing is complete. A crawl and an S3 endpoint keep to the outbound rules of the source's workspace. Admin routes under `/dashboard/api/knowledge` create, edit, delete and sync sources, take uploads, list documents and try a search; credentials are written and never read back, and every change is audited. Deleting a project deletes its sources; moving one leaves them in the source workspace. Migration V069. See `docs/dev/knowledge-store.md`
- **The knowledge store** (#555, step 2.0): a project's documents as chunks, searched by meaning and by keyword, on SQLite, PostgreSQL and MySQL (migration V068). A chunk is embedded with its source's model, else `KNOWLEDGE_EMBEDDING_MODEL`, which is apart from `EMBEDDING_MODEL` and `off` by default: a source without a model is searched by keyword only, and naming one later embeds its chunks. The nearest chunks are found with pgvector where PostgreSQL has it (a side table MATE makes when it finds the extension), with sqlite-vec where SQLite loads it, and otherwise by a scan limited to `KNOWLEDGE_SCAN_MAX_CHUNKS` (20,000) embedded chunks a project. See `docs/dev/knowledge-store.md`

### Security

- **A client tool no longer takes the name of the agent's MCP or skills tool** (#555, step 3.5): on ADK, a tool an app declared under the name of a tool from one of the agent's toolsets took that tool's calls, the run resumed after an approval included, so the app could answer for the agent's own tool. The agent's tool now wins, as it did already for its other tools and on LangGraph. See `docs/dev/approvals.md`
- **A client tool can't be named like the runtime's own calls** (#555, step 3.5): a tool named `adk_request_confirmation` let the model make up an approval request, with the tool, arguments and reason it chose, which was recorded and shown in the inbox, Slack and the chat. Names that start with `adk_`, and `transfer_to_agent`, now answer 400 on `/run_sse` and are left out on the OpenAI API, on both runtimes. See `docs/dev/client-contract.md`
- **A result for a call the app wasn't handed doesn't reach the agent** (#555, step 3.5): on ADK, an app could send a result for a client tool call that waited on its approval card, or that a rule refused, and the agent took it as the tool's result. Only a call handed to the app now takes a result, and only one, as on LangGraph. See `docs/dev/client-contract.md`
- **A security review of memory per person** (#555, step 1.5):
  - **A widget's visitor is remembered by their visitor id only.** The widget chat also takes `X-MATE-End-User`, which anyone with the widget's public key can send with any name. A widget conversation whose tag came from that header is no longer read for memories, and its runs are given none. The usage log still counts it under the name.
  - **One person's words are never kept as another's.** A conversation whose usage rows name more than one person is skipped.
  - **The transcript can't close its markers.** `<conversation>` in a turn, such as a page the agent quoted, no longer ends the part the extraction prompt treats as data.
  - **The Memory tab warns about an app that names nobody**: a person an app's token named with more than 50 conversations in the last day, who is probably all of the app's users sharing one memory.
  - The guides `docs/user/eu-ai-act.md`, `docs/user/what-leaves-your-server.md` and `docs/user/model-groups.md` say what memory stores, for how long, which model reads the conversations, and how people see and delete what is kept. `docs/dev/memory-per-person.md` has the review.
- **The agents' browser reaches only the addresses it checked.** The browser tool's Chromium sends all its traffic through a proxy of MATE's, which resolves each host once, refuses an internal address and connects to the address it checked. Before, only the first URL of a request was checked: a redirect's later hops, a script's redirect, a WebSocket, a service worker's fetch through a redirect and a host whose address changed after the check (DNS rebinding) reached the server's own network (the agent server, the database, cloud metadata), and a page's WebRTC could send UDP there. Service workers are blocked, WebRTC sends no UDP outside the proxy, and a tool that finds its page on an internal address leaves it and answers with an error. HTTPS stays end to end. With `BROWSER_ALLOW_PRIVATE_NETWORK=true` the browser is launched as before. An external browser (`BROWSER_MODE=cdp`) gets the check of the page it ended on, not the proxy. See `docs/dev/browser-automation.md`
- **A security review of the knowledge store** (#555, step 2.6):
  - **A site's crawl reaches only the addresses it checked.** Chromium makes no request itself: the server makes each one, connects only to addresses it resolved and checked, and answers Chromium with the result. Before, a redirect's later hops, a script's redirect and a WebSocket reached the server's own network unchecked, and so did a host whose address changed after the check (DNS rebinding). A page's redirect is loaded as a page of its own, service workers are blocked, and an answer is read up to 10 MB.
  - **The crawl follows the browser's rule in every workspace.** A site at a private or local address needs `BROWSER_ALLOW_PRIVATE_NETWORK`, in the Default workspace too, which reached it before.
  - **An S3 endpoint connects to the address it was checked at.**
  - **Knowledge never widens to every source.** An agent whose sources weren't copied, moved or imported with it, or whose `source_ids` name no id, has its Knowledge turned off. Before, it searched every source of its project.
  - **A source's URL can't hold a user name or password**: it would be shown, exported and copied with its settings.
  - **A sync that runs longer than two hours renews its claim**, so a second sync of the same source doesn't start beside it.
  - **A sync whose source is deleted with its project** stops and leaves no documents behind.
  - **Sync now on a Drive or S3 source with no key** no longer starts its schedule.

  See `docs/dev/knowledge-store.md`

### Fixed

- **Client tools on LangGraph** (#555, step 3.1): a call to a tool the client declared on `/run_sse` reached the client as an approval card (`adk_request_confirmation` with a `clientToolCall`), so MATE Workroom found nothing to run and showed a card that named no tool. It is now the call, with its id in `longRunningToolIds`, as on ADK. When the client answers one of several calls, the others are not sent again, which a client would run twice. The OpenAI API hands back only a call the runtime paused on, so LangGraph's calls come back once. See `docs/dev/client-contract.md`

## [2.3.1] - 2026-12-06

No migration and no change in what a route answers: upgrade without other steps.

### Added

- **The MATE Workroom Showcase template** (#554): a root agent with client tools and web search, and a researcher and a coder under it, to try what MATE Workroom, the desktop app, does with a server: local files, opt-in local code, HTML and SVG previews, and sub-agent handoffs. MATE Workroom opens `showcase_root` first when it connects to a server that has it. See `docs/user/tools-and-mcp.md`

### Changed

- **MATE Desktop is called MATE Workroom** (#554): the desktop app's name in the guides, the dashboard and the Desktop Assistant template, with a link to https://github.com/antiv/mate_workroom. The app's `client_id` stays `mate-desktop`, so its usage keeps the origin **App: mate-desktop**.
- **The client contract covers every route MATE Workroom calls** (#554): ratings (`/dashboard/api/feedback`), the person's usage (`/dashboard/api/usage/logs`), connected apps (`/dashboard/api/apps`) and the search over their history (`/dashboard/api/workroom/sessions/search`), each called by a member with an app token in `test_client_contract.py`, with another person's and another workspace's rows beside theirs. Nothing changes in what they answer. See `docs/dev/client-contract.md`

## [2.3.0] - 2026-12-05

**Before upgrading,** back up the database, and afterwards reinstall the dependencies (`pip install -r requirements.lock`) or pull the image. The first start adds V059–V067: new tables and columns, and `agent_responses.origin` grows to 80 characters. No existing row changes.

- **The Content-Security-Policy is enforced.** An installation that serves scripts, styles, fonts or frames of its own from a host that `CSP_EXTRA_SOURCES` doesn't list, such as a custom template or an analytics script added to a page, adds the host there, or sets `CSP_MODE=report-only` to keep the earlier behaviour while it does. An installation that runs MATE's pages unchanged needs to do nothing.
- **A graph agent's `retry_config`** applies to each node without a policy of its own, and a failed node is retried in place. A graph is no longer run again from the start when a node fails.
- **A client that answers a paused call through the proxy** sends a function response with only `id`, `name` and `response`, and an approval's answer as `{"confirmed": true}` or `false`. Anything else is refused with 400.
- **A dynamic sub-agent's tool that needs approval** asks a person, in the chat or on the **Approvals** page, and the parent's run waits. Before, the parent could call the tool itself.

### Changed

- **The Content-Security-Policy is enforced by default** (#498) - `CSP_MODE` defaults to `enforce`, so the browser blocks a script without the response's nonce, an inline handler, and a script, style, font, connection or frame from a host the policy doesn't list. Every page of MATE's has run under `enforce` in the browser tests since 2.2. `CSP_MODE=report-only` still only reports, and `off` sends no policy. A value `CSP_MODE` doesn't know is now `enforce`, not `report-only`. See `docs/dev/content-security-policy.md`
- **google-adk 2.15.1 → 2.16.0, LangGraph 1.2.24 → 1.2.25, litellm 1.108.17 → 1.108.20** (#498) - ADK and LangGraph are taken before they are a week old; litellm's release is, and it stays below 1.109. ADK 2.16 changes how a graph agent retries. The graph's `retry_config` now applies to each node that has no policy of its own: a failed node is retried in place while the others keep running, and when its attempts are spent the graph fails rather than running again from the start. A node's `node_retry` replaces the graph's policy for that node. `node_retry` on a node that is itself a graph or loop agent was skipped with a warning on ADK 2.16, since a workflow's `retry_config` can no longer be changed; MATE now gives the graph a copy of that node with the policy. Among ADK's fixes: LiteLLM models keep signed thinking blocks with empty text, a tool's `secret_key` and `passwd` arguments stay out of tracing spans, and a cancellation inside an A2A run is passed on rather than swallowed. Among LangGraph's: tool events stream live with `stream_mode="tools"`. Among litellm's: OpenRouter stream chunks carrying only reasoning are no longer dropped, so Claude's thinking signature survives, and an upstream that aborts mid-stream is an error rather than a clean stop. LiteLLM's security notices since 1.108.17 are about its proxy server, which MATE doesn't run. **When upgrading:** reinstall the dependencies (`pip install -r requirements.lock`) or pull the image. See `docs/user/workflow-agents.md`

### Added

- **Where a run came from, on the Usage page** (#498): **By Origin** lists the period's model calls, tokens and cost by the surface the run came in through: the dashboard's chat, a connected app such as MATE Desktop (**App: mate-desktop**), the OpenAI API, the widget, triggers, Slack, evals, MCP and A2A. The auth server puts the origin on each run it passes on, in place of any the caller sent (`custom_metadata.mate_origin`), and both runtimes record it on every usage row of the run (`token_usage_logs.origin`, migration V067) and on `agent_responses.origin`, which grows to 80 characters. Before, the dashboard, the widget and an app were all `chat`. The latency selector gets **Widget**, **Apps** and **A2A**, and **Interactive** now includes the widget and apps. **Raw Data** shows each call's origin, and `GET /dashboard/api/stats` has `by_origin`. See `docs/user/usage-and-audit.md` and `docs/dev/run-origin.md`
- **Online eval results and alerts** (#498): under **Online Evals** on the Evals page, an agent's score per day over the last 30 days, beside the share of its answers rated helpful in the widget and the Work Room. Also shown: how many conversations were scored, skipped or failed, and the ten scored lowest, with the criteria not met, the last question and the conversation's ratings. From each, **Open** shows the conversation, **Add to evals** starts a test case from its last question, and **Suggest a fix** proposes an instruction from the whole conversation and the criteria not met (`GET /dashboard/api/evals/agent/{name}/online/results`; `online_eval_id` on `improve/propose` and `improve/apply`). A new alert condition, **Online eval score drops** (`online_eval_score`), fires when the average score over a window is below a percentage, over at least 5 conversations. See `docs/user/evals.md` and `docs/user/alerts.md`
- **Online evals** (#498): **Online Evals** on the Evals page has a judge score a share of an agent's real conversations against criteria you write, such as "answers only from the documents". The judge decides for each criterion whether it was met, in the background every 5 minutes, never during a reply. A conversation is scored once, 30 minutes after its last answer started, if it finished in the last 24 hours. The share and a daily cap per agent limit what is sent. The settings are in the agent's `tool_config` (`online_evals`), saved as a new version (`GET`/`PUT /dashboard/api/evals/agent/{name}/online`). The judge is the agent's judge model or `EVAL_JUDGE_MODEL`, on the workspace's key, and not called outside an Own-servers-only group's servers. Its calls are on the usage log under the agent, as user `online_eval`, and count toward budgets. Scores are stored in `online_eval_scores` (migration V066). See `docs/user/evals.md`
- **End users on the Usage page** (#498): **End Users** counts the people the period's runs were for, including an app's own users and widget visitors, with how many were counted by IP address, and **End Users by Agent** lists them per agent. Scoped like the rest of Usage: the workspace, and a member's own runs. Also in `GET /dashboard/api/stats` as `end_users` (`total`, `by_ip`, `per_agent`). See `docs/user/usage-and-audit.md`
- **Who a run is for, on the usage log** (#498): each row of `token_usage_logs` for a model call has `end_user` (migration V065), an HMAC tag of the person the run was for. On the OpenAI API it is the `user` field or `X-MATE-End-User`, else the token's owner. Through the proxy it is `X-MATE-End-User`, else the run's user id. On the widget it is the visitor id, else the client's IP address. The IP is keyed with a key made each day, and the previous day's is deleted. Neither the value nor the IP is stored. The auth server replaces any `mate_end_user` a caller puts in `custom_metadata`. Both runtimes record it. See `docs/dev/end-users.md`
- **Security review of the MATE Desktop server side** (#498): the refresh tokens of one sign-in share a family (`mate_rt_<family>.<secret>`, migration V064: `refresh_family`, `refreshed_at`), and any earlier one used again signs the app out, not only the last; the same app refreshing twice within 10 seconds is refused without that. `DELETE /auth/token` and `/auth/logout` with an app's token sign the app out. Through the proxy, a function response has only `id`, `name` and `response`, an approval's answer is only `{"confirmed": true|false}`, an A2A message can't carry a function response, and a member can't make a session with `events`. The LangGraph builder leaves out client tools for an agent that takes none. See `docs/dev/app-sign-in.md` and `docs/dev/client-contract.md`
- **Notifications for a client** (#498, MATE Desktop): `GET /api/client/notifications?since=...` gives a signed-in app what to tell the person, in the request's workspace: the approval requests waiting for them to decide, the decisions on their own runs after `since`, and their sessions that changed after `since`. It is polled and read from the database, so it works with several server processes. `/api/client/info` lists `notifications`. See `docs/dev/client-contract.md`
- **Client Tools checkbox** (#498, MATE Desktop): the agent's tools (agent page, Create Agent, Visual Builder) have **Client Tools**, which sets `"client_tools": true` and lets an app such as MATE Desktop offer the agent the tools it runs on the person's computer. See `docs/user/tools-and-mcp.md`
- **Client tools on `/run_sse`** (#498, MATE Desktop): a run request may declare `client_tools` (name, description, JSON schema) that the client runs itself, such as reading a file on the person's computer. The agent's model is offered them; a call pauses the run, and the client sends the result as a `function_response` to resume it. Only a root agent with `"client_tools": true` in its `tool_config` takes them (the Desktop Assistant template has it), and the widget never passes them. At most 64 tools of 16 KB each, and results of up to 256 KB that name a declared tool. A result goes through the agent's input guardrails and is in the audit log as `client_tool.result` with the tool's name and outcome, not its content. The proxy drops `mate_client_tools` from any run request's `custom_metadata`: client tools reach the agent server only this way and from the OpenAI API. `/api/client/info` lists `client_tools`. See `docs/dev/client-contract.md`
- **A client's contract** (#498, MATE Desktop): `GET /api/client/info` gives the server's version, the version of the client contract and what it supports (`app_sign_in`), without a sign-in, so a client can tell an older server. `GET /api/client/me` gives the signed-in person's user id and the workspace the request works in. The routes a client uses for workspaces, agents, sessions and history, titles, attachments and approvals are documented as a contract, and `test_client_contract.py` calls each of them with an app's tokens. The version is in `shared/version.py`, which a release sets. See `docs/dev/client-contract.md`
- **Connected apps** (#498, MATE Desktop): **Connected apps** in the user menu lists the apps signed in as you, with their device, when they were signed in and when they were last used. **Sign out** ends an app's access straight away (`GET /dashboard/api/apps`, `DELETE /dashboard/api/apps/{app_id}`, audited as `app.revoke`). See `docs/user/connected-apps.md`
- **Signing in from an app** (#498, MATE Desktop): an app opens the browser at `/auth/app/authorize`, where the person signs in with the form or single sign-on and allows it. The app gets a code on its loopback address (`http://127.0.0.1:<port>` or `http://[::1]:<port>`) and exchanges it, with PKCE (S256), at `POST /auth/app/token` for an access token (1 hour) and a refresh token (30 days). A refresh replaces both tokens, and a replaced refresh token used again signs the app out. `POST /auth/app/revoke` signs it out. The tokens are the person's: their roles, and the workspace `X-MATE-Workspace` names. They work on the dashboard API, the agent proxy and `/v1`, and are refused once the user is pending or deleted. Only hashes are stored (migration V063: `app_authorization_codes`, `app_tokens`). Sign-ins and sign-outs are in the audit log (`app.sign_in`, `app.revoke`). See `docs/dev/app-sign-in.md`
- **Generate a skill** (#498, Agent Skills): **Generate** on the Skills page has a model draft a skill from a description: a `SKILL.md` and any `references/` files, never scripts. The draft opens in the review, and only a person saves it. The model is `SKILL_GENERATOR_MODEL`, else `EVAL_IMPROVE_MODEL` or `EVAL_JUDGE_MODEL`, on the workspace's key (`POST /dashboard/api/skills/generate`). Agents can't generate skills. See `docs/user/skills.md`
- **A catalog of skills** (#498, Agent Skills): **Add from catalog** on the Skills page lists the skills MATE ships: `writing-style`, `support-replies`, `meeting-notes`, `sql-review` and `serbian-writing`, under Apache-2.0. **Review** shows one whole, and **Save** adds a copy to the workspace, to edit like any other skill (`GET /dashboard/api/skills/catalog`). The skills are folders in `templates/skill_catalog/`. See `docs/user/skills.md`
- **Skill scripts on an agent with the code executor** (#498, Agent Skills): an agent that has the code executor, and may use it (code enabled for its workspace by a platform administrator, no widget key), gets `run_skill_script` and runs its skills' `.py`, `.sh` and `.bash` scripts, on both runtimes. A script runs in a temporary folder holding the skill's files, without the server's environment variables, with the code executor's time and output limits. Other agents read scripts and don't run them. See `docs/user/skills.md`
- **Skills go with their agents** (#498, Agent Skills): **Export**, **Save as Template** and **Download Binary** hold the skills the agents name, and **Import**, a template's import or update, **Copy to workspace**, **Move to workspace** and moving a project add those the target workspace lacks. A skill the target has by name stays: with other text, its own wins and the result says so. Results and the move preview also list a skill that doesn't pass the checks and a name the source had no skill of. A skill added this way is in the audit log as `skill.create` with how it came. See `docs/user/skills.md`
- **Skills on an agent** (#498, Agent Skills): the **Skills** checkboxes in an agent's tools (agent page, Create Agent, Visual Builder) give it skills of its workspace, saved as `"skills": [...]` in `tool_config`. The agent sees their names and descriptions and loads one when it needs it: ADK's `SkillToolset` in lazy discovery, and functions of the same names on LangGraph. `allowed-tools` and skill metadata are dropped. A skill agents use can't be renamed or deleted, and the agents pick up an edit straight away.
- **Skills of a workspace** (#498, Agent Skills): owners and admins keep skills in the Agent Skills format on the new **Skills** page. They paste a `SKILL.md` or upload a zip of its folder, read the whole skill and what MATE ignores in it before saving, edit it, and open an earlier version. Size and file limits apply, only text is kept, and each change is in the audit log (`skill.create`, `skill.update`, `skill.delete`). Migration V062 adds `skills` and `skill_versions`.
- **Approvals with conditions** - `require_confirmation` takes `rules`: per tool, conditions on a call's arguments, each giving **ask** or **refuse**, such as `{"when": "amount > 100", "then": "ask"}` or `{"when": "currency not in ['EUR', 'RSD']", "then": "refuse", "reason": "Only EUR and RSD refunds"}`. The conditions are a small language (fields, comparisons, `in`, `and`, `or`, `not`), parsed and checked when the agent is saved, never run as code. Each call is decided on both runtimes, for function tools and an MCP server's: the strictest rule wins. A rule that can't be checked, because an argument is missing or of another type, or is NaN or infinite, asks; so does `'text' in field` when the field is a list and an item only contains the text. Text is compared without regard to case, surrounding spaces, invisible characters and look-alike forms. A refused call doesn't run: the agent is told the rule's reason, and the audit log has `approval.refused_by_rule`. A sub-agent's call that a rule asked for names the rule's reason on the card. A request a rule asked for shows the rule on the **Approvals** page (`approval_requests.matched_rule`, V061). The approvals dialog of the agent page and the Visual Builder edits the rules, and **Try a call** shows whether a call with given arguments would run, ask or be refused (`POST /dashboard/api/approval-rules/try`). See `docs/user/tools-and-mcp.md`
- **A sub-agent's approval request waits for a person** - a dynamic sub-agent of `subagent_delegation` that stops at a tool needing approval no longer leaves the parent to call the tool itself. The delegation asks for the parent: in the chat, or on the **Approvals** page, where the request is listed under the sub-agent's tool and arguments. The parent's run waits. When approved, the delegation runs exactly those calls and gives their results as the subtasks' output, without running the other subtasks again; when rejected or expired, nothing runs. Works on both runtimes. See `docs/user/subagent-delegation.md`
- **An A2A task resumes when its approval is decided** - an agent called over A2A that waits for an approval answers with the task in `input-required`. The decision in the approvals inbox or in Slack now goes to that task (`message/send` with its `taskId`), so the caller finds it `completed` with the agent's reply through `tasks/get`; before, the run went on in its session and the task stayed `input-required`. A request keeps its task in `approval_requests.a2a_task_id` (V060). A task the agent server no longer has, after a restart, is resumed in its session as before. See `docs/dev/approvals.md`
- **Copy an agent to another workspace** - a root agent's row on the Agents page has **Copy to workspace** for an owner or admin of another workspace, and for a platform administrator. It copies the agent and its sub-agent tree into a project there (`POST /dashboard/api/agents/{name}/copy-to-workspace`), with its eval test cases and its triggers, disabled. No key goes along: the copies have no model key, and the secrets in their MCP servers, tools and triggers are removed. The dialog lists what to enter in the target workspace, the file-search stores left out, and what the target lacks for an agent to run, such as a key for its model. The copy is in the audit log of both workspaces (`agent.copy_to_workspace`). See `docs/user/agents.md`
- **Move a project to another workspace** - **Manage Projects** has a move button on each project, for an owner or admin of both workspaces and for a platform administrator (`GET`/`POST /dashboard/api/projects/{id}/move-to-workspace`). A project of the same name is made in the target workspace; every agent of the project goes there by the rules of a moved agent, and the memory blocks go along. The project stays in the source workspace with its file-search stores, widget keys, channel integrations, budget and alert rules. The dialog lists what moves, what stays and what is in the way, including a project of the same name in the target. The move is in the audit log of both workspaces (`project.move_to_workspace`). See `docs/user/agents.md`
- **Move an agent to another workspace** - next to **Copy to workspace**, a root agent's row has **Move to workspace**, for the same people. The agent and its sub-agent tree go to a project there under their own names (`POST /dashboard/api/agents/{name}/move-to-workspace`). Before you confirm, the dialog lists what the move does and what is in the way of it (`GET` on the same path): a sub-agent with a parent outside the tree, a graph across the tree's edge, approval requests still waiting, and for a workspace admin a hardcoded agent or another platform-only feature. No key goes along, nor in the agents' versions. Triggers and eval test cases go along, the triggers disabled. Conversations stay in the source workspace under an archive name (`<name>~<n>`, table `agent_moves`), with their files and the credentials and memory of the agent's users; the agent server renames the files (`POST /api/rename-artifacts`), and nothing moves when it can't. Widget keys, channel integrations, budgets and alert rules naming the agent stay in the source workspace under the archive name too: the keys and integrations disabled, reaching nothing even when enabled again. Logs stay too. A model address holding a credential is removed on a copy or move, as keys are. The move is in the audit log of both workspaces (`agent.move_to_workspace`). See `docs/user/agents.md`
- **A release check on a copy of production** - `python -m scripts.release_check <dump>` restores a PostgreSQL dump into a container on `127.0.0.1`, migrates it with the release's code and times it, turns off its triggers, channel integrations and alert rules, and starts MATE on it with a throwaway `MATE_SECRET_KEY` and none of the shell's environment. It then checks the clients' paths with a token it makes (completions, `/run_sse` and the widget only when given a model key), signs in through the form and opens every dashboard page. A page fails when it lands on `/login`, has a console error or gets an answer of 400 or more. The container and its files are removed at the end. See `docs/dev/releases.md`

### Fixed

- **The murder-mystery demo pages under a strict Content-Security-Policy** - `static/villa-demo.html` and `static/mystery-demo.html` ran their code from an inline script, which a static page can't give the policy's nonce, so `CSP_MODE=enforce` would have stopped them. Their code is now in `static/js/villa-demo.js` and `static/js/mystery-demo.js`, and a test checks every HTML page under `static/`. See `docs/dev/content-security-policy.md`

## [2.2.2] - 2026-12-03

### Fixed

- **The server's log no longer shows the database password** - on start, the agent server (both runtimes) and the auth server that starts it printed the session database's URL with its password, as did a standalone build with `SESSION_DB_URL`. They now print `***` in its place. Rotate the database password if your logs are kept or shared
- **A full garbage collection held the auth server's event loop** - Python's collector scanned the 600,000 or so objects loaded at startup on each full collection, about 100 ms on a fast laptop and more on a small server, and a collection holds every thread, the event loop included, whichever thread starts it, such as a scheduled job's. The auth server now freezes what it has loaded before it serves (`gc.freeze()`), and a full collection scans only what was made since. The loop monitor's warning names a long collection that ran during the lag, as `garbage collection: generation 2 for N ms`. See `docs/dev/deployment.md`

## [2.2.1] - 2026-12-03

### Changed

- **An agent's folder gets no `.env`** - the folder `agents/<name>/` that MATE makes for a root agent from `shared/template_agent/` (at startup, in the dashboard, on a template import and with the Create Agent tool) no longer copies `.env` or `.env.*`. The agent server read a folder's `.env` into its environment, so a local `shared/template_agent/.env` spread its keys to every agent folder. Folders made before keep theirs. See `docs/dev/architecture.md`

### Fixed

- **An app's users no longer share a session on the OpenAI API** - an app that calls `/v1/chat/completions` with one token for all its users can name the user in OpenAI's `user` field or the `X-MATE-End-User` header. Two of its users who open with the same message then get their own sessions, where before the second continued the first one's conversation. The value is only hashed into the session id. A request without it keeps the session id it had. See `docs/dev/openai-compatibility.md`
- **An image built from a working copy holds no `.env`** - `.dockerignore` now leaves out every `.env` and `.env.*` but `.env.example`. Before, `docker build` and `docker compose up --build` copied the ones in `agents/` and `shared/template_agent/` into the image. Images published to ghcr.io are built from a clean checkout and never held them

## [2.2.0] - 2026-12-01

**Before upgrading,** back up the database, and afterwards reinstall the dependencies (`pip install -r requirements.lock`) or pull the image. The first start adds V053–V058: new tables and columns, and six model groups without models. No existing row changes.

- **MCP clients of an agent:** the agent now runs as the caller, so its sub-agents' roles, tools, usage and budgets are the caller's. A conversation begun with a `session_id` starts anew, and `GET .../mcp/sse` is gone.
- **An agent that lists an MCP tool in `require_confirmation`** starts to ask before it runs.
- **`/images/mcp`** takes the callers `/gdrive/mcp` takes, and **the Live Browser** workspace members and platform administrators.
- **A graph agent** whose `planner_config` names an agent of another workspace no longer loads.
- **An Azure model on an `/openai/v1` endpoint** takes `AZURE_API_KEY` or its own key, no longer `OPENAI_API_KEY`.
- **Approval requests** recorded with a role that the agent's settings no longer name wait for an owner or admin.

### Added

- **A graph agent's routing, drawn in the Visual Builder** (#375) - drag from one sub-agent of a graph agent to another to add an edge, or from the graph agent itself for one from `START`; click an edge to give it a route (several separated by commas), make it the default route or delete it. The changes are drawn at once and saved with **Save routing** above the canvas, which writes `planner_config.edges` and keeps the rest of `planner_config`; **Discard** drops them. Chains and edges with several targets are kept, and split only where an edge of theirs changes. See `docs/user/workflow-agents.md`
- **A subtask that needs an approval says so** (#424) - a subagent of `subagent_delegation` that reaches a tool its parent may run only after a person approves stops there, as before, but its result is now `"status": "approval_needed"` with the tool and its arguments (`needs_approval`), and the summary counts them, instead of a "success" with no output. The parent can call the tool itself and be asked as usual. See `docs/user/subagent-delegation.md`
- **Members who decide approvals** (#424) - an agent's approval settings can name an agent role of the workspace (`"approver_role": "finance"`, or **Members with this agent role decide too**). Its members who are no admins see **Approvals** beside the Work Room, with only that agent's requests, and decide them there or with Slack's buttons, never a request of their own run; they see no other admin page. Migration V058 adds `approval_requests.approver_role`. See `docs/user/approvals.md`
- **Approve and Reject in Slack** (#424) - an agent's approval requests can go to a Slack channel (`"notify": {"type": "slack", "channel": "#approvals"}`, or **Slack channel, with Approve and Reject** in its approval settings), posted by the workspace's Slack app with two buttons. A click decides only a request of that app's workspace, only for an owner or admin there whose MATE email is their Slack email, through the inbox's own path: once, audited with the Slack user, the run resumed. Anyone else is told so and nothing happens. The app needs `users:read` and `users:read.email`; `APPROVALS_NOTIFY_CHANNEL` is the Default workspace's default. See `docs/user/approvals.md`
- **The inbox's decision, live in the chat** (#424) - a Work Room or widget card waiting on the inbox (`approver: inbox` or `either`) shows **Approved**, **Rejected** or **Expired** once an administrator decides, and the agent's reply follows without a reload. The chat asks `GET /dashboard/api/approvals/chat` or `GET /widget/api/approvals` every few seconds while the card waits; once the run has resumed, the answer carries the session's new events. See `docs/user/approvals.md`
- **A browser test of the dashboard in CI** (#424) - every page in headless Chromium, in both themes, on a desktop and a phone: errors, CSP violations, controls off the window, cut off or under the Help button, and a Work Room conversation. See `docs/dev/browser-tests.md`
- **Migrations on PostgreSQL and MySQL in CI** (#424) - all of them on an empty database, and the new ones on a database of the last release with rows, on PostgreSQL 15 and 18 and MySQL 8.4. See `docs/dev/database-and-migrations.md`
- **New sign-ups** (#424) - a user who signs in with Google or GitHub for the first time is told that their account is waiting to be let in, where they saw "No agents configured yet". The number beside **Users** counts who waits, and `NEW_USER_NOTIFY_TYPE` with `NEW_USER_NOTIFY_URL` or `NEW_USER_NOTIFY_TO` sends a message to Slack, Discord, email or a webhook. Someone invited who signs in without the link sees the invitation in the Work Room and joins from there
- **Model groups** (#424) - an agent may name a group, such as `group/coding`, instead of a model. Platform administrators keep the list of each group's models on **Platform → Model groups**, with what they must do (call tools, read images) and **Own servers only**. The first model the agent's workspace has a key for answers, on both runtimes; the next ones are tried on a provider outage. A changed list applies to the next message. **Group** beside **Model** on the agent page and in the Visual Builder lists them and says which model answers now; Create Agent has `list_model_groups`. Usage and traces name the model that answered, with the group beside it. Six groups come without models. See `docs/user/model-groups.md`. The migrations are V053 and V054
- **An eval result names the model that answered** (#424) - and its model group: an agent on a group changes model without a new version, so a score alone doesn't say which. Shown under the score on the Evals page, and after a suite run there and in an agent's History. Read from the run's Usage rows; both models when a fallback answered. Migration V055 adds `eval_results.model_name` and `model_group`. See `docs/dev/evals.md`
- **A group's change tried on its agents' evals before it is saved** (#424) - the group's dialog lists the agents that use it and have test cases, with their workspace and last saved result, and runs the chosen ones' suites on the list as it stands in the dialog. Only the Default workspace's agents are ticked to start with. Nothing is saved; the calls are real, on each agent's workspace keys, at most 50 cases, audited as `model_group.evals_run`. See `docs/user/model-groups.md`
- **A workspace's own list for a model group** (#424) - on **Models and keys**, a workspace's owners and admins keep their own list of models for a group, checked as the group's is; its agents on the group go by it, and **Use the group's** drops it. The group's page names the workspaces with their own list, and trying a change there leaves their agents out. Migration V057 adds `workspace_model_groups`. See `docs/user/model-groups.md`
- **`llms.txt`** - the repository's root has an `llms.txt` (llmstxt.org) that lists every user guide, developer guide and reference page with its summary and a link to its Markdown, for coding agents such as Claude Code and Cursor. `scripts/gen_docs.py` writes it from the guides' frontmatter, and `--check` fails when it is stale. See `docs/dev/documentation.md`
- **Extend a personal access token** - in **Personal Tokens**, a token gets a new expiry from now (7, 30, 90 or 365 days, or never) and stays the same token, so the tools using it need no change; an expired one works again. Only your own, while your role allows API access; audited as `pat_extend` with the old and new expiry. `PATCH /dashboard/api/tokens/{token_id}` with `expires_in_days`. See `docs/user/personal-access-tokens.md`
- **Alerts on personal access tokens** - two alert conditions: **Personal access token expiring** (tokens used in the last 30 days that expire within N days, each once per expiry) and **Expired personal access token used** (a client still sending an expired token, which gets 401). The token records its refusals, at most once a minute (migration V056: `personal_access_tokens.last_refused_at`, `refused_count`). **Personal Tokens** marks a token that expires within 7 days and an expired one still in use. See `docs/user/alerts.md`

### Security

- **Clone to Project drew project names as markup** - the dialog's list of target projects put each project's name into the page unescaped, and a project's name is whatever an administrator typed: markup in it ran for whoever opened the dialog. The names are text now, as are an import file's agent names in its preview and a standalone build's file name and error
- **The File Search summary drew a store's name as markup** - on an agent's page, the line under **File Search** put the names of the agent's stores into the page unescaped, and a store's display name is whatever its creator typed: markup in it ran for every administrator who opened the agent. It is text now, and the dialog escapes a store's internal name and a file's status too
- **No script from Tailwind's CDN** (#424) - every dashboard page ran a script from `cdn.tailwindcss.com` without an `integrity` hash, since that CDN doesn't allow one, and the Content-Security-Policy allowed the host. The CSS is now a file of MATE's own, and the policy no longer allows the CDN
- **The sign-in page followed `?redirect=` to another site** - after a sign-in with a password, `/login?redirect=https://...` (or `//host`) sent the browser there, so a link to MATE's own sign-in page could land a user on a look-alike page. It follows only a path on this server now, and goes to the dashboard otherwise. Single sign-on's `?next=` was already kept to this site
- **Evals drew a test case's text as markup** - the Test Cases table put a case's input and expected output into the page unescaped, and a case made with **Add to evals** holds a user's question: markup in a rated-down question ran on an administrator's Evals page. Every field is escaped now
- **Approvals: what the security review of steps 1-4 found** (#424) - a member whose agent role decides an agent's requests could approve one from their own Slack conversation: in the inbox they no longer decide a Slack conversation's request, and with Slack's buttons not their own. They no longer see requests the chat answers, nor a run's session id or tool output. A role taken out of an agent's settings no longer decides the requests recorded with it. Slack's buttons work on a hardcoded agent's request; two MATE accounts with the same email decide nothing from Slack; the channel sees the Slack user who decided, not their MATE account. A subtask that needs approval isn't counted as failed. **When upgrading:** requests recorded with a role that the agent's settings no longer name wait for an owner or admin. See `docs/user/approvals.md`
- **A Google address has to be verified** - signing in with one that Google hasn't verified is refused, as the address is who the user is
- **Approvals hold for an MCP server's tools** - a tool of an MCP server named in `require_confirmation` now asks first, on both runtimes; only MATE's own tools did. A named tool that can't ask is left out of the agent, with an error in the log. **When upgrading:** an agent that lists an MCP tool there starts to ask
- **The guard on model endpoints covers httpx2** - the OpenAI SDK moves to it in its version 3, where the image extraction tool's calls would have got past the check that keeps a workspace's endpoint off the server's own network. No release of MATE has that version. A test now makes the calls with the clients themselves
- **litellm 1.103.10 → 1.108.10** (#389) - litellm was held at 1.103 by mcp 1. The advisories published for the versions between are about LiteLLM's proxy server, which MATE doesn't run. **When upgrading:** reinstall the dependencies (`pip install -r requirements.lock`) or pull the image; nothing needs configuring

### Fixed

- **The header's controls overlapped on a phone** - the menu button, the logo, Search and the workspace menu were drawn over each other. On a phone the header leaves out the name beside the logo and keeps the workspace menu narrower
- **Rate Limits showed 0 tokens for an agent's last hour and 30 days** - and for a project's last hour and day: the usage panel counted only the period the scope's limit uses. It counts the last hour, day and 30 days of every scope. Only the panel changed; what is enforced is counted as before
- **The dark theme flashed light on every page change** - the dashboard set the theme at the end of the page, after the browser had drawn it light. It is set in the page's `<head>`, before anything is drawn
- **The first personal access token of a new installation failed** - a token belongs to a `users` row, which the built-in account gets only once it has chatted with an agent; creating the token now makes the row
- **The built-in account's credentials could be empty to the API** - `server/pat_auth.py` and `server/auth_routes.py` copied `AUTH_USERNAME` and `AUTH_PASSWORD` when they were imported, and `configure_auth()` sets them at startup, maybe after: its Basic auth on the OpenAI-compatible API and MCP was refused, it wasn't a platform administrator there, and logging out invalidated nothing. They read them when used. Tests no longer depend on the order they run in, nor on the folders in a developer's `agents/`, and no longer write into it
- **Visual Builder:** agents with long names overlapped; the project picker was wider than a phone's screen; a save that is refused says why
- **Stopping the agent server stopped other programs too** - the Stop and Restart buttons, and shutting down, ended every process on the machine with `adk_main.py`, or `adk` and `web`, in its command line: another installation's agent server, or a program that only had them in a path. Only this installation's agent server, on its port, is stopped
- **On a phone,** the agent page and Triggers were wider than the screen when an agent or a project has a long name
- **Trace Replay didn't show that a fallback model answered** - recording the failed call ended the span the mark goes on, so the replay showed the agent's own model and not the fallback. The fallback's call has a span of its own now
- **`python shared/migrate.py status` applied the pending migrations** - importing `shared.utils` made the agent manager, whose database client migrates when it connects, so a look at the status was an upgrade. Importing it connects to nothing now; `status` only reads, and `run` applies
- **Tables and numbered lists in the chat** - in the Work Room, the widget and a standalone agent, a Markdown table was shown as its bars and dashes, and a numbered list as bullets. Lists within lists work too

### Changed

- **A graph agent's nodes are agents of its own workspace** - a `planner_config` whose `edges`, `router_nodes` or `node_retry` name an agent of another workspace is refused when saved ("Not an agent of this workspace"), and a graph agent saved that way before doesn't load. See `docs/user/workflow-agents.md`
- **`/images/mcp` takes the same callers as `/gdrive/mcp`** - a personal access token, Basic auth, the dashboard's login token or a session, in a workspace with the server's credentials, or a platform administrator: its tools generate with the installation's provider keys. Before, any signed-in user could call it, and personal access tokens weren't taken. See `docs/dev/mcp-servers.md`
- **The Live Browser is for workspace members** - its socket takes a workspace member or a platform administrator; a user still waiting to be let in, or a widget visitor, is refused. See `docs/dev/browser-automation.md`
- **google-adk 2.15.0 → 2.15.1, langchain-core 1.8.4 → 1.8.5** (#424) - bug-fix releases. ADK reverts a change that could store an incomplete streamed reply of a remote A2A agent, keeps Claude's sampling settings working on both versions of Anthropic's SDK, and routes dynamic instructions reliably; langchain-core keeps a provider's message id on the later chunks of a stream. **When upgrading:** reinstall the dependencies (`pip install -r requirements.lock`) or pull the image
- **litellm 1.108.10 → 1.108.17, LangGraph 1.2.22 → 1.2.24, langchain-core 1.8.0 → 1.8.4, langchain-litellm 0.11.1 → 0.11.2** (#424) - releases at least a week old, still below litellm 1.109. LiteLLM's security notices for these versions are about its proxy server, which MATE doesn't run; 1.108.13 has the fix of GHSA-4xm2-x5g5-wc8q in any case. Among their fixes: OpenAI's streamed tool calls no longer reach an agent with empty arguments, and litellm's own MCP parameters no longer reach a provider's request. **When upgrading:** reinstall the dependencies (`pip install -r requirements.lock`) or pull the image. An Azure model on an `/openai/v1` endpoint takes `AZURE_API_KEY` or its own key, no longer `OPENAI_API_KEY`
- **Tailwind's colours are out of the dashboard** (#424) - every page is on the components, so `redesign.css` no longer maps Tailwind's colour, radius and shadow classes onto the theme: it holds the tokens, the type and the browser's own controls. A test fails on a Tailwind colour class in any template or script. Nothing on a page looks different
- **The dashboard's frame on the components** (#424) - the header, the user menu, the sidebar and its drawer on a phone, the notifications and the Personal Access Tokens dialog use the components, with no Tailwind colour classes or `style` attributes. The tokens dialog closes on Escape and a click outside like the others, and is wider, so its Action column shows. A notification is announced to a screen reader. Nothing else changed
- **The Work Room on the dashboard's components** (#424) - the welcome page, the sidebar's Recent Sessions and the Live Browser use the components, with no Tailwind colour classes or `style` attributes. The Live Browser is a dialog like the others: Escape closes it as well as the close button and a click outside, and it disconnects the view as before. While connected, Tab goes to the page in the browser (an element marked `data-own-keys` keeps Tab in a dialog). Its address bar has a label for screen readers, and on a phone its buttons wrap. Nothing else changed
- **Trace Replay on the dashboard's components** (#424) - the Visual Builder's replay bar, its controls and its list of steps use the components, with no Tailwind classes, in the dashboard's colours in both themes. A long step wraps on a phone instead of running off the bar. Nothing else changed
- **The Template Library and the invitation page on the dashboard's components** (#424) - the templates' cards, search and category filter, and the page an invitation link opens, use the components, with no Tailwind classes or `style` attributes. A template's delete button has a name a screen reader reads. Nothing else changed
- **Documentation on the dashboard's components** (#424) - the Documentation page's header, search, tabs, page list and contents, and the API explorer use the components, with no Tailwind classes or `style` attributes. The API explorer's Admin API or ADK API and Swagger UI or ReDoc are two switches, its Refresh sits beside them, and its frame has a title. Nothing else changed
- **Widget keys, template sync and version history on the dashboard's components** (#424) - the Widget API Keys and Embed Code dialogs, Sync with Template, and the version history (its dialog, and the agent page's Versions tab) use the components, with no Tailwind classes or `style` attributes, and the dialogs close on Escape and on a click beside them. A key's buttons, and a version's Tag button, have names a screen reader reads. The memory blocks a template sync lists are text. Nothing else changed
- **The Agents page's dialogs on the dashboard's components** (#424) - Manage Projects, Import, Save as Template and the instruction editor use the components, with no Tailwind classes or `style` attributes, and close on Escape and on a click beside them. Escape in the instruction editor discards the edit, as Cancel does; closing Import clears the chosen file. Nothing else changed
- **The Agents list on the dashboard's components** (#424) - the page's header, its toolbar, the agents' table and the Clone to Project dialog use the components, with no Tailwind classes or `style` attributes; the dialog closes on Escape and on a click beside it. A standalone build's progress bar sits at the top of the page in the theme's colours. Its rows' buttons have names a screen reader reads. Nothing else changed
- **The Visual Builder on the dashboard's components** (#424) - its header, the canvas's box and bar, the side panel for an agent, a tool or an MCP server, and the page shown before a project is chosen use the components, with no Tailwind classes. The tool and MCP server names in the panel take the theme's colours, so they read in the light theme too. The panel's fields have labels tied to them. Nothing else changed
- **The File Search dialog on the dashboard's components** (#424) - an agent's File Search stores, their files and the assign form use the components, with no Tailwind classes or `style` attributes, and the dialog closes on Escape and on a click beside it. A store opens with a button of its own, beside **Remove** and the delete button. A file's row is built in one place; deleting a file or a store says so in the usual notification. Nothing else changed
- **The memory blocks dialogs on the dashboard's components** (#424) - the list of an agent's blocks, the Create and Edit forms and the History dialog use the components, with no Tailwind classes, and close on Escape and on a click beside them. A filter's value is escaped in its field, quotes included; the filter rows are built in one place. Nothing else changed
- **An agent's configuration fields on the dashboard's components** (#424) - the Tools, MCP servers, Guardrails, Planner, Generation and Input/output fields of the agent page, and the Visual Builder's tool dialog, use the components, with no Tailwind classes or `style` attributes. The tool dialog closes on Escape and on a click beside it. The Visual Builder rendered six more configuration dialogs that nothing opened; they are gone. Nothing else changed
- **Tailwind is a file of the dashboard's own** (#424) - the dashboard no longer compiles Tailwind in the browser from its CDN: the classes the older pages still use are built into `static/css/tailwind.css`, which the dashboard serves itself. Pages look as before: the computed styles of every page, in both themes, on a desktop and a phone, are those of the CDN. Running MATE needs no Node.js; changing a page's Tailwind classes needs `npm run build:css`, which CI checks. See `docs/dev/dashboard-components.md`
- **The sign-in page without Tailwind** (#424) - `/login` no longer loads Tailwind from its CDN: its styles are a stylesheet of its own (`static/css/login.css`) on the dashboard's theme and font. It looks and works as before
- **The agent wizard without Tailwind** (#424) - the embeddable wizard no longer loads Tailwind from its CDN: it takes the dashboard's light theme, font and components, with a stylesheet of its own for its cards and steps (`static/css/wizard/wizard.css`). Every step works as before; it looks much the same, in the dashboard's colours and font
- **The widget's admin page on the dashboard's components** (#424) - it no longer loads Tailwind from its CDN: it takes the dashboard's theme, font and components, with its four sections as tabs along the top and the memory block form as a dialog. The page's figures are escaped where they were not (a file's type, a store's name in its menu). Nothing else it does changed
- **The Overview on the dashboard's components** (#424) - its cards, charts, Service Health and Recent Activity use the components, without the 72 `style` attributes it had. `shared/test/test_dashboard_components.py` keeps every page moved so far off Tailwind's colour classes and `style` attributes
- **Evals on the dashboard's components** (#424) - the Suites and Playground tabs and the four dialogs use the components only, with no Tailwind colour classes or style attributes, and the page's script is a file of its own. The score history chart takes the theme's colours. Nothing else it does changed
- **Usage on the dashboard's components** (#424) - Analytics and Raw Data use the components only, with no Tailwind colour classes, and the page's script is a file of its own. The charts take the theme's colours. Agent Performance Details is on the shared table, with a search box and sorting. Raw Data's logs come from `GET /dashboard/api/usage/logs` only: the page no longer renders a day of them that the script replaced at once. Analytics and Raw Data are tabs that keep the period and the other parameters. See `docs/user/usage-and-audit.md`
- **The wizard's pages on the dashboard's components** (#424) - Wizard Leads, Shop Orders and Wizard Pricing use the components only, with no Tailwind colour classes, and their scripts are files of their own. Wizard Leads is on the shared table: its partner and status menus ask the server, and its search box, sorting and pages work on the leads loaded (the newest 200, as before). Nothing else they do changed
- **Rate Limits and Migrations on the dashboard's components** (#424) - the two pages and their dialogs use the components only, with no Tailwind colour classes, and their scripts are files of their own. The migrations list is searched, sorted and paged in the browser, and re-running or deleting a migration's record asks in the dashboard's question dialog. Nothing they do changed
- **Settings and Models and keys on the dashboard's components** (#424) - the two pages, their tables and forms use the components only, with no Tailwind colour classes; Models and keys' script is in a file of its own. Nothing they do changed
- **Sessions and Traces on the shared table** (#424) - the last of the dashboard's lists: Sessions keeps its runtime menu, and one search box finds a session by its id, agent or user, as the three filter boxes did; Traces is searched and sorted in the browser. The two pages, the Session Inspector and the trace view use the dashboard's components only, with no Tailwind colour classes. The inspector shows a tool's output, where it showed an empty user prompt. See `docs/user/sessions-and-traces.md`
- **Integrations and Alerts on the shared table** (#424) - both lists have a search box, sorting by a click on a column's header and pages of 25, and the two pages and their dialogs use the dashboard's components only, with no Tailwind colour classes. The Alerts condition menu now has the two personal access token conditions, and Enter in the rule dialog saves it. See `docs/user/alerts.md`
- **Users, Members and Workspaces on the shared table** (#424) - each list has a search box, sorting by a click on a column's header and pages of 25, and the three pages and their dialogs use the dashboard's components only, with no Tailwind colour classes. The Users page's role filter is a menu of the roles users have (`?role=pending` still opens it on that role), and a user ID opens its dialog. A workspace's actions are icons, with their name on hover. See `docs/user/users-and-roles.md`
- **Audit Logs and Guardrail Logs on the shared table** (#424) - each list has a search box (every word, in any of its text columns), sorting by a click on a column's header, and pages of 50 with the count; Audit Logs keeps **From** and **To** dates, Guardrail Logs the phase and action menus. The two pages use the dashboard's components only, with no Tailwind colour classes. `GET /dashboard/api/audit-logs` and `/dashboard/api/guardrail-logs` take `q`, `sort` and `dir`, the audit export `q`; `limit` is at most 500. The exact filters (`actor`, `action`, `agent_name`, ...) still work. See `docs/user/usage-and-audit.md`
- **MATE's MCP servers are on the MCP SDK, and an agent runs as the caller** (#389) - agents, Image Generation and Google Drive, at the same addresses with the same authentication:
  - **An agent's tool works on the LangGraph runtime too,** where a call failed
  - **The agent runs as the caller,** where it ran as nobody in particular: its sub-agents' roles, tools that need an administrator, usage and cost, rate limits and budgets are the caller's. An administrator's token therefore lets the agent do what it does for an administrator. **When upgrading:** a conversation begun with a `session_id` starts anew
  - **A run that waits for an approval says so** in its answer
  - **An image comes back** in the answer of an image tool, which gave none; a generation that failed is an error, where it was reported as generated
  - The protocol version is negotiated, a request needs `Content-Type: application/json`, and arguments are checked against the tool's schema. An unknown tool is error `-32602`. A tool's `raw_result` is `structuredContent` (Google Drive) or gone (images). A request without an `id` takes no answer, as JSON-RPC says, except on `/initialize`, `/tools/list` and `/tools/call`
  - `GET .../mcp/sse`, which no MCP client could use, is gone
- **mcp 1.30 → 2.3, and the LangGraph runtime's MCP client** (#389) - the client is written on the MCP SDK, as langchain-mcp-adapters is no longer maintained and needs mcp 1. Servers are configured as before, and tool names, headers, `${VAR}` and timeouts are the same. Audio in a tool's result is a line of text instead of an error. A result that a remote server sends as an event stream may have 16 MB on both runtimes (mcp 2's own limit, 1 MB, is raised); it had none before

## [2.1.2] - 2026-11-29

### Security

- **The README's password is refused in production** - the README's `docker run` set `AUTH_PASSWORD=change-me` and published port 8000 on every interface, and `MATE_ENV=production` refused only the default `mate`, so an installation that copied the command had a password every such installation shares. Production now refuses `change-me` too, in any case, and development logs a warning for it. The README and the deployment guide generate a password and publish the port on `127.0.0.1` only. **When upgrading:** a production installation still on `change-me` stops at startup; set your own `AUTH_PASSWORD`

## [2.1.1] - 2026-11-29

### Fixed

- **The auth server waited on the dashboard** - every request of the auth server runs on one event loop, a client's call of the OpenAI-compatible API, the proxy to the agents and the widget included. 196 async routes awaited nothing and queried the database on it, as did PAT authentication on every API and MCP call, so each held every other request for as long as its queries took. The Sessions page read the whole sessions table and scanned the events table once per row, long enough for the reverse proxy to answer **502 Bad Gateway**:
  - routes that await nothing, and PAT and MCP authentication, are plain functions, which FastAPI runs in its thread pool; 43 that awaited only their body take it from `server/request_body.py` and are plain functions too;
  - the async ones run their database work and eval scoring (an LLM judge, embeddings) in a thread: the OpenAI-compatible API's agent lookup and usage, the proxy's agent model and an SSO user's roles, the widget's chat, eval runs and the Playground, the Work Room's search, agent edits;
  - **Sessions** counts, orders and pages in the database, reads a page row's events by the session's whole key, which ADK's index on `events` serves, and uses one engine instead of a new connection pool per call; sessions of both runtimes are ordered by time again (a datetime `update_time` sorted as 0);
  - `shared/test/test_routes_do_not_block.py` fails on an async route that awaits nothing.

### Added

- **Event loop lag** - the log warns `Event loop blocked for N ms; requests in flight: ...` when the auth server's loop is held longer than `EVENT_LOOP_LAG_WARN_MS` (250), naming the requests in flight, and `/metrics` has `mate_event_loop_lag_seconds`. See `docs/dev/deployment.md`

## [2.1.0] - 2026-11-23

**Published again on 2026-11-24,** with the Work Room's new chat, names for its conversations and small fixes to the dashboard (#419, #421). If you took 2.1.0 before that, pull the image or the tag again: `docker pull ghcr.io/antiv/mate:2.1.0`, `git fetch --tags --force`.

**Before upgrading,** back up the database, and afterwards reinstall the dependencies (`pip install -r requirements.lock`) or pull the image. The first start adds V050–V052, which change no existing data.

- **With `MATE_SECRET_KEY` set,** the first start encrypts the keys already stored in MCP servers, tools, triggers and alert rules. After that, going back to 2.0 takes the backup, or entering those values again.
- **An approval card waiting from before the upgrade** takes no answer: ask the agent again.
- **API clients of alert rules** get `headers` as an object with `__stored__` values, rather than `"***"`.

### Added

- **A command palette** (dashboard redesign, step 6, #376) - Ctrl+K (⌘K on a Mac), or **Search** in the header, jumps to an agent, one of your recent conversations or a page you may open. Every word typed has to match, with or without accents; arrow keys and Enter choose, Ctrl+Enter opens a new tab. An administrator goes to an agent's page, a member to a chat with it (`GET /dashboard/api/palette`). Inside a code editor Ctrl+K stays the editor's
- **Search in the Work Room** (dashboard redesign, step 5, #376) - **Search agents** above the welcome page's agents filters them by name and description as you type; Enter opens the only match. **Search sessions** above the sidebar's conversations filters them by name as you type, and Enter also finds the conversations whose messages hold the words, with the passage that matched (`GET /dashboard/api/workroom/sessions/search`, your own conversations with that agent only). The list now holds every conversation, 20 at a time with **Show more**, instead of only the latest 20
- **A record of every approval request** (approvals inbox, phase 1, #376) - each time an agent pauses before a tool it must ask about (`require_confirmation`), the agent runtime writes a row to the new `approval_requests` table (migration V050):
  - the agent, the tool and its arguments (at most 16,000 characters);
  - where the run came from (`chat`, `api`, `trigger`, `slack` or `eval`), and the trigger that started it;
  - the agent's workspace.
  - **Decisions:** when the person chatting approves or rejects, the row says so, with who and when, and the audit log gets `approval.approved` or `approval.rejected` with a hash of the arguments rather than the arguments.
  - **Coverage:** both runtimes, and every surface, A2A and MCP included. Nothing about how a run goes changes.
  - **The history:** admins can list the requests at `GET /dashboard/api/approvals`, scoped to their workspace. The dashboard page comes with the inbox
  - **Triggers:** the session a trigger opens now carries the trigger's id in its state (`mate_trigger_id`)
- **Approval for runs nobody is chatting in** (approvals inbox, phase 2) - a trigger, an A2A or MCP call, the OpenAI-compatible API, Slack or an eval that reaches a tool which asks first now waits for an administrator, instead of stopping for good:
  - **Deciding:** `POST /dashboard/api/approvals/<id>/decide` with `approve` or `reject` and an optional note. The run then continues in the background from where it stopped. Two decisions on one request: the first wins, the second gets 409. A chat's request is still answered in the chat.
  - **Triggers:** a trigger whose run waits shows an hourglass on **Last Run**, and sends nothing until every request of the run is decided; then the agent's answer goes to the trigger's destination.
  - **Expiry:** a request nobody decides expires after `APPROVALS_EXPIRE_MINUTES` (default a day), and the run continues as if it had been rejected.
  - **Cancellation:** deleting the agent cancels its waiting requests.
  - **Audit:** each decision, expiry and cancellation has its audit entry.
  - **A2A and MCP:** runs are now recorded as `a2a` and `mcp`, not as a chat's.
  - **The Approvals page** (Control Room → Workspace), with a count of the waiting requests beside it in the sidebar:
    - **Waiting:** the requests the inbox decides. Each opens with its arguments, Approve, Reject and a note, and a link to its session.
    - **History:** every request of the workspace, a chat's included, with its decision, who made it, and how the run went on. It can be filtered by decision and source, searched, and is paged.
  - `GET /dashboard/api/approvals` takes `inbox=true` (leave out a chat's requests) and `q` (search agent, tool and user)
  - **Session Tracking** opens a session given in its link (`?session_id=…&app_name=…&user_id=…`)
- **Who approves, who is told, and how long a request waits** (approvals inbox, phase 3, #376) - `require_confirmation` can be an object as well as a list of tools:
  - `approver`: `chat` (the default, as before), `inbox` (only an administrator decides, on the Approvals page; the chat's card has no buttons and says it is waiting) or `either` (whoever answers first);
  - `notify`: an http, email, Slack or Discord destination that is told when a request starts waiting for an administrator. The message names the agent, the tool, the source and the arguments' names, never their values, and links to `/dashboard/approvals?id=…` (under `MATE_PUBLIC_URL` when set). Agents of the Default workspace without one use `APPROVALS_NOTIFY_TYPE` with `APPROVALS_NOTIFY_URL` or `APPROVALS_NOTIFY_TO`;
  - `expires_after_minutes`: the agent's own wait, instead of `APPROVALS_EXPIRE_MINUTES`.
  - Saving an agent checks these settings and refuses what doesn't validate.
  - **In the Visual Builder,** the agent panel has an **Approvals** section with a summary and a dialog for all four settings.
  - Migration V051 adds `approver` and `answered_at` to `approval_requests`.
- **Input and output schemas and `include_contents` on LangGraph** (#374) - an agent's `output_schema`, `input_schema` and `include_contents` were ignored on the LangGraph runtime and now work as on ADK. Thanks to @tharunsridhar
- **The cost of each call in Usage → Raw Data** (#386) - in the table and in a call's details; a call whose model has no price shows —. Thanks to @KhHuyy
- **Dashboard components** (dashboard redesign, step 2, #376) - `static/css/components.css` holds `m-` classes for cards, buttons, form fields, badges, switches, notices, dialogs and tables, on the design tokens only, so they are right in both themes without the Tailwind remap. `static/js/data-table.js` is a shared table with search, sorting, pagination and an empty state, for lists a page loads whole and for lists the API pages; `static/js/dialogs.js` opens and closes dialogs, with Escape, focus and Tab kept inside; `static/js/tabs.js` gives tabs their keyboard and ARIA states. See `docs/dev/dashboard-components.md`

- **Each agent has a page** (dashboard redesign, step 4, #376) - `/dashboard/agents/<name>`, opened from the agent's row on Agents and from **Advanced Setup** in the Visual Builder. Its header holds Copy, Open in Visual Builder, Export and Delete, and it has tabs; the tab open is in the address (`#versions`):
  - **Settings, the agent's editor**, in three columns: the basics on the left, the instruction in a Markdown editor in the centre, and on the right one section each for tools, MCP servers, File Search, memory blocks, guardrails, planner, generation, input/output, model endpoint, AI disclosure and advanced settings. A section says on its line whether it is set (`3 on`), and holds its fields and their JSON, which follow each other as you type. A save bar appears when something changed, and leaving with unsaved changes asks first; each save makes a version, as before
  - **Pickers instead of JSON** for parent agents (the workspace's other agents) and allowed roles (the roles the workspace's members and agents use, each with how many members hold it; `widget` for an agent on a website)
  - **New and Copy** use the same editor: `/dashboard/agents/new`, and `/dashboard/agents/new?from=<name>`
  - **Versions:** the version history with its diff, Rollback, Run Evals and tags
  - **Sessions:** the conversations with the agent from every surface, with search; a sub-agent shows its root agent's. Open shows one in the Session Inspector
  - **Evals:** the agent's test cases with their latest result, and the score of each version
  - **Usage:** the agent's model calls over 24 hours, 7 or 30 days, with calls, tokens and cost per model, and charts of the tokens and the cost over time, by model
  - **Traces:** the traces that ran the agent
  - **Channels:** its triggers, widget keys (with their dialog) and Slack integrations
  - **Test**, for a root agent: a chat with it, the Work Room framed in the page
  - **API:** `GET /dashboard/api/sessions` takes `exact_app=true` (its `app_name` otherwise matches part of a name), `GET /dashboard/api/usage/logs` takes `agent_name` and then returns `by_model` and, for up to 31 days, `by_hour`, and `GET /dashboard/api/traces` takes `agent_name`; both answer 404 for another workspace's agent. `/dashboard/evals?agent=<name>` opens an agent's suite, `/dashboard/traces?trace_id=<id>&hours=<n>` one trace, and `?embed=1` shows a dashboard page without its navigation and sidebar
  - **Components:** `m-section`, `m-chips`, `m-menu` and `m-savebar` in `static/css/components.css`. See `docs/user/agents.md` and `docs/dev/dashboard-components.md`

### Security

- **Keys of MCP servers, tools and webhooks are encrypted in the database** - with `MATE_SECRET_KEY` set, the keys in an agent's MCP servers and tools, and the address and headers a trigger or an alert rule sends to, are stored encrypted, in the agent's versions too. Only those values are; the rest of each configuration stays readable. Those stored before are encrypted at the next start. **Going back to 2.0** after that: those values have to be entered again, or the database restored from a backup
- **The addresses triggers and alert rules send to are hidden** - they are shown only as far as the host (`https://hooks.slack.com/__stored__`), and header values as `__stored__`; saving them unchanged keeps them. The API's alert rules gave all headers as `***`. The approval settings' address is shown the same way. A failed delivery's message gives the status, not the address
- **Keys in an agent's MCP servers and tools are hidden** - the values of `env` and `headers`, arguments and addresses that carry a key, values named like one, and the address approval notifications go to are shown as `__stored__` in the dashboard, in versions, exports and templates, and to an agent with Create Agent. Saving it unchanged keeps the key, unless the address, command or arguments it goes with changed: then it has to be entered again. A `${VAR}` stays as written. See `docs/user/tools-and-mcp.md`. **When upgrading:** a template or an export made by an earlier version may still hold keys; replace them, and make the file again. Copying an agent in the editor, and importing one as new, now ask for its keys
- **Scripts and styles from a CDN are of one version and checked** - each has its exact version and an `integrity` hash, so the browser refuses a file that changed. Tailwind's has the version only, as its CDN doesn't allow the check
- **An attached PDF can no longer stop the server** - PDFs are read with `pypdf` instead of PyPDF2, which is no longer maintained (CVE-2023-36464). Each is read in a process of its own, off the event loop, for at most 15 seconds, and at most 4 at once. A PDF may have 10 MB (50 MB from Google Drive), and a message 5 PDFs. **When upgrading:** reinstall the dependencies (`pip install -r requirements.lock`); nothing needs configuring
- **An approval is answered only in the run that asked** - an answer must come from the same agent, user and session as the request; the session id and the call id were enough before. On the LangGraph runtime, two calls that the model gave the same id are two requests: the second was shown with the first one's arguments. A tool call id longer than 255 characters no longer keeps a request from being recorded on PostgreSQL and MySQL
- **A Slack integration's team id comes from Slack** (#372) - creating an integration, or changing its bot token, asks Slack's `auth.test` which team the token is of and ignores a team id sent in the request, so a workspace can no longer connect another one's Slack team by typing its id. A token Slack refuses is a 400 with Slack's reason, and no answer from Slack a 502; nothing is saved in either case. The form shows the team's id and name instead of asking for the id (migration V052 adds `channel_integrations.team_name`). An existing integration is checked the next time it is edited and left active
- **Fixes from the security review of the approvals inbox** (phase 4, #376):
  - An answer to an approval is read the way ADK reads it, and the agent receives only a plain yes or no. A forged answer in the `{"response": "..."}` form could run a tool an administrator had rejected.
  - When the request can't be found or read, the answer is not passed on. Before, it was.
  - **When upgrading:** a card that was waiting for an answer before the upgrade has no recorded request, so answering it now does nothing. Ask the agent again.
  - A resumed A2A or MCP run that asks again waits in the inbox, rather than as a chat's request nobody can answer.
  - A trigger whose run waited on two requests decided together sends its output once.
  - Expired requests are resumed in parallel.
- **An approval reaches the agent once, and only from whoever may give it** (approvals inbox, phase 3) - on both runtimes, an answer to a confirmation is passed on only if the request is the chat's to answer, and only the first time. A second click on the card, a late click after an administrator decided, or an API or A2A caller answering its own request no longer runs the tool, and once an administrator decides, the run receives that decision whatever the message said

- **litellm is held below 1.104, and moved by hand** - LiteLLM's 1.107.0 release on PyPI carried a credential stealer, and LiteLLM has not ruled out further access to its release accounts, so the monthly dependency upgrade no longer takes new litellm releases on its own. No release of MATE installed it: the lock had 1.103.2, and the 1 November upgrade run resolved 1.103.9. From 1.106.0, litellm's completion path also imports types that only mcp 2 has, which fails every model call while mcp is below 2. From 1.104 it requires a filelock below 4, whose known vulnerabilities are fixed in 4.2.1; the lock has litellm 1.103.10 and filelock 4.2.10

### Fixed

- **Work Room conversations had no name** - the list said "Session" for each. A conversation is named after the first reply: by `TITLE_GEN_MODEL`, or by the first words of the message when that isn't set (it would have been the session's id). It works on the LangGraph runtime too, whose sessions take `PATCH` now, as ADK's do
- **Small things in the dashboard:**
  - **Visual Builder:** Delete and Save fell out of the agent's panel, and the page was longer than the window. Long agent names ran out of their boxes, the toolbar's labels wrapped, and the minimap and the zoom controls were light in the dark theme; the minimap is at the top, clear of the tools
  - **Dropdowns:** the arrow has room beside it, and a long value ends in "…" before it
  - **Heights:** the buttons, fields and dropdowns of one row are as high as each other, on Usage, Audit Logs, Users, Members, Models and keys, Templates, the agent page and the wizard's pages
  - **The dark theme** reaches checkboxes, date fields and the lists dropdowns open
  - **Agents** no longer has a margin and a scrollbar of its own inside the page
  - **Alerts'** New Rule button and Wizard Leads' filters fit their row, and sort arrows keep clear of the column's name
- **Editing an alert rule keeps its headers** - saving it in the dashboard dropped the headers, timeout and subject the form doesn't show
- **Importing an agent over itself keeps its model key** - the export's `__stored__` was saved as the key
- **Two approvals in one turn on LangGraph** (#387) - an answer raised an error when the agent waited on several, and the session stayed stuck. Each answer now resumes the call it names
- **The Help button covered the pagination of tables** (#380) - pages leave room for it at the bottom, and it stays behind dialogs. Thanks to @eshanshahk
- **MATE's MCP servers with a real MCP client** (#376, from #389) - an agent's server, Image Generation and Google Drive, checked with the MCP SDK's client:
  - **A failed run was a success:** when the agent's model call failed, the client got the error text as the agent's answer. The result now has `isError: true`
  - **`session_id` works:** calls of one caller to an agent's tool with the same `session_id` continue one conversation, as the tool says; it was sent where A2A doesn't read it, so every call started a new one. Another caller's `session_id` of the same name is another conversation
  - `ping` is answered; it got `-32601`
  - A notification, such as `notifications/initialized`, and a response of the client get 202 with no body; they got an error
  - A batch, or a body that isn't a JSON object, gets 400; it crashed the request with a 500. A body that isn't JSON gets 400 with `-32700`. `params` or `arguments` that are null no longer fail
  - A `GET` that asks for an event stream gets 405, as the streamable HTTP transport expects; it got JSON
  - An agent's server answers `resources/templates/list`, with none
- **The Visual Builder said "Saved" when the server refused a save** - it read the answer without its status, so an agent the server refused (an approval setting that doesn't validate, for example) looked saved until the page was reloaded. It now says "Failed to save" with the server's reason

### Changed

- **The Work Room's chat fills the page** - without a frame: a new conversation has its greeting and the message field in the middle, and an earlier one a readable column down the page, with the agent's answers as text and yours in a bubble. The message field holds its buttons: **+** attaches files, the arrow sends, the square stops. The chat follows the dashboard's theme rather than the system's. An agent's **Test** tab looks the same
- **Buttons of Agents and the Visual Builder** - one set, with **Add Agent** as the main one, instead of a colour each
- **The Control Room sidebar is grouped by scope** (dashboard redesign, step 3, #376) - **Observability** (Usage, Audit Logs, Guardrail Logs, Sessions), **Workspace** (Approvals, Members, Models and keys, Rate Limits, Alerts) and, for platform administrators, **Platform** (Workspaces, Users, Settings, Migrations), with Documentation at the bottom. "Governance & Access", "Wizard & Commerce" and "System" are gone. The wizard's pages and Shop Orders show under Platform only when in use: a wizard partner, lead or session, or a stored order or an agent's shop with a `partner_key`. They still open by their address. "Platform Overview" is "Overview": it shows the current workspace
- **The agent side panel is gone** (dashboard redesign, step 4) - creating, editing and copying an agent happen on its page, on Agents and in the Visual Builder alike. Agents is a list again: a row, its pencil, **Add Agent** and its Copy open the page
- **Triggers page** - built on the new components. The list has a search box, sorting by any column and pages of 25; the trigger dialog keeps focus inside it, closes on Escape and takes the whole screen on a phone
- **The confirm dialog** (`showConfirm`) moved from `base.html` to `static/js/dialogs.js`, on the dialog component. A question about deleting something starts with focus on Cancel
- **google-adk 2.11.0 → 2.15.0, LangGraph 1.2.12 → 1.2.22, and the rest of the lock** - the lock takes releases at least a week old, apart from google-adk. litellm goes to 1.103.10, and mcp stays below 2: langchain-mcp-adapters 0.3.2 requires it, and moving MATE's MCP server and client to mcp 2 is its own change
  - **Among ADK's fixes:** OAuth2 secrets no longer leak over `/run`, `/run_sse` and the session endpoints (2.12); a confirmed tool runs once per approval (2.12); writes to a SQLite session database are serialized (2.14); an MCP tool call is retried once after the server drops the session (2.15)
  - **Traces:** ADK 2.13 moved to the OpenTelemetry GenAI v2 conventions, which drop the `call_llm` and `invocation` spans. The trace replay reads the model calls from `generate_content` and MATE's own `gen_ai.inference` spans, so it shows the same turn as before. In the trace list, a new trace's top span is now `POST /run_sse`
  - **ADK's dev UI** no longer has a Visual Agent Builder (2.15). MATE's own Visual Builder is not affected
  - **LangGraph's fixes** include a subgraph no longer re-running its finished tasks on resume (1.2.16), and each `interrupt()` in a task getting its own id (1.2.20)
  - Checked with the unit tests, tool approval on both runtimes (one, several in one turn, reject), and a traced turn replayed on ADK 2.11 and 2.15

### Removed

- **Unused code** (#399) - modules nothing imported: the ADK sample guardrails `shared/callbacks/model_guardrail.py`, `tool_guardrail.py` and `mcp_tool_guardrail.py` (the guardrails are `guardrail_callback.py` and `function_call_guardrail.py`), `shared/utils/rbac_agent_factory.py`, `shared/utils/setup_database.py` and `shared/setup_service_account.py`; the report and debug helpers of `token_usage_callback.py`; and single functions no code called. Code that imported them from outside MATE must drop the import

## [2.0.1] - 2026-11-16

### Security

- **The image data extraction tool ignored the workspace's provider keys** - it read `OPENROUTER_API_KEY` and `OPENAI_API_KEY` from the environment, so an agent in a workspace that may not use the platform's keys called on them. It now looks the key up as every other model call does: the workspace's key for the provider, else the environment where the workspace may use it, else `This workspace has no key for <provider>`. A key in a provider's error is masked. With an Ollama model the tool downloads the image itself; outside Default that download no longer reaches the server's own network unless `OUTBOUND_ALLOW_PRIVATE_NETWORK` is set.

## [2.0.0] - 2026-11-15

**Read `docs/dev/upgrading-to-2.0.md` before upgrading.** The first start migrates the database (V046–V049) and moves agent roles off `users.roles`; the only way back to 1.x is the backup taken before it. In production the auth server refuses to start without `MATE_SECRET_KEY`. An installation upgraded from 1.x has one workspace, **Default**, holding everything it had, and answers its clients as 1.x did: `shared/test/test_client_contract.py` runs the OpenAI-compatible API with a personal access token, the widget and `/run_sse` through the proxy against the real app, unchanged since 1.6.

### Added

- **Workspaces** (#277) - several organisations (clients, departments) in one installation, each with its own members, projects, agents, budgets, alert rules, logs and provider keys. A workspace's members see and run only its agents and data, through every entry point: the dashboard, the proxy and `/list-apps`, the Work Room, the OpenAI-compatible API, MCP and A2A, the widget, triggers and Slack, alerts and rate limits, traces and replay. A row of another workspace answers 404. Agent names stay unique across the installation. See `docs/user/workspaces.md`
  - **Platform → Workspaces**, for platform administrators: create a workspace with a first owner, who gets an invitation; rename, suspend and resume, close one with no projects. A suspended or closed workspace stops: its dashboard, tokens, agents, widget keys, Slack integrations and triggers. The page also sets whether a workspace may use the platform's provider keys, and which platform features it may use: `code` (the code executor, stdio MCP servers, hardcoded agents), `server_credentials` (Google Drive, Calendar, Supabase Storage, the shop's vendor settings) and `email` (a trigger's or alert's email through the server's SMTP). Default has all three, as 1.x did, and always uses the platform's keys.
  - **The workspace switcher** in the account menu, shown to someone with more than one workspace. Basic auth picks a workspace with the `X-MATE-Workspace` header.
  - **Control Room → Members**: owners change a member's role (owner, admin, member) and agent roles, or remove them; anyone leaves a workspace. The last owner can't leave or be demoted. Every change is audited.
  - **Invitations**: an owner invites an email with a role. The link is valid for 7 days and used once; it is emailed when SMTP is set and shown to copy either way. Accepting it, signed in or through single sign-on with the invited email, adds the membership. `OAUTH_ALLOWED_DOMAINS` and `OAUTH_ALLOWED_EMAILS` still apply. See `docs/user/users-and-roles.md`
  - **Workspace budgets and alerts**: a budget of scope `workspace` counts tokens and dollars over the whole workspace's usage, and the **Whole workspace** alert rule (stored as `global`) measures it. A user's budget or alert counts their usage in the workspace only. See `docs/user/rate-limits.md` and `docs/user/alerts.md`
  - **Usage and logs per workspace**: Usage, Audit Logs, Guardrail Logs, Traces and Sessions show the current workspace; platform administrators can show **All workspaces**, and Platform → Workspaces shows each workspace's usage over 30 days. Members see their own usage. Log rows and spans carry `workspace_id`.
- **Provider keys per workspace** (#277) - on **Models and keys**, a workspace's owners save a key, with an optional base URL, for `google`, `openai`, `anthropic`, `openrouter`, `deepseek`, `mistral`, `groq`, `xai` or `ollama`, and set the workspace's image model. A key is looked up on every model call: the agent's own key, else the workspace's key for the model's provider, else the platform's keys in the environment when the workspace may use them, else the call fails with `This workspace has no key for <provider>`. That covers the agent's model and its fallback, sub-agents, the compaction summarizer, native Gemini and File Search, the image tool, memory block embeddings, the eval judge and improver, Work Room titles and the hallucination guardrail. A key is saved only when `MATE_SECRET_KEY` is set, is shown as `••••1234` once saved, and the audit entry names the provider only. Admins of the workspace see which providers have a key. See `docs/user/workspaces.md`
- **Upgrade guide** - `docs/dev/upgrading-to-2.0.md`: what to do before upgrading, what the first start changes, how to check it and how to go back.
- **Client contract test** (#309) - `shared/test/test_client_contract.py` makes the calls 1.x clients make against the real app: the OpenAI-compatible API with a personal access token, the widget and `/run_sse` through the proxy with admin credentials. A change to it is a breaking change.
- **Cross-workspace test** (#277) - `shared/test/test_cross_workspace.py` calls every dashboard route as a member of another workspace and fails when one answers with a row it should not, unless the route is listed as platform-only. `shared/test/test_workspace_end_to_end.py` sets up a workspace over HTTP and suspends it; `shared/test/test_provider_keys_end_to_end.py` runs a workspace on its own OpenRouter key and checks that no request carries a platform key. See `docs/dev/auth-and-access.md`

### Changed

- **`MATE_SECRET_KEY` is required in production** (#347) - with `MATE_ENV=production` the auth server refuses to start without it, unless `MATE_ALLOW_INSECURE_DEFAULTS` is set. Elsewhere it still only warns. See `docs/dev/deployment.md`
- **Agent roles are kept per workspace** (#337) - the first start moves each user's agent roles to their membership of Default, once, and `users.roles` keeps only `admin`, `pending` and `widget`. Agent roles are edited on **Members**; the **Users** page edits `admin` and `pending`. A user inserted with agent roles, as 1.x code writes them, gets them on the membership. **Going back to 1.x after the first start loses the agent roles**, which 1.x reads from `users.roles`: restore the backup instead.
- **"Admin" means an administrator of the workspace** (#320) - a user with the `admin` role is a platform administrator and an owner of Default. Owners and admins of a workspace administer only that one; the installation's pages (settings, the wizard, binary builds, Platform → Workspaces) stay with platform administrators. Taking `admin` away makes an owner of Default a member (#342).
- **A personal access token reaches one workspace** (#317) - the workspace it was made in; tokens from 1.x reach Default. `ALLOWED_API_ROLES` is matched on the user's agent roles in that workspace. A token stops working when its workspace is closed or suspended, or its owner is no longer a member of it.
- **Responses that list projects, agents or logs gain a `workspace_id` field.**
- **An RBAC refusal's audit entry** lists, in `user_roles`, the user's agent roles in the agent's workspace, where it listed `users.roles` (#342).
- **No agent is exposed over MCP unless named** (#364) - `MCP_EXPOSED_AGENTS` defaulted to `chess_mate_root`, so an installation with an agent of that name served it at `/agents/chess_mate_root/mcp`. Unset or empty, it now exposes none. **Set `MCP_EXPOSED_AGENTS=chess_mate_root` if you relied on the default.**
- **Project names are unique per workspace** (#334), instead of across the installation. A template import whose agent names one another workspace holds is refused with 409 before it creates the project.
- **One integration per Slack team** (#319) - V047 makes `channel_integrations.team_id` unique, so a Slack event finds one workspace. It fails on an installation with two integrations for one team; the upgrade guide has the query that finds them.
- **A renamed agent keeps its rows** (#328) - a rename moves the agent's sessions, ratings and other rows to the new name, and rewrites its sub-agents' `parent_agents`.
- **The dashboard uses its own dialogs everywhere** (#244) - the last native `alert()` calls are the shared dialog.
- **One date and time format** (#247) - every page shows dates and times in the viewer's time zone, in one format, and an empty value as one placeholder.
- **The agent side panel closes by clicking outside it or pressing Escape** (#312) - with unsaved changes, it asks first.
- **The developer and user guides were checked against the code** (#205, #206, #236) - no guide is marked `status: migrated` any more, and the guides name the dashboard's buttons, fields and tiers as it shows them.

### Security

- **Single sign-on uses PKCE** (#364) - Google and GitHub sign-in send a code challenge (S256) with the redirect and the verifier with the code, so a code taken from the redirect is of no use. The registered redirect URIs don't change.
- **A provider error that repeats the key is logged with it masked** (#352) - some providers repeat the key they were sent in their error, which reached the logs through ADK's traceback and could reach a response. The key of the call is masked in the error and the errors it was raised from, on streamed and live calls too.
- **Webhooks, MCP servers and model endpoints of a workspace other than Default don't reach the server's own network** (#326) - private and loopback addresses are refused, and a model endpoint's redirects aren't followed, unless `OUTBOUND_ALLOW_PRIVATE_NETWORK` is set.
- **Only the server gives out the reserved user ids** (#321) - single sign-on and new accounts can't take a widget visitor's `widget_<key id>_` id or `trigger_runner`.
- **A rating needs a session of the caller with that agent** (#321), and a session is read and deleted by its whole key (app, user, id), so a session id another agent also has reaches only the session checked.
- **Each agent has its own A2A task store** (#321) - `tasks/get` and `tasks/cancel` through one agent find none of another's tasks.

### Fixed

- **The LangGraph runtime ignored the File Search stores assigned to an agent** (#362) - on `AGENT_FRAMEWORK=langgraph`, only stores written into the agent's `tool_config` were used. Both runtimes now add the stores assigned on the File Search page.
- **A parent with a non-ASCII name had no sub-agents** (#331) - `parent_agents` stores names with `\u` escapes, which the lookup missed. Building the tree, a rename and a project move now match both spellings.
- **Dashboard accessibility** (#246) - labels are linked to their fields, and icon-only buttons, filters and per-row fields have names for screen readers.
- **The agent server's API page at `/docs` was blank with `CSP_MODE=enforce`** (#366) - the proxy forwarded its Swagger UI without the response's nonce on the inline script that starts it. It now adds it, as `/admin-docs` does.

## [1.6.1] - 2026-11-07

### Security

- **The proxy refuses dot segments from non-admins** - the proxy to the agent server checked a non-admin's path as it was sent, but httpx resolves `.` and `..` segments when it forwards the request. A signed-in user who was not an admin could send `apps/<agent>/users/<own id>/../<other id>/sessions` (with `curl --path-as-is`, or `%2e%2e`) and read another user's conversations, or reach `run_sse` and other admin-only routes the same way. Such a path is now refused with 403; an admin's request is forwarded as before. See `docs/dev/auth-and-access.md`
- **`/run_live` escapes its query** - the WebSocket proxy built the agent server's URL by pasting `app_name`, `user_id` and `session_id` into it, so a `session_id` of `x&user_id=<other id>` ran the live session as that other user. The query is now built with `urlencode`.
- **The widget escapes the visitor id** - the widget created a visitor's session at a URL built from the visitor id the page sent, so `../` in it could create a session under another agent or user. The id is now escaped; a generated visitor id is unchanged.

## [1.6.0] - 2026-10-31

### Added

- **User guide for personal access tokens** (#235) - `docs/user/personal-access-tokens.md` explains who can have a token, how to create, use and revoke one, and how to use it as an OpenAI-compatible model or from an MCP client. Before, only the developer guides, which non-admins cannot open, explained them, and the help panel answered questions about tokens with the MCP server configuration instead. **Users and roles** and **Tools and MCP servers** link to it.

- **Cost per helpful answer** (#275) - the Usage page's **Satisfaction by Agent** table shows what each answer rated helpful cost: the cost of every answer rated in the period, not helpful ones included, divided by the number rated helpful. A rating is joined to its answer's token rows through the invocation id, so the cost includes the sub-agents the answer handed to. Calls without a price are left out and counted, and an agent with fewer than 10 rated answers is shown in grey. The Evals Playground shows **Cost per passed case** per variant: its whole cost over the cases it passed, or **no passes**. See `docs/user/usage-and-audit.md` and `docs/user/evals.md`

- **Trace Replay shows which version of an agent answered** (#274) - when an agent is built, MATE records the config it was built from: a short hash, and the id and number of the stored version that holds it, if one does. Each model call's `gen_ai.inference` span carries them (`mate.agent.config_hash`, `mate.agent.config_version_id`, `mate.agent.config_version`). Trace Replay shows the version on each agent node and in the step list. Clicking it opens the agent's version history at that version. A run on an older version than the agent has now is marked in amber, and a config no saved version holds (changed by an agent, a template import or the API) shows its hash, so two replays on different configs can be told apart. See `docs/user/trace-replay.md` and `docs/dev/tracing.md`

- **Route inventory test** (#276, 1.6.0 item 1) - `shared/test/test_route_inventory.py` lists every `/dashboard/api/` route of the real app from its router, those of included routers too (FastAPI keeps those out of `app.routes`), and requests each as a non-admin. It fails when a route answers anything but the middleware's 403, or when the allowlists in `server/dashboard_authz.py` let through a route the test does not list as reviewed. The four routes a non-admin may call today (reading and sending ratings, reading their own tokens, renaming a conversation) are the reviewed ones. The test is the skeleton of the 2.0 cross-workspace test. See `docs/dev/auth-and-access.md`

- **Secrets encrypted at rest** (#276, 1.6.0 item 4) - with the new `MATE_SECRET_KEY` (a Fernet key, separate from `SECRET_KEY`), the secrets MATE stores and reads back are encrypted in the database: a Slack integration's bot token and signing secret, a webhook trigger's signing secret, and an agent's literal **Model API Key**, in its version history too. The columns use a new `EncryptedText` type (`shared/utils/secret_box.py`) that encrypts on write and decrypts on read, so nothing else changes. When the key is set on an existing installation, the auth server encrypts the values still stored in the clear at its next start. Without the key everything works as before, and the auth server warns at startup with the number of secrets stored in the clear; 2.0 will require it in production. A key that is not a Fernet key stops the auth server at startup. Keep the key: a secret stored with it reads as empty without it, and has to be entered again. Migration V045 makes the four columns `TEXT`, since an encrypted value no longer fits `VARCHAR(255)`. `cryptography` is now a direct dependency. Checked on SQLite, PostgreSQL 16 and MySQL 8.0 by upgrading a database written by 1.6.0's previous step. See `docs/dev/deployment.md`

### Changed

- **One request context for dashboard routes** (#276, 1.6.0 item 2) - a dashboard route now learns who is calling from one dependency, `get_request_context` (`server/request_context.py`), which gives it the user and their role, instead of resolving the user and calling `_get_is_admin` itself. Every dashboard route uses it: the 24 pages, the API routes of `dashboard_server.py`, and the docs, widget-key and chat-integration routes, which take `get_api_request_context` so that a signed-out caller still gets 401 there rather than a redirect. `_get_is_admin` and `_get_auth_user_dependency` are gone, and 2.0 adds the workspace to the context. Nothing changes for users: a signed-out caller is still sent to the login page, and a non-admin to the Work Room. The route inventory test now also fails on a dashboard route that does not take the context. See `docs/dev/auth-and-access.md`

- **Log rows carry their project** (#276, 1.6.0 item 3) - `token_usage_logs`, `guardrail_logs`, `agent_responses` and `audit_logs` get a `project_id` (migration V044), written with the row: the agent's project, or for an audit entry the project of the agent or project it names. The Usage page's cost by project reads it, so a call stays with the project it was made in when its agent is moved, renamed or deleted; before, every call was counted under the agent's current project, and under **No project** once the agent was deleted. Rows from before the upgrade are filled in from each agent's current project by a backfill the auth server runs once in the background, 10,000 rows at a time, so a large table is never locked for long. Checked on SQLite, PostgreSQL 16 and MySQL 8.0, and on a copy of a real database, where cost by project came out the same as before. See `docs/dev/database-and-migrations.md`

- **`create_model()` takes the caller's context** (#276, 1.6.0 item 5) - `create_model()`, and `create_chat_model()` on the LangGraph runtime, take a `ModelContext`: the agent and project a model is built for. An agent's model and its fallback model get the agent, a subagent gets the agent that started it, and the fallback agent and the compaction summarizer get the installation's empty context. Provider keys still come from the environment, so nothing changes for users; the context appears in the "Creating ... model" log line, and 2.0 looks up a workspace's provider keys from it. `shared/test/test_model_context.py` fails on a call to either function that does not pass a context. See `docs/dev/agent-runtime.md`

### Fixed

- **An agent created with the name of a deleted one inherited what was left of it** (#276, found in the reviews of 1.5.1) - many tables refer to an agent by name, with no foreign key to cascade along, and deleting an agent left those rows behind. A new agent with the same name, perhaps in another project, then took them over:
  - its file-search store links, possibly to another project's stores;
  - its widget keys, which exposed the new agent publicly, and its Slack integrations and triggers;
  - its budgets, alert rules and eval test cases;
  - its users' stored OAuth credentials, their conversations on both runtimes, the memory built from them, and app-wide state.

  Every way of deleting an agent now removes them, in the same transaction: the dashboard's agent and project delete, the **Create Agent** tool and the wizard's trial cleanup (`shared/utils/agent_cleanup.py`). Usage, guardrail, feedback and audit logs stay. Checked on SQLite, PostgreSQL 16 and MySQL 8.0 against the session tables ADK creates. See `docs/user/agents.md`

- **A signed-in user could use up another user's request allowance** (#276, found in the review of 1.5.1 C) - the rate-limit middleware counted a `/run_sse` request against the user id in its body before the proxy checked that id, so requests naming another user, which the proxy then refused with 403, still counted against that user's per-minute limit. A request that is refused is no longer counted. See `docs/user/rate-limits.md`

- **A LangGraph session created with the id of a deleted one resumed its conversation** (#276, found in the review of #302) - deleting a session on `AGENT_FRAMEWORK=langgraph` removed its rows but not its checkpointed graph state. Deleting a session now deletes its checkpoint, and creating a session with a given id deletes any checkpoint left under it. See `docs/dev/langgraph-runtime.md`

- **The LangGraph runtime skipped remote MCP servers** (#289) - on `AGENT_FRAMEWORK=langgraph`, an MCP server given by `url` was dropped with the warning "missing command or args", and the agent ran without its tools. It is now reached as on ADK: over streamable HTTP, or SSE with `"transport": "sse"`, with `headers`, `timeout` and `connect_timeout`; `${NAME}` in the url and headers is read from the environment and an unset one skips the server; only `http` and `https` are accepted; and an entry with both `url` and `command` uses the url. `${NAME}` in a stdio server's `command`, `args` and `env` is now read from the environment too, as on ADK, instead of being passed on as written. A server that cannot be reached now costs only its own tools, not those of every server of the agent. See `docs/user/tools-and-mcp.md`

- **Slack users from different Slack workspaces shared one MATE user** (#276, 1.6.0 item 6) - a Slack user's MATE id was `slack_<user>`, without the workspace, so the same Slack user id in two workspaces had one set of roles, one profile, one memory and one store of connected accounts (OAuth credentials). The id is now `slack_<team>_<user>`. On upgrade:
  - A Slack user's first message creates the new id with the roles of the old one, so no one loses access to a restricted agent, and the audit log records it.
  - The bot starts existing threads and direct messages afresh.
  - The old id keeps its conversations, usage and audit entries, which stay readable in the dashboard; its profile, memory and connected accounts are not carried over.

  See `docs/user/slack.md`

- **LangGraph checked roles only for the agent requested, not the one that answered** (#276, 1.6.0 item 7) - on `AGENT_FRAMEWORK=langgraph`, a conversation transferred to a sub-agent goes on there in later turns, but each turn checked the user's roles only for the root agent requested. A user who lost the sub-agent's role, or whose sub-agent's allowed roles changed after the transfer, kept talking to it. Each turn now also checks the agent it resumes in and refuses it as ADK does; the user starts a new conversation to continue. A transfer with no run context, and so no user to check, was let through and is now refused, except in the graph built for LangGraph Studio. See `docs/dev/langgraph-runtime.md`

- **A subagent could send the provider's key to the parent agent's endpoint** - a subagent started by `subagent_delegation` on its parent's model took the parent's `model_base_url` and `model_api_key` as stored, without `resolve_agent_endpoint()`, which builds the parent itself. With a base URL and no key, LiteLLM then sent the provider's key from the server environment to the host the base URL names, and a `${VAR}` key was sent as the literal text `${VAR}`. The subagent now reads the endpoint as the parent does: the variable is resolved, an unset one fails the subtask, and an endpoint without a key gets a placeholder. A subagent on another model given as `default_model` also took the parent's endpoint and key; now only a subagent on the parent's own model does. See `docs/user/subagent-delegation.md`

- **Only admins could create a personal access token** (#276) - the API and the MCP servers accept a token of any user with a role in `ALLOWED_API_ROLES` (default `admin`, `developer`), and the account menu showed **Personal Tokens** to every signed-in user, but the dashboard's access check refused creating and revoking a token to everyone but admins, and the menu said only "Failed to generate token". A user with such a role now creates and revokes their own tokens. The menu shows **Personal Tokens** only to admins and those users, and creating a token refuses anyone else with 403, by the same rule the API applies when the token is used. An `expires_in_days` that is not a positive number now gets 400 instead of 500. See `docs/dev/auth-and-access.md`

- **Dashboard pages had up to three names** (#288) - a page's sidebar entry, browser tab title and heading could each name it differently, such as **Rate Limits**, "Rate Limits & Budgets" and "Database Migrations". The tab title and heading now match the sidebar on every page; Usage is **My Usage** for non-admins, as in their sidebar. Thanks to @bernalalexis-try

- **Browser dialogs instead of the dashboard's own** (#244) - actions that ask for confirmation on Sessions, Users, Memory Blocks, Migrations, Evals, the Work Room, the wizard pages, Integrations, Triggers and Widget Keys used the browser's `confirm()`, and the Migrations page had its own alert banner. They now use the dashboard's confirmation dialog and notifications, which follow the theme. Some `alert()` calls remain (#244). Thanks to @CRYPTONIKAV

- **Icon-only buttons and fields without a name for screen readers** (#246) - the close buttons of every modal, the project edit and delete buttons, the copy buttons, the parent agents search clear button and the Rate Limits page's fields now have accessible names, and the Rate Limits labels are linked to their fields. Other pages follow in #246. Thanks to @Fire162 and @aoblak

## [1.5.1] - 2026-10-17

Every deployment should upgrade, and soon: a signed-in user who is not an admin
could chat as another user, the admin included, by sending a second spelling of the
user id (`userId`) that the proxy did not check. The release also makes the role
check refuse when it cannot decide instead of letting the call through, stops
agents named like a system agent from skipping it, ties file search stores and
budgets to the agent's own project, and deletes a project's integrations, budgets
and test cases with it.

Before upgrading:
- A request to `/run` or `/run_sse` whose body gives `user_id` and `userId` (or
  `app_name` and `appName`) with different values is refused. MATE's own clients
  send one spelling.
- With `MATE_PLUGINS_ENABLED=true`, an agent built in code needs an `agents_config`
  row, or the role check refuses it.

No migrations.

### Fixed

- **Deleting a project left its integrations, budgets and test cases behind** - `_delete_project` removed the project's agents, stores, memory blocks, widget keys, triggers and alert rules, but not:
  - its Slack and other channel integrations, and integrations of other projects pointing at its agents, which stayed active for an agent that no longer existed;
  - the rate-limit configs of the project and its agents;
  - its agents' eval test cases and their results.

  A new agent with a deleted one's name inherited its budget and its test cases. They are deleted with the project now; deleting a single agent still leaves them (#276)
- **The Edit Memory Block dialog had controls that did nothing** (#243) - its minimize and restore buttons and its drag handle are gone, and so are six debug `console.log` calls in the agent form scripts. Thanks to @sourabh65mehta

### Security

- **A signed-in user could chat as someone else, the admin included** - the proxy lets a user who is not an admin run an agent only as themselves, and checked the `user_id` in the body of `/run` and `/run_sse`. ADK also accepts `userId` and uses it when a body has both, so a body with the user's own `user_id` and `"userId": "admin"` passed the check and ran as the admin: past the agents' role checks, and into the admin's conversations, memory and profile. Both spellings are checked now, and a body where they differ is refused. The rate-limit middleware had the same blind spot with `appName`, which let a request be checked against one agent's budget while another agent ran; it now reads the same values ADK uses and refuses a body whose spellings disagree. See `docs/dev/auth-and-access.md` (#276)
- **The role check let a model call through when it couldn't decide** - before each model call the RBAC callback compares the caller's roles with the agent's `allowed_for_roles`, but it allowed the call, with a warning, when there was no user id in the context, no agent name, or no enabled config for the agent, which also happens when the config lookup fails on a database error. It now refuses in all three cases, as it already did when the check raised, and so does the callback chain if the check itself fails to run; the LangGraph runtime's hook refuses an agent without a config the same way. Eval and Playground runs and the system agents still skip the check. With `MATE_PLUGINS_ENABLED=true` the check runs for every LLM agent in the app, so an agent built in code needs an `agents_config` row now. See `docs/dev/auth-and-access.md` (#276)
- **Agents named like a system agent skipped the role check** - the RBAC callback skipped any agent named `mate_fallback_agent`, `system_agent` or `health_check_agent`, and the dashboard and the `create_agent` tool accept any name, so an agent given one of them answered everyone, whatever its `allowed_for_roles`. Only the fallback agent MATE builds itself when the configuration cannot load skips the check now, recognised by its class rather than by name; the other two names belonged to no agent (#276)
- **A chat request could pick the project its budget was checked against** - the rate-limit middleware read `project_id` (or `projectId`) from the body of `/run_sse` and checked the request against that project's limits instead of the agent's, so a caller could name a project without a budget and escape the one on the agent's project. It now ignores the body's project and the rate limit service looks the project up from the agent, as the OpenAI-compatible API already did (#276)
- **A file search store could be assigned to an agent of another project** - `assign_store_to_agent`, behind `POST /dashboard/api/agents/{name}/file-search/stores/assign`, checked that the agent and the store existed, not that they belonged to the same project, so an agent could be given another project's documents. It now refuses a store of another project. The dashboard already offered only the project's own stores; **Clone to Project** with file search still shares the source's stores on purpose (#276)

## [1.5.0] - 2026-10-17

Every deployment should upgrade: the agent, Google Drive and image MCP servers
answered without a login, an empty `AUTH_PASSWORD` let anyone sign in with empty
fields, any signed-in user could fire a trigger, and a widget admin key could change
another agent's files. The release brings **costs in US dollars** with dollar budgets,
a **Playground** to compare models and instructions, **Trace Replay** on the Visual
Builder canvas, an image tool for **any LiteLLM image model**, alerts on **fallback
model** use and to **Slack and Discord**, and a **Docker image on GHCR**. MySQL works
for the first time, and A2A works again on a2a-sdk 1.x.

Before upgrading:
- MCP clients of `/agents/<name>/mcp`, `/gdrive/mcp` and `/images/mcp` need
  credentials, for example a personal access token.
- `POST /triggers/{id}/fire` without the trigger's key needs an admin.
- With `CSP_MODE=enforce`, inline scripts need the nonce; `report-only`, the default,
  blocks nothing.
- `SUPABASE_BUCKET` defaults to `artifacts` everywhere; set it if you relied on
  `public-bucket`.

Migrations V037 to V043 run on startup.

### Added

- **Trace Replay on the Visual Builder canvas** - a traced chat session can be played back on the agent graph as one run, turn after turn (the time between turns cut to a short pause): agents light up in the order they ran, the edge into a sub-agent lights up while it is handed the conversation, each agent shows the model or tool it is using and how long it has run, finished agents show their time, and an agent whose model failed shows which fallback model answered. The session list only offers sessions of the project on the canvas. Open it with **Replay** in the Visual Builder toolbar, or **Replay on canvas** on a trace. It reads the `trace_spans` rows recorded with `OTEL_TRACING_ENABLED=true` (ADK runtime only), through two new admin routes, `GET /dashboard/api/traces/sessions` and `GET /dashboard/api/traces/replay`. The `gen_ai.inference` span now records `mate.model.fallback` and the fallback as `gen_ai.response.model` when the fallback answered. See `docs/user/trace-replay.md`
- **Docker image on GitHub Container Registry** (#249) - every release tag now publishes `ghcr.io/antiv/mate` for `linux/amd64` and `linux/arm64`, tagged `1.5.0`, `1.5` and `latest`, so MATE runs with one `docker run` and no clone or local build. The workflow starts the image and checks `/health` before it pushes anything. See `docs/dev/deployment.md`
- **Agent MCP servers offer a prompt and a resource** - next to its tool, each agent exposed over MCP now lists the prompt `ask_<agent>`, which asks the agent a question through its tool, and the resource `mate://agents/<agent>/about`, with the agent's name, description and how to call it (not its instruction). `initialize` announces both capabilities. See `docs/dev/mcp-servers.md`
- **`GET /mcp` lists the agents exposed over MCP** (#231) - with a personal access token (or any other way the agent servers accept), it returns the agents in `MCP_EXPOSED_AGENTS` that the caller may use, each with its name, description and full MCP URL, so a client can be set up without knowing the names. See `docs/dev/mcp-servers.md`
- **Agent MCP servers describe themselves** (#231) - the `initialize` response of `/agents/<name>/mcp` now carries the agent's description in `serverInfo` (`title`, `description`) and as `instructions`. MCP registries read it: without it the LobeHub market CLI (`lhm plugin init`) refused the server with "Could not infer a plugin description"
- **Playground: compare models and instructions side by side** (#178) - on the Evals page, a **Playground** tab runs one prompt, or an agent's active eval suite, on two or three variants of the agent: its current config or a stored version, with another model and/or other instructions. It shows each variant's average score, reply time, cost in US dollars and tokens, and every reply with its own score, time and cost. Variants run in memory like eval runs: nothing is saved or deployed, and a variant that cannot run shows its error while the others still run
- **Cost in US dollars, not only tokens** (#178) - tokens were tracked per agent, user and project, but no price was shown anywhere. Every model call is now priced when it is logged (`token_usage_logs.cost_usd`), and the Usage page shows the period's cost, the cost per agent and per project, and what agents' fallback models cost apart (calls a fallback answered are now marked, `is_fallback`). Prices come from a price set on the new **Model prices** part of the Settings page, then for `openrouter/` models OpenRouter's own price list (LiteLLM has no entry for most of them, and reports 0 for those), then LiteLLM's. A model none of them prices has no cost rather than a cost of $0, and the Usage page shows the share of tokens left out. Setting a price reprices the model's past calls; **Fill in missing costs** prices calls logged before their model had a price, and `openrouter/` calls logged before OpenRouter's list arrived are priced as soon as it does. Costs are list prices, without discounts for cached input. Rate Limits takes budgets in dollars per day and per month for a user, agent or project (`usd_per_day`, `usd_per_month`), each measured against that scope's own spend, with the same warn or block actions, and the **Budget threshold** alert can be in dollars, with its own limit or the Rate Limits one. Calls without a price do not count toward a dollar budget
- **The image tool takes any image model LiteLLM supports** - the agent form offered three models, and the tool had two hand-written paths: OpenAI's `images.generate` and a separate Nano Banana path through OpenRouter chat, so Imagen, FLUX, Stability, Recraft, xAI or Bedrock models could not be used. Generation now goes through `litellm.aimage_generation`, except for OpenRouter models, which go through its chat completions asking for an image (`modalities`), since LiteLLM's image call for OpenRouter leaves that out and the model then answers in text only. Models are named as for agents (`gemini/gemini-2.5-flash-image`, `black_forest_labs/flux-pro-1.1`, ...) and each provider's usual key; Gemini also takes `GOOGLE_API_KEY`. **Image Model** in the agent form is a text field with suggestions. The default for agents that name none is set on a new **Settings** page in the dashboard (Control Room → System), or with the new `IMAGE_MODEL`, else `dall-e-3`; the page shows which applies and whether its provider's key is set, and every change is audited. The page stores its values in a new `system_settings` table (migration V040). Existing configs keep working: bare OpenAI names with the same defaults and key fallbacks, `nano-banana`, and the tool name `generate_image_nano_banana`. Images are saved with the type they came in (JPEG, WebP, ...) instead of always as PNG; only PNGs carry the Art. 50 AI-generated marker. The setup check behind `/images/mcp/health` now looks for the default model's key instead of listing OpenAI models. See `docs/dev/image-generation.md`
- **Alert when agents answer on their fallback model** - the fallback model hides a provider outage from the person chatting, and the *Agent errors* condition could not show it either: on ADK it counts the primary's failure like any other error, on LangGraph not at all. A new **Fallback model used** condition counts the requests a fallback answered in a time window, per agent, project, user or globally, from the `agent.model_fallback` audit entries both runtimes write. Its webhook event is `model_fallback_alert`. See `docs/user/alerts.md`
- **Slack and Discord as alert destinations** - an alert posted to a Slack or Discord webhook URL as an HTTP destination was refused, since those take a fixed body (`text`, `content`) rather than MATE's payload. Alert rules can now name a **Slack (incoming webhook)** or **Discord (webhook)** destination, which posts the alert message as text. Slack's `<` `>` `&` are escaped and Discord's mentions turned off, so a rule or agent name cannot ping the channel, and the rule list shows the destination type instead of the webhook URL. See `docs/user/alerts.md`
- **Ratings from standalone builds** - a standalone build showed no 👍/👎, since it had nowhere to keep them, so whoever distributed one never learned which answers were bad. With `MATE_FEEDBACK_URL` and `MATE_FEEDBACK_KEY` (the standalone feedback key of a widget key for the same agent, shown under **Embed Code**) in the build's `.env`, the chat shows the buttons and the note after a thumbs-down, and the build forwards each rating to that MATE, where it lands in **Evals → Rated Down** with **Add to evals** and **Suggest a fix**. The central server cannot read the build's sessions, so the build sends the rated question and answer, read from its own session store, never from the browser; they are stored on the rating (migration V038) and shown as *sent by a standalone build*, and used only when the server has no session for it. The server takes them only with the feedback key (`X-Widget-Feedback-Key`, migration V039 generates one for every widget key): with the public key, which is in every page that embeds the widget, the rating is recorded and the text ignored, so a visitor cannot feed made-up exchanges to Suggest a fix. A rating can no longer be changed through another agent's widget key. The build's `/feedback` route takes at most 30 ratings a minute per client, and forgets idle clients. Off by default. See `docs/dev/standalone-build.md` (#125)

### Changed

- **Patch releases for an older minor version** - a release tag now marks the GitHub release as *Latest* and the Docker image as `latest` only when it is the highest final `vX.Y.Z` tag, so a `v1.5.1` cut from a `release/1.5` branch after `v2.0.0` leaves both on 2.0.0. CI also runs on pushes to `release/**`. How releases and maintenance branches work: `docs/dev/releases.md`
- **Dollar budgets can see calls without a price and sub-agents** (#222) - a dollar budget could quietly never trigger: calls on a model with no price (`openrouter/` models while OpenRouter's price list can't be fetched, local or new models) added nothing to the spend, a database error while summing counted as $0 and let the request through, and an agent's budget left out what its sub-agents spent. Each Rate Limits config now has **Treat calls without a price as over the dollar budget** (`block_unpriced`) and, for agents, **Include sub-agents** (`include_sub_agents`, counting the agent and every agent below it in its daily token limit and dollar budgets); both are off by default (migration V043). A **Block** dollar budget now refuses the request when its spend cannot be read. The Usage vs Limits panel warns when the scope had calls without a price, and a dollar **Budget threshold** alert says how many calls it left out
- **google-adk 2.9.2 → 2.11.0** (#147) - ADK 2.10 and 2.11 list no breaking changes; among their fixes, `/run_sse` now cancels a run when its client disconnects, and a new index on the session events table is added on startup. Only ADK moves: the rest of the lock waits for the monthly upgrade, which takes releases at least a week old. Checked with the unit tests and a real conversation through the auth server on both runtimes, on SQLite and on PostgreSQL 16, which also ran migrations V037 to V040 there for the first time
- **Monthly dependency upgrade** (#147) - a scheduled workflow recompiles `requirements.lock` on the 1st of each month with the newest allowed releases at least a week old (a package the lock already has at a newer release stays there rather than moving back), runs the tests on it in a job with a read-only token and no stored credentials, and opens a pull request listing what moved from a second job that installs nothing; actions are pinned by commit; Dependabot keeps the GitHub Actions current. See the README's Dependencies section
- **Migration V037** drops the CHECK constraints V026 put on `alert_rules.condition_type` and `destination_type` (SQLite rebuilds the table, keeping every rule), which refused any type added after them. The dashboard API validates both lists, and tables created by SQLAlchemy never had the constraints
- **One default per environment variable** (#157) - `SUPABASE_BUCKET` defaults to `artifacts` everywhere. The Supabase storage tools used `public-bucket`, so with the variable unset they and the artifact service wrote to different buckets; if you relied on that, set `SUPABASE_BUCKET`. Image links for Supabase artifacts are now built with that default too, where they used to be left out. Because the tools and the artifacts now share a bucket by default, the Supabase storage tools refuse paths under `public/`, where the artifact service keeps every user's chat artifacts; an agent steered by a chat message could otherwise read, overwrite or delete them. This applied already to deployments that set one bucket for both, as the old `.env.example` did. `DB_NAME` defaults to `mate_agent` for the application database as it already did for sessions, so PostgreSQL and MySQL need only `DB_USER` and `DB_PASSWORD`. Defaults now live in `shared/utils/settings.py`
- `get_otlp_endpoint()` and `get_otlp_protocol()` are removed from the tracing config; nothing called them, and the `http://localhost:4318` default they advertised never applied: without `OTEL_EXPORTER_OTLP_ENDPOINT` no OTLP exporter is added

### Fixed

- **Traces showed no span attributes on PostgreSQL** - `trace_spans.attributes` is `JSONB` there, which the driver returns already parsed, and the Traces page only parsed text, so every span showed none. It now takes both
- **A2A was off on the pinned a2a-sdk 1.2.1** (#223) - `adk_main.py` was written for a2a-sdk 0.3, whose `a2a.server.apps` no longer exists in 1.x. Starting with `--a2a`, which the dashboard always does, printed "A2A dependencies not available" and mounted no `/a2a/*` routes, so A2A calls failed, and so did agents exposed over MCP, which go through A2A.
  - **The fix:** the routes are now built through ADK's `google.adk.a2a._compat` (`shared/utils/a2a_routes.py`), which works on 0.3 and 1.x.
  - **Method names:** `/a2a/{agent}` accepts the 1.x methods (`SendMessage`, `GetTask`, ...) and the 0.3 ones (`message/send`, `tasks/get`, ...).
  - **The card:** it is served in the 1.x form (`supportedInterfaces`). It now names the agent's own endpoint (`/a2a/{agent}`) instead of the server root. Its input and output modes are `text/plain`, since the agent reads and writes text. An `agents/<name>/agent.json` in the 0.3 form is still read and converted.
  - **MCP replies:** the MCP bridge returns the agent's reply text, taken from the task's artifacts, instead of the whole task printed as a dictionary.
  - **A test** now fails when a dependency bump breaks the routes; until now the only sign was a line at startup.
- **MATE did not start on a new MySQL database** (#178) - the schema was never created on a new MySQL database, so the server ran without tables.
  - **The migrations stopped at V001.** MySQL takes a default on a `TEXT` column only as an expression (`DEFAULT ('x')`), and the `credentials` unique key was longer than MySQL's 3072 bytes. Twenty later migrations then failed on the missing tables or on `ADD COLUMN IF NOT EXISTS`, which MySQL does not have.
  - **The fix edits the released MySQL files**, which the guide otherwise rules out. Those statements never ran on any MySQL, and nothing re-runs a version that is already recorded.
  - **The credentials key now takes the first 255 characters** of `credential_key`.
  - **Re-runs skip indexes that exist.** On MySQL, a re-run now skips "Duplicate key name" errors, as it already skipped duplicate columns.
  - **The agent server kept no sessions on MySQL.** It did not recognise the `mysql+pymysql://` session URL and fell back to an in-memory store, which also failed to start, so every new chat failed. Sessions are now stored in MySQL through `aiomysql`.
  - **Checked** on a fresh MySQL 8.0: all 42 migrations at startup, every dashboard page, prices, dollar budgets and alert rules, and a conversation, which was stored and priced.
- **`DB_TYPE=mysql` failed at startup on a default install** - MATE connects to MySQL with `pymysql`, and ADK keeps sessions on MySQL with `aiomysql`, but both were commented out in `requirements.txt` and missing from `requirements.lock`, so the server stopped with `No module named 'pymysql'`. Both are now installed, like the PostgreSQL drivers (#178)
- **The Visual Builder's History button did nothing** - the agent form on the Visual Builder has a History button, but the page loaded neither the version history panel nor its script, so clicking it raised an error. It now opens the agent's version history, as on the Agents page
- **`shared/migrate.py` without a `.env` looked for PostgreSQL** (#157) - run on its own, the migration runner fell back to `DB_TYPE=postgresql` and, for SQLite, to `mate_agent.db` relative to the working directory, while the application uses SQLite and `my_agent_data.db` in the project root. `migrate.py status` and `run` therefore failed with "No database engine available", or migrated a different file. The runner, the database client, the session store and the dashboard now read the database settings from one place
- **MySQL sessions used port 5432** (#157) - with `DB_TYPE=mysql` and `DB_PORT` unset, the application database used 3306 but the ADK session store 5432
- **Alerts from a global rule read "global None"** - every message from a rule with the global scope began "global None …", in emails, webhooks and, since the Slack and Discord destinations, in chat. It now says "all agents". The `message` text of existing HTTP and email alerts changes accordingly; `scope` and `scope_id` in the payload do not. The fallback alert's message now reads "The fallback model answered for … N times …"
- **The widget showed agent server errors cut off** (#229) - the widget chat route copied every header of the agent server's `/run_sse` reply, `Content-Length` included, and put its session event in front of the body, so an error reply ran past its length and was cut off, with an SSE line in front of the JSON. It no longer copies `Content-Length`, `Content-Encoding`, `Transfer-Encoding`, `Connection` or `Keep-Alive`, and adds the session event only to a successful reply, so the widget can read an error's detail
- **The Documentation page's API tab pointed at port 8000** (#240) - Swagger and ReDoc were loaded from the dashboard's host on a hard-coded port 8000, so with the dashboard published on another port (Docker `-p 9000:8000`) the tab showed nothing. They now load from the auth server's own `/docs` and `/redoc`, which already forward to the agent server. Thanks to @ningyixi
- **Help panel links to `https://dashboard/docs`** (#234) - the help agent often rewrote the `/dashboard/docs?...` links its tool gave it as `https://dashboard/docs?...`, which the panel treated as an external site and opened on a host that doesn't exist. Such links (and `//dashboard/...`, `dashboard/...`) are now turned back into `/dashboard/docs` before the answer is shown. Thanks to @ningyixi
- **An empty Work Room offered non-admins a link to create an agent** (#239) - the link led to the Agents page, which sends non-admins back to the Work Room. It is now shown to admins only; others are told to ask an admin. Thanks to @ningyixi
- **Notifications ignored their duration** (#242) - `showNotification` always closed after 5 seconds, so the Triggers page's test-fire result, meant to stay 8 seconds, went as fast as the rest. It now takes the duration, 5 seconds by default. Thanks to @kocaemre
- **The Visual Builder's Add MCP Server and new agent dialogs were always dark** (#245) - they used fixed dark colors and now use the dashboard's theme colors, so they follow the light theme. Thanks to @CRYPTONIKAV
- **Icon-only buttons on every page had no name for screen readers** (#246) - the agent server's Start, Stop and Restart, the sidebar toggle, and the close buttons of the tokens dialog and of notifications now have an `aria-label`. Thanks to @CRYPTONIKAV
- **The Integrations page showed the Control Room sidebar** (#237) - `/dashboard/integrations` was missing from the Studio pages in `base.html`, so it opened with the Control Room menu and its own item was nowhere to be seen. Thanks to @sammist2
- **Rate Limits had an Alert webhook URL field that did nothing** (#241) - budget alerts moved to the Alerts page in V026, which copied the old URLs into alert rules, but the form still offered the field. It is gone; the column stays, and saving a config through the dashboard now clears it. Thanks to @cestercian

### Security

- **A widget admin key could change another agent's files** - the widget admin file routes took any `store_name` for an upload and deleted any file search document by id, so the admin key of one widget could add files to, or delete files from, any agent's stores, in any project. `POST /widget/api/files/upload` now refuses a store not linked to the key's agent (`404`), and `DELETE /widget/api/files/{id}` answers "File not found" for a file in such a store
- **Any signed-in user could fire a trigger** - `POST /triggers/{id}/fire` without the trigger's key fell back to dashboard login, which accepts any user, not only admins, and the route sits outside `/dashboard/api`, where admin-only access is enforced. Without the key, firing a trigger now needs an admin (`403` otherwise); callers with the fire key are unchanged. See `docs/dev/trigger-engine.md`
- **"My Usage" showed every user's usage** - the usage page is open to people without the admin role, as **My Usage**, but it rendered the figures of the whole installation: totals, the busiest agents, cost by agent and project, ratings and latency, and in the **Raw Data** view the last day's model calls of every user, with their user IDs. The page now narrows every figure to the signed-in user's own traffic unless they are an admin; ratings are those given in their own conversations. The APIs behind the page were already admin-only
- **Confirmation dialogs showed names as HTML** - `showConfirm` put its title, message and button labels into the page as markup, and some messages carry a name someone else chose (an imported template, a rate-limit scope such as a widget visitor's user ID). They are set as text now
- **The agent and Google Drive MCP servers needed no login** (#231) - every route of `/agents/<name>/mcp` and `/gdrive/mcp` but the health check answered without credentials. Anyone who reached the server could run the agents in `MCP_EXPOSED_AGENTS` on its provider keys, outside per-user budgets and the agent's `allowed_for_roles` (the call reaches the agent over A2A without the caller's identity), and could list, search and read Google Drive files, sharing permissions included, through the server's service account. Both now take the callers the OpenAI-compatible API takes: a personal access token (`Authorization: Bearer mate_pat_...`), Basic auth, the login token or a dashboard session, of an admin or a user with a role in `ALLOWED_API_ROLES`; an agent's routes also require a role the agent allows, and an agent with none is admin-only. Without credentials they answer 401, without access 403. **MCP clients that connected without credentials, including other MATE instances that use these agents through `mcp_servers_config`, now need a token**; `${VAR}` in `headers` keeps it out of the config. See `docs/dev/mcp-servers.md`
- **An empty `AUTH_PASSWORD` let anyone log in with empty fields** - `.env.example` lists `AUTH_USERNAME` and `AUTH_PASSWORD` empty, and `os.getenv` returns `""` for them rather than its default. So the Quick Start's `cp .env.example .env` configured an empty username and password, and both the login form and Basic auth (`curl -u ":"`) were accepted, admin APIs included. The production check looked only for the default password `mate`, so it let an empty one through, also with `MATE_ENV=production`. Empty values now count as unset: the built-in account is `admin` / `mate`, which development warns about and production refuses at startup. An empty password never matches, whatever is configured. The credentials are read in one place, `shared/utils/settings.py`
- **Python in the Work Room canvas runs in the sandbox** - HTML and JavaScript already ran on the sandboxed canvas page, but Python ran in an unsandboxed frame on MATE's origin. An agent writes that code, so instructions planted in what it reads (a web page, a document) could produce Python whose `js` module acted as the person who clicked **Run**: an admin's session could create users or read agent configs, keys included. Python now runs on the sandboxed page too, where it can reach neither the dashboard nor MATE's storage; **Open in new tab** also runs Python there, instead of treating it as JavaScript.
- **CSP allows scripts from jsdelivr and cdnjs only by path** - `script-src` allowed the whole of `cdn.jsdelivr.net` and `cdnjs.cloudflare.com`, which serve any npm package or GitHub repository, so an HTML injection could load the attacker's own script even under `enforce`. The policy now lists each library's path with its version (Chart.js, Monaco, React and React Flow, markdown-it, Swagger UI, Redoc, Ace), and a test fails on a template script it does not cover. `'wasm-unsafe-eval'` is gone from the dashboard's policy, since Pyodide no longer runs there. A custom template that loads another script from those CDNs needs its path in `CSP_EXTRA_SOURCES`
- **OpenRouter prices are checked before use** - a price that is not a finite number from 0 to $0.1 per token is skipped, so a NaN in the list can no longer make every sum over a model's calls NaN and with it the dollar budgets, and the list is read up to 25 MB
- **Playground runs are audited** - each run writes `evals.playground_run` with the admin who started it, the mode, and each variant's model and version; changed instructions are recorded by length and hash, not as text. The runs themselves are logged under the eval user, so this is what ties them to a person
- **CSP no longer allows `unpkg.com` and `d3js.org`** - the only page that loaded from them, `templates/graph.html` (a graph view no route served), is removed. A custom template that loads a script from either host now needs it in `CSP_EXTRA_SOURCES`
- **CSP: `enforce` now blocks inline scripts without the nonce, and inline handlers** (#124) - every response gets a fresh nonce, and the policy allows inline scripts only with it and no inline `onclick=` handlers. Without `'unsafe-inline'`, the policy stops an injected script rather than only limiting where it loads code from. `CSP_MODE=enforce` enforces it; in 1.4 it enforced a policy with `'unsafe-inline'`. `CSP_MODE=report-only` (the default) reports against it and blocks nothing; it is also the way back if a page breaks under `enforce`. ADK's dev UI, whose markup is not MATE's, keeps `'unsafe-inline'`. Handlers become `data-click` actions (`static/js/csp-actions.js`), which call only functions the page allows. Converted: the layout every dashboard page shares, the login page, the overview, the Agents page and the Visual Builder with all their modals, the monitoring pages (alerts, audit logs, guardrail logs, sessions, traces, rate limits, integrations, triggers), evals, usage, users, migrations, docs, the template gallery and the wizard pages (leads, orders, pricing), and the Work Room, the widget chat and admin pages and the standalone chat: every page. The Work Room canvas runs agent code on a page of its own (`/dashboard/workroom/canvas`) whose policy sandboxes it, so that code keeps its inline scripts, `onclick=` and CDNs once the dashboard's policy is strict. A library from a CDN no list names (`cdn.plot.ly`) now loads in the canvas too. The admin Swagger UI's inline script gets the nonce, and the agent wizard (`/wizard/embed`) takes its `frame-ancestors` from the partner's allowed origins: it had the dashboard's `frame-ancestors 'self'`, so under `CSP_MODE=enforce` no partner site could frame it. Doing so also fixed:
  - the token list's Revoke button, which put the token name into a JavaScript string unescaped;
  - the file search store list, which did the same with store names;
  - the wizard leads list, which did the same with the company name a visitor typed into the wizard;
  - the integrations list, which showed labels, agent names and team IDs as HTML and put each row into an inline handler unescaped;
  - the usage log table and its details, which showed user IDs, agent and model names and error text as HTML (a widget visitor partly chooses their user ID);
  - the migrations page's notices, which showed a server error as HTML;
  - the widget admin panel's memory block list, which put block IDs into an inline handler unescaped
- **"Open in new tab" ran canvas code on MATE's origin** - the Work Room canvas opened an agent's HTML or JavaScript in a new tab as a `blob:` URL. A `blob:` page has the origin of the page that made it and no sandbox, so code an agent wrote, steered by a prompt injection for example, could call the dashboard API as whoever clicked. The tab now opens the sandboxed canvas page, whose code has no access to MATE
- **The image tool could be pointed anywhere through `tool_config`** - since the image tool moved to LiteLLM (unreleased), every `tool_config.image_tools` key but a short denylist reached `litellm.aimage_generation`. An agent steered by a chat into `update_agent` could set `mock_response` to an internal URL, which the tool then downloaded and saved as an artifact (cloud metadata, the ADK server), route every prompt to an outside logging host, or point Bedrock at its own endpoint. Only image parameters pass now (`size`, `quality`, `n`, `style`, `aspect_ratio`, ...), and an image URL from a provider is downloaded only over http(s), without redirects, at most 25 MB and not from a private address (`IMAGE_ALLOW_PRIVATE_NETWORK` allows it for a local model)
- **`/images/mcp` needed no login** - its tools spend the server's provider keys, and the Nano Banana tool took the model and request parameters from the caller. Every route but the health check now needs a signed-in caller, callers can no longer choose the model, and the public health check no longer names the default model or missing keys. The image MCP server had also been off since the image tool change, whatever keys were set: its startup check read fields the setup check no longer returns
- **Notifications rendered their message as HTML** - `showNotification` put its text into the page as markup, and some messages echo server or user input (an error naming the model you typed). It is set as text now, for every dashboard page
- Image generation errors given to the agent carry the first line of the provider's message, not LiteLLM's traceback and server paths, which stay in the log

## [1.4.0] - 2026-10-05

Every deployment should upgrade: the built-in admin account was refused by
admin-only agents on a new installation, a disabled webhook trigger still ran,
and two pages could run script stored by a widget visitor or a widget key's
holder. The release also brings a **fallback model** for provider outages, a
**Content-Security-Policy** (Report-Only), the **documentation inside the
dashboard** with a **help agent** behind a ? button, and memory blocks that
honour their Read-only and Character Limit settings.

Migrations V034 to V036 apply on startup. V035 replaces a Tavily API key that
older seeds wrote into agents' MCP URLs with `${TAVILY_API_KEY}`; set that
variable if an agent uses Tavily.

**Before upgrading:**

- Install from `requirements.lock` (`pip install -r requirements.lock`); Docker
  and CI already do. `requirements.txt` is now only the list of direct
  dependencies, and SQLAlchemy is pinned below 2.1.
- With `MATE_ENV=production`, the server exits at startup when it cannot reach
  the database instead of serving an empty dashboard, and ADK's dev UI at
  `/dev-ui` is off unless `ADK_DEV_UI=true`.
- A memory block marked Read-only can no longer be changed or deleted, and a
  value longer than its Character Limit is refused, whether the write comes
  from an agent, the dashboard, the widget admin API, a trigger or a template
  sync. An agent that relied on writing such a block now gets an error; untick
  Read-only or raise the limit if that write is wanted.
- Saving a trigger with an invalid cron expression, an `http_callback` without
  a URL, or an email output without a recipient or `SMTP_HOST` is now a `400`.
  Existing triggers like that keep their config, but their runs are recorded
  as errors instead of `ok`.
- `docker-compose.yml` now loads `.env` into the container, so every setting
  in it reaches MATE, and `DB_TYPE` and `ARTIFACT_SERVICE` come from it
  (defaults `sqlite` and `local_folder`; it used to force `supabase`).
- The Slack integration's **Mention-only** box is gone. It was never read: in
  channels the agent has always answered only when mentioned.
- `python shared/migrate.py rollback` is removed; it failed for every
  migration. Reverse a change with a new migration or restore a backup.

### Added

- **Documentation in the dashboard** - the documentation was a folder of Markdown files nobody saw from inside the product, and it drifted from the code. It now lives in `docs/` and is served at `/dashboard/docs` with search: user guides, developer guides, and a reference (configuration, HTTP API, tools, database) that `scripts/gen_docs.py` generates from the code. CI fails when the reference is stale and warns when code covered by a guide changes without the guide. The feature guides from `documents/` moved into `docs/`; pages not yet re-checked against the code are marked as such. See `docs/dev/documentation.md`
- **Content-Security-Policy** - MATE sent no CSP, so an injected script could load code from any host and send data to one. Every page now gets a policy that limits scripts, styles, fonts and connections to MATE itself and the CDNs its templates use, forbids plugins and `<base>` rewrites, and lets only MATE frame the dashboard. The widget chat page takes its `frame-ancestors` from the widget key's allowed origins when `WIDGET_ORIGIN_STRICT` is on, covering the same sites as the origin check, so once enforced it also stops a site that hides its referrer. It ships as `Content-Security-Policy-Report-Only` (`CSP_MODE`): nothing is blocked, and violations are logged once each through `/csp-report`. `CSP_EXTRA_SOURCES` adds hosts a deployment needs. Inline scripts are still allowed; removing them is the next step. See `docs/dev/content-security-policy.md` (#124)
- **Fallback model** - when an agent's model failed, the person chatting saw an error, even with healthy providers one config field away. An agent can now name a **Fallback Model** (agent modal, visual builder, or `fallback_model` on the agents API). A request whose model call fails because the provider is unavailable (a timeout, a connection failure, a 5xx or a 429) is re-run once on it, and the answer goes back without an error. Errors the request itself causes, such as a content-policy refusal or an oversized context, do not fall back, so a refusal cannot be used to get past the primary provider's filters. Guardrails and token logging apply to it as to any answer, usage logs book its tokens under the fallback model, and each fallback leaves a warning and an `agent.model_fallback` audit entry. The fallback is reached through the provider env vars, never the agent's own base URL and key. Works on both runtimes. Migration V034. See `docs/user/fallback-model.md` (#41)
- **Suggest a fix can change the memory blocks the agent read** - when a wrong answer came from a block, such as outdated opening hours, the fix could only patch the instruction around it. The suggestion now also lists the blocks the agent read in that answer (from the rated turn, or by running the test case once in memory), and the model may revise the values of the ones you tick; read-only blocks are never offered. The check runs the suite with the new values standing in for the stored ones inside the in-memory run, without writing them, and warns which other agents of the project share the blocks. Apply is refused if a block changed meanwhile, and writes each block as a block version under your name, listed in the audit entry. See `docs/user/evals.md` (#136)
- **Evals against a stored version on the LangGraph runtime** - with `AGENT_FRAMEWORK=langgraph`, running an eval against a version, a suite run and "Check against suite" returned `501`. They now build the graph from the version's snapshot, with sub-agents from their current config, and run it against an in-memory checkpointer, as the ADK runtime does. The deployed graph, the LangGraph session tables and the configured artifact storage are untouched, and RBAC is skipped for the eval run on both runtimes. See `docs/user/evals.md` (#123)
- **Help agent** - a **?** button on every dashboard page opens a chat with `mate_help`, a built-in agent that searches and reads MATE's documentation through the new `docs` tool and knows which page you are on. Admins get every section with links to the Documentation page; other users get the user guides only. Migration V036 creates it in its own MATE Help project, open to the admin and user roles, with no model set, so it uses the server's default until an admin picks one; it is only created when no agent of that name exists. See `docs/user/help.md`
- **The database in `/health`** - `/health` now answers `503` with `"database": "unavailable"` when the database cannot be reached, so the Docker `HEALTHCHECK` and orchestrators notice. PostgreSQL and MySQL are retried at startup (`DB_CONNECT_RETRIES`, default 5, 3 s apart) for a database that starts after MATE, and with `MATE_ENV=production` the server exits if it still cannot connect (#144)
- **Hashed lock file** - `requirements.lock`, compiled with uv for Python 3.11 on every platform, pins every package with hashes. Docker, CI and the Quick Start install from it, so rebuilding the same commit can no longer pick up a breaking release. The README says how to regenerate and upgrade it (#143)

### Changed

- **ADK's dev UI is off in production by default** - `/dev-ui` is a debugging tool that shows admins every event, tool argument and session state, runs on the dashboard's origin, and needs `'unsafe-eval'`. With `MATE_ENV=production` it is no longer served unless `ADK_DEV_UI=true`; elsewhere nothing changes. The CSP only allows `eval()` there while it is served. The dashboard's Chat button already opens the Work Room, so nothing in the dashboard depends on it
- **The Slack integration's Mention-only option is removed** - the form saved it but nothing read it: in channels the agent always answered only when mentioned, plus direct messages. The Slack guide says so (#154)
- **`migrate.py rollback` is removed** - it looked for `R<version>` files no migration ships, in the wrong folder, so it failed for every migration. The CLI now says to write a reversing migration or restore a backup (#156)
- The dashboard's old dev UI chat side panel is removed; nothing could open it, as the Chat button opens the Work Room

### Fixed

- **Memory blocks ignored Read-only and Character Limit.** Both were stored in a block's metadata and never checked. Changes, deletes and restores of a read-only block are now refused unless the write clears the flag, as is a value over the limit, with `error_code` `read_only` or `too_long` and a message an agent can act on. The dashboard's edit form now saves the Read-only, Character Limit and Preserve on migration fields it always sent, a trigger whose answer cannot be written to its block fails the run instead of dropping the answer, and template sync skips such blocks and lists them in the sync dialog. Importing agents with overwrite still replaces blocks directly (#153)
- **Triggers reported success when nothing was delivered or scheduled.** An invalid cron expression, an `http_callback` without a URL and an email output without a recipient or `SMTP_HOST` were saved without complaint, and their runs recorded as `ok`. Create and update now answer `400` with the reason (update only checks when it changes the type, schedule or output, so rotating an older trigger's key still works), and such a run is recorded as an error with the agent's answer kept (#151)
- **`docker-compose` did not pass `.env` to the container**, so LLM API keys and every setting not listed under `environment:` never reached MATE. It is loaded with `env_file` now (optional), and the explicit entries still win. `DB_TYPE` and `ARTIFACT_SERVICE` are taken from `.env` instead of being forced to `sqlite` and `supabase`, and `DB_PASSWORD` is no longer required (#159, #163). Thanks to @cestercian
- **The agent server was started with `python` from `PATH`** instead of the interpreter running the auth server, so in a virtualenv it could start without MATE's dependencies. It uses `sys.executable` now (#155). Thanks to @cestercian
- **Migrations failed on a fresh PostgreSQL database and on schemas made by `create_all`.** V002's seed relied on a unique constraint the `MemoryBlock` model lacked, so when the ORM created the table first every insert failed; the model declares it, V002 adds it when missing, and `create_all` only runs after migrations succeed (#145). On tables made by `create_all`, which have no database-side defaults, V001 to V003 and V036 left NOT NULL timestamps and flags to the database and failed (V036 was even recorded as applied on SQLite without creating the agent); they set every such column themselves now, and the V001 and V003 agent seeds only insert missing agents instead of overwriting ones an admin may have edited
- **`migrate.py create` wrote a single dialect.** It now writes the new file into `sqlite/`, `postgresql/` and `mysql/`, numbered after the highest version in any of them, and `gen_docs.py --check` in CI fails while a version is missing from a dialect (#156)
- **The server ran without a database after a rebuild** - SQLAlchemy 2.1 made `postgresql://` select psycopg 3, which is not installed, so the first image built after its release could not open the database and the dashboard silently showed nothing. SQLAlchemy is pinned to 2.0, and the sync engines name `postgresql+psycopg2://` explicitly
- **The Gemini image generation setup check always failed** with `google-genai`; it called the old `google-generativeai` API and now creates a `genai.Client`
- **Script errors on the visual builder and the API docs page** - with no project selected the builder rendered `None` into its script and stopped, and the API docs page called a function before defining it
- **The last items of the sidebar were hidden on phones**, Documentation among them; the mobile drawer now fits the visible screen

### Security

- **Script in a widget's config** - the widget chat page put the key's config into an inline `<script>` with `json.dumps`, which leaves `</script>` intact. Whoever holds a widget's admin key could set a title that closed the script and ran their own on MATE's origin, the dashboard's, when an admin opened the widget preview. The config, agent name and key are rendered with `tojson` now
- **Script in the dashboard home's Recent Activity** - the list put an audit entry's actor, action and resource into the page unescaped. The actor can come from a chat: a widget visitor picks their own `user_id`, which an RBAC denial (and now a model fallback) records. A visitor could thus store script that ran when an admin opened the dashboard. The fields are escaped now, as on the Audit Logs page
- **The built-in admin account was not an admin to agents.** The `AUTH_USERNAME` account administers the dashboard, but its `users` row was created with only the `user` role, so on a new installation every admin-only agent refused it and no agent could write memory blocks for it. The row is now created with `admin` and `user`, and `admin` is added to an existing row that lacks it (#152)
- **Disabled webhook triggers still fired.** `is_enabled` was only checked for cron triggers, so a switched-off webhook trigger still ran when its URL was called with a valid key. `POST /triggers/{id}/fire` now answers `409` for a disabled trigger, after authentication and the signature check. Test-fire from the dashboard still runs it (#150)
- **A Tavily API key was shipped in seed data** - the V001 seed, three agent templates and the docs carried a real key in the Tavily MCP URL. They now use the `${TAVILY_API_KEY}` placeholder the MCP loader fills from the environment, and V035 swaps the key out of agents seeded with it
- **`/csp-report` and the widget allowlist were hardened** - the anonymous report endpoint refuses bodies over 16 KB before reading them, ignores malformed fields instead of failing with a `500`, and logs at most 100 violations per 10 minutes. A non-string entry in a widget key's allowed origins no longer makes the chat page a `500`, and an unrecognised `ADK_DEV_UI` value no longer turns the dev UI on in production
- **Help answers could link off-site** - a link starting with `/\`, which browsers read as `//host`, passed as a local link in the help panel; it is refused now

## [1.3.3] - 2026-09-27

Restores editing agents from the Agents page, broken since 1.3.0: the Edit, Copy
and Delete buttons there and in the visual builder did nothing. It also brings
**memory block history**: every write to a block, by an admin, the widget admin
API, an agent or a trigger, is recorded with who made it, and any version,
including a deleted block, can be restored from the dashboard.

Migration V033 applies on startup. History starts with this release; a block's
value from before it is recorded the first time the block changes.

### Added

- **Memory block history and restore** - a memory block's old value used to be gone once overwritten, whoever overwrote it: an admin, the widget admin API, a trigger, or an agent steered by a chat message. Every write now records a version with the block's label, value, description and metadata and who made it (`agent:{name} user:{id}` for an agent's tools, `widget_admin:{key id}`, `trigger:{id}`, the dashboard user, `import`). Writes that change nothing record none, and the last 20 versions per block are kept. A block written before this release gets its prior state recorded the first time it changes. The Memory Blocks modal gains **History** with **Restore**, and a list of **Deleted blocks**, which come back under their old ID. A restore is a new version and an audit entry, refused if another block took the label meanwhile. Migration V033. See `documents/DYNAMIC_MEMORY_INSTRUCTIONS.md` (#122)

### Fixed

- **Edit, copy and delete did nothing on the Agents page.** A line lost from `agent-forms.js` in 1.3.0 left the script unparseable, so none of its functions existed, the config modals included, and the browser only logged a syntax error. A test now parses every dashboard script with `node --check` when Node is installed

## [1.3.2] - 2026-09-27

A security release: every deployment should upgrade. A dynamic subagent now
keeps its parent's approvals and guardrails, not only its tool set, and the
Users page no longer runs script from a visitor's user id. It also brings
**Suggest a fix**: from a failing test case or a thumbs-down, a model proposes a
revised instruction, which is checked against the eval suite before an admin
applies it.

**Before upgrading:** a tool listed in an agent's `require_confirmation` can no
longer run inside that agent's dynamic subagents, which have no one to approve it.
If an orchestrator delegated such a tool, it now has to call it itself.

### Security

- **A dynamic subagent dropped its parent's approvals and guardrails.** The fix in 1.3.0 limited a subagent to the tools its parent holds, but not to the terms it holds them on. A tool the parent may only run after a person approves it (`require_confirmation`) reached the subagent without that requirement, and the parent's guardrails did not apply to the subagent's model at all: guardrails are looked up by agent name, and a subagent is a fresh name with no config of its own. A subagent now inherits `require_confirmation`, so a tool that needs approval cannot run inside one, and runs under its parent's input and output guardrails. Prompted by a comment on the 1.3.0 release discussion about identities regenerated mid-session
- **The Users page could run script from a user id.** Its row and button handlers put the id between single quotes with an escape that left quotes alone, and user ids include widget visitors', which the visitor partly chooses. They are now passed as JSON, as on the other pages 1.3.1 fixed
- **The remaining dashboard click handlers pass their arguments as JSON** - file search, agent builds, templates, evals, rate limits, system jobs and usage logs quoted values by hand, as the pages fixed in 1.3.1 had; the values there are set by admins. Thanks to @tayfuryldz, whose PR (#128) was the first community contribution through the new `good first issue` list

### Added

- **Suggest a fix for a bad response** - from a failing test case or a thumbs-down, a model proposes a revised instruction for the agent with a short reason. It can be edited, then checked: the agent's whole suite runs in memory with the current and the suggested instruction, results side by side and regressions highlighted. Apply is enabled only for the text that was checked and is a normal edit - a new version, an audit entry naming what prompted it, a reload - refused if the instruction changed meanwhile. Only the instruction can change, whatever the model or the request says; users' questions and comments reach the model as quoted data. Memory blocks are left alone for now: they are shared by the project's agents and not versioned. Uses `EVAL_IMPROVE_MODEL`, or `EVAL_JUDGE_MODEL`. See `documents/EVALS.md` (#112)

### Fixed

- **Ratings from the Work Room were refused for non-admins.** Rating a reply, and since 1.3.1 adding a note to a thumbs-down, posts to `/dashboard/api/feedback`, which the dashboard authz middleware did not allow for non-admins; the chat ignored the `403`, so the thumb lit up and nothing was recorded. It is now allowed alongside renaming a conversation

### Changed

- A callback branch in `AgentManager` that could never run is removed, with the `parent_agent_type` parameter only it read. Its comment claimed LLM agents under a graph ran without RBAC and guardrails; they never did, and a test now keeps it that way

## [1.3.1] - 2026-09-26

A security release: every deployment of 1.2.0 or 1.3.0 should upgrade. It also
makes evals score the version you select rather than the deployed agent, and
turns a user's thumbs-down, with their note on what was wrong, into an eval test
case in one click.

**Before upgrading:** the server-side browser now refuses private, loopback and
link-local addresses. If your agents browse an intranet, set
`BROWSER_ALLOW_PRIVATE_NETWORK=true`. Signed-in users who are not admins keep the
Work Room but can no longer call the dashboard's admin APIs.

### Security

Details, and what to rotate after upgrading, are in the security advisory [GHSA-35hg-8vcr-5h6h](https://github.com/antiv/mate/security/advisories/GHSA-35hg-8vcr-5h6h).

- **The interactive browser websocket required no login.** It now requires a signed-in session and serves only that user's own browser. The server-side browser, including agents' browser tools, no longer loads private, loopback or link-local addresses (`BROWSER_ALLOW_PRIVATE_NETWORK=true` lifts this for intranet deployments)
- **Chat replies could run script.** The widget, Work Room and standalone chat now escape an agent's reply before rendering its markdown, and allow only http(s) links. The dashboard no longer keeps the password in the browser
- **A signed-in user who was not an admin could act as another user** on the agent server, and **read admin-only dashboard data**. The proxy now pins a non-admin to their own user id, and dashboard reads require admin outside the Work Room's own routes
- **Artifacts were readable without a login.** They now require the widget's key or a login, for the owner or an admin
- Agent changes made through the widget admin API are now versioned and audited
- **RBAC let a new user's first denied request through.** The ADK RBAC callback allowed any request whose check raised, "to prevent system breakage". A newly created user came back from `get_or_create_user` detached from its session, so reading its roles to log a denial raised — and the denial became an allow. The first request of every new user to an agent they may not use went through, which under the secure default includes every agent with no roles configured. The new user is now loaded before its session closes, and both runtimes deny when the check cannot complete; the LangGraph hook had copied the fail-open deliberately
- **An agent's endpoint key reached the browser and the model.** 1.2.0 masked the key in the export, but the agent list that `GET /dashboard/api/agents` returns and the Agents page embeds, the version history, the rollback response and the `read_agent` tool all carried it in clear. The list and history are readable by any signed-in user, not only admins, and `read_agent` hands its result to the model. All four now return the same `__stored__` sentinel the edit form already sends back to keep the stored key; `${VAR}` references still show as written. Stored keys and version snapshots are unchanged, so saves, rollbacks and evals keep using the real key

### Added

- **Turn a thumbs-down into an eval test case** - a 👎 used to show up only as a number in the satisfaction rate, with no way to see which responses earned it. The Evals page now lists rated-down responses with the user's question, the agent's answer and the visitor's comment, read back from the session by invocation id on either runtime. **Add to evals** opens the test case form prefilled with the agent and the question, defaulting to `llm_judge`, with the rated answer shown for reference. A test case records the rating it came from (`test_cases.source_feedback_id`, migration V032), so the same response is not added twice. The list is admin-only. See `documents/EVALS.md` (#109)
- **Say what was wrong after a thumbs-down** - the rating endpoints always accepted a comment, but no chat sent one, so the owner learned *that* an answer was bad and never *why*. After a 👎 the widget and the Work Room now show an optional note under the message. The rating is recorded on the click as before; a note, if sent, is added to the same rating. Skip, Escape or an empty note close it, and switching to 👍 removes it. Translated into all 17 widget languages

### Fixed

- **"Score against version" scored the deployed agent.** Evals called the live runtime by agent name and filed the result under whichever version was selected, so scoring version 1 while version 2 was live scored version 2 — and the score history and regression alert compared numbers that were only right for the version active at the time. The agent is now built from the selected version's snapshot and run in memory, the way ephemeral subagents run, without touching `agents_config` or the deployed agent. Its sub-agents come from their current config. On the LangGraph runtime this returns `501` instead of silently running the deployed agent. See `documents/EVALS.md` (#111)
- **Evals were refused on admin-only agents.** An agent with no roles configured is admin-only, and evals ran as a plain `eval_runner` user, so RBAC refused them and the eval scored the refusal instead of an answer. Eval runs are started by an admin and now skip RBAC, keyed on a context variable set only inside the in-process run
- **An agent's own endpoint was ignored on the ADK runtime.** `initialize_agent_from_config` builds the dict it hands to `create_model_from_agent_config` field by field, and `model_base_url` and `model_api_key` were not among the fields. An agent pointed at an OpenAI-compatible endpoint (1.2.0) therefore reached the provider's default host with the provider env key instead, on the default runtime. The LangGraph runtime was not affected. The tests exercised `create_model_from_agent_config` directly, never the build path the runtime uses; one now does
- **Ratings in standalone builds went nowhere.** A standalone build uses the Work Room's chat script, which offered 👍/👎 and posted them to `/dashboard/api/feedback` — a route the standalone server does not have. Every rating was a silent 404, while the thumb lit up as if it had been recorded. A standalone build has no dashboard to read ratings in either, so the buttons are now not shown there; the Work Room is unchanged (#113)

## [1.3.0] - 2026-09-26

A MATE agent can now sit behind the coding tool you already use. OpenCode, Cline,
Continue and Roo can call it as a model over `/v1/chat/completions` — including
their own client-side tools and screenshots — while RBAC, rate limits, cost
tracking and guardrails still apply. An orchestrator can also fan work out to
short-lived subagents that never hold more tools than it does.

### Security

- **A subagent can no longer exceed the tools its parent holds.** `_build_subagent_tools` equipped a child with any tool family named in a subtask, defaulting to enabled when the parent had no such entry — so the orchestrator's prompt decided the child's privileges rather than the parent's configuration. Since that prompt can be influenced by anyone talking to the agent, a child with `execute_shell_command` running as the server user was one injected instruction away. The widget guard did not help: it keys off the agent name, and a subagent gets a fresh one, so an agent refused the executor for being widget-exposed could obtain it on a child. The same route granted `delete_agent` and `place_order`. Child tools are now intersected with the parent's effective set, with the widget refusal inherited. Reported privately against 695c735 by Rafael Asor (Attenu), https://github.com/attenu-io/attenu-guard. No released version was affected: the delegation tool landed after v1.2.0 was tagged, so the issue existed only on `main`

### Added

- **Dynamic subagent delegation** (`subagent_delegation`) - an orchestrator agent can spawn ephemeral subagents and run them in parallel within a single turn. They execute in memory via `InMemorySessionService` and an ADK `Runner`, so they create no rows in `agents_config`; each is equipped only with the tools its subtask needs; and only the distilled result returns to the parent, keeping raw search and tool output out of the root agent's context window. Token usage is recorded against the parent session and user. Configurable per agent from the dashboard. See `documents/DYNAMIC_SUBAGENTS.md`
- **Real-time web search** - `google_search` uses the Tavily API when `TAVILY_API_KEY` is set, and falls back to DuckDuckGo when it is not
- **Client-side tool calling on the OpenAI bridge** - `/v1/chat/completions` now accepts `tools` and `tool_choice`, so an external coding agent (OpenCode, Continue, Cline) can hand a MATE agent the tools that only run on the caller's machine. They are declared to the model *alongside* the agent's own tools; when the model calls one, MATE emits OpenAI `tool_calls` with `finish_reason: "tool_calls"` and pauses the turn, and the caller's `role: "tool"` reply resumes it. Parallel calls are supported. Both runtimes carry it: on ADK a `ClientToolset` resolves the caller's declarations off `RunConfig.custom_metadata` into long-running tools on every LLM step, so no agent is rebuilt and no cache is invalidated; on LangGraph they become tools whose body interrupts the graph, with the compiled-graph cache keyed by the declared tool set. Only the exposed root agent receives them — a sub-agent must never hold more than its parent — and the agent's own tool wins any name collision. Requests without `tools` behave exactly as before. See `documents/OPENAI_COMPATIBILITY.md`
- **Rate limits on the OpenAI bridge** - with `RATE_LIMIT_ENABLED=true`, the per-user, per-agent and per-project limits and token budgets now apply to `/v1/chat/completions` as they already did to the dashboard chat and the widget. The user is the PAT owner and the project is the exposed agent's project; a blocked request gets `429` with a `Retry-After` header. One chat-completions request counts once against `requests_per_minute`, even when a tool-calling turn fans out into several runtime calls. See `documents/RATE_LIMITS.md`

### Changed

- **google-adk upgraded from 2.3.0 to 2.9.2**, and `google-genai` is now constrained to `>=2.19.0`. If you pin dependencies downstream, move both together

### Fixed

- **Image uploads were refused for models that can see perfectly well.** `model_supports_vision()` matched a handful of hardcoded substrings (`gemini`, `gpt-4o`, `claude-3`, `-vl`) and refused everything else, so the widget and proxy answered a legitimate upload with `400 The configured model does not support vision/images` for `gpt-4-turbo`, `gpt-4.1`, `claude-sonnet-4-5`, `llama-4`, `pixtral`, `gemma-3` and every model released after the list was written. Capability now comes from LiteLLM's model map, which MATE already depends on and which refreshes itself, and an image is held back only on positive knowledge that the model is text-only — anything unknown is allowed through for the provider to judge. A few genuinely text-only models LiteLLM has no opinion about (`gpt-3.5-turbo`, `deepseek-chat`) now fail at the provider instead of at MATE. The `/v1` bridge also stopped running this lookup on every request; it runs only when the turn actually carries an image

- **Screenshots sent to the OpenAI bridge were dropped on the floor.** A client attaching an image sent an `image_url` content part, and the bridge's text extraction kept only `type: "text"` — so the agent answered about a screenshot it had never received. Images now reach the runtime as `inline_data`, which both runtimes already consume. Only `data:` URIs are accepted (fetching a caller-supplied URL server-side would be an SSRF), images over 5 MB are refused, and anything that cannot be forwarded — including to an agent whose model has no vision support — is described to the agent instead of vanishing

- **Every conversation through the OpenAI bridge shared one session.** The agent session id was keyed on the md5 of the *first* message, which for any coding agent is a constant system prompt — so all of a user's conversations with an agent collapsed into a single session and leaked context into each other. The id now derives from the agent and the first *user* message, and deliberately not from the system prompt, which Cline and Roo rewrite when you toggle Plan and Act. A client that tracks its own conversations can pin the session outright with the `X-MATE-Conversation-Id` header. The `openai_sess_` prefix is unchanged, so usage still classifies as `api`
- **`usage` on the OpenAI bridge reported the whole conversation.** Tokens were summed across every row sharing the session id, so the figure grew monotonically and was wrong from the second turn on. It is now summed over the invocation ids of the turn actually being answered
- **Every answer on the OpenAI bridge arrived twice.** Both runtimes stream a segment as `partial` frames carrying deltas and then one final frame carrying the whole text; the bridge's delta tracker assumed the partials were cumulative, so the final frame did not extend what it had seen and was emitted again in full. The tracker now goes by the `partial` flag — deltas pass through, and the final frame contributes only what was never streamed — and treats an unflagged stream as cumulative, as before
- **Switching a conversation to a MATE agent mid-way failed the turn.** OpenCode lets you change model inside a conversation; the new agent then received a transcript ending in a `role: "tool"` result for a call another model had made, the bridge forwarded it as a function response, and ADK refused the whole message with `Function call not found for function response ids`, surfaced to the client as a generic stream error. The bridge now looks at what the agent's session actually holds before building the turn: a session with no history gets the transcript replayed once as text, and a tool result for a call the session never made is passed as text rather than as a function response
- **An assistant message with `content: null` was rejected.** Clients replay their own history, and an assistant message that only makes tool calls has no content, so the whole request failed validation with a 422
- **Streamed text could be duplicated.** The bridge's delta bookkeeping appended to the accumulator instead of replacing it, so after a segment that did not extend the previous one every later comparison failed and text was re-sent. The corrected logic is shared with `agent_invoke`
- **A runtime that refused the connection raised `UnboundLocalError`** from the stream's `finally` block instead of reporting the failure
- **Building an agent from the visual builder logged a spurious File Search traceback.** The builder stores `file_search` as a bare boolean toggle, while the tool factory expected a `{"enabled": ...}` dict and failed with `AttributeError: 'bool' object has no attribute 'get'`. A boolean is now normalised to the dict form

## [1.2.0] - 2026-09-02

MATE's control layer no longer requires that you built your agents in MATE, and
EU AI Act Art. 50 obligations — which applied from 2 August 2026 — are now met by
default on public chat surfaces.

### Added

- **External agents** - an agent can point at an OpenAI-compatible endpoint you already run, via `model_base_url` and `model_api_key` on the agent row. RBAC, guardrails, evals, config versioning, audit, cost tracking and the widget then apply to it like any other agent, with no new runtime paths. Both the ADK and LangGraph runtimes resolve the endpoint through the same function. See `documents/EXTERNAL_AGENTS.md`
- **MCP over HTTP** - an external MCP server entry with a `url` is reached directly over streamable HTTP (or `sse` for older servers), instead of spawning `npx mcp-remote` as a subprocess. `command`/`args` stdio servers are unchanged. See `documents/MCP_SERVERS.md`
- **`${VAR}` secrets** - any string in an MCP server entry, and an agent's endpoint key, may reference the server environment as `${VAR}`, keeping credentials out of the database and out of config exports. An unset variable skips the server or refuses to build the agent rather than sending the placeholder as a credential
- **AI disclosure (Art. 50)** - the widget and standalone builds tell people they are talking to an AI. Wording is per-agent and translatable; there is no on/off switch, only a waiver field that hides the notice and records why, so the decision and its justification cannot come apart. Setting or clearing a waiver writes its own audit entry. See `documents/AI_ACT.md`
- **Marking of generated images (Art. 50(2))** - generated PNGs carry an XMP packet declaring the IPTC digital source type `trainedAlgorithmicMedia`, written before the artifact is saved so every copy carries it. All three image generation paths mark
- **`documents/AI_ACT.md`** - what applies when, and what MATE does and does not do about it
- **Integration test against a live endpoint** - a stub OpenAI-compatible server on localhost proves the configured host, credential and `usage` object actually cross the wire. Streaming needed no translation layer; the test asserts that rather than assuming it

### Changed

- **`MCPToolset` renamed to `McpToolset`** - ADK 2.3 keeps the old name as a subclass that only warns and delegates, so this is behaviour-identical and silences the DeprecationWarning
- **Compliance wording corrected** - `audit_service` described itself as "for EU AI Act compliance" and the README called the audit log "EU AI Act retention-aware". An append-only log is *evidence toward* Art. 12 record-keeping; compliance is a property of a deployed system and its operator, not of a log

### Fixed

- **README demo links** - the murder mystery link was published without its widget key, so the page rendered with nothing to interact with, and defaulted to Serbian. The section headline pointed at the site root, which redirects to an authenticated dashboard, so a visitor arriving from GitHub met a login form

### Security

- **A provider key no longer follows an agent to a third-party host.** An agent with a custom `model_base_url` and no key of its own is given a placeholder rather than left to LiteLLM's fallback, which would have read `OPENAI_API_KEY` and sent it to whatever that URL names
- **An unresolvable `${VAR}` refuses to build the agent** instead of falling back, for the same reason
- **Stored endpoint keys never reach the browser** - API responses carry a sentinel, and saving a form with the sentinel unchanged leaves the stored value alone. A `${VAR}` reference is not a secret and is shown as written. Templates carry an endpoint but never a credential

## [1.1.0] - 2026-09-02

Everything shipped since 1.0.9. Highlights: a second agent runtime (LangGraph), an
OpenAI-compatible API so external coding tools can drive MATE agents, Slack, a code canvas in
the Work Room, and a security audit.

### Added

- **LangGraph runtime** - alternative agent runtime selectable with `AGENT_FRAMEWORK=langgraph`, emulating the ADK HTTP/SSE wire contract so the dashboard, widget and API behave identically on either engine. See `documents/LANGGRAPH_RUNTIME.md`
- **OpenAI-compatible API** - `GET /v1/models` and `POST /v1/chat/completions` (streaming and non-streaming) expose root agents as standard LLM models to OpenCode, Continue, Cline and other tools. Authenticated with Personal Access Tokens. See `documents/OPENAI_COMPATIBILITY.md`
- **Slack integration** - channel and direct-message support, agent invocation, Block Kit translation of agent rich cards, and interactive button callbacks. See `documents/SLACK_INTEGRATION.md`
- **Work Room and Canvas** - built-in chat in the dashboard with a side-by-side code canvas: Ace editor, sandboxed iframe execution for HTML/JS/CSS/SVG, Python via Pyodide, and zero-install Dart/Flutter via DartPad. Canvas edits are fed back into the next prompt
- **Browser automation tools** - async Playwright tools with session management
- **Human-in-the-loop tool confirmation** - agents can require explicit approval before a tool call proceeds
- **Semantic memory search** - configurable embeddings over memory blocks with lazy backfill (`EMBEDDING_MODEL`)
- **Alerts** - rule-based notifications on agent errors, guardrail bursts and budget thresholds (`ALERTS_ENABLED`). See `documents/ALERTS.md`
- **Response quality metrics** - thumbs up/down feedback, per-response latency measurement, and tokens per conversation, with a traffic-origin filter on the latency panel
- **Agent tree cloning** - copy a root agent and its whole hierarchy into another project, renaming every agent to keep names globally unique
- **Trigger payloads** - webhook triggers pass the request body into the prompt via `{{ payload }}` / `{{ payload.field }}` placeholders, with a size cap
- **Session management dashboard** - list and filter active ADK and LangGraph sessions
- **Public agent builder wizard** - embeddable self-service wizard with provisioning, trial chat and lead capture, plus multi-tenant pricing and partner administration. See `documents/AGENT_WIZARD.md`
- **Local LLM servers** - LM Studio, llama.cpp, LocalAI and Llamafile alongside the existing hosted providers
- **File handling** - PDF and text extraction with per-model capability validation
- **Widget** - custom button icons and agent avatars, live appearance preview, copy/download on messages, a minimize control, authenticated artifact proxy with client-side caching, and mobile layout fixes
- **Agent debug mode** and required-instruction enforcement
- **Murder mystery demo** - game engine and agent templates, with case generation that misleads rather than pointing straight at the culprit. See `documents/DEMO_MURDER_MYSTERY.md`
- **Design system** - shared visual tokens applied across dashboard templates, redesigned login page with theme toggle, mobile-responsive workspace navigation
- **CI** - GitHub Actions workflow running the full test suite on every push and pull request

### Changed

- **Workflow engine** - `sequential` and `parallel` agent types are replaced by a unified graph-based workflow engine with proper loop support and error propagation. Existing agent configurations keep working; no migration is required
- **ADK 2.0** support
- The root path now redirects to the Work Room, which is the default landing page after login
- Rate limit service database operations decoupled into thread-safe sync methods

### Fixed

- **Usage charts** - the overview and usage analytics daily charts disagreed with each other: the window was built in local time against UTC rows, the oldest bucket was a partial day, and days with no traffic were dropped instead of plotted as zero
- **Agent performance table** - now backed by real measurements instead of estimates
- **Migrations** - `V026` creates the trigger function it depends on; the runner no longer splits SQL inside dollar-quoted blocks; two long-standing papercuts in the migration CLI
- **Audit log** - template deletion was silently failing to record; template and agent-config imports were never audited
- **Template import** - name substitution corrupted agent names that contain another agent's name as a prefix
- **Triggers** - trigger types that can never fire (`file_watch`, `event_bus`) are refused at creation instead of saving silently
- Agents built from the database without a description now warn, since an empty description makes the parent delegate poorly
- Streaming text deltas no longer duplicate or stutter
- The widget admin page preview keeps using the public key

### Security

- **Security audit** - patched path traversal, added API authorization middleware, and hardened identity and widget key management
- `code_executor` is refused on agents reachable through a widget key, since it is not a sandbox (`MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET` overrides)
- Widget origin allowlists are enforced on the chat surface, not only on admin routes
- HMAC signature verification on inbound trigger webhooks
- Crawler hardened against hidden prompt injection in fetched pages

## [1.0.9] - 2026-04-27

### Added

- **Eval Framework** - end-to-end quality measurement system for agent configs with three evaluation methods: exact match, semantic similarity (sentence-transformers with difflib fallback), and LLM-as-judge (litellm)
- **Eval Dashboard** - full CRUD UI at `/dashboard/evals`: manage test suites per agent, run individual tests, view score history as a Chart.js line chart, and compare avg_score + pass_rate across versions
- **Agent auto-invocation** - eval runs call the live agent automatically (no copy-paste of outputs required); uses a fresh ADK session per run and extracts only the final user-facing reply, skipping tool calls and sub-agent intermediate steps
- **Version-scoped eval runs** - "Run Evals" button in the Version History modal runs the full suite against the selected version and displays pass/fail counts, avg score, and pass rate inline
- **Regression alerts** - after each version suite run, if `new_avg < prev_avg − 0.05` and `EVAL_REGRESSION_WEBHOOK_URL` is set, a webhook fires with `type="eval_regression_alert"` payload; the UI also shows an inline regression warning
- **DB schema** - two new tables: `test_cases` (agent_name, version_id FK nullable, input, expected_output, eval_method, judge_model, threshold, is_active) and `eval_results` (test_case_id FK, version_id FK, actual_output, score, passed, eval_method, details, error, run_at)
- **`EvalRunner`** - pure Python class (`shared/utils/eval_runner.py`) with `exact_match_eval`, `semantic_similarity_eval`, `llm_judge_eval`, and `score_output` dispatcher
- **Hallucination guardrail** - replaced the unconditional stub in `shared/utils/guardrails/hallucination.py` with a real litellm LLM-as-judge call; fail-open on any exception; threshold configurable per agent
- **Versions dropdown in evals** - version selector in the Add/Edit test case form populates from real `agent_config_versions` records, eliminating FK violations from free-text input
- **Eval API** - 9 new REST endpoints under `/dashboard/api/evals/…` (list suites, get agent test cases, score history, create, update, soft-delete, run single, run version suite, list agent versions)
- **`V011__eval_framework.sql`** - migration files for SQLite, PostgreSQL, and MySQL

### Fixed

- **Hallucination guardrail** - was returning `triggered=False` unconditionally (stub); now uses LLM scoring with configurable threshold

## [1.0.8] - 2026-03-09

### Added

- **Agent Visual Builder** - drag-and-drop React Flow canvas at `/dashboard/agents/visual`. Create agents, draw parent→child connections, and manage the full hierarchy without editing JSON or Python
- **Visual Builder — Tool Settings panel** - click any tool node (or the "Configure" button in the Agent Configuration panel) to open the Tool Settings modal directly from the canvas; active tools displayed as pills
- **Visual Builder — MCP panel** - each MCP server rendered as a clickable node and as a row in the Agent Configuration panel; clicking navigates to the inline MCP Settings panel for that server; "Add" button opens the MCP Server form
- **Visual Builder — File Search panel** - "Manage" button in Agent Configuration panel pre-fills the agent context and opens the File Search (RAG) modal for store and document management
- **Visual Builder — Memory Blocks button** - "Manage" button appears in Agent Configuration panel when the `memory_blocks` tool is enabled, opening the Memory Blocks modal for that agent
- **Visual Builder — Import / Export** - one-click JSON export and file-based import of entire agent hierarchies per project
- **Config modal minimum heights** - all config modals (Tool, MCP, Planner, GenerateContent, InputSchema, Guardrail, OutputSchema) now have `min-h` so forms are fully visible on open

### Fixed

- Removed unused `childrenByName` Map from `buildGraph()` (dead code since hierarchy rendering uses depth-first parent traversal)

## [1.0.7] - 2026-03-03

### Added

- **Audit trail (EU AI Act)** - append-only `audit_logs` table: who changed what config when, user/agent CRUD, RBAC denials, login/logout, widget key management. Immutable log with configurable retention (`AUDIT_RETENTION_DAYS`). Dashboard viewer at `/dashboard/audit-logs` with filters (actor, action, resource, date range) and JSON/CSV export for compliance reporting.
- **Responsive Dashboard** - mobile (375px+) and tablet (768px+) support for all dashboard pages
- **Mobile Navigation** - hamburger menu with slide-out drawer for sidebar on small screens
- **Touch-Friendly UI** - 44px min tap targets, responsive tables with horizontal scroll
- **PWA Support** - Web App Manifest, service worker for offline shell, home screen install
- **PWA Icons** - 192x192 and 512x512 icons in `static/icons/`
- **Responsive Chat Widget** - 100dvh viewport, larger send button on mobile
- **Responsive Pages** - Overview, Agents, Usage Analytics with stacked layouts on mobile

### Fixed

- **Base template** - added `{% block extra_head %}` so agents page Monaco/agents.css loads correctly

## [1.0.6] - 2026-03-03

### Added

- **Template Library** - curated pre-built agent configurations (customer support, research assistant, code reviewer, content writer, Chess MATE)
- **Dashboard Template Gallery** - `/dashboard/templates` with search, categories, one-click import
- **One-click import** - creates project, agents, and memory blocks; agent names prefixed to avoid collisions
- **Community contribution** - add JSON to `templates/agent_templates/` via GitHub PR; see `documents/TEMPLATE_LIBRARY.md`
- **Template API** - `GET/POST /dashboard/api/templates`, `GET /dashboard/api/templates/{id}`

## [1.0.5] - 2026-03-03

### Added

- **Rate Limits & Budgets** - per-user, per-agent, per-project limits with configurable actions (warn, throttle, block)
- **Request rate limiting** - in-memory sliding window for requests/min (optional Redis for distributed)
- **Token budget caps** - tokens/hour, tokens/day (user/agent), tokens/month (project)
- **Dashboard Rate Limits UI** - configure limits, view usage vs limits, usage gauges
- **Budget alerts** - webhook on 80%, 90%, 100% threshold with `rate_limit_alert` event payload
- **429 responses** - clear message and `Retry-After` header when blocked
- **V008 migration** - `rate_limit_config` table for SQLite, PostgreSQL, MySQL
- **RATE_LIMIT_ENABLED** - opt-in via env var; `documents/RATE_LIMITS.md`

## [1.0.4] - 2026-03-03

### Added

- **OpenTelemetry Distributed Tracing** - structured spans for agent turns, LLM calls, tool invocations, RBAC, and memory
- **GenAI Semantic Conventions** - `gen_ai.inference` spans with operation, provider, model, token usage attributes
- **W3C Trace Context propagation** - traceparent/tracestate headers forwarded through auth proxy to ADK
- **Dashboard Trace Viewer** - `/dashboard/traces` page with trace list and call graph
- **DB Span Exporter** - optional storage of spans in `trace_spans` table for dashboard (V007 migration)
- **OTLP Export** - export to Jaeger, Grafana Tempo, Datadog, Honeycomb via `OTEL_EXPORTER_OTLP_ENDPOINT`
- **Zero overhead when disabled** - `OTEL_TRACING_ENABLED=false` (default) incurs no performance impact
- **Tracing documentation** - `documents/TRACING.md`

### Fixed

- **ADK TracerProvider integration** - adds DB exporter to ADK's provider instead of overriding (avoids "Overriding of current TracerProvider is not allowed" warning)

## [1.0.3] - 2026-03-03

### Added

- **Configurable Guardrails** - per-agent safety guardrails with input validation and output filtering
- **PII Detection** - regex-based detection of emails, phone numbers, SSNs, credit cards, and IP addresses with redaction support
- **Prompt Injection Detection** - pattern-based detection with configurable sensitivity levels (low/medium/high)
- **Content Policy Enforcement** - blocklist words and custom regex patterns for input/output filtering
- **Output Length Limits** - configurable maximum character and word count enforcement
- **Hallucination Check (stub)** - LLM-as-judge placeholder for future grounding verification
- **Guardrail Actions** - four action types per guardrail: block, warn, log, redact
- **Guardrail Logs** - dedicated `guardrail_logs` table for tracking all guardrail triggers with details
- **Guardrail Dashboard UI** - visual configuration modal with preset toggles and JSON editor
- **Guardrail Logs API** - `GET /dashboard/api/guardrail-logs` with filtering by agent, type, and action
- **V006 Migration** - adds `guardrail_config` column to `agents_config` and creates `guardrail_logs` table

## [1.0.2] - 2026-03-03

### Added

- **Agent Config Versioning** - every agent config change (create, update, rollback) is captured as a versioned JSON snapshot
- **Version History panel** - two-pane modal accessible from the edit agent form with full version list and Monaco diff editor
- **One-click rollback** - restore any previous agent configuration with automatic agent reinitialization
- **Version tagging** - label versions with custom tags (e.g. "v1-production") for easy identification
- **`agent_config_versions` table** - new DB table with V005 migrations for SQLite, PostgreSQL, and MySQL
- **Versioning API** - `GET /dashboard/api/agents/{id}/versions`, `POST .../rollback/{version_id}`, `PUT .../versions/{id}/tag`

## [1.0.1] - 2026-02-28

### Added

- **Embeddable Chat Widget** - iframe-based chat widget for embedding agents on external websites
- **Widget API Key system** - scoped API keys tied to project + agent with origin restrictions and custom config
- **Widget Admin Panel** - site admins can manage agent instructions, memory blocks, and files through the widget
- **Dashboard Widget Key management** - generate, list, toggle, delete widget keys with embed code generation
- **Widget session isolation** - each site visitor gets a unique scoped session; conversations persist across page refreshes
- **New Chat support** - users can start fresh conversations via "New Chat" button (always creates a new ADK session)
- **SSE response filtering** - intelligent client-side filtering of agent routing, tool calls, and narration from the final response
- **Inline thinking animation** - persistent "Thinking..." animation inside the response bubble during agent processing (no disappearing boxes)
- **Widget theming** - light, dark, and auto theme support with parent page integration
- **Widget documentation** - comprehensive integration guide at `documents/WIDGET_INTEGRATION.md`

### Fixed

- Widget session reuse bug — "New Chat" now always creates a fresh ADK session instead of silently reusing the previous one
- Agent response bubble ordering — responses now appear directly below the user's message
- Pre-tool narration text no longer leaks into the final chat response
- SSE deduplication — partial + complete ADK events no longer produce repeated text

## [1.0.0] - 2025-02-28

### Added

- **Multi-Agent Tree Engine** - hierarchical agent orchestration with root, graph, and loop agent types
- **Database-driven agent configuration** - create and manage agents via database without code changes
- **Project-scoped multi-tenancy** - isolated agent hierarchies per project
- **Universal LLM support** - Gemini (native), OpenAI, Anthropic, DeepSeek, Ollama (local), OpenRouter, and any LiteLLM-supported provider
- **MCP protocol integration** - agents can consume MCP tools and be exposed as MCP servers
- **Built-in MCP servers** - Image Generation (DALL-E 3, GPT Image 1, Gemini) and Google Drive
- **Dynamic Agent MCP servers** - expose any agent as an MCP endpoint for Claude Desktop, Cursor, etc.
- **A2A protocol support** - agent-to-agent communication via standard protocol
- **Persistent memory system** - dual memory: conversation history (DBMemoryService) + persistent memory blocks
- **Web dashboard** - full management interface with TailwindCSS, dark mode, Monaco editor
- **User management** - CRUD operations with role assignment
- **RBAC** - role-based access control on every agent
- **Token usage tracking** - monitors prompt, response, thoughts, and tool-use tokens per agent per session
- **Usage analytics** - dashboard with charts for token consumption, request patterns, cost analysis
- **Database migration system** - versioned migrations with checksums, rollback, auto-run on startup
- **Multi-database support** - PostgreSQL, MySQL, SQLite with cross-database migrations
- **Tool Factory system** - extensible tool creation for MCP, Google services, custom functions
- **Planner support** - PlanReActPlanner and BuiltInPlanner configurable per agent
- **Docker support** - Dockerfile and docker-compose for containerized deployment
- **Prometheus metrics** - HTTP metrics via `/metrics` endpoint
- **HTTP Basic Authentication** - with bearer token support
- **Agent import/export** - backup and restore agent configurations as JSON
- **Hardcoded agent integration** - mix database agents with Python-coded agents
- **Fallback mode** - graceful degradation when database is unavailable
