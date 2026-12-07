#!/usr/bin/env python3
"""
Memory per person, settings (#555, 1.3): the agent page's editor writes tool_config.memory.

Saving refuses settings that don't validate. A new retention_days moves the expiry of the
agent's memories, by whatever path the agent is written: the agent page, a rollback to a
version, or the ORM directly (person_memory.retime_on_update).
"""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.test.request_context_helpers import as_caller
from shared.utils import database_client
from shared.utils.models import AgentConfig, AgentConfigVersion, PersonMemory, Project, Workspace
from shared.utils.person_memory import SETTINGS_KEY, retention_of, settings_errors

AGENT = "ms_support"
OTHER = "ms_other"
UPDATED = datetime(2026, 12, 1, 9, 30)
PERSON = "id:" + "a" * 32


def _db():
    return database_client.get_database_client().get_session()


class TestValidation(unittest.TestCase):

    def test_errors(self):
        for tool_config in (None, "{}", "not json", {"google_search": True},
                            {SETTINGS_KEY: {"retention_days": 30}},
                            json.dumps({SETTINGS_KEY: {"enabled": False, "remember": "diet"}})):
            self.assertEqual(settings_errors(tool_config), [], tool_config)
        self.assertEqual(settings_errors({SETTINGS_KEY: {"retention_days": 0}}),
                         ["memory: retention_days must be between 1 and 3650"])
        self.assertEqual(settings_errors({SETTINGS_KEY: True}), ["memory: Settings must be an object"])
        self.assertEqual(settings_errors({SETTINGS_KEY: {"remember": "x" * 1001}}),
                         ["memory: remember is at most 1000 characters"])

    def test_a_save_is_refused(self):
        from shared.utils.dashboard.dashboard_server import DashboardServer
        with self.assertRaises(HTTPException) as caught:
            DashboardServer._refuse_bad_memory_settings(
                {"tool_config": json.dumps({SETTINGS_KEY: {"retention_days": 9999}})})
        self.assertEqual(caught.exception.status_code, 400)
        DashboardServer._refuse_bad_memory_settings({"tool_config": ""})

    def test_retention_on_or_off(self):
        self.assertEqual(retention_of({SETTINGS_KEY: {"enabled": False, "retention_days": 7}}), 7)
        self.assertEqual(retention_of(json.dumps({SETTINGS_KEY: {}})), 180)
        for tool_config in ("{}", None, "not json", {SETTINGS_KEY: {"retention_days": -1}}):
            self.assertIsNone(retention_of(tool_config), tool_config)


class _Memories(unittest.TestCase):
    """The agent, with 180 days, and memories of it, of another agent and in another workspace."""

    def setUp(self):
        self._clean()
        self.addCleanup(self._clean)
        session = _db()
        workspace = Workspace(name="ms other", slug="ms-other")
        session.add(workspace)
        session.flush()
        project = Project(name="ms other", workspace_id=workspace.id)
        session.add(project)
        session.flush()
        self.workspace_id = workspace.id
        agent = AgentConfig(name=AGENT, type="llm", model_name="openai/m", project_id=1,
                            description="Helps.", instruction="Help.",
                            tool_config=json.dumps({"google_search": True, SETTINGS_KEY: {"retention_days": 180}}))
        session.add(agent)
        session.add(AgentConfig(name=OTHER, type="llm", model_name="openai/m", project_id=1,
                                tool_config=json.dumps({SETTINGS_KEY: {"retention_days": 180}})))
        session.flush()
        self.agent_id = agent.id
        for name, workspace_id, offset in ((AGENT, 1, 0), (AGENT, 1, 3), (OTHER, 1, 0),
                                           (AGENT, workspace.id, 0)):
            updated = UPDATED - timedelta(days=offset)
            session.add(PersonMemory(workspace_id=workspace_id, project_id=None, agent_name=name,
                                     person=PERSON, via="user", content=f"Fact {offset}.",
                                     created_at=updated, updated_at=updated,
                                     expires_at=updated + timedelta(days=180)))
        session.commit()
        session.close()

    def _clean(self):
        session = _db()
        session.query(PersonMemory).filter(PersonMemory.agent_name.like("ms_%")).delete(synchronize_session=False)
        ids = [a.id for a in session.query(AgentConfig).filter(AgentConfig.name.like("ms_%"))]
        if ids:
            session.query(AgentConfigVersion).filter(AgentConfigVersion.agent_config_id.in_(ids)).delete(
                synchronize_session=False)
        session.query(AgentConfig).filter(AgentConfig.name.like("ms_%")).delete(synchronize_session=False)
        workspaces = [w.id for w in session.query(Workspace).filter(Workspace.slug == "ms-other")]
        if workspaces:
            session.query(Project).filter(Project.workspace_id.in_(workspaces)).delete(synchronize_session=False)
            session.query(Workspace).filter(Workspace.id.in_(workspaces)).delete(synchronize_session=False)
        session.commit()
        session.close()

    def _set(self, tool_config, **columns):
        session = _db()
        agent = session.query(AgentConfig).filter_by(id=self.agent_id).one()
        agent.tool_config = json.dumps(tool_config) if tool_config is not None else None
        for key, value in columns.items():
            setattr(agent, key, value)
        session.commit()
        session.close()

    def _lifetimes(self):
        """Days from updated_at to expires_at: this agent's in workspace 1, the others'."""
        session = _db()
        try:
            rows = session.query(PersonMemory).filter(PersonMemory.agent_name.like("ms_%")).all()
            days = lambda m: (m.expires_at - m.updated_at).days
            ours = sorted(days(m) for m in rows if m.workspace_id == 1 and m.agent_name != OTHER)
            others = sorted(days(m) for m in rows if m.workspace_id != 1 or m.agent_name == OTHER)
            return ours, others
        finally:
            session.close()


