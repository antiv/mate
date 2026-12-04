"""
Skills go with their agents (#498, Agent Skills 6.2): an export, a template and a
standalone build hold the skills their agents name, and an import, a copy or a move
into another workspace adds those it lacks. A skill the target has stays as it is.
"""

import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from shared.test.test_cross_workspace import A, B, B_MARKER, B_ROOT, BOB, _MoveFixture
from shared.utils import skills
from shared.utils.models import AgentConfig, AuditLog, Base, Project, Skill, SkillVersion, Workspace

NAME = f"{B_MARKER}-skill"


def _skill_md(name: str, text: str = "Do it.") -> str:
    return f"---\nname: {name}\ndescription: What {name} does.\n---\n{text}"


def _bundled(name: str, text: str = "Do it.", files=None):
    return {"name": name, "skill_md": _skill_md(name, text), "files": files or {}}


class TestCarry(unittest.TestCase):
    """skills.carry and carry_between on their own."""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.session = sessionmaker(bind=engine)()
        self.addCleanup(self.session.close)
        # Workspace 1, Default, comes with the tables
        self.session.add(Workspace(id=2, name="two", slug="two"))
        self.session.flush()
        skills.create_skill(self.session, 1, _skill_md("pdf-tools"), {"references/forms.md": "Forms."}, "alice")
        skills.create_skill(self.session, 2, _skill_md("tone", "Be brief."), {}, "bob")

    def _names(self, workspace_id: int):
        return sorted(n for (n,) in self.session.query(Skill.name).filter_by(workspace_id=workspace_id))

    def test_each_name_is_added_same_kept_or_refused(self):
        bundled = [_bundled("pdf-tools", files={"references/forms.md": "Forms."}),
                   _bundled("tone", "Be long."), _bundled("new-one"),
                   {"name": "broken", "skill_md": "no frontmatter", "files": {}}, "not a dict"]
        carried = skills.carry(self.session, 2, bundled, "carol")
        self.session.commit()
        self.assertEqual(carried["added"], ["pdf-tools", "new-one"])
        self.assertEqual(carried["kept"], ["tone"])
        self.assertEqual(carried["same"], [])
        self.assertEqual(carried["refused"], ["broken", "?"])
        self.assertEqual(sorted(carried["added_ids"]), ["new-one", "pdf-tools"])
        # The target's own skill stays as it was
        tone = self.session.query(Skill).filter_by(workspace_id=2, name="tone").one()
        self.assertIn("Be brief.", tone.skill_md)
        added = self.session.get(Skill, carried["added_ids"]["pdf-tools"])
        self.assertEqual((added.workspace_id, added.version, added.created_by), (2, 1, "carol"))
        self.assertEqual(json.loads(added.files), {"references/forms.md": "Forms."})
        self.assertEqual(self.session.query(SkillVersion).filter_by(skill_id=added.id).count(), 1)

        # Carried again, the same text is the same
        again = skills.carry(self.session, 2, bundled[:3], "carol")
        self.assertEqual((again["added"], again["same"], again["kept"]), ([], ["pdf-tools", "new-one"], ["tone"]))

    def test_without_apply_nothing_is_written(self):
        carried = skills.carry(self.session, 2, [_bundled("new-one")], "carol", apply=False)
        self.assertEqual((carried["added"], carried["added_ids"]), (["new-one"], {}))
        self.assertEqual(self._names(2), ["tone"])

    def test_a_name_twice_in_a_bundle_is_added_once(self):
        carried = skills.carry(self.session, 2, [_bundled("new-one"), _bundled("new-one", "Other.")], "carol")
        self.assertEqual(carried["added"], ["new-one"])
        self.assertEqual(self._names(2), ["new-one", "tone"])

    def test_between_workspaces_with_the_names_the_source_lacks(self):
        configs = [json.dumps({"skills": ["pdf-tools", "gone"]}), {"skills": ["pdf-tools"]}, None]
        carried = skills.carry_between(self.session, 1, 2, configs, "carol")
        self.assertEqual((carried["added"], carried["missing"]), (["pdf-tools"], ["gone"]))
        notes = skills.carried_notes(carried)
        self.assertEqual(len(notes), 1)
        self.assertIn("gone", notes[0])
        # Agents that name no skill carry nothing
        self.assertIsNone(skills.carry_between(self.session, 1, 2, [None, {"skills": []}], "carol"))

    def test_bundle_holds_the_named_skills_whole(self):
        bundled = skills.bundle(self.session, 1, [{"skills": ["pdf-tools", "gone"]}])
        self.assertEqual(bundled, [{"name": "pdf-tools", "skill_md": _skill_md("pdf-tools"),
                                    "files": {"references/forms.md": "Forms."}}])
        self.assertEqual(skills.bundle(self.session, None, [{"skills": ["pdf-tools"]}]), [])


