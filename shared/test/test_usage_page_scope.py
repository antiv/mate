#!/usr/bin/env python3
"""
The usage page is open to non-admins as "My Usage", and must show them only their
own traffic. It rendered everyone's: totals, top agents, cost, ratings and, with
?view=logs, every user's token log rows with their user IDs.
"""

import csv
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.sessions import SessionMiddleware

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.utils.dashboard.dashboard_server import DashboardServer
from shared.utils.models import AgentResponse, Base, ResponseFeedback, TokenUsageLog
from shared.test.request_context_helpers import as_caller


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class _TwoUsers(unittest.TestCase):
    """alice used alice_agent, bob used bob_agent; each rated one reply."""

    def setUp(self):
        # One shared connection: TestClient serves the page from another thread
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

        session = self.Session()
        now = _utcnow()
        for user, prompt in (("alice", 10), ("bob", 1000)):
            session.add(TokenUsageLog(
                request_id=f"r-{user}", session_id=f"s-{user}", user_id=user,
                agent_name=f"{user}_agent", model_name="m", prompt_tokens=prompt,
                response_tokens=prompt, status="SUCCESS", cost_usd=prompt / 1000,
                timestamp=now - timedelta(hours=1)))
            session.add(AgentResponse(
                invocation_id=f"i-{user}", session_id=f"s-{user}", user_id=user,
                agent_name=f"{user}_agent", origin="chat",
                started_at=now - timedelta(hours=1), duration_ms=prompt, status="SUCCESS"))
            session.add(ResponseFeedback(
                session_id=f"s-{user}", message_id=f"m-{user}", agent_name=f"{user}_agent",
                rating="up" if user == "alice" else "down",
                created_at=now - timedelta(minutes=30)))
        session.commit()
        session.close()


class TestScopedHelpers(_TwoUsers):

    def test_stats_for_one_user_leave_the_other_out(self):
        stats = self.server._get_usage_stats(days=7, user_id="alice")
        self.assertEqual(stats["total_requests"], 1)
        self.assertEqual(stats["total_prompt_tokens"], 10)
        self.assertEqual([a["agent"] for a in stats["top_agents"]], ["alice_agent"])
        self.assertEqual([a["agent"] for a in stats["cost"]["by_agent"]], ["alice_agent"])
        self.assertAlmostEqual(stats["cost"]["total_usd"], 0.01)
        self.assertEqual((stats["satisfaction"]["up"], stats["satisfaction"]["down"]), (1, 0))
        self.assertEqual(stats["satisfaction"]["responses"], 1)
        self.assertEqual(stats["latency"]["samples"], 1)
        self.assertEqual(stats["conversations"]["count"], 1)

    def test_stats_without_a_user_cover_everyone(self):
        stats = self.server._get_usage_stats(days=7)
        self.assertEqual(stats["total_requests"], 2)
        self.assertEqual(stats["unique_users"], 2)

    def test_logs_for_one_user_leave_the_other_out(self):
        logs = self.server._get_token_usage_logs(24, limit=100, user_id="alice")
        self.assertEqual([log["user_id"] for log in logs["logs"]], ["alice"])
        self.assertEqual(len(self.server._get_token_usage_logs(24, limit=100)["logs"]), 2)

    def test_logs_carry_each_call_cost(self):
        # The Raw Data view's Cost column reads cost_usd from these rows (#386)
        session = self.Session()
        session.add(TokenUsageLog(
            request_id="r-unpriced", session_id="s-alice", user_id="alice",
            agent_name="alice_agent", model_name="unpriced", prompt_tokens=1,
            response_tokens=1, status="SUCCESS", cost_usd=None,
            timestamp=_utcnow() - timedelta(minutes=10)))
        session.commit()
        session.close()
        logs = self.server._get_token_usage_logs(24, limit=100, user_id="alice")["logs"]
        costs = {log["request_id"]: log["cost_usd"] for log in logs}
        self.assertAlmostEqual(costs["r-alice"], 0.01)
        self.assertIsNone(costs["r-unpriced"])


