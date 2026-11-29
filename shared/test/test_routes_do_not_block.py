#!/usr/bin/env python3
"""
No route of the auth server is async without awaiting anything.

Every request of the auth server, an agent's reply streaming to a client included,
runs on one event loop. An async route runs on it, and if it awaits nothing, its
database queries and other blocking work hold the loop for every other request; the
Sessions page held it long enough for the reverse proxy to answer 502. A route that
awaits nothing is a plain function, which FastAPI runs in its thread pool. One that
awaits only its body takes it from server/request_body.py instead.
"""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FILES = [ROOT / "auth_server.py", *sorted((ROOT / "server").glob("*.py")),
         *sorted(p for p in (ROOT / "shared/utils").rglob("*.py") if "/test" not in p.as_posix())]
METHODS = {"get", "post", "put", "delete", "patch", "api_route", "head", "options"}


def _is_route(fn: ast.AsyncFunctionDef) -> bool:
    for decorator in fn.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr in METHODS:
            return True
    return False


def _awaits(fn: ast.AsyncFunctionDef) -> bool:
    stack = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
            return True
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))
    return False


class TestRoutesDoNotBlock(unittest.TestCase):

    def test_no_async_route_awaits_nothing(self):
        offenders = []
        for path in FILES:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.AsyncFunctionDef) and _is_route(node) and not _awaits(node):
                    offenders.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno} {node.name}")
        self.assertEqual(offenders, [], "Async routes that await nothing hold the event loop for every "
                                        "other request; make them plain functions (def):\n"
                                        + "\n".join(offenders))

    def test_the_rule_finds_one(self):
        tree = ast.parse("@router.get('/x')\nasync def x():\n    return 1\n")
        self.assertFalse(_awaits(tree.body[0]))
        self.assertTrue(_is_route(tree.body[0]))


if __name__ == "__main__":
    unittest.main()
