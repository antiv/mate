#!/usr/bin/env python3
"""
Rules on a tool call's arguments (#498, Approvals with conditions 8.1): the condition
language, parsed into a tree and never run; the outcome of a call, the strictest of its
tool's rules and asking whenever a rule can't be decided; and the rules in an agent's
require_confirmation, checked on save. test_approval_rules_runtime.py applies them per call.
"""

import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.utils import approval_config
from shared.utils.approval_rules import (ASK, REFUSE, RUN, ConditionError, ask_detail, decide, evaluate,
                                         parse_condition, read_rule)

REFUND_RULES = [read_rule({"when": "amount > 100", "then": "ask"}),
                read_rule({"when": "currency not in ['EUR', 'RSD']", "then": "refuse",
                           "reason": "Only EUR and RSD refunds"})]


def holds(condition: str, args: dict) -> bool:
    return evaluate(parse_condition(condition), args)


class TestLanguage(unittest.TestCase):

    def test_what_it_reads(self):
        args = {"amount": 150, "currency": "EUR", "urgent": True, "note": "refund for order 7",
                "customer": {"country": "RS", "vip": False}, "tags": ["a", "b"], "code": None}
        for condition, expected in (
                ("amount > 100", True), ("amount <= 100", False), ("amount == 150.0", True),
                ("currency in ['EUR', 'RSD']", True), ('currency not in ["EUR"]', False),
                ("customer.country == 'RS' and not customer.vip", True),
                ("urgent or amount < 0", True), ("(amount > 1000 or urgent) and currency != 'USD'", True),
                ("'order' in note", True), ("'b' in tags", True), ("code == null", True),
                ("code == None", True), ("urgent == true", True), ("amount > -5", True),
                ("100 < amount < 200", True), ("100 < amount < 120", False)):
            self.assertEqual(holds(condition, args), expected, condition)

    def test_it_is_never_code(self):
        for condition in ("__import__('os').system('true')", "open('/etc/passwd')",
                          "amount * 2 > 100", "amount + 1 == 2", "[x for x in tags]", "lambda: 1",
                          "f'{amount}' == '1'", "tags[0] == 'a'", "(x := 1) == 1", "amount if urgent else 0",
                          "amount is None", "{'a': 1} == amount", "amount", "amount.keys() == 1"):
            # amount alone is a field and reads; the rest are refused
            if condition == "amount":
                continue
            with self.assertRaises(ConditionError, msg=condition):
                parse_condition(condition)
        # a.b reads a key of an object, never an attribute of a value
        self.assertEqual(decide([read_rule({"when": "amount.__class__ == 'int'", "then": "refuse"})],
                                {"amount": 5}).outcome, ASK)

    def test_what_is_refused_says_why(self):
        for condition, says in (("", "empty"), ("amount >", "can't be read"), ("x" * 501, "longer than"),
                                ("[1, 2] == amount", "a list can only be on the right"),
                                ("amount in 5", "a list, a string or a field"),
                                ("amount in [len(x)]", "only numbers, strings")):
            with self.assertRaises(ConditionError) as caught:
                parse_condition(condition)
            self.assertIn(says, str(caught.exception), condition)
        with self.assertRaises(ConditionError):
            parse_condition("not " * 40 + "urgent")
        with self.assertRaises(ConditionError):
            parse_condition(None)


class TestDecide(unittest.TestCase):

    def test_the_strictest_rule_wins(self):
        self.assertEqual(decide(REFUND_RULES, {"amount": 5, "currency": "EUR"}).outcome, RUN)
        asked = decide(REFUND_RULES, {"amount": 500, "currency": "EUR"})
        self.assertEqual((asked.outcome, asked.rule.when), (ASK, "amount > 100"))
        refused = decide(REFUND_RULES, {"amount": 500, "currency": "USD"})
        self.assertEqual((refused.outcome, refused.rule.reason), (REFUSE, "Only EUR and RSD refunds"))
        # The order of the rules doesn't matter
        self.assertEqual(decide(list(reversed(REFUND_RULES)), {"amount": 500, "currency": "USD"}).outcome, REFUSE)

    def test_what_cant_be_decided_asks(self):
        for args, why in (({"currency": "EUR"}, "amount is missing"),
                          ({"amount": "5000", "currency": "EUR"}, "different types"),
                          ({"amount": True, "currency": "EUR"}, "different types"),
                          ({"amount": 5, "currency": None}, "list's type"),
                          ({"amount": 5, "currency": ["EUR"]}, "list's type"),
                          ({"amount": {"value": 5000}, "currency": "EUR"}, "different types")):
            decision = decide(REFUND_RULES, args)
            self.assertEqual(decision.outcome, ASK, args)
            self.assertIn(why, decision.why, args)
        # Even a refuse rule asks when it can't be decided, and arguments that aren't an object ask
        self.assertEqual(decide([REFUND_RULES[1]], {"amount": 5}).outcome, ASK)
        self.assertEqual(decide(REFUND_RULES, "amount=5").outcome, ASK)

    def test_every_part_is_evaluated(self):
        # A missing field asks, even where the rest would decide it
        rules = [read_rule({"when": "amount > 100 or currency == 'USD'", "then": "ask"}),
                 read_rule({"when": "amount < 100 and currency == 'USD'", "then": "refuse"})]
        self.assertEqual(decide(rules[:1], {"amount": 500}).outcome, ASK)
        self.assertEqual(decide(rules[1:], {"amount": 500}).outcome, ASK)

    def test_a_listed_tool_asks_when_no_rule_matches(self):
        self.assertEqual(decide(REFUND_RULES, {"amount": 5, "currency": "EUR"}, listed=True).outcome, ASK)
        self.assertEqual(decide(REFUND_RULES, {"amount": 5, "currency": "USD"}, listed=True).outcome, REFUSE)
        self.assertEqual(decide([], {}, listed=False).outcome, RUN)

    def test_a_saved_rule_that_does_not_validate_asks(self):
        for raw in ({"when": "amount *", "then": "refuse"}, {"when": "amount > 1", "then": "allow"},
                    "amount > 1", {"then": "refuse"}):
            rule = read_rule(raw)
            self.assertEqual(rule.then, ASK, raw)
            self.assertEqual(decide([rule], {"amount": 0}).outcome, ASK, raw)


