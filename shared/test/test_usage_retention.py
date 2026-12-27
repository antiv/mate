#!/usr/bin/env python3
"""USAGE_RETENTION_DAYS (shared/utils/usage_retention.py): what is deleted, what never is,
and what the Usage page then shows."""

import os
import sys
import unittest
from datetime import datetime, timedelta
from typing import Any, List, Optional
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.test.request_context_helpers import as_caller
from shared.test.test_usage_page_scope import _TwoUsers, _utcnow
from shared.utils import usage_retention
from shared.utils.models import AgentResponse, ResponseFeedback, TokenUsageLog


def kept_for(days: Optional[str]) -> Any:
    return patch.dict(os.environ, {"USAGE_RETENTION_DAYS": days or ""})


class TestDays(unittest.TestCase):

    def test_what_a_value_means(self) -> None:
        for value, days in (("", None), ("0", None), ("90", 90), (" 90 ", 90), ("31", 31), ("7", 31), ("1", 31)):
            with kept_for(value):
                self.assertEqual(usage_retention.days_kept(), days, value)
        for value in ("a year", "-5", "30.5"):
            with kept_for(value), self.assertLogs(usage_retention.logger, "ERROR"):
                self.assertIsNone(usage_retention.days_kept(), value)

    def test_the_oldest_day_is_kept_whole(self) -> None:
        with kept_for("40"):
            self.assertEqual(usage_retention.kept_since(datetime(2026, 12, 27, 15, 30)), datetime(2026, 11, 17))
        with kept_for("99999999"):
            self.assertIsNone(usage_retention.kept_since())


class TestPass(_TwoUsers):

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(patch.stopall)
        patch.object(usage_retention, "get_database_client", return_value=self.server.db_client).start()
        with self.Session() as session:
            for days in (30, 60, 61, 62):
                when = _utcnow() - timedelta(days=days)
                session.add(TokenUsageLog(request_id=f"r-{days}", session_id=f"s-{days}", user_id="alice",
                                          agent_name="alice_agent", model_name="m", prompt_tokens=1,
                                          response_tokens=1, status="SUCCESS", cost_usd=1.0, timestamp=when))
                session.add(AgentResponse(invocation_id=f"r-{days}", session_id=f"s-{days}", user_id="alice",
                                          agent_name="alice_agent", origin="chat", started_at=when,
                                          duration_ms=1, status="SUCCESS"))
                session.add(ResponseFeedback(session_id=f"s-{days}", message_id=f"r-{days}",
                                             agent_name="alice_agent", rating="up", created_at=when))
            session.commit()

    def left(self) -> List[List[str]]:
        with self.Session() as session:
            return [sorted(value for (value,) in session.query(column)) for column in (
                TokenUsageLog.request_id, AgentResponse.invocation_id, ResponseFeedback.message_id)]

    def test_older_rows_go_and_ratings_stay(self) -> None:
        before = self.left()
        with kept_for(None):
            usage_retention.run_pass()
        self.assertEqual(self.left(), before)
        with kept_for("60"), patch.object(usage_retention, "BATCH", 1):
            usage_retention.run_pass()
        calls, answers, ratings = self.left()
        self.assertEqual(calls, ["r-30", "r-60", "r-alice", "r-bob"])
        self.assertEqual(answers, ["i-alice", "i-bob", "r-30", "r-60"])
        self.assertEqual(ratings, before[2])

    def test_what_a_monthly_budget_counts_stays(self) -> None:
        with kept_for("1"):
            usage_retention.run_pass()
        self.assertIn("r-30", self.left()[0])

    def test_the_figures_cover_the_days_that_are_kept(self) -> None:
        with kept_for("40"):
            usage_retention.run_pass()
            satisfaction = self.server._get_usage_stats(days=90)["satisfaction"]
        [alice] = [a for a in satisfaction["per_agent"] if a["agent"] == "alice_agent"]
        self.assertEqual(alice["up"], 2, "the ratings whose calls are deleted don't count")
        self.assertEqual(alice["cost_per_up_usd"], 0.5)

    def test_the_page_says_how_long(self) -> None:
        client = TestClient(self.app)
        as_caller(self.app, "admin", True)
        with kept_for("60"):
            self.assertIn("MATE keeps usage for 60 days", client.get("/dashboard/usage").text)
        with kept_for(None):
            self.assertNotIn("MATE keeps usage", client.get("/dashboard/usage").text)


if __name__ == "__main__":
    unittest.main()
