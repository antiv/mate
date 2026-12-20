#!/usr/bin/env python3
"""
The user profile as facts per root agent (#587, 0.3): documents/design/profile-facts.md.

person_memory's profile facts (remember_fact, forget_fact, profile_block), the tools
(remember_about_user, forget_about_user, get_user_profile, update_user_profile), and the
Users page's routes (server/memory_routes.py, profile_router).
"""

import os
import sys
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.utils import database_client, person_memory
from shared.utils.end_users import METADATA_KEY, tag
from shared.utils.models import AgentConfig, PersonMemory, Project, User, Workspace
from shared.utils.person_memory import (KIND_PROFILE, LEGACY_PROFILE_HEADER, MAX_PER_PERSON,
                                        PROFILE_HEADER, PROFILE_RETENTION_DAYS)
from shared.utils.tools.user_profile_tools import (NOBODY, forget_about_user, get_user_profile,
                                                   remember_about_user, update_user_profile)

AGENT = "pf_coach"
SIBLING = "pf_shop"
OTHER = "pf_elsewhere"
NOW = datetime(2026, 12, 20, 12, 0)


def _db():
    return database_client.get_database_client().get_session()


class _Profiles(unittest.TestCase):
    """Two root agents with the tools in workspace 1, another in a workspace of its own."""

    def setUp(self):
        self._clean()
        self.addCleanup(self._clean)
        env = patch.dict(os.environ, {"KNOWLEDGE_EMBEDDING_MODEL": "off"})
        env.start()
        self.addCleanup(env.stop)
        session = _db()
        workspace = Workspace(name="pf_other", slug="pf-other")
        session.add(workspace)
        session.flush()
        project = Project(name="pf_other", workspace_id=workspace.id)
        session.add(project)
        session.flush()
        self.other_workspace = workspace.id
        for name, project_id in ((AGENT, 1), (SIBLING, 1), (OTHER, project.id)):
            session.add(AgentConfig(name=name, type="llm", model_name="openai/m", project_id=project_id,
                                    disabled=False, tool_config='{"user_profile": true}'))
        session.add(User(user_id="pf_ana", roles='["user"]'))
        session.commit()
        session.close()
        self.person = tag(None, "", "pf_ana", None)

    def _clean(self):
        session = _db()
        session.query(PersonMemory).filter(PersonMemory.agent_name.like("pf_%")).delete(
            synchronize_session=False)
        session.query(AgentConfig).filter(AgentConfig.name.like("pf_%")).delete(synchronize_session=False)
        session.query(User).filter(User.user_id.like("pf_%")).delete(synchronize_session=False)
        session.query(Project).filter(Project.name == "pf_other").delete(synchronize_session=False)
        session.query(Workspace).filter(Workspace.name == "pf_other").delete(synchronize_session=False)
        session.commit()
        session.close()

    def _context(self, agent=AGENT, person="default", user_id="pf_ana", root=None):
        """A tool context as ADK's: the invocation's agent, whose root is `root` when given."""
        person = self.person if person == "default" else person
        metadata = {METADATA_KEY: person} if person else {}
        running = SimpleNamespace(name=agent)
        running.root_agent = SimpleNamespace(name=root) if root else running
        invocation = SimpleNamespace(user_id=user_id, run_config=SimpleNamespace(custom_metadata=metadata),
                                     session=SimpleNamespace(id="pf-s1"), agent=running)
        return SimpleNamespace(agent_name=agent, user_id=user_id, _invocation_context=invocation)

    def _facts(self, agent=AGENT, workspace_id=1):
        session = _db()
        try:
            return [f.content for f in person_memory.profile_facts(session, workspace_id, agent, self.person)]
        finally:
            session.close()