class TestAskDetail(unittest.TestCase):
    """What a client shows beside a card (#555, 3.3): never the condition."""

    def test_a_rule_with_a_reason(self):
        reasoned = [read_rule({"when": "amount > 1", "then": "ask", "reason": "Over one"})]
        self.assertEqual(ask_detail(decide(reasoned, {"amount": 2})), {"by": "rule", "reason": "Over one"})

    def test_a_rule_that_cant_be_decided(self):
        rules = [read_rule({"when": "amount > 1", "then": "refuse"})]
        self.assertEqual(ask_detail(decide(rules, {})), {"by": "rule", "undecided": True})

    def test_a_tool_that_asks_every_time(self):
        self.assertEqual(ask_detail(decide([], {}, listed=True)), {"by": "tool"})

    def test_the_condition_is_never_in_it(self):
        rules = [read_rule({"when": "amount > 100", "then": "ask"})]
        detail = ask_detail(decide(rules, {"amount": 500}))
        self.assertEqual(detail, {"by": "rule"})
        self.assertNotIn("100", json.dumps(detail))


class TestShapedArguments(unittest.TestCase):
    """Arguments shaped to get past a rule (security review 8.4): case, look-alike and
    invisible characters, NaN, and a list where the rule expects a string."""

    def test_text_ignores_case_space_and_look_alikes(self):
        block = [read_rule({"when": "country == 'RU'", "then": "refuse"}),
                 read_rule({"when": "'DROP' in query", "then": "refuse"})]
        for args in ({"country": "ru", "query": "select 1"}, {"country": "RU ", "query": "select 1"},
                     {"country": "\uff32\uff35", "query": "select 1"},       # fullwidth
                     {"country": "R\u200bU", "query": "select 1"},             # zero-width space
                     {"country": "DE", "query": "drop table x"}, {"country": "DE", "query": "\uff24ROP table x"}):
            with self.subTest(args):
                self.assertEqual(decide(block, args).outcome, REFUSE)
        self.assertEqual(decide(block, {"country": "DE", "query": "select 1"}).outcome, RUN)
        # An allowlist reads the same text the same way
        self.assertEqual(decide(REFUND_RULES[1:], {"currency": "eur"}).outcome, RUN)
        self.assertTrue(holds("name < 'b'", {"name": "a"}))

    def test_nan_and_infinity_ask(self):
        for amount in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(amount):
                decision = decide(REFUND_RULES[:1], {"amount": amount})
                self.assertEqual(decision.outcome, ASK)
                self.assertIn("different types", decision.why)

    def test_a_list_where_a_string_was_meant_asks(self):
        rule = [read_rule({"when": "'@rival.com' in to", "then": "refuse"})]
        self.assertEqual(decide(rule, {"to": "ceo@rival.com"}).outcome, REFUSE)
        self.assertEqual(decide(rule, {"to": ["ceo@rival.com"]}).outcome, ASK)
        self.assertEqual(decide(rule, {"to": ["@rival.com"]}).outcome, REFUSE)
        self.assertEqual(decide(rule, {"to": ["a@ours.com"]}).outcome, RUN)
        # A literal list is a list: membership, as written
        self.assertEqual(decide(REFUND_RULES[1:], {"currency": "EURO"}).outcome, REFUSE)


