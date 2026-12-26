#!/usr/bin/env python3
"""
Who a run is for, on the usage log (#498, 10.1–10.2): shared/utils/end_users.py, the
auth server's entry points that tag a run (the proxy's /run_sse, the widget, the
OpenAI API) and both runtimes that copy the tag into token_usage_logs.end_user.
"""

import asyncio
import json
import os
import sys
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.test.test_client_contract import AGENT, MEMBER, WIDGET_KEY, _DesktopClient
from shared.test.test_openai_tool_calling import RECEIVED, SCRIPT, StubRuntimeCase
from shared.utils import database_client, end_users
from shared.utils.end_users import IP_KEY_PREFIX, METADATA_KEY, VALUE_KEY_SETTING, of_metadata, stamp, tag
from shared.utils.models import SystemSetting, TokenUsageLog

import httpx


def _forget_keys():
    """As a process that hasn't read the keys yet."""
    end_users._value_key = None
    end_users._ip_key = None


def _settings():
    session = database_client.get_database_client().get_session()
    try:
        return {row.setting_key: row.value for row in session.query(SystemSetting)
                if row.setting_key.startswith("end_user")}
    finally:
        session.close()


class _CleanKeys(unittest.TestCase):

    def setUp(self):
        super().setUp()
        session = database_client.get_database_client().get_session()
        session.query(SystemSetting).filter(SystemSetting.setting_key.like("end_user%")).delete(
            synchronize_session=False)
        session.commit()
        session.close()
        _forget_keys()
        self.addCleanup(_forget_keys)


class TestTag(_CleanKeys):

    def test_a_named_user(self):
        first = tag("42", "app-a", "owner", "10.0.0.1")
        self.assertRegex(first, r"^id:[0-9a-f]{32}$")
        self.assertEqual(tag("42", "app-a", "someone else", None), first)
        # Another caller's "42" is another person
        self.assertNotEqual(tag("42", "app-b", "owner", None), first)
        self.assertNotEqual(tag("43", "app-a", "owner", None), first)

    def test_what_the_entry_point_knows(self):
        known = tag(None, "app-a", "ana@corp.com", "10.0.0.1")
        self.assertRegex(known, r"^id:[0-9a-f]{32}$")
        # The same person through any entry point
        self.assertEqual(tag(None, "app-b", "ana@corp.com", None), known)
        self.assertEqual(tag("  ", "app-a", "ana@corp.com", None), known)

    def test_the_ip_last(self):
        by_ip = tag(None, "app-a", None, "10.0.0.1")
        self.assertRegex(by_ip, r"^ip:[0-9a-f]{32}$")
        self.assertEqual(tag("", "app-b", "anonymous", "10.0.0.1"), by_ip)
        self.assertNotEqual(tag(None, "app-a", None, "10.0.0.2"), by_ip)

    def test_nothing_to_count_by(self):
        self.assertIsNone(tag(None, "app-a", None, None))
        self.assertIsNone(tag("", "app-a", "anonymous", ""))

    def test_the_value_is_never_stored(self):
        tag("ana@corp.com", "app-a", None, None)
        tag(None, "app-a", None, "10.0.0.1")
        stored = json.dumps(_settings())
        self.assertNotIn("ana@corp.com", stored)
        self.assertNotIn("10.0.0.1", stored)

    def test_the_value_key_stays(self):
        first = tag("42", "app-a", None, None)
        _forget_keys()
        self.assertEqual(tag("42", "app-a", None, None), first)
        self.assertEqual(list(_settings()).count(VALUE_KEY_SETTING), 1)

    def test_the_ip_key_is_one_days(self):
        days = iter([datetime(2026, 12, 5, 23, 59, tzinfo=timezone.utc),
                     datetime(2026, 12, 5, 23, 59, 30, tzinfo=timezone.utc),
                     datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)])

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return next(days)

        with patch.object(end_users, "datetime", Clock):
            today = tag(None, "app-a", None, "10.0.0.1")
            self.assertEqual(tag(None, "app-a", None, "10.0.0.1"), today)
            tomorrow = tag(None, "app-a", None, "10.0.0.1")
        self.assertNotEqual(tomorrow, today)
        # Yesterday's key is gone, so yesterday's tags can't be made again
        self.assertEqual([k for k in _settings() if k.startswith(IP_KEY_PREFIX)],
                         [IP_KEY_PREFIX + "2026-12-06"])

    def test_a_key_another_process_made(self):
        first = tag("42", "app-a", None, None)
        _forget_keys()
        with patch.object(end_users.secrets, "token_hex", return_value="00" * 32):
            self.assertEqual(tag("42", "app-a", None, None), first)


