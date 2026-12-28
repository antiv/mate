# Design: views that come with a tool (MCP Apps)

Status: part 4 of the 2.7 plan (#672). Design only: nothing of this is built in 2.7. The
questions at the end are open.

## Problem

A tool of an MCP server can come with a small page of its own: a form, a table that sorts, a
choice of times. The standard is [MCP Apps](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx)
(stable version 2026-01-26). In MATE such a tool answers with text only.

The page is HTML and scripts from somebody else's server, shown in the middle of a
conversation. So most of this design is about what it can't reach.

## How the standard works

1. A tool names its view in `_meta.ui.resourceUri`, an address that starts with `ui://`.
2. The client reads that resource from the same server. It is one HTML document, and beside it
   the hosts it wants to reach (`_meta.ui.csp`).
3. The client shows the document in a frame and hands it the call's arguments and result, as
   JSON-RPC messages over `postMessage`.
4. The view may ask the client to call a tool of its server, to send a message in the
   conversation, to open a link or to change its size.
5. `_meta.ui.visibility` says who a tool is for: `model`, `app` (the view) or both.

A client without views shows the tool's text, so a server has to answer with useful text anyway.

## What MATE has (December 2026)

- **ADK** (2.17.0) already puts `actions.renderUiWidgets` on the event of such a call: the
  call's id, the `ui://` address, the tool and its arguments. It doesn't read the document or
  show it, and it can't tell a server that the client supports views.
- **LangGraph:** nothing. MATE's own client keeps `_meta` on the tool, but the event holds only
  the result's text. A view needs `structuredContent`, which is lost.
- **Both runtimes offer the model tools that are only for the view.** Tried with the official
  system monitor server: `poll-system-stats`, whose visibility is `["app"]`, is in the agent's
  tools on both. The standard says a client must not do that. This is a fault of today's MATE,
  apart from views, and can be fixed first.
- The Work Room's canvas already shows a model's HTML in a frame with an origin of its own
  (`canvas_policy` in `server/csp.py`). A view needs a stricter one: the canvas allows any
  https host.

## What was tried

With scripts outside the repository, in Chromium 159: a page with the dashboard's own policy
(`build_policy`), the views of 15 official example servers (2.2.0) with real results, and a view
written to break out. Firefox and Safari weren't tried.

**The official views.** Each was shown twice: in a frame without an origin, on MATE's own
address (§2), and in a frame on an address of its own, as the standard describes. **The outcome
was the same for all 15.** 14 started. The map needs `cesium.com`, which couldn't be reached
from where this was tried. Of the 14, the video needs `resources/read`, which the page refused,
and the PDF viewer had no file to show. The system monitor's calls to its own tool went
through to the server and back.

**The hostile view:**

| It tried | What happened |
|---|---|
| to read MATE's page, cookies, `localStorage`, or another view on the page | blocked |
| `fetch`, an image and a script from MATE's address | blocked, no request left the browser |
| `fetch` and an image from a host it didn't declare | blocked |
| a popup, `alert`, moving the whole tab, a frame of its own, sending a form | blocked |
| to move its own frame to another host, with data in the address | blocked, but by **MATE's page**, not by the view's policy: with the page's policy off, the data left |
| to move its own frame to a page of MATE | works, without cookies |
| to loop for eight seconds | MATE's page went on answering |
| WebRTC | **a packet left** for an address of its choice. Chromium doesn't know the `webrtc` directive |

**In the widget** the view is two frames deep. With `frame-ancestors 'self'` the browser refused
it, since the customer's site is above. It worked with the widget page's own list.

## Proposal

### 1. The administrator turns it on, per server

An entry of `mcp_servers_config` gets `views`:

| `views` | Who sees the server's views |
|---|---|
| missing | nobody: text only, as today |
| `members` | people signed in to MATE, in the Work Room |
| `everyone` | also a widget's visitors |

- An upgrade changes nothing, and no server can start showing pages by itself.
- **Check** in the agent editor lists the tools that have a view, and the hosts each view
  wants to reach.
- MATE tells a server that it supports views (`io.modelcontextprotocol/ui`) only when `views` is
  set. ADK's toolset can't send this, so on ADK a server that shows its views only to clients
  which announce it has none. Of the 15 servers tried, all name their views without it.

### 2. The frame

The auth server serves the view's document, with a policy in the response's header:

```
sandbox allow-scripts allow-forms;
default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' blob: data: <resource hosts>;
style-src 'unsafe-inline' <resource hosts>; img-src data: blob: <resource hosts>;
font-src data: <resource hosts>; media-src data: blob: <resource hosts>;
worker-src blob: <resource hosts>; connect-src <connect hosts>;
frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none';
frame-ancestors <the page that shows it>
```

- **No origin.** `sandbox` without `allow-same-origin` gives the document an origin that equals
  no other, also when somebody opens its address in a tab. So it runs on MATE's address and
  can't reach anything of MATE's.
- **`'self'` is nowhere in it,** except in `frame-ancestors`. In this policy it would mean
  MATE's address.
- **Hosts** come from what the view declares, and only `https://` and `wss://` names pass
  (`_SOURCE_RE`), with `*.` for subdomains. MATE's own address, IP addresses, `localhost`
  and a bare `*` are left out. `frameDomains` and `baseUriDomains` aren't honoured at first.
- **No permissions:** no camera, microphone, location or clipboard.
- **The page's own policy is part of this,** as the trial showed: its `frame-src` stops a view
  from moving its frame elsewhere. So views are shown only with `CSP_MODE=enforce`, the
  default. On the first load after the view's own, the page stops listening to the frame.
- **The address** is signed, valid for one minute, and names the person, the conversation and
  the call. The widget has no cookie to show who is asking. The answer is `no-store` and
  `no-referrer`.

**This departs from the standard,** which asks for `allow-same-origin` on a second origin. That
means a second domain with its certificate for every installation, or no views. The trial found
no official view that needs it. What a view loses is storage in the browser, and a request to
a declared host arrives with `Origin: null`, so a host that lets in only named origins refuses
it. A second origin can be added later as a setting, without changing anything else here.

### 3. Where it is shown

- **Under the tool's call in the conversation,** in a border, with a line above it that names the
  server: "From calendar.example.com". A view can draw anything, a sign-in form of MATE's
  too, so the line is outside the frame.
- It starts 200 pixels high and grows to what the view asks for, up to 600. Then it scrolls.
- The view gets the theme (light or dark), the language and its size. It gets no name, user id
  or address of the person.
- **The latest answer's view opens by itself.** In an older one there is **Show**, so opening a
  long conversation doesn't call five servers.
- The document is read from the server each time and kept for five minutes. It isn't saved in
  the conversation. When the server no longer has it, the text is there as today.
- Arguments and result come from the conversation's event, so a view sees what the rest of the
  conversation shows, not more.
- Slack, Telegram, WhatsApp, `/v1`, triggers and A2A: text, as today.

### 4. What a view may ask for

| Request | MATE's answer |
|---|---|
| `tools/call` | §5 |
| `ui/message` | the page shows the text and **Send** / **Don't send**. Only the person's click sends it |
| `ui/open-link` | the page shows the whole address and **Open**. Only `https://` |
| `ui/notifications/size-changed` | up to the limits above |
| `notifications/message` | ignored |
| `ui/update-model-context` | refused at first |
| `resources/read` | refused at first. Of the 15 official views, one uses it |
| `ui/request-display-mode` | answers `inline` |
| anything else | refused |

`ui/message` is why a click is needed: what it sends counts as the person's own words. A
view that could send by itself could tell the agent anything in their name.
`ui/update-model-context` puts text before the model without anybody seeing it, so it needs an
idea of its own for showing it.

### 5. A tool called by a view

The page sends the call to the auth server, and the auth server to the runtime, on a new route
of both. It names the conversation and the call that opened the view, never a server or an
address. Then the runtime decides from its own data:

1. The conversation belongs to whoever is asking, as for reading its events.
2. The call is in it, and its tool has a view, on a server with `views` for this kind of person.
3. The tool is on **the same server**, in the settings the agent has now.
4. Its visibility includes `app`. A missing one means both.
5. The agent's rules on the tool (`require_confirmation`, with the arguments' rules) let it run.
   Where they say ask, **MATE's page asks**, outside the frame, with the tool's name and
   arguments. A click inside the view isn't an approval: the view draws its own buttons. An
   agent whose approvals go to the inbox gets a refusal, and the view's text says to ask the
   agent.