class _SkillsInB(_MoveFixture):
    """B's root agent names B's skill and one B doesn't have; bob is an admin of both."""

    def setUp(self):
        super().setUp()
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        import auth_server
        self.server = auth_server.dashboard_server
        patcher = patch.object(self.server, "project_root", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        session = self.Session()
        session.query(AgentConfig).filter_by(name=B_ROOT).update(
            {"tool_config": json.dumps({"skills": [NAME, "gone"]})})
        session.commit()
        session.close()

    def _skills_of(self, workspace_id: int):
        session = self.Session()
        try:
            return {row.name: row.skill_md for row in session.query(Skill).filter_by(workspace_id=workspace_id)}
        finally:
            session.close()

    def _created_in(self, workspace_id: int):
        session = self.Session()
        try:
            return [json.loads(entry.details) for entry in session.query(AuditLog).filter_by(
                action="skill.create", workspace_id=workspace_id)]
        finally:
            session.close()

    def _own_skill_in_a(self, text: str) -> None:
        session = self.Session()
        session.add(Skill(workspace_id=A, name=NAME, description="A's own", skill_md=_skill_md(NAME, text),
                          files="{}", version=1))
        session.commit()
        session.close()


class TestCopyCarriesSkills(_SkillsInB):

    def _copy(self, suffix: str):
        response = self.bob.post(f"/dashboard/api/agents/{B_ROOT}/copy-to-workspace",
                                 json={"target_project_id": self.ids["project_a"], "suffix": suffix})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_the_target_gets_the_skills_it_lacks(self):
        result = self._copy("_a")
        self.assertEqual(result["skills"]["added"], [NAME])
        self.assertEqual(result["skills"]["missing"], ["gone"])
        self.assertNotIn("added_ids", result["skills"])
        self.assertTrue(any("gone" in note for note in result["notes"]))
        self.assertIn(NAME, self._skills_of(A))
        self.assertEqual(self._created_in(A), [{"name": NAME, "version": 1, "how": "copied with its agents"}])

        # A second copy finds the same skill there
        again = self._copy("_b")
        self.assertEqual((again["skills"]["added"], again["skills"]["same"]), ([], [NAME]))
        self.assertEqual(len(self._created_in(A)), 1)

    def test_a_skill_of_the_target_stays_its_own(self):
        self._own_skill_in_a("A's way.")
        result = self._copy("_a")
        self.assertEqual(result["skills"]["kept"], [NAME])
        self.assertTrue(any("its own skill" in note for note in result["notes"]))
        self.assertIn("A's way.", self._skills_of(A)[NAME])
        self.assertEqual(self._created_in(A), [])


class TestMoveCarriesSkills(_SkillsInB):

    def test_the_preview_tells_and_the_move_adds(self):
        url = f"/dashboard/api/agents/{B_ROOT}/move-to-workspace"
        preview = self.bob.get(url, params={"target_project_id": self.ids["project_a"]})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["skills"]["added"], [NAME])
        self.assertNotIn("added_ids", preview.json()["skills"])
        self.assertTrue(any("gone" in note for note in preview.json()["notes"]))
        self.assertNotIn(NAME, self._skills_of(A))

        response = self.bob.post(url, json={"target_project_id": self.ids["project_a"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["skills"]["added"], [NAME])
        self.assertNotIn("added_ids", response.json()["skills"])
        self.assertIn(NAME, self._skills_of(A))
        # B keeps its skill: other agents of B may use it
        self.assertIn(NAME, self._skills_of(B))
        self.assertEqual(self._created_in(A), [{"name": NAME, "version": 1, "how": f"moved with {B_ROOT}"}])

    def test_a_moved_project_brings_its_agents_skills(self):
        self._own_skill_in_a("A's way.")
        response = self.bob.post(f"/dashboard/api/projects/{self.ids['project_b']}/move-to-workspace",
                                 json={"target_workspace_id": A})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["skills"]["kept"], [NAME])
        self.assertIn("A's way.", self._skills_of(A)[NAME])


class TestExportImportAndTemplates(_SkillsInB):

    def setUp(self):
        super().setUp()
        # The agent server isn't there: the reloads fail fast
        patcher = patch.object(httpx, "Client", MagicMock(side_effect=httpx.ConnectError("no agent server")))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _export_of_b(self):
        data = self.server._export_agent_configs(root_agent=B_ROOT, workspace_id=B)
        self.assertEqual([item["name"] for item in data["skills"]], [NAME])
        # Under other names: another workspace's agent names are refused
        for agent in data["agents"]:
            agent["name"] = agent["name"].replace(B_MARKER.replace("-", "_"), "imported")
            agent.pop("project_id", None)
            agent["parent_agents"] = [p.replace(B_MARKER.replace("-", "_"), "imported")
                                      for p in agent.get("parent_agents") or []]
        return data

    def test_an_import_adds_the_files_skills(self):
        result = self.server._import_agent_configs(self._export_of_b(), workspace_id=A, changed_by=BOB)
        self.assertGreater(result["imported_count"], 0, result)
        self.assertEqual(result["skills"]["added"], [NAME])
        self.assertEqual(result["skills"]["missing"], ["gone"])
        self.assertIn(NAME, self._skills_of(A))
        self.assertEqual(self._created_in(A), [{"name": NAME, "version": 1, "how": "imported"}])

        # Imported again, A's skill is the same one
        again = self.server._import_agent_configs(self._export_of_b(), overwrite=True, workspace_id=A,
                                                  changed_by=BOB)
        self.assertEqual((again["skills"]["added"], again["skills"]["same"]), ([], [NAME]))

    def test_an_import_without_the_skills_says_which_are_missing(self):
        data = self._export_of_b()
        del data["skills"]
        result = self.server._import_agent_configs(data, workspace_id=A, changed_by=BOB)
        self.assertEqual(result["skills"]["missing"], [NAME, "gone"])
        self.assertEqual(len(result["skills"]["notes"]), 1)
        self.assertNotIn(NAME, self._skills_of(A))

    def test_a_template_brings_its_skills(self):
        template = {"template_meta": {"id": "tpl-skills", "version": "1.0", "root_agent": "helper",
                                      "agent_prefix": "helper"},
                    "agents": [{"name": "helper", "type": "llm", "model_name": "m", "instruction": "Help.",
                                "tool_config": json.dumps({"skills": ["tidy"]})}],
                    "skills": [_bundled("tidy")]}
        result = self.server._import_template(template_dict=template, project_name="tpl", changed_by=BOB,
                                              workspace_id=A, platform_admin=False)
        self.assertNotIn("error", result, result)
        self.assertEqual(result["skills"]["added"], ["tidy"])
        self.assertIn("tidy", self._skills_of(A))

    def test_a_template_made_of_agents_holds_their_skills(self):
        save = MagicMock(return_value="tpl-b.json")
        with patch.object(self.server.template_service, "save_template", save):
            result = self.server._create_template_from_agents(
                project_id=self.ids["project_b"], root_agent=B_ROOT, template_id="tpl-b", template_name="B")
        self.assertTrue(result.get("success"), result)
        template = save.call_args.args[1]
        self.assertEqual([item["name"] for item in template["skills"]], [NAME])


class TestStandaloneBuild(unittest.TestCase):

    def test_the_database_holds_the_skills(self):
        import build_standalone_agent
        output = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, output, True)
        agents = [{"name": "helper", "type": "llm", "model_name": "gemini-2.5-flash",
                   "tool_config": json.dumps({"skills": ["tidy"]})}]
        db_path = build_standalone_agent.create_database(
            output, agents, skills=[_bundled("tidy"), {"name": "bad", "skill_md": "x", "files": {}}])
        connection = sqlite3.connect(db_path)
        self.addCleanup(connection.close)
        rows = connection.execute("SELECT s.name, s.workspace_id, p.workspace_id FROM skills s, projects p").fetchall()
        self.assertEqual(rows, [("tidy", 1, 1)])


if __name__ == "__main__":
    unittest.main()
