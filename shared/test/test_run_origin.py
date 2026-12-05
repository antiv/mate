#!/usr/bin/env python3
"""
Where a run came from (#498, part 11): the origin the auth server puts on a run (the
proxy, the widget, the OpenAI API, a connected app), both runtimes that record it on
agent_responses and token_usage_logs, and the Usage page's By Origin table.
"""

import asyncio
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.sessions import SessionMiddleware

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.test.request_context_helpers import as_caller
from shared.test.test_client_contract import AGENT, CLIENT_ID, WIDGET_KEY, _DesktopClient
from shared.test.test_openai_tool_calling import RECEIVED, SCRIPT, StubRuntimeCase
from shared.utils import database_client, response_metrics, run_surface
from shared.utils.dashboard.dashboard_server import DashboardServer
from shared.utils.models import AgentResponse, Base, TokenUsageLog
from shared.utils.response_metrics import METADATA_KEY, of_metadata, run_origin, stamp

import httpx

APP = f"app:{CLIENT_ID}"


class TestOnTheRun(unittest.TestCase):

    def test_of_metadata(self):
        for value in ("chat", "api", "widget", APP):
            self.assertEqual(of_metadata({METADATA_KEY: value}), value)
        # Only what the auth server stamps: the runtime's own rules decide the rest
        for value in ("trigger", "eval", "app:", "app:Mate", "app:x\n", "chat ", 7):
            self.assertIsNone(of_metadata({METADATA_KEY: value}), value)
        self.assertIsNone(of_metadata(None))

    def test_stamp_replaces_the_callers(self):
        for key in ("custom_metadata", "customMetadata"):
            payload = {key: {METADATA_KEY: "widget", "other": 1}}
            stamp(payload, "chat")
            self.assertEqual(payload[key], {METADATA_KEY: "chat", "other": 1}, key)

    def test_what_decides(self):
        self.assertEqual(run_origin({METADATA_KEY: APP}, "trigger_runner", "s"), APP)
        token = run_surface.set_surface("a2a")
        try:
            self.assertEqual(run_origin(None, "u1", "s"), "a2a")
        finally:
            run_surface.reset(token)
        self.assertEqual(run_origin(None, "trigger_runner", "s"), "trigger")
        self.assertEqual(run_origin({}, "u1", "slack_C1"), "slack")
        self.assertEqual(run_origin(None, "online_eval", None), "eval")
        self.assertEqual(run_origin(None, "u1", "s"), "chat")


class TestProxyAndWidget(_DesktopClient):

    def _agent_server(self, request):
        if request.method == "POST" and request.url.path.startswith(f"/apps/{AGENT}/users/widget_"):
            return httpx.Response(200, json={"id": "s-widget", "state": {}, "events": []})
        return super()._agent_server(request)

    def _origin(self):
        return self._runs()[-1]["custom_metadata"][METADATA_KEY]

    def test_a_connected_app(self):
        self.assertEqual(self._run().status_code, 200)
        self.assertEqual(self._origin(), APP)

    def test_the_callers_own_origin(self):
        for key in ("custom_metadata", "customMetadata"):
            self.agent_server_saw.clear()
            self._run(**{key: {METADATA_KEY: "widget"}})
            self.assertEqual(self._runs()[0][key][METADATA_KEY], APP, key)

    def test_without_an_app(self):
        from server.run_origin import stamp_run_origin
        request = SimpleNamespace(headers={"Authorization": "Basic eDp5"}, state=SimpleNamespace())
        body = json.dumps({"app_name": AGENT, "custom_metadata": {METADATA_KEY: APP}}).encode()
        self.assertEqual(json.loads(stamp_run_origin(body, request))["custom_metadata"][METADATA_KEY], "chat")
        self.assertEqual(stamp_run_origin(b"not json", request), b"not json")

    def test_the_widget(self):
        resp = self.client.post("/widget/api/chat", headers={
            "X-Widget-Key": WIDGET_KEY, "Origin": "https://client.example"}, json={"message": "Hi"})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(self._origin(), "widget")