class TestRemembering(_Profiles):

    def test_a_fact_is_the_root_agents(self):
        answer = remember_about_user("Coaches juniors at a chess club.", self._context())
        self.assertTrue(answer.startswith("Saved as fact"), answer)
        self.assertEqual(self._facts(), ["Coaches juniors at a chess club."])
        self.assertEqual(self._facts(SIBLING), [])
        self.assertEqual(self._facts(OTHER, self.other_workspace), [])

    def test_a_sub_agent_keeps_it_for_its_root(self):
        remember_about_user("Plays the Sicilian.", self._context(agent="pf_coach_openings", root=AGENT))
        self.assertEqual(self._facts(), ["Plays the Sicilian."])

    def test_on_langgraph_the_agent_named_is_the_root(self):
        context = self._context()
        context._invocation_context.agent = SimpleNamespace(name=AGENT)
        remember_about_user("Plays the Sicilian.", context)
        self.assertEqual(self._facts(), ["Plays the Sicilian."])

    def test_the_same_fact_is_renewed_not_added(self):
        remember_about_user("Plays the Sicilian.", self._context())
        answer = remember_about_user("plays  the sicilian.", self._context())
        self.assertTrue(answer.startswith("Already known"), answer)
        self.assertEqual(self._facts(), ["Plays the Sicilian."])

    def test_kept_a_year_from_the_last_save(self):
        session = _db()
        fact, _ = person_memory.remember_fact(session, 1, 1, AGENT, self.person, "pf_ana", "Likes rapid.",
                                              now=NOW)
        later = NOW + timedelta(days=10)
        person_memory.remember_fact(session, 1, 1, AGENT, self.person, "pf_ana", "Likes rapid.", now=later)
        session.commit()
        self.assertEqual(fact.expires_at, later + timedelta(days=PROFILE_RETENTION_DAYS))
        session.close()

    def test_at_most_a_hundred_per_root_agent_and_person(self):
        session = _db()
        for i in range(MAX_PER_PERSON + 2):
            person_memory.remember_fact(session, 1, 1, AGENT, self.person, "pf_ana", f"Fact {i}.",
                                        now=NOW + timedelta(minutes=i))
        session.commit()
        session.close()
        facts = self._facts()
        self.assertEqual(len(facts), MAX_PER_PERSON)
        self.assertNotIn("Fact 0.", facts)

    def test_refused(self):
        for fact in ("Password: hunter2", "Card 4111 1111 1111 1111", "x" * 301, "  "):
            with self.subTest(fact=fact[:20]):
                self.assertTrue(remember_about_user(fact, self._context()).startswith("Not saved"))
        self.assertEqual(self._facts(), [])

    def test_the_guardrails_can_block_or_redact(self):
        session = _db()
        session.query(AgentConfig).filter_by(name=AGENT).update({"guardrail_config": "{}"})
        session.commit()
        session.close()
        with patch("shared.utils.memory_extraction.guarded_text", return_value=None):
            self.assertIn("guardrails", remember_about_user("Email ana@example.com", self._context()))
        with patch("shared.utils.memory_extraction.guarded_text", return_value="Email [EMAIL]"):
            remember_about_user("Email ana@example.com", self._context())
        self.assertEqual(self._facts(), ["Email [EMAIL]"])

    def test_nobody_to_remember_without_a_person(self):
        self.assertEqual(remember_about_user("Likes chess.", self._context(person=None)), NOBODY)
        self.assertEqual(remember_about_user("Likes chess.", self._context(person="ip:" + "a" * 32)), NOBODY)

    def test_update_user_profile_saves_nothing_and_names_the_new_tools(self):
        answer = update_user_profile("Ana, a club coach.", self._context())
        self.assertIn("remember_about_user", answer)
        self.assertEqual(self._facts(), [])


class TestForgetting(_Profiles):

    def test_one_fact_of_the_person_of_the_root_agent(self):
        remember_about_user("Plays the Sicilian.", self._context())
        remember_about_user("Coaches juniors.", self._context())
        session = _db()
        fact_id = session.query(PersonMemory.id).filter_by(content="Coaches juniors.").scalar()
        session.close()
        self.assertIn("No fact", forget_about_user(fact_id, self._context(agent=SIBLING)))
        self.assertIn("No fact", forget_about_user(fact_id, self._context(agent=OTHER)))
        self.assertIn("No fact", forget_about_user(fact_id, self._context(person=tag(None, "", "pf_bob", None))))
        self.assertEqual(forget_about_user(fact_id, self._context()), f"Fact {fact_id} deleted.")
        self.assertEqual(self._facts(), ["Plays the Sicilian."])