class TestOnTheRunRequest(unittest.TestCase):

    TAG = "id:" + "a" * 32

    def test_of_metadata(self):
        self.assertEqual(of_metadata({METADATA_KEY: self.TAG}), self.TAG)
        for forged in ("ana@corp.com", "id:xyz", "ip:" + "a" * 31, "id:" + "A" * 32, 42, None):
            self.assertIsNone(of_metadata({METADATA_KEY: forged}), forged)
        self.assertIsNone(of_metadata(None))
        self.assertIsNone(of_metadata("id:" + "a" * 32))

    def test_stamp_replaces_the_callers(self):
        payload = {"custom_metadata": {METADATA_KEY: "forged", "other": 1}}
        stamp(payload, self.TAG)
        self.assertEqual(payload["custom_metadata"], {METADATA_KEY: self.TAG, "other": 1})

    def test_stamp_under_each_spelling(self):
        payload = {"custom_metadata": {}, "customMetadata": {METADATA_KEY: "forged"}}
        stamp(payload, self.TAG)
        self.assertEqual(payload["custom_metadata"], {METADATA_KEY: self.TAG})
        self.assertEqual(payload["customMetadata"], {METADATA_KEY: self.TAG})

    def test_stamp_without_a_tag(self):
        payload = {"customMetadata": {METADATA_KEY: "forged"}}
        stamp(payload, None)
        self.assertEqual(payload, {"customMetadata": {}})
        payload = {}
        stamp(payload, None)
        self.assertEqual(payload, {})


class TestProxyAndWidget(_DesktopClient):

    def setUp(self):
        super().setUp()
        _forget_keys()
        self.addCleanup(_forget_keys)

    def _agent_server(self, request):
        if request.method == "POST" and request.url.path.startswith(f"/apps/{AGENT}/users/widget_"):
            return httpx.Response(200, json={"id": "s-widget", "state": {}, "events": []})
        return super()._agent_server(request)

    def _tag(self):
        return self._runs()[-1]["custom_metadata"][METADATA_KEY]

    def test_the_person_running(self):
        self.assertEqual(self._run().status_code, 200)
        self.assertEqual(self._tag(), tag(None, MEMBER, MEMBER, None))

    def test_a_user_the_app_names(self):
        resp = self.client.post("/run_sse", headers={**self._headers(), "X-MATE-End-User": "customer-7"}, json={
            "app_name": AGENT, "user_id": MEMBER, "session_id": "s-desk",
            "new_message": {"role": "user", "parts": [{"text": "Hi"}]}})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(self._tag(), tag("customer-7", MEMBER, None, None))
        self.assertNotIn("customer-7", json.dumps(self._runs()[-1]))

    def test_the_callers_own_tag(self):
        forged = "id:" + "b" * 32
        for key in ("custom_metadata", "customMetadata"):
            self.agent_server_saw.clear()
            self._run(**{key: {METADATA_KEY: forged}})
            self.assertEqual(self._runs()[0][key][METADATA_KEY], tag(None, MEMBER, MEMBER, None), key)

    def _widget(self, **body):
        resp = self.client.post("/widget/api/chat", headers={
            "X-Widget-Key": WIDGET_KEY, "Origin": "https://client.example"}, json={"message": "Hi", **body})
        self.assertEqual(resp.status_code, 200, resp.text)
        return self._tag()

    def test_a_widget_visitor(self):
        visitor = self._widget(user_id="v-123")
        self.assertRegex(visitor, r"^id:")
        self.assertEqual(self._widget(user_id="v-123"), visitor)
        self.assertNotEqual(self._widget(user_id="v-456"), visitor)

    def test_a_widget_visitor_without_an_id(self):
        anonymous = self._widget()
        self.assertRegex(anonymous, r"^ip:")
        self.assertEqual(self._widget(user_id="anonymous"), anonymous)


