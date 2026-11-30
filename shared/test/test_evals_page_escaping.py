#!/usr/bin/env python3
"""
The Evals page draws test cases and rated-down answers whose text came from people: a
test case made with "Add to evals" holds a user's question. Run the page's real code
(static/js/evals-page.js) on a test case and a rating with markup in every field, and
check that none of it reaches the page as markup. The test cases' cells were drawn
unescaped before the page moved to the components (#424, Dashboard 3).
"""

import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOSTILE = '"><img src=x onerror=alert(1)>'


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestEvalsPageEscaping(unittest.TestCase):

    def _draw(self, setup: str, element: str) -> str:
        script = f"""
const fs = require('fs'), vm = require('vm');
const els = {{}};
globalThis.window = globalThis;
globalThis.document = {{ getElementById: (id) => (els[id] = els[id] || {{ innerHTML: '', value: '' }}), addEventListener() {{}} }};
globalThis.MateTable = {{ esc: require({json.dumps(os.path.join(ROOT, "static", "js", "data-table.js"))}).esc }};
globalThis.mateActions = {{ allow() {{}}, attr: (list) => MateTable.esc(JSON.stringify(list)) }};
vm.runInThisContext(fs.readFileSync({json.dumps(os.path.join(ROOT, "static", "js", "evals-page.js"))}, 'utf8'));
vm.runInThisContext({json.dumps(setup)});
process.stdout.write(els[{json.dumps(element)}].innerHTML);
"""
        return subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True,
                              timeout=30).stdout

    def test_a_test_case_s_text_is_escaped(self) -> None:
        case = {"id": 1, "agent_name": "a", "input": HOSTILE, "expected_output": HOSTILE,
                "eval_method": HOSTILE, "latest_result": {"score": 0.5, "model_name": HOSTILE, "model_group": HOSTILE}}
        html = self._draw(f"_testCases = [{json.dumps(case)}]; renderTestCases();", "tcTableBody")
        self.assertNotIn("<img", html)
        self.assertGreaterEqual(html.count("&lt;img"), 5)

    def test_a_rated_down_answer_is_escaped(self) -> None:
        rating = {"id": 2, "agent_name": HOSTILE, "question": HOSTILE, "answer": HOSTILE, "comment": HOSTILE,
                  "session_available": True, "test_case_id": None}
        html = self._draw(f"_ratedDown = [{json.dumps(rating)}]; renderRatedDown();", "rdTableBody")
        self.assertNotIn("<img", html)
        self.assertGreaterEqual(html.count("&lt;img"), 4)


if __name__ == "__main__":
    unittest.main()
