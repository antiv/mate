#!/usr/bin/env python3
"""
`store: false` on /v1 (#649, part 3; shared/utils/unstored_conversations.py): the
conversation has a session of its own, which is deleted once it is answered, whatever
happens to the request or the server, and nothing else reads it meanwhile.
"""

import asyncio
import time
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import server.openai_routes as openai_routes
from shared.test.test_openai_tool_calling import (READ_TOOL, RECEIVED, SCRIPT, StubRuntimeCase,
                                                  _session_holding_calls)
from shared.utils import handoff_prepare, memory_extraction, online_evals
from shared.utils import unstored_conversations as unstored
from shared.utils.guardrail_log_service import GuardrailLogService
from shared.utils.handoff import Settings
from shared.utils.models import (AgentResponse, ApprovalRequest, Base, ConversationDeletion, GuardrailLog, Handoff)
from shared.utils.response_metrics import resolve_origin

ANSWER = [{"author": "coder", "invocationId": "e-1", "content": {"role": "model", "parts": [{"text": "done"}]}}]
CALL = [{"author": "coder", "invocationId": "e-1", "longRunningToolIds": ["adk-1"], "content": {
    "role": "model", "parts": [{"functionCall": {"id": "adk-1", "name": "read", "args": {}}}]}}]
ASK = [{"role": "user", "content": "read a.py"}]
WITH_RESULT = ASK + [
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "adk-1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
    {"role": "tool", "tool_call_id": "adk-1", "content": "print(1)"}]


class _Database:
    """The tables, for the module and what it calls."""

    def start_database(self) -> None:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with engine.begin() as db:
            db.execute(text("CREATE TABLE trace_spans (trace_id TEXT, span_id TEXT, attributes TEXT, session_id TEXT)"))
        self.Session = sessionmaker(bind=engine)
        self.db = Mock()
        self.db.get_session.side_effect = lambda: self.Session()
        self.deleted: List[Any] = []
        for name, new in (("shared.utils.database_client.get_database_client", Mock(return_value=self.db)),
                          ("shared.utils.approval_service.get_database_client", Mock(return_value=self.db)),
                          ("shared.utils.audit_service.get_database_client", Mock(return_value=self.db)),
                          ("shared.utils.conversation_delete.ask_agent_server",
                           lambda *key: bool(self.deleted.append(key)) or True)):
            patcher = patch(name, new)
            patcher.start()
            self.addCleanup(patcher.stop)

    def add(self, *rows: Any) -> None:
        with self.Session() as session:
            session.add_all(rows)
            session.commit()

    def rows(self) -> List[ConversationDeletion]:
        with self.Session() as session:
            return session.query(ConversationDeletion).order_by(ConversationDeletion.id).all()

    def due_in(self, row: ConversationDeletion) -> timedelta:
        return row.due_at - unstored._now()


