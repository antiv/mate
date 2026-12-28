#!/usr/bin/env python3
"""
Every dashboard page in headless Chromium, in both themes, on a desktop and on a phone.

Runs with MATE_BROWSER_TESTS=1 and Chromium installed (playwright install chromium); the
pages load scripts and fonts from CDNs, so it needs the internet. docs/dev/browser-tests.md.
"""

import json
import os
import re
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import httpx

from shared.test.browser.server import MODEL, PASSWORD, ROOT, USERNAME, Mate
from shared.test.browser.stand_in_model import ANSWER, TITLE

ENABLED = os.getenv("MATE_BROWSER_TESTS") == "1"

# The path of each page; {agent} is the project's root agent.
PAGES = [
    "/dashboard/overview", "/dashboard/users", "/dashboard/workspaces", "/dashboard/members",
    "/dashboard/models", "/dashboard/invite/{token}", "/dashboard/agents", "/dashboard/agents/visual",
    "/dashboard/agents/new", "/dashboard/agents/{agent_name}", "/dashboard/templates",
    "/dashboard/migrations", "/dashboard/usage", "/dashboard/rate-limits", "/dashboard/traces",
    "/dashboard/docs", "/dashboard/audit-logs", "/dashboard/guardrail-logs", "/dashboard/sessions",
    "/dashboard/wizard-leads", "/dashboard/wizard-pricing", "/dashboard/shop-orders",
    "/dashboard/evals", "/dashboard/triggers", "/dashboard/integrations", "/dashboard/app-keys", "/dashboard/workroom",
    "/dashboard/approvals", "/dashboard/alerts", "/dashboard/settings", "/dashboard/model-groups",
    "/dashboard/skills", "/dashboard/knowledge", "/dashboard/handoffs",
]
NOT_A_PAGE = {
    "/dashboard/workroom/canvas",  # the sandboxed frame of the Work Room's canvas
}
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}

# What a person looking at the page would see as broken. Returns sentences.
LOOK = r"""() => {
  const found = [], W = window.innerWidth, H = window.innerHeight;
  const name = e => (e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + ' "' +
    (e.getAttribute('aria-label') || e.innerText || e.name || e.placeholder || '').trim().replace(/\s+/g, ' ').slice(0, 40) + '"');
  if (document.documentElement.scrollWidth > W + 1)
    found.push(`the page is ${document.documentElement.scrollWidth}px wide in a ${W}px window`);
  const help = document.querySelector('#mateHelp [aria-label="Open help"]');
  const helpBox = help && help.getClientRects().length ? help.getBoundingClientRect() : null;
  for (const e of document.querySelectorAll('button, a[href], input:not([type=hidden]), select, textarea, summary')) {
    if (!e.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || (help && help.parentElement.contains(e))) continue;
    if (r.right <= 0 || r.left >= W) continue;   // a drawer, off screen until it is opened
    // A toast slides in from beyond the window's edge for 0.3s (mate-slide-in, base.html)
    const toast = e.closest('.mate-notification');
    if (toast && toast.getAnimations().some(a => a.playState === 'running')) continue;
    let scrolls = false, box = null;
    for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
      const s = getComputedStyle(p), x = s.overflowX;
      if (x === 'auto' || x === 'scroll') { scrolls = true; break; }
      if (x === 'hidden' || x === 'clip') { box = box || p.getBoundingClientRect(); }
      if (s.position === 'fixed') break;
    }
    if (e.closest('.react-flow__viewport')) continue;   // the canvas pans
    if (box && (r.right > box.right + 2 || r.left < box.left - 2)) found.push(`${name(e)} is cut off by its box`);
    else if (!scrolls && (r.right > W + 1 || r.left < -1)) found.push(`${name(e)} is off the window`);
    if (helpBox && r.top < H && r.bottom > 0 && !e.closest('[role=dialog]')) {
      const x = (r.left + r.right) / 2, y = (r.top + r.bottom) / 2;
      if (x > helpBox.left && x < helpBox.right && y > helpBox.top && y < helpBox.bottom)
        found.push(`${name(e)} is under the Help button`);
    }
  }
  const nodes = [...document.querySelectorAll('.react-flow__node')].map(e => [e, e.getBoundingClientRect()]);
  nodes.forEach(([a, p], i) => nodes.slice(i + 1).forEach(([b, q]) => {
    if (p.left < q.right - 1 && q.left < p.right - 1 && p.top < q.bottom - 1 && q.top < p.bottom - 1)
      found.push(`${name(a)} overlaps ${name(b)}`);
  }));
  return [...new Set(found)];
}"""
UNDER_HELP = "is under the Help button"
TO_THE_END = """() => { for (const e of [document.scrollingElement, ...document.querySelectorAll('main, main *')])
  if (e.scrollHeight > e.clientHeight + 4 && /auto|scroll/.test(getComputedStyle(e).overflowY)) e.scrollTop = e.scrollHeight;
  window.scrollTo(0, document.documentElement.scrollHeight); }"""


class TestPageList(unittest.TestCase):
    def test_every_page_is_looked_at(self) -> None:
        """Runs without a browser: a new page has to be added to PAGES."""
        with open(os.path.join(ROOT, "shared/utils/dashboard/dashboard_server.py"), encoding="utf-8") as f:
            routes = re.findall(r'app\.get\("(/dashboard/[^"]+)", response_class=HTMLResponse', f.read())
        self.assertEqual(sorted(set(routes) - NOT_A_PAGE), sorted(PAGES))


