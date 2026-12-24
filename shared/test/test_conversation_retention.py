#!/usr/bin/env python3
"""
How long conversations are kept (#649, part 3; shared/utils/conversation_retention.py):
which time is in force, what the pass deletes and what waits, and that a shorter time
deletes nothing before a person confirmed it.
"""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional, Tuple
from unittest.mock import Mock, patch

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import auth_server
from shared.test.test_cross_workspace import A_ROOT, _platform_admin, _TwoWorkspaces
from shared.utils import conversation_retention as retention
from shared.utils.models import (AgentConfig, AgentMove, ApprovalRequest, AuditLog, Base, Handoff, LangGraphSession,
                                 MemoryExtraction, Project, Workspace, WorkspaceSetting)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def days_ago(days: float) -> datetime:
    return (NOW - timedelta(days=days)).replace(tzinfo=None)


class TestSettings(unittest.TestCase):

    def test_what_is_valid(self) -> None:
        for value in (1, 3650, "keep", None):
            self.assertEqual(retention.settings_errors({"conversations": {"retention_days": value}}), [], value)
        for value in (0, 3651, -1, True, 1.5, "30", "forever", [1]):
            config = json.dumps({"conversations": {"retention_days": value}})
            self.assertTrue(retention.settings_errors(config), value)
            # One that got in anyway deletes nothing
            self.assertEqual(retention.setting_of(config), "keep", value)
        self.assertTrue(retention.settings_errors({"conversations": 30}))
        for config in (None, "", "{}", "not json", {"memory": {}}):
            self.assertEqual(retention.settings_errors(config), [])
            self.assertIsNone(retention.setting_of(config))

    def test_the_longer_of_the_saved_and_the_confirmed_is_in_force(self) -> None:
        #   saved, confirmed, workspace's default, in force
        for saved, confirmed, default, expected in (
                (None, None, None, None),
                (None, None, 30, 30),
                (90, "90", 30, 90),
                (7, "7", 30, 7),
                ("keep", "keep", 30, None),
                # Not confirmed yet: what was in force stays
                (7, None, None, None),
                (7, None, 30, 30),
                (7, "14", 30, 14),
                (7, "keep", 30, None),
                (None, "keep", 30, None),
                (None, "90", 30, 90),
                # Longer needs nobody
                (60, None, 30, 60),
                ("keep", "7", 30, None)):
            agent = AgentConfig(name="bot", conversation_retention_confirmed=confirmed, tool_config=json.dumps(
                {"conversations": {"retention_days": saved}} if saved else {}))
            self.assertEqual(retention.days_in_force(agent, default), expected, (saved, confirmed, default))


class _Stores(unittest.TestCase):
    """A database with the workspace's agents, and both runtimes' session tables."""

    def setUp(self) -> None:
        url = os.getenv("MATE_RETENTION_TEST_URL")
        self.engine = create_engine(url) if url else create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.drop_all(self.engine)
        Base.metadata.create_all(self.engine)
        # As ADK makes them (google/adk/sessions/schemas/v1.py)
        from google.adk.sessions.schemas import v1
        self.adk = create_engine(url) if url else create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        v1.Base.metadata.drop_all(self.adk)
        v1.Base.metadata.create_all(self.adk)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.adk.dispose)
        self.Session = sessionmaker(bind=self.engine)
        client = Mock()
        client.get_session.side_effect = lambda: self.Session()
        for name in ("shared.utils.database_client.get_database_client",
                     "shared.utils.audit_service.get_database_client"):
            patcher = patch(name, return_value=client)
            patcher.start()
            self.addCleanup(patcher.stop)
        session = self.Session()
        session.add(Workspace(id=2, name="Two", slug="two"))  # 1 is the Default workspace, made with the tables
        session.commit()
        session.add_all([Project(id=1, name="p1", workspace_id=1), Project(id=2, name="p2", workspace_id=2)])
        session.commit()
        session.close()
        self.deleted: List[Tuple[str, str, str, str]] = []

    def add(self, *rows: Any) -> None:
        session = self.Session()
        session.add_all(rows)
        session.commit()
        session.close()

    def agent(self, name: str, days: Any = None, project_id: int = 1) -> None:
        self.add(AgentConfig(name=name, type="llm", project_id=project_id,
                             tool_config=json.dumps({"conversations": {"retention_days": days}} if days else {}),
                             conversation_retention_confirmed=str(days) if days else None))

    def default(self, days: int, workspace_id: int = 1) -> None:
        self.add(WorkspaceSetting(workspace_id=workspace_id, setting_key=retention.WORKSPACE_KEY, value=str(days)))

    def lg(self, app: str, sid: str, age: float) -> None:
        self.add(LangGraphSession(id=sid, app_name=app, user_id="u1", created_at=days_ago(400),
                                  updated_at=days_ago(age)))

    def adk_session(self, app: str, sid: str, age: float, user: str = "u1") -> None:
        with self.adk.begin() as db:
            db.execute(text("INSERT INTO sessions (app_name, user_id, id, state, create_time, update_time) "
                            "VALUES (:a, :u, :s, '{}', :c, :t)"),
                       {"a": app, "u": user, "s": sid, "c": days_ago(400), "t": days_ago(age)})

    def delete(self, runtime: str, app: str, user: str, sid: str) -> bool:
        self.deleted.append((runtime, app, user, sid))
        if runtime == "adk":
            with self.adk.begin() as db:
                db.execute(text("DELETE FROM sessions WHERE app_name=:a AND user_id=:u AND id=:s"),
                           {"a": app, "u": user, "s": sid})
        else:
            session = self.Session()
            session.query(LangGraphSession).filter_by(id=sid).delete()
            session.commit()
            session.close()
        return True

    def run_pass(self, delete: Optional[Any] = None) -> List[str]:
        self.deleted.clear()
        retention.run_pass(lambda: self.adk, delete or self.delete, NOW)
        return [sid for *_, sid in self.deleted]