class TestTheRequest(_Database, StubRuntimeCase):

    def setUp(self) -> None:
        super().setUp()
        self.start_database()
        # One event loop for all requests, as the server has: a deletion outlives its request
        self.client = self.enterContext(TestClient(self.client.app))

    def post(self, messages: List[Any], wait: bool = True, headers: Optional[dict] = None, **body: Any) -> httpx.Response:
        response = self.client.post("/v1/chat/completions", headers=headers, json={
            "model": "coder", "messages": messages, "store": False, **body})
        deadline = time.time() + 5
        while wait and openai_routes._deletions and time.time() < deadline:
            time.sleep(0.01)
        return response

    def sessions(self) -> List[str]:
        return [run["session_id"] for run in RECEIVED["run_sse"]]

    def test_each_request_has_its_own_session_and_it_is_deleted(self) -> None:
        SCRIPT["turns"] = [ANSWER]
        for stream in (False, True):
            response = self.post(ASK, stream=stream, headers={"X-MATE-Conversation-Id": "thread-7"})
            self.assertEqual(response.status_code, 200)
            self.assertIn("done", response.text)
        first, second = self.sessions()
        self.assertNotEqual(first, second)
        self.assertTrue(unstored.is_unstored(first) and unstored.is_unstored(second))
        self.assertEqual(resolve_origin("tester", first), "api")
        self.assertEqual(self.deleted, [("coder", "tester", first), ("coder", "tester", second)])
        # The pass comes back for what was written after the run
        self.assertTrue(all(self.due_in(row) <= unstored.AGAIN for row in self.rows()))

    def test_the_history_is_replayed(self) -> None:
        SCRIPT["turns"] = [ANSWER]
        self.post([{"role": "user", "content": "my name is Ana"}, {"role": "assistant", "content": "Hi Ana"},
                   {"role": "user", "content": "who am I?"}])
        sent = RECEIVED["run_sse"][0]["new_message"]["parts"][0]["text"]
        self.assertIn("my name is Ana", sent)
        self.assertIn("who am I?", sent)

    def test_stored_as_before_without_it(self) -> None:
        SCRIPT["turns"] = [ANSWER]
        for store in (None, True):
            self.post(ASK, store=store)
        self.assertEqual(len(set(self.sessions())), 1)
        self.assertFalse(unstored.is_unstored(self.sessions()[0]))
        self.assertEqual((self.deleted, self.rows()), ([], []))

    def test_it_waits_for_the_client_s_tool(self) -> None:
        SCRIPT["turns"] = [CALL, ANSWER]
        self.assertEqual(self.post(ASK, tools=[READ_TOOL]).json()["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(self.deleted, [])
        self.assertGreater(self.due_in(self.rows()[0]), timedelta(hours=23))

        SCRIPT["session"] = _session_holding_calls("adk-1")
        self.post(WITH_RESULT, tools=[READ_TOOL])
        first, second = self.sessions()
        self.assertEqual(first, second)
        self.assertIn("function_response", RECEIVED["run_sse"][1]["new_message"]["parts"][0])
        self.assertEqual(self.deleted, [("coder", "tester", first)])

    def test_a_result_for_a_call_that_is_gone_goes_as_text(self) -> None:
        SCRIPT["turns"] = [CALL, ANSWER]
        self.post(ASK, tools=[READ_TOOL])
        # Another conversation that opened with the same words made another call
        SCRIPT["session"] = _session_holding_calls("adk-2")
        self.post(WITH_RESULT, tools=[READ_TOOL])
        first, second = self.sessions()
        self.assertNotEqual(first, second)
        self.assertEqual(self.deleted, [("coder", "tester", second)])

    def test_a_run_that_fails_is_deleted_too(self) -> None:
        SCRIPT["turns"] = [[{"error": "the model is down"}]]
        self.assertEqual(self.post(ASK).status_code, 502)
        self.post(ASK, stream=True)
        self.assertEqual(len(self.deleted), 2)

    def test_a_client_that_goes_away_leaves_it_to_the_pass(self) -> None:
        async def chunks() -> Any:
            yield {"choices": [{"delta": {"content": "a"}, "finish_reason": None}]}
            yield {"choices": [{"delta": {"content": "b"}, "finish_reason": None}]}

        async def leave() -> None:
            wrapped = openai_routes._then_delete(chunks(), "coder", "tester", "openai_once_x")
            await wrapped.__anext__()
            await wrapped.aclose()
            await asyncio.gather(*openai_routes._deletions)

        unstored.begin("coder", "tester", "openai_once_x", "k")
        asyncio.run(leave())
        self.assertEqual(self.deleted, [])
        self.assertLessEqual(self.due_in(self.rows()[0]), unstored.AGAIN)

    def test_no_run_when_it_can_t_be_written_down(self) -> None:
        self.db.get_session.side_effect = RuntimeError("down")
        self.assertEqual(self.post(ASK).status_code, 503)
        self.assertEqual((RECEIVED["run_sse"], RECEIVED["sessions"]), ([], []))


class TestAfterTheRequest(_Database, unittest.TestCase):

    SID = "openai_once_u1_1"
    KEY = ("bot", "u1", SID)

    def setUp(self) -> None:
        self.start_database()
        unstored.begin(*self.KEY, "k")
        self.passed: List[Any] = []

    def later(self, wait: timedelta, delete: Any = None) -> int:
        return unstored.run_pass(delete or (lambda *key: bool(self.passed.append(key)) or True),
                                 unstored._now() + wait)

    def test_a_server_that_stopped_is_caught_up_with(self) -> None:
        self.assertEqual(self.later(timedelta(minutes=30)), 0)
        self.assertEqual(self.later(timedelta(minutes=61)), 1)
        self.assertEqual(self.passed, [("adk", *self.KEY), ("langgraph", *self.KEY)])
        self.assertEqual(self.rows(), [])

    def test_what_came_after_the_deletion_goes_with_the_pass(self) -> None:
        unstored.end(*self.KEY, unstored.ANSWERED)
        self.assertEqual(self.deleted, [self.KEY])
        with self.Session() as session:
            session.execute(text("INSERT INTO trace_spans VALUES ('t', 's', 'text', :sid)"), {"sid": self.SID})
            session.commit()
        self.assertEqual(self.later(timedelta(minutes=2)), 1)
        with self.Session() as session:
            self.assertEqual(session.execute(text("SELECT COUNT(*) FROM trace_spans")).scalar(), 0)

    def test_one_that_waits_for_a_person_is_kept_until_then(self) -> None:
        self.add(Handoff(status="taken", workspace_id=1, agent_name="bot", app_name="bot", user_id="u1",
                         session_id=self.SID, reason="tool"),
                 ApprovalRequest(status="pending", approver="inbox", agent_name="bot", app_name="bot", user_id="u1",
                                 session_id=self.SID, confirmation_call_id="c", tool_name="pay", tool_args="secret"))
        unstored.end(*self.KEY, unstored.ANSWERED)
        self.assertEqual((self.deleted, self.later(timedelta(minutes=2))), ([], 0))
        with self.Session() as session:
            session.query(Handoff).update({"status": "closed"})
            session.commit()
        self.assertEqual(self.later(timedelta(minutes=4)), 0)
        with self.Session() as session:
            session.query(ApprovalRequest).update({"status": "approved"})
            session.commit()
        self.assertEqual(self.later(timedelta(minutes=6)), 1)
        with self.Session() as session:
            self.assertIsNone(session.query(ApprovalRequest.tool_args).scalar())

    def test_a_deletion_that_fails_is_tried_again_ever_later(self) -> None:
        with patch("shared.utils.conversation_delete.ask_agent_server", side_effect=httpx.ConnectError("down")), \
                self.assertLogs(unstored.logger, "WARNING"):
            unstored.end(*self.KEY, unstored.ANSWERED)
        self.assertEqual(self.rows()[0].attempts, 1)
        now, waits = unstored._now(), []
        with self.assertLogs(unstored.logger, "WARNING") as logs:
            for _ in range(7):
                at = self.rows()[0].due_at
                self.assertEqual(unstored.run_pass(Mock(side_effect=RuntimeError("u1")), at), 0)
                waits.append((self.rows()[0].due_at - at).total_seconds() / 60)
        self.assertEqual(waits, [4, 8, 16, 32, 60, 60, 60])
        self.assertNotIn("u1", "".join(logs.output))
        self.assertGreater(self.rows()[0].due_at, now)


class TestNobodyReadsIt(_Database, unittest.TestCase):

    def setUp(self) -> None:
        self.start_database()

    def test_memory_and_online_evals(self) -> None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.add(*(AgentResponse(invocation_id=sid, session_id=sid, agent_name="bot", user_id="u1", origin="api",
                                 started_at=now - timedelta(hours=2)) for sid in ("openai_once_u1_1", "openai_sess_u1_1")))
        with self.Session() as session:
            for found in (memory_extraction.due(session, "bot", now),
                          online_evals.due(session, "bot", online_evals.Settings(("Kind",), 1.0, 10), now)):
                self.assertEqual([c["session_id"] for c in found], ["openai_sess_u1_1"])

    def test_the_inbox_s_summary(self) -> None:
        with patch.object(handoff_prepare, "notify", return_value=(True, "")) as notify, \
                patch.object(handoff_prepare, "summarize", return_value=(None, "test")) as summarize, \
                patch.object(handoff_prepare.handoff, "parse_settings", return_value=Settings()):
            for sid, times in (("openai_once_u1_1", 0), ("openai_sess_u1_1", 1)):
                handoff_prepare.prepare({"id": 1, "session_id": sid}, None, Mock())
                self.assertEqual(summarize.call_count, times)
        self.assertEqual(notify.call_count, 2)

    def test_the_guardrail_log(self) -> None:
        service = GuardrailLogService.__new__(GuardrailLogService)
        service.db_client = self.db
        unstored.begin("bot", "u1", "openai_once_u1_1", "k")
        # The last one has the prefix, but /v1 didn't make it
        for sid in ("openai_once_u1_1", "openai_sess_u1_1", "openai_once_mine"):
            service.log_trigger("r", "pii", "input", "block", agent_name="bot", session_id=sid,
                                matched_content="4711", details="card 4711")
        with self.Session() as session:
            self.assertEqual(session.query(GuardrailLog.guardrail_type, GuardrailLog.matched_content,
                                           GuardrailLog.details).order_by(GuardrailLog.id).all(),
                             [("pii", None, None)] + [("pii", "4711", "card 4711")] * 2)


if __name__ == "__main__":
    unittest.main()
