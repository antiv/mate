#!/usr/bin/env python3
"""
Memory per person, listing and deleting (#555, 1.4).

The Memory tab's routes (server/memory_routes.py): the people an agent remembers, one
found by what runs know them by, their memories, and deleting one, a person's or all,
each with an audit entry without the text; another workspace's agent is a 404.

The person's own routes: /api/client/memories for a signed-in user or the person an
app's token names (X-MATE-End-User), and /widget/api/memories for a widget visitor.
Each reaches only that person's memories in the request's workspace.

Where memories go with what they belong to: deleting or renaming an agent, moving it or
its project to another workspace, deleting a user, a widget key, or closing a
workspace. The nightly cleanup of temporary users leaves them.
"""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.test.request_context_helpers import as_caller
from shared.utils import database_client, person_memory
from shared.utils.models import (
    AgentConfig, AgentMove, AuditLog, MemoryExtraction, PersonMemory, Project, TokenUsageLog, User, WidgetApiKey,
    Workspace,
)

ROOT = "md_root"
CHILD = "md_child"
NOW = datetime.now(timezone.utc).replace(tzinfo=None)


def _db():
    return database_client.get_database_client().get_session()


class _Memories(unittest.TestCase):
    """A root agent in workspace 1 with a sub-agent and a widget key, and a second
    workspace with an agent and a project; memories of three people."""

    def setUp(self):
        self._clean()
        self.addCleanup(self._clean)
        self.ana = person_memory.person_of_user("md-ana")
        self.app_person = person_memory.person_named_by("md-owner", "42")
        session = _db()
        other = Workspace(name="md other", slug="md-other")
        session.add(other)
        session.flush()
        self.other = other.id
        project = Project(name="md other", workspace_id=other.id)
        session.add(project)
        session.flush()
        self.other_project = project.id
        session.add_all([
            AgentConfig(name=ROOT, type="llm", model_name="openai/m", project_id=1, description="d",
                        instruction="i", tool_config=json.dumps({"memory": {"retention_days": 30}})),
            AgentConfig(name=CHILD, type="llm", model_name="openai/m", project_id=1, description="d",
                        instruction="i", parent_agents=json.dumps([ROOT])),
            AgentConfig(name="md_elsewhere", type="llm", model_name="openai/m", project_id=project.id,
                        description="d", instruction="i"),
        ])
        key = WidgetApiKey(api_key="wk_md", project_id=1, agent_name=ROOT, label="md site")
        session.add(key)
        session.flush()
        self.key_id = key.id
        session.commit()
        session.close()
        # Made after the commit: the end-user key is written through a session of its own
        self.visitor = person_memory.person_of_user(f"widget_{self.key_id}_v1")
        session = _db()
        for person, via, via_id, count in ((self.ana, "user", None, 2), (self.visitor, "widget", str(self.key_id), 1),
                                           (self.app_person, "app", "md-owner", 1)):
            for i in range(count):
                self._memory(session, person, via, via_id, f"Fact {i} of {via}.", hours=i)
        # The same person and agent name in the other workspace
        self._memory(session, self.ana, "user", None, "Elsewhere.", workspace_id=self.other, project_id=self.other_project)
        session.add(MemoryExtraction(agent_name=ROOT, session_id="md-s", status="done"))
        session.commit()
        session.close()

    def _memory(self, session, person, via, via_id, content, hours=0, agent=ROOT, workspace_id=1, project_id=1):
        updated = NOW - timedelta(hours=hours)
        session.add(PersonMemory(workspace_id=workspace_id, project_id=project_id, agent_name=agent, person=person,
                                 via=via, via_id=via_id, content=content, created_at=updated, updated_at=updated,
                                 expires_at=updated + timedelta(days=30)))

    def _clean(self):
        session = _db()
        session.query(PersonMemory).filter(PersonMemory.agent_name.like("md_%")).delete(synchronize_session=False)
        session.query(MemoryExtraction).filter(MemoryExtraction.agent_name.like("md_%")).delete(synchronize_session=False)
        session.query(AuditLog).filter(AuditLog.resource_id.like("md_%")).delete(synchronize_session=False)
        session.query(TokenUsageLog).filter(TokenUsageLog.request_id.like("md-r%")).delete(synchronize_session=False)
        session.query(WidgetApiKey).filter(WidgetApiKey.api_key.like("wk_md%")).delete(synchronize_session=False)
        session.query(AgentMove).filter(AgentMove.agent_name.like("md_%")).delete(synchronize_session=False)
        session.query(AgentConfig).filter(AgentConfig.name.like("md_%")).delete(synchronize_session=False)
        session.query(User).filter(User.user_id.like("md-%")).delete(synchronize_session=False)
        ids = [w.id for w in session.query(Workspace).filter(Workspace.slug.like("md-%"))]
        if ids:
            session.query(Project).filter(Project.workspace_id.in_(ids)).delete(synchronize_session=False)
            session.query(Workspace).filter(Workspace.id.in_(ids)).delete(synchronize_session=False)
        session.query(Project).filter(Project.name == "md moved").delete(synchronize_session=False)
        session.commit()
        session.close()

    def _contents(self, workspace_id=None, agent=None):
        session = _db()
        try:
            query = session.query(PersonMemory).filter(PersonMemory.agent_name.like("md_%"))
            if workspace_id is not None:
                query = query.filter(PersonMemory.workspace_id == workspace_id)
            if agent is not None:
                query = query.filter(PersonMemory.agent_name == agent)
            return sorted(m.content for m in query)
        finally:
            session.close()


