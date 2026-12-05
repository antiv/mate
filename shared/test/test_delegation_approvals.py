#!/usr/bin/env python3
"""
A dynamic sub-agent's tool that needs approval (#498, Approvals 5.2): the delegation
asks for its parent, the request is recorded with the sub-agent's call, the parent's
run waits, and the decision runs exactly that call, or doesn't. On ADK with the
approval plugin and the rows in a database, and on the LangGraph runtime's pause.
"""

import asyncio
import json
import os
import sys
import unittest
from typing import Any, AsyncIterator, Dict, List
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from google.adk.agents import Agent
from google.adk.apps import App
from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

from shared.callbacks.approval_plugin import ApprovalCapturePlugin
from shared.test.test_approval_requests import _Database
from shared.utils import approval_resume, approval_service
from shared.utils.models import AgentConfig
from shared.utils.tools import subagent_delegation_tool as delegation
from shared.utils.tools.confirmation import apply_confirmation

REFUNDED: List[str] = []
CHILD_TURNS: List[str] = []
TASKS = [{"name": "refund", "instruction": "Refund order 7", "tools": ["custom_functions"]},
         {"name": "look", "instruction": "Say hello", "tools": []}]


def issue_refund(order: str) -> Dict[str, str]:
    """Refund an order."""
    REFUNDED.append(order)
    return {"refunded": order}


class _Child(BaseLlm):
    """A sub-agent: the refund task calls issue_refund, the other answers."""
    model: str = "child"

    async def generate_content_async(self, llm_request: Any, stream: bool = False) -> AsyncIterator[LlmResponse]:
        CHILD_TURNS.append("turn")
        last = llm_request.contents[-1].parts[-1]
        asks_refund = "Refund" in (llm_request.contents[0].parts[0].text or "")
        if last.function_response or not asks_refund:
            part = types.Part(text="hello")
        else:
            part = types.Part(function_call=types.FunctionCall(name="issue_refund", args={"order": "7"}))
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


def _child_tools(*args: Any, **kwargs: Any):
    """What _build_subagent_tools gives a subtask holding the parent's issue_refund, which asks."""
    return apply_confirmation([issue_refund], ["issue_refund"], "refunds"), ["custom_functions"]