class TestTheProfileGiven(_Profiles):

    def test_facts_of_the_root_agent_with_ids_then_the_old_text(self):
        remember_about_user("Plays the Sicilian.", self._context())
        remember_about_user("Lives in Belgrade.", self._context(agent=SIBLING))
        session = _db()
        session.query(User).filter_by(user_id="pf_ana").update({"profile_data": "Ana, coach."})
        session.commit()
        session.close()
        block = person_memory.profile_block_of_run(AGENT, self.person, "sicilian", "pf_ana")
        lines = block.split("\n")
        self.assertEqual(lines[0], PROFILE_HEADER)
        self.assertRegex(lines[1], r"^- \[\d+\] Plays the Sicilian\.$")
        self.assertNotIn("Belgrade", block)
        self.assertEqual(lines[-2:], [LEGACY_PROFILE_HEADER, "Ana, coach."])
        self.assertIn("Lives in Belgrade.", person_memory.profile_block_of_run(SIBLING, self.person, "", "pf_ana"))

    def test_none_without_facts_or_old_text(self):
        self.assertIsNone(person_memory.profile_block_of_run(AGENT, self.person, "", "pf_ana"))

    def test_the_old_text_alone_for_a_run_without_a_person(self):
        session = _db()
        session.query(User).filter_by(user_id="pf_ana").update({"profile_data": "Ana, coach."})
        session.commit()
        session.close()
        block = person_memory.profile_block_of_run(AGENT, None, "", "pf_ana")
        self.assertEqual(block, f"{LEGACY_PROFILE_HEADER}\nAna, coach.")

    def test_get_user_profile_lists_every_fact_the_prompt_only_twenty(self):
        session = _db()
        for i in range(25):
            person_memory.remember_fact(session, 1, 1, AGENT, self.person, "pf_ana", f"Fact {i}.",
                                        now=NOW + timedelta(minutes=i))
        session.commit()
        session.close()
        self.assertIn("Fact 0.", get_user_profile(self._context()))
        self.assertNotIn("Fact 0.", person_memory.profile_block_of_run(AGENT, self.person, "", "pf_ana"))

    def test_get_user_profile(self):
        self.assertEqual(get_user_profile(self._context()), "No profile for this person yet.")
        remember_about_user("Plays the Sicilian.", self._context())
        self.assertIn("Plays the Sicilian.", get_user_profile(self._context()))
        self.assertIn("Plays the Sicilian.", get_user_profile(self._context(agent="pf_coach_openings", root=AGENT)))
        self.assertNotIn("Plays the Sicilian.", get_user_profile(self._context(agent=SIBLING)))


class TestApartFromLongTermMemory(_Profiles):
    """A fact is a row of person_memories of kind profile: long-term memory leaves it be,
    and it goes with its agent and its person."""

    def setUp(self):
        super().setUp()
        remember_about_user("Plays the Sicilian.", self._context())
        session = _db()
        session.add(PersonMemory(workspace_id=1, project_id=1, agent_name=AGENT, person=self.person,
                                 via="user", content="Asked about endgames.", created_at=NOW,
                                 updated_at=NOW, expires_at=NOW + timedelta(days=3650)))
        session.commit()
        session.close()

    def test_memory_reads_and_deletes_its_own_rows_only(self):
        session = _db()
        try:
            memories = person_memory.memories_of(session, 1, AGENT, self.person)
            self.assertEqual([m.content for m in memories], ["Asked about endgames."])
            people, _ = person_memory.people(session, 1, AGENT)
            self.assertEqual(people[0]["memories"], 1)
            self.assertEqual(person_memory.delete_memories(session, 1, AGENT), 1)
            session.commit()
        finally:
            session.close()
        self.assertEqual(self._facts(), ["Plays the Sicilian."])

    def test_a_renamed_agent_keeps_them(self):
        session = _db()
        person_memory.rename_agent(session, 1, AGENT, "pf_trainer")
        session.commit()
        session.close()
        self.assertEqual(self._facts("pf_trainer"), ["Plays the Sicilian."])

    def test_forgetting_the_person_deletes_them_too(self):
        session = _db()
        counts = person_memory.delete_of_person(session, 1, self.person)
        session.commit()
        session.close()
        self.assertEqual(counts, {AGENT: 2})
        self.assertEqual(self._facts(), [])

    def test_the_persons_own_list_tells_them_apart(self):
        from server import memory_routes
        listed = memory_routes.own_memories(1, self.person)
        self.assertEqual({(m["content"], m["kind"]) for m in listed},
                         {("Plays the Sicilian.", KIND_PROFILE), ("Asked about endgames.", "memory")})


class TestTheUsersPage(_Profiles):

    def test_lists_every_root_agent_in_every_workspace_and_deletes_one(self):
        from server import memory_routes
        remember_about_user("Plays the Sicilian.", self._context())
        remember_about_user("Lives in Belgrade.", self._context(agent=OTHER))
        ctx = SimpleNamespace(user_id="admin", workspace_id=1)
        listed = memory_routes.list_profile_facts("pf_ana", ctx)["facts"]
        self.assertEqual({(f["content"], f["agent"], f["workspace_id"]) for f in listed},
                         {("Plays the Sicilian.", AGENT, 1), ("Lives in Belgrade.", OTHER, self.other_workspace)})
        elsewhere = next(f for f in listed if f["agent"] == OTHER)
        self.assertEqual(elsewhere["workspace"], "pf_other")
        with patch.object(memory_routes.audit_service, "log") as log:
            memory_routes.delete_profile_fact("pf_ana", elsewhere["id"], MagicMock(), ctx)
        self.assertEqual(log.call_args.kwargs["workspace_id"], self.other_workspace)
        self.assertEqual(log.call_args.kwargs["resource_id"], OTHER)
        self.assertEqual(self._facts(OTHER, self.other_workspace), [])
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            memory_routes.delete_profile_fact("pf_ana", elsewhere["id"], MagicMock(), ctx)


if __name__ == "__main__":
    unittest.main()
