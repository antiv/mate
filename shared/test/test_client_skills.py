#!/usr/bin/env python3
"""
An agent's skills for a client's /skill (#587, 3.2; antiv/mate_workroom#9):
GET /api/client/skills and the skills feature of GET /api/client/info.
"""

import json
import unittest

from shared.test.test_client_contract import AGENT, _DesktopClient
from shared.utils import database_client
from shared.utils.models import AgentConfig, Skill

OTHER_WORKSPACE = 2


class TestClientSkills(_DesktopClient):

    def setUp(self):
        super().setUp()
        session = database_client.get_database_client().get_session()
        session.query(Skill).filter(Skill.name.like("cs-%")).delete(synchronize_session=False)
        for workspace_id, name, description in ((1, "cs-replies", "Support replies."),
                                                (1, "cs-pdf", "Reads PDFs."),
                                                (1, "cs-unused", "No agent names it."),
                                                (OTHER_WORKSPACE, "cs-theirs", "Another workspace's.")):
            session.add(Skill(workspace_id=workspace_id, name=name, description=description,
                              skill_md=f"---\nname: {name}\ndescription: {description}\n---\nDo it."))
        session.query(AgentConfig).filter_by(name=AGENT).update({"tool_config": json.dumps(
            {"skills": ["cs-pdf", "cs-missing", "cs-theirs", "cs-replies"]})})
        session.commit()
        session.close()
        self.addCleanup(self._clean)

    def _clean(self):
        session = database_client.get_database_client().get_session()
        session.query(Skill).filter(Skill.name.like("cs-%")).delete(synchronize_session=False)
        session.commit()
        session.close()

    def test_the_agents_skills_in_its_order(self):
        resp = self.client.get(f"/api/client/skills?agent={AGENT}", headers=self._headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        # A name the workspace has no skill of is left out, another workspace's too
        self.assertEqual(resp.json(), {"agent": AGENT, "skills": [
            {"name": "cs-pdf", "description": "Reads PDFs."},
            {"name": "cs-replies", "description": "Support replies."}]})

    def test_an_agent_without_skills(self):
        session = database_client.get_database_client().get_session()
        session.query(AgentConfig).filter_by(name=AGENT).update({"tool_config": "{}"})
        session.commit()
        session.close()
        self.assertEqual(self.client.get(f"/api/client/skills?agent={AGENT}", headers=self._headers()).json(),
                         {"agent": AGENT, "skills": []})

    def test_an_agent_they_may_not_chat_with(self):
        self.assertEqual(self.client.get("/api/client/skills?agent=nope", headers=self._headers()).status_code, 404)
        self.assertEqual(self.client.get(f"/api/client/skills?agent={AGENT}",
                                         headers=self._headers("99")).status_code, 404)
        session = database_client.get_database_client().get_session()
        session.query(AgentConfig).filter_by(name=AGENT).update({"parent_agents": '["root"]'})
        session.commit()
        session.close()
        self.assertEqual(self.client.get(f"/api/client/skills?agent={AGENT}", headers=self._headers()).status_code, 404)

    def test_needs_a_sign_in_and_is_a_feature(self):
        self.assertEqual(self.client.get(f"/api/client/skills?agent={AGENT}").status_code, 401)
        self.assertIn("skills", self.client.get("/api/client/info").json()["features"])


if __name__ == "__main__":
    unittest.main()
