#!/usr/bin/env python3
"""
Starting a hand-over (#587, 1.1): documents/design/operator-handoff.md.

shared/utils/handoff.py (settings, start, gate, expiry), the tool handoff_to_human, the
ADK plugin that ends a run with the notice, and the langgraph runtime's check.
"""

import asyncio
import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from google.genai import types

from shared.utils import database_client, handoff
from shared.utils.end_users import METADATA_KEY, tag
from shared.utils.models import AgentConfig, AuditLog, Handoff, User
from shared.utils.tools.handoff_tools import create_handoff_tools_from_config, handoff_to_human

AGENT = "ho_support"
PLAIN = "ho_plain"
NOW = datetime(2026, 12, 20, 12, 0)
CONFIG = {"handoff": {"wait_minutes": 10, "team_name": "Help desk", "words": ["human", "real person"]}}


def _db():
    return database_client.get_database_client().get_session()


class TestSettings(unittest.TestCase):

    def test_true_takes_the_defaults(self):
        settings = handoff.parse_settings({"handoff": True})
        self.assertEqual(settings.wait_minutes, 15)
        self.assertEqual(settings.team_name, "Support team")
        self.assertFalse(settings.show_operator_name)

    def test_off_or_missing_is_none(self):
        for config in (None, {}, {"handoff": False}, {"handoff": {"enabled": False}}, "not json", "[1]"):
            self.assertIsNone(handoff.parse_settings(config), config)

    def test_values_of_the_wrong_kind_take_their_defaults(self):
        settings = handoff.parse_settings(json.dumps({"handoff": {
            "wait_minutes": 0, "team_name": " ", "words": ["human", 3, ""], "show_operator_name": "yes"}}))
        self.assertEqual(settings.wait_minutes, 15)
        self.assertEqual(settings.team_name, "Support team")
        self.assertEqual(settings.words, ["human"])
        self.assertFalse(settings.show_operator_name)

    def test_words_match_whole_words_case_aside(self):
        settings = handoff.parse_settings(CONFIG)
        self.assertTrue(handoff.asks_for_a_person(settings, "Can I talk to a HUMAN?"))
        self.assertTrue(handoff.asks_for_a_person(settings, "a real person please"))
        self.assertFalse(handoff.asks_for_a_person(settings, "humanity is great"))
        self.assertFalse(handoff.asks_for_a_person(handoff.Settings(), "human"))

    def test_the_tool_only_with_the_setting(self):
        self.assertEqual(create_handoff_tools_from_config({"tool_config": {"handoff": True}}), [handoff_to_human])
        self.assertEqual(create_handoff_tools_from_config({"tool_config": {"handoff": False}}), [])
        self.assertEqual(create_handoff_tools_from_config({}), [])


class _Agents(unittest.TestCase):

    def setUp(self):
        self._clean()
        self.addCleanup(self._clean)
        session = _db()
        session.add(AgentConfig(name=AGENT, type="llm", model_name="openai/m", project_id=1,
                                disabled=False, tool_config=json.dumps(CONFIG)))
        session.add(AgentConfig(name=PLAIN, type="llm", model_name="openai/m", project_id=1,
                                disabled=False, tool_config="{}"))
        session.add(User(user_id="ho_ana", roles='["user"]'))
        session.commit()
        session.close()
        self.person = tag(None, "", "ho_ana", None)

    def _clean(self):
        session = _db()
        session.query(Handoff).filter(Handoff.agent_name.like("ho_%")).delete(synchronize_session=False)
        session.query(AuditLog).filter(AuditLog.resource_id.like("ho_%")).delete(synchronize_session=False)
        session.query(AgentConfig).filter(AgentConfig.name.like("ho_%")).delete(synchronize_session=False)
        session.query(User).filter(User.user_id.like("ho_%")).delete(synchronize_session=False)
        session.commit()
        session.close()

    def _start(self, session_id="ho-s1", now=NOW):
        return handoff.start(agent_name=AGENT, app_name=AGENT, user_id="ho_ana", session_id=session_id,
                             person=self.person, reason=handoff.REASON_TOOL, started_by=AGENT,
                             note="wants a refund", now=now)

    def _row(self, handoff_id):
        session = _db()
        try:
            return session.query(Handoff).filter(Handoff.id == handoff_id).one()
        finally:
            session.close()

    def _gate(self, text="hello", session_id="ho-s1", person="default", has_tool=True, agent=AGENT):
        return handoff.gate(agent_name=agent, app_name=agent, user_id="ho_ana", session_id=session_id,
                            person=self.person if person == "default" else person, text=text,
                            has_tool=has_tool)