class TestUsagePage(_TwoUsers):

    def get(self, user: str, is_admin: bool, query: str = "") -> str:
        as_caller(self.app, user, is_admin)
        resp = TestClient(self.app).get(f"/dashboard/usage{query}")
        self.assertEqual(resp.status_code, 200)
        return resp.text

    def logs(self, user: str, is_admin: bool) -> str:
        """Raw Data's logs, which the page asks the API for."""
        as_caller(self.app, user, is_admin)
        resp = TestClient(self.app).get("/dashboard/api/usage/logs")
        self.assertEqual(resp.status_code, 200)
        return resp.text

    def test_non_admin_sees_only_their_own_usage(self):
        for name, page in (("analytics", self.get("alice", is_admin=False)), ("logs", self.logs("alice", False))):
            self.assertIn("alice_agent", page, name)
            self.assertNotIn("bob_agent", page, name)
            self.assertNotIn("s-bob", page, name)
        self.assertNotIn("bob_agent", self.get("alice", is_admin=False, query="?view=logs"))

    def test_admin_still_sees_everyone(self):
        page = self.logs("admin", True)
        self.assertIn("alice_agent", page)
        self.assertIn("bob_agent", page)

    def test_cost_per_helpful_answer_is_shown_per_agent(self):
        # Ratings joined to their answers' cost (#275): alice's 👍 answer cost $0.01,
        # bob's only rated answer was 👎
        session = self.Session()
        for row in session.query(ResponseFeedback).all():
            row.message_id = row.session_id.replace("s-", "r-")
        session.commit()
        session.close()
        page = self.get("admin", is_admin=True)
        self.assertIn("Cost per helpful answer", page)
        self.assertIn("$0.0100", page)
        self.assertIn("no helpful answers", page)