class TestRoutes(_Memories):

    def setUp(self):
        super().setUp()
        from server.memory_routes import router
        app = FastAPI()
        app.include_router(router)
        as_caller(app, "md-admin", True)
        self.client = TestClient(app)

    def _url(self, suffix="", agent=ROOT):
        return f"/dashboard/api/agents/{agent}/memories{suffix}"

    def _audits(self):
        session = _db()
        try:
            return [json.loads(a.details) if isinstance(a.details, str) else a.details
                    for a in session.query(AuditLog).filter(AuditLog.action == "person_memory.delete",
                                                            AuditLog.resource_id == ROOT).order_by(AuditLog.id)]
        finally:
            session.close()

    def test_people(self):
        body = self.client.get(self._url()).json()
        self.assertEqual((body["total"], body["enabled"], body["retention_days"], body["searched"]), (3, True, 30, False))
        people = {p["person"]: p for p in body["people"]}
        self.assertEqual(people[self.ana]["memories"], 2)
        self.assertEqual((people[self.visitor]["via"], people[self.visitor]["widget_key_label"]), ("widget", "md site"))
        self.assertEqual((people[self.app_person]["via"], people[self.app_person]["via_id"]), ("app", "md-owner"))
        self.assertEqual([p["person"] for p in self.client.get(self._url(), params={"limit": 1, "offset": 1}).json()["people"]],
                         [body["people"][1]["person"]])

    def test_an_apps_person_with_many_conversations(self):
        session = _db()
        for i in range(51):
            session.add(TokenUsageLog(request_id=f"md-r{i}", session_id=f"md-s{i}", user_id="md-owner", agent_name=ROOT,
                                      model_name="openai/m", timestamp=NOW - timedelta(minutes=i), end_user=self.app_person))
        # A day ago, and another person's: not counted
        session.add(TokenUsageLog(request_id="md-r-old", session_id="md-s-old", user_id="md-owner", agent_name=ROOT,
                                  model_name="openai/m", timestamp=NOW - timedelta(days=2), end_user=self.app_person))
        session.add(TokenUsageLog(request_id="md-r-ana", session_id="md-s-ana", user_id="md-ana", agent_name=ROOT,
                                  model_name="openai/m", timestamp=NOW, end_user=self.ana))
        session.commit()
        session.close()
        people = {p["person"]: p for p in self.client.get(self._url()).json()["people"]}
        self.assertEqual((people[self.app_person]["conversations_today"], people[self.app_person]["busy"]), (51, True))
        self.assertNotIn("busy", people[self.ana])
        session = _db()
        session.query(TokenUsageLog).filter(TokenUsageLog.request_id.like("md-r%"), TokenUsageLog.session_id != "md-s0").delete(
            synchronize_session=False)
        session.commit()
        session.close()
        people = {p["person"]: p for p in self.client.get(self._url()).json()["people"]}
        self.assertEqual((people[self.app_person]["conversations_today"], people[self.app_person]["busy"]), (1, False))

    def test_found(self):
        for params, person in (({"user_id": "md-ana"}, self.ana),
                               ({"widget_key_id": self.key_id, "visitor_id": "v1"}, self.visitor),
                               ({"app_user_id": "md-owner", "end_user": "42"}, self.app_person)):
            body = self.client.get(self._url(), params=params).json()
            self.assertEqual(([p["person"] for p in body["people"]], body["searched"]), ([person], True), params)
        self.assertEqual(self.client.get(self._url(), params={"user_id": "md-nobody"}).json()["total"], 0)
        for params in ({"user_id": "a", "visitor_id": "v"}, {"widget_key_id": self.key_id},
                       {"end_user": "42"}):
            self.assertEqual(self.client.get(self._url(), params=params).status_code, 400, params)

    def test_a_widget_key_of_another_workspace(self):
        session = _db()
        key = WidgetApiKey(api_key="wk_md_other", project_id=self.other_project, agent_name="md_elsewhere")
        session.add(key)
        session.commit()
        key_id = key.id
        session.close()
        response = self.client.get(self._url(), params={"widget_key_id": key_id, "visitor_id": "v1"})
        self.assertEqual(response.status_code, 404)

    def test_memories(self):
        body = self.client.get(self._url(f"/{self.ana}")).json()
        self.assertEqual([m["content"] for m in body["memories"]], ["Fact 0 of user.", "Fact 1 of user."])
        self.assertTrue(body["memories"][0]["expires_at"].endswith("+00:00"))
        self.assertEqual(self.client.get(self._url("/not-a-person")).status_code, 404)

    def test_delete_one(self):
        memory_id = self.client.get(self._url(f"/{self.ana}")).json()["memories"][0]["id"]
        self.assertEqual(self.client.delete(self._url(f"/{self.ana}/{memory_id}")).json()["deleted"], 1)
        self.assertEqual(self.client.delete(self._url(f"/{self.ana}/{memory_id}")).status_code, 404)
        # Another person's id under this person
        other_id = self.client.get(self._url(f"/{self.visitor}")).json()["memories"][0]["id"]
        self.assertEqual(self.client.delete(self._url(f"/{self.ana}/{other_id}")).status_code, 404)
        self.assertNotIn("Fact 0 of user.", self._contents())
        self.assertEqual(self._audits(), [{"scope": "memory", "person": self.ana, "memory_id": memory_id}])

    def test_delete_a_person(self):
        self.assertEqual(self.client.delete(self._url(f"/{self.ana}")).json()["deleted"], 2)
        self.assertEqual(self._contents(workspace_id=1), ["Fact 0 of app.", "Fact 0 of widget."])
        # The other workspace's memories of the same person stay
        self.assertEqual(self._contents(workspace_id=self.other), ["Elsewhere."])
        self.assertEqual(self.client.delete(self._url(f"/{self.ana}")).status_code, 404)
        self.assertEqual(self._audits(), [{"scope": "person", "person": self.ana, "deleted": 2}])

    def test_delete_all(self):
        self.assertEqual(self.client.delete(self._url()).json()["deleted"], 4)
        self.assertEqual(self._contents(), ["Elsewhere."])
        audit = self._audits()
        self.assertEqual(audit, [{"scope": "agent", "deleted": 4}])
        self.assertNotIn("Fact", json.dumps(audit))

    def test_another_workspaces_agent(self):
        for method, suffix in (("get", ""), ("get", f"/{self.ana}"), ("delete", ""), ("delete", f"/{self.ana}"),
                               ("delete", f"/{self.ana}/1")):
            response = getattr(self.client, method)(self._url(suffix, agent="md_elsewhere"))
            self.assertEqual(response.status_code, 404, (method, suffix))
            self.assertEqual(getattr(self.client, method)(self._url(suffix, agent="md_none")).status_code, 404)
        self.assertEqual(self._contents(workspace_id=self.other), ["Elsewhere."])