class TestOpenAIApi(StubRuntimeCase):

    def test_the_api(self):
        SCRIPT["turns"] = [[{"author": "coder", "invocationId": "e-1",
                             "content": {"role": "model", "parts": [{"text": "hello"}]}}]]
        RECEIVED["run_sse"] = []
        response = self.client.post("/v1/chat/completions", json={
            "model": "coder", "messages": [{"role": "user", "content": "hi"}],
            "custom_metadata": {METADATA_KEY: "widget"}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(RECEIVED["run_sse"][0]["custom_metadata"][METADATA_KEY], "api")


def _rows(model, **filters):
    session = database_client.get_database_client().get_session()
    try:
        return session.query(model).filter_by(**filters).all()
    finally:
        session.close()


class TestTheAdkRuntime(unittest.TestCase):
    """A real ADK run: MetricsPlugin decides the origin at the run's start, and the
    token callback's row, written later in the run, carries it."""

    def _run(self, user_id, custom_metadata):
        from google.adk.agents import Agent
        from google.adk.agents.run_config import RunConfig
        from google.adk.models.lite_llm import LiteLlm
        from google.adk.runners import InMemoryRunner
        from google.genai import types
        from shared.callbacks.metrics_plugin import MetricsPlugin
        from shared.callbacks.token_usage_callback import log_token_usage_callback

        agent = Agent(name="origin_agent", model=LiteLlm("openai/gpt-4o-mini", mock_response="hello"),
                      after_model_callback=log_token_usage_callback)

        async def go():
            runner = InMemoryRunner(agent=agent, app_name="origin_agent", plugins=[MetricsPlugin()])
            session = await runner.session_service.create_session(app_name="origin_agent", user_id=user_id)
            async for _ in runner.run_async(
                    user_id=user_id, session_id=session.id,
                    new_message=types.Content(role="user", parts=[types.Part(text="hi")]),
                    run_config=RunConfig(custom_metadata=custom_metadata)):
                pass
            return session.id
        return asyncio.run(go())

    def test_a_connected_app(self):
        session_id = self._run("ana", {METADATA_KEY: APP})
        self.assertEqual([r.origin for r in _rows(AgentResponse, session_id=session_id)], [APP])
        usage = _rows(TokenUsageLog, session_id=session_id)
        self.assertTrue(usage)
        self.assertEqual({r.origin for r in usage}, {APP})

    def test_a_run_without_one(self):
        session_id = self._run("trigger_runner", None)
        self.assertEqual([r.origin for r in _rows(AgentResponse, session_id=session_id)], ["trigger"])
        self.assertEqual({r.origin for r in _rows(TokenUsageLog, session_id=session_id)}, {"trigger"})


class TestTheLangGraphRuntime(unittest.TestCase):

    def _run(self, session_id, custom_metadata):
        from shared.utils.langgraph import runner

        async def execute_run(**kwargs):
            # A model call of the run: its usage row is written in the run's context
            from shared.utils.langgraph.executor import _log_token_usage
            _log_token_usage({"id": "e-1", "invocationId": kwargs["invocation_id"], "author": "lg",
                              "usageMetadata": {"prompt_token_count": 1, "candidates_token_count": 1}},
                             "lg", kwargs["user_id"], kwargs["session_id"], {"lg": "openai/x"})
            yield {"id": "e-1", "author": "lg"}

        async def go():
            async for _ in runner.run_sse_stream("lg", "ana", session_id, {"role": "user", "parts": []},
                                                 custom_metadata=custom_metadata):
                pass
        with patch("shared.utils.langgraph.executor.execute_run", execute_run):
            asyncio.run(go())

    def test_the_widget(self):
        self._run("s-lg-widget", {METADATA_KEY: "widget"})
        self.assertEqual([r.origin for r in _rows(AgentResponse, session_id="s-lg-widget")], ["widget"])
        self.assertEqual([r.origin for r in _rows(TokenUsageLog, session_id="s-lg-widget")], ["widget"])

    def test_a_run_without_one(self):
        self._run("slack_C9", None)
        self.assertEqual([r.origin for r in _rows(TokenUsageLog, session_id="slack_C9")], ["slack"])


class TestOutsideARun(unittest.TestCase):

    def test_a_row_is_classified_by_its_ids(self):
        from shared.utils.token_usage_service import get_token_usage_service
        get_token_usage_service().log_token_usage(request_id="r-judge", user_id="online_eval",
                                                  agent_name="support", prompt_tokens=1, response_tokens=1)
        self.assertEqual([r.origin for r in _rows(TokenUsageLog, request_id="r-judge")], ["eval"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TestOnTheUsagePage(unittest.TestCase):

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

    def _usage(self, origin, tokens=1, user_id="ana", status="SUCCESS", workspace_id=1, cost=0.01):
        self.rows += 1
        session = self.Session()
        session.add(TokenUsageLog(
            request_id=f"r-{self.rows}", session_id="s", user_id=user_id, agent_name="support",
            model_name="m", prompt_tokens=tokens, response_tokens=0, status=status, origin=origin,
            cost_usd=cost, timestamp=_utcnow() - timedelta(hours=1), workspace_id=workspace_id))
        session.commit()
        session.close()

    def _response(self, origin, duration_ms):
        self.rows += 1
        session = self.Session()
        session.add(AgentResponse(invocation_id=f"i-{self.rows}", session_id="s", user_id="ana",
                                  agent_name="support", origin=origin, duration_ms=duration_ms,
                                  status="SUCCESS", started_at=_utcnow() - timedelta(hours=1),
                                  workspace_id=1))
        session.commit()
        session.close()

    def _traffic(self):
        self._usage(APP, tokens=50)
        self._usage(APP, tokens=30)
        self._usage("widget", tokens=40)
        self._usage("chat", tokens=10, user_id="bo")
        self._usage(None, tokens=5, cost=None)
        # Not counted: a failure, another workspace's
        self._usage(APP, tokens=99, status="ERROR")
        self._usage("widget", tokens=99, workspace_id=2)

    def test_by_origin(self):
        self._traffic()
        as_caller(self.app, "admin", True)
        resp = TestClient(self.app).get("/dashboard/api/stats")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["by_origin"], [
            {"origin": APP, "calls": 2, "tokens": 80, "cost_usd": 0.02},
            {"origin": "widget", "calls": 1, "tokens": 40, "cost_usd": 0.01},
            {"origin": "chat", "calls": 1, "tokens": 10, "cost_usd": 0.01},
            {"origin": None, "calls": 1, "tokens": 5, "cost_usd": None},
        ])

    def test_a_members_own(self):
        self._traffic()
        by_origin = self.server._get_usage_stats(days=7, user_id="bo", workspace_id=1)["by_origin"]
        self.assertEqual([r["origin"] for r in by_origin], ["chat"])

    def test_the_page(self):
        self._traffic()
        as_caller(self.app, "admin", True)
        page = TestClient(self.app).get("/dashboard/usage").text
        self.assertIn('id="usageByOrigin"', page)
        self.assertIn(f"App: {CLIENT_ID}", page)
        self.assertIn("Not recorded", page)
        self.assertIn('<option value="app"', page)

    def test_latency_of_apps_and_the_widget(self):
        self._response(APP, 100)
        self._response("widget", 300)
        self._response("trigger", 9000)
        stats = self.server._get_usage_stats(7, self.server.resolve_origins("interactive"))
        self.assertEqual(stats["latency"]["samples"], 2)
        stats = self.server._get_usage_stats(7, self.server.resolve_origins("app"))
        self.assertEqual((stats["latency"]["samples"], stats["latency"]["p50_ms"]), (1, 100))


if __name__ == "__main__":
    unittest.main()
