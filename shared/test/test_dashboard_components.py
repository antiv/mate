#!/usr/bin/env python3
"""
The dashboard pages moved to the components (#424, Dashboard 1-4) stay on them: no
Tailwind colour class in any template or script, and no style attribute in the
templates and scripts listed here. A colour the components lack belongs in static/css/components.css,
on the tokens (docs/dev/dashboard-components.md). The widget's admin page and the agent
wizard are here too; their scripts are not, as they set a value being chosen (the
preview's button colour, the test counter's bar). The Work Room's script is in its
template, so the one value it sets, the chat's width as its divider is dragged, is
let through by name (STYLE_ALLOWED).
"""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TAILWIND_COLOUR = re.compile(
    r"\b(?:[a-z]+:)*(?:bg|text|border|divide|ring|from|to)-"
    r"(?:gray|slate|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|"
    r"indigo|violet|purple|fuchsia|pink|rose|white|black)(?:-\d{2,3})?\b")
STYLE = re.compile(r"\bstyle\s*=|\.style\.")
# A value the person is choosing, set where it is chosen: path -> the code that sets it
STYLE_ALLOWED = {
    os.path.join("templates", "dashboard", "workroom.html"): "chatSide.style.flex",
}

TEMPLATES = [
    "_all_workspaces", "alerts", "app_keys", "approvals", "audit_logs", "evals", "guardrail_logs", "index", "integrations",
    "members", "migrations", "models", "rate_limits", "sessions", "settings", "traces", "triggers", "usage",
    "users", "wizard_leads", "wizard_orders", "wizard_pricing", "workspaces",
    "../widget/admin", "../wizard/wizard", "../login", "modals/config_modals", "modals/memory_blocks_modal", "modals/file_search_modal", "agents_visual", "agents", "modals/project_modal", "modals/import_agents_modal", "modals/save_template_modal", "modals/edit_instruction_modal", "modals/widget_keys_modal", "modals/template_sync_modal", "modals/version_history_modal", "partials/version_history_panes", "docs", "templates", "invitation", "workroom", "../base",
]
SCRIPTS = [
    "alerts-page", "app-keys-page", "approvals-page", "audit-logs-page", "data-table", "evals-page", "evals-playground",
    "guardrail-logs-page", "integrations-page", "members-page", "migrations-page", "models-page",
    "rate-limits-page", "sessions", "settings-page", "shop-orders-page", "traces", "triggers-page",
    "usage-page", "users-page", "wizard-leads-page", "wizard-pricing-page", "workspace-groups", "workspaces-page",
    "agent-tools", "agent-config", "monaco-fields", "modals/memory-blocks", "modals/file-search", "agents-visual-builder", "agent-management", "table-sorting", "agent-utils", "modals/project-management", "modals/widget-keys", "modals/template-sync", "modals/version-history", "docs-page", "template-gallery", "agent-forms", "trace-replay", "server-control", "dashboard-nav", "workflow-edges",
]


class TestPagesStayOnTheComponents(unittest.TestCase):

    def _check(self, path: str) -> None:
        with open(os.path.join(ROOT, path), encoding="utf-8") as f:
            source = f.read()
        self.assertEqual(TAILWIND_COLOUR.findall(source), [], f"{path}: Tailwind colour classes")
        if path in STYLE_ALLOWED:
            source = source.replace(STYLE_ALLOWED[path], "")
        self.assertEqual(STYLE.findall(source), [], f"{path}: style attributes")

    def test_templates(self) -> None:
        for name in TEMPLATES:
            with self.subTest(template=name):
                self._check(os.path.join("templates", "dashboard", f"{name}.html"))

    def test_scripts(self) -> None:
        for name in SCRIPTS:
            with self.subTest(script=name):
                self._check(os.path.join("static", "js", f"{name}.js"))

    def test_no_tailwind_colour_anywhere(self) -> None:
        # redesign.css no longer maps Tailwind's colours onto the theme's tokens
        for top in ("templates", os.path.join("static", "js")):
            for folder, _, files in os.walk(os.path.join(ROOT, top)):
                for name in files:
                    if not name.endswith((".html", ".js")):
                        continue
                    path = os.path.join(folder, name)
                    with open(path, encoding="utf-8") as f:
                        found = TAILWIND_COLOUR.findall(f.read())
                    with self.subTest(path=os.path.relpath(path, ROOT)):
                        self.assertEqual(found, [])

    def test_the_check_finds_them(self) -> None:
        for sample in ('class="bg-gray-100"', 'class="dark:text-white"', 'class="hover:bg-blue-700"', "text-red-600"):
            self.assertTrue(TAILWIND_COLOUR.search(sample), sample)
        for sample in ('<div style="x">', "el.style.background = 1"):
            self.assertTrue(STYLE.search(sample), sample)
        for sample in ('class="m-badge m-badge-success"', 'class="m-tone-danger"', "text-overflow: ellipsis"):
            self.assertFalse(TAILWIND_COLOUR.search(sample), sample)


if __name__ == "__main__":
    unittest.main()
