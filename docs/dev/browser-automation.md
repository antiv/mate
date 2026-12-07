---
title: "Browser automation setup"
summary: Set up the server-side browser tool and its live view.
audience: dev
order: 210
covers:
  - shared/utils/tools/browser_tools.py
  - shared/utils/tools/browser_proxy.py
  - server/browser_routes.py
  - templates/dashboard/workroom.html
---

# Browser Automation & Live Interactive View

This document provides setup, configuration, and architectural details for the native Python Browser Automation and Live Interactive View (screencasting) in MATE.

---

## Overview

MATE includes a native, Playwright-powered browser engine that allows agents to:
1. Surf the web for real-time research.
2. Automate user journeys (filling forms, clicking buttons, and interacting with pages).
3. Capture screenshots and save them as session artifacts.
4. Interact securely with authenticated sites (like LinkedIn or Reddit) via an **Interactive Live View** modal.

The system is designed with **multi-user session isolation** and can be deployed on headless remote servers or locally on developer machines.

---

## Key Architecture Components

### 1. Isolated User Profiles
To prevent session mix-ups and ensure total privacy, each user has a dedicated browser profile directory on the server:
`data/browser_profiles/user_{user_id}/`

An id holding anything but letters, digits and `_@.+-`, or `..` (widget visitor ids
come from the client), gets `user_` plus the first 32 hex characters of its SHA-256
instead, so it can't reach outside `data/browser_profiles/`.

When the browser is active, cookies, browser storage, and authenticated states are loaded and stored solely within this user-specific directory. This isolates User A's sessions from User B.

### 2. Multi-turn Page Persistence
Browser contexts are cached per `(user_id, session_id)` inside the `BrowserSessionManager` singleton. This ensures that:
* Page state, open tab, and session authentication are preserved across multiple consecutive agent tool calls.
* A background task, started with the first session, closes a browser after 10 minutes without activity to free system resources.
* The Live Browser view connects to the same `(user_id, session_id)` browser as the agent in that Work Room conversation, so a login made there is the agent's too. The profile directory persists on disk, so logins also outlive the session.

