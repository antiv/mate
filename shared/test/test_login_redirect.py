#!/usr/bin/env python3
"""
After signing in, the login page goes where ?redirect= says: only a path on this
server, as base.html and server/auth.py send there. Run the page's real safeRedirect
(templates/login.html) on what an attacker could put there.
"""

import json
import os
import re
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestLoginRedirect(unittest.TestCase):

    def _redirect(self, values):
        with open(os.path.join(ROOT, "templates", "login.html"), encoding="utf-8") as f:
            source = f.read()
        function = re.search(r"function safeRedirect\(value\) \{.*?\n        \}", source, re.S).group(0)
        script = f"{function}\nprocess.stdout.write(JSON.stringify({json.dumps(values)}.map(safeRedirect)));"
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30).stdout
        return json.loads(out)

    def test_a_path_on_this_server_is_kept(self) -> None:
        kept = ["/dashboard/agents", "/dashboard/usage?view=logs&days=7", "%2Fdashboard%2Fevals%3Fagent%3Da", "/"]
        self.assertEqual(self._redirect(kept),
                         ["/dashboard/agents", "/dashboard/usage?view=logs&days=7", "/dashboard/evals?agent=a", "/"])

    def test_anything_else_is_the_dashboard(self) -> None:
        refused = [None, "", "https://evil.example/", "//evil.example", "/\\evil.example", "\\\\evil.example",
                   "javascript:alert(1)", "%2F%2Fevil.example", "/\t/evil.example", "/\n/evil.example",
                   "%2F%09%2Fevil.example", "/%E0%A4%A", "dashboard"]
        self.assertEqual(self._redirect(refused), ["/dashboard"] * len(refused))


if __name__ == "__main__":
    unittest.main()
