"""
Every function in server/ and auth_server.py says what it returns (#371).

A route's annotation also decides what FastAPI does with its answer: with one that is not
a Response class it validates and filters it. A route that answers a dict or a Response
says so with Union and takes response_model=None, since FastAPI refuses that union.
"""

import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


class TestServerReturnTypes(unittest.TestCase):

    def test_every_function_has_a_return_type(self):
        missing = []
        for path in sorted((ROOT / "server").rglob("*.py")) + [ROOT / "auth_server.py"]:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is None:
                    missing.append(f"{path.relative_to(ROOT)}:{node.lineno} {node.name}")
        self.assertFalse(missing, "Add a return type to: " + ", ".join(missing))


if __name__ == "__main__":
    unittest.main()