### 3. VNC-Style Screencasting & Interaction
For sites requiring multi-factor authentication (MFA), password entries, or CAPTCHAs, MATE features a **Live Browser View** in the dashboard.
* **WebSocket Endpoint (`/api/browser/interactive`)**: Creates a real-time connection to the Playwright browser context. It takes a signed-in dashboard session of a workspace member or a platform administrator (`may_use_browser` in `server/browser_routes.py`); a user waiting to be let in, or a widget visitor, is refused.
* **Canvas Projection**: Streams the browser viewport as base64 JPEG frames (quality 65) to a `<canvas>` element in the dashboard modal, every 0.35 s while the URL changes and every 0.7 s otherwise.
* **Event Forwarding**: Translates user mouse clicks, scrolls, and key presses on the canvas into Playwright driver events (`page.mouse.click`, `page.keyboard.type`, etc.). The socket also takes `navigate`, `clear_site_data` (the current site's cookies and storage) and `reset_profile`.
* **Security**: The user logs in directly on the original page. Passwords are never seen, processed, or saved by MATE.

---

## Exposed Browser Tools

Agents with the `browser` tool enabled have access to the following Python functions (registered via `ToolFactory`):

### 1. `browser_navigate(url)`
Navigates the browser to the URL (`https://` is added when it has no scheme), waits for the page to load, takes an artifact screenshot, and returns a text summary of the page content, cut to 6000 characters.

### 2. `browser_click(selector)`
Performs a mouse click on the element matching the CSS selector (e.g. `button#login`), waits for page updates, and returns the updated summary and a new screenshot.

### 3. `browser_fill_form(selector, value)`
Fills an input field matching the CSS selector (e.g. `input[name="username"]`) with the provided string value.

### 4. `browser_screenshot()`
Captures the current browser viewport screenshot and saves it as a MATE session artifact, returning a downloadable URL.

### 5. `browser_get_html()`
Returns the raw HTML source code of the active page.

---

## Deployment & Setup

### Requirements

Add the `playwright` package to your Python virtual environment:
```bash
pip install playwright>=1.44.0
```

### 1. Standard/Local Server Setup
Run the Playwright CLI to download the Chromium browser binaries:
```bash
python -m playwright install chromium
```

If running on a headless Linux server, install the required OS dependencies (requires root privileges):
```bash
python -m playwright install-deps
```

### 2. Docker Setup
Playwright is fully integrated into MATE's `Dockerfile`. The build script automatically downloads browser binaries and system packages during image creation:
```dockerfile
# Install the pinned dependency set (see "Dependencies" in README.md)
RUN uv pip install --no-cache-dir --system --require-hashes -r ./requirements.lock

# Set Playwright browser path to a shared directory accessible by non-root user
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Install Playwright browser binaries and system dependencies (as root)
RUN python -m playwright install --with-deps chromium \
    && chmod -R 755 /ms-playwright
```

---

## Configuration

To enable browser tools on a custom agent, add the `"browser"` key to the agent's `tool_config` JSON string in the database:

### Simple Enablement
```json
{
  "browser": true,
  "memory_blocks": true
}
```

### Environment Variables
You can configure the browser mode inside the `.env` file:

```bash
# Browser Mode: headless (default) | cdp
BROWSER_MODE=headless

# Run headless (true) or open visual browser window locally (false)
BROWSER_HEADLESS=true

# Remote CDP debugger URL (only if BROWSER_MODE=cdp). In this mode the browser's
# existing context is used, not a per-user profile directory
BROWSER_CDP_URL=http://localhost:9222

# Let the browser load private, loopback and link-local addresses (default: false)
BROWSER_ALLOW_PRIVATE_NETWORK=false
```

The browser runs on the MATE server, so by default it refuses a navigation or a
page's own fetch to an address inside the server's network: `127.0.0.1`, `10.x`,
`192.168.x`, cloud metadata at `169.254.169.254`, and so on. Without that, an agent
steered by a web page or a chat message could reach the internal agent server or the
database host. Set `BROWSER_ALLOW_PRIVATE_NETWORK=true` only if agents must browse an
intranet.

Two checks do it. A Playwright route (`_guard_route`) refuses the first URL of each
request when its scheme isn't `http`, `https`, `data`, `blob` or `about`, or its host
resolves to an internal address. A route sees only that first URL, though: Chromium
follows a redirect, opens a WebSocket and looks the host up again on its own. So the
browser is launched (`_launch_guard`) with:

- **a proxy of MATE's** (`shared/utils/tools/browser_proxy.py`) for all of its
  traffic, loopback included (bypass `<-loopback>`). Each redirect hop, WebSocket,
  service worker's fetch and download reaches it as a `CONNECT` or an absolute-form
  request. The proxy resolves the host once, refuses it with 403 when any of its
  addresses is internal (`outbound.pinned_addresses`), and connects to the address it
  checked, so a name whose address changes after the check (DNS rebinding) doesn't
  reach the server's network either. HTTPS stays end to end: a `CONNECT` is a tunnel,
  and Chromium checks the certificate against the host's name. The proxy runs in a
  thread of its own, one per process, on `127.0.0.1` and a free port;
- **service workers blocked**;
- **WebRTC without UDP** that doesn't go through the proxy
  (`--force-webrtc-ip-handling-policy=disable_non_proxied_udp`): a page's STUN
  request could otherwise reach an internal address over UDP, which no proxy sees.

After a navigation, a click, a form fill, a screenshot and reading the HTML, the tool
checks the URL the page ended on (`_left_for_internal`): on an internal address it
goes to `about:blank` and answers with an error.

With `BROWSER_ALLOW_PRIVATE_NETWORK=true` Chromium is launched as before, without the
proxy, the service worker block or the WebRTC flag, and nothing is checked but the
scheme.

What it doesn't see:

- **An external browser** (`BROWSER_MODE=cdp`). MATE doesn't launch it, so it has the
  route and the check of the page it ended on, not the proxy. A redirect's later hop,
  a WebSocket, a service worker or a rebinding host still reach the address the
  browser's host can; the check keeps what loaded there from the agent, not the
  request from being made. Give such a browser a network where the agent server and
  the database can't be reached. The fallback, when it can't be connected, is the
  launched browser with the proxy.
- **A browser launched before the variable changed**: the options are read when a
  session's browser starts.

A knowledge site's crawl goes further (see [Knowledge store](knowledge-store.md)):
the server makes each of its requests itself. The browser tool can't, because it is
interactive: sign-ins, form posts, cookies, downloads and the live view need Chromium's
own connections.

The live interactive view (`/api/browser/interactive`, mounted on the auth server)
requires a signed-in dashboard session and always shows the signed-in user's own
browser: the socket's `user_id` query parameter is ignored.

---

## Usage Guide (End-User)

### How to Authenticate & Post (LinkedIn / Reddit)

1. Import the **Browser Research Assistant** template from **Template Library** in the MATE Dashboard.
2. Go to the **Work Room** and select the imported agent.
3. Click **Browser panel** in the chat's top bar. The **MATE Live Browser** modal opens.
4. Enter `linkedin.com` or `reddit.com` in the address bar and click **Go**.
5. Manually log in, entering your credentials and resolving any CAPTCHAs or MFA prompts in the live view.
6. Once logged in, close the modal.
7. Prompt your agent:
   > "Otvori LinkedIn, proveri najnoviji feed i napravi objavu o MATE agentima."
8. The agent will load your persistent authenticated session and post autonomously!
