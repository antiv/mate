#!/usr/bin/env python3
"""
/memories and /forget from a channel (#587, 0.6): server/channel_commands.py, the
widget's chat (server/widget_routes.py) and Slack (server/slack_routes.py).
"""

import asyncio
import hashlib
import hmac
import json
import os
import sys
import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import channel_commands, slack_routes, widget_routes
from shared.utils import database_client
from shared.utils.models import AgentConfig, PersonMemory
from shared.utils.person_memory import KIND_PROFILE, person_of_user

AGENT = "cc_bot"
OTHER = "cc_other"
NOW = datetime(2026, 12, 20, 12, 0)


def _db():
    return database_client.get_database_client().get_session()


class _Kept(unittest.TestCase):
    """Two agents of workspace 1 that keep something about the same person."""

    user_id = "cc_ana"

    def setUp(self):
        self._clean()
        self.addCleanup(self._clean)
        self.person = person_of_user(self.user_id)
        session = _db()
        for name in (AGENT, OTHER):
            session.add(AgentConfig(name=name, type="llm", model_name="openai/m", project_id=1, disabled=False))
        rows = [(AGENT, "Works from Belgrade.", "memory"), (AGENT, "Plays the Sicilian.", KIND_PROFILE),
                (OTHER, "Likes tea.", "memory")]
        for i, (agent, content, kind) in enumerate(rows):
            session.add(PersonMemory(workspace_id=1, project_id=1, agent_name=agent, person=self.person,
                                     via="user", content=content, kind=kind, created_at=NOW,
                                     updated_at=NOW + timedelta(minutes=i),
                                     expires_at=NOW + timedelta(days=3650)))
        session.commit()
        session.close()
        self.audit = patch("shared.utils.audit_service.log").start()
        self.addCleanup(patch.stopall)

    def _clean(self):
        session = _db()
        session.query(PersonMemory).filter(PersonMemory.agent_name.like("cc_%")).delete(synchronize_session=False)
        session.query(AgentConfig).filter(AgentConfig.name.like("cc_%")).delete(synchronize_session=False)
        session.commit()
        session.close()

    def _kept(self, agent=AGENT):
        session = _db()
        try:
            return sorted(m.content for m in session.query(PersonMemory).filter_by(agent_name=agent))
        finally:
            session.close()

    def _id_of(self, content):
        session = _db()
        try:
            return session.query(PersonMemory.id).filter_by(content=content).scalar()
        finally:
            session.close()


class TestParse(unittest.TestCase):

    def test_commands(self):
        self.assertEqual(channel_commands.parse("/memories"), ("/memories", None))
        self.assertEqual(channel_commands.parse("  /Forget 12 "), ("/forget", "12"))
        self.assertEqual(channel_commands.parse("/forget all"), ("/forget", "all"))

    def test_not_commands(self):
        for text in ("memories", "what are /memories?", "/forget 1 2", "/memoriesx", "", None):
            with self.subTest(text=text):
                self.assertIsNone(channel_commands.parse(text))


class TestAnswer(_Kept):

    def _answer(self, text, person="default", workspace_id=1):
        person = self.person if person == "default" else person
        return channel_commands.answer(channel_commands.parse(text), workspace_id, AGENT, person, "cc_actor")

    def test_lists_the_agents_memories_and_profile_with_ids(self):
        reply = self._answer("/memories")
        self.assertIn(f"{self._id_of('Works from Belgrade.')}. Works from Belgrade.", reply)
        self.assertIn(f"{self._id_of('Plays the Sicilian.')}. Plays the Sicilian. (profile)", reply)
        self.assertNotIn("tea", reply)

    def test_forgets_one(self):
        fact_id = self._id_of("Plays the Sicilian.")
        self.assertEqual(self._answer(f"/forget {fact_id}"), f"Deleted {fact_id}.")
        self.assertEqual(self._kept(), ["Works from Belgrade."])
        self.assertEqual(self.audit.call_args.kwargs["details"]["memory_id"], fact_id)

    def test_another_agents_or_an_unknown_id_is_not_forgotten(self):
        tea = self._id_of("Likes tea.")
        self.assertIn("nothing numbered", self._answer(f"/forget {tea}"))
        self.assertEqual(self._kept(OTHER), ["Likes tea."])

    def test_forgets_all_of_the_agents_only(self):
        self.assertEqual(self._answer("/forget all"), "Deleted 2 things I kept about you.")
        self.assertEqual(self._kept(), [])
        self.assertEqual(self._kept(OTHER), ["Likes tea."])
        self.assertEqual(self._answer("/forget all"), channel_commands.NONE_KEPT)

    def test_forget_alone_says_how(self):
        self.assertEqual(self._answer("/forget"), channel_commands.FORGET_HOW)
        self.assertEqual(self._answer("/forget that"), channel_commands.FORGET_HOW)
        self.assertEqual(len(self._kept()), 2)

    def test_nobody(self):
        self.assertEqual(self._answer("/memories", person=None), channel_commands.NOBODY)
        self.assertEqual(self._answer("/forget all", workspace_id=None), channel_commands.NOBODY)
        self.assertEqual(len(self._kept()), 2)


class _Key:
    id = 4242
    agent_name = AGENT
    project_id = 1

    def get_allowed_origins(self):
        return None

    def get_widget_config(self):
        return {}