class TestInRequireConfirmation(unittest.TestCase):

    RULES = {"issue_refund": [{"when": "amount > 100", "then": "ask"},
                              {"when": "currency not in ['EUR', 'RSD']", "then": "refuse", "reason": "Only EUR"}]}

    def test_read_with_the_other_settings(self):
        config = approval_config.parse(json.dumps({"require_confirmation": {
            "tools": ["send_mail"], "rules": self.RULES, "approver": "inbox"}}))
        self.assertEqual((config.tools, config.approver), (["send_mail"], "inbox"))
        self.assertEqual([r.when for r in config.rules["issue_refund"]],
                         ["amount > 100", "currency not in ['EUR', 'RSD']"])
        # The list of names is as before
        self.assertEqual(approval_config.parse({"require_confirmation": ["a"]}).tools, ["a"])

    def test_validated_on_save(self):
        validate = approval_config.validate
        self.assertEqual(validate({"require_confirmation": {"rules": self.RULES}}), [])
        errors = " | ".join(validate({"require_confirmation": {"rules": {
            "a": [{"when": "open('x')", "then": "ask"}, {"when": "x > 1", "then": "allow", "unless": 1},
                  {"when": "x > 1", "then": "ask", "reason": "r" * 301}],
            "b": [], "c": {"when": "x > 1", "then": "ask"}}}}))
        for expected in ("rules.a[0].when: 'open('x')' is not a condition", "rules.a[1].then must be ask or refuse",
                         "rules.a[1]: unknown field(s) unless", "rules.a[2].reason must be text",
                         "rules.b must be a list of rules", "rules.c must be a list of rules"):
            self.assertIn(expected, errors)
        self.assertIn("must be an object of tool names", " ".join(validate({"require_confirmation": {"rules": []}})))
        self.assertIn("tools must be a list of tool names when there are no rules",
                      " ".join(validate({"require_confirmation": {"tools": [], "rules": {}}})))

    def test_saving_an_agent_refuses_a_bad_rule(self):
        from fastapi import HTTPException
        from shared.utils.dashboard.dashboard_server import DashboardServer
        with self.assertRaises(HTTPException) as caught:
            DashboardServer._refuse_bad_approval_config({"tool_config": json.dumps(
                {"require_confirmation": {"rules": {"a": [{"when": "__import__('os')", "then": "ask"}]}}})})
        self.assertEqual(caught.exception.status_code, 400)


class TestTry(unittest.TestCase):
    """POST /dashboard/api/approval-rules/try: what the dialog's settings would do with a call."""

    BODY = {"require_confirmation": {"tools": ["send_mail"], "rules": TestInRequireConfirmation.RULES}}

    @classmethod
    def setUpClass(cls):
        from pathlib import Path
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from shared.test.request_context_helpers import as_caller
        from shared.utils.dashboard.dashboard_server import DashboardServer
        app = FastAPI()
        root = Path(__file__).resolve().parents[2]
        with patch("shared.utils.database_client.get_database_client", return_value=None):
            DashboardServer(app, project_root=root)
        as_caller(app, "admin", True)
        cls.client = TestClient(app)

    def _try(self, tool, args, settings=None):
        body = {"require_confirmation": (settings or self.BODY)["require_confirmation"], "tool": tool, "arguments": args}
        return self.client.post("/dashboard/api/approval-rules/try", json=body)

    def test_each_outcome(self):
        ran = self._try("issue_refund", {"amount": 5, "currency": "EUR"}).json()
        self.assertEqual((ran["outcome"], ran["rule"], ran["message"]), ("run", None, None))
        asked = self._try("issue_refund", {"amount": 500, "currency": "EUR"}).json()
        self.assertEqual((asked["outcome"], asked["rule"]["when"]), ("ask", "amount > 100"))
        refused = self._try("issue_refund", {"amount": 5, "currency": "USD"}).json()
        self.assertEqual(refused["outcome"], "refuse")
        self.assertIn("Only EUR", refused["message"])
        undecided = self._try("issue_refund", {"currency": "EUR"}).json()
        self.assertEqual((undecided["outcome"], undecided["why"]), ("ask", "amount is missing"))
        self.assertEqual(self._try("send_mail", {}).json()["outcome"], "ask")
        self.assertEqual(self._try("look_up", {}).json()["outcome"], "run")

    def test_what_is_refused(self):
        bad = self._try("issue_refund", {}, {"require_confirmation": {"rules": {"issue_refund": [
            {"when": "open('x')", "then": "ask"}]}}})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("rules.issue_refund[0].when", bad.json()["detail"])
        self.assertEqual(self._try("issue_refund", [1]).status_code, 400)
        self.assertEqual(self._try(" ", {}).status_code, 400)
        self.assertEqual(self.client.post("/dashboard/api/approval-rules/try", content=b"nope").status_code, 400)


if __name__ == "__main__":
    unittest.main()
