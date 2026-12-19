#!/usr/bin/env python3
"""
The agent generator: a model drafts an agent from what a person says it should do, with
the workspace's skills, on the workspace's key. The draft is shown; nothing is saved.
"""

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from shared.test.test_skills import _Database, skill_md
from shared.utils import agent_generator
from shared.utils.agent_generator import GenerateError, agent_name, generate
from shared.utils.models import AgentConfig, Base, Project, TestCase as EvalCase
from shared.utils.platform_only import is_agent_name

ENV = {"SKILL_GENERATOR_MODEL": "openai/gpt-test", "GEMINI_MODEL": "gemini-test"}
SKILLS = [{"name": "dart-style", "description": "Use when reviewing Dart."},
          {"name": "returns", "description": "Answer questions about returns."}]
DRAFT = {"name": "Flutter-Reviewer", "description": "Reviews Flutter code.",
         "instruction": "Review the code of {project_name}.", "skills": ["dart-style", "made-up", "dart-style"],
         # Not the model's to set
         "type": "graph", "model_name": "m", "tool_config": {"code_executor": True}}


def _answering(content: str):
    reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])
    return patch("shared.utils.provider_keys.completion", return_value=reply)


class TestGenerate(unittest.TestCase):

    def setUp(self):
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_draft_takes_only_text_and_known_skills_from_the_model(self):
        with _answering("Here it is:\n" + json.dumps(DRAFT)) as completion:
            draft = generate("  Review Flutter code.  ", 7, SKILLS)
        self.assertEqual(draft, {
            "name": "flutter_reviewer", "type": "llm", "description": "Reviews Flutter code.",
            # ADK would look {project_name} up in the session's state, and fail the run
            "instruction": "Review the code of <project_name>.", "model_name": "gemini-test",
            "skills": ["dart-style"], "tool_config": {"skills": ["dart-style"]},
            "generator_model": "openai/gpt-test", "left_out": ["made-up"]})
        # On the key of the workspace the agent is for
        self.assertEqual(completion.call_args.args[0].workspace_id, 7)
        prompt = completion.call_args.kwargs["messages"][0]["content"]
        self.assertIn("<request>\nReview Flutter code.\n</request>", prompt)
        self.assertIn("- returns: Answer questions about returns.", prompt)

    def test_without_skills(self):
        for returned in ([], None, "dart-style", ["made-up"]):
            with self.subTest(returned), _answering(json.dumps({**DRAFT, "skills": returned})):
                draft = generate("Review.", 1, [])
                self.assertEqual((draft["skills"], draft["tool_config"]), ([], {}))

    def test_the_call_sets_no_temperature(self):
        # LiteLLM refuses any but the default for some models (gpt-5, Claude Opus 4.7)
        with _answering(json.dumps(DRAFT)) as completion:
            generate("Review.", 1, [])
        self.assertNotIn("temperature", completion.call_args.kwargs)

    def test_placeholders_adk_would_look_up(self):
        for text, expected in (("{name}", "<name>"), ("{{ name? }}", "<name>"), ("{user:name}", "<user:name>"),
                               ("{artifact.report-1.pdf}", "<artifact.report-1.pdf>"),
                               ("{artifact.my file.txt?}", "<artifact.my file.txt>"), ('{"a": 1}', '{"a": 1}')):
            with self.subTest(text), _answering(json.dumps({**DRAFT, "instruction": text})):
                self.assertEqual(generate("Review.", 1, [])["instruction"], expected)

    def test_names(self):
        for text, name in (("Flutter reviewer", "flutter_reviewer"), ("3d-printer", "agent_3d_printer"),
                           ("../x", "x"), ("User", "agent_user"), ("агент", "agent"), ("a" * 300, "a" * 60)):
            with self.subTest(text):
                self.assertEqual(agent_name(text), name)
                self.assertTrue(is_agent_name(name))

    def test_what_gives_no_draft(self):
        for prompt in ("", "   ", "x" * (agent_generator.MAX_REQUEST_CHARS + 1)):
            with self.subTest(len(prompt)), self.assertRaises(GenerateError):
                generate(prompt, 1, [])
        for content in ("no json", "{not json}", "[]", json.dumps({**DRAFT, "instruction": " "}),
                        json.dumps({"name": "x"}), json.dumps({**DRAFT, "name": 3})):
            with self.subTest(content), _answering(content):
                with self.assertRaisesRegex(GenerateError, "did not return an agent"):
                    generate("Do it.", 1, [])
        with patch("shared.utils.provider_keys.completion", return_value=SimpleNamespace(choices=[])):
            with self.assertRaisesRegex(GenerateError, "did not return an agent"):
                generate("Do it.", 1, [])
        # The provider's error, which can hold a key or an address, is not shown
        with patch("shared.utils.provider_keys.completion", side_effect=RuntimeError("sk-secret at host")):
            with self.assertRaises(GenerateError) as raised:
                generate("Do it.", 1, [])
        self.assertNotIn("sk-secret", str(raised.exception))
        with patch.dict(os.environ, {"SKILL_GENERATOR_MODEL": "", "EVAL_IMPROVE_MODEL": "", "EVAL_JUDGE_MODEL": ""}):
            with self.assertRaisesRegex(GenerateError, "SKILL_GENERATOR_MODEL"):
                generate("Do it.", 1, [])


