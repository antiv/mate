#!/usr/bin/env python3
"""
server/loop_monitor.py: a held event loop is logged with the requests in flight, and
the auth server's plain routes don't hold it.
"""

import os
import sys
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from server import loop_monitor
from server.loop_monitor import LoopMonitorMiddleware


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(LoopMonitorMiddleware)

    @app.get("/blocking")
    async def blocking():
        time.sleep(0.4)  # what a database query in an async route does to the loop
        return {}

    @app.get("/quick")
    async def quick():
        return {}

    @app.get("/threaded")
    def threaded():
        time.sleep(0.4)  # the same work in a plain route: FastAPI's thread pool
        return {}

    return app


class TestLoopMonitor(unittest.TestCase):

    def setUp(self):
        loop_monitor._task = None
        loop_monitor._in_flight.clear()
        loop_monitor._collections.clear()

    def _warnings(self, path: str) -> list:
        with patch.dict(os.environ, {"EVENT_LOOP_LAG_WARN_MS": "200"}), \
                TestClient(_app()) as client, \
                self.assertLogs("server.loop_monitor", "WARNING") as logs:
            client.get("/quick")  # starts the watcher, as the server's first request does
            time.sleep(0.25)
            client.get(path)
            time.sleep(0.3)  # the watcher runs on the client's loop thread
            # assertLogs needs one record; a harmless one when the monitor stays quiet
            loop_monitor.logger.warning("end")
        return [r for r in logs.output if "blocked" in r]

    def test_an_async_route_that_blocks_is_named(self):
        warnings = self._warnings("/blocking")
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("GET /blocking", warnings[0])

    def test_a_plain_route_leaves_the_loop_free(self):
        self.assertEqual(self._warnings("/threaded"), [])

    def test_a_long_garbage_collection_is_named(self):
        """A collection holds the loop from any thread, with no request in flight."""
        with patch.object(loop_monitor.time, "monotonic", side_effect=[10.0, 10.38, 20.0, 20.01]):
            loop_monitor._on_gc("start", {"generation": 2})
            loop_monitor._on_gc("stop", {"generation": 2})
            loop_monitor._on_gc("start", {"generation": 0})
            loop_monitor._on_gc("stop", {"generation": 0})  # 10 ms: not worth naming
        self.assertEqual(loop_monitor.collections_between(10.0, 10.5), "generation 2 for 380 ms")
        self.assertEqual(loop_monitor.collections_between(11.0, 30.0), "")

    def test_the_server_freezes_what_it_loaded_before_it_serves(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                               "auth_server.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertLess(source.index("gc.freeze()"), source.index("uvicorn.run(app"))

    def test_the_warning_can_be_turned_off(self):
        with patch.dict(os.environ, {"EVENT_LOOP_LAG_WARN_MS": "0"}):
            self.assertEqual(loop_monitor.warn_ms(), 0)
        with patch.dict(os.environ, {"EVENT_LOOP_LAG_WARN_MS": "soon"}):
            self.assertEqual(loop_monitor.warn_ms(), 250)


if __name__ == "__main__":
    unittest.main()