class TestWhereTheyGo(_Memories):

    def test_deleting_the_agent(self):
        from shared.utils.agent_cleanup import delete_agent_rows
        session = _db()
        removed = delete_agent_rows(session, [ROOT])
        session.commit()
        session.close()
        self.assertEqual((removed["person_memories"], removed["memory_extractions"]), (5, 1))
        self.assertEqual(self._contents(), [])
        session = _db()
        try:
            self.assertIsNone(session.query(MemoryExtraction).filter_by(agent_name=ROOT).first())
        finally:
            session.close()

    def test_renaming_the_agent(self):
        from shared.utils.agent_cleanup import rename_agent_rows
        session = _db()
        session.query(AgentConfig).filter_by(name=ROOT).one().name = "md_renamed"
        session.flush()
        moved = rename_agent_rows(session, ROOT, "md_renamed")
        session.commit()
        session.close()
        self.assertEqual((moved["person_memories"], moved["memory_extractions"]), (4, 1))
        self.assertEqual(len(self._contents(workspace_id=1, agent="md_renamed")), 4)
        # The other workspace's are not this agent's
        self.assertEqual(self._contents(workspace_id=self.other, agent=ROOT), ["Elsewhere."])

    def test_moving_the_tree(self):
        from shared.utils.agent_move import move_tree
        session = _db()
        result = move_tree(session, ROOT, self.other_project, platform_admin=True, moved_by="md-admin")
        self.assertEqual(result["person_memories_moved"], 4)
        result = move_tree(session, ROOT, self.other_project, platform_admin=True, moved_by="md-admin", apply=True)
        self.assertFalse(result["blocked"])
        session.commit()
        session.close()
        self.assertEqual(self._contents(workspace_id=1), [])
        self.assertEqual(len(self._contents(workspace_id=self.other, agent=ROOT)), 5)
        session = _db()
        try:
            self.assertEqual({m.project_id for m in session.query(PersonMemory).filter_by(agent_name=ROOT)},
                             {self.other_project})
        finally:
            session.close()

    def test_moving_the_project(self):
        from shared.utils.agent_move import move_project
        session = _db()
        project = Project(name="md moved", workspace_id=1)
        session.add(project)
        session.flush()
        session.query(AgentConfig).filter(AgentConfig.name.in_([ROOT, CHILD])).update(
            {AgentConfig.project_id: project.id}, synchronize_session=False)
        session.query(WidgetApiKey).filter_by(api_key="wk_md").update({WidgetApiKey.project_id: project.id})
        session.commit()
        project_id = project.id
        result = move_project(session, project_id, self.other, platform_admin=True, moved_by="md-admin", apply=True)
        self.assertFalse(result["blocked"])
        session.commit()
        session.close()
        self.assertEqual(self._contents(workspace_id=1), [])
        self.assertEqual(len(self._contents(workspace_id=self.other, agent=ROOT)), 5)

    def test_deleting_a_user(self):
        session = _db()
        session.add(User(user_id="md-ana", roles='["user"]'))
        session.add(User(user_id="md-owner", roles='["user"]'))
        session.commit()
        session.close()
        from shared.utils.dashboard.dashboard_server import DashboardServer
        client = database_client.get_database_client()
        with patch("shared.utils.database_client.get_database_client", return_value=client):
            server = DashboardServer(FastAPI(), project_root=Path(__file__).resolve().parents[2])
        server.db_client = client
        self.assertTrue(server._delete_user("md-ana"))
        # In every workspace
        self.assertEqual(self._contents(), ["Fact 0 of app.", "Fact 0 of widget."])
        # The token owner: the people their tokens named
        self.assertTrue(server._delete_user("md-owner"))
        self.assertEqual(self._contents(), ["Fact 0 of widget."])

    def test_deleting_a_widget_key(self):
        from server.widget_routes import dashboard_widget_router
        app = FastAPI()
        app.include_router(dashboard_widget_router)
        as_caller(app, "md-admin", True)
        response = TestClient(app).delete(f"/dashboard/api/widget-keys/{self.key_id}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("Fact 0 of widget.", self._contents())
        self.assertEqual(len(self._contents()), 4)

    def test_closing_a_workspace(self):
        from server import platform_workspace_routes
        session = _db()
        session.query(AgentConfig).filter_by(name="md_elsewhere").delete()
        session.query(Project).filter_by(id=self.other_project).delete()
        session.commit()
        session.close()
        app = FastAPI()
        app.include_router(platform_workspace_routes.router)
        as_caller(app, "md-admin", True)
        response = TestClient(app).post(f"/dashboard/api/platform/workspaces/{self.other}/close")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._contents(workspace_id=self.other), [])
        self.assertEqual(len(self._contents(workspace_id=1)), 4)

    def test_the_nightly_cleanup_leaves_them(self):
        from shared.utils.user_cleanup import cleanup_inactive_users
        session = _db()
        session.add(User(user_id=f"widget_{self.key_id}_v1", roles='["widget"]',
                         created_at=NOW - timedelta(days=10)))
        session.add(User(user_id="md-ana", roles='["user"]', created_at=NOW - timedelta(days=10)))
        session.commit()
        session.close()
        cleanup_inactive_users(ttl_days=5)
        session = _db()
        try:
            self.assertIsNone(session.query(User).filter_by(user_id="md-ana").first())
        finally:
            session.close()
        self.assertEqual(len(self._contents()), 5)


