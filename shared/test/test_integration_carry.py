"""
Channel integrations go with their agents (#587, 2.4): an export, a template, Copy to
workspace, Move to workspace and Move project carry them as they carry agents, without
their keys. What arrives is switched off, and waits for its token on the Integrations
page.
"""

import json
import shutil
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient

import auth_server
from shared.test.test_cross_workspace import A, B, B_MARKER, B_ROOT, BOB, _MoveFixture, _signed_in
from shared.utils import integration_carry
from shared.utils.models import ChannelIntegration

TOKEN = f"123456:{B_MARKER}-bot-token"
SECRET = f"{B_MARKER}-app-secret"
VERIFY = f"{B_MARKER}-verify"


class _IntegrationsInB(_MoveFixture):
    """B's root agent is on Telegram and WhatsApp, with tokens and secrets."""

    def setUp(self):
        super().setUp()
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        self.server = auth_server.dashboard_server
        patcher = patch.object(self.server, "project_root", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The agent server isn't there: the reloads fail fast
        patcher = patch.object(httpx, "Client", MagicMock(side_effect=httpx.ConnectError("no agent server")))
        patcher.start()
        self.addCleanup(patcher.stop)
        session = self.Session()
        # The fixture's Slack integration of B's root has no label: these name theirs
        session.query(ChannelIntegration).filter_by(team_id="T_B").delete()
        telegram = ChannelIntegration(platform="telegram", project_id=self.ids["project_b"], agent_name=B_ROOT,
                                      label="Support bot", team_id="777", team_name="b_support_bot",
                                      bot_token=TOKEN, signing_secret=SECRET, is_active=True)
        whatsapp = ChannelIntegration(platform="whatsapp", project_id=self.ids["project_b"], agent_name=B_ROOT,
                                      team_id="1055", team_name="B +381", bot_token=TOKEN,
                                      signing_secret=SECRET, is_active=True)
        whatsapp.set_config({"phone_number_id": "1055", "verify_token": VERIFY})
        session.add_all([telegram, whatsapp])
        session.commit()
        session.close()

    def _integrations(self, project_id: int):
        session = self.Session()
        try:
            return session.query(ChannelIntegration).filter_by(
                project_id=project_id).order_by(ChannelIntegration.id).all()
        finally:
            session.close()

    def _assert_carried(self, rows, agent_name: str):
        self.assertEqual([(r.platform, r.label, r.agent_name) for r in rows],
                         [("telegram", "Support bot", agent_name), ("whatsapp", None, agent_name)])
        for row in rows:
            self.assertEqual((row.bot_token, row.signing_secret, row.team_id, row.team_name, row.is_active),
                             (None, None, None, None, False))
        self.assertEqual(rows[1].get_config(), {"phone_number_id": "1055"})

    def _assert_b_keeps_its_own(self):
        kept = [r for r in self._integrations(self.ids["project_b"]) if r.platform != "slack"]
        self.assertEqual([(r.team_id, r.bot_token, r.signing_secret) for r in kept],
                         [("777", TOKEN, SECRET), ("1055", TOKEN, SECRET)])


class TestExportImportAndTemplates(_IntegrationsInB):

    def test_an_export_holds_the_integrations_and_never_a_key(self):
        data = self.server._export_agent_configs(root_agent=B_ROOT, workspace_id=B)
        self.assertEqual(data["integrations"], [
            {"platform": "telegram", "agent_name": B_ROOT, "label": "Support bot", "config": {}},
            {"platform": "whatsapp", "agent_name": B_ROOT, "label": None, "config": {"phone_number_id": "1055"}}])
        text = json.dumps(data)
        for secret in (TOKEN, SECRET, VERIFY, "b_support_bot"):
            self.assertNotIn(secret, text)

    def test_an_import_makes_them_switched_off_and_once(self):
        data = self.server._export_agent_configs(root_agent=B_ROOT, workspace_id=B)
        renamed = B_MARKER.replace("-", "_")
        for agent in data["agents"]:
            agent["name"] = agent["name"].replace(renamed, "imported")
            agent.pop("project_id", None)
            agent["parent_agents"] = [p.replace(renamed, "imported") for p in agent.get("parent_agents") or []]
        for item in data["integrations"]:
            item["agent_name"] = item["agent_name"].replace(renamed, "imported")
        # A token or secret in the file is ignored, and a platform MATE doesn't know refused
        data["integrations"][0].update(bot_token="smuggled", signing_secret="smuggled", team_id="777")
        data["integrations"].append({"platform": "irc", "agent_name": "imported_root"})
        data["integrations"].append({"platform": "telegram", "agent_name": B_ROOT})

        result = self.server._import_agent_configs(data, workspace_id=A, changed_by=BOB)
        self.assertGreater(result["imported_count"], 0, result)
        self.assertEqual(result["integrations_made"], ["Support bot", "WhatsApp integration"])
        self.assertEqual(result["integration_notes"][0],
                         "Channel integration Support bot: enter its token on the Integrations page")
        self.assertTrue(any("platform MATE doesn't know" in e for e in result["errors"]), result["errors"])
        # B's agent isn't A's to connect
        self.assertTrue(any(f"'{B_ROOT}': agent not found" in e for e in result["errors"]), result["errors"])
        self._assert_carried(self._integrations(self.ids["project_a"]), "imported_root")

        again = self.server._import_agent_configs(data, overwrite=True, workspace_id=A, changed_by=BOB)
        self.assertNotIn("integrations_made", again)
        self.assertEqual(len(self._integrations(self.ids["project_a"])), 2)
        self._assert_b_keeps_its_own()

    def test_a_template_holds_them_and_makes_them(self):
        save = MagicMock(return_value="tpl-b.json")
        with patch.object(self.server.template_service, "save_template", save):
            made = self.server._create_template_from_agents(
                project_id=self.ids["project_b"], root_agent=B_ROOT, template_id="tpl-b", template_name="B")
        self.assertTrue(made.get("success"), made)
        template = save.call_args.args[1]
        self.assertEqual([i["platform"] for i in template["integrations"]], ["telegram", "whatsapp"])
        self.assertNotIn(TOKEN, json.dumps(template))

        result = self.server._import_template(
            template_dict={"template_meta": {"id": "tpl-i", "version": "1.0", "root_agent": "helper",
                                             "agent_prefix": "helper"},
                           "agents": [{"name": "helper", "type": "llm", "model_name": "m", "instruction": "Help."}],
                           "integrations": [dict(i, agent_name="helper") for i in template["integrations"]]
                           + [{"platform": "slack", "agent_name": "nobody"}]},
            project_name="bots", changed_by=BOB, workspace_id=A, platform_admin=False)
        self.assertNotIn("error", result, result)
        self.assertEqual(result["integrations_made"], ["Support bot", "WhatsApp integration"])
        self.assertIn("Channel integration of nobody: the agent isn't in the project", result["integration_notes"])
        self._assert_carried(self._integrations(result["project_id"]), "bots")


class TestCopyAndMove(_IntegrationsInB):

    def test_copy_to_workspace_copies_them_without_keys(self):
        response = self.bob.post(f"/dashboard/api/agents/{B_ROOT}/copy-to-workspace",
                                 json={"target_project_id": self.ids["project_a"], "suffix": "_a"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["integrations_to_enter"], ["Support bot", "WhatsApp integration"])
        self._assert_carried(self._integrations(self.ids["project_a"]), f"{B_ROOT}_a")
        self._assert_b_keeps_its_own()

    def test_a_moved_tree_takes_copies(self):
        url = f"/dashboard/api/agents/{B_ROOT}/move-to-workspace"
        preview = self.bob.get(url, params={"target_project_id": self.ids["project_a"]})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["integrations_to_enter"], ["Support bot", "WhatsApp integration"])
        self.assertEqual(self._integrations(self.ids["project_a"]), [])

        response = self.bob.post(url, json={"target_project_id": self.ids["project_a"]})
        self.assertEqual(response.status_code, 200, response.text)
        self._assert_carried(self._integrations(self.ids["project_a"]), B_ROOT)
        # B's stay there, switched off, under the archive name, with their keys
        archive = response.json()["archive_names"][B_ROOT]
        left = self._integrations(self.ids["project_b"])
        self.assertEqual({(r.agent_name, r.is_active, r.bot_token) for r in left}, {(archive, False, TOKEN)})

    def test_a_moved_project_takes_copies(self):
        response = self.bob.post(f"/dashboard/api/projects/{self.ids['project_b']}/move-to-workspace",
                                 json={"target_workspace_id": A})
        self.assertEqual(response.status_code, 200, response.text)
        self._assert_carried(self._integrations(response.json()["target_project_id"]), B_ROOT)


class TestTheTokenSwitchesItOn(_IntegrationsInB):

    def test_a_carried_integration_is_switched_on_with_its_token(self):
        response = self.bob.post(f"/dashboard/api/agents/{B_ROOT}/copy-to-workspace",
                                 json={"target_project_id": self.ids["project_a"], "suffix": "_a"})
        self.assertEqual(response.status_code, 200, response.text)
        telegram, whatsapp = self._integrations(self.ids["project_a"])
        in_a = TestClient(auth_server.app, cookies=_signed_in(BOB, A))
        listed = in_a.get("/dashboard/api/channel-integrations").json()["integrations"]
        self.assertEqual({i["has_token"] for i in listed}, {False})

        for row in (telegram, whatsapp):
            refused = in_a.put(f"/dashboard/api/channel-integrations/{row.id}", json={"is_active": True})
            self.assertEqual(refused.status_code, 400, refused.text)
        self.assertIn("token", refused.text)

        from shared.utils.channels import telegram as telegram_channel
        with patch.object(telegram_channel, "identify", return_value=("888", "a_bot")), \
                patch.object(telegram_channel, "connect", return_value="set"):
            saved = in_a.put(f"/dashboard/api/channel-integrations/{telegram.id}",
                             json={"bot_token": "888:new", "is_active": True})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual((saved.json()["integration"]["is_active"], saved.json()["integration"]["has_token"]),
                         (True, True))

        # WhatsApp needs the Meta app's secret too
        from shared.utils.channels import whatsapp as whatsapp_channel
        with patch.object(whatsapp_channel, "identify", return_value=("1066", "A +381")):
            no_secret = in_a.put(f"/dashboard/api/channel-integrations/{whatsapp.id}",
                                 json={"bot_token": "EAAG-new", "config": {"phone_number_id": "1066"},
                                       "is_active": True})
        self.assertEqual(no_secret.status_code, 400, no_secret.text)
        self.assertIn("secret", no_secret.text)


class TestDefinition(_IntegrationsInB):

    def test_name_of(self):
        self.assertEqual(integration_carry.name_of({"platform": "whatsapp", "label": None}), "WhatsApp integration")
        self.assertEqual(integration_carry.name_of({"platform": "slack", "label": "Help"}), "Help")