@unittest.skipUnless(ENABLED, "MATE_BROWSER_TESTS=1 runs the dashboard in a browser")
class TestDashboardInBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from playwright.sync_api import sync_playwright
        cls.mate = Mate()
        cls.addClassCleanup(cls.mate.stop)
        cls.mate.start()
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)
        context = cls.browser.new_context()
        page = context.new_page()
        page.goto(cls.mate.url + "/login")
        page.fill("#username", USERNAME)
        page.fill("#password", PASSWORD)
        page.click("button[type=submit]")
        page.wait_for_url("**/dashboard/**")
        cls.signed_in = context.storage_state()
        context.close()

    def _open(self, size: str, theme: str) -> Any:
        width, height = SIZES[size]
        context = self.browser.new_context(viewport={"width": width, "height": height},
                                           storage_state=self.signed_in)
        self.addCleanup(context.close)
        context.add_init_script(f"localStorage.setItem('theme', '{theme}');"
                                f"localStorage.setItem('agentDashboardSelectedProjectId', '{self.mate.project_id}')")
        page = context.new_page()
        self.problems: List[str] = []
        page.on("console", lambda m: m.type == "error" and self.problems.append(f"console: {m.text[:300]}"))
        page.on("pageerror", lambda e: self.problems.append(f"script error: {str(e)[:300]}"))
        page.on("response", lambda r: r.status >= 400 and r.url.startswith(self.mate.url)
                and self.problems.append(f"HTTP {r.status}: {r.url[len(self.mate.url):]}"))
        return page

    def _url(self, path: str) -> str:
        return self.mate.url + path.replace("{agent_name}", self.mate.agent).replace("{token}", "unknown")

    def _look_at(self, size: str, theme: str) -> None:
        page = self._open(size, theme)
        broken: Dict[str, List[str]] = {}
        for path in PAGES:
            self.problems.clear()
            page.goto(self._url(path), wait_until="load")
            page.wait_for_timeout(1500)
            # A control may pass under the Help button, if scrolling to the end clears it
            found = [p for p in page.evaluate(LOOK) if not p.endswith(UNDER_HELP)]
            page.evaluate(TO_THE_END)
            page.wait_for_timeout(200)
            found += [p for p in page.evaluate(LOOK) if p.endswith(UNDER_HELP)]
            problems = list(self.problems) + found
            if problems:
                broken[path] = problems
        if broken:
            self.fail(f"{size}, {theme}:\n" + "\n".join(
                f"{path}\n    " + "\n    ".join(found) for path, found in broken.items()))

    def test_desktop_light(self) -> None:
        self._look_at("desktop", "light")

    def test_desktop_dark(self) -> None:
        self._look_at("desktop", "dark")

    def test_phone_light(self) -> None:
        self._look_at("phone", "light")

    def test_phone_dark(self) -> None:
        self._look_at("phone", "dark")

    def test_looking_finds_what_is_broken(self) -> None:
        page = self._open("desktop", "light")
        page.goto(self.mate.url + "/dashboard/settings")
        page.locator('#mateHelp [aria-label="Open help"]').wait_for(timeout=15000)
        self.assertEqual([p for p in page.evaluate(LOOK) if not p.endswith(UNDER_HELP)], [])
        page.evaluate("""() => {
          const help = document.querySelector('#mateHelp [aria-label="Open help"]').getBoundingClientRect();
          const add = html => document.body.insertAdjacentHTML('beforeend', html);
          add(`<button style="position:fixed;left:${help.left + 5}px;top:${help.top + 5}px;width:20px;height:20px">covered</button>`);
          add('<button style="position:fixed;left:1400px;width:200px">outside</button>');
          add('<div style="position:fixed;left:300px;top:300px;width:50px;height:40px;overflow:hidden"><button style="width:200px">cut</button></div>');
        }""")
        self.assertEqual(sorted(p for p in page.evaluate(LOOK) if "covered" in p or "outside" in p or "cut" in p), [
            'button "covered" is under the Help button', 'button "cut" is cut off by its box',
            'button "outside" is off the window'])

    def test_visual_builder(self) -> None:
        page = self._open("desktop", "light")
        page.goto(self.mate.url + f"/dashboard/agents/visual?project_id={self.mate.project_id}")
        page.wait_for_selector(".react-flow__node", timeout=15000)
        page.wait_for_timeout(1500)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.locator(".react-flow__node", has_text=self.mate.agent).first.click()
        page.wait_for_timeout(1000)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        # The tool dialog (config_modals.html): a tool's own fields show once it is ticked
        page.get_by_role("button", name="Configure").first.click()
        dialog = page.locator("#vbToolConfigModal")
        dialog.wait_for()
        self.assertFalse(page.is_visible("#vbGoogleCalendarIdContainer"))
        page.check("#vbGoogleCalendar")
        self.assertTrue(page.is_visible("#vbGoogleCalendarIdContainer"))
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        self.assertFalse(dialog.is_visible())
        page.get_by_role("button", name="Configure").first.click()
        page.check("#vbBrowser")
        dialog.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Saved", exact=True).wait_for()
        self.assertFalse(dialog.is_visible())
        agents = self.mate.call("GET", "/dashboard/api/agents")["configs"]
        tools = json.loads(next(a["tool_config"] for a in agents if a["name"] == self.mate.agent) or "{}")
        self.assertTrue(tools.get("browser"))
        self.assertEqual(self.problems, [])

    def test_memory_blocks(self) -> None:
        page = self._open("desktop", "dark")
        page.goto(self.mate.url + f"/dashboard/agents/{self.mate.agent}")
        page.evaluate(f"showMemoryBlocksModal({json.dumps(self.mate.agent)})")
        page.locator("#memoryBlocksList .mb-card").first.wait_for()
        page.get_by_role("button", name="Create block").click()
        page.fill("#createBlockLabel", "system_instruction_tone")
        page.fill("#createBlockValue", 'Answer "briefly" <b>please</b>')
        self.assertEqual(page.inner_text("#createBlockValueCharCount"), "30 Chars")
        page.locator("#createMemoryBlockModal").get_by_role("button", name="Create", exact=True).click()
        card = page.locator("#memoryBlocksList .mb-card", has_text="system_instruction_tone")
        card.wait_for()
        self.assertIn('Answer "briefly" <b>please</b>', card.inner_text())
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        card.get_by_role("button", name="Edit").click()
        page.locator("#editMemoryBlockModal").wait_for()
        self.assertEqual(page.input_value("#editBlockValue"), 'Answer "briefly" <b>please</b>')
        page.keyboard.press("Escape")
        self.assertFalse(page.is_visible("#editMemoryBlockModal"))
        self.assertTrue(page.is_visible("#memoryBlocksModal"))
        card.get_by_role("button", name="History").click()
        page.locator("#memoryBlockHistoryList .mb-card").first.wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        self.assertFalse(page.is_visible("#memoryBlocksModal"))
        self.assertEqual(self.problems, [])

    def test_file_search(self) -> None:
        # The stores are Gemini's: the test answers for the API with one store and its files
        name = '<img src=x data-injected>"store"'
        stores = {"stores": [{"store_name": "fileSearchStores/abc", "display_name": name}]}
        files = {"files": [{"store_name": "fileSearchStores/abc", "document_name": f"doc{i}",
                            "display_name": f"report-{i}.pdf", "status": "active", "file_size": 2048}
                           for i in range(7)]}
        page = self._open("desktop", "light")
        page.route("**/file-search/stores", lambda route: route.fulfill(json=stores))
        page.route("**/file-search/files", lambda route: route.fulfill(json=files))
        page.goto(self.mate.url + f"/dashboard/agents/{self.mate.agent}")
        page.click("details[data-section=filesearch] > summary")
        page.get_by_text(f"1 store(s): {name} | 7 file(s)").wait_for()
        page.locator("details[data-section=filesearch]").get_by_role("button", name="Manage").click()
        dialog = page.locator("#agentFileSearchModal")
        dialog.get_by_role("button", name=name).click()
        self.assertEqual(dialog.locator(".fs-file[data-file-name]").count(), 5)
        dialog.get_by_role("button", name="Show all 7 files (2 more)").click()
        self.assertEqual(dialog.locator(".fs-file[data-file-name]").count(), 7)
        dialog.get_by_label("Search files").fill("report-3")
        self.assertEqual(dialog.locator(".fs-file[data-file-name]").count(), 1)
        self.assertEqual(page.locator("[data-injected]").count(), 0)
        # New stores are no longer made (#555, 2.4): the project's one store is assigned, so
        # nothing is left to pick, and the hint points to the Knowledge page
        self.assertTrue(dialog.get_by_label("Store", exact=True).is_disabled())
        self.assertEqual(dialog.get_by_text("Create New Store").count(), 0)
        self.assertEqual(dialog.get_by_role("link", name="Knowledge").count(), 1)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        self.assertFalse(dialog.is_visible())
        self.assertEqual(self.problems, [])

    def test_agents_list(self) -> None:
        page = self._open("desktop", "dark")
        page.goto(self.mate.url + f"/dashboard/agents?project_id={self.mate.project_id}")
        root = page.locator("#agentsTableBody tr.agent-row").filter(
            has=page.locator("td[data-label=Name]", has_text=self.mate.agent)).first
        root.wait_for()
        rows = page.locator("#agentsTableBody tr.agent-row:not([hidden])")
        shown = rows.count()
        toggle = root.locator(".ag-toggle")
        if toggle.count():
            toggle.click()
            self.assertNotEqual(rows.count(), shown)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        # The clone dialog lists the projects by name, as text
        page.evaluate("window.projects.push({id: 999999, name: '<img src=x data-injected>'})")
        root.get_by_role("button", name="Clone to project").click()
        page.locator("#cloneAgentModal").wait_for()
        self.assertIn("<img src=x data-injected>", page.locator("#cloneTargetProject").inner_text())
        self.assertEqual(page.locator("[data-injected]").count(), 0)
        page.keyboard.press("Escape")
        self.assertFalse(page.is_visible("#cloneAgentModal"))
        self.assertEqual(self.problems, [])

    def test_agents_dialogs(self) -> None:
        page = self._open("phone", "light")
        page.goto(self.mate.url + f"/dashboard/agents?project_id={self.mate.project_id}")
        page.get_by_role("button", name="Manage Projects").click()
        page.locator("#projectModal").wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        self.assertFalse(page.is_visible("#projectModal"))
        # The import preview shows a file's agent names as text
        page.get_by_role("button", name="Import").click()
        page.set_input_files("#importFile", files=[{"name": "agents.json", "mimeType": "application/json",
            "buffer": json.dumps({"agents": [{"name": "<img src=x data-injected>"}]}).encode()}])
        page.locator("#importPreview").wait_for()
        self.assertIn("<img src=x data-injected>", page.inner_text("#importPreviewContent"))
        self.assertEqual(page.locator("[data-injected]").count(), 0)
        self.assertTrue(page.is_enabled("#importSubmitBtn"))
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Import").click()
        self.assertFalse(page.is_visible("#importPreview"))
        self.assertFalse(page.is_enabled("#importSubmitBtn"))
        page.keyboard.press("Escape")
        self.assertEqual(self.problems, [])
        # The instruction editor: Save writes it back, Escape doesn't
        page = self._open("desktop", "dark")
        page.goto(self.mate.url + f"/dashboard/agents/visual?project_id={self.mate.project_id}")
        page.locator(".react-flow__node", has_text=self.mate.agent).first.click()
        page.click("#vbPanelInstruction")
        page.locator("#editInstructionModal").wait_for()
        page.fill("#editInstructionModalTextarea", "Answer in one sentence.")
        page.locator("#editInstructionModal").get_by_role("button", name="Save", exact=True).click()
        self.assertEqual(page.input_value("#vbPanelInstruction"), "Answer in one sentence.")
        page.click("#vbPanelInstruction")
        page.fill("#editInstructionModalTextarea", "Not this.")
        page.keyboard.press("Escape")
        self.assertFalse(page.is_visible("#editInstructionModal"))
        self.assertEqual(page.input_value("#vbPanelInstruction"), "Answer in one sentence.")
        self.assertEqual(self.problems, [])

    def test_keys_sync_and_versions(self) -> None:
        page = self._open("desktop", "light")
        page.goto(self.mate.url + f"/dashboard/agents?project_id={self.mate.project_id}")
        page.select_option("#rootAgentFilter", self.mate.agent)
        # Widget keys: a new key's card, and its embed code over the list
        page.click("#rootAgentWidgetKeysBtn")
        keys = page.locator("#widgetKeysModal")
        keys.wait_for()
        page.fill("#widgetKeyLabel", 'Site "one" <b>')
        keys.get_by_role("button", name="Generate Key").click()
        card = keys.locator(".wk-card", has_text='Site "one" <b>')
        card.wait_for()
        card.get_by_role("button", name="Embed code").click()
        page.locator("#widgetEmbedCode", has_text="<script").wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        self.assertFalse(page.is_visible("#widgetEmbedModal"))
        self.assertTrue(keys.is_visible())
        page.keyboard.press("Escape")
        # Template sync: the project was made from a template
        page.get_by_role("button", name="Check for Updates").click()
        page.locator("#templateSyncModal .m-dialog-foot:not([hidden])").wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        self.assertFalse(page.is_visible("#templateSyncModal"))
        # Versions: the agent page's tab lists them, and one shows its diff and actions
        page.goto(self.mate.url + f"/dashboard/agents/{self.mate.agent}?tab=versions")
        page.click("#tab-versions")
        page.locator("#vhVersionList .vh-item").first.click()
        page.locator("#vhDiffActions").wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        self.assertEqual(self.problems, [])

    def test_docs(self) -> None:
        page = self._open("desktop", "dark")
        page.goto(self.mate.url + "/dashboard/docs")
        page.locator("#docsArticle h1").wait_for()
        page.fill("#docsSearch", "approval")
        page.locator("#docsResults .docs-result").first.wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.locator("#docsResults .docs-result").first.click()
        self.assertFalse(page.is_visible("#docsResults"))
        page.get_by_role("tab", name="Reference").click()
        page.locator("#docsNav .docs-nav-link").first.wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        # The API explorer: the format switch changes the frame
        page.get_by_role("tab", name="API explorer").click()
        page.locator("#docsApi").wait_for()
        page.get_by_role("radio", name="ReDoc").check(force=True)
        self.assertTrue(page.get_attribute("#docsIframe", "src").endswith("/redoc"))
        self.assertFalse(page.is_visible("#docsGuides"))
        phone = self._open("phone", "light")
        phone.goto(self.mate.url + "/dashboard/docs")
        phone.locator("#docsArticle h1").wait_for()
        self.assertTrue(phone.is_visible("#docsPageSelect"))
        self.assertFalse(phone.is_visible("#docsNav"))
        self.assertEqual(self.problems + phone.evaluate(LOOK), [])

    def test_trace_replay(self) -> None:
        # Traces need the ADK runtime's OTel export: the test answers for the API with one session
        agent = self.mate.agent
        events = [
            {"turn": 0, "agent": agent, "kind": "agent", "start_ms": 0, "end_ms": 900, "status": "OK"},
            {"turn": 0, "agent": agent, "kind": "llm", "start_ms": 50, "end_ms": 600, "status": "OK",
             "model": "gemini-2.5-flash", "fallback": True, "primary_model": "gpt-5"},
            {"turn": 1, "agent": agent, "kind": "agent", "start_ms": 1000, "end_ms": 1800, "status": "OK"},
            {"turn": 1, "agent": agent, "kind": "tool", "start_ms": 1100, "end_ms": 1500, "status": "ERROR",
             "tool": "google_search"},
        ]
        turns = [{"index": 0, "start_ms": 0, "started_at": "2026-12-01T09:00:00Z"},
                 {"index": 1, "start_ms": 1000, "started_at": "2026-12-01T09:01:00Z"}]
        sessions = {"sessions": [{"session_id": "session-1234567", "agents": [agent, "elsewhere"], "turns": 2}]}
        replay = {"timeline": {"events": events, "turns": turns, "duration_ms": 1800,
                               "agents": {agent: {}, "elsewhere": {}}}, "agent_configs": {}}
        page = self._open("desktop", "dark")
        page.route("**/dashboard/api/traces/sessions?*", lambda route: route.fulfill(json=sessions))
        page.route("**/dashboard/api/traces/replay?*", lambda route: route.fulfill(json=replay))
        page.goto(self.mate.url + f"/dashboard/agents/visual?project_id={self.mate.project_id}")
        page.wait_for_selector(".react-flow__node", timeout=15000)
        page.get_by_role("button", name="Replay").click()
        bar = page.locator(".tr-bar")
        bar.get_by_label("Session", exact=True).select_option("session-1234567")
        bar.get_by_text("Not on this canvas: elsewhere.").wait_for()
        self.assertEqual(bar.locator(".tr-turn").count(), 2)
        bar.get_by_role("button", name="tool google_search").click()
        self.assertEqual(bar.get_by_label("Position in the session").input_value(), "1100")
        self.assertIn("Turn 2 / 2", bar.inner_text())
        self.assertEqual(bar.locator(".tr-step-active").count(), 2)
        self.assertEqual(bar.locator(".tr-step-error").count(), 1)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        bar.get_by_role("button", name="Close replay").click()
        self.assertEqual(bar.count(), 0)
        self.assertEqual(self.problems, [])

    def test_template_library(self) -> None:
        page = self._open("phone", "dark")
        page.goto(self.mate.url + "/dashboard/templates")
        cards = page.locator(".template-card")
        cards.first.wait_for()
        every = cards.count()
        page.select_option("#categoryFilter", "support")
        page.wait_for_load_state("networkidle")
        self.assertLessEqual(cards.count(), every)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])

    def test_skill_from_the_catalog(self) -> None:
        page = self._open("desktop", "light")
        page.goto(self.mate.url + "/dashboard/skills")
        page.get_by_role("button", name="Add from catalog").click()
        page.get_by_role("button", name="Review meeting-notes").click()
        page.locator("#skillReview").wait_for()
        self.assertIn("assets/minutes-template.md", page.inner_text("#skillContent"))
        self.assertTrue(page.is_enabled("#skillSave"))
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.click("#skillSave")
        page.locator("#skillsTable", has_text="meeting-notes").wait_for()
        page.get_by_role("button", name="Add from catalog").click()
        page.locator("#skillCatalogTable", has_text="In this workspace").wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        self.assertEqual(self.problems, [])

    def test_knowledge_source_documents_and_try(self) -> None:
        page = self._open("phone", "dark")
        page.goto(self.mate.url + "/dashboard/knowledge")
        page.get_by_role("button", name="Add source").click()
        page.fill("#sourceName", "Handbook")
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.click("#knowledgeSourceSave")
        # An upload source opens its documents, to add its files
        page.locator("#knowledgeFiles").wait_for()
        page.set_input_files("#knowledgeFiles", files=[{
            "name": "refunds.md", "mimeType": "text/markdown",
            "buffer": b"Refunds <img src=x data-injected> take fourteen days."}])
        page.locator("#knowledgeDocumentsTable", has_text="refunds.md").wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        page.locator("#knowledgeTable", has_text="Handbook").wait_for()
        page.fill("#knowledgeQuery", "refunds")
        page.click("#knowledgeTryButton")
        page.locator("#knowledgeTryResults", has_text="fourteen days").wait_for()
        self.assertEqual(page.locator("[data-injected]").count(), 0)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])

    def test_generate_a_skill(self) -> None:
        # The model's draft, as the route answers it once checked
        skill_md = "---\nname: returns\ndescription: Answer questions about returns.\n---\nRead references/policy.md."
        check = {"ok": True, "name": "returns", "description": "Answer questions about returns.",
                 "skill_md": skill_md, "files": {"references/policy.md": '<img src=x data-injected> 30 days.'},
                 "errors": [], "notes": ["Written by the model from your description."]}
        page = self._open("phone", "dark")
        page.route("**/dashboard/api/skills/generate", lambda route: route.fulfill(json={"check": check, "model": "m"}))
        page.goto(self.mate.url + "/dashboard/skills")
        page.get_by_role("button", name="Generate").first.click()
        page.fill("#skillRequest", "Answer questions about our returns.")
        page.click("#skillGenerateButton")
        page.locator("#skillReview").wait_for()
        self.assertIn("references/policy.md", page.inner_text("#skillContent"))
        self.assertIn("Written by", page.inner_text("#skillNotes"))
        self.assertEqual(page.locator("[data-injected]").count(), 0)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.click("#skillBack")
        self.assertEqual(page.input_value("#skillText"), skill_md)
        page.keyboard.press("Escape")
        self.assertEqual(self.problems, [])

    def test_agent_configuration_fields(self) -> None:
        page = self._open("phone", "dark")
        page.goto(self.mate.url + f"/dashboard/agents/{self.mate.agent}")
        page.click("details[data-section=tools] > summary")
        page.click("details[data-section=planner] > summary")
        self.assertFalse(page.is_visible("#agentImageModelContainer"))
        page.check("#agentImageTools")
        self.assertTrue(page.is_visible("#agentImageModelContainer"))
        self.assertIn('"image_tools"', page.input_value("#agentToolConfig"))
        # Image editing (#373): its model field while ticked, and the JSON's other keys kept
        self.assertFalse(page.is_visible("#agentImageEditingModelContainer"))
        page.check("#agentImageEditing")
        self.assertIs(json.loads(page.input_value("#agentToolConfig")).get("image_editing"), True)
        page.fill("#agentImageEditingModel", "gpt-image-1")
        self.assertEqual(json.loads(page.input_value("#agentToolConfig")).get("image_editing"),
                         {"model": "gpt-image-1"})
        page.fill("#agentToolConfig", '{"image_editing": {"model": "gpt-image-1", "quality": "high"}}')
        page.fill("#agentImageEditingModel", "")
        self.assertEqual(json.loads(page.input_value("#agentToolConfig")).get("image_editing"), {"quality": "high"})
        # Client tools (#498): true in the JSON, and the hint while ticked
        self.assertFalse(page.is_visible("#agentClientToolsHint"))
        page.check("#agentClientTools")
        self.assertTrue(page.is_visible("#agentClientToolsHint"))
        self.assertIs(json.loads(page.input_value("#agentToolConfig")).get("client_tools"), True)
        page.uncheck("#agentClientTools")
        self.assertNotIn("client_tools", json.loads(page.input_value("#agentToolConfig")))
        page.select_option("#agentPlannerType", "BuiltInPlanner")
        self.assertTrue(page.is_visible("#agentThinkingModeContainer"))
        self.assertEqual(self.problems + page.evaluate(LOOK), [])

    def test_an_agent_is_put_on_a_model_group(self) -> None:
        self.mate.call("PUT", "/dashboard/api/platform/model-groups/fast", {
            "models": [{"model": MODEL, "confirmed": ["tools"]}]})
        page = self._open("desktop", "light")
        page.goto(self.mate.url + f"/dashboard/agents/{self.mate.agent}")
        page.check("#agentModelKindGroup", force=True)
        page.select_option("#agentModelGroup", "group/fast")
        page.get_by_text(f"Answers now: {MODEL}").wait_for()
        self.assertFalse(page.is_visible("#agentFallbackModel"))
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.click("#agentSaveBtn")
        page.get_by_text("Saved.").wait_for()
        page.get_by_text(f"Answers now: {MODEL}").wait_for()
        self.assertEqual(page.input_value("#agentModelGroup"), "group/fast")
        self.assertFalse(page.is_visible("#agentSaveBar"))
        # Back to a model, in the Visual Builder
        page.goto(self.mate.url + f"/dashboard/agents/visual?project_id={self.mate.project_id}")
        page.locator(".react-flow__node", has_text=self.mate.agent).first.click()
        page.get_by_text(f"Answers now: {MODEL}").wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.get_by_role("radio", name="Model").check(force=True)
        page.get_by_label("Model name").fill(MODEL)
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Agent updated").wait_for()
        agents = self.mate.call("GET", "/dashboard/api/agents")["configs"]
        self.assertEqual([a["model_name"] for a in agents if a["name"] == self.mate.agent], [MODEL])
        self.assertEqual(self.problems, [])

    def test_graph_routing_edges(self) -> None:
        # A graph agent with two sub-agents; its planner_config has a key the builder must keep
        project = self.mate.call("POST", "/dashboard/api/projects", data={"name": "Routing on the canvas"})
        project_id = str(project["project"]["id"])

        def create(name: str, kind: str, parents: List[str], planner: Dict[str, Any]) -> None:
            self.mate.call("POST", "/dashboard/api/agents", data={
                "name": name, "type": kind, "project_id": project_id, "model_name": MODEL,
                "description": f"{name} of the routing test", "instruction": "Answer briefly.",
                "parent_agents": json.dumps(parents), "planner_config": json.dumps(planner)})

        create("route_graph", "graph", [], {"edges": [["START", "route_first"]], "node_retry": {}})
        create("route_first", "llm", ["route_graph"], {})
        create("route_second", "llm", ["route_graph"], {})

        page = self._open("desktop", "light")
        page.goto(self.mate.url + f"/dashboard/agents/visual?project_id={project_id}")
        page.locator('.react-flow__node[data-id="route_second"]').wait_for(timeout=15000)
        page.wait_for_timeout(800)
        # Away from the toolbar at the canvas's foot
        page.evaluate("window.visualBuilder.zoomOut(); window.visualBuilder.zoomOut()")
        page.wait_for_timeout(400)
        # Draw route_first -> route_second
        page.locator('.react-flow__node[data-id="route_first"] .react-flow__handle.source').drag_to(
            page.locator('.react-flow__node[data-id="route_second"] .react-flow__handle.target'))
        bar = page.locator(".vb-routing-bar")
        bar.get_by_text("Routing changed in route_graph, not saved yet.").wait_for()
        page.locator('[data-testid="rf__edge-__wfedge__route_graph__1"]').wait_for()
        self.assertEqual(page.locator('.react-flow__edge[data-testid^="rf__edge-__wfedge__route_graph__"]').count(), 2)
        # Nothing saved yet: the parents and the edges are as they were
        saved = {a["name"]: a for a in self.mate.call("GET", f"/dashboard/api/agents?project_id={project_id}")["configs"]}
        self.assertEqual(json.loads(saved["route_graph"]["planner_config"])["edges"], [["START", "route_first"]])
        self.assertNotIn("route_first", json.loads(saved["route_second"]["parent_agents"] or "[]")
                         if isinstance(saved["route_second"]["parent_agents"], str) else saved["route_second"]["parent_agents"])

        # Give it a route, then save
        page.locator('[data-testid="rf__edge-__wfedge__route_graph__1"] .react-flow__edge-interaction').click(force=True)
        panel = page.locator(".vb-side")
        panel.get_by_text("route_first → route_second").wait_for()
        panel.get_by_label("Route", exact=True).fill("billing, refund")
        panel.get_by_role("button", name="Apply").click()
        page.locator(".react-flow__edge-textwrapper", has_text="billing, refund").wait_for()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        bar.get_by_role("button", name="Save routing").click()
        page.get_by_text("Routing saved", exact=True).wait_for()
        self.assertEqual(bar.count(), 0)
        saved = {a["name"]: a for a in self.mate.call("GET", f"/dashboard/api/agents?project_id={project_id}")["configs"]}
        self.assertEqual(json.loads(saved["route_graph"]["planner_config"]), {
            "edges": [["START", "route_first"], {"from": "route_first", "to": "route_second", "route": ["billing", "refund"]}],
            "node_retry": {}})

        # After a reload the builder draws what was saved; the default route and Delete
        page.reload()
        page.locator(".react-flow__edge-textwrapper", has_text="billing, refund").wait_for(timeout=15000)
        page.wait_for_timeout(400)
        page.evaluate("window.visualBuilder.zoomOut(); window.visualBuilder.zoomOut()")
        page.wait_for_timeout(400)
        page.locator(".react-flow__edge-textwrapper", has_text="billing, refund").click()
        panel.get_by_label("Default route: followed when no other route of route_first matches").check()
        panel.get_by_role("button", name="Apply").click()
        page.locator(".react-flow__edge-textwrapper", has_text="default").click()
        panel.get_by_role("button", name="Delete edge").click()
        self.assertEqual(page.locator('.react-flow__edge[data-testid^="rf__edge-__wfedge__route_graph__"]').count(), 1)
        bar.get_by_role("button", name="Discard").click()
        page.locator(".react-flow__edge-textwrapper", has_text="billing, refund").wait_for()
        # Backspace deletes the selected edge
        page.locator(".react-flow__edge-textwrapper", has_text="billing, refund").click()
        page.keyboard.press("Backspace")
        bar.wait_for()
        self.assertEqual(page.locator('.react-flow__edge[data-testid^="rf__edge-__wfedge__route_graph__"]').count(), 1)
        self.assertEqual(self.problems, [])

    def test_header_menu_and_tokens(self) -> None:
        # A second workspace brings the header's workspace switcher, the widest control
        self.mate.call("POST", "/dashboard/api/platform/workspaces", {
            "name": "A workspace with a rather long name", "slug": "long-named",
            "owner_email": "owner@example.com"})
        phone = self._open("phone", "light")
        phone.goto(self.mate.url + "/dashboard/overview")
        phone.locator("#workspaceSwitcher").wait_for()
        boxes = phone.evaluate("""() => [...document.querySelectorAll(
            'nav.dashboard-nav :is(#hamburgerBtn, .mate-brand-logo, .m-palette-open, #workspaceSwitcher, .theme-switcher, #userMenuButton)')]
            .filter(e => e.offsetParent).map(e => [e.id || e.className, e.getBoundingClientRect().toJSON()])""")
        self.assertEqual(len(boxes), 6)
        for i, (a, p) in enumerate(boxes):
            for b, q in boxes[i + 1:]:
                self.assertFalse(p["left"] < q["right"] - 1 and q["left"] < p["right"] - 1, f"{a} overlaps {b}")
        self.assertEqual(self.problems + phone.evaluate(LOOK), [])

        page = self._open("desktop", "dark")
        page.goto(self.mate.url + "/dashboard/overview")
        page.click("#userMenuButton")
        page.get_by_role("link", name="Personal Tokens").click()
        dialog = page.get_by_role("dialog", name="Personal Access Tokens")
        dialog.wait_for()
        self.assertEqual(page.evaluate("document.activeElement.id"), "newTokenName")
        self.assertFalse(page.is_visible("#userMenuDropdown"))
        page.fill("#newTokenName", '<img src=x data-injected>"ci"')
        dialog.get_by_role("button", name="Generate Token").click()
        dialog.get_by_text("Token generated successfully").wait_for()
        self.assertTrue(page.input_value("#generatedTokenVal"))
        row = dialog.locator("#tokensTableBody tr", has_text='"ci"')
        row.wait_for()
        self.assertEqual(row.locator(".m-badge-success").inner_text(), "Active")
        self.assertEqual(page.locator("[data-injected]").count(), 0)
        self.assertEqual(page.get_by_role("status").first.inner_text(), "Token generated successfully.")
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.keyboard.press("Escape")
        self.assertFalse(dialog.is_visible())
        self.assertEqual(self.problems, [])

    def test_an_app_signs_in_and_is_signed_out(self) -> None:
        import base64
        import hashlib
        import http.server
        import secrets
        import threading
        from urllib.parse import parse_qs, urlencode, urlsplit

        import httpx

        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        # The app's loopback listener
        reached: List[str] = []

        class Listener(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                reached.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"You can close this tab.")

            def log_message(self, *args: Any) -> None:
                pass

        listener = http.server.HTTPServer(("127.0.0.1", 0), Listener)
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        self.addCleanup(listener.shutdown)
        redirect = f"http://127.0.0.1:{listener.server_port}/callback"
        page = self._open("desktop", "light")
        page.goto(self.mate.url + "/auth/app/authorize?" + urlencode({
            "response_type": "code", "client_id": "mate-desktop", "redirect_uri": redirect,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "s1",
            "device_name": "<b data-injected>Test laptop</b>"}))
        page.get_by_role("heading", name="Allow an app?").wait_for()
        self.assertEqual(page.locator("[data-injected]").count(), 0)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.get_by_role("button", name="Allow").click()
        page.get_by_text("You can close this tab.").wait_for()
        query = parse_qs(urlsplit(reached[0]).query)
        self.assertEqual(query["state"], ["s1"])
        tokens = httpx.post(self.mate.url + "/auth/app/token", data={
            "grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": redirect,
            "client_id": "mate-desktop", "code_verifier": verifier}).json()
        bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
        self.assertEqual(httpx.get(self.mate.url + "/v1/models", headers=bearer).status_code, 200)

        page.goto(self.mate.url + "/dashboard/overview")
        page.click("#userMenuButton")
        page.get_by_role("link", name="Connected apps").click()
        dialog = page.get_by_role("dialog", name="Connected apps")
        row = dialog.locator("#appsTableBody tr", has_text="Test laptop")
        row.wait_for()
        self.assertEqual(page.locator("[data-injected]").count(), 0)
        self.assertIn("mate-desktop", row.inner_text())
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        row.get_by_role("button", name="Sign out").click()
        page.get_by_role("alertdialog", name="Sign out app").get_by_role("button", name="Sign out").click()
        dialog.get_by_text("No app is signed in as you.").wait_for()
        self.assertEqual(httpx.get(self.mate.url + "/v1/models", headers=bearer).status_code, 401)
        self.assertEqual(self.problems, [])

    def test_live_browser_dialog(self) -> None:
        # The server's browser is Playwright on the server: the test answers for its socket
        sent: List[str] = []

        def socket(ws: Any) -> None:
            ws.on_message(lambda message: sent.append(json.loads(message)["key"]))

        for size, theme in (("desktop", "light"), ("phone", "dark")):
            page = self._open(size, theme)
            page.route_web_socket("**/api/browser/interactive*", socket)
            page.goto(self.mate.url + f"/dashboard/workroom?agent={self.mate.agent}")
            page.get_by_role("button", name="Browser panel").click()
            dialog = page.get_by_role("dialog", name="MATE Live Browser")
            dialog.wait_for()
            dialog.get_by_text("Connected", exact=True).wait_for()
            self.assertEqual(page.evaluate("document.activeElement.id"), "wrBrowserCanvas", size)
            self.assertEqual(self.problems + page.evaluate(LOOK), [], f"{size}, {theme}")
            # Tab goes to the page in the browser; Escape closes the dialog and disconnects
            page.keyboard.press("Tab")
            self.assertEqual(page.evaluate("document.activeElement.id"), "wrBrowserCanvas")
            page.keyboard.press("Escape")
            self.assertFalse(dialog.is_visible())
            self.assertEqual(page.inner_text("#wrBrowserStatus"), "Disconnected")
            self.assertEqual(self.problems, [])
        self.assertEqual(sent, ["Tab", "Tab"])

    def test_deleting_several_sessions(self) -> None:
        agent, api = self.mate.agent, f"http://127.0.0.1:{self.mate.ports['agents']}"
        for n in range(5):
            httpx.post(f"{api}/apps/{agent}/users/bulk/sessions/bulk-{n}", json={}).raise_for_status()
        old = (datetime.now(timezone.utc) - timedelta(days=40)).strftime("%Y-%m-%d %H:%M:%S.%f")
        with closing(sqlite3.connect(os.path.join(self.mate.dir, "mate.db"))) as db, db:
            db.execute("UPDATE sessions SET update_time = ? WHERE id IN ('bulk-0', 'bulk-1')", (old,))
        page = self._open("phone", "dark")
        page.goto(self.mate.url + "/dashboard/sessions")
        page.select_option("#filterAgent", agent)
        # The list is drawn again when the search is answered, with nothing chosen
        with page.expect_response(lambda r: "search=bulk-" in r.url):
            page.get_by_placeholder("Search session ID, agent or user").fill("bulk-")
        page.wait_for_timeout(500)
        page.get_by_text("5 sessions", exact=True).wait_for()
        self.assertFalse(page.is_visible("#deleteSelectedBtn"))
        page.get_by_label("Select all sessions on this page").check()
        page.get_by_label("Select session bulk-4").uncheck()
        page.get_by_label("Select session bulk-1").uncheck()
        page.get_by_label("Select session bulk-0").uncheck()
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.get_by_role("button", name="Delete selected (2)").click()
        page.get_by_role("alertdialog").get_by_role("button", name="Delete").click()
        page.get_by_text("Deleted 2 conversations.").wait_for()
        page.get_by_text("3 sessions", exact=True).wait_for()
        self.assertFalse(page.is_visible("#deleteSelectedBtn"))
        self.assertFalse(page.is_visible("#deleteProgress"))
        # Older than 30 days, of the agent the list is filtered by. The count comes with a
        # 409, which the browser writes to its console
        page.get_by_role("button", name="Delete Older").click()
        self.assertEqual(page.input_value("#olderAgent"), agent)
        self.assertEqual(self.problems + page.evaluate(LOOK), [])
        page.fill("#olderDays", "30")
        page.get_by_role("button", name="Continue").click()
        asked = page.get_by_role("alertdialog")
        asked.get_by_text(f"Delete 2 conversations of {agent}").wait_for()
        self.problems.clear()
        asked.get_by_role("button", name="Delete").click()
        page.get_by_text("1 session", exact=True).wait_for()
        self.assertTrue(page.get_by_label("Select session bulk-4").is_visible())
        self.assertEqual(self.problems, [])

    def test_conversation_is_answered_and_named(self) -> None:
        page = self._open("desktop", "light")
        page.goto(self.mate.url + f"/dashboard/workroom?agent={self.mate.agent}")
        page.fill("#widgetInput", "Can you help me?")
        page.keyboard.press("Enter")
        page.get_by_text(ANSWER).first.wait_for(timeout=60000)
        page.get_by_text(TITLE).first.wait_for(timeout=30000)
        self.assertEqual(self.problems, [])

    def test_the_session_list_stays_when_another_is_opened(self) -> None:
        agent, app = self.mate.agent, f"/apps/{self.mate.agent}/users/{USERNAME}/sessions"
        for n in range(30):
            self.mate.call("POST", app, {"session_id": f"listed-{n:02d}", "state": {"_title": f"Listed {n:02d}"}})
        page = self._open("desktop", "light")
        page.goto(self.mate.url + f"/dashboard/workroom?agent={agent}")
        page.get_by_role("button", name="Show more").click()
        page.get_by_role("link", name="Listed 00").wait_for()
        # The list doesn't answer any more: what is shown is what the tab kept
        page.route("**/dashboard/api/workroom/sessions?*", lambda route: route.abort())
        page.get_by_role("link", name="Listed 00").click()
        page.wait_for_url("**session=listed-00")
        page.locator("a.sidebar-active", has_text="Listed 00").wait_for()
        page.unroute("**/dashboard/api/workroom/sessions?*")
        # Titles are searched as they are typed
        page.fill("#workroomSessionSearch", "listed 07")
        page.wait_for_function("document.querySelectorAll('#workroomSessionList a').length === 1")
        self.assertEqual(page.locator("#workroomSessionList a").get_attribute("title"), "Listed 07")

    def test_a_long_conversation_opens_at_its_end(self) -> None:
        agent, api = self.mate.agent, f"http://127.0.0.1:{self.mate.ports['agents']}"
        now = datetime.now(timezone.utc).timestamp()  # an old one would be deleted with the old ones
        turns = [(f"Question {n:02d}", f"Answer {n:02d}") for n in range(60)]
        events = [{"id": f"long-{n:02d}-{role}", "invocationId": f"long-{n:02d}", "timestamp": now + n,
                   "author": agent if role else "user",
                   "content": {"role": "model" if role else "user", "parts": [{"text": said}]}}
                  for n, turn in enumerate(turns) for role, said in enumerate(turn)]
        httpx.post(f"{api}/apps/{agent}/users/{USERNAME}/sessions",
                   json={"session_id": "long-one", "events": events}).raise_for_status()
        messages = "[...document.querySelectorAll('.widget-message')].map(e => e.innerText.trim())"
        for size, theme in (("desktop", "light"), ("phone", "dark")):
            page = self._open(size, theme)
            page.goto(self.mate.url + f"/dashboard/workroom?agent={agent}&session=long-one")
            page.get_by_text("Answer 59").wait_for()
            self.assertEqual(page.evaluate(messages), [said for turn in turns[35:] for said in turn])
            self.assertEqual(self.problems + page.evaluate(LOOK), [], f"{size}, {theme}")
            earlier = page.get_by_role("button", name="Show earlier messages")
            earlier.scroll_into_view_if_needed()
            was = page.get_by_text("Question 35").bounding_box()["y"]
            earlier.click()
            page.get_by_text("Question 10").wait_for(state="attached")
            # What was read stays where it was on the screen
            self.assertAlmostEqual(page.get_by_text("Question 35").bounding_box()["y"], was, delta=2)
            earlier.click()
            page.get_by_text("Question 00").wait_for(state="attached")
            self.assertEqual(page.evaluate(messages), [said for turn in turns for said in turn])
            self.assertFalse(earlier.is_visible())
            self.assertEqual(self.problems, [])

    def test_reload_all_builds_a_loaded_agent_anew(self) -> None:
        """No page, but the only suite that runs adk_main.py. A widget key relies on it too."""
        agent, api = self.mate.agent, f"http://127.0.0.1:{self.mate.ports['agents']}"

        def tool_tokens() -> int:
            answer = httpx.get(f"{api}/api/agent-setup/{agent}", timeout=60)
            return answer.raise_for_status().json()["server_tool_catalog_tokens"]

        def set_tools(tool_config: Any) -> None:
            with closing(sqlite3.connect(os.path.join(self.mate.dir, "mate.db"))) as db, db:
                db.execute("UPDATE agents_config SET tool_config = ? WHERE name = ?", (tool_config, agent))
            httpx.post(f"{api}/api/reload-all-agents", timeout=60).raise_for_status()

        with closing(sqlite3.connect(os.path.join(self.mate.dir, "mate.db"))) as db:
            [tools] = db.execute("SELECT tool_config FROM agents_config WHERE name = ?", (agent,)).fetchone()
        before = tool_tokens()
        self.addCleanup(set_tools, tools)
        set_tools(json.dumps({"code_executor": {"run_in": "server"}}))
        self.assertNotEqual(tool_tokens(), before)


if __name__ == "__main__":
    unittest.main()