class TestStart(_Agents):

    def test_a_waiting_row_that_expires_after_the_agents_wait(self):
        handoff_id, new = self._start()
        self.assertTrue(new)
        row = self._row(handoff_id)
        self.assertEqual((row.status, row.workspace_id, row.project_id), (handoff.WAITING, 1, 1))
        self.assertEqual((row.open_session, row.person, row.note),
                         (handoff.open_key(AGENT, "ho_ana", "ho-s1"), self.person, "wants a refund"))
        self.assertEqual(row.expires_at, NOW + timedelta(minutes=10))
        self.assertEqual(handoff.open_for(AGENT, "ho_ana", "ho-s1"), {"id": handoff_id, "status": handoff.WAITING,
                                                     "agent_name": AGENT})

    def test_a_conversation_already_with_the_team_keeps_its_row(self):
        first, _ = self._start()
        second, new = self._start()
        self.assertEqual((second, new), (first, False))
        session = _db()
        try:
            self.assertEqual(session.query(Handoff).filter(Handoff.agent_name == AGENT).count(), 1)
        finally:
            session.close()

    def test_it_is_audited(self):
        handoff_id, _ = self._start()
        session = _db()
        try:
            entry = session.query(AuditLog).filter(AuditLog.resource_id == AGENT,
                                                   AuditLog.action == "handoff.start").one()
        finally:
            session.close()
        self.assertEqual(json.loads(entry.details)["handoff_id"], handoff_id)

    def test_expiry_gives_the_conversation_back(self):
        handoff_id, _ = self._start()
        self.assertEqual(handoff.expire_due(NOW + timedelta(minutes=9)), [])
        self.assertEqual(handoff.expire_due(NOW + timedelta(minutes=10)), [handoff_id])
        row = self._row(handoff_id)
        self.assertEqual((row.status, row.open_session), (handoff.EXPIRED, None))
        self.assertIsNone(handoff.open_for(AGENT, "ho_ana", "ho-s1"))
        # The conversation can be handed over again
        self.assertTrue(self._start(now=NOW + timedelta(minutes=11))[1])

    def test_a_taken_hand_over_does_not_expire(self):
        handoff_id, _ = self._start()
        session = _db()
        session.query(Handoff).filter(Handoff.id == handoff_id).update({"status": handoff.TAKEN})
        session.commit()
        session.close()
        self.assertEqual(handoff.expire_due(NOW + timedelta(days=1)), [])


class TestGate(_Agents):

    def test_one_session_id_of_two_people_is_two_conversations(self):
        # A Slack channel's thread is one session id for everyone in it
        self._start(session_id="ho-thread")
        self.assertIsNotNone(self._gate("hello", session_id="ho-thread"))
        self.assertIsNone(handoff.gate(agent_name=AGENT, app_name=AGENT, user_id="ho_bob",
                                       session_id="ho-thread", person=None, text="hello", has_tool=True))
        self.assertIsNone(handoff.open_for(AGENT, "ho_bob", "ho-thread"))
        self.assertIsNone(handoff.open_for(PLAIN, "ho_ana", "ho-thread"))

    def test_the_agent_answers_an_ordinary_message(self):
        self.assertIsNone(self._gate("hello"))
        self.assertIsNone(handoff.open_for(AGENT, "ho_ana", "ho-s1"))

    def test_the_words_hand_it_over(self):
        self.assertEqual(self._gate("I want a human"),
                         "Your message was passed on to Help desk. A person will answer here.")
        row = self._row(handoff.open_for(AGENT, "ho_ana", "ho-s1")["id"])
        self.assertEqual((row.reason, row.started_by), (handoff.REASON_RULE, "words"))

    def test_the_words_need_the_tool_and_a_person(self):
        self.assertIsNone(self._gate("I want a human", has_tool=False))
        self.assertIsNone(self._gate("I want a human", person=None))
        self.assertIsNone(self._gate("I want a human", agent=PLAIN))
        self.assertIsNone(handoff.open_for(AGENT, "ho_ana", "ho-s1"))

    def test_a_conversation_with_the_team_gets_the_notice_and_counts_messages(self):
        handoff_id, _ = self._start()
        for _ in range(2):
            self.assertEqual(self._gate("still there?", has_tool=False),
                             "Your message was passed on to Help desk. A person will answer here.")
        self.assertEqual(self._row(handoff_id).new_messages, 2)
        self.assertIsNone(self._gate("hello", session_id="ho-other"))

    def test_a_failure_lets_the_agent_answer(self):
        with patch.object(handoff, "open_for", side_effect=RuntimeError("down")):
            self.assertIsNone(self._gate("I want a human"))


