"""
Knowledge sources go with their agents and projects (#555, 2.5): a clone, a copy or a
move of a tree copies the sources its agents search, with their documents and
passages, and the agents' source_ids name the copies; a moved project takes its
sources along; an export and a template hold their settings, never a key or a
document, and an import makes them. A key never leaves its workspace.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import auth_server
from shared.test.test_cross_workspace import A, B, B_MARKER, B_ROOT, BOB, _MoveFixture, _signed_in
from shared.utils import knowledge_carry, knowledge_store, knowledge_sync
from shared.utils.models import (
    AgentConfig, AgentConfigVersion, Base, KnowledgeChunk, KnowledgeDocument, KnowledgeSource, Project, Workspace,
)

DRIVE_KEY = json.dumps({"type": "service_account", "client_email": "b@example.iam.gserviceaccount.com",
                        "private_key": f"-----BEGIN PRIVATE KEY-----{B_MARKER}"})
UPLOAD = f"{B_MARKER}-source"
DRIVE = f"{B_MARKER}-drive"


class TestRemapAndUse(unittest.TestCase):
    """remap and used_sources on their own."""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.session = sessionmaker(bind=engine)()
        self.addCleanup(self.session.close)
        self.session.add_all([KnowledgeSource(id=i, workspace_id=1, project_id=project, kind="upload", name=f"s{i}")
                              for i, project in ((1, 10), (2, 10), (3, 20))])
        self.session.flush()

    def _used(self, *tool_configs):
        return [s.id for s in knowledge_carry.used_sources(self.session, 10, tool_configs)]

    def test_the_sources_an_agent_searches(self):
        self.assertEqual(self._used(None, {"google_search": True}), [])
        self.assertEqual(self._used({"knowledge": True}), [1, 2])
        self.assertEqual(self._used(json.dumps({"knowledge": {"source_ids": [2]}})), [2])
        # Another project's source counts for nothing, as in a search
        self.assertEqual(self._used({"knowledge": {"source_ids": [3]}}), [])
        self.assertEqual(self._used({"knowledge": {"source_ids": [2]}}, {"knowledge": {}}), [1, 2])

    def test_remap_never_widens_to_every_source(self):
        # An empty list searches every source: an agent whose sources didn't come along
        # searches none (#555, 2.6)
        self.assertEqual(knowledge_carry.remap({"knowledge": {"source_ids": [1, 2]}}, {}), {"knowledge": False})
        self.assertEqual(knowledge_carry.remap({"knowledge": {"source_ids": [1, 2]}}, {2: 12}),
                         {"knowledge": {"source_ids": [12]}})
        self.assertEqual(knowledge_carry.remap({"knowledge": {"source_ids": []}}, {}),
                         {"knowledge": {"source_ids": []}})

    def test_remap_names_the_copies_and_keeps_the_type(self):
        as_text = json.dumps({"knowledge": {"source_ids": [1, 2, 9, True], "max_results": 3}, "x": 1})
        self.assertEqual(json.loads(knowledge_carry.remap(as_text, {1: 11, 2: 12})),
                         {"knowledge": {"source_ids": [11, 12], "max_results": 3}, "x": 1})
        self.assertEqual(knowledge_carry.remap({"knowledge": {"source_ids": [1]}}, {1: 11}),
                         {"knowledge": {"source_ids": [11]}})
        for unchanged in (None, "", {"knowledge": True}, json.dumps({"skills": ["a"]})):
            self.assertEqual(knowledge_carry.remap(unchanged, {1: 11}), unchanged)


class _KnowledgeInB(_MoveFixture):
    """B's root agent searches B's upload source (a document, a passage) and a Drive
    source with B's key; bob is an admin of both workspaces."""

    def setUp(self):
        super().setUp()
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        self.server = auth_server.dashboard_server
        patcher = patch.object(self.server, "project_root", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        # A site's first sync would start the browser
        self.start_sync = MagicMock()
        patcher = patch.object(knowledge_sync, "start_sync", self.start_sync)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(knowledge_sync, "outbound_refusal", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

        session = self.Session()
        self.upload_id = session.query(KnowledgeSource.id).filter_by(name=UPLOAD).scalar()
        drive = KnowledgeSource(workspace_id=B, project_id=self.ids["project_b"], kind="gdrive", name=DRIVE,
                                config=json.dumps({"folder_id": "folder123456"}),
                                credentials=json.dumps({"service_account_json": DRIVE_KEY}),
                                schedule="0 3 * * *", status="ok")
        session.add(drive)
        session.flush()
        self.drive_id = drive.id
        self.tool_config = {"knowledge": {"source_ids": [self.upload_id, self.drive_id], "max_results": 4}}
        session.query(AgentConfig).filter_by(name=B_ROOT).update({"tool_config": json.dumps(self.tool_config)})
        root_config = session.query(AgentConfig).filter_by(name=B_ROOT).one()
        version = session.query(AgentConfigVersion).filter_by(agent_config_id=root_config.id).one()
        version.set_snapshot({**version.get_snapshot(), "tool_config": json.dumps(self.tool_config)})
        session.commit()
        session.close()

    def _sources(self, project_id: int):
        session = self.Session()
        try:
            return {s.name: s for s in session.query(KnowledgeSource).filter_by(project_id=project_id)}
        finally:
            session.close()

    def _source_ids_of(self, agent_name: str):
        session = self.Session()
        try:
            config = session.query(AgentConfig.tool_config).filter_by(name=agent_name).scalar()
            entry = json.loads(config)["knowledge"]
            return entry["source_ids"] if isinstance(entry, dict) else entry
        finally:
            session.close()

    def _passages(self, source_id: int):
        session = self.Session()
        try:
            return [(c.workspace_id, c.project_id, c.content) for c in
                    session.query(KnowledgeChunk).filter_by(source_id=source_id)]
        finally:
            session.close()

    def _search(self, workspace_id: int, project_id: int):
        session = self.Session()
        try:
            return [r["source"] for r in knowledge_store.search(session, workspace_id, project_id, "shared words")]
        finally:
            session.close()

    def _assert_b_keeps_its_own(self):
        b = self._sources(self.ids["project_b"])
        self.assertEqual({s.id for s in b.values()}, {self.upload_id, self.drive_id})
        self.assertEqual(json.loads(b[DRIVE].credentials)["service_account_json"], DRIVE_KEY)
        self.assertEqual(self._search(B, self.ids["project_b"]), [UPLOAD])


class TestCopyCarriesKnowledge(_KnowledgeInB):

    def test_copy_to_workspace_copies_the_sources_without_the_key(self):
        response = self.bob.post(f"/dashboard/api/agents/{B_ROOT}/copy-to-workspace",
                                 json={"target_project_id": self.ids["project_a"], "suffix": "_a"})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["knowledge_sources_copied"], [UPLOAD, DRIVE])
        self.assertEqual(result["knowledge_to_enter"], [DRIVE])

        copies = self._sources(self.ids["project_a"])
        self.assertEqual(set(copies), {UPLOAD, DRIVE})
        self.assertTrue(all(s.workspace_id == A for s in copies.values()))
        self.assertEqual(self._source_ids_of(f"{B_ROOT}_a"), [copies[UPLOAD].id, copies[DRIVE].id])
        # The upload's passage is there, searched in A; the Drive copy waits for A's key
        self.assertEqual(self._passages(copies[UPLOAD].id), [(A, self.ids["project_a"], f"shared words {B_MARKER}")])
        self.assertEqual(self._search(A, self.ids["project_a"]), [UPLOAD])
        drive = copies[DRIVE]
        self.assertIsNone(drive.credentials)
        self.assertIsNone(drive.next_sync_at)
        self.assertEqual((drive.status, drive.error), ("error", knowledge_carry.NO_KEY))
        self._assert_b_keeps_its_own()

        # Entering A's key starts its schedule
        in_a = TestClient(auth_server.app, cookies=_signed_in(BOB, A))
        entered = in_a.put(f"/dashboard/api/knowledge/sources/{drive.id}",
                           json={"credentials": {"service_account_json": DRIVE_KEY}})
        self.assertEqual(entered.status_code, 200, entered.text)
        self.assertIsNotNone(entered.json()["next_sync_at"])

    def test_a_clone_to_another_project_keeps_the_key(self):
        session = self.Session()
        other = Project(name=f"{B_MARKER}-other", workspace_id=B)
        session.add(other)
        session.commit()
        other_id = other.id
        session.close()
        response = self.bob.post(f"/dashboard/api/agents/{B_ROOT}/clone",
                                 json={"target_project_id": other_id, "suffix": "_c"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["knowledge_to_enter"], [])
        copies = self._sources(other_id)
        self.assertEqual(json.loads(copies[DRIVE].credentials)["service_account_json"], DRIVE_KEY)
        self.assertEqual(self._source_ids_of(f"{B_ROOT}_c"), [copies[UPLOAD].id, copies[DRIVE].id])
        self._assert_b_keeps_its_own()

    def test_a_clone_into_its_own_project_copies_nothing(self):
        response = self.bob.post(f"/dashboard/api/agents/{B_ROOT}/clone",
                                 json={"target_project_id": self.ids["project_b"], "suffix": "_same"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["knowledge_sources_copied"], [])
        self.assertEqual(self._source_ids_of(f"{B_ROOT}_same"), [self.upload_id, self.drive_id])
        self.assertEqual(len(self._sources(self.ids["project_b"])), 2)

    def test_a_copy_that_doesnt_fit_is_refused_before_anything_is_made(self):
        with patch.object(knowledge_carry, "check_copy",
                          side_effect=knowledge_store.KnowledgeLimitError("too many")):
            response = self.bob.post(f"/dashboard/api/agents/{B_ROOT}/copy-to-workspace",
                                     json={"target_project_id": self.ids["project_a"], "suffix": "_a"})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("too many", response.text)
        self.assertEqual(self._sources(self.ids["project_a"]), {})


class TestMoveCarriesKnowledge(_KnowledgeInB):

    def test_a_moved_tree_takes_copies(self):
        url = f"/dashboard/api/agents/{B_ROOT}/move-to-workspace"
        preview = self.bob.get(url, params={"target_project_id": self.ids["project_a"]})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual((preview.json()["knowledge_sources_copied"], preview.json()["knowledge_to_enter"]),
                         ([UPLOAD, DRIVE], [DRIVE]))
        self.assertEqual(self._sources(self.ids["project_a"]), {})

        response = self.bob.post(url, json={"target_project_id": self.ids["project_a"]})
        self.assertEqual(response.status_code, 200, response.text)
        copies = self._sources(self.ids["project_a"])
        ids = [copies[UPLOAD].id, copies[DRIVE].id]
        self.assertEqual(self._source_ids_of(B_ROOT), ids)
        self.assertIsNone(copies[DRIVE].credentials)
        # A rollback to an earlier version names the copies too
        session = self.Session()
        try:
            root_id = session.query(AgentConfig.id).filter_by(name=B_ROOT).scalar()
            snapshot = session.query(AgentConfigVersion).filter_by(agent_config_id=root_id).one().get_snapshot()
        finally:
            session.close()
        self.assertEqual(json.loads(snapshot["tool_config"])["knowledge"]["source_ids"], ids)
        # B's other agents still search B's
        self._assert_b_keeps_its_own()

    def test_a_moved_project_takes_its_sources(self):
        url = f"/dashboard/api/projects/{self.ids['project_b']}/move-to-workspace"
        preview = self.bob.get(url, params={"target_workspace_id": A})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual((preview.json()["knowledge_sources_moved"], preview.json()["knowledge_to_enter"]),
                         ([DRIVE, UPLOAD], [DRIVE]))

        response = self.bob.post(url, json={"target_workspace_id": A})
        self.assertEqual(response.status_code, 200, response.text)
        target = response.json()["target_project_id"]
        moved = self._sources(target)
        # The same sources, so the agents' source_ids stay right
        self.assertEqual({s.id for s in moved.values()}, {self.upload_id, self.drive_id})
        self.assertEqual(self._source_ids_of(B_ROOT), [self.upload_id, self.drive_id])
        self.assertTrue(all(s.workspace_id == A for s in moved.values()))
        self.assertIsNone(moved[DRIVE].credentials)
        self.assertEqual(moved[DRIVE].status, "error")
        self.assertEqual(self._passages(self.upload_id), [(A, target, f"shared words {B_MARKER}")])
        session = self.Session()
        try:
            self.assertEqual({(d.workspace_id, d.project_id) for d in session.query(KnowledgeDocument)},
                             {(A, target)})
        finally:
            session.close()
        self.assertEqual(self._search(A, target), [UPLOAD])
        self.assertEqual(self._search(B, self.ids["project_b"]), [])

    def test_a_source_that_is_syncing_holds_the_project_back(self):
        session = self.Session()
        session.query(KnowledgeSource).filter_by(id=self.upload_id).update(
            {"status": "syncing", "sync_started_at": knowledge_sync._now()})
        session.commit()
        session.close()
        response = self.bob.post(f"/dashboard/api/projects/{self.ids['project_b']}/move-to-workspace",
                                 json={"target_workspace_id": A})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn(f"{UPLOAD} is syncing", response.text)
        self.assertEqual(self._sources(self.ids["project_b"])[UPLOAD].workspace_id, B)


class TestExportImportAndTemplates(_KnowledgeInB):

    def setUp(self):
        super().setUp()
        # The agent server isn't there: the reloads fail fast
        patcher = patch.object(httpx, "Client", MagicMock(side_effect=httpx.ConnectError("no agent server")))
        patcher.start()
        self.addCleanup(patcher.stop)
        session = self.Session()
        site = KnowledgeSource(workspace_id=B, project_id=self.ids["project_b"], kind="site", name=f"{B_MARKER}-site",
                               config=json.dumps({"url": "https://docs.example.com/", "max_pages": 5}))
        session.add(site)
        session.flush()
        self.site_id = site.id
        self.tool_config["knowledge"]["source_ids"].append(site.id)
        session.query(AgentConfig).filter_by(name=B_ROOT).update({"tool_config": json.dumps(self.tool_config)})
        session.commit()
        session.close()

    def _export_of_b(self):
        data = self.server._export_agent_configs(root_agent=B_ROOT, workspace_id=B)
        renamed = B_MARKER.replace("-", "_")
        for agent in data["agents"]:
            agent["name"] = agent["name"].replace(renamed, "imported")
            agent.pop("project_id", None)
            agent["parent_agents"] = [p.replace(renamed, "imported") for p in agent.get("parent_agents") or []]
        return data

    def test_an_export_holds_the_settings_and_never_a_key(self):
        data = self.server._export_agent_configs(root_agent=B_ROOT, workspace_id=B)
        self.assertEqual([(s["id"], s["kind"]) for s in data["knowledge_sources"]],
                         [(self.upload_id, "upload"), (self.drive_id, "gdrive"), (self.site_id, "site")])
        self.assertEqual(data["knowledge_sources"][1]["config"], {"folder_id": "folder123456"})
        self.assertNotIn("PRIVATE KEY", json.dumps(data))
        self.assertNotIn("shared words", json.dumps(data))

    def test_an_import_makes_the_sources_once(self):
        data = self._export_of_b()
        for source in data["knowledge_sources"]:
            source.pop("project_id")
        result = self.server._import_agent_configs(data, workspace_id=A, changed_by=BOB)
        self.assertGreater(result["imported_count"], 0, result)
        made = self._sources(self.ids["project_a"])
        self.assertEqual(result["knowledge_sources_made"], [UPLOAD, DRIVE, f"{B_MARKER}-site"])
        self.assertEqual(self._source_ids_of("imported_root"),
                         [made[UPLOAD].id, made[DRIVE].id, made[f"{B_MARKER}-site"].id])
        # No document comes along; the site starts its first sync, the others wait
        self.assertEqual(self._passages(made[UPLOAD].id), [])
        self.start_sync.assert_called_once_with(made[f"{B_MARKER}-site"].id)
        self.assertIsNone(made[DRIVE].credentials)
        self.assertEqual(len(result["knowledge_notes"]), 2)

        again = self.server._import_agent_configs(data, overwrite=True, workspace_id=A, changed_by=BOB)
        self.assertNotIn("knowledge_sources_made", again)
        self.assertEqual(len(self._sources(self.ids["project_a"])), 3)
        self.assertEqual(self._source_ids_of("imported_root"),
                         [made[UPLOAD].id, made[DRIVE].id, made[f"{B_MARKER}-site"].id])

    def test_a_template_made_of_agents_holds_their_sources(self):
        save = MagicMock(return_value="tpl-b.json")
        with patch.object(self.server.template_service, "save_template", save):
            result = self.server._create_template_from_agents(
                project_id=self.ids["project_b"], root_agent=B_ROOT, template_id="tpl-b", template_name="B")
        self.assertTrue(result.get("success"), result)
        template = save.call_args.args[1]
        self.assertEqual([s["name"] for s in template["knowledge_sources"]], [UPLOAD, DRIVE, f"{B_MARKER}-site"])
        self.assertTrue(all("project_id" not in s for s in template["knowledge_sources"]))
        self.assertNotIn("PRIVATE KEY", json.dumps(template))

    def _template(self, sources):
        return {"template_meta": {"id": "tpl-kb", "version": "1.0", "root_agent": "helper", "agent_prefix": "helper"},
                "agents": [{"name": "helper", "type": "llm", "model_name": "m", "instruction": "Help.",
                            "tool_config": json.dumps({"knowledge": {"source_ids": [s["id"] for s in sources]}})}],
                "knowledge_sources": sources}

    def test_a_template_makes_its_sources_and_a_sync_adds_new_ones(self):
        docs = {"id": 7, "kind": "site", "name": "Docs", "config": {"url": "{{SITE}}"}, "schedule": "0 4 * * *"}
        template = self._template([docs])
        result = self.server._import_template(template_dict=template, template_id="tpl-kb", project_name="kb",
                                              changed_by=BOB, workspace_id=A, platform_admin=False,
                                              substitutions={"SITE": "https://help.example.com/"})
        self.assertNotIn("error", result, result)
        project_id = result["project_id"]
        made = self._sources(project_id)
        self.assertEqual(result["knowledge_sources_made"], ["Docs"])
        self.assertEqual(json.loads(made["Docs"].config)["url"], "https://help.example.com/")
        self.assertIsNotNone(made["Docs"].next_sync_at)
        self.assertEqual(self._source_ids_of("kb"), [made["Docs"].id])
        # The template service's own template is left as it was
        self.assertEqual(json.loads(template["agents"][0]["tool_config"])["knowledge"]["source_ids"], [7])

        newer = self._template([dict(docs, config={"url": "https://help.example.com/"}),
                                {"id": 8, "kind": "upload", "name": "Manuals"}])
        newer["template_meta"]["version"] = "1.1"
        with patch.object(self.server.template_service, "get_template", return_value=newer):
            status = self.server._get_template_sync_status(project_id)
            synced = self.server._sync_template(project_id, changed_by=BOB, platform_admin=False)
        self.assertNotIn("error", status, status)
        self.assertNotIn("error", synced, synced)
        self.assertEqual(synced["knowledge_sources_added"], ["Manuals"])
        self.assertEqual(synced["knowledge_notes"], ["Knowledge source Manuals: upload its files on the Knowledge page"])
        made = self._sources(project_id)
        self.assertEqual(self._source_ids_of("kb"), [made["Docs"].id, made["Manuals"].id])

    def test_a_template_source_that_breaks_the_rules_is_skipped(self):
        bad = [{"id": 1, "kind": "ftp", "name": "Old"}, {"id": 2, "kind": "site", "name": "Bad", "config": {}},
               {"id": 3, "kind": "upload", "name": " "}]
        result = self.server._import_template(template_dict=self._template(bad), project_name="kb2",
                                              changed_by=BOB, workspace_id=A, platform_admin=False)
        self.assertNotIn("error", result, result)
        self.assertEqual(result["knowledge_sources_made"], [])
        self.assertEqual(len(result["knowledge_notes"]), 3)
        self.assertEqual(self._sources(result["project_id"]), {})
        # None of the agent's sources was made: its Knowledge is off, not every source (2.6)
        self.assertIs(self._source_ids_of("kb2"), False)


if __name__ == "__main__":
    unittest.main()
