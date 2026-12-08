#!/usr/bin/env python3
"""
Rules on arguments applied per call (#498, Approvals with conditions 8.2), on both
runtimes, for an MCP server's tool and a function tool: a call the rules let through
runs without asking, one they ask for waits for the answer with the rule's reason as
its hint, one they refuse never runs and is audited, and one they can't decide asks.
The approval request records the rule that made it ask.
"""

import asyncio
import json
import os
import sys
import unittest
from typing import Any, AsyncIterator, Dict, List, Optional
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from google.adk.agents import Agent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.adk.tools.base_toolset import BaseToolset
from google.genai import types

from shared.test import test_confirmation_every_tool as every_tool
from shared.test.test_approval_requests import _Database
from shared.utils import approval_config, approval_service
from shared.utils.langgraph import mcp_client
from shared.utils.langgraph.hitl import CONFIRMATIONS_KEY, apply_confirmation_wrapping, pending_confirmations
from shared.utils.models import AgentConfig
from shared.utils.tools.confirmation import apply_confirmation
from shared.utils.tools.tool_factory import ToolFactory

CONFIRMATION = "adk_request_confirmation"
RULES = {"require_confirmation": {"rules": {"refund": [
    {"when": "order == '9'", "then": "refuse", "reason": "order 9 is closed"},
    {"when": "order in ['7', '8']", "then": "ask", "reason": "Refunds of orders 7 and 8 need a manager"}]}}}
# A refuse rule on an argument refund doesn't have: it can't be decided, so it asks
UNDECIDED = {"require_confirmation": {"rules": {"refund": [{"when": "note == 'x'", "then": "refuse"}]}}}
RAN = every_tool.RAN


def refund(order: str) -> str:
    """Refund an order (a function tool)."""
    RAN.append(f"refund {order}")
    return f"refunded {order}"


class _Model(BaseLlm):
    """Calls refund with the arguments it is given, then repeats what it got."""
    model: str = "scripted"
    args: Dict[str, Any] = {}

    async def generate_content_async(self, llm_request: Any, stream: bool = False) -> AsyncIterator[LlmResponse]:
        last = llm_request.contents[-1].parts[-1]
        if last.function_response:
            part = types.Part(text=json.dumps(last.function_response.response, default=str))
        else:
            part = types.Part(function_call=types.FunctionCall(id="c1", name="refund", args=self.args))
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


class _Audited:
    def setUp(self) -> None:
        super().setUp()
        RAN.clear()
        self.audited: List[Dict[str, Any]] = []
        patcher = patch("shared.utils.audit_service.log", lambda **kw: self.audited.append(kw))
        patcher.start()
        self.addCleanup(patcher.stop)