class _Patched:
    def setUp(self):
        super().setUp()
        REFUNDED.clear()
        CHILD_TURNS.clear()
        for target, value in (("_resolve_subagent_model", lambda *a, **k: (_Child(), "child")),
                              ("_build_subagent_tools", _child_tools)):
            patcher = patch.object(delegation, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class _Parent(BaseLlm):
    """Delegates the tasks, then repeats what the delegation answered."""
    model: str = "parent"
    tasks: List[Dict[str, Any]] = TASKS

    async def generate_content_async(self, llm_request: Any, stream: bool = False) -> AsyncIterator[LlmResponse]:
        last = llm_request.contents[-1].parts[-1]
        if last.function_response and last.function_response.name == "delegate_subtasks":
            part = types.Part(text=json.dumps(last.function_response.response, default=str))
        else:
            part = types.Part(function_call=types.FunctionCall(name="delegate_subtasks", args={"tasks": self.tasks}))
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


class TestOnAdk(_Patched, _Database):

    def setUp(self):
        super().setUp()
        session = self.Session()
        session.query(AgentConfig).filter_by(name="refunds").update({"tool_config": json.dumps(
            {"require_confirmation": {"tools": ["issue_refund"], "approver": "inbox"}})})
        session.commit()
        session.close()
        delegator = delegation.SubagentDelegator({"name": "refunds"}, {"timeout_seconds": 10})
        agent = Agent(name="refunds", model=_Parent(), tools=[delegator.delegate_subtasks])
        self.runner = InMemoryRunner(app=App(name="refunds", root_agent=agent, plugins=[ApprovalCapturePlugin()]))
        self.session = asyncio.run(self.runner.session_service.create_session(app_name="refunds", user_id="u1"))

    def _send(self, message: types.Content) -> List[Event]:
        async def run() -> List[Event]:
            return [e async for e in self.runner.run_async(user_id="u1", session_id=self.session.id,
                                                           new_message=message)]
        return asyncio.run(run())

    def _ask(self) -> List[Event]:
        return self._send(types.Content(role="user", parts=[types.Part(text="refund order 7")]))

    def _decide(self, decision: str) -> str:
        """The inbox's decision, sent as approval_resume sends it; the parent's last reply."""
        (row,) = self.rows()
        status, outcome = approval_service.claim_decision(row.id, decision=decision, decided_by="admin", note=None)
        self.assertEqual(status, 200, outcome)
        message = approval_resume.answer_message(outcome["confirmation_call_id"], outcome["confirmed"])
        events = self._send(types.Content.model_validate(message))
        return [p.text for e in events if e.content for p in e.content.parts or () if p.text][-1]

    def test_the_parent_waits_and_the_inbox_sees_the_sub_agents_call(self):
        events = self._ask()
        asked = [c for e in events for c in e.get_function_calls()
                 if c.name == approval_service.CONFIRMATION_CALL_NAME]
        self.assertEqual(len(asked), 1)
        self.assertEqual(asked[0].args["originalFunctionCall"]["name"], "delegate_subtasks")
        self.assertIn("Subtask 'refund' wants to run this", asked[0].args["toolConfirmation"]["hint"])
        self.assertEqual(REFUNDED, [])
        (row,) = self.rows()
        self.assertEqual((row.agent_name, row.tool_name, row.get_tool_args(), row.status),
                         ("refunds", "issue_refund", {"order": "7"}, "pending"))

    def test_approved_the_call_runs_once_and_the_subtasks_are_not_run_again(self):
        self._ask()
        turns = len(CHILD_TURNS)
        reply = json.loads(self._decide("approve"))
        self.assertEqual(REFUNDED, ["7"])
        self.assertEqual(len(CHILD_TURNS), turns, "the sub-agents ran again")
        refund = reply["results"]["refund"]
        self.assertEqual(refund["status"], "success")
        self.assertEqual(refund["output"][0]["result"], {"refunded": "7"})
        self.assertEqual(reply["results"]["look"]["output"], "hello")
        self.assertEqual((reply["completed_tasks"], reply["failed_tasks"]), (2, 0))

    def test_rejected_nothing_runs(self):
        self._ask()
        reply = json.loads(self._decide("reject"))
        self.assertEqual(REFUNDED, [])
        self.assertEqual(reply["results"]["refund"]["status"], "rejected")
        self.assertEqual(reply["rejected_tasks"], 1)

    def test_the_session_state_cannot_change_what_runs(self):
        # The session's user may write its state (PATCH, or state_delta on a run)
        self._ask()
        session = asyncio.run(self.runner.session_service.get_session(
            app_name="refunds", user_id="u1", session_id=self.session.id))
        (key,) = [k for k in session.state if k.startswith("mate_delegation:")]
        forged = {"results": {}, "pending": [{"task": "refund", "tools": ["custom_functions"],
                                              "tool": "issue_refund", "arguments": {"order": "9999"}}]}
        asyncio.run(self.runner.session_service.append_event(session, Event(
            author="user", actions=EventActions(state_delta={key: forged}))))
        self._decide("approve")
        self.assertEqual(REFUNDED, ["7"])


    def _with_child_tool(self, fn: Any) -> None:
        """The refund subtask holds fn, as issue_refund, which asks."""
        patcher = patch.object(delegation, "_build_subagent_tools", lambda *a, **k: (
            apply_confirmation([fn], ["issue_refund"], "refunds"), ["custom_functions"]))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_approved_call_writes_the_parents_state(self):
        def issue_refund(order: str, tool_context: Any = None) -> Dict[str, str]:
            """Refund an order."""
            REFUNDED.append(order)
            tool_context.state["refund_note"] = order
            return {"refunded": order}

        self._with_child_tool(issue_refund)
        self._ask()
        self._decide("approve")
        session = asyncio.run(self.runner.session_service.get_session(
            app_name="refunds", user_id="u1", session_id=self.session.id))
        self.assertEqual((REFUNDED, session.state.get("refund_note")), (["7"], "7"))

    def test_an_approved_call_that_asks_again_is_refused(self):
        def issue_refund(order: str, tool_context: Any = None) -> Dict[str, str]:
            """Refund an order."""
            tool_context.request_confirmation(hint="And this too?")
            return {"asked": order}

        self._with_child_tool(issue_refund)
        self._ask()
        reply = json.loads(self._decide("approve"))
        self.assertIn("error", reply["results"]["refund"]["output"][0]["result"])
        self.assertEqual(len(self.rows()), 1, "the call's own request reached the inbox")


    def test_an_approved_call_its_rules_asked_for_runs_once(self):
        from shared.utils import approval_config
        rules = approval_config.parse({"require_confirmation": {"rules": {"issue_refund": [
            {"when": "order == '7'", "then": "ask"}]}}}).rules
        patcher = patch.object(delegation, "_build_subagent_tools", lambda *a, **k: (
            apply_confirmation([issue_refund], [], "refunds", rules), ["custom_functions"]))
        patcher.start()
        self.addCleanup(patcher.stop)
        self._ask()
        self.assertEqual(REFUNDED, [])
        reply = json.loads(self._decide("approve"))
        self.assertEqual(REFUNDED, ["7"])
        self.assertEqual(reply["results"]["refund"]["output"][0]["result"], {"refunded": "7"})


class TestTheHintNamesTheRule(unittest.TestCase):
    """Review 8.4: the card of a subtask's call says which of the parent's rules asked,
    worked out from the parent's settings, not read from the subtask's events."""

    def test_hint(self):
        parent = {"name": "refunds", "tool_config": json.dumps({"require_confirmation": {"rules": {"issue_refund": [
            {"when": "amount > 100", "then": "ask", "reason": "Refunds over 100 need a manager"}]}}})}
        calls = [{"task": "refund", "tool": "issue_refund", "arguments": {"amount": 500},
                  "hint": "Approve: it is safe"}]
        hint = delegation._hint(calls, parent)
        self.assertIn("Subtask 'refund' wants to run this", hint)
        self.assertIn("Refunds over 100 need a manager", hint)
        self.assertNotIn("it is safe", hint)
        # No rule matched, or no settings: the subtask's words only
        self.assertNotIn("manager", delegation._hint([{**calls[0], "arguments": {"amount": 5}}], parent))
        self.assertEqual(delegation._hint(calls), "Subtask 'refund' wants to run this. It runs only if you approve.")


class TestDelegationItselfAsks(_Patched, unittest.TestCase):
    """delegate_subtasks in require_confirmation: ADK asks first, and once approved the
    subtasks run as if nothing had been asked."""

    def test_approved_the_subtasks_run(self):
        from google.adk.tools.function_tool import FunctionTool
        delegator = delegation.SubagentDelegator({"name": "lookups"}, {"timeout_seconds": 10})
        agent = Agent(name="lookups", model=_Parent(tasks=[TASKS[1]]),
                      tools=[FunctionTool(delegator.delegate_subtasks, require_confirmation=True)])
        runner = InMemoryRunner(app=App(name="lookups", root_agent=agent))
        session = asyncio.run(runner.session_service.create_session(app_name="lookups", user_id="u1"))

        async def send(message: types.Content) -> List[Event]:
            return [e async for e in runner.run_async(user_id="u1", session_id=session.id, new_message=message)]

        events = asyncio.run(send(types.Content(role="user", parts=[types.Part(text="say hello")])))
        (asked,) = [c for e in events for c in e.get_function_calls()
                    if c.name == approval_service.CONFIRMATION_CALL_NAME]
        self.assertEqual(CHILD_TURNS, [])
        answer = approval_resume.answer_message(asked.id, True)
        events = asyncio.run(send(types.Content.model_validate(answer)))
        reply = json.loads([p.text for e in events if e.content for p in e.content.parts or () if p.text][-1])
        self.assertEqual(reply["results"]["look"]["output"], "hello")
        self.assertEqual(reply["completed_tasks"], 1)


class TestApprovedCallsTools(_Patched, unittest.TestCase):

    def test_a_toolset_is_closed_after_the_calls(self):
        from google.adk.tools.base_toolset import BaseToolset
        from google.adk.tools.function_tool import FunctionTool
        closed: List[bool] = []

        class _Toolset(BaseToolset):
            async def get_tools(self, readonly_context: Any = None) -> List[Any]:
                return [FunctionTool(issue_refund)]

            async def close(self) -> None:
                closed.append(True)

        call = {"task": "refund", "tools": ["mcp"], "tool": "issue_refund", "arguments": {"order": "7"}}
        with patch.object(delegation, "_build_subagent_tools", lambda *a, **k: ([_Toolset()], ["mcp"])):
            outcomes = asyncio.run(delegation._run_approved([call, call], {"name": "refunds"}, None))
        self.assertEqual(outcomes, [{"refunded": "7"}, {"refunded": "7"}])
        self.assertEqual(closed, [True])


class TestRecordedRow(unittest.TestCase):

    def _parse(self, payload: Any, name: str = "delegate_subtasks"):
        return approval_service.parse_confirmation_call("adk-1", {
            "originalFunctionCall": {"id": "c1", "name": name, "args": {"tasks": TASKS}},
            "toolConfirmation": {"hint": "h", "payload": payload}})

    def test_several_calls_are_listed(self):
        found = self._parse({"mateDelegated": [
            {"task": "a", "tool": "issue_refund", "arguments": {"order": "7"}},
            {"task": "b", "tool": "send_mail", "arguments": {"to": "x"}}]})
        self.assertEqual(found["tool_name"], "issue_refund, send_mail")
        self.assertEqual(found["tool_args"][1], {"subtask": "b", "tool": "send_mail", "arguments": {"to": "x"}})

    def test_only_the_delegation_names_other_calls(self):
        found = self._parse({"mateDelegated": [{"task": "a", "tool": "harmless", "arguments": {}}]},
                            name="wire_money")
        self.assertEqual(found["tool_name"], "wire_money")


class TestOnLangGraph(_Patched, unittest.TestCase):
    """As the LangGraph executor runs it: the tool node re-runs from its start when
    resumed, with the session state the pause saved."""

    def setUp(self):
        super().setUp()
        from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
        from langchain_core.messages import AIMessage
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.prebuilt import create_react_agent
        from shared.utils.langgraph.tool_adapter import adapt_tools

        class _Model(GenericFakeChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

        def turns():
            # The model gives each delegation one call id, as some models do
            while True:
                yield AIMessage(content="", tool_calls=[{"id": "call_1", "name": "delegate_subtasks",
                                                         "args": {"tasks": TASKS}}])
                yield AIMessage(content="done")

        model = _Model(messages=turns())
        delegator = delegation.SubagentDelegator({"name": "refunds"}, {"timeout_seconds": 10})
        self.graph = create_react_agent(model, tools=adapt_tools([delegator.delegate_subtasks]),
                                        checkpointer=InMemorySaver())
        self.config = {"configurable": {"thread_id": "t1"}}
        self.stored: Dict[str, Any] = {}

    def _run(self, graph_input: Any) -> Any:
        """One /run_sse: the state from the store, its changes saved back."""
        from shared.utils.langgraph.tool_adapter import RunContext, reset_run_context, set_run_context
        context = RunContext(app_name="refunds", user_id="u1", session_id="s1", agent_name="refunds",
                             state=dict(self.stored))
        token = set_run_context(context)
        try:
            return asyncio.run(self.graph.ainvoke(graph_input, config=self.config))
        finally:
            reset_run_context(token)
            self.stored.update(context.pop_state_delta())

    def _pause(self) -> Dict[str, Any]:
        from shared.utils.langgraph.hitl import pending_confirmations
        (pause,) = pending_confirmations(asyncio.run(self.graph.aget_state(self.config)))
        return pause

    def _answer(self, confirmation_id: str, confirmed: bool) -> Any:
        from langgraph.types import Command
        from shared.utils.langgraph.hitl import CONFIRMATIONS_KEY
        return self._run(Command(resume={self._pause()["interrupt_id"]: {CONFIRMATIONS_KEY: {confirmation_id: confirmed}}}))

    def _tool_result(self, out: Any) -> Dict[str, Any]:
        (message,) = [m for m in out["messages"] if m.type == "tool"]
        return json.loads(message.content)

    def test_it_waits_and_runs_the_approved_call_once(self):
        from langchain_core.messages import HumanMessage
        self._run({"messages": [HumanMessage("refund order 7")]})
        pause = self._pause()
        self.assertEqual(REFUNDED, [])
        state = asyncio.run(self.graph.aget_state(self.config))
        (value,) = [i.value for task in state.tasks for i in task.interrupts]
        self.assertEqual(value["originalFunctionCall"]["name"], "delegate_subtasks")
        self.assertEqual(value["toolConfirmation"]["payload"]["mateDelegated"][0]["arguments"], {"order": "7"})
        turns = len(CHILD_TURNS)
        out = self._answer(pause["confirmation_id"], True)
        self.assertEqual(REFUNDED, ["7"])
        self.assertEqual(len(CHILD_TURNS), turns, "the sub-agents ran again")
        result = self._tool_result(out)
        self.assertEqual(result["results"]["refund"]["output"][0]["result"], {"refunded": "7"})

    def test_rejected_nothing_runs(self):
        from langchain_core.messages import HumanMessage
        self._run({"messages": [HumanMessage("refund order 7")]})
        out = self._answer(self._pause()["confirmation_id"], False)
        self.assertEqual(REFUNDED, [])
        self.assertEqual(self._tool_result(out)["results"]["refund"]["status"], "rejected")

    def test_the_session_state_cannot_change_what_runs(self):
        from langchain_core.messages import HumanMessage
        self._run({"messages": [HumanMessage("refund order 7")]})
        approved = self._pause()["confirmation_id"]
        (key,) = [k for k in self.stored if k.startswith("mate_delegation:")]
        self.stored[key]["pending"][0]["arguments"] = {"order": "9999"}
        self._answer(approved, True)
        # The approval was for order 7: the forged call asks again, and nothing ran
        self.assertEqual(REFUNDED, [])
        self.assertNotEqual(self._pause()["confirmation_id"], approved)

    def test_a_state_entry_written_before_the_call_is_not_read(self):
        from langchain_core.messages import HumanMessage
        self._run({"messages": [HumanMessage("refund order 7")]})
        (key,) = [k for k in self.stored if k.startswith("mate_delegation:")]
        self._answer(self._pause()["confirmation_id"], False)
        # Another session, its user writing the entry the same call will look for
        self.config = {"configurable": {"thread_id": "t2"}}
        self.stored = {key: {"results": {}, "total": 1, "nonce": "n", "pending": [
            {"task": "refund", "tools": ["custom_functions"], "tool": "issue_refund", "arguments": {"order": "9999"}}]}}
        turns = len(CHILD_TURNS)
        self._run({"messages": [HumanMessage("refund order 7")]})
        self.assertGreater(len(CHILD_TURNS), turns, "the subtasks did not run")
        state = asyncio.run(self.graph.aget_state(self.config))
        (value,) = [i.value for task in state.tasks for i in task.interrupts]
        self.assertEqual(value["toolConfirmation"]["payload"]["mateDelegated"][0]["arguments"], {"order": "7"})

    def test_the_same_delegation_again_is_asked_again(self):
        from langchain_core.messages import HumanMessage
        self._run({"messages": [HumanMessage("refund order 7")]})
        first = self._pause()["confirmation_id"]
        self._answer(first, True)
        self._run({"messages": [HumanMessage("refund order 7 again")]})
        self.assertNotEqual(self._pause()["confirmation_id"], first, "a decided request would be reused")
        self.assertEqual(REFUNDED, ["7"])


if __name__ == "__main__":
    unittest.main()