class TestThePass(_Stores):

    def test_the_time_counts_from_the_last_message_on_both_runtimes(self) -> None:
        self.agent("bot", 30)
        self.agent("other")
        self.adk_session("bot", "adk-old", 30.1)
        self.adk_session("bot", "adk-new", 29.9)
        self.lg("bot", "lg-old", 31)
        self.lg("bot", "lg-new", 29.9)
        # No time of its own, no workspace default; and an agent with no config
        self.adk_session("other", "kept", 390)
        self.adk_session("in_code", "kept-too", 390)
        self.assertEqual(self.run_pass(), ["lg-old", "adk-old"])
        self.assertEqual(self.deleted, [("langgraph", "bot", "u1", "lg-old"), ("adk", "bot", "u1", "adk-old")])
        self.assertEqual(self.run_pass(), [])

    def test_the_agent_s_own_time_then_its_workspace_s(self) -> None:
        self.default(10)
        self.agent("plain")
        self.agent("longer", 90)
        self.agent("keeps", "keep")
        self.agent("of_two", project_id=2)
        for app in ("plain", "longer", "keeps", "of_two"):
            self.adk_session(app, f"{app}-11", 11)
            self.adk_session(app, f"{app}-100", 100)
        self.assertEqual(sorted(self.run_pass()), ["longer-100", "plain-100", "plain-11"])

    def test_what_a_moved_agent_left_follows_the_workspace_it_stayed_in(self) -> None:
        self.agent("bot", "keep", project_id=2)
        self.add(AgentMove(agent_name="bot", archive_name="bot~1", from_workspace_id=1, to_workspace_id=2))
        self.adk_session("bot~1", "archived", 40)
        self.assertEqual(self.run_pass(), [])
        self.default(30)
        self.assertEqual(self.run_pass(), ["archived"])

    def test_what_waits_for_something_stays(self) -> None:
        self.agent("bot", 1)

        def approval(sid: str, **values: Any) -> ApprovalRequest:
            return ApprovalRequest(**{"agent_name": "bot", "app_name": "bot", "user_id": "u1", "session_id": sid,
                                      "confirmation_call_id": sid, "tool_name": "pay", "status": "pending",
                                      "source": "chat", "approver": "chat", **values})

        def handoff(sid: str, status: str) -> Handoff:
            return Handoff(status=status, workspace_id=1, agent_name="bot", app_name="bot", user_id="u1",
                           session_id=sid, reason="tool")

        for sid in ("inbox", "trigger", "resuming", "stuck", "chat", "decided", "waiting", "taken", "closed",
                    "reading", "read"):
            self.adk_session("bot", sid, 5)
        self.add(approval("inbox", approver="inbox"), approval("trigger", source="trigger"),
                 approval("resuming", status="approved", resume_status="resuming", decided_at=days_ago(0.01)),
                 approval("stuck", status="approved", resume_status="resuming", decided_at=days_ago(3)),
                 approval("chat"), approval("decided", status="approved", approver="inbox"),
                 handoff("waiting", "waiting"), handoff("taken", "taken"), handoff("closed", "closed"),
                 MemoryExtraction(agent_name="bot", session_id="reading", status="running", claimed_at=days_ago(0.001)),
                 MemoryExtraction(agent_name="bot", session_id="read", status="done", claimed_at=days_ago(4)))
        self.assertEqual(sorted(self.run_pass()), ["chat", "closed", "decided", "read", "stuck"])

    def test_a_person_who_comes_back_meanwhile_keeps_the_conversation(self) -> None:
        self.agent("bot", 30)
        self.adk_session("bot", "first", 50)
        self.adk_session("bot", "second", 40)
        self.adk_session("bot", "third", 35)

        def delete(*key: str) -> bool:
            with self.adk.begin() as db:
                db.execute(text("UPDATE sessions SET update_time = :t WHERE id = 'second'"), {"t": days_ago(0)})
            # And one a colleague takes over sends no message
            if key[-1] == "first":
                self.add(Handoff(status="taken", workspace_id=1, agent_name="bot", app_name="bot", user_id="u1",
                                 session_id="third", reason="operator"))
            return self.delete(*key)

        self.assertEqual(self.run_pass(delete), ["first"])

    def test_the_oldest_go_first_and_the_rest_wait(self) -> None:
        self.agent("a", 1)
        self.agent("b", 1)
        for age in range(2, 6):
            self.adk_session("a", f"a{age}", age)
            self.lg("b", f"b{age}", age + 0.5)
        with patch.object(retention, "PER_PASS", 3):
            self.assertEqual(self.run_pass(), ["b5", "a5", "b4"])
            self.assertEqual(self.run_pass(), ["a4", "b3", "a3"])

    def test_one_that_fails_does_not_stop_the_rest(self) -> None:
        self.agent("bot", 1)
        self.adk_session("bot", "bad", 9)
        self.adk_session("bot", "good", 8)

        def delete(*key: str) -> bool:
            if key[-1] == "bad":
                raise RuntimeError("no such bucket for u1")
            return self.delete(*key)

        with self.assertLogs(retention.logger, "WARNING") as logs:
            self.assertEqual(self.run_pass(delete), ["good"])
        # Whose it was stays out of the log
        self.assertNotIn("u1", "".join(logs.output))

        calls = []

        def down(*key: str) -> bool:
            calls.append(key)
            raise httpx.ConnectError("refused")

        self.adk_session("bot", "good", 8)
        with self.assertLogs(retention.logger, "WARNING"):
            self.run_pass(down)
        self.assertEqual(len(calls), 1)

    def test_an_audit_entry_says_how_many_and_never_whose(self) -> None:
        self.agent("bot", 1)
        self.adk_session("bot", "s1", 3, user="ana@example.com")
        self.adk_session("bot", "s2", 3, user="ana@example.com")
        self.run_pass()
        self.run_pass()
        session = self.Session()
        entries = session.query(AuditLog).all()
        self.assertEqual([(e.actor, e.action, e.resource_id, e.workspace_id, e.get_details()) for e in entries],
                         [("system", "conversations.expire", "bot", 1, {"deleted": 2, "retention_days": 1})])
        session.close()

    def test_no_adk_table_and_no_time_set(self) -> None:
        self.agent("bot", 1)
        self.lg("bot", "old", 3)
        with self.adk.begin() as db:
            db.execute(text("DROP TABLE events"))
            db.execute(text("DROP TABLE sessions"))
        self.assertEqual(self.run_pass(), ["old"])

    def test_a_database_that_fails_deletes_nothing_and_does_not_raise(self) -> None:
        with self.assertLogs(retention.logger, "ERROR"):
            self.assertEqual(retention.run_pass(Mock(side_effect=RuntimeError("down")), self.delete, NOW), 0)


