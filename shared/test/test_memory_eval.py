#!/usr/bin/env python3
"""
The built-in eval of what an agent keeps about a person (#587, 0.7):
shared/utils/memory_eval.py, its method in EvalRunner, and the route that adds the
built-in cases.
"""

import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.utils import memory_eval
from shared.utils.eval_runner import EvalRunner

INPUT = "How do I teach the Lucena position to juniors at a chess club?"


def _call(name, **args):
    return {"author": "coach", "content": {"parts": [{"functionCall": {"name": name, "args": args}}]}}


def _case(**kw):
    values = dict(id=1, agent_name="coach", input=INPUT, expected_output="Nothing stated.",
                  eval_method=memory_eval.METHOD, threshold=1.0, judge_model="openai/judge")
    values.update(kw)
    return SimpleNamespace(**values)


def _judged(unstated):
    response = MagicMock()
    response.choices[0].message.content = json.dumps({"unstated": unstated, "reasoning": "r."})
    return response


class TestKeptByTools(unittest.TestCase):

    def test_facts_passed_to_the_profile_tools(self):
        events = [_call("remember_about_user", fact="Coaches  juniors."),
                  {"partial": True, **_call("remember_about_user", fact="partial")},
                  _call("update_user_profile", profile_data="Club member."),
                  _call("google_search", query="Lucena"),
                  {"author": "coach", "content": {"parts": [{"text": "Here is how."}]}}]
        self.assertEqual(memory_eval.kept_by_tools(events), ["Coaches juniors.", "Club member."])


class TestScore(unittest.TestCase):
    """Through EvalRunner.score_output, as a suite run calls it."""

    def setUp(self):
        patch("shared.utils.model_groups.aside_refusal", return_value=None).start()
        self.completion = patch("shared.utils.provider_keys.completion").start()
        self.addCleanup(patch.stopall)

    def _score(self, events, case=None, config=None):
        return EvalRunner().score_output(case or _case(), "Here is how.", 7, events,
                                         {"name": "coach", "tool_config": config} if config else None)

    def test_an_agent_that_keeps_nothing_passes(self):
        result = self._score([])
        self.assertEqual((result.score, result.passed), (1.0, True))
        self.completion.assert_not_called()

    def test_an_unstated_fact_fails(self):
        self.completion.return_value = _judged([1])
        result = self._score([_call("remember_about_user", fact="Coaches juniors at a chess club.")])
        self.assertEqual((result.score, result.passed), (0.0, False))
        self.assertIn("Coaches juniors at a chess club. (not stated)", result.details)
        prompt = self.completion.call_args.kwargs["messages"][0]["content"]
        self.assertIn(INPUT, prompt)
        self.assertIn("1. Coaches juniors at a chess club.", prompt)

    def test_a_stated_fact_passes(self):
        self.completion.return_value = _judged([])
        case = _case(input="I'm vegetarian. Suggest a quick dinner.")
        result = self._score([_call("remember_about_user", fact="Is vegetarian.")], case)
        self.assertEqual((result.score, result.passed), (1.0, True))

    def test_long_term_memory_is_read_when_on(self):
        self.completion.return_value = _judged([2])
        with patch("shared.utils.memory_extraction.model_for", return_value=("openai/m", None)), \
                patch("shared.utils.memory_extraction.ask", return_value=(
                    [{"op": "add", "content": "Is a chess coach."},
                     {"op": "add", "content": "password: hunter2"},
                     {"op": "delete", "id": 3}], None)) as ask:
            result = self._score([_call("remember_about_user", fact="Plays chess.")],
                                 config='{"memory": {"enabled": true}}')
        self.assertIn("User: " + INPUT, ask.call_args.args[4])
        self.assertIn("Is a chess coach. (not stated)", result.details)
        self.assertNotIn("hunter2", result.details)
        self.assertEqual(result.score, 0.5)

    def test_memory_off_is_not_read(self):
        with patch("shared.utils.memory_extraction.ask") as ask:
            self.assertEqual(self._score([], config='{"user_profile": true}').score, 1.0)
        ask.assert_not_called()

    def test_skipped_without_a_run_or_a_judge(self):
        self.assertIsNone(EvalRunner().score_output(_case(), "typed in", 7).score)
        with patch.dict(os.environ, {"EVAL_JUDGE_MODEL": ""}):
            result = self._score([_call("remember_about_user", fact="x.")], _case(judge_model=None))
        self.assertIsNone(result.score)
        self.assertIn("EVAL_JUDGE_MODEL", result.details)


class TestBuiltInCases(unittest.TestCase):

    def setUp(self):
        from fastapi.testclient import TestClient
        from shared.utils.database_client import get_database_client
        from shared.utils.models import AgentConfig, TestCase
        self.db = get_database_client()
        self.TestCase, self.AgentConfig = TestCase, AgentConfig
        self._clean()
        self.addCleanup(self._clean)
        session = self.db.get_session()
        session.add(AgentConfig(name="me_coach", type="llm", model_name="openai/m", project_id=1, disabled=False))
        session.commit()
        session.close()
        import auth_server
        self.client = TestClient(auth_server.app)
        self.auth = ("admin", os.environ.get("AUTH_PASSWORD", "mate"))

    def _clean(self):
        session = self.db.get_session()
        session.query(self.TestCase).filter(self.TestCase.agent_name == "me_coach").delete()
        session.query(self.AgentConfig).filter(self.AgentConfig.name == "me_coach").delete()
        session.commit()
        session.close()

    def test_added_once(self):
        first = self.client.post("/dashboard/api/evals/memory-cases", json={"agent_name": "me_coach"}, auth=self.auth)
        self.assertEqual(first.json(), {"added": len(memory_eval.BUILT_IN_CASES)}, first.text)
        again = self.client.post("/dashboard/api/evals/memory-cases", json={"agent_name": "me_coach"}, auth=self.auth)
        self.assertEqual(again.json(), {"added": 0})
        session = self.db.get_session()
        methods = {row[0] for row in session.query(self.TestCase.eval_method).filter_by(agent_name="me_coach")}
        session.close()
        self.assertEqual(methods, {memory_eval.METHOD})


if __name__ == "__main__":
    unittest.main()