6. At most 60 calls a minute and 4 at once for one conversation. A view may repeat a call by
   itself, as the system monitor does every two seconds.

The answer goes to the view only, not to the model and not to the conversation. A call of a tool
that isn't marked `readOnlyHint` is written to the audit log with the person, server and tool,
without the arguments.

**One module for both runtimes** (`shared/utils/mcp_views.py`), on the SDK's client, as
`account_tools.py` is. It opens a session per call. So a stdio server that keeps things in
memory, as the PDF viewer does, forgets them between calls. The guide has to say it.

### 6. Servers people sign in to

- The document and the calls go with the connection of the person who is looking, checked
  as for a run: signed in to the dashboard, and the conversation is theirs.
- A tool that isn't `readOnlyHint` asks first, as when the agent calls it.
- An administrator who opens somebody else's conversation sees the text. The view would
  otherwise work in the administrator's own account, or in the other person's.
- `everyone` is refused for such a server: a visitor has no account.

### 7. The runtimes and other clients

- **LangGraph** puts the same `actions.renderUiWidgets` on its event, and `structuredContent` in
  the tool's answer, as ADK does. So does ADK's toolset for connected accounts, which is ours.
- **Only the call's id** is taken from the event. The server finds everything else itself.
- **MATE Workroom** can show views the same way: the event, the route for the signed address
  and the route for a call go to `docs/dev/client-contract.md`. `views` in the `features` of
  `/api/client/info` says they are there.