class TestOnAdk(_Audited, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.web, cls.url = every_tool._serve()
        cls.addClassCleanup(setattr, cls.web, "should_exit", True)

    def _run(self, args: Dict[str, Any], answer: Optional[bool] = None, mcp: bool = True,
             rules: Dict[str, Any] = RULES) -> Dict[str, Any]:
        async def run() -> Dict[str, Any]:
            if mcp:
                tools = [t for t in ToolFactory().create_tools({
                    "name": "a1", "project_id": None, "tool_config": json.dumps(rules),
                    "mcp_servers_config": json.dumps({"mcpServers": {"orders": {"url": self.url}}}),
                }) if isinstance(t, BaseToolset)]
            else:
                approvals = approval_config.parse(rules)
                tools = apply_confirmation([refund], approvals.tools, "a1", approvals.rules)
            runner = InMemoryRunner(agent=Agent(name="a1", model=_Model(args=args), tools=tools), app_name="a1")
            session = await runner.session_service.create_session(app_name="a1", user_id="u")

            async def send(part: types.Part) -> Dict[str, Any]:
                out = {"asked": [], "text": []}
                async for event in runner.run_async(user_id="u", session_id=session.id,
                                                    new_message=types.Content(role="user", parts=[part])):
                    out["asked"] += [c for c in event.get_function_calls() if c.name == CONFIRMATION]
                    out["text"] += [p.text for p in (event.content.parts if event.content else []) or [] if p.text]
                return out

            first = await send(types.Part(text="go"))
            if answer is not None:
                self.assertEqual(RAN, [], "ran before it was answered")
                second = await send(types.Part(function_response=types.FunctionResponse(
                    id=first["asked"][0].id, name=CONFIRMATION, response={"confirmed": answer})))
                first["text"] += second["text"]
            for toolset in tools:
                if isinstance(toolset, BaseToolset):
                    await toolset.close()
            return first
        with patch("shared.utils.outbound.outbound_refusal", return_value=None):
            return asyncio.run(run())

    def test_what_the_rules_let_through_runs_without_asking(self) -> None:
        for mcp in (True, False):
            RAN.clear()
            self.assertEqual(self._run({"order": "1"}, mcp=mcp)["asked"], [], mcp)
            self.assertEqual(RAN, ["refund 1"], mcp)

    def test_a_rule_that_asks_waits_with_its_reason(self) -> None:
        for mcp in (True, False):
            RAN.clear()
            out = self._run({"order": "7"}, mcp=mcp)
            self.assertEqual(RAN, [], mcp)
            self.assertIn("need a manager", out["asked"][0].args["toolConfirmation"]["hint"])
            # What a client shows beside the card: a rule asked, and its reason (#555, 3.3)
            self.assertEqual(out["asked"][0].args["toolConfirmation"]["payload"],
                             {"mateAsk": {"by": "rule", "reason": "Refunds of orders 7 and 8 need a manager"}})
            self.assertEqual(out["asked"][0].args["originalFunctionCall"]["args"], {"order": "7"})
            RAN.clear()
            self._run({"order": "8"}, answer=True, mcp=mcp)
            self.assertEqual(RAN, ["refund 8"], mcp)
            RAN.clear()
            self._run({"order": "8"}, answer=False, mcp=mcp)
            self.assertEqual(RAN, [], mcp)

    def test_a_refused_call_never_runs_and_is_audited(self) -> None:
        for mcp in (True, False):
            RAN.clear()
            self.audited.clear()
            out = self._run({"order": "9"}, mcp=mcp)
            self.assertEqual((RAN, out["asked"]), ([], []), mcp)
            self.assertIn("refused and did not run: order 9 is closed", " ".join(out["text"]))
            (entry,) = self.audited
            self.assertEqual((entry["action"], entry["actor"], entry["resource_id"]),
                             ("approval.refused_by_rule", "u", "a1"))
            self.assertEqual((entry["details"]["tool"], entry["details"]["rule"]), ("refund", "order == '9'"))
            # A digest of the arguments, not their values
            self.assertEqual(set(entry["details"]) - {"agent", "app", "tool", "session_id", "rule", "reason"},
                             {"args_sha256"})

    def test_a_call_the_rules_cant_decide_asks(self) -> None:
        for mcp in (True, False):
            out = self._run({"order": "1"}, mcp=mcp, rules=UNDECIDED)
            self.assertEqual(RAN, [], mcp)
            self.assertIn("couldn't be checked", out["asked"][0].args["toolConfirmation"]["hint"])
            self.assertEqual(out["asked"][0].args["toolConfirmation"]["payload"],
                             {"mateAsk": {"by": "rule", "undecided": True}})


class TestOnLangGraph(_Audited, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.web, cls.url = every_tool._serve()
        cls.addClassCleanup(setattr, cls.web, "should_exit", True)

    def _run(self, args: Dict[str, Any], answer: Optional[bool] = None, mcp: bool = True,
             rules: Dict[str, Any] = RULES) -> Dict[str, Any]:
        from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
        from langchain_core.messages import AIMessage, HumanMessage
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.prebuilt import create_react_agent
        from langgraph.types import Command

        class Model(GenericFakeChatModel):
            def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
                return self

        approvals = approval_config.parse(rules)

        async def run() -> Dict[str, Any]:
            if mcp:
                tools = await mcp_client.create_mcp_tools({"mcpServers": {"orders": {"url": self.url}}}, "a1")
            else:
                tools = [refund]
            tools = apply_confirmation_wrapping(tools, approvals.tools, "a1", rules=approvals.rules)
            model = Model(messages=iter([
                AIMessage(content="", tool_calls=[{"id": "c1", "name": "refund", "args": args}]),
                AIMessage(content="done")]))
            graph = create_react_agent(model, tools=tools, checkpointer=InMemorySaver())
            config = {"configurable": {"thread_id": "t"}}
            await graph.ainvoke({"messages": [HumanMessage("go")]}, config)
            state = await graph.aget_state(config)
            pending = pending_confirmations(state)
            hints = [i.value["toolConfirmation"]["hint"] for t in state.tasks for i in t.interrupts]
            self.payloads = [i.value["toolConfirmation"].get("payload") for t in state.tasks for i in t.interrupts]
            if answer is not None:
                self.assertEqual(RAN, [], "ran before it was answered")
                await graph.ainvoke(Command(resume={pending[0]["interrupt_id"]: {
                    CONFIRMATIONS_KEY: {pending[0]["confirmation_id"]: answer}}}), config)
                state = await graph.aget_state(config)
            tool_text = " ".join(str(m.content) for m in state.values["messages"] if m.type == "tool")
            return {"pending": pending, "hints": hints, "tool_text": tool_text}
        with patch("shared.utils.outbound.outbound_refusal", return_value=None):
            return asyncio.run(run())

    def test_what_the_rules_let_through_runs_without_asking(self) -> None:
        for mcp in (True, False):
            RAN.clear()
            self.assertEqual(self._run({"order": "1"}, mcp=mcp)["pending"], [], mcp)
            self.assertEqual(RAN, ["refund 1"], mcp)

    def test_a_rule_that_asks_waits_with_its_reason(self) -> None:
        for mcp in (True, False):
            RAN.clear()
            out = self._run({"order": "7"}, mcp=mcp)
            self.assertEqual((RAN, len(out["pending"])), ([], 1), mcp)
            self.assertIn("need a manager", out["hints"][0])
            self.assertEqual(self.payloads,
                             [{"mateAsk": {"by": "rule", "reason": "Refunds of orders 7 and 8 need a manager"}}])
            RAN.clear()
            self._run({"order": "8"}, answer=True, mcp=mcp)
            self.assertEqual(RAN, ["refund 8"], mcp)
            RAN.clear()
            self._run({"order": "8"}, answer=False, mcp=mcp)
            self.assertEqual(RAN, [], mcp)

    def test_a_refused_call_never_runs_and_is_audited(self) -> None:
        for mcp in (True, False):
            RAN.clear()
            self.audited.clear()
            out = self._run({"order": "9"}, mcp=mcp)
            self.assertEqual((RAN, out["pending"]), ([], []), mcp)
            self.assertIn("refused and did not run: order 9 is closed", out["tool_text"])
            (entry,) = self.audited
            self.assertEqual((entry["action"], entry["details"]["rule"]), ("approval.refused_by_rule", "order == '9'"))

    def test_a_call_the_rules_cant_decide_asks(self) -> None:
        for mcp in (True, False):
            out = self._run({"order": "1"}, mcp=mcp, rules=UNDECIDED)
            self.assertEqual((RAN, len(out["pending"])), ([], 1), mcp)
            self.assertIn("couldn't be checked", out["hints"][0])
            self.assertEqual(self.payloads, [{"mateAsk": {"by": "rule", "undecided": True}}])


class TestTheRequestRecordsTheRule(_Database):

    def test_matched_rule(self):
        session = self.Session()
        session.query(AgentConfig).filter_by(name="refunds").update({"tool_config": json.dumps({
            "require_confirmation": {"tools": ["send_mail"], "rules": {"issue_refund": [
                {"when": "amount > 100", "then": "ask"}]}}})})
        session.commit()
        session.close()

        def record(call_id: str, tool: str, args: Dict[str, Any]) -> None:
            approval_service.record_request(
                confirmation_call_id=call_id, agent_name="refunds", app_name="refunds", user_id="u",
                session_id="s1", args={"originalFunctionCall": {"id": call_id, "name": tool, "args": args},
                                       "toolConfirmation": {"hint": "h", "confirmed": False}})

        record("adk-1", "issue_refund", {"amount": 500})
        record("adk-2", "send_mail", {"to": "x"})
        rows = {r.tool_name: r for r in self.rows()}
        self.assertEqual(rows["issue_refund"].matched_rule, "amount > 100")
        self.assertEqual(rows["issue_refund"].to_dict()["matched_rule"], "amount > 100")
        self.assertIsNone(rows["send_mail"].matched_rule)


if __name__ == "__main__":
    unittest.main()