class TestTool(_Agents):

    def _context(self, person="default", agent=AGENT, root=None):
        person = self.person if person == "default" else person
        running = SimpleNamespace(name=agent)
        running.root_agent = SimpleNamespace(name=root) if root else running
        invocation = SimpleNamespace(
            user_id="ho_ana", app_name=root or agent, session=SimpleNamespace(id="ho-s1"), agent=running,
            run_config=SimpleNamespace(custom_metadata={METADATA_KEY: person} if person else {}))
        return SimpleNamespace(agent_name=agent, user_id="ho_ana", _invocation_context=invocation)

    def test_hands_the_conversation_of_the_root_agent_over(self):
        result = handoff_to_human("asks for a refund", tool_context=self._context(agent="ho_child", root=AGENT))
        self.assertTrue(result.startswith("Handed over to Help desk."), result)
        row = self._row(handoff.open_for(AGENT, "ho_ana", "ho-s1")["id"])
        self.assertEqual((row.agent_name, row.started_by, row.reason, row.note),
                         (AGENT, "ho_child", handoff.REASON_TOOL, "asks for a refund"))
        self.assertIn("it already was", handoff_to_human("", tool_context=self._context()))

    def test_not_without_a_person(self):
        result = handoff_to_human("", tool_context=self._context(person=None))
        self.assertTrue(result.startswith("Not handed over"), result)
        self.assertIsNone(handoff.open_for(AGENT, "ho_ana", "ho-s1"))


class TestPlugin(_Agents):

    def _invocation(self, text, person="default", tools=(handoff_to_human,)):
        from google.adk.agents.run_config import RunConfig
        person = self.person if person == "default" else person
        return SimpleNamespace(
            invocation_id="inv-1", app_name=AGENT, user_id="ho_ana",
            session=SimpleNamespace(id="ho-s1"), agent=SimpleNamespace(name=AGENT, tools=list(tools)),
            run_config=RunConfig(custom_metadata={METADATA_KEY: person} if person else None),
            user_content=types.Content(role="user", parts=[types.Part.from_text(text=text)]))

    def test_ends_the_run_with_the_notice_and_marks_its_event(self):
        from google.adk.events import Event
        from shared.callbacks.handoff_plugin import MARKER, HandoffPlugin
        plugin = HandoffPlugin()
        invocation = self._invocation("get me a human")
        content = asyncio.run(plugin.before_run_callback(invocation_context=invocation))
        self.assertEqual(content.parts[0].text,
                         "Your message was passed on to Help desk. A person will answer here.")
        event = Event(author=AGENT, invocation_id="inv-1", content=content)
        marked = asyncio.run(plugin.on_event_callback(invocation_context=invocation, event=event))
        self.assertTrue(marked.custom_metadata[MARKER])
        # Only that run's event
        other = Event(author=AGENT, invocation_id="inv-1")
        self.assertIsNone(asyncio.run(plugin.on_event_callback(invocation_context=invocation, event=other)))

    def test_lets_the_agent_answer(self):
        from shared.callbacks.handoff_plugin import HandoffPlugin
        plugin = HandoffPlugin()
        self.assertIsNone(asyncio.run(plugin.before_run_callback(
            invocation_context=self._invocation("get me a human", tools=()))))
        self.assertIsNone(asyncio.run(plugin.before_run_callback(
            invocation_context=self._invocation("hello"))))
        self.assertIsNone(handoff.open_for(AGENT, "ho_ana", "ho-s1"))


class TestLanggraphGate(_Agents):

    def test_the_notice_ends_the_run(self):
        from shared.utils.langgraph import executor
        self._start()
        notice = asyncio.run(executor._handoff_notice(AGENT, "ho_ana", "ho-s1", self.person, "hi"))
        self.assertEqual(notice, "Your message was passed on to Help desk. A person will answer here.")
        self.assertIsNone(asyncio.run(executor._handoff_notice(AGENT, "ho_ana", "ho-s2", self.person, "hi")))

    def test_the_words_hand_it_over(self):
        from shared.utils.langgraph import executor
        self.assertIsNotNone(asyncio.run(executor._handoff_notice(AGENT, "ho_ana", "ho-s1", self.person,
                                                                  "a REAL person please")))
        self.assertIsNone(asyncio.run(executor._handoff_notice(AGENT, "ho_ana", "ho-s2", None, "human")))


if __name__ == "__main__":
    unittest.main()