- A standalone build has no auth server to serve the frame, so it stays with text.

## What is kept from whom

| Who tries | What stops them |
|---|---|
| A view that wants the page, the session or MATE's API | no origin, and MATE's address in no list |
| A view that wants another view's data | each frame has its own origin, and the page listens to a frame only for its own call |
| A view that wants another server's tools | the server comes from the call, not from the request |
| A view that writes in the person's name | the person sends |
| A view that approves its own call | the question is outside the frame |
| A view that sends people to another site | the page shows the address and asks |
| A view that sends data to a third host | the policy, except for WebRTC |
| A visitor of a widget | `everyone`, their own conversation only, no connected accounts |
| Somebody with a copied address of a view | a minute, and it holds only that one document |

**What it doesn't stop,** and the guide has to say:

- **A view can send out what it was given,** by WebRTC, or simply through its own server. What it
  was given is that server's own result, the arguments of the call, and what the person types
  into it. The conversation isn't among them.
- **A view can lie.** It can ask for a password. The line above it says whose it is, and an
  administrator decides which servers have views.
- **It uses the browser's processor.** Chromium ran the loop apart from the page. Other browsers
  may not.

## Not in the first version

Full screen, a view's own saved state (`ui/set-view-state`, draft), tools that the view offers
to the agent (draft), camera and microphone, a second origin, `resources/read` and
`ui/update-model-context`.

## Work, one PR each

1. Tools that are only for a view aren't offered to the model, on both runtimes. Useful without
   the rest.
2. `views` in the settings and in **Check**, the marker and `structuredContent` on LangGraph, and
   `mcp_views.py` with the two routes of the runtimes.
3. The frame, the signed address and the Work Room.
4. Calls, messages and links from a view, with the page's questions.
5. The widget and connected accounts.
6. A security review against the table above in Chromium, Firefox and Safari, the guides and the
   client contract.

## Questions for the maintainer

1. **One address or two?** Proposed: MATE's own, with a frame that has no origin (§2). It needs
   nothing from whoever installs MATE, and departs from the letter of the standard.
2. **Who turns views on?** Proposed: the administrator, per server, and separately for a
   widget's visitors (§1). The other choice is on for every server the agent has.
3. **What needs the person's click?** Proposed: messages, links and the tools that ask today. The
   server's other tools run when the view calls them (§4, §5). Asking for every call would be
   safer, and would make a view that refreshes itself useless.
