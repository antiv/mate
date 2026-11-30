#!/usr/bin/env python3
"""
The Session Inspector and the trace view draw what people and models wrote: prompts,
answers, a tool's arguments and output, a span's name and attributes. Run each page's
real code (static/js/sessions.js, traces.js) on a session and a trace with markup in
every field, and check that none of it reaches the page as markup.
"""

import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOSTILE = "<img src=x onerror=alert(1)>"

# A page without a browser: the elements it writes into, and the helpers base.html gives
HARNESS = """
const fs = require('fs'), vm = require('vm');
const els = {};
const el = (id) => (els[id] = els[id] || { id, innerHTML: '', textContent: '', value: '', hidden: true });
globalThis.window = globalThis;
globalThis.location = { search: '' };
globalThis.document = { getElementById: el, addEventListener() {} };
globalThis.MateTable = function () { this.setRows = () => {}; this.reload = () => {}; };
MateTable.esc = require(%(table)s).esc;
globalThis.mateActions = { allow() {}, attr: (list) => MateTable.esc(JSON.stringify(list)) };
globalThis.mateDialog = { open() {}, close() {} };
globalThis.mateTabs = { init() {} };
globalThis.mateScope = { params: (p) => p, url: (u) => u, label: () => '' };
globalThis.formatDateTime = (v) => String(v);
globalThis.EMPTY_VALUE = '-';
globalThis.fetch = async () => ({ ok: true, json: async () => (%(body)s) });
vm.runInThisContext(fs.readFileSync(%(page)s, 'utf8'));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestSessionTraceEscaping(unittest.TestCase):

    def _run(self, page: str, body: dict, call: str, element: str) -> str:
        script = HARNESS % {
            "table": json.dumps(os.path.join(ROOT, "static", "js", "data-table.js")),
            "page": json.dumps(os.path.join(ROOT, "static", "js", page)),
            "body": json.dumps(body),
        } + f"\n({call}).then(() => process.stdout.write(els[{json.dumps(element)}].innerHTML));\n"
        return subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True,
                              timeout=30).stdout

    def test_the_session_inspector_escapes_every_field(self) -> None:
        session = {
            "id": HOSTILE, "app_name": HOSTILE, "user_id": HOSTILE, "runtime": "adk",
            "state": {"note": HOSTILE},
            "events": [
                {"author": "user", "content": {"role": "user", "parts": [{"text": HOSTILE}]}},
                {"author": HOSTILE, "usageMetadata": {"totalTokenCount": HOSTILE},
                 "content": {"role": "model", "parts": [
                     {"text": HOSTILE, "thought": True}, {"text": HOSTILE},
                     {"functionCall": {"name": HOSTILE, "args": {"q": HOSTILE}}}]}},
                {"author": "agent", "content": {"role": "user", "parts": [
                    {"functionResponse": {"name": HOSTILE, "response": {"r": HOSTILE}}}]}},
            ],
        }
        html = self._run("sessions.js", session, "sessionsApp.inspectSession('adk', 'a', 'u', 's')",
                         "sessionInspectorContent")
        self.assertNotIn("<img", html)
        self.assertIn("&lt;img", html)
        self.assertIn("Tool Output", html)  # a tool's output, in an event of the user's role

    def test_the_trace_view_escapes_every_field(self) -> None:
        trace = {"traces": [{"trace_id": "t1", "spans": [
            {"span_id": "a", "name": HOSTILE, "status": HOSTILE, "duration_ms": 1,
             "attributes": {"gen_ai.conversation.id": HOSTILE, "x": HOSTILE}},
            {"span_id": "b", "parent_span_id": "a", "name": HOSTILE, "attributes": {}},
        ]}]}
        html = self._run("traces.js", trace, "TracesPage.show('t1', 24)", "traceDetailContent")
        self.assertNotIn("<img", html)
        self.assertIn("m-span-children", html)
        self.assertIn("replay=%3Cimg", html)  # the session id in the replay link is encoded


if __name__ == "__main__":
    unittest.main()
