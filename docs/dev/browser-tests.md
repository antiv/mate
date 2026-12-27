---
title: Browser tests
summary: The test that opens every dashboard page in headless Chromium, what it counts as broken, and how to run it.
audience: dev
order: 76
covers:
  - shared/test/browser/*.py
  - .github/workflows/ci.yml
---

# Browser tests

`shared/test/browser/` opens the dashboard in headless Chromium. CI runs it in the job
`browser`, on every pull request.

## Run it

```bash
playwright install chromium   # once; downloads the browser
MATE_BROWSER_TESTS=1 python -m unittest discover -s shared/test -t . -p "test_dashboard_in_browser.py" -v
```

It takes about four minutes. Without `MATE_BROWSER_TESTS=1` only `TestPageList` runs. The
pages load scripts and fonts from CDNs, so it needs the internet.

The same job then runs `test_knowledge_sync.TestBrowserCrawl`: a knowledge source's
crawl of a local site with the real browser ([Knowledge store](knowledge-store.md)),
and `test_browser_security.TestBrowserReach`: the browser tool on a page that reaches
for the server's network by redirects, a WebSocket, a service worker, a rebinding host
and WebRTC ([Browser automation setup](browser-automation.md)). Both need `127.0.0.2`,
which Linux has. Elsewhere they skip themselves where Playwright has no Chromium; with
`MATE_BROWSER_TESTS=1` they fail instead.

It doesn't touch your `.env`, database or running server. `server.py` copies the
working tree to a temporary folder, uncommitted changes too, and starts there, on free
ports:

- the dashboard, with an empty SQLite database and the Content-Security-Policy enforced, as it is by default;
- the agent server, on ADK;
- a stand-in for OpenRouter (`stand_in_model.py`), which always gives the same answer.

It then imports a template into a project with a long name, and adds a trigger and 60
usage rows. `launch.py` starts them, as `auth_server.py` listens on port 8000.

## What it checks

Every page in `PAGES`, light and dark, at 1440×900 and 390×844:

- no console error, script error or CSP violation, and no answer of 400 or more from MATE;
- the page isn't wider than the window;
- no control is off the window, or cut off by a box that doesn't scroll;
- no control is under the Help button once the page is scrolled to its end.

Also: the Visual Builder's boxes don't overlap, an agent is put on a model group and back
on a model, a skill is added from the catalog through its review, several sessions are
deleted, those chosen and those older than a number of days, and a Work Room
conversation is answered and gets a name, and a long one opens at its end.

`LOOK` is the script that finds layout problems; `test_looking_finds_what_is_broken`
breaks a page and checks that it says so. It doesn't see what only looks wrong: colours,
text over text, spacing.

## A new page

`TestPageList` fails in the ordinary tests when a dashboard page is not in `PAGES`. Add
its path there.
