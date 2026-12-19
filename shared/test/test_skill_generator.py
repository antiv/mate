#!/usr/bin/env python3
"""
The skill generator (#498, Agent Skills 6.6): a model drafts a SKILL.md and its
references/ files from what a person says the skill should do, on the workspace's key.
The draft is checked and shown; nothing is saved.
"""

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from shared.test.test_skills import _Database, skill_md
from shared.utils import skill_generator
from shared.utils.models import Skill
from shared.utils.skill_generator import GenerateError, generate


def _reply(content: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


DRAFT = {"skill_md": skill_md(name="returns", description="Answer questions about returns.",
                              body="Read references/policy.md."),
         "files": {"references/policy.md": "30 days.", "scripts/run.py": "print(1)", "README.md": "x"}}


class TestGenerate(unittest.TestCase):

    def setUp(self):
        patcher = patch.dict(os.environ, {"SKILL_GENERATOR_MODEL": "openai/gpt-test"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_draft_holds_skill_md_and_references_only(self):
        with patch("shared.utils.provider_keys.completion",
                   return_value=_reply("Here it is:\n" + json.dumps(DRAFT))) as completion:
            draft = generate("  Answer questions about our returns.  ", 7)
        self.assertEqual(draft["skill_md"], DRAFT["skill_md"])
        self.assertEqual(draft["files"], {"references/policy.md": "30 days."})
        self.assertEqual(sorted(draft["left_out"]), ["README.md", "scripts/run.py"])
        self.assertEqual(draft["model"], "openai/gpt-test")
        context = completion.call_args.args[0]
        # On the key of the workspace the skill is for
        self.assertEqual((context.workspace_id, context.agent_name), (7, None))
        prompt = completion.call_args.kwargs["messages"][0]["content"]
        self.assertIn("<request>\nAnswer questions about our returns.\n</request>", prompt)
        self.assertEqual(completion.call_args.kwargs["model"], "openai/gpt-test")
        # LiteLLM refuses any but the default for some models (gpt-5, Claude Opus 4.7)
        self.assertNotIn("temperature", completion.call_args.kwargs)

    def test_the_model_falls_back_to_the_improver(self):
        with patch.dict(os.environ, {"SKILL_GENERATOR_MODEL": "", "EVAL_IMPROVE_MODEL": "m-improve",
                                     "EVAL_JUDGE_MODEL": "m-judge"}):
            self.assertEqual(skill_generator.generator_model(), "m-improve")
        with patch.dict(os.environ, {"SKILL_GENERATOR_MODEL": "", "EVAL_IMPROVE_MODEL": "", "EVAL_JUDGE_MODEL": ""}):
            self.assertIsNone(skill_generator.generator_model())
            with self.assertRaisesRegex(GenerateError, "SKILL_GENERATOR_MODEL"):
                generate("Do it.", 1)

    def test_what_gives_no_draft(self):
        for request in ("", "   ", "x" * (skill_generator.MAX_REQUEST_CHARS + 1)):
            with self.subTest(len(request)), self.assertRaises(GenerateError):
                generate(request, 1)
        for content in ("no json here", "{not json}", json.dumps({"files": {}}), json.dumps({"skill_md": 3})):
            with self.subTest(content), patch("shared.utils.provider_keys.completion", return_value=_reply(content)):
                with self.assertRaisesRegex(GenerateError, "did not return a skill"):
                    generate("Do it.", 1)
        # The provider's error, which can hold a key or an address, is not shown
        with patch("shared.utils.provider_keys.completion", side_effect=RuntimeError("sk-secret at host")):
            with self.assertRaises(GenerateError) as raised:
                generate("Do it.", 1)
        self.assertNotIn("sk-secret", str(raised.exception))


class TestRoute(_Database, unittest.TestCase):

    def _generate(self, body):
        return self.client.post("/dashboard/api/skills/generate", json=body)

    def test_the_draft_is_checked_and_not_saved(self):
        with patch.dict(os.environ, {"SKILL_GENERATOR_MODEL": "openai/gpt-test"}), \
                patch("shared.utils.provider_keys.completion", return_value=_reply(json.dumps(DRAFT))):
            response = self._generate({"request": "Answer questions about returns."})
        self.assertEqual(response.status_code, 200, response.text)
        check = response.json()["check"]
        self.assertTrue(check["ok"])
        self.assertEqual((check["name"], check["files"]), ("returns", {"references/policy.md": "30 days."}))
        self.assertIn("Written by openai/gpt-test", check["notes"][0])
        self.assertTrue(any("scripts/run.py" in note for note in check["notes"]))
        session = self.Session()
        self.assertEqual(session.query(Skill).count(), 0)
        session.close()

    def test_refusals(self):
        with patch.dict(os.environ, {"SKILL_GENERATOR_MODEL": "openai/gpt-test"}):
            self.assertEqual(self._generate({"request": ""}).status_code, 400)
            self.assertEqual(self._generate({"text": "x"}).status_code, 400)
            self.admin = False
            self.assertEqual(self._generate({"request": "Do it."}).status_code, 403)

    def test_the_page_names_the_model(self):
        with patch.dict(os.environ, {"SKILL_GENERATOR_MODEL": "openai/gpt-test"}):
            page = self.client.get("/dashboard/skills")
        self.assertEqual(page.status_code, 200)
        self.assertIn("openai/gpt-test", page.text)
        with patch.dict(os.environ, {"SKILL_GENERATOR_MODEL": "", "EVAL_IMPROVE_MODEL": "", "EVAL_JUDGE_MODEL": ""}):
            page = self.client.get("/dashboard/skills")
        self.assertIn("Set <code class=\"m-code\">SKILL_GENERATOR_MODEL</code>", page.text)


if __name__ == "__main__":
    unittest.main()