class TestUsageExport(_TwoUsers):
    """GET /dashboard/api/usage/logs/export: the table's rows as CSV (#645)."""

    COLUMNS = ["timestamp", "request_id", "user_id", "origin", "agent_name", "model_name", "model_group",
               "prompt_tokens", "response_tokens", "cost_usd", "status"]

    def add(self, request_id: str, **fields) -> None:
        session = self.Session()
        session.add(TokenUsageLog(**{
            "request_id": request_id, "session_id": "s", "user_id": "alice", "agent_name": "alice_agent",
            "model_name": "m", "prompt_tokens": 1, "response_tokens": 1, "status": "SUCCESS",
            "timestamp": _utcnow() - timedelta(minutes=10), **fields}))
        session.commit()
        session.close()

    def export(self, user: str = "admin", is_admin: bool = True, query: str = "") -> List[Dict[str, str]]:
        as_caller(self.app, user, is_admin)
        resp = TestClient(self.app).get(f"/dashboard/api/usage/logs/export{query}")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.headers["content-type"].startswith("text/csv"))
        self.assertIn("usage_logs.csv", resp.headers["content-disposition"])
        self.assertTrue(resp.content.startswith(b"\xef\xbb\xbf"))  # Excel then reads it as UTF-8
        reader = csv.DictReader(io.StringIO(resp.content.decode("utf-8-sig"), newline=""))
        rows = list(reader)
        self.assertEqual(reader.fieldnames, self.COLUMNS)
        return rows

    def test_a_member_gets_only_their_own_rows(self):
        self.assertEqual([row["request_id"] for row in self.export("alice", is_admin=False)], ["r-alice"])

    def test_the_rows_are_the_table_s_newest_first(self):
        self.add("r-new", origin="widget", model_group="fast", prompt_tokens=7, response_tokens=3, cost_usd=0.5)
        for user, is_admin in (("alice", False), ("admin", True)):
            with self.subTest(user=user):
                rows = self.export(user, is_admin)
                table = TestClient(self.app).get("/dashboard/api/usage/logs").json()["logs"]
                self.assertEqual([row["request_id"] for row in rows], [log["request_id"] for log in table])
        self.assertEqual(len(rows), 3)
        self.assertEqual({k: v for k, v in rows[0].items() if k != "timestamp"}, {
            "request_id": "r-new", "user_id": "alice", "origin": "widget", "agent_name": "alice_agent",
            "model_name": "m", "model_group": "fast", "prompt_tokens": "7", "response_tokens": "3",
            "cost_usd": "0.5", "status": "SUCCESS"})

    def test_a_call_without_a_price_has_an_empty_cost(self):
        self.add("r-unpriced", cost_usd=None)
        self.add("r-free", cost_usd=0.0)
        costs = {row["request_id"]: row["cost_usd"] for row in self.export()}
        self.assertEqual(costs["r-unpriced"], "")
        self.assertEqual(float(costs["r-free"]), 0)

    def test_a_text_a_spreadsheet_would_run_is_quoted(self):
        for i, text in enumerate(('=HYPERLINK("http://x","y")', "+1", "-1", "@SUM(1)", "\t=1", "\r=1")):
            self.add(f"=r{i}", user_id=text, agent_name=text, model_name=text, origin=text,
                     model_group=text, status=text)
            with self.subTest(text=text):
                row, = [row for row in self.export() if row["request_id"] == f"'=r{i}"]
                for column in ("user_id", "agent_name", "model_name", "origin", "model_group", "status"):
                    self.assertEqual(row[column], f"'{text}", column)

    def test_other_text_is_kept_as_it_is(self):
        self.add("r-text", user_id="Živa Đorđević, \"株式会社\"", agent_name="a=b", model_name="two\nlines")
        row, = [row for row in self.export() if row["request_id"] == "r-text"]
        self.assertEqual((row["user_id"], row["agent_name"], row["model_name"]),
                         ("Živa Đorđević, \"株式会社\"", "a=b", "two\nlines"))

    def test_only_the_chosen_period_is_exported(self):
        self.add("r-old", timestamp=_utcnow() - timedelta(days=5))
        self.assertNotIn("r-old", [row["request_id"] for row in self.export()])
        self.assertIn("r-old", [row["request_id"] for row in self.export(query="?hours=168")])
        as_caller(self.app, "admin", True)
        self.assertEqual(TestClient(self.app).get("/dashboard/api/usage/logs/export?hours=0").status_code, 422)

    def test_a_period_without_calls_has_only_the_header(self):
        self.assertEqual(self.export("carol", is_admin=False), [])

    def test_the_newest_rows_are_kept_at_the_limit(self):
        self.add("r-new")
        with patch.object(DashboardServer, "USAGE_EXPORT_MAX_ROWS", 1):
            self.assertEqual([row["request_id"] for row in self.export()], ["r-new"])

    def test_a_failure_is_not_a_file(self):
        as_caller(self.app, "admin", True)
        with patch.object(self.server, "_get_token_usage_logs", return_value={"error": "no such table: x"}):
            resp = TestClient(self.app).get("/dashboard/api/usage/logs/export")
        self.assertEqual(resp.status_code, 500)
        self.assertNotIn("no such table", resp.text)

    def test_raw_data_has_the_button_with_its_limit(self):
        as_caller(self.app, "alice", False)
        page = TestClient(self.app).get("/dashboard/usage?view=logs").text
        self.assertIn('id="exportCsvLink"', page)
        self.assertIn(f'data-max-rows="{DashboardServer.USAGE_EXPORT_MAX_ROWS}"', page)
        self.assertIn("at most 10,000", page)
        self.assertNotIn("exportCsvLink", TestClient(self.app).get("/dashboard/usage").text)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestExportButton(unittest.TestCase):
    """The link of static/js/usage-page.js follows the period, and a note says when the
    period has more calls than the export holds."""

    def test_the_link_follows_the_period_and_the_limit_is_shown(self):
        js = Path(__file__).resolve().parents[2] / "static" / "js"
        script = f"""
const fs = require('fs'), vm = require('vm');
const Real = require({json.dumps(str(js / "data-table.js"))});
const els = {{}};
const el = (id) => (els[id] = els[id] || {{ value: '', textContent: '', dataset: {{}}, querySelector: () => null }});
el('usageData').textContent = '{{"view": "logs"}}';
el('timeRangeSelect').value = '1d';
el('logPageSize').value = '100';
el('exportCsvLink').dataset.maxRows = '10000';
let options = null, total = 10000;
globalThis.window = globalThis;
globalThis.MateTable = function (e, o) {{ options = o; this.reload = () => {{}}; }};
MateTable.esc = Real.esc;
globalThis.mateActions = {{ allow() {{}} }};
globalThis.mateScope = {{ url: (p) => `${{p}}&all_workspaces=true` }};
globalThis.localStorage = {{ getItem: () => null, setItem() {{}} }};
globalThis.fetch = async () => ({{ ok: true, json: async () => ({{ logs: [], total_records: total }}) }});
globalThis.document = {{ getElementById: el, addEventListener: (e, f) => f() }};
vm.runInThisContext(fs.readFileSync({json.dumps(str(js / "usage-page.js"))}, 'utf8'));
(async () => {{
    const seen = [];
    for (const [period, count] of [['1d', 10000], ['3h', 10001], ['30d', 5]]) {{
        el('timeRangeSelect').value = period;
        total = count;
        UsagePage.updateTimeRange();
        await options.fetch({{ page: 1, limit: 100 }});
        seen.push([el('exportCsvLink').href, el('exportLimit').textContent]);
    }}
    process.stdout.write(JSON.stringify(seen));
}})();
"""
        seen = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True,
                                         timeout=30).stdout)
        url = "/dashboard/api/usage/logs/export?hours={}&all_workspaces=true"
        self.assertEqual(seen, [
            [url.format(24), ""],
            [url.format(3), "The export has the newest 10,000 of 10,001 logs"],
            [url.format(720), ""]])


if __name__ == "__main__":
    unittest.main()
