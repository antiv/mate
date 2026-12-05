#!/usr/bin/env python3
"""
End users on the Usage page and in GET /dashboard/api/stats (#498, 10.3): how many
people the period's successful calls were for, per agent, with how many were counted
by IP address, scoped like the rest of Usage.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.sessions import SessionMiddleware

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.test.request_context_helpers import as_caller
from shared.utils.dashboard.dashboard_server import DashboardServer
from shared.utils.models import Base, TokenUsageLog

ANA, BO, VISITOR = "id:" + "a" * 32, "id:" + "b" * 32, "ip:" + "c" * 32


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TestEndUserStats(unittest.TestCase):

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", poolclass=StaticPool,
                                    connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        db = MagicMock()
        db.get_session.side_effect = lambda: self.Session()
        p = patch('shared.utils.database_client.get_database_client', return_value=db)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.engine.dispose)
        root = Path(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        self.app = FastAPI()
        self.app.add_middleware(SessionMiddleware, secret_key="test")
        self.server = DashboardServer(self.app, root)
        self.server.db_client = db
        self.rows = 0

    def _row(self, agent, end_user, user_id="app", status="SUCCESS", hours_ago=1, workspace_id=1):
        self.rows += 1
        session = self.Session()
        session.add(TokenUsageLog(
            request_id=f"r-{self.rows}", session_id="s", user_id=user_id, agent_name=agent,
            model_name="m", prompt_tokens=1, response_tokens=1, status=status, end_user=end_user,
            timestamp=_utcnow() - timedelta(hours=hours_ago), workspace_id=workspace_id))
        session.commit()
        session.close()

    def _traffic(self):
        # support: Ana twice, Bo, a visitor by IP twice
        for end_user in (ANA, ANA, BO, VISITOR, VISITOR):
            self._row("support", end_user)
        # sales: Ana again, from another MATE user
        self._row("sales", ANA, user_id="alice")
        # Not counted: a failure, a row without a tag, one before the period, another workspace's
        self._row("support", "id:" + "e" * 32, status="ERROR")
        self._row("support", None)
        self._row("support", "id:" + "f" * 32, hours_ago=24 * 100)
        self._row("support", "id:" + "d" * 32, workspace_id=2)

    def test_counts(self):
        self._traffic()
        end_users = self.server._get_usage_stats(days=7, workspace_id=1)["end_users"]
        self.assertEqual((end_users["total"], end_users["by_ip"]), (3, 1))
        self.assertEqual(end_users["per_agent"], [
            {"agent": "support", "end_users": 3, "by_ip": 1},
            {"agent": "sales", "end_users": 1, "by_ip": 0}])

    def test_another_workspace(self):
        self._traffic()
        end_users = self.server._get_usage_stats(days=7, workspace_id=2)["end_users"]
        self.assertEqual(end_users["total"], 1)

    def test_a_members_own_runs(self):
        self._traffic()
        end_users = self.server._get_usage_stats(days=7, user_id="alice", workspace_id=1)["end_users"]
        self.assertEqual(end_users["per_agent"], [{"agent": "sales", "end_users": 1, "by_ip": 0}])

    def test_no_tagged_rows(self):
        self._row("support", None)
        self.assertEqual(self.server._get_usage_stats(days=7, workspace_id=1)["end_users"],
                         {"total": 0, "by_ip": 0, "per_agent": []})

    def test_the_api(self):
        self._traffic()
        as_caller(self.app, "admin", True)
        resp = TestClient(self.app).get("/dashboard/api/stats")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["end_users"]["total"], 3)

    def _page(self):
        as_caller(self.app, "admin", True)
        resp = TestClient(self.app).get("/dashboard/usage")
        self.assertEqual(resp.status_code, 200)
        return resp.text

    def test_the_page(self):
        self._traffic()
        page = self._page()
        self.assertIn('id="endUsers">3<', page)
        self.assertIn('id="endUsersByIp">1 by IP address<', page)
        self.assertIn('id="endUsersByAgent"', page)
        self.assertIn("usage-and-audit.md#end-users", page)

    def test_the_page_without_tagged_rows(self):
        self._row("support", None)
        page = self._page()
        self.assertIn('id="endUsers">0<', page)
        self.assertNotIn('id="endUsersByAgent"', page)


if __name__ == "__main__":
    unittest.main()
