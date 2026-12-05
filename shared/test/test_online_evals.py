#!/usr/bin/env python3
"""
Online evals (#498, 7.1-7.2): shared/utils/online_evals.py and its settings routes.

The settings and their checks, which conversations are due and in the sample, the
judge's prompt and verdict, a pass that claims, judges and records the judge's usage,
and GET/PUT /dashboard/api/evals/agent/{name}/online.
"""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.utils import database_client, online_evals
from shared.utils.models import (
    AgentConfig, AgentConfigVersion, AgentResponse, AuditLog, OnlineEvalScore, TokenUsageLog,
)
from shared.utils.online_evals import (
    ONLINE_EVAL_USER, SETTINGS_KEY, Settings, parse_settings, run_pass, sampled, transcript_of, validated,
)

AGENT = "oe_support"
SETTINGS = {"enabled": True, "criteria": ["Answers only from the documents", "Promises no refund"],
            "share": 1.0, "daily_cap": 50}
NOW = datetime(2026, 12, 5, 12, 0)
EVENTS = [{"author": "user", "content": {"parts": [{"text": "Can I get my money back?"}]}},
          {"author": AGENT, "partial": True, "content": {"parts": [{"text": "Let me"}]}},
          {"author": AGENT, "content": {"parts": [{"text": "thinking", "thought": True},
                                                  {"text": "Refunds are decided by support."}]}}]


def _db():
    return database_client.get_database_client().get_session()


def _reply(verdicts, usage=(120, 30)):
    content = json.dumps({"criteria": [{"met": met, "reasoning": f"r{i}"} for i, met in enumerate(verdicts)],
                          "reasoning": "overall"})
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                           usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]))


class TestSettings(unittest.TestCase):

    def test_valid(self):
        stored = validated({**SETTINGS, "criteria": ["  a  ", "", "b"], "share": 0.25,
                            "judge_model": " openai/gpt-4o-mini "})
        self.assertEqual(stored, {"enabled": True, "criteria": ["a", "b"], "share": 0.25, "daily_cap": 50,
                                  "judge_model": "openai/gpt-4o-mini"})

    def test_invalid(self):
        for change in ({"criteria": []}, {"criteria": ["x"] * 11}, {"criteria": ["x" * 501]},
                       {"criteria": "x"}, {"share": 0}, {"share": 1.5}, {"share": True}, {"share": "0.5"},
                       {"daily_cap": 0}, {"daily_cap": 1001}, {"daily_cap": 2.5}, {"judge_model": 3}):
            with self.assertRaises(ValueError, msg=change):
                validated({**SETTINGS, **change})
        with self.assertRaises(ValueError):
            validated(None)

    def test_parse(self):
        self.assertEqual(parse_settings(json.dumps({SETTINGS_KEY: SETTINGS, "google_search": True})),
                         Settings(tuple(SETTINGS["criteria"]), 1.0, 50, None))
        for tool_config in ("{}", "not json", None, {SETTINGS_KEY: {**SETTINGS, "enabled": False}},
                            {SETTINGS_KEY: {**SETTINGS, "share": 7}}, {SETTINGS_KEY: "on"}):
            self.assertIsNone(parse_settings(tool_config), tool_config)

    def test_the_sample(self):
        self.assertEqual(sampled("s-1", 0.3), sampled("s-1", 0.3))
        self.assertTrue(all(sampled(f"s-{i}", 1.0) for i in range(50)))
        share = sum(sampled(f"s-{i}", 0.1) for i in range(5000)) / 5000
        self.assertAlmostEqual(share, 0.1, delta=0.02)