class TestRoute(_Database, unittest.TestCase):

    def setUp(self):
        super().setUp()
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        # A free name has no rows of an old agent in any table, and saving keeps a version
        Base.metadata.create_all(self.Session.kw["bind"])
        session = self.Session()
        session.add(Project(id=1, name="P", workspace_id=1))
        session.commit()
        session.close()

    def _generate(self, body):
        return self.client.post("/dashboard/api/agents/generate", json=body)

    def _agents(self):
        session = self.Session()
        try:
            return {a.name: a for a in session.query(AgentConfig)}
        finally:
            session.close()

    def test_the_draft_is_not_saved_and_can_be(self):
        self._save(skill_md(name="dart-style", description="Use when reviewing Dart."))
        with _answering(json.dumps(DRAFT)):
            response = self._generate({"prompt": "Review Flutter code.", "project_id": 1})
        self.assertEqual(response.status_code, 200, response.text)
        draft = response.json()
        self.assertEqual((draft["name"], draft["skills"]), ("flutter_reviewer", ["dart-style"]))
        self.assertIn("Written by openai/gpt-test", draft["notes"][0])
        self.assertIn("made-up", draft["notes"][1])
        self.assertNotIn("left_out", draft)
        self.assertEqual(self._agents(), {})

        # As an app saves it: the agent's fields in the form of POST /dashboard/api/agents
        form = {key: draft[key] for key in ("name", "type", "description", "instruction", "model_name")}
        saved = self.client.post("/dashboard/api/agents", data={
            **form, "project_id": "1", "tool_config": json.dumps(draft["tool_config"])})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()["success"])
        self.assertEqual(json.loads(self._agents()["flutter_reviewer"].tool_config), {"skills": ["dart-style"]})

    def test_a_taken_name_gets_a_number(self):
        session = self.Session()
        session.add_all([AgentConfig(name=name, type="llm", project_id=1)
                         for name in ("flutter_reviewer", "flutter_reviewer_2")])
        session.commit()
        session.close()
        with _answering(json.dumps(DRAFT)):
            self.assertEqual(self._generate({"prompt": "Review."}).json()["name"], "flutter_reviewer_3")

    def test_a_name_with_a_folder_or_an_old_agents_rows_is_not_free(self):
        # For a platform administrator in the default workspace too, who may type such a name
        session = self.Session()
        session.add(EvalCase(agent_name="flutter_reviewer_2", input="q", expected_output="a"))
        session.commit()
        session.close()
        with _answering(json.dumps(DRAFT)), \
                patch("shared.utils.dashboard.dashboard_server.has_code_folder",
                      side_effect=lambda _, name: name == "flutter_reviewer"):
            self.assertEqual(self._generate({"prompt": "Review."}).json()["name"], "flutter_reviewer_3")

    def test_refusals(self):
        with _answering(json.dumps(DRAFT)) as completion:
            for body in ({"prompt": ""}, {"request": "x"}, {"prompt": 3}, [], {"prompt": "x", "project_id": "p"}):
                with self.subTest(body):
                    self.assertEqual(self._generate(body).status_code, 400)
            self.assertEqual(self._generate({"prompt": "x", "project_id": 99}).status_code, 404)
            self.admin = False
            self.assertEqual(self._generate({"prompt": "Do it."}).status_code, 403)
        completion.assert_not_called()


if __name__ == "__main__":
    unittest.main()