class TestWidget(_Kept):

    user_id = f"widget_{_Key.id}_visitor-1"

    def setUp(self):
        super().setUp()
        self.agent_server = MagicMock(side_effect=AssertionError("the agent must not run"))
        real_client = httpx.AsyncClient
        transport = httpx.MockTransport(self.agent_server)
        patch.object(widget_routes, "_lookup_widget_key", return_value=_Key()).start()
        patch.object(widget_routes, "_create_adk_session", AsyncMock(return_value="s1")).start()
        patch.object(widget_routes.httpx, "AsyncClient", lambda **kw: real_client(transport=transport)).start()
        app = FastAPI()
        app.include_router(widget_routes.router)
        self.client = TestClient(app)

    def _chat(self, text, user_id="visitor-1", parts=None):
        body = {"message": text, "user_id": user_id, "session_id": "s1",
                "parts": parts if parts is not None else [{"text": text}]}
        response = self.client.post("/widget/api/chat", headers={"X-Widget-Key": "wk"}, json=body)
        self.assertEqual(response.status_code, 200)
        events = [json.loads(line[len("data: "):]) for line in response.text.split("\n\n") if line]
        return events

    def test_memories_answered_without_the_agent(self):
        events = self._chat("/memories")
        self.assertEqual(events[0], {"session_id": "s1"})
        self.assertEqual(events[1]["author"], AGENT)
        self.assertIn("Plays the Sicilian. (profile)", events[1]["content"]["parts"][0]["text"])
        self.agent_server.assert_not_called()

    def test_forget_all(self):
        self._chat("/forget all")
        self.assertEqual(self._kept(), [])
        self.assertEqual(self.audit.call_args.args[0], f"widget_{_Key.id}")

    def test_an_anonymous_visitor_has_nothing(self):
        events = self._chat("/forget all", user_id="anonymous")
        self.assertEqual(events[1]["content"]["parts"][0]["text"], channel_commands.NOBODY)
        self.assertEqual(len(self._kept()), 2)

    def test_with_an_attachment_it_goes_to_the_agent(self):
        self.agent_server.side_effect = lambda request: httpx.Response(
            200, content=b"data: {}\n\n", headers={"content-type": "text/event-stream"})
        with patch.object(widget_routes, "_agent_model_and_debug", return_value=("openai/m", 1, False)), \
                patch.object(widget_routes, "answering_model", side_effect=lambda m, c: m), \
                patch.object(widget_routes, "prepare_attachments", side_effect=lambda p, m, k: p):
            self._chat("/memories", parts=[{"text": "/memories"}, {"inline_data": {"mime_type": "image/png"}}])
        self.agent_server.assert_called_once()


class TestSlack(_Kept):

    user_id = "slack_T1_U1"

    def setUp(self):
        super().setUp()
        integration = MagicMock(agent_name=AGENT, team_id="T1", signing_secret="secret", bot_token="xoxb")
        patch.object(slack_routes, "_get_integration", return_value=integration).start()
        patch.object(slack_routes, "_workspace_of_agent", return_value=1).start()
        self.run_agent = patch.object(slack_routes, "run_agent_message", AsyncMock(return_value="hi")).start()
        self.post = patch.object(slack_routes, "_post_reply", AsyncMock()).start()
        patch.object(slack_routes, "_carry_over_roles").start()
        app = FastAPI()
        app.include_router(slack_routes.router)
        self.client = TestClient(app)

    def _command(self, command, text="", secret="secret"):
        body = urlencode({"team_id": "T1", "user_id": "U1", "command": command, "text": text}).encode()
        timestamp = str(int(time.time()))
        signature = "v0=" + hmac.new(secret.encode(), f"v0:{timestamp}:{body.decode()}".encode(),
                                     hashlib.sha256).hexdigest()
        return self.client.post("/integrations/slack/commands", content=body, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature})

    def test_slash_command_answers_the_user_alone(self):
        response = self._command("/memories")
        self.assertEqual(response.json()["response_type"], "ephemeral")
        self.assertIn("Works from Belgrade.", response.json()["text"])
        self.run_agent.assert_not_called()

    def test_slash_forget(self):
        fact_id = self._id_of("Works from Belgrade.")
        self.assertEqual(self._command("/forget", str(fact_id)).json()["text"], f"Deleted {fact_id}.")
        self.assertEqual(self._kept(), ["Plays the Sicilian."])

    def test_a_forged_command_is_refused(self):
        self.assertEqual(self._command("/forget", "all", secret="wrong").status_code, 401)
        self.assertEqual(len(self._kept()), 2)

    def _message(self, text, channel_type="im"):
        integration = {"agent_name": AGENT, "bot_token": "xoxb", "team_id": "T1"}
        event = {"channel": "D1", "channel_type": channel_type, "user": "U1", "text": text, "ts": "1.0"}
        asyncio.run(slack_routes._handle_event(integration, event))

    def test_typed_in_a_direct_message(self):
        self._message("/memories")
        self.assertIn("Works from Belgrade.", self.post.call_args.args[2])
        self.run_agent.assert_not_called()

    def test_not_listed_in_a_channel(self):
        self._message("<@B1> /memories", channel_type="channel")
        self.assertEqual(self.post.call_args.args[2], slack_routes.IN_A_CHANNEL)
        self.run_agent.assert_not_called()

    def test_a_slack_users_runs_carry_their_tag(self):
        self._message("hello")
        self.assertEqual(self.run_agent.call_args.kwargs["end_user"], self.person)


if __name__ == "__main__":
    unittest.main()