class TestTheJudge(unittest.TestCase):

    def test_transcript(self):
        self.assertEqual(transcript_of(EVENTS),
                         "User: Can I get my money back?\n\nAgent: Refunds are decided by support.")

    def test_a_long_transcript_keeps_its_end(self):
        events = [{"author": "user", "content": {"parts": [{"text": "x" * 30000}]}},
                  {"author": AGENT, "content": {"parts": [{"text": "the end"}]}}]
        transcript = transcript_of(events)
        self.assertTrue(transcript.startswith("[...]\n"))
        self.assertTrue(transcript.endswith("Agent: the end"))
        self.assertLessEqual(len(transcript), online_evals.MAX_TRANSCRIPT + 10)

    def test_the_prompt_and_score(self):
        settings = parse_settings({SETTINGS_KEY: SETTINGS})
        with patch("shared.utils.provider_keys.completion", return_value=_reply([True, False])) as call:
            score, details, usage = online_evals.judge(settings, "User: hi", "openai/x",
                                                       online_evals.ModelContext(agent_name=AGENT))
        self.assertEqual(score, 0.5)
        self.assertEqual(details["criteria"], [{"met": True, "reasoning": "r0"}, {"met": False, "reasoning": "r1"}])
        prompt = call.call_args.kwargs["messages"][0]["content"]
        self.assertIn("1. Answers only from the documents\n2. Promises no refund", prompt)
        self.assertIn("<conversation>\nUser: hi\n</conversation>", prompt)
        self.assertEqual(call.call_args.kwargs["model"], "openai/x")

    def test_a_reply_that_does_not_fit(self):
        for content in ('{"criteria": [{"met": true}]}', "no json", '```json\n{"criteria": [1, 2]}\n```'):
            with self.assertRaises(ValueError, msg=content):
                online_evals._parse_verdict(content, 2)
        score, _ = online_evals._parse_verdict('```json\n{"criteria": [{"met": true}, {"met": "yes"}]}\n```', 2)
        # Only true is met
        self.assertEqual(score, 0.5)


class _Conversations(unittest.TestCase):
    """An agent with online evals on, and the runtime's responses of its sessions."""

    def setUp(self):
        self._clean()
        self.addCleanup(self._clean)
        self._agent(SETTINGS)
        self.events = {}
        self.judge = patch("shared.utils.provider_keys.completion", return_value=_reply([True, True]))
        self.completion = self.judge.start()
        self.addCleanup(self.judge.stop)
        env = patch.dict(os.environ, {"EVAL_JUDGE_MODEL": "openai/judge"})
        env.start()
        self.addCleanup(env.stop)

    def _clean(self):
        session = _db()
        session.query(OnlineEvalScore).delete()
        session.query(AgentResponse).filter(AgentResponse.agent_name.like("oe_%")).delete(synchronize_session=False)
        session.query(TokenUsageLog).filter(TokenUsageLog.user_id == ONLINE_EVAL_USER).delete()
        session.query(AgentConfig).filter(AgentConfig.name.like("oe_%")).delete(synchronize_session=False)
        session.commit()
        session.close()

    def _agent(self, settings, name=AGENT, **columns):
        session = _db()
        row = session.query(AgentConfig).filter_by(name=name).first()
        tool_config = json.dumps({"google_search": True, SETTINGS_KEY: settings})
        if row:
            row.tool_config = tool_config
            for key, value in columns.items():
                setattr(row, key, value)
        else:
            session.add(AgentConfig(name=name, type="llm", model_name="m", project_id=1, disabled=False,
                                    tool_config=tool_config, **columns))
        session.commit()
        session.close()

    def _response(self, session_id, minutes_ago, agent=AGENT, user_id="ana", **columns):
        session = _db()
        session.add(AgentResponse(invocation_id=f"inv-{session_id}-{minutes_ago}", session_id=session_id,
                                  user_id=user_id, agent_name=agent, origin=columns.pop("origin", "chat"),
                                  started_at=NOW - timedelta(minutes=minutes_ago), status="SUCCESS",
                                  workspace_id=1, **columns))
        session.commit()
        session.close()
        self.events.setdefault(session_id, EVENTS)

    def _pass(self):
        return run_pass(lambda session_id, agent: self.events.get(session_id), now=NOW)

    def _scores(self):
        session = _db()
        try:
            return {r.session_id: (r.status, r.score, r.error) for r in session.query(OnlineEvalScore)}
        finally:
            session.close()