class TestOpenAIApi(StubRuntimeCase):

    def setUp(self):
        super().setUp()
        _forget_keys()
        self.addCleanup(_forget_keys)
        SCRIPT["turns"] = [[{"author": "coder", "invocationId": "e-1",
                             "content": {"role": "model", "parts": [{"text": "hello"}]}}]]

    def _tag(self, **request):
        RECEIVED["run_sse"] = []
        payload = {"model": "coder", "messages": [{"role": "user", "content": "hi"}], **request.pop("body", {})}
        response = self.client.post("/v1/chat/completions", json=payload, **request)
        self.assertEqual(response.status_code, 200, response.text)
        return RECEIVED["run_sse"][0]["custom_metadata"][METADATA_KEY]

    def test_the_user_field(self):
        self.assertEqual(self._tag(body={"user": "customer-7"}), tag("customer-7", "tester", None, None))

    def test_the_header(self):
        self.assertEqual(self._tag(headers={"X-MATE-End-User": "customer-7"}),
                         tag("customer-7", "tester", None, None))

    def test_without_either_the_tokens_owner(self):
        self.assertEqual(self._tag(), tag(None, "tester", "tester", None))


class TestTheAdkRuntime(unittest.TestCase):
    """shared/callbacks/token_usage_callback.py takes the tag off the run's RunConfig."""

    def _logged(self, run_config):
        from google.adk.models.llm_response import LlmResponse
        from google.genai import types
        from shared.callbacks import token_usage_callback as tuc
        ctx = SimpleNamespace(state={}, agent_name="support", run_config=run_config)
        response = LlmResponse(usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=1, candidates_token_count=1, total_token_count=2))
        service = MagicMock()
        with patch.object(tuc, "get_token_usage_service", return_value=service), \
                patch.object(tuc, "_get_adk_session_info", return_value=("u1", "s1")):
            tuc.log_token_usage_callback(ctx, response)
        return service.insert_token_usage.call_args[0][0]["end_user"]

    def test_the_tag(self):
        value = "ip:" + "c" * 32
        self.assertEqual(self._logged(SimpleNamespace(custom_metadata={METADATA_KEY: value})), value)

    def test_none(self):
        self.assertIsNone(self._logged(SimpleNamespace(custom_metadata=None)))
        self.assertIsNone(self._logged(SimpleNamespace(custom_metadata={METADATA_KEY: "ana@corp.com"})))
        self.assertIsNone(self._logged(None))


class TestTheLangGraphRuntime(unittest.TestCase):

    def test_the_executor_passes_the_tag(self):
        from shared.test.test_langgraph_resumed_agent_rbac import _build
        from shared.utils.langgraph import executor
        built = asyncio.run(_build())
        builder = MagicMock()

        async def get(app_name, client_tools=None, options=None, person=None):
            return built
        builder.get = get
        value = "id:" + "d" * 32

        async def run():
            async for _ in executor.execute_run("root", "u1", "s-end-user", {"role": "user", "parts": [{"text": "hi"}]},
                                                "inv-1", custom_metadata={METADATA_KEY: value}):
                pass

        async def one_answer(stream, author, invocation_id):
            yield {"id": "e-1", "author": author, "invocationId": invocation_id,
                   "content": {"role": "model", "parts": [{"text": "hello"}]}}, True

        with patch.object(executor, "get_agent_builder", return_value=builder), \
                patch.object(executor, "get_session_store", return_value=MagicMock()), \
                patch.object(executor, "translate_stream", one_answer), \
                patch("shared.utils.langgraph.hooks.check_rbac", return_value=None), \
                patch("shared.utils.langgraph.hooks.check_input_guardrails", return_value=None), \
                patch.object(executor, "_log_token_usage") as logged:
            asyncio.run(run())
        self.assertTrue(logged.called)
        self.assertEqual({c.args[-1] for c in logged.call_args_list}, {value})

    def test_the_row(self):
        from shared.utils.langgraph.executor import _log_token_usage
        value = "ip:" + "e" * 32
        event = {"id": "e-1", "invocationId": "inv-end-user", "author": "support",
                 "usageMetadata": {"prompt_token_count": 3, "candidates_token_count": 2}}
        _log_token_usage(event, "support", "u1", "s1", {"support": "openai/x"}, end_user=value)
        session = database_client.get_database_client().get_session()
        try:
            row = session.query(TokenUsageLog).filter_by(request_id="inv-end-user").one()
            self.assertEqual(row.end_user, value)
        finally:
            session.close()


if __name__ == "__main__":
    unittest.main()