class TestOwnRoutes(_Memories):

    def _client(self, user_id="md-ana", workspace_id=1):
        from server.client_routes import router as client_router
        from server.widget_routes import router as widget_router
        app = FastAPI()
        app.include_router(client_router)
        app.include_router(widget_router)
        as_caller(app, user_id, False, workspace_id)
        return TestClient(app)

    def _audits(self):
        session = _db()
        try:
            return [(a.actor, a.resource_id, json.loads(a.details) if isinstance(a.details, str) else a.details)
                    for a in session.query(AuditLog).filter(AuditLog.action == "person_memory.delete",
                                                            AuditLog.resource_id.like("md_%")).order_by(AuditLog.id)]
        finally:
            session.close()

    def test_mine(self):
        body = self._client().get("/api/client/memories").json()
        self.assertEqual([m["content"] for m in body["memories"]], ["Fact 0 of user.", "Fact 1 of user."])
        self.assertEqual(set(body["memories"][0]), {"id", "agent", "kind", "content", "created_at", "updated_at", "expires_at"})
        self.assertEqual(body["memories"][0]["agent"], ROOT)
        self.assertTrue(body["memories"][0]["expires_at"].endswith("+00:00"))
        # In the other workspace, that one's
        other = self._client(workspace_id=self.other).get("/api/client/memories").json()
        self.assertEqual([m["content"] for m in other["memories"]], ["Elsewhere."])
        # Someone with none
        self.assertEqual(self._client("md-nobody").get("/api/client/memories").json(), {"memories": []})

    def test_of_one_agent(self):
        client = self._client()
        self.assertEqual(len(client.get("/api/client/memories", params={"agent": ROOT}).json()["memories"]), 2)
        self.assertEqual(client.get("/api/client/memories", params={"agent": CHILD}).json(), {"memories": []})
        for agent in ("md_elsewhere", "md_missing"):
            self.assertEqual(client.get("/api/client/memories", params={"agent": agent}).status_code, 404, agent)
            self.assertEqual(client.delete("/api/client/memories", params={"agent": agent}).status_code, 404, agent)

    def test_the_person_an_app_names(self):
        client = self._client("md-owner")
        named = client.get("/api/client/memories", headers={"X-MATE-End-User": "42"}).json()
        self.assertEqual([m["content"] for m in named["memories"]], ["Fact 0 of app."])
        # The token's owner themselves, and another token's person of the same name
        self.assertEqual(client.get("/api/client/memories").json(), {"memories": []})
        self.assertEqual(self._client("md-someone").get(
            "/api/client/memories", headers={"X-MATE-End-User": "42"}).json(), {"memories": []})
        self.assertEqual(client.delete("/api/client/memories", headers={"X-MATE-End-User": "42"}).json(), {"deleted": 1})
        self.assertEqual(self._contents(workspace_id=1), ["Fact 0 of user.", "Fact 0 of widget.", "Fact 1 of user."])

    def test_forget_one(self):
        client = self._client()
        mine = client.get("/api/client/memories").json()["memories"][0]["id"]
        visitors = self._client(workspace_id=1).get(
            "/widget/api/memories", params={"user_id": "v1"}, headers={"X-Widget-Key": "wk_md"}).json()["memories"][0]["id"]
        self.assertEqual(client.delete(f"/api/client/memories/{visitors}").status_code, 404)
        self.assertEqual(client.delete(f"/api/client/memories/{mine}").json(), {"deleted": 1})
        self.assertEqual(client.delete(f"/api/client/memories/{mine}").status_code, 404)
        self.assertEqual(self._contents(workspace_id=1), ["Fact 0 of app.", "Fact 0 of widget.", "Fact 1 of user."])
        self.assertEqual(self._audits(), [("md-ana", ROOT, {"scope": "own", "person": self.ana, "deleted": 1,
                                                             "memory_id": mine})])

    def test_forget_all(self):
        self.assertEqual(self._client().delete("/api/client/memories").json(), {"deleted": 2})
        self.assertEqual(self._contents(workspace_id=1), ["Fact 0 of app.", "Fact 0 of widget."])
        # The other workspace's stay
        self.assertEqual(self._contents(workspace_id=self.other), ["Elsewhere."])
        self.assertEqual(self._client().delete("/api/client/memories").json(), {"deleted": 0})
        self.assertEqual(self._audits(), [("md-ana", ROOT, {"scope": "own", "person": self.ana, "deleted": 2})])

    def test_a_widget_visitor(self):
        client = self._client()
        key = {"X-Widget-Key": "wk_md"}
        body = client.get("/widget/api/memories", params={"user_id": "v1"}, headers=key).json()
        self.assertEqual([(m["content"], m["agent"]) for m in body["memories"]], [("Fact 0 of widget.", ROOT)])
        for visitor in ("v2", "anonymous", " "):
            self.assertEqual(client.get("/widget/api/memories", params={"user_id": visitor}, headers=key).json(),
                             {"memories": []}, visitor)
        self.assertEqual(client.get("/widget/api/memories", params={"user_id": "v1"},
                                    headers={"X-Widget-Key": "wk_nope"}).status_code, 401)
        # Another person's memory under this visitor
        anas = client.get("/api/client/memories").json()["memories"][0]["id"]
        self.assertEqual(client.delete(f"/widget/api/memories/{anas}", params={"user_id": "v1"}, headers=key).status_code, 404)
        self.assertEqual(client.delete("/widget/api/memories", params={"user_id": "anonymous"}, headers=key).json(),
                         {"deleted": 0})
        self.assertEqual(client.delete("/widget/api/memories", params={"user_id": "v1"}, headers=key).json(),
                         {"deleted": 1})
        self.assertEqual(self._contents(workspace_id=1), ["Fact 0 of app.", "Fact 0 of user.", "Fact 1 of user."])
        self.assertEqual(self._audits(), [(f"widget_{self.key_id}", ROOT,
                                           {"scope": "own", "person": self.visitor, "deleted": 1})])

    def test_a_widget_visitor_forgets_one(self):
        client = self._client()
        key = {"X-Widget-Key": "wk_md"}
        memory_id = client.get("/widget/api/memories", params={"user_id": "v1"}, headers=key).json()["memories"][0]["id"]
        self.assertEqual(client.delete(f"/widget/api/memories/{memory_id}", params={"user_id": "v2"},
                                       headers=key).status_code, 404)
        self.assertEqual(client.delete(f"/widget/api/memories/{memory_id}", params={"user_id": "v1"},
                                       headers=key).json(), {"deleted": 1})
        self.assertNotIn("Fact 0 of widget.", self._contents())


if __name__ == "__main__":
    unittest.main()