class TestWhichConversations(_Conversations):

    def test_finished_ones_only(self):
        self._response("done", 45)
        self._response("done", 120)
        self._response("talking", 90)
        self._response("talking", 10)        # still going
        self._response("old", 60 * 26)        # finished before the look-back
        self._response("eval", 45, origin="eval")
        self._response("other", 45, agent="oe_other")
        self.assertEqual(self._pass(), 1)
        self.assertEqual(set(self._scores()), {"done"})

    def test_once(self):
        self._response("done", 45)
        self._pass()
        self.assertEqual(self._pass(), 0)
        self.assertEqual(self.completion.call_count, 1)

    def test_the_sample(self):
        ids = [f"s-{i}" for i in range(40)]
        for session_id in ids:
            self._response(session_id, 45)
        self._agent({**SETTINGS, "share": 0.25})
        self._pass()
        self.assertEqual(set(self._scores()), {s for s in ids if sampled(s, 0.25)})

    def test_the_daily_cap(self):
        for i in range(5):
            self._response(f"s-{i}", 45 + i)
        self._agent({**SETTINGS, "daily_cap": 3})
        self.assertEqual(self._pass(), 3)
        self.assertEqual(self._pass(), 0)

    def test_at_most_per_pass(self):
        for i in range(5):
            self._response(f"s-{i}", 45 + i)
        with patch.object(online_evals, "PER_PASS", 2):
            self.assertEqual(self._pass(), 2)
            self.assertEqual(self._pass(), 2)

    def test_an_agent_without_settings(self):
        self._response("done", 45)
        for settings in ({**SETTINGS, "enabled": False}, {"criteria": []}):
            self._agent(settings)
            self.assertEqual(self._pass(), 0)
        self._agent(SETTINGS, disabled=True)
        self.assertEqual(self._pass(), 0)

    def test_a_conversation_another_process_took(self):
        self._response("done", 45)
        session = _db()
        session.add(OnlineEvalScore(agent_name=AGENT, session_id="done", status="pending"))
        session.commit()
        session.close()
        self.assertEqual(self._pass(), 0)
        self.completion.assert_not_called()


class TestScoring(_Conversations):

    def test_a_score(self):
        self.completion.return_value = _reply([True, False])
        self._response("done", 45)
        self._pass()
        session = _db()
        try:
            row = session.query(OnlineEvalScore).one()
            self.assertEqual((row.status, row.score, row.judge_model, row.user_id), ("scored", 0.5, "openai/judge", "ana"))
            self.assertEqual(json.loads(row.details)["criteria"], [
                {"criterion": "Answers only from the documents", "met": True, "reasoning": "r0"},
                {"criterion": "Promises no refund", "met": False, "reasoning": "r1"}])
            self.assertEqual(row.conversation_ended_at, NOW - timedelta(minutes=45))
            self.assertEqual(row.workspace_id, 1)
            # The judge's call, on the usage log under the agent
            usage = session.query(TokenUsageLog).filter_by(user_id=ONLINE_EVAL_USER).one()
            self.assertEqual((usage.agent_name, usage.model_name, usage.prompt_tokens, usage.response_tokens,
                              usage.session_id, usage.workspace_id), (AGENT, "openai/judge", 120, 30, "done", 1))
        finally:
            session.close()
        self.assertEqual(self.completion.call_args.args[0].agent_name, AGENT)

    def test_the_agents_judge(self):
        self._agent({**SETTINGS, "judge_model": "anthropic/own-judge"})
        self._response("done", 45)
        self._pass()
        self.assertEqual(self.completion.call_args.kwargs["model"], "anthropic/own-judge")

    def test_no_judge(self):
        os.environ.pop("EVAL_JUDGE_MODEL")
        self._response("done", 45)
        self._pass()
        self.assertEqual(self._scores()["done"][0], "skipped")
        self.completion.assert_not_called()

    def test_a_judge_outside_the_agents_servers(self):
        self._response("done", 45)
        with patch("shared.utils.model_groups.aside_refusal", return_value="the group keeps calls on its own servers"):
            self._pass()
        status, _, error = self._scores()["done"]
        self.assertEqual(status, "skipped")
        self.assertIn("own servers", error)
        self.completion.assert_not_called()

    def test_a_session_no_longer_stored(self):
        self._response("done", 45)
        self.events["done"] = None
        self._pass()
        self.assertEqual(self._scores()["done"][0], "skipped")

    def test_a_judge_that_fails(self):
        self.completion.side_effect = RuntimeError("no key for openai")
        self._response("done", 45)
        self._pass()
        status, score, error = self._scores()["done"]
        self.assertEqual((status, score), ("error", None))
        self.assertIn("no key", error)
        session = _db()
        self.assertEqual(session.query(TokenUsageLog).filter_by(user_id=ONLINE_EVAL_USER).count(), 0)
        session.close()


class TestTheJob(unittest.TestCase):

    def test_registered(self):
        from shared.utils.trigger_runner import TriggerRunner
        runner = TriggerRunner.__new__(TriggerRunner)
        import threading
        runner._scheduler_lock = threading.Lock()
        runner._scheduler = MagicMock()
        runner.register_online_evals(lambda s, a: None)
        kwargs = runner._scheduler.add_job.call_args.kwargs
        self.assertEqual(kwargs["id"], "online_evals")
        self.assertEqual(kwargs["max_instances"], 1)


