---
title: "Dashboard components"
summary: The m- classes, the shared table and the dialog helper that new dashboard pages are built from.
audience: dev
order: 46
covers:
  - static/css/components.css
  - static/js/data-table.js
  - static/js/dialogs.js
  - static/js/tabs.js
  - templates/dashboard/modals/config_modals.html
  - static/css/agent-config.css
  - static/js/monaco-fields.js
  - package.json
  - scripts/tailwind/tailwind.config.js
  - templates/dashboard/triggers.html
  - templates/dashboard/modals/trigger_modal.html
  - templates/dashboard/agent_page.html
  - static/js/agent-page.js
  - static/js/model-choice.js
  - static/css/agent-page.css
  - static/js/monaco-fields.js
  - static/js/usage-chart.js
  - static/js/command-palette.js
  - templates/dashboard/partials/command_palette.html
  - static/js/audit-logs-page.js
  - static/js/guardrail-logs-page.js
  - static/js/users-page.js
  - static/js/members-page.js
  - static/js/workspaces-page.js
  - static/js/integrations-page.js
  - static/js/app-keys-page.js
  - static/js/alerts-page.js
  - static/js/sessions.js
  - static/js/settings-page.js
  - static/js/models-page.js
  - static/js/rate-limits-page.js
  - static/js/migrations-page.js
  - static/js/wizard-leads-page.js
  - static/js/shop-orders-page.js
  - static/js/wizard-pricing-page.js
  - static/js/usage-page.js
  - static/js/evals-page.js
  - static/js/evals-playground.js
  - templates/widget/admin.html
  - templates/wizard/wizard.html
  - static/css/wizard/wizard.css
  - static/js/widget/admin.js
  - templates/login.html
  - static/css/login.css
  - static/js/traces.js
  - shared/utils/list_query.py
---

# Dashboard components

The dashboard's colours are tokens in `static/css/redesign.css`, defined once for
the light theme and once for the dark one. The components below are built on them.
Pages still use Tailwind classes for layout (`flex`, `hidden md:flex` and the like),
but none for a colour: a Tailwind colour is the same in both themes, so it looks wrong
in one of them. `shared/test/test_dashboard_components.py` fails on one anywhere in
`templates/` and `static/js/`.

The Tailwind classes come from `static/css/tailwind.css`, a file built from the
templates and scripts and committed; the server needs no Node.js. `base.html` loads it
last in `<head>`, where the Tailwind CDN put its styles before, so it wins over a page's
own stylesheet as it did. Tailwind reads the classes from the files
(`templates/**/*.html`, `static/js/**/*.js`, in `scripts/tailwind/tailwind.config.js`),
so a class that is put together at run time from pieces is not in the file. After
adding a Tailwind class that no other file has, rebuild it:

```bash
npm ci               # once: Tailwind 3.4.17, pinned by package-lock.json
npm run build:css    # writes static/css/tailwind.css
```

The `css` job in CI builds it again and fails when the committed file differs.

New markup uses the `m-` classes of `static/css/components.css` instead. Every
colour in them is a token, so both themes are right. The prefix
keeps them apart from Tailwind's classes. The plan they come from is
`documents/design/dashboard-2.1.md`, "Components".

`base.html` loads `components.css`, `data-table.js`, `dialogs.js` and `tabs.js` on every page.
A page that doesn't extend it, as the widget's admin page (`templates/widget/admin.html`)
or the agent wizard (`templates/wizard/wizard.html`, always light), loads `redesign.css`
(the tokens, the font), `components.css`, a stylesheet of its own for what only it has,
and the scripts it uses. The sign-in page (`templates/login.html`) has no components:
it loads `redesign.css` and `static/css/login.css` only.
`components.css` starts with the little reset the components take for granted
(`box-sizing`, `body`'s margin, the fields' font), which Tailwind's preflight did before.

Two pages are built on them alone; copy from them:

- **Triggers:** a table with filters, a form dialog and a banner
  (`templates/dashboard/triggers.html`, `templates/dashboard/modals/trigger_modal.html`,
  `static/js/triggers-page.js`).
- **Approvals:** tabs, a client-side table and one the API pages, and a dialog of
  details (`templates/dashboard/approvals.html`, `static/js/approvals-page.js`).
- **Users, Members, Workspaces, Integrations, App keys, Alerts:** lists loaded whole, with form
  dialogs; Members
  edits rows in place, and Users takes its rows from the page (`#usersData`, JSON).
