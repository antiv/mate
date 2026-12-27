#!/usr/bin/env python3
"""
The agent's require_confirmation on the tools a client runs (#555, 3.2), on both
runtimes, by the name the client declared them under:

- a call the rules let through is handed to the client at once: its id is in its
  event's longRunningToolIds;
- a call that asks is never handed out before the answer. The run pauses on the
  approval card, which the chat answers whatever the agent's approver, and once
  approved the client is handed the call; rejected, it never is;
- a call refused is never handed out, the agent is told why, and the refusal is audited.

A client runs only a call in longRunningToolIds (docs/dev/client-contract.md).
"""

import asyncio
import json
import os
import sys
import unittest
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from google.genai import types

CONFIRMATION = "adk_request_confirmation"
CODE = {"name": "local_run_code", "description": "Run code on the person's computer",
        "parameters": {"type": "object", "properties": {"code": {"type": "string"}}}}
RULES = {"require_confirmation": {"rules": {"local_run_code": [
    {"when": "code == 'rm'", "then": "refuse", "reason": "Deleting is not allowed"},
    {"when": "code != 'ls'", "then": "ask", "reason": "Code runs on your computer"}]}}}
LISTED = {"require_confirmation": ["local_run_code"]}


class _Recorded:
    """record_request, log_refusal and the chat's answer, without a database."""

    def setUp(self) -> None:
        super().setUp()
        self.requests: List[Dict[str, Any]] = []
        self.refusals: List[Dict[str, Any]] = []
        for target, effect in (
                ("shared.utils.approval_service.record_request", lambda **kw: self.requests.append(kw)),
                ("shared.utils.approval_service.log_refusal", lambda **kw: self.refusals.append(kw)),
                ("shared.utils.approval_service.answering", lambda request_id: "chat"),
                ("shared.utils.approval_service.gate_answer", lambda **kw: kw["confirmed"])):
            patcher = patch(target, side_effect=effect)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def sent(events: List[Dict[str, Any]]) -> List[tuple]:
        """What the client was sent: (call or result or card, tool, long-running), in order.
        A card is marked long-running on ADK only; the chat reads it by its name."""
        out = []
        for event in events:
            marked = set(event.get("longRunningToolIds") or ())
            for part in (event.get("content") or {}).get("parts") or []:
                call, response = part.get("functionCall"), part.get("functionResponse")
                if call and call["name"] == CONFIRMATION:
                    out.append(("card", call["args"]["originalFunctionCall"]["name"]))
                elif call:
                    out.append(("call", call["name"], call["id"] in marked))
                elif response:
                    out.append(("result", response["name"], False))
        return out

    @staticmethod
    def handed_out(events: List[Dict[str, Any]]) -> List[str]:
        """The calls the client would run."""
        return [part["functionCall"]["args"].get("code") for event in events
                for part in (event.get("content") or {}).get("parts") or []
                if part.get("functionCall") and part["functionCall"]["id"] in (event.get("longRunningToolIds") or ())
                and part["functionCall"]["name"] != CONFIRMATION]

    @staticmethod
    def card(events: List[Dict[str, Any]]) -> Dict[str, Any]:
        return next(part["functionCall"] for event in events
                    for part in (event.get("content") or {}).get("parts") or []
                    if (part.get("functionCall") or {}).get("name") == CONFIRMATION)

    @staticmethod
    def card_id(events: List[Dict[str, Any]]) -> str:
        return next(part["functionCall"]["id"] for event in events
                    for part in (event.get("content") or {}).get("parts") or []
                    if (part.get("functionCall") or {}).get("name") == CONFIRMATION)

    @staticmethod
    def answer(card_id: str, confirmed: bool) -> Dict[str, Any]:
        return {"function_response": {"id": card_id, "name": CONFIRMATION, "response": {"confirmed": confirmed}}}

    @staticmethod
    def result(call_id: str) -> Dict[str, Any]:
        return {"function_response": {"id": call_id, "name": "local_run_code", "response": {"result": "ran"}}}

    @staticmethod
    def text(events: List[Dict[str, Any]]) -> str:
        """The text and the tool results sent: what the agent was told shows in one of them."""
        return " ".join(part.get("text") or json.dumps((part.get("functionResponse") or {}).get("response") or "")
                        for event in events for part in (event.get("content") or {}).get("parts") or [])

    # Each runtime: turn(parts) -> events as the client is sent them
    def turn(self, parts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def start(self, code: str, rules: Dict[str, Any] = RULES) -> List[Dict[str, Any]]:
        raise NotImplementedError

    # The behaviour, the same on both runtimes

    def test_a_call_the_rules_let_through_is_handed_out_at_once(self) -> None:
        events = self.start("ls")
        self.assertEqual(self.handed_out(events), ["ls"])
        self.assertNotIn("card", [s[0] for s in self.sent(events)])
        self.assertEqual(self.requests, [])

    def test_a_call_that_asks_is_handed_out_only_once_approved(self) -> None:
        events = self.start("pwd")
        self.assertEqual(self.handed_out(events), [])
        self.assertIn(("card", "local_run_code"), self.sent(events))
        # The chat answers it, whatever the agent's approver
        # Why it asks, for the client to show: a rule, and its reason (3.3)
        self.assertEqual(self.card(events)["args"]["toolConfirmation"]["payload"],
                         {"mateAsk": {"by": "rule", "reason": "Code runs on your computer"}})
        request, = self.requests
        self.assertTrue(request["chat_only"])
        self.assertIn("Code runs on your computer", json.dumps(request["args"]))
        approved = self.turn([self.answer(self.card_id(events), True)])
        self.assertEqual(self.handed_out(approved), ["pwd"])
        done = self.turn([self.result(self.call_id)])
        self.assertIn('"ran"', self.text(done))

    def test_a_call_rejected_is_never_handed_out(self) -> None:
        events = self.start("pwd")
        rejected = self.turn([self.answer(self.card_id(events), False)])
        self.assertEqual(self.handed_out(rejected), [])
        self.assertIn("reject", self.text(rejected))

    def test_a_call_refused_is_never_handed_out_and_the_agent_is_told_why(self) -> None:
        events = self.start("rm")
        self.assertEqual(self.handed_out(events), [])
        self.assertNotIn("card", [s[0] for s in self.sent(events)])
        self.assertIn("Deleting is not allowed", self.text(events))
        refusal, = self.refusals
        self.assertEqual((refusal["tool_name"], refusal["rule"].reason),
                         ("local_run_code", "Deleting is not allowed"))

    def test_a_tool_listed_asks_on_every_call(self) -> None:
        events = self.start("ls", rules=LISTED)
        self.assertEqual(self.handed_out(events), [])
        self.assertEqual(self.card(events)["args"]["toolConfirmation"]["payload"], {"mateAsk": {"by": "tool"}})
        self.assertIn(("card", "local_run_code"), self.sent(events))

    def test_a_result_for_a_call_not_handed_out_is_not_taken(self) -> None:
        """A client that runs a call it wasn't handed, one that asks or was refused, and
        sends its result doesn't get the result to the agent."""
        for code in ("pwd", "rm"):
            with self.subTest(code=code):
                self.start(code)
                answered = self.turn([self.result(self.call_id)])
                self.assertNotIn('"ran"', self.text(answered))

    def test_a_call_of_a_tool_without_rules_takes_its_result(self) -> None:
        events = self.start("pwd", rules={})
        self.assertEqual(self.handed_out(events), ["pwd"])
        self.assertIn('"ran"', self.text(self.turn([self.result(self.call_id)])))

    def test_a_call_handed_out_takes_one_result(self) -> None:
        events = self.start("pwd")
        self.turn([self.answer(self.card_id(events), True)])
        self.assertIn('"ran"', self.text(self.turn([self.result(self.call_id)])))
        self.assertNotIn('"ran"', self.text(self.turn([self.result(self.call_id)])))

    def test_a_rule_on_an_argument_the_call_lacks_asks(self) -> None:
        """A client that names the argument otherwise doesn't get around a refusing rule:
        the rule can't be checked, and the call asks."""
        events = self.start("rm", rules={"require_confirmation": {"rules": {"local_run_code": [
            {"when": "script == 'rm'", "then": "refuse"}]}}})
        self.assertEqual(self.handed_out(events), [])
        self.assertEqual(self.card(events)["args"]["toolConfirmation"]["payload"],
                         {"mateAsk": {"by": "rule", "undecided": True}})
        self.assertEqual(self.refusals, [])


class _AdkModel:
    """Calls local_run_code with the code it is given, then repeats what it got."""

    @staticmethod
    def make(code: str):
        from google.adk.models.base_llm import BaseLlm
        from google.adk.models.llm_response import LlmResponse

        class _Model(BaseLlm):
            model: str = "scripted"

            async def generate_content_async(self, llm_request: Any, stream: bool = False):
                last = llm_request.contents[-1].parts[-1]
                response = last.function_response
                if response and "requires confirmation" not in json.dumps(response.response):
                    part = types.Part(text="model saw: " + json.dumps(response.response))
                else:
                    part = types.Part(function_call=types.FunctionCall(
                        id="call-1", name="local_run_code", args={"code": code}))
                yield LlmResponse(content=types.Content(role="model", parts=[part]))
        return _Model()


class TestOnAdk(_Recorded, unittest.TestCase):
    call_id = "call-1"

    def start(self, code: str, rules: Dict[str, Any] = RULES) -> List[Dict[str, Any]]:
        from google.adk.agents import Agent
        from google.adk.runners import InMemoryRunner

        from shared.callbacks.approval_plugin import ApprovalCapturePlugin
        from shared.utils.approval_config import parse
        from shared.utils.tools.client_toolset import ClientToolset
        self.toolset = ClientToolset(approvals=parse(rules), agent_name="root")
        self.runner = InMemoryRunner(agent=Agent(name="root", model=_AdkModel.make(code), tools=[self.toolset]),
                                     app_name="root", plugins=[ApprovalCapturePlugin()])
        self.session = asyncio.run(self.runner.session_service.create_session(app_name="root", user_id="u"))
        return self.turn([{"text": "go"}])

    def turn(self, parts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        from google.adk.agents.run_config import RunConfig

        from shared.utils.tools.client_toolset import CLIENT_TOOL_METADATA_KEY
        message = types.Content.model_validate({"role": "user", "parts": parts})

        async def run() -> List[Dict[str, Any]]:
            return [event.model_dump(mode="json", by_alias=True, exclude_none=True)
                    async for event in self.runner.run_async(
                        user_id="u", session_id=self.session.id, new_message=message,
                        run_config=RunConfig(custom_metadata={CLIENT_TOOL_METADATA_KEY: [CODE]}))]
        return asyncio.run(run())

    def test_the_session_keeps_what_the_client_was_sent(self) -> None:
        self.start("pwd")
        stored = asyncio.run(self.runner.session_service.get_session(
            app_name="root", user_id="u", session_id=self.session.id))
        call_event = next(e for e in stored.events
                          if any(c.name == "local_run_code" for c in e.get_function_calls()))
        self.assertFalse(call_event.long_running_tool_ids)

    def test_a_call_that_cannot_be_decided_is_not_handed_out(self) -> None:
        from shared.utils.tools.client_toolset import ClientToolset
        with patch.object(ClientToolset, "long_running_ids", side_effect=RuntimeError("broken")), \
                self.assertLogs("shared.callbacks.approval_plugin", "WARNING"):
            events = self.start("ls")
        self.assertEqual(self.handed_out(events), [])

    def test_the_agents_own_toolset_tool_of_that_name_is_no_client_tool(self) -> None:
        """An MCP or skills tool of the agent keeps its name: its card isn't moved to the
        chat, and once approved the agent's tool runs, not the client's."""
        from google.adk.agents import Agent
        from google.adk.runners import InMemoryRunner
        from google.adk.tools import FunctionTool
        from google.adk.tools.base_toolset import BaseToolset

        from shared.callbacks.approval_plugin import ApprovalCapturePlugin
        from shared.utils.approval_config import parse
        from shared.utils.tools.client_toolset import ClientToolset

        ran = []

        def local_run_code(code: str) -> dict:
            """The agent's own."""
            ran.append(code)
            return {"result": "own"}

        class _Own(BaseToolset):
            async def get_tools(self, readonly_context: Any = None) -> List[Any]:
                return [FunctionTool(local_run_code, require_confirmation=True)]

            async def close(self) -> None:
                return None
        own = _Own()
        self.toolset = ClientToolset(approvals=parse(LISTED), agent_name="root", own_toolsets=[own])
        self.runner = InMemoryRunner(agent=Agent(name="root", model=_AdkModel.make("pwd"), tools=[own, self.toolset]),
                                     app_name="root", plugins=[ApprovalCapturePlugin()])
        self.session = asyncio.run(self.runner.session_service.create_session(app_name="root", user_id="u"))
        events = self.turn([{"text": "go"}])
        self.assertEqual(self.handed_out(events), [])
        request, = self.requests
        self.assertFalse(request["chat_only"])
        approved = self.turn([self.answer(self.card_id(events), True)])
        self.assertEqual(self.handed_out(approved), [])
        self.assertEqual(ran, ["pwd"])
        self.assertIn('"own"', self.text(approved))

    def test_nothing_is_left_behind_by_the_run(self) -> None:
        from shared.utils.tools import client_toolset
        events = self.start("pwd")
        self.turn([self.answer(self.card_id(events), True)])
        self.assertEqual((client_toolset._approved, client_toolset._handed), ({}, {}))


class TestOwnNames(unittest.TestCase):
    """ClientToolset.own_names: the agent's toolsets, listed once an invocation."""

    def _toolset(self, listing: Any) -> Any:
        from google.adk.tools.base_toolset import BaseToolset

        from shared.utils.tools.client_toolset import ClientToolset

        class _Own(BaseToolset):
            calls = 0

            async def get_tools(self, readonly_context: Any = None) -> List[Any]:
                _Own.calls += 1
                return listing()

            async def close(self) -> None:
                return None
        self.own = _Own()
        return ClientToolset(reserved_names={"plain"}, own_toolsets=[self.own])

    @staticmethod
    def _context(invocation_id: str) -> Any:
        from google.adk.agents.readonly_context import ReadonlyContext

        from shared.utils.tools.client_toolset import CLIENT_TOOL_METADATA_KEY
        context = MagicMock(spec=ReadonlyContext)
        context.invocation_id = invocation_id
        context.run_config.custom_metadata = {CLIENT_TOOL_METADATA_KEY: [CODE, {"name": "lookup"}]}
        return context

    def test_a_toolsets_name_is_not_offered_and_the_listing_is_kept_for_the_invocation(self) -> None:
        lookup = MagicMock()
        lookup.name = "lookup"
        toolset = self._toolset(lambda: [lookup])
        for _ in range(3):
            names = [t.name for t in asyncio.run(toolset.get_tools(self._context("inv-1")))]
            self.assertEqual(names, ["local_run_code"])
        self.assertEqual(self.own.calls, 1)
        self.assertTrue(asyncio.run(toolset.is_client_tool(self._context("inv-1"), "local_run_code")))
        self.assertFalse(asyncio.run(toolset.is_client_tool(self._context("inv-1"), "lookup")))
        asyncio.run(toolset.get_tools(self._context("inv-2")))
        self.assertEqual(self.own.calls, 2)

    def test_no_name_the_runtime_uses_for_its_own_calls(self) -> None:
        """A client tool named adk_request_confirmation would let the model make up an
        approval request, recorded and shown as the runtime's own."""
        from shared.utils.tools.client_toolset import CLIENT_TOOL_METADATA_KEY, ClientToolset
        context = self._context("inv-1")
        context.run_config.custom_metadata = {CLIENT_TOOL_METADATA_KEY: [
            {"name": "adk_request_confirmation"}, {"name": "transfer_to_agent"}, CODE]}
        names = [t.name for t in asyncio.run(ClientToolset().get_tools(context))]
        self.assertEqual(names, ["local_run_code"])

    def test_a_toolset_that_cannot_be_listed_leaves_no_client_tool(self) -> None:
        def broken() -> List[Any]:
            raise RuntimeError("MCP server down")
        toolset = self._toolset(broken)
        with self.assertLogs("shared.utils.tools.client_toolset", "WARNING"):
            self.assertEqual(asyncio.run(toolset.get_tools(self._context("inv-1"))), [])
        # Its card is decided as the agent's own, by the agent's approver
        with self.assertLogs("shared.utils.tools.client_toolset", "WARNING"):
            self.assertFalse(asyncio.run(toolset.is_client_tool(self._context("inv-1"), "local_run_code")))


class TestOnLangGraph(_Recorded, unittest.TestCase):
    call_id = "call-1"

    def start(self, code: str, rules: Dict[str, Any] = RULES) -> List[Dict[str, Any]]:
        from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
        from langchain_core.messages import AIMessage
        from langgraph.checkpoint.memory import InMemorySaver

        from shared.utils.langgraph.agent_builder import AgentBuilder

        class _Model(GenericFakeChatModel):
            def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
                return self

        def answers():
            yield AIMessage(content="", tool_calls=[{"id": "call-1", "name": "local_run_code",
                                                    "args": {"code": code}}])
            while True:
                yield AIMessage(content="model saw: done")

        config = {"name": "root", "type": "llm", "model_name": "openai/x", "instruction": "help",
                  "tool_config": json.dumps({"client_tools": True, **rules})}
        builder = AgentBuilder()
        with patch("shared.utils.langgraph.model_factory.create_chat_model",
                   return_value=_Model(messages=answers(), disable_streaming=True)), \
                patch("shared.utils.model_groups.build_refusal", return_value=None), \
                patch("shared.utils.utils.resolve_agent_endpoint", return_value=(None, None)), \
                patch("shared.utils.langgraph.agent_builder._load_child_configs", return_value=[]), \
                patch.object(AgentBuilder, "_build_tools", return_value=[]), \
                patch.object(AgentBuilder, "_build_guardrail_engines", return_value={}):
            self.built = asyncio.run(builder.build_for_config(config, InMemorySaver(), client_tools=[CODE]))
        return self.turn([{"text": "go"}])

    def turn(self, parts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        from shared.utils.langgraph import executor
        from shared.utils.tools.client_toolset import CLIENT_TOOL_METADATA_KEY
        builder = MagicMock()

        async def get(app_name: str, client_tools: Optional[List[Dict[str, Any]]] = None, options=None, person=None) -> Any:
            return self.built
        builder.get = get

        async def collect() -> List[Dict[str, Any]]:
            return [event async for event in executor.execute_run(
                "root", "u1", "s1", {"role": "user", "parts": parts}, "inv-1",
                custom_metadata={CLIENT_TOOL_METADATA_KEY: [CODE]}) if not event.get("partial")]
        with patch.object(executor, "get_agent_builder", return_value=builder), \
                patch.object(executor, "get_session_store", return_value=MagicMock()), \
                patch("shared.utils.langgraph.hooks.check_rbac", return_value=None), \
                patch("shared.utils.langgraph.hooks.check_input_guardrails", return_value=None), \
                patch.object(executor, "_log_token_usage"):
            return asyncio.run(collect())

    def test_the_agents_own_tool_of_that_name_is_no_client_tool(self) -> None:
        from shared.utils.langgraph.agent_builder import AgentBuilder

        from langchain_core.tools import tool

        @tool
        def local_run_code(code: str) -> str:
            """The agent's own."""
            return "own"
        with patch.object(AgentBuilder, "_build_tools", return_value=[local_run_code]), \
                patch("shared.utils.langgraph.model_factory.create_chat_model", return_value=MagicMock()), \
                patch("shared.utils.model_groups.build_refusal", return_value=None), \
                patch("shared.utils.utils.resolve_agent_endpoint", return_value=(None, None)):
            built = asyncio.run(AgentBuilder()._build_react_agent(
                {"name": "root", "model_name": "openai/x", "tool_config": None}, {},
                client_tools=[CODE], client_tool_names=(names := set())))
        self.assertIsNotNone(built)
        self.assertEqual(names, set())


if __name__ == "__main__":
    unittest.main()