class TestRetime(_Memories):

    def test_a_new_retention_moves_the_expiry(self):
        self._set({"google_search": True, SETTINGS_KEY: {"retention_days": 30}})
        self.assertEqual(self._lifetimes(), ([30, 30], [180, 180]))

    def test_from_when_each_was_updated(self):
        self._set({SETTINGS_KEY: {"retention_days": 30}})
        session = _db()
        try:
            expiries = sorted(m.expires_at for m in session.query(PersonMemory).filter_by(
                agent_name=AGENT, workspace_id=1))
        finally:
            session.close()
        self.assertEqual(expiries, [UPDATED - timedelta(days=3) + timedelta(days=30),
                                    UPDATED + timedelta(days=30)])

    def test_turned_off_still_counts(self):
        self._set({SETTINGS_KEY: {"enabled": False, "retention_days": 7}})
        self.assertEqual(self._lifetimes(), ([7, 7], [180, 180]))

    def test_left_alone(self):
        # Another tool changed, the same retention said explicitly, then no settings at all
        for tool_config in ({"google_search": False, SETTINGS_KEY: {"retention_days": 180}},
                            {SETTINGS_KEY: {}}, {"google_search": True}, None,
                            {SETTINGS_KEY: {"retention_days": 0}}):
            self._set(tool_config)
            self.assertEqual(self._lifetimes(), ([180, 180], [180, 180]), tool_config)

    def test_other_columns_leave_it_alone(self):
        self._set({"google_search": True, SETTINGS_KEY: {"retention_days": 180}}, instruction="Help more.")
        session = _db()
        session.query(PersonMemory).filter_by(agent_name=AGENT).update(
            {PersonMemory.expires_at: UPDATED + timedelta(days=1)}, synchronize_session=False)
        session.commit()
        session.close()
        session = _db()
        session.query(AgentConfig).filter_by(id=self.agent_id).one().instruction = "Help again."
        session.commit()
        session.close()
        self.assertEqual(self._lifetimes()[0], [1, 4])

    def test_a_rename_in_the_same_save(self):
        self._set({SETTINGS_KEY: {"retention_days": 60}}, name="ms_renamed")
        self.assertEqual(self._lifetimes(), ([60, 60], [180, 180]))


class TestOnTheDashboard(_Memories):
    """The agent page's Save (PUT /dashboard/api/agents/<id>) and a rollback to a version."""

    def setUp(self):
        super().setUp()
        from shared.utils.dashboard.dashboard_server import DashboardServer
        app = FastAPI()
        client = database_client.get_database_client()
        with patch("shared.utils.database_client.get_database_client", return_value=client):
            self.server = DashboardServer(app, project_root=Path(__file__).resolve().parents[2])
        self.server.db_client = client
        as_caller(app, "admin", True)
        self.client = TestClient(app)
        # No agent server to reload
        reload = patch("httpx.AsyncClient.post", side_effect=OSError("no agent server"))
        reload.start()
        self.addCleanup(reload.stop)

    def _save(self, settings):
        tool_config = {"google_search": True, SETTINGS_KEY: settings}
        return self.client.put(f"/dashboard/api/agents/{self.agent_id}", data={
            "name": AGENT, "type": "llm", "project_id": "1", "model_name": "openai/m",
            "description": "Helps.", "instruction": "Help.", "tool_config": json.dumps(tool_config)})

    def test_save(self):
        response = self._save({"enabled": True, "remember": "Diet.", "retention_days": 45})
        self.assertEqual(response.status_code, 200, response.text)
        session = _db()
        try:
            stored = json.loads(session.query(AgentConfig).filter_by(id=self.agent_id).one().tool_config)
        finally:
            session.close()
        self.assertEqual(stored[SETTINGS_KEY], {"enabled": True, "remember": "Diet.", "retention_days": 45})
        self.assertEqual(self._lifetimes(), ([45, 45], [180, 180]))

    def test_refused(self):
        response = self._save({"retention_days": 5000})
        self.assertEqual(response.status_code, 400)
        self.assertIn("retention_days", response.json()["detail"])
        self.assertEqual(self._lifetimes(), ([180, 180], [180, 180]))

    def test_a_rollback(self):
        self.assertEqual(self._save({"retention_days": 45}).status_code, 200)
        self.assertEqual(self._save({"retention_days": 10}).status_code, 200)
        self.assertEqual(self._lifetimes()[0], [10, 10])
        versions = self.server._get_agent_versions(self.agent_id)
        first = next(v for v in versions
                     if json.loads(v["config_snapshot"]["tool_config"])[SETTINGS_KEY]["retention_days"] == 45)
        self.assertIsNotNone(self.server._rollback_agent_config(self.agent_id, first["id"]))
        self.assertEqual(self._lifetimes(), ([45, 45], [180, 180]))


if __name__ == "__main__":
    unittest.main()