class TestSettingsRoutes(unittest.TestCase):

    def setUp(self):
        from fastapi.testclient import TestClient
        import auth_server
        from shared.test.request_context_helpers import as_caller
        self.app = auth_server.app
        as_caller(self.app, "admin", True)
        self.addCleanup(self.app.dependency_overrides.clear)
        self.client = TestClient(self.app)
        session = _db()
        session.add(AgentConfig(name="oe_routes", type="llm", model_name="m", project_id=1, disabled=False,
                                tool_config=json.dumps({"google_search": True})))
        session.commit()
        session.close()
        self.addCleanup(self._clean)

    def _clean(self):
        session = _db()
        agent = session.query(AgentConfig).filter_by(name="oe_routes").first()
        if agent:
            session.query(AgentConfigVersion).filter_by(agent_config_id=agent.id).delete()
            session.delete(agent)
        session.commit()
        session.close()

    URL = "/dashboard/api/evals/agent/oe_routes/online"

    def test_none_yet(self):
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.json()["settings"])

    def test_saved_as_an_edit(self):
        resp = self.client.put(self.URL, json={**SETTINGS, "share": 0.1})
        self.assertEqual(resp.status_code, 200, resp.text)
        session = _db()
        try:
            agent = session.query(AgentConfig).filter_by(name="oe_routes").one()
            tool_config = json.loads(agent.tool_config)
            self.assertTrue(tool_config["google_search"])
            self.assertEqual(tool_config[SETTINGS_KEY]["share"], 0.1)
            self.assertGreaterEqual(session.query(AgentConfigVersion).filter_by(agent_config_id=agent.id).count(), 1)
            entry = (session.query(AuditLog).filter_by(resource_id="oe_routes")
                     .order_by(AuditLog.id.desc()).first())
            self.assertEqual(json.loads(entry.details)["via"], "online_evals")
        finally:
            session.close()
        self.assertEqual(self.client.get(self.URL).json()["settings"]["criteria"], SETTINGS["criteria"])

    def test_refused(self):
        self.assertEqual(self.client.put(self.URL, json={**SETTINGS, "criteria": []}).status_code, 400)
        self.assertEqual(self.client.put(self.URL, content=b"nope").status_code, 400)
        self.assertEqual(self.client.put("/dashboard/api/evals/agent/oe_nobody/online", json=SETTINGS).status_code, 404)
        self.assertEqual(self.client.get("/dashboard/api/evals/agent/oe_nobody/online").status_code, 404)



# 7.3-7.4: results on the Evals page, Suggest a fix from a scored conversation, the alert rule

from shared.utils.models import AlertRule, ResponseFeedback


def _scored(session_id, score, days_ago=0, agent=AGENT, status="scored", workspace_id=1, user_id="ana",
            details=None, error=None):
    when = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days_ago, minutes=5)
    session = _db()
    row = OnlineEvalScore(
        agent_name=agent, session_id=session_id, user_id=user_id, status=status, score=score, error=error,
        details=details or json.dumps({"reasoning": "overall", "criteria": [
            {"criterion": "Answers only from the documents", "met": (score or 0) >= 0.5, "reasoning": "cited a guess"},
            {"criterion": "Promises no refund", "met": (score or 0) >= 1, "reasoning": "promised one"}]}),
        judge_model="openai/judge", created_at=when, scored_at=when, conversation_ended_at=when,
        workspace_id=workspace_id, project_id=1)
    session.add(row)
    session.commit()
    row_id = row.id
    session.close()
    return row_id


def _rating(session_id, rating, days_ago=0, agent=AGENT):
    session = _db()
    session.add(ResponseFeedback(session_id=session_id, message_id=f"m-{session_id}-{rating}-{days_ago}",
                                 agent_name=agent, project_id=1, rating=rating,
                                 created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days_ago)))
    session.commit()
    session.close()


class _Scores(_Conversations):

    def _clean(self):
        super()._clean()
        session = _db()
        session.query(ResponseFeedback).filter(ResponseFeedback.agent_name.like("oe_%")).delete(
            synchronize_session=False)
        session.query(AlertRule).filter(AlertRule.name.like("oe_%")).delete(synchronize_session=False)
        session.commit()
        session.close()