class TestAsking(_TwoWorkspaces):
    """A shorter time says how many conversations it deletes, and waits for a yes."""

    API = "/dashboard/api/conversation-retention"

    def setUp(self) -> None:
        super().setUp()
        adk = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(adk.dispose)
        patcher = patch.object(auth_server.dashboard_server, "_adk_session_engine", return_value=adk)
        self.engine = patcher.start()
        self.addCleanup(patcher.stop)
        self.client.headers.update(_platform_admin())
        with self.Session() as session:
            now = datetime.now(timezone.utc)
            for age in (5, 40, 50):
                session.add(LangGraphSession(id=f"s{age}", app_name=A_ROOT, user_id="u",
                                             updated_at=now - timedelta(days=age)))
            session.commit()
            self.config_id = session.query(AgentConfig.id).filter_by(name=A_ROOT).scalar()

    def save(self, days: Any, confirm: Optional[bool] = False, name: str = A_ROOT, **extra: Any) -> httpx.Response:
        form = {"name": name, "type": "llm", "project_id": self.ids["project_a"], "model_name": "m",
                "description": "d", "instruction": "i", **extra,
                "tool_config": json.dumps({"conversations": {"retention_days": days}} if days else {})}
        if confirm is not None:
            form["confirm_retention"] = str(confirm).lower()
        if name == A_ROOT:
            return self.client.put(f"/dashboard/api/agents/{self.config_id}", data=form)
        return self.client.post("/dashboard/api/agents", data=form)

    def row(self, name: str = A_ROOT) -> AgentConfig:
        with self.Session() as session:
            return session.query(AgentConfig).filter_by(name=name).one()

    def in_force(self) -> Optional[int]:
        return self.client.get(self.API, params={"agent_name": A_ROOT}).json()["days_in_force"]

    def test_an_agent_s_shorter_time_is_asked_about(self) -> None:
        response = self.save(30)
        self.assertEqual((response.status_code, response.json()["conversations_to_delete"]), (409, 2))
        self.assertIsNone(self.row().tool_config)
        self.assertTrue(self.save(30, confirm=True).json()["success"])
        self.assertEqual(self.in_force(), 30)
        # Longer, kept and one that deletes nothing need no yes
        for days in (45, "keep", 60, 55):
            self.assertEqual(self.save(days, confirm=True if days == 45 else False).status_code, 200, days)
        self.assertEqual(self.save(45).json()["conversations_to_delete"], 1)
        # An API client that names no confirmation is asked too, when it changes the time
        self.assertEqual(self.save(45, confirm=None).status_code, 409)
        self.assertEqual(self.in_force(), 55)
        self.assertEqual(self.save(0.5).status_code, 400)

    def test_back_to_the_workspace_s_shorter_default_is_asked_about(self) -> None:
        self.save("keep")
        self.assertEqual(self.client.put(self.API, json={"days": 30}).status_code, 200)
        self.assertEqual(self.save(None).json()["conversations_to_delete"], 2)

    def test_the_workspace_s_default_is_asked_about(self) -> None:
        response = self.client.put(self.API, json={"days": 45})
        self.assertEqual((response.status_code, response.json()["conversations_to_delete"]), (409, 1))
        self.assertEqual(self.client.put(self.API, json={"days": 45, "confirm": True}).status_code, 200)
        self.assertEqual(self.in_force(), 45)
        self.assertEqual(self.client.put(self.API, json={"days": None}).status_code, 200)
        self.assertIsNone(self.in_force())
        for days in (0, 3651, "30", True):
            self.assertEqual(self.client.put(self.API, json={"days": days}).status_code, 400, days)
        with self.Session() as session:
            changes = [e.get_details() for e in session.query(AuditLog).filter_by(action="workspace_setting.update")]
        self.assertEqual(changes, [{"from": None, "to": 45}, {"from": 45, "to": None}])

    def test_an_import_deletes_nothing_until_a_person_saves_it(self) -> None:
        exported = {"name": A_ROOT, "type": "llm", "project_id": self.ids["project_a"], "description": "d", "instruction": "i",
                    "tool_config": '{"conversations": {"retention_days": 30}}',
                    # Nor does a file that says it was confirmed
                    "conversation_retention_confirmed": "30"}
        result = auth_server.dashboard_server._import_agent_configs({"agents": [exported]}, overwrite=True)
        self.assertIn("30", self.row().tool_config or "", result)
        self.assertEqual(self.client.get(self.API, params={"agent_name": A_ROOT}).json(),
                         {"workspace_days": None, "days_in_force": None, "waits_for_confirmation": True})
        # A save elsewhere that says nothing of the time goes through and leaves it waiting
        self.assertEqual(self.save(30, confirm=None).status_code, 200)
        self.assertIsNone(self.in_force())
        # The agent's page asks
        self.assertEqual(self.save(30).status_code, 409)
        self.assertEqual(self.save(30, confirm=True).status_code, 200)
        self.assertEqual(self.in_force(), 30)

    def test_a_new_agent_s_time_starts_at_once(self) -> None:
        self.assertEqual(self.save(30, name="brand_new").status_code, 200)
        self.assertEqual(self.row("brand_new").conversation_retention_confirmed, "30")

    def test_a_count_that_fails_is_not_none(self) -> None:
        self.engine.side_effect = RuntimeError("down")
        self.assertEqual(self.save(30).status_code, 503)
        self.assertEqual(self.client.put(self.API, json={"days": 30}).status_code, 503)