- **Settings, Models and keys:** forms in cards, and small tables written as `m-table`
  markup, without `MateTable`, where a row holds its own fields (a price, a key).
- **Sessions:** a list the API pages without sorting (it merges two runtimes'
  tables), and a wide dialog with tabs and a conversation's turns (`m-turn`).
  **Traces:** a list loaded whole, and a tree of spans (`m-span`).
- **Audit Logs, Guardrail Logs:** a list the API searches, sorts and pages, with
  filters in the toolbar (`templates/dashboard/audit_logs.html`,
  `static/js/audit-logs-page.js`, and the guardrail ones).
- **The agent page:** a form in three columns, collapsible sections, pickers, a menu
  and a save bar ([below](#the-agent-page)).

## The classes

| Class | What it is |
|---|---|
| `m-page-head`, `m-page-title`, `m-page-subtitle` | A page's title row, with its main button on the right |
| `m-section-title`, `m-section-subtitle` | A heading inside a page |
| `m-card`, `m-card-body` | A surface with a border, rounded corners and the card shadow |
| `m-btn` + `m-btn-primary` / `-secondary` / `-danger` / `-ghost` | Every button. `m-btn-sm` is smaller, `m-btn-icon` square for an icon alone. `m-btn-ghost m-btn-danger` is a row's delete |
| `m-field` | A label and its control in a column. `m-hint` and `m-error` go under the control; `is-invalid` on the field marks the control |
| `m-input` | Input, select and textarea. `m-input-sm` for toolbars, `m-input-mono` for code |
| `m-check` | A label around a checkbox and its text |
| `m-segments` | A choice of two or three, as radio buttons: `<div class="m-segments" role="radiogroup">` with a `<label>` around each input and its `<span>` |
| `m-stack`, `m-row`, `m-grid-2`, `m-divider` | Layout: a column with gaps, a wrapping row (`m-row-fill`: one line, its input taking the free space; `m-row-end`: fields and their button lined up at the bottom), two columns that stack on a phone, a rule. `m-grow` takes a row's free space |
| `m-badge` + `-accent` / `-success` / `-warning` / `-danger` / `-violet` | A short label in a pill |
| `m-count` | A number in a pill, beside a tab or a sidebar item |
| `m-link` | A button that reads as a link, such as a name in a table that opens its row |
| `m-details` | A `<dl>` of labels and values in two columns |
| `m-pre` | A block of code or JSON, scrolled when long |
| `m-spacer` | Takes the free space in a row, such as between a link and the buttons of a dialog's foot |
| `m-tabs`, `m-tab` | Tabs; see below. Tabs that are links to views of a page are `<a class="m-tab">`, the shown one with `aria-current="page"` (Usage) |
| `m-section` | A collapsible part of a form: `<details class="m-section">` with a `<summary>` holding an icon, the title and an `m-section-state` (a word such as `3 on`; `is-set` colours it), then an `m-section-body` |
| `m-chips`, `m-chip` | The values of a picker, each with a remove button; an empty `m-chips` takes no space |
| `m-list`, `m-list-main` | An `<ol>` or `<ul>` of rows in a box: a row's text in `m-list-main`, its buttons after it. `m-list-plain` is a list without marks, such as in a table's cell |
| `m-menu`, `m-menu-list` | A menu of links and buttons: `<details class="m-menu">` whose `<summary>` is the button |
| `--m-chart-1` to `-6`, `--m-chart-other` | The colours of a chart's series, in that order, in both themes |
| `m-savebar` | A bar pinned to the bottom of the page with **Discard** and **Save**, clear of the Help button |
| `m-switch` | An on/off switch: `<button class="m-switch" role="switch" aria-checked="true" aria-label="…">` |
| `m-notice`, `m-notice-warning`, `m-notice-floating` | An icon and a message on a tinted background; floating puts it at the bottom of the screen. A `<ul>` in it, or a `<ul class="m-error">`, gets a bullet per item |
| `m-code`, `m-mono`, `m-muted`, `m-tone-*` | Inline code, monospace text, quieter text, text in a token's colour |
| `m-dialog-backdrop`, `m-dialog` (+ `-lg`, `-plain`) | A dialog; see below |
| `m-table` and the `m-table-*` classes | The shared table; `data-table.js` writes them |
| `m-cell-break` | A table cell whose long value has no spaces, such as a model name, broken anywhere |
| `m-input-narrow` | A number field for a few digits beside others in a row, such as a price |
| `m-page-narrow` | A card that reads better narrow, such as a form of one field (Settings) |
| `m-cell-nowrap`, `m-cell-clip` | A table cell kept on one line (a time); long text cut with an ellipsis, with the whole of it in `title` |
| `m-dialog-wide` | With `m-dialog-lg`: a dialog up to 1024px wide, such as the Session Inspector |
| `m-turns`, `m-turn` (+ `-user`), `m-turn-head`, `m-turn-text`, `m-turn-tool` | A conversation's turns, as the Session Inspector draws them |
| `m-span`, `m-span-children`, `m-span-attrs` | A trace's steps as a tree; `is-error` on a failed one |
| `m-stats`, `m-stat` | A row of figures, each an `m-card m-stat` with an icon, a `<strong>` number and a `<span>` label, then an optional `<small>` line and a control (Migrations, Usage) |
| `m-list-title` | The name in an `m-list` row (Rate Limits) |
| `m-input-price` | A price as a display string ("€49") in a table's row (Wizard Pricing) |
| `m-sr-only` | Text for screen readers only, such as the name of a column of buttons |
| `m-chart` | A chart's canvas, 200px high, for Chart.js; colour it with `getChartColors()` (base.html) |
| `m-table-tall` | With `m-table-wrap`: a table that scrolls inside its card past 288px |
| `m-grid-3`, `m-input-auto` | Three columns that stack below 1024px; a menu at its own width in an `m-row-fill` |
| `is-selected`, `is-worse`, `is-top` | On a table's row: the one open beside the table; one that got worse; a cell aligned to the top (Evals) |
| `m-health`, `m-dot` (+ `is-ok` / `is-bad`) | Services with a status dot each (the Overview) |
| `m-feed` | A card's list of recent events: a badge, the text on one line, the time |
| `m-tone-violet`, `m-spin-once` | Text in the third accent; an icon that turns once (a Refresh button) |
| `m-all-workspaces` | The **All workspaces** switch under a log page's title (`_all_workspaces.html`) |

Rules for new markup (`shared/test/test_dashboard_components.py` checks the first rule:
colours in every template and script, `style` on the pages and scripts it lists; add a
page there once it has none):

- **No Tailwind colour classes**, and no `style=` attributes. If something is
  missing, add a class to `components.css`, on the tokens.
- **No `on*=` attributes:** use `data-click` and the other actions of
  `csp-actions.js` ([Content-Security-Policy](content-security-policy.md)).
- **Hide with the `hidden` attribute** (`el.hidden = true`). `components.css` makes
  `[hidden]` win over any `display` a class sets.
- **Every control gets a label**: `<label for>` in an `m-field`, or
  `aria-label` on an icon button, a switch or a toolbar select.

Tailwind's base styles give `[type='button']` a transparent background, at the same
specificity as one class and later in the page. That is why the colours of
buttons and switches are set on two classes (`.m-btn.m-btn-primary`). A new
component that colours a `<button>` needs the same.

## The table

`static/js/data-table.js` defines `MateTable`. Give it an empty element and the
columns. It builds the toolbar, the table in an `m-card`, and a footer with the
count and the pager:

```js
const table = new MateTable(document.getElementById('triggerTable'), {
    noun: ['trigger', 'triggers'],
    label: 'Triggers',                                   // the table's aria-label
    empty: 'No triggers yet. Click New Trigger to create one.',
    filters: document.getElementById('triggerFilters'),  // moved into the toolbar
    filter: (t) => !type() || t.trigger_type === type(),
    columns: [
        { key: 'name', label: 'Name', render: (t) => `<b>${MateTable.esc(t.name)}</b>` },
        { key: 'output_type', label: 'Output', value: outputLabel },
        { key: 'last_fired_at', label: 'Last Run', searchable: false },
        { label: 'Actions', align: 'right', render: actions },
    ],
});
table.setRows(triggers);
```

A column:

| Option | Meaning |
|---|---|
| `key` | The field. A column without one is not sorted or searched (actions) |
| `label` | The header text |
| `value(row)` | What the column sorts and searches by. Default `row[key]` |
| `render(row)` | The cell's HTML. Default the value, escaped. **It must escape what it puts in**, with `MateTable.esc` |
| `search(row)` | Text to search instead of the value, such as a name and its description |
| `sortable: false`, `searchable: false` | Leave the column out of sorting or searching |
| `align` | `right` or `center` |
| `className` | Classes on each cell: `m-cell-strong`, `m-mono` |

The table:

- **Search** matches rows that contain every word typed, in any case, in any
  searchable column. Escape clears it. When nothing matches, the table says so
  and offers to clear the search.
- **Sorting:** a click on a header sorts by that column, and a second click
  reverses it. The header gets `aria-sort`. Numbers sort by value and text in
  natural order (`item 2` before `item 10`). Empty values go last either way, and
  rows that compare equal keep their order.
- **Pages** of `pageSize` rows (25 by default). The footer shows "3 triggers", or
  "26–50 of 80 triggers" with the pager. It sits inside the card, so the
  Help button (`main.dashboard-main` keeps clear of it) does not cover it.
- **`setRows(rows)`** sets the whole list; the search, the filter, the sort and the
  pages are worked out in the browser.
- **`reload()`** applies a changed `filter`, as the Triggers type filter does.
  In fetch mode it asks the API again for the same page; `reload({ firstPage: true })`
  starts from the first, as after a filter changed.
- **`setError(message)`** shows the failure in the table.

`search: false` drops the search box, for a short list such as the system
tasks.

A list the API pages passes `fetch` instead of calling `setRows`. The table calls
it with the page, the search (sent 300 ms after typing stops) and the sort. It
expects the page's rows and the total back:

```js
new MateTable(el, {
    columns,
    fetch: async ({ offset, limit, q, sort, dir }) => {
        const r = await fetch(`/dashboard/api/approvals?offset=${offset}&limit=${limit}`);
        const data = await r.json();
        return { rows: data.requests, total: data.total };
    },
});
```

A response that arrives after a newer request was sent is dropped.

On the server, `shared/utils/list_query.py` does what the table asks for:
`search(query, q, columns)` keeps the rows that hold every word in one of the columns
(in any case, `%` and `_` as themselves, at most 8 words), and
`ordered(query, sort, dir, allowed, default)` sorts by one of the columns the route
allows, by `default` for anything else, with `default` breaking ties. The two log
routes bound `limit` to 500.

Filters of the toolbar that the page sends with `fetch` are the page's, so the table
can't tell when they narrow the list. `filtered: () => Boolean(status.value)` says when
one is set: an empty page then reads "No rows match the filters", not the `empty` text.

## Dialogs

`static/js/dialogs.js` opens and closes dialogs written with the `m-dialog`
classes:

```html
<div id="triggerModal" class="m-dialog-backdrop" hidden>
    <div class="m-dialog m-dialog-lg" role="dialog" aria-modal="true" aria-labelledby="triggerModalTitle">
        <div class="m-dialog-head"><h3 id="triggerModalTitle" class="m-dialog-title">…</h3> close button</div>
        <div class="m-dialog-body">…</div>
        <div class="m-dialog-foot">Cancel · Save</div>
    </div>
</div>
```

```js
mateDialog.open('triggerModal', { focus: 'triggerName' });
mateDialog.close('triggerModal');
```

- **On open,** focus moves to `focus`, or else to the first field in the body.
- **While open,** Tab stays inside the dialog, except in an element marked
  `data-own-keys`, which takes the keys itself (the Work Room's live browser, while
  connected).
- **Escape, or a click on the backdrop,** closes it. A drag that starts in a field and
  ends on the backdrop does not.
- **On close,** focus returns to what had it before.
- **Dialogs over dialogs:** Escape and the backdrop close the one on top.
- **`onClose(result)`** in the options is called once the dialog closes.
- **`m-dialog-lg`** is for a form. On a phone it takes the whole screen.

`showConfirm(message, title, confirmText, cancelText, type)` is the dashboard's
question dialog, built on the same classes. It resolves to `true` or `false`.
The message and the title go in as text, not HTML. With `type` `danger`, the
confirm button is red and focus starts on Cancel. `cancelText` `null` shows a
single button.

## Tabs

`static/js/tabs.js` sets up every `[data-m-tabs]` on the page:

```html
<div class="m-tabs" role="tablist" data-m-tabs aria-label="Approvals">
    <button type="button" class="m-tab" role="tab" id="tab-waiting" aria-controls="panel-waiting" aria-selected="true">Waiting</button>
    <button type="button" class="m-tab" role="tab" id="tab-history" aria-controls="panel-history" aria-selected="false">History</button>
</div>
<div id="panel-waiting" role="tabpanel" aria-labelledby="tab-waiting">…</div>
<div id="panel-history" role="tabpanel" aria-labelledby="tab-history" hidden>…</div>
```

- **A click,** or the arrow keys, Home and End on a focused tab, selects it. Its
  panel is shown and the others hidden.
- **Only the selected tab** is in the Tab order.
- **The tab list fires `m-tab-change`** with `detail.id`, the selected tab's id, when
  the selection changes. The Approvals page reloads a tab's list then.
- **`mateTabs.select('tab-history')`** selects one from code.

## The agent page

`/dashboard/agents/<name>` edits an agent; `/dashboard/agents/new` makes one, and
`?from=<name>` fills it from another (Copy). Both routes come after
`/dashboard/agents/visual` in `dashboard_server.py`, which they would otherwise take,
and answer 404 for an agent of another workspace. `_agent_page()` renders
`templates/dashboard/agent_page.html` with:

- the agent, from `_get_all_agent_configs`, so its stored model key is
  `__stored__`, as on every page;
- the workspace's other agents, for the parent picker;
- `workspaces.roles_in_use()`: the agent role names its members and agents use,
  with how many members hold each, without the platform roles.

The page's state is a JSON `<script id="agent-page-data">`; `static/js/agent-page.js`
runs it as `window.mateAgentPage`.

- **The fields have the prefix `agent`** (`agentName`, `agentToolConfig`, ...),
  which the helpers in `agent-forms.js`, `agent-tools.js` and `agent-config.js`
  take.
- **The right-hand sections hold the configuration fields** of
  `config_modals.html`: each section's fields are a macro there
  (`tool_config_fields`, `guardrail_fields`, ...). The Visual Builder shows
  `tool_config_fields` in its one dialog (`config_modals('vb')`, opened with
  `mateDialog`), with the prefix `vb`. The tool, planner and generation listeners
  keep the controls and the JSON in step as you type; `agent-page.js` does it for
  the guardrails, and for **Long-term memory**, whose fields are in `agent_page.html`
  and write `memory` into the Tools JSON (`writePeople`). The fields are on the components, with `static/css/agent-config.css`
  for their two columns (`cfg-split`, one column inside a section: `agent-page.css`),
  the fields a tool asks for once ticked (`cfg-sub`) and the Monaco box
  (`cfg-editor`). What shows or hides goes by the `hidden` attribute, the JSON
  button's Monaco editor too (`toggleJsonEditor`, `monaco-fields.js`).
- **Saving** posts the same form fields the agents API always took: `POST
  /dashboard/api/agents`, or `PUT /dashboard/api/agents/<id>`. The page then
  reloads at the agent's address, which a rename changes, and shows "Saved." from
  `sessionStorage`.
- **Model or Group** (`static/js/model-choice.js`, which the Visual Builder uses too): both
  are `model_name`, so the form has no field more. The list, and which model answers now,
  come from `GET /dashboard/api/workspace-models/groups` after the page is shown.
- **The save bar and the question on leaving** compare the form, as the API would
  receive it, with what it held after loading.
- **The instruction** is a Monaco editor (`static/js/monaco-fields.js`, which the
  Visual Builder loads too); the textarea under it stays while Monaco loads, or if
  it doesn't.
- **Tabs:** Versions and Sessions load when first opened, and the tab open is in
  the address (`#versions`), so the reload after a rollback comes back to it.
  Versions holds `dashboard/partials/version_history_panes.html`, the panes the
  version history dialog shows too, filled by `loadVersionHistory()`
  (`version-history.js`). Sessions is a `MateTable` on `GET /dashboard/api/sessions`
  with `exact_app=true`, since `app_name` otherwise matches part of a name; its
  apps are the agent's root agents, worked out by `_agent_page()`.
  Evals reads `/dashboard/api/evals/agent/<name>` and its `/history`. Usage is a
  `MateTable` on `GET /dashboard/api/usage/logs?agent_name=`, which then also
  returns `by_model`, the period's calls, tokens and cost per model, and on the first
  page `by_hour`, tokens and cost per model and hour in UTC, for periods up to 31 days.
  `static/js/usage-chart.js` folds the hours into the viewer's own hours or days and
  draws two Chart.js charts, one per measure, in the `--m-chart` colours; the cards of
  the models are their legend. Run a palette check before changing those colours. Traces reads
  `GET /dashboard/api/traces?agent_name=`, the traces with a span whose
  `gen_ai.agent.name` or `mate.agent.name` is the agent. Both answer 404 for another
  workspace's agent.
- **Channels** reads `/dashboard/api/triggers?agent_name=`, and the workspace's
  widget keys and channel integrations, keeping the agent's in the browser. The
  widget key dialog (`widget_keys_modal.html`, `widget-keys.js`) is on the page;
  the list reloads when it closes.
- **Memory**, for a root agent, is two `MateTable`s on `server/memory_routes.py`: the
  people, paged by the API, and the open person's memories; a search form above them
  (`.agent-memory-find` in `agent-page.css`) and the deletions with `showConfirm`. See
  [Memory per person](memory-per-person.md#listing-and-deleting).
- **Test** frames `/dashboard/workroom?agent=<name>&embed=1`, loaded when the tab
  first opens. `?embed=1` puts `data-embed` on `<body>` (`base.html`), which hides
  the navigation, the sidebar and the Help button; the Work Room then drops its
  **Change** link, so the chat stays with the agent. The dashboard's
  `frame-ancestors 'self'` lets the page frame it.
- **Links out:** `/dashboard/evals?agent=<name>` opens the agent's suite and
  `/dashboard/traces?trace_id=<id>&hours=<n>` one trace, as
  `/dashboard/sessions?session_id=…` opens a session.
- **File Search** reads the agent from `<prefix>Name` and `<prefix>Project` of the
  form that opened it, `agent` here and `vb` in the Visual Builder.

## The command palette

`base.html` includes `dashboard/partials/command_palette.html` for whoever is signed
in, outside a frame (`?embed=1`). `static/js/command-palette.js` opens it on Ctrl+K (⌘K)
and from **Search** in the header.

- **Pages** are JSON in the partial, behind the conditions of the sidebars. A new
  sidebar link needs an entry there: `test_command_palette.py` compares the two for an
  administrator, a workspace admin and a member.
- **Agents and conversations** come from `GET /dashboard/api/palette`, kept for a
  minute: the workspace's agents for an admin, those they may chat with for a member
  (`_chat_agents`, which the Work Room uses too), and the caller's own 20 latest
  sessions with the agents they may chat with, from both runtimes' tables. It is in
  `USER_READABLE_PATHS`.
- **Matching** needs every word, without accents; the closest name comes first.

## Search in the Work Room

- **Agents:** each card of the welcome page carries `data-search` (its name, display
  name and description, in lower case); a script in `workroom.html` hides the cards
  that don't hold every word. No route is involved.
- **Sessions:** the sidebar asks `GET /dashboard/api/workroom/sessions?agent=&q=&offset=&limit=`
  for 20 sessions at a time (`DashboardServer._workroom_sessions`): id, title and time,
  from the table of the runtime in use. The database takes the title out of the
  session's state, so a large state isn't sent; the agent server's own list sends every
  session with all of its state. The tab keeps the list in `sessionStorage`: opening a
  session loads the page again, and the kept list is shown at once and then brought up
  to date. Typing filters by title, with `q` when not every session is loaded. Enter asks
  `GET /dashboard/api/workroom/sessions/search?agent=&q=`, which reads the caller's
  own events with that agent from both runtimes' stores
  (`DashboardServer._search_session_messages`) and matches the decoded text, so
  letters a JSON column stores escaped (č, ж) are found; it reads at most
  `SESSION_SEARCH_MAX_EVENTS` (5,000) events per runtime. It is open to members
  (`USER_READABLE_PATHS`); an agent of another workspace, or one whose roles the
  caller doesn't hold, answers 404.

## A conversation in the Work Room

Opening one asks `GET /dashboard/api/workroom/sessions/events?agent=&session=&before=&limit=`
(`DashboardServer._workroom_events`) for its latest 50 events, from the table of the
runtime in use, in the shape the agent server sends them. A part starts with a whole turn:
the rest of the oldest event's turn comes too. The answer's `before` is an event's id, and
sent back it asks for the part before that event; it is null at the start of the
conversation. **Show earlier messages** does that, and `mateChatShowEarlier` in
`static/js/standalone/chat.js` puts the messages above the others without moving what is
on the screen. It is in `USER_READABLE_PATHS`, for the caller's own conversations only.
When the route fails, such as on tables that an old ADK made, the page reads the whole
conversation from the agent server.

## Tests

- `shared/test/js/data_table.test.js` covers searching, sorting, paging and
  escaping. It runs with node's test runner:
  `node --test shared/test/js/data_table.test.js`.
- `shared/test/test_static_js_units.py` runs it with the other tests, and is
  skipped where node is not installed.
- `shared/test/test_csp.py` checks that the component scripts and the Triggers,
  Approvals and agent page templates have no inline handlers.
- `shared/test/test_agent_page.py` covers the agent page's routes across two
  workspaces, the parent picker, the stored key and `roles_in_use`.
