#!/usr/bin/env python3
"""
static/js/workflow-edges.js: how the Visual Builder adds, routes and deletes a graph
agent's edges (#375). Every other entry is kept as it was, list chains included.
"""

import json
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parents[2] / "static" / "js" / "workflow-edges.js"


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestWorkflowEdges(unittest.TestCase):

    def _call(self, expression: str) -> Any:
        """Runs expression with E = MateWorkflowEdges and prints its JSON."""
        script = (f"const E = require({json.dumps(str(SCRIPT))});\n"
                  f"process.stdout.write(JSON.stringify({expression}));")
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
        return json.loads(result.stdout)

    def _pairs(self, edges: list) -> list:
        return self._call(f"E.pairs({json.dumps(edges)})")

    def test_pairs_cover_chains_dicts_and_lists_of_targets(self) -> None:
        edges = [["START", "a", "b"], {"from": "b", "to": ["c", "d"], "route": "x"}, {"from": "c", "to": "e"}]
        self.assertEqual(self._pairs(edges), [
            {"from": "START", "to": "a", "route": None, "ref": {"entry": 0, "chain": 0}},
            {"from": "a", "to": "b", "route": None, "ref": {"entry": 0, "chain": 1}},
            {"from": "b", "to": "c", "route": "x", "ref": {"entry": 1, "target": 0}},
            {"from": "b", "to": "d", "route": "x", "ref": {"entry": 1, "target": 1}},
            {"from": "c", "to": "e", "route": None, "ref": {"entry": 2}},
        ])

    def test_an_edge_is_added_once(self) -> None:
        edges = [["START", "a"]]
        added = self._call(f"E.add({json.dumps(edges)}, 'a', 'b')")
        self.assertEqual(added, [["START", "a"], {"from": "a", "to": "b"}])
        self.assertIsNone(self._call(f"E.add({json.dumps(added)}, 'a', 'b')"))
        # The same two nodes with a route is another edge
        routed = [{"from": "a", "to": "b", "route": "x"}]
        self.assertEqual(self._call(f"E.add({json.dumps(routed)}, 'a', 'b')"),
                         routed + [{"from": "a", "to": "b"}])

    def test_a_route_on_a_dict_entry(self) -> None:
        edges = [{"from": "a", "to": "b"}, ["START", "a"]]
        routed = self._call(f"E.setRoute({json.dumps(edges)}, {{entry: 0}}, 'refund')")
        self.assertEqual(routed, [{"from": "a", "to": "b", "route": "refund"}, ["START", "a"]])
        cleared = self._call(f"E.setRoute({json.dumps(routed)}, {{entry: 0}}, '')")
        self.assertEqual(cleared, edges)
        default = self._call(f"E.setRoute({json.dumps(edges)}, {{entry: 0}}, E.DEFAULT)")
        self.assertEqual(default[0]["route"], "__DEFAULT__")

    def test_a_route_on_a_step_of_a_chain_splits_it(self) -> None:
        edges = [["START", "a", "b", "c"]]
        routed = self._call(f"E.setRoute({json.dumps(edges)}, {{entry: 0, chain: 1}}, 'go')")
        self.assertEqual(routed, [["START", "a"], {"from": "a", "to": "b", "route": "go"}, ["b", "c"]])
        first = self._call(f"E.setRoute({json.dumps(edges)}, {{entry: 0, chain: 0}}, 'go')")
        self.assertEqual(first, [{"from": "START", "to": "a", "route": "go"}, ["a", "b", "c"]])
        # Each edge is drawn as before
        self.assertEqual([(p["from"], p["to"]) for p in self._pairs(routed)],
                         [("START", "a"), ("a", "b"), ("b", "c")])

    def test_a_route_on_one_of_several_targets(self) -> None:
        edges = [{"from": "r", "to": ["a", "b", "c"], "route": ["x", "y"]}]
        routed = self._call(f"E.setRoute({json.dumps(edges)}, {{entry: 0, target: 1}}, 'z')")
        self.assertEqual(routed, [{"from": "r", "to": ["a", "c"], "route": ["x", "y"]},
                                  {"from": "r", "to": "b", "route": "z"}])

    def test_deleting(self) -> None:
        chain = [["START", "a", "b", "c"], {"from": "c", "to": "d"}]
        self.assertEqual(self._call(f"E.remove({json.dumps(chain)}, {{entry: 0, chain: 1}})"),
                         [["START", "a"], ["b", "c"], {"from": "c", "to": "d"}])
        self.assertEqual(self._call(f"E.remove({json.dumps(chain)}, {{entry: 0, chain: 0}})"),
                         [["a", "b", "c"], {"from": "c", "to": "d"}])
        self.assertEqual(self._call(f"E.remove({json.dumps(chain)}, {{entry: 1}})"), [chain[0]])
        fan = [{"from": "r", "to": ["a", "b"], "route": "x"}]
        self.assertEqual(self._call(f"E.remove({json.dumps(fan)}, {{entry: 0, target: 0}})"),
                         [{"from": "r", "to": "b", "route": "x"}])

    def test_routes_as_typed_and_shown(self) -> None:
        self.assertEqual(self._call("['', '  ', 'refund', 'a, b'].map(E.parseRoute)"),
                         [None, None, "refund", ["a", "b"]])
        self.assertEqual(self._call("[null, 'x', ['a', 'b'], E.DEFAULT].map(E.routeLabel)"),
                         ["", "x", "a, b", "default"])


if __name__ == "__main__":
    unittest.main()