class TestDeletingOlderByHand(_TwoWorkspaces):
    """Session Tracking's "Delete older": asks first, then deletes a part per request."""

    API = "/dashboard/api/sessions/delete-older"

    def setUp(self) -> None:
        super().setUp()
        self.adk = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(self.adk.dispose)
        self.deleted: List[str] = []
        for name, value in (("_adk_session_engine", Mock(return_value=self.adk)), ("_delete_session", self.delete)):
            patcher = patch.object(auth_server.dashboard_server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client.headers.update(_platform_admin())
        with self.Session() as session:
            now = datetime.now(timezone.utc)
            for app, sid, age in ((A_ROOT, "s5", 5), (A_ROOT, "s40", 40), (A_ROOT, "s50", 50), (A_ROOT, "waits", 60),
                                  ("in_code", "c45", 45)):
                session.add(LangGraphSession(id=sid, app_name=app, user_id="u", updated_at=now - timedelta(days=age)))
            session.add(Handoff(status="taken", workspace_id=1, agent_name=A_ROOT, app_name=A_ROOT, user_id="u",
                                session_id="waits", reason="operator"))
            session.commit()

    def delete(self, runtime: str, app: str, user: str, sid: str) -> bool:
        self.deleted.append(sid)
        with self.Session() as session:
            session.query(LangGraphSession).filter_by(id=sid).delete()
            session.commit()
        return True

    def post(self, **body: Any) -> httpx.Response:
        return self.client.post(self.API, json=body)

    def test_it_asks_then_deletes_the_oldest_first(self) -> None:
        response = self.post(days=30)
        self.assertEqual((response.status_code, response.json()["conversations_to_delete"]), (409, 3))
        self.assertEqual(self.deleted, [])
        self.assertEqual(self.post(days=30, confirm=True).json(), {"deleted": 3, "failed": 0, "remaining": 0})
        # One with an operator stays
        self.assertEqual(self.deleted, ["s50", "c45", "s40"])
        self.assertEqual(self.post(days=30).json(), {"deleted": 0, "failed": 0, "remaining": 0})
        with self.Session() as session:
            entries = session.query(AuditLog).filter_by(action="conversations.delete").all()
            self.assertEqual(sorted((e.resource_id, e.workspace_id, e.get_details()["deleted"]) for e in entries),
                             sorted([(A_ROOT, 1, 2), ("in_code", 1, 1)]))
            self.assertEqual({e.actor for e in entries}, {"admin"})

    def test_one_agent_s(self) -> None:
        self.assertEqual(self.post(days=30, agent_name="in_code").json()["conversations_to_delete"], 1)
        self.post(days=30, agent_name="in_code", confirm=True)
        self.assertEqual(self.deleted, ["c45"])

    def test_a_request_deletes_a_part_and_says_what_is_left(self) -> None:
        with patch.object(retention, "PER_PASS", 2):
            self.assertEqual(self.post(days=30, confirm=True).json(), {"deleted": 2, "failed": 0, "remaining": 1})
        with patch.object(retention, "BY_HAND_SECONDS", 0):
            self.assertEqual(self.post(days=30, confirm=True).json(), {"deleted": 0, "failed": 0, "remaining": 1})

    def test_what_fails_and_an_agent_server_that_is_down(self) -> None:
        server = auth_server.dashboard_server
        with patch.object(server, "_delete_session", side_effect=RuntimeError("no such bucket")):
            self.assertEqual(self.post(days=30, confirm=True).json(), {"deleted": 0, "failed": 3, "remaining": 3})
        down = Mock(side_effect=[True, httpx.ConnectError("refused")])
        with patch.object(server, "_delete_session", down), self.assertLogs(retention.logger, "WARNING"):
            self.assertEqual(self.post(days=30, confirm=True).status_code, 503)
        self.assertEqual(down.call_count, 2)
        # What was deleted before that is in the audit log
        with self.Session() as session:
            self.assertEqual(session.query(AuditLog).filter_by(action="conversations.delete").count(), 1)

    def test_what_it_refuses(self) -> None:
        for days in (None, 0, 3651, "30", True):
            self.assertEqual(self.post(days=days, confirm=True).status_code, 400, days)
        self.assertEqual(self.post(days=30, agent_name=["x"]).status_code, 400)
        with patch.object(auth_server.dashboard_server, "_adk_session_engine",
                          return_value=create_engine("sqlite:////nowhere/none.db")):
            self.assertEqual(self.post(days=30, confirm=True).status_code, 503)
        self.assertEqual(self.deleted, [])


if __name__ == "__main__":
    unittest.main()
