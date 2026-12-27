#!/usr/bin/env python3
"""
Deleting a conversation whole (#649, part 3; shared/utils/conversation_delete.py): the
artifacts under it, its traces, and the texts kept beside it. What was used, decided,
rated and scored stays, and so does every other conversation.
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient
from google.adk.artifacts.in_memory_artifact_service import InMemoryArtifactService
from google.genai import types
from sqlalchemy import Text, create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from shared.test.test_artifact_rename import _FakeS3, _FakeSupabaseStorage
from shared.utils import conversation_delete, handoff
from shared.utils.artifacts import LocalFolderArtifactService, S3ArtifactService, SupabaseArtifactService
from shared.utils.artifacts.delete import delete_session_artifacts
from shared.utils.langgraph.session_store import SessionStore
from shared.utils.models import (ApprovalRequest, AuditLog, Base, GuardrailLog, Handoff, LangGraphSession,
                                 OnlineEvalScore, ResponseFeedback, TokenUsageLog)

SECRET = "my account is 4711"
PART = types.Part.from_bytes(data=SECRET.encode(), mime_type="text/plain")


class TestArtifacts(unittest.TestCase):

    def _check(self, service: Any) -> None:
        async def save(session_id: str, filename: str, user_id: str = "u1") -> None:
            await service.save_artifact(app_name="bot", user_id=user_id, session_id=session_id,
                                        filename=filename, artifact=PART)

        async def load(session_id: str, filename: str, user_id: str = "u1") -> Any:
            return await service.load_artifact(app_name="bot", user_id=user_id, session_id=session_id,
                                               filename=filename)

        for args in (("s1", "a.txt"), ("s1", "a.txt"), ("s1", "user:cv.txt"), ("s10", "a.txt"), ("s1", "a.txt", "u2")):
            asyncio.run(save(*args))
        delete_session_artifacts(service, "bot", "u1", "s1")
        self.assertIsNone(asyncio.run(load("s1", "a.txt")))
        self.assertIsNotNone(asyncio.run(load("s1", "user:cv.txt")))
        self.assertIsNotNone(asyncio.run(load("s10", "a.txt")))
        self.assertIsNotNone(asyncio.run(load("s1", "a.txt", "u2")))
        delete_session_artifacts(service, "bot", "u1", "s1")  # again: nothing to do
        delete_session_artifacts(service, "bot", "u1", "user")
        self.assertIsNotNone(asyncio.run(load("s1", "user:cv.txt")))

    def test_local_folder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self._check(LocalFolderArtifactService(base_path=folder))
            # A file's name may say as much as the file
            self.assertFalse((Path(folder) / "bot" / "u1" / "s1").exists())

    def test_in_memory(self) -> None:
        self._check(InMemoryArtifactService())

    def test_s3(self) -> None:
        service = S3ArtifactService.__new__(S3ArtifactService)
        service.bucket_name, service.s3_client = "bucket", _FakeS3()
        self._check(service)

    def test_supabase(self) -> None:
        class Storage(_FakeSupabaseStorage):
            def remove(self, paths: Any) -> None:
                for path in paths:
                    self.files.pop(path, None)

        storage = Storage()
        kept = ["public/bot/u1/s10/a.txt/0", "public/bot/u1/user/user:cv.txt/0"]
        for path in ("public/bot/u1/s1/a.txt/0", "public/bot/u1/s1/a.txt/1", *kept):
            storage.upload(path, b"x")
        with patch.object(SupabaseArtifactService, "_get_storage", return_value=storage):
            delete_session_artifacts(SupabaseArtifactService.__new__(SupabaseArtifactService), "bot", "u1", "s1")
        self.assertEqual(sorted(storage.files), kept)

    def test_a_name_that_would_leave_its_folder_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            service = LocalFolderArtifactService(base_path=folder)
            for names in (("bot", "..", "s1"), ("bot", "a/b", "s1"), ("bot", "u1", ""), ("..", "u", "s")):
                with self.assertRaises(ValueError):
                    delete_session_artifacts(service, *names)

    def test_a_session_id_with_a_slash_can_be_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            service = LocalFolderArtifactService(base_path=folder)
            for session_id in ("a/b", "a/c", "s1"):
                asyncio.run(service.save_artifact(app_name="bot", user_id="u1", session_id=session_id,
                                                  filename="f.txt", artifact=PART))
            asyncio.run(service.save_artifact(app_name="bot", user_id="u1", session_id="s1",
                                              filename="user:cv.txt", artifact=PART))
            delete_session_artifacts(service, "bot", "u1", "a/b")
            # No folder of their own: nothing is deleted, and nothing raised
            for session_id in ("..", ".", "a/../s1", "../u2", "a//c", "/", "user/cv.txt"):
                delete_session_artifacts(service, "bot", "u1", session_id)
            left = sorted(str(p.relative_to(folder)) for p in Path(folder).rglob("*") if p.is_file())
            self.assertEqual(left, ["bot/u1/a/c/f.txt/0", "bot/u1/s1/f.txt/0", "bot/u1/user/cv.txt/0"])


class _Database(unittest.TestCase):

    def setUp(self) -> None:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with engine.begin() as db:
            db.execute(text("CREATE TABLE trace_spans (trace_id TEXT, span_id TEXT, attributes TEXT, session_id TEXT)"))
        self.Session = sessionmaker(bind=engine)
        client = Mock()
        client.get_session.side_effect = lambda: self.Session()
        client.is_connected.return_value = True
        for name in ("shared.utils.database_client.get_database_client",
                     "shared.utils.approval_service.get_database_client",
                     "shared.utils.langgraph.session_store.get_database_client",
                     "shared.utils.audit_service.get_database_client"):
            patcher = patch(name, return_value=client)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _conversation(self, app: str, user: str, sid: str, agent: Optional[str] = None) -> None:
        """A conversation with a row in every table that keeps some of its text."""
        agent = agent or app
        session = self.Session()
        session.add_all([
            Handoff(status="waiting", workspace_id=1, agent_name=agent, app_name=app, user_id=user, session_id=sid,
                    open_session=handoff.open_key(app, user, sid), reason="tool", note=SECRET, summary=SECRET),
            ApprovalRequest(status="pending", agent_name=agent, app_name=app, user_id=user, session_id=sid,
                            confirmation_call_id=f"c-{app}-{user}", tool_name="pay",
                            tool_args=json.dumps({"to": SECRET}), hint=SECRET, note=SECRET, resume_result=SECRET),
            GuardrailLog(request_id="r", session_id=sid, user_id=user, agent_name=agent, guardrail_type="pii",
                         action_taken="block", matched_content=SECRET, details=SECRET),
            OnlineEvalScore(agent_name=agent, session_id=sid, user_id=user, status="scored", score=0.5, details=SECRET),
            ResponseFeedback(session_id=sid, message_id=f"m-{app}-{user}", agent_name=agent, rating="down",
                             comment=SECRET, question=SECRET, answer=SECRET),
            TokenUsageLog(request_id=f"r-{app}-{user}-{sid}", session_id=sid, user_id=user, agent_name=agent,
                          model_name="m", prompt_tokens=7),
        ])
        for span, named in (("1", sid), ("2", None)):
            session.execute(text("INSERT INTO trace_spans VALUES (:t, :s, :a, :sid)"),
                            {"t": f"t-{app}-{user}-{sid}", "s": span, "a": SECRET, "sid": named})
        session.commit()
        session.close()

    def _holding(self, sid: str, model: Any = None) -> Dict[str, int]:
        """How many rows of the session id hold the text, by table."""
        session = self.Session()
        found: Dict[str, int] = {}
        for model in (Handoff, ApprovalRequest, GuardrailLog, OnlineEvalScore, ResponseFeedback):
            for row in session.query(model).filter(model.session_id == sid):
                if any(SECRET in str(getattr(row, c.name)) for c in model.__table__.columns):
                    found[model.__tablename__] = found.get(model.__tablename__, 0) + 1
        traces = session.execute(text("SELECT COUNT(*) FROM trace_spans WHERE trace_id LIKE :t"),
                                 {"t": f"%-{sid}"}).scalar()
        if traces:
            found["trace_spans"] = traces
        session.close()
        return found


ALL = {"handoffs": 1, "approval_requests": 1, "guardrail_logs": 1, "online_eval_scores": 1,
       "response_feedback": 1, "trace_spans": 2}


class TestRecords(_Database):

    def test_the_texts_go_and_the_rows_stay(self) -> None:
        self._conversation("bot", "u1", "s1")
        self._conversation("bot", "u1", "s2")
        self.assertEqual(self._holding("s1"), ALL)
        conversation_delete.clear_records("bot", "u1", "s1")
        self.assertEqual(self._holding("s1"), {})
        self.assertEqual(self._holding("s2"), ALL)

        session = self.Session()
        self.assertEqual(session.query(ResponseFeedback).filter_by(session_id="s1").one().rating, "down")
        self.assertEqual(session.query(OnlineEvalScore).filter_by(session_id="s1").one().score, 0.5)
        self.assertEqual(session.query(TokenUsageLog).filter_by(session_id="s1").one().prompt_tokens, 7)
        self.assertEqual(session.query(GuardrailLog).filter_by(session_id="s1").one().action_taken, "block")
        session.close()

    def test_what_waits_is_cancelled_and_audited(self) -> None:
        self._conversation("bot", "u1", "s1")
        conversation_delete.clear_records("bot", "u1", "s1")
        session = self.Session()
        request = session.query(ApprovalRequest).one()
        self.assertEqual((request.status, request.tool_name), ("cancelled", "pay"))
        row = session.query(Handoff).one()
        self.assertEqual((row.status, row.open_session), ("cancelled", None))
        audit = {a.action: json.loads(a.details) for a in session.query(AuditLog)}
        session.close()
        # The digest is of the arguments as they were
        from shared.utils.approval_service import args_digest
        self.assertEqual(audit["approval.cancelled"]["args_sha256"], args_digest(json.dumps({"to": SECRET})))
        self.assertEqual(audit["approval.cancelled"]["reason"], "conversation deleted")
        self.assertEqual(audit["handoff.close"]["reason"], "conversation deleted")
        self.assertNotIn(SECRET, json.dumps(audit))

    def test_a_row_under_the_agent_s_old_name_or_a_sub_agent_is_cleared(self) -> None:
        self._conversation("old_name", "u1", "s1", agent="sub_agent")
        conversation_delete.clear_records("bot", "u1", "s1")
        self.assertEqual(self._holding("s1"), {})

    def test_a_session_id_two_conversations_have(self) -> None:
        self._conversation("bot", "u1", "s1")
        self._conversation("other", "u2", "s1")
        conversation_delete.clear_records("bot", "u1", "s1", shared_id=True)
        # The other's own rows, and what doesn't say whose it is
        self.assertEqual(self._holding("s1"), {**ALL, "response_feedback": 2, "trace_spans": 4})
        conversation_delete.clear_records("other", "u2", "s1")
        self.assertEqual(self._holding("s1"), {})


class TestLangGraphRoute(_Database):

    def setUp(self) -> None:
        super().setUp()
        from shared.utils.langgraph.api import create_app
        self.store = SessionStore()
        self.artifacts = InMemoryArtifactService()
        self.checkpoints: list = []

        async def delete_checkpoint(session_id: str) -> None:
            self.checkpoints.append(session_id)

        for patcher in (patch("shared.utils.langgraph.api.get_session_store", return_value=self.store),
                        patch("shared.utils.langgraph.api._delete_checkpoint", delete_checkpoint),
                        patch("shared.utils.langgraph.artifact_adapter.get_artifact_adapter",
                              return_value=Mock(_service=self.artifacts))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(create_app(), raise_server_exceptions=False)
        self.store.create_session("bot", "u1", session_id="s1")
        self._conversation("bot", "u1", "s1")
        asyncio.run(self.artifacts.save_artifact(app_name="bot", user_id="u1", session_id="s1",
                                                 filename="a.txt", artifact=PART))

    def test_the_whole_conversation_goes(self) -> None:
        self.assertEqual(self.client.delete("/apps/bot/users/u1/sessions/s1").status_code, 200)
        self.assertFalse(self.store.session_exists("bot", "u1", "s1"))
        self.assertEqual((self._holding("s1"), self.artifacts.artifacts, self.checkpoints), ({}, {}, ["s1"]))

    def test_another_user_s_delete_touches_nothing(self) -> None:
        self.assertEqual(self.client.delete("/apps/bot/users/u2/sessions/s1").status_code, 404)
        self.assertEqual(self._holding("s1"), ALL)
        self.assertEqual(self.checkpoints, [])

    def test_a_failure_leaves_the_session_to_be_deleted_again(self) -> None:
        with patch("shared.utils.artifacts.delete.delete_session_artifacts", side_effect=OSError("storage down")):
            self.assertEqual(self.client.delete("/apps/bot/users/u1/sessions/s1").status_code, 500)
        self.assertTrue(self.store.session_exists("bot", "u1", "s1"))
        self.assertEqual(self.client.delete("/apps/bot/users/u1/sessions/s1").status_code, 200)
        self.assertEqual(self._holding("s1"), {})


class TestAskAgentServer(unittest.TestCase):

    def _answer(self, status: int) -> Any:
        self.asked = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.asked.append((request.method, request.url.raw_path.decode()))
            return httpx.Response(status)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        return patch("httpx.Client", return_value=client)

    def test_each_part_is_escaped_whole(self) -> None:
        with self._answer(200):
            self.assertTrue(conversation_delete.ask_agent_server("bot", "a/../b", "s 1"))
        self.assertEqual(self.asked, [("DELETE", "/apps/bot/users/a%2F..%2Fb/sessions/s%201")])

    def test_a_missing_session_and_a_failure_are_told_apart(self) -> None:
        with self._answer(404):
            self.assertFalse(conversation_delete.ask_agent_server("bot", "u1", "s1"))
        with self._answer(500), self.assertRaises(httpx.HTTPStatusError):
            conversation_delete.ask_agent_server("bot", "u1", "s1")


class TestDashboard(_Database):
    """The dashboard's own half: a conversation the runtime that now runs doesn't have."""

    def _server(self) -> Any:
        from shared.utils.dashboard.dashboard_server import DashboardServer
        return DashboardServer.__new__(DashboardServer)

    def test_a_conversation_the_other_runtime_left(self) -> None:
        store = SessionStore()
        store.create_session("bot", "u1", session_id="s1")
        self._conversation("bot", "u1", "s1")
        with patch("shared.utils.conversation_delete.ask_agent_server", return_value=False), \
                patch("shared.utils.langgraph.session_store.get_session_store", return_value=store), \
                patch("shared.utils.agent_cleanup.purge_langgraph_checkpoints") as purge, \
                patch("shared.utils.langgraph.artifact_adapter.get_artifact_adapter",
                      return_value=Mock(_service=InMemoryArtifactService())):
            self.assertTrue(self._server()._delete_session("langgraph", "bot", "u1", "s1"))
        purge.assert_called_once_with(["s1"])
        self.assertEqual(self._holding("s1"), {})
        session = self.Session()
        self.assertEqual(session.query(LangGraphSession).count(), 0)
        session.close()

    def test_nothing_is_deleted_when_the_agent_server_can_t(self) -> None:
        store = SessionStore()
        store.create_session("bot", "u1", session_id="s1")
        self._conversation("bot", "u1", "s1")
        with patch("shared.utils.conversation_delete.ask_agent_server", side_effect=httpx.ConnectError("down")), \
                self.assertRaises(httpx.ConnectError):
            self._server()._delete_session("langgraph", "bot", "u1", "s1")
        self.assertTrue(store.session_exists("bot", "u1", "s1"))
        self.assertEqual(self._holding("s1"), ALL)


# Text columns of a table with a session_id that hold no message of the conversation
NOT_TEXT_OF_THE_CONVERSATION = {
    "token_usage_logs.error_description",   # what the provider answered to a failed call
    "online_eval_scores.error", "memory_extractions.error",
    "handoffs.undelivered",                  # why a chat platform refused an answer, by event id
    "person_memories.content",              # a fact with its own retention (docs/dev/memory-per-person.md)
}
DELETED_WITH_THE_SESSION = {"lg_events", "memory_events"}
CLEARED = {
    "handoffs.note", "handoffs.summary", "approval_requests.tool_args", "approval_requests.hint",
    "approval_requests.note", "approval_requests.resume_result", "guardrail_logs.matched_content",
    "guardrail_logs.details", "online_eval_scores.details", "response_feedback.comment",
    "response_feedback.question", "response_feedback.answer",
}


class TestNoTableIsForgotten(unittest.TestCase):

    def test_every_text_beside_a_session_is_decided_on(self) -> None:
        """A new column that may hold a conversation's text is cleared by clear_records and
        listed in CLEARED, or listed with the reason it isn't."""
        found = {f"{table.name}.{column.name}" for table in Base.metadata.sorted_tables
                 if "session_id" in table.columns and table.name not in DELETED_WITH_THE_SESSION
                 for column in table.columns if isinstance(column.type, Text)}
        self.assertEqual(found, CLEARED | NOT_TEXT_OF_THE_CONVERSATION)


if __name__ == "__main__":
    unittest.main()