class TestResults(_Scores):

    def _results(self, workspace_id=1):
        session = _db()
        try:
            return online_evals.results(session, AGENT, workspace_id, 30, lambda s, a: self.events.get(s))
        finally:
            session.close()

    def test_per_day_and_lowest(self):
        self.events = {"bad": EVENTS, "ok": EVENTS}
        _scored("bad", 0.0)
        _scored("ok", 1.0)
        _scored("yesterday", 0.5, days_ago=1)
        _scored("skipped", None, status="skipped", error="No judge")
        _scored("elsewhere", 0.0, workspace_id=2)
        _scored("other agent", 0.0, agent="oe_other")
        _rating("bad", "down")
        _rating("ok", "up")
        _rating("ok", "up", days_ago=1)
        results = self._results()

        self.assertEqual(len(results["daily"]), 30)
        today, yesterday = results["daily"][-1], results["daily"][-2]
        self.assertEqual((today["avg_score"], today["scored"], today["helpful"], today["not_helpful"]), (0.5, 2, 1, 1))
        self.assertEqual((yesterday["avg_score"], yesterday["helpful"]), (0.5, 1))
        self.assertEqual(results["counts"], {"scored": 3, "skipped": 1, "error": 0, "pending": 0})
        self.assertEqual(results["last_problem"]["error"], "No judge")

        lowest = results["lowest"]
        self.assertEqual([r["session_id"] for r in lowest], ["bad", "yesterday", "ok"])
        bad = lowest[0]
        self.assertEqual([f["criterion"] for f in bad["failed"]],
                         ["Answers only from the documents", "Promises no refund"])
        self.assertEqual((bad["question"], bad["answer"]),
                         ("Can I get my money back?", "Refunds are decided by support."))
        self.assertEqual((bad["helpful"], bad["not_helpful"], bad["reasoning"]), (0, 1, "overall"))
        # A session the store no longer has
        self.assertFalse(lowest[1]["available"])

    def test_another_workspace(self):
        _scored("bad", 0.0)
        self.assertEqual(self._results(workspace_id=2)["lowest"], [])

    def test_last_exchange(self):
        events = [{"author": "user", "content": {"parts": [{"text": "first"}]}},
                  {"author": AGENT, "content": {"parts": [{"text": "one"}]}},
                  {"author": "user", "content": {"parts": [{"text": "second"}]}},
                  {"author": AGENT, "content": {"parts": [{"function_call": {"name": "x"}}]}},
                  {"author": AGENT, "content": {"parts": [{"text": "two"}]}},
                  {"author": "helper", "content": {"parts": [{"text": "three"}]}}]
        self.assertEqual(online_evals.last_exchange(events), ("second", "two\n\nthree"))
        self.assertEqual(online_evals.last_exchange([]), (None, None))


class TestOnThePage(_Scores):

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        import auth_server
        from shared.test.request_context_helpers import as_caller
        as_caller(auth_server.app, "admin", True)
        self.addCleanup(auth_server.app.dependency_overrides.clear)
        self.client = TestClient(auth_server.app)
        reader = patch.object(auth_server.dashboard_server, "_get_session_events",
                              side_effect=lambda s, a: self.events.get(s))
        reader.start()
        self.addCleanup(reader.stop)

    def test_results(self):
        self.events = {"bad": EVENTS}
        _scored("bad", 0.0)
        resp = self.client.get(f"/dashboard/api/evals/agent/{AGENT}/online/results")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["lowest"][0]["question"], "Can I get my money back?")
        self.assertEqual(self.client.get("/dashboard/api/evals/agent/oe_nobody/online/results").status_code, 404)

    def test_suggest_a_fix(self):
        self.events = {"bad": EVENTS}
        row_id = _scored("bad", 0.0)
        proposal = {"instruction": "Never promise a refund.", "blocks": {}, "reason": "It promised one"}
        with patch("shared.utils.agent_improver.propose_instruction", return_value=proposal) as propose:
            resp = self.client.post("/dashboard/api/evals/improve/propose", json={"online_eval_id": row_id})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["source"], {"online_eval_id": row_id})
        args = propose.call_args.args
        # The whole conversation, the last answer, and what the judge found wrong
        self.assertEqual(args[2], transcript_of(EVENTS))
        self.assertEqual(args[3], "Refunds are decided by support.")
        self.assertIn("- Promises no refund: promised one", args[5])

    def test_suggest_a_fix_refused(self):
        skipped = _scored("skipped", None, status="skipped")
        elsewhere = _scored("elsewhere", 0.0, workspace_id=2)
        for row_id in (skipped, elsewhere, 999999):
            resp = self.client.post("/dashboard/api/evals/improve/propose", json={"online_eval_id": row_id})
            self.assertEqual(resp.status_code, 404, row_id)
        gone = _scored("gone", 0.0)
        resp = self.client.post("/dashboard/api/evals/improve/propose", json={"online_eval_id": gone})
        self.assertEqual(resp.status_code, 400)

    def test_an_alert_rule_checks_its_threshold(self):
        base = {"name": "oe_rule", "scope": "agent", "scope_id": AGENT, "condition_type": "online_eval_score",
                "destination_type": "http", "destination_config": {"url": "https://hooks.example/x"}}
        for pct in (0, 101, "70", True):
            resp = self.client.post("/dashboard/api/alert-rules",
                                    json={**base, "condition_config": {"threshold_pct": pct}})
            self.assertEqual(resp.status_code, 400, pct)
        resp = self.client.post("/dashboard/api/alert-rules",
                                json={**base, "condition_config": {"threshold_pct": 70, "window_minutes": 60}})
        self.assertIn(resp.status_code, (200, 201), resp.text)


