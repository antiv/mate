#!/usr/bin/env python3
"""
The Sessions page's list of ADK sessions (DashboardServer._get_sessions).

It read every row of the sessions table to show one page, and counted each page row's
events by session id alone, which ADK's index on events (app_name, user_id,
session_id, timestamp) can't serve: a scan of the events table for each. It ran on
the event loop, so the whole auth server waited. The database now counts, orders and
pages, a page row's events are read by its whole key, and one engine serves every call.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from sqlalchemy import create_engine, text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.utils.dashboard.dashboard_server import DashboardServer

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
START = datetime(2026, 11, 1, 12, 0, 0)


class TestAdkSessionsPage(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "sessions.db"
        engine = create_engine(f"sqlite:///{path}")
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE sessions (app_name TEXT, user_id TEXT, id TEXT, state TEXT, "
                              "create_time DATETIME, update_time DATETIME, PRIMARY KEY (app_name, user_id, id))"))
            conn.execute(text("CREATE TABLE events (id TEXT, app_name TEXT, user_id TEXT, session_id TEXT, "
                              "invocation_id TEXT, timestamp DATETIME, event_data TEXT, "
                              "PRIMARY KEY (id, app_name, user_id, session_id))"))
            # 120 sessions, newest last: s119 is the newest. Every tenth is support_bot's.
            for i in range(120):
                app = "support_bot" if i % 10 == 0 else "sales_bot"
                when = START + timedelta(minutes=i)
                conn.execute(text("INSERT INTO sessions VALUES (:app, 'u1', :id, '{}', :t, :t)"),
                             {"app": app, "id": f"s{i}", "t": when})
            # Two events of s119, and one of a session of another app with the same id
            for n, (app, sid) in enumerate((("sales_bot", "s119"), ("sales_bot", "s119"), ("other_bot", "s119"))):
                data = {"content": {"parts": [{"text": f"reply {n} of {app}"}]}}
                conn.execute(text("INSERT INTO events VALUES (:id, :app, 'u1', :sid, 'inv', :t, :data)"),
                             {"id": f"e{n}", "app": app, "sid": sid, "t": START + timedelta(hours=5, minutes=n),
                              "data": json.dumps(data)})
        engine.dispose()

        with patch("shared.utils.database_client.get_database_client", return_value=MagicMock()):
            self.server = DashboardServer(FastAPI(), PROJECT_ROOT)
        self.server.db_client = None  # no LangGraph store
        self.server.session_service_uri = f"sqlite:///{path}"
        self.addCleanup(lambda: self.server._adk_engine and self.server._adk_engine.dispose())

    def _page(self, **kwargs):
        return self.server._get_sessions(runtime="adk", **kwargs)

    def test_newest_first_a_page_at_a_time(self):
        first = self._page(page=1, limit=50)
        self.assertEqual((first["total"], first["pages"]), (120, 3))
        self.assertEqual([s["id"] for s in first["sessions"][:3]], ["s119", "s118", "s117"])
        second = self._page(page=2, limit=50)
        self.assertEqual([s["id"] for s in second["sessions"]], [f"s{i}" for i in range(69, 19, -1)])
        last = self._page(page=3, limit=50)
        self.assertEqual(len(last["sessions"]), 20)

    def test_a_rows_events_are_its_own_by_the_whole_key(self):
        newest = self._page(page=1, limit=1)["sessions"][0]
        self.assertEqual((newest["id"], newest["event_count"]), ("s119", 2))
        self.assertEqual(newest["last_preview"], "reply 1 of sales_bot")
        self.assertTrue(newest["updated_at"].startswith("2026-11-01"))

    def test_filters_and_the_workspace_count_before_paging(self):
        exact = self._page(app_name="support_bot", exact_app=True, limit=5)
        self.assertEqual(exact["total"], 12)
        self.assertEqual([s["id"] for s in exact["sessions"]], ["s110", "s100", "s90", "s80", "s70"])
        with patch("shared.utils.dashboard.dashboard_server.agents_outside", return_value=["sales_bot"]):
            self.server.db_client = MagicMock()
            scoped = self.server._get_sessions(runtime="adk", workspace_id=2, limit=50)
        self.assertEqual(scoped["total"], 12)
        self.assertEqual({s["app_name"] for s in scoped["sessions"]}, {"support_bot"})

    def test_both_runtimes_merge_by_time(self):
        lg = MagicMock()
        row = MagicMock(id="lg1", app_name="sales_bot", user_id="u1",
                        created_at=START + timedelta(minutes=118, seconds=30),
                        updated_at=START + timedelta(minutes=118, seconds=30))
        query = lg.get_session.return_value.query.return_value
        query.with_entities.return_value.distinct.return_value = [("sales_bot",)]
        query.with_entities.return_value.scalar.return_value = 1
        query.with_entities.return_value.order_by.return_value.limit.return_value.all.return_value = [row]
        self.server.db_client = lg
        page = self.server._get_sessions(runtime="all", limit=3)
        self.assertEqual(page["total"], 121)
        self.assertEqual([s["id"] for s in page["sessions"]], ["s119", "lg1", "s118"])

    def test_a_users_session_events_are_that_users_alone(self):
        # Another person's session of the same agent and id, as in one Slack thread
        with self.server._adk_session_engine().begin() as conn:
            conn.execute(text("INSERT INTO sessions VALUES ('sales_bot', 'u2', 's119', '{}', :t, :t)"),
                         {"t": START})
            conn.execute(text("INSERT INTO events VALUES ('e9', 'sales_bot', 'u2', 's119', 'inv', :t, :data)"),
                         {"t": START, "data": json.dumps({"content": {"parts": [{"text": "u2's words"}]}})})
        store = MagicMock()
        store.get_session.return_value = None
        with patch("shared.utils.langgraph.session_store.get_session_store", return_value=store):
            texts = {user: [e["content"]["parts"][0]["text"]
                            for e in self.server._get_user_session_events("sales_bot", user, "s119")]
                     for user in ("u1", "u2")}
            self.assertIsNone(self.server._get_user_session_events("sales_bot", "", "s119"))
        self.assertEqual(texts, {"u1": ["reply 0 of sales_bot", "reply 1 of sales_bot"], "u2": ["u2's words"]})

    def test_one_engine_serves_every_call(self):
        self._page()
        engine = self.server._adk_engine
        self._page(page=2)
        self.server._get_session_detail("adk", "sales_bot", "u1", "s119")
        self.assertIs(self.server._adk_session_engine(), engine)


if __name__ == "__main__":
    unittest.main()