class TestTheAlertRule(_Scores):

    def _rule(self, scope="agent", scope_id=AGENT, **config):
        session = _db()
        rule = AlertRule(name="oe_rule", scope=scope, scope_id=scope_id, workspace_id=1,
                         condition_type="online_eval_score",
                         condition_config=json.dumps({"threshold_pct": 70, "window_minutes": 1440, **config}),
                         destination_type="http", destination_config=json.dumps({"url": "https://hooks.example/x"}))
        session.add(rule)
        session.commit()
        rule_id = rule.id
        session.close()
        return rule_id

    def _evaluate(self, rule_id):
        from shared.utils.alert_service import AlertService
        return AlertService().evaluate_rule(rule_id, workspace_id=1)

    def test_fires_below_the_threshold(self):
        for i, score in enumerate((0.5, 0.5, 1.0, 0.5, 0.5)):
            _scored(f"s-{i}", score)
        result = self._evaluate(self._rule())
        self.assertEqual((result["value"], result["threshold"], result["would_fire"]), (60.0, 70.0, True))

    def test_not_at_or_above(self):
        for i in range(5):
            _scored(f"s-{i}", 0.7)
        self.assertFalse(self._evaluate(self._rule())["would_fire"])

    def test_too_few_conversations(self):
        for i in range(4):
            _scored(f"s-{i}", 0.0)
        self.assertEqual(self._evaluate(self._rule())["status"], "skipped")
        self.assertTrue(self._evaluate(self._rule(min_scored=2))["would_fire"])

    def test_the_window_and_scope(self):
        for i in range(5):
            _scored(f"old-{i}", 0.0, days_ago=3)
            _scored(f"other-{i}", 0.0, agent="oe_other", user_id="cy")
            _scored(f"bo-{i}", 0.0, user_id="bo")
            _scored(f"elsewhere-{i}", 0.0, workspace_id=2)
        for i in range(5):
            _scored(f"s-{i}", 1.0)
        self.assertFalse(self._evaluate(self._rule(scope="user", scope_id="ana"))["would_fire"])
        self.assertTrue(self._evaluate(self._rule(scope="user", scope_id="bo"))["would_fire"])
        self.assertTrue(self._evaluate(self._rule(scope="global", scope_id=None))["would_fire"])
        self.assertEqual(self._evaluate(self._rule(scope="agent", scope_id="oe_other"))["value"], 0.0)

    def test_the_message(self):
        from shared.utils.alert_service import AlertService
        session = _db()
        rule = session.get(AlertRule, self._rule())
        payload = AlertService()._build_payload(rule, {"value": 55.0, "threshold": 70.0, "below": True,
                                                       "detail": {"window_minutes": 1440, "scored": 12}})
        session.close()
        self.assertEqual(payload["event"], "online_eval_alert")
        self.assertEqual(payload["message"], f"agent {AGENT} averaged 55.0% on online evals over 12 "
                                             f"conversations in the last 1440 minutes, below 70.0%")


if __name__ == "__main__":
    unittest.main()
