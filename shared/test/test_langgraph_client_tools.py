#!/usr/bin/env python3
"""
The LangGraph side of caller-declared tools.

Here a client tool is a real StructuredTool whose body only interrupts, so the
graph pauses where ADK would emit a long-running call. The resume has to be
addressed by interrupt id, so the mapping from the tool call id the caller
answers back to that interrupt is what these guard.
"""

import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared.utils.langgraph.client_tools import (CLIENT_TOOL_INTERRUPT_KEY,
                                                 build_client_tools,
                                                 client_tools_key,
                                                 pending_client_calls)
from shared.utils.langgraph.hitl import (CONFIRMATION_RESPONSE_NAME,
                                         extract_client_tool_responses,
                                         extract_confirmation_responses)

READ = {
    "name": "read",
    "description": "Read a file",
    "parameters": {"type": "object",
                   "properties": {"path": {"type": "string"}},
                   "required": ["path"]},
}
BASH = {"name": "bash", "description": "Run a command",
        "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}}}


class _Interrupt:
    def __init__(self, id_, value):
        self.id = id_
        self.value = value


class _Task:
    def __init__(self, interrupts):
        self.interrupts = interrupts


class _State:
    def __init__(self, tasks, messages=()):
        self.tasks = tasks
        self.values = {"messages": list(messages)}


class TestCacheKey(unittest.TestCase):
    """
    Compiled graphs are cached per agent. Without the tools in the key, the
    first caller's tool set would be served to every later caller.
    """

    def test_no_tools_is_the_empty_key(self):
        self.assertEqual(client_tools_key(None), "")
        self.assertEqual(client_tools_key([]), "")

    def test_different_tool_sets_get_different_keys(self):
        self.assertNotEqual(client_tools_key([READ]), client_tools_key([READ, BASH]))

    def test_the_key_ignores_declaration_order(self):
        self.assertEqual(client_tools_key([READ, BASH]), client_tools_key([BASH, READ]))

    def test_a_changed_schema_changes_the_key(self):
        changed = dict(READ, parameters={"type": "object",
                                         "properties": {"path": {"type": "string"},
                                                        "limit": {"type": "integer"}}})
        self.assertNotEqual(client_tools_key([READ]), client_tools_key([changed]))


class TestToolConstruction(unittest.TestCase):

    def test_the_callers_schema_becomes_the_tool_arguments(self):
        tool = build_client_tools([READ])[0]
        self.assertEqual(tool.name, "read")
        self.assertIn("path", tool.args)

    def test_the_injected_call_id_is_hidden_from_the_model(self):
        # It is how the pause is matched to the caller's answer, not something
        # the model should be asked to supply.
        tool = build_client_tools([READ])[0]
        self.assertNotIn("tool_call_id", tool.args)

    def test_the_agents_own_tool_wins_a_name_collision(self):
        self.assertEqual(build_client_tools([READ], reserved_names={"read"}), [])

    def test_no_name_the_runtime_uses_for_its_own_calls(self):
        # Declared on the OpenAI API, which doesn't refuse them as /run_sse does
        names = [t.name for t in build_client_tools(
            [{"name": "adk_request_confirmation"}, {"name": "transfer_to_agent"}, READ])]
        self.assertEqual(names, ["read"])

    def test_no_declarations_build_nothing(self):
        self.assertEqual(build_client_tools(None), [])


class TestPendingCalls(unittest.TestCase):

    def test_a_paused_client_call_is_reported_with_its_interrupt_id(self):
        state = _State([_Task([_Interrupt("int-1", {
            CLIENT_TOOL_INTERRUPT_KEY: {"id": "call-1", "name": "read",
                                        "args": {"path": "a.py"}}})])])
        self.assertEqual(pending_client_calls(state), [{
            "interrupt_id": "int-1", "id": "call-1", "name": "read",
            "args": {"path": "a.py"},
        }])

    def test_parallel_calls_are_all_reported(self):
        state = _State([
            _Task([_Interrupt("int-1", {CLIENT_TOOL_INTERRUPT_KEY: {"id": "c1", "name": "read"}})]),
            _Task([_Interrupt("int-2", {CLIENT_TOOL_INTERRUPT_KEY: {"id": "c2", "name": "bash"}})]),
        ])
        self.assertEqual([c["id"] for c in pending_client_calls(state)], ["c1", "c2"])

    def test_a_confirmation_pause_is_not_a_client_call(self):
        state = _State([_Task([_Interrupt("int-1", {"toolConfirmation": {"confirmed": False}})])])
        self.assertEqual(pending_client_calls(state), [])

    def test_a_finished_call_is_not_pending(self):
        # A finished task still lists its interrupt while a sibling is paused
        done = {CLIENT_TOOL_INTERRUPT_KEY: {"id": "c1", "name": "read", "args": {}}}
        paused = {CLIENT_TOOL_INTERRUPT_KEY: {"id": "c2", "name": "bash", "args": {}}}
        from langchain_core.messages import ToolMessage
        state = _State([_Task([_Interrupt("int-1", done)]), _Task([_Interrupt("int-2", paused)])],
                       messages=[ToolMessage(content="body", tool_call_id="c1")])
        self.assertEqual([c["id"] for c in pending_client_calls(state)], ["c2"])

    def test_an_unpaused_state_has_nothing_pending(self):
        self.assertEqual(pending_client_calls(_State([])), [])


class TestResponseExtraction(unittest.TestCase):

    def test_a_tool_result_is_read_in_either_casing(self):
        for key in ("function_response", "functionResponse"):
            message = {"parts": [{key: {"id": "c1", "name": "read",
                                        "response": {"result": "body"}}}]}
            self.assertEqual(extract_client_tool_responses(message),
                             [{"id": "c1", "name": "read", "result": "body"}])

    def test_a_confirmation_answer_is_not_mistaken_for_a_tool_result(self):
        message = {"parts": [{"function_response": {
            "id": "c1", "name": CONFIRMATION_RESPONSE_NAME,
            "response": {"confirmed": True}}}]}
        self.assertEqual(extract_client_tool_responses(message), [])
        self.assertEqual(extract_confirmation_responses(message), {"c1": True})

    def test_parallel_results_keep_their_order(self):
        message = {"parts": [
            {"functionResponse": {"id": "c1", "name": "read", "response": {"result": "a"}}},
            {"functionResponse": {"id": "c2", "name": "bash", "response": {"result": "b"}}},
        ]}
        self.assertEqual([r["id"] for r in extract_client_tool_responses(message)],
                         ["c1", "c2"])

    def test_a_plain_text_message_carries_no_results(self):
        self.assertEqual(extract_client_tool_responses({"parts": [{"text": "hi"}]}), [])


class TestParallelCallsDrainInOneRoundTrip(unittest.TestCase):
    """
    A tool node surfaces one pause at a time, so two client tools in one
    assistant turn pause twice. The caller answers both at once, so the executor
    has to drain the second pause itself — otherwise it would ask again for a
    result it already has.

    The node runs its calls in parallel threads and LangGraph hands resume
    values out by call order, so which call draws a value is a coin toss: the
    result has to reach the call it was meant for whichever way the toss goes.
    """

    def _graph(self):
        from langchain_core.messages import AIMessage
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.graph import END, START, MessagesState, StateGraph
        from langgraph.prebuilt import ToolNode

        tools = build_client_tools([READ, BASH])
        builder = StateGraph(MessagesState)
        builder.add_node("tools", ToolNode(tools))
        builder.add_edge(START, "tools")
        builder.add_edge("tools", END)
        graph = builder.compile(checkpointer=InMemorySaver())
        call = AIMessage(content="", tool_calls=[
            {"id": "call_1", "name": "read", "args": {"path": "a.py"}},
            {"id": "call_2", "name": "bash", "args": {"cmd": "ls"}},
        ])
        return graph, call

    def test_both_results_are_delivered(self):
        import asyncio

        from langgraph.types import Command

        from shared.utils.langgraph.executor import _resume_map

        graph, call = self._graph()

        async def run(thread_id):
            config = {"configurable": {"thread_id": thread_id}}
            await graph.ainvoke({"messages": [call]}, config=config)
            answers = {"call_1": "import os", "call_2": "a.py b.py"}
            resume_map = await _resume_map(graph, config, answers)
            self.assertTrue(resume_map)
            graph_input = Command(resume=resume_map)
            for _ in range(10):
                out = await graph.ainvoke(graph_input, config=config)
                resume_map = await _resume_map(graph, config, answers)
                if not resume_map:
                    return out
                graph_input = Command(resume=resume_map)
            self.fail("the resume loop did not end")

        # Repeated because the misdelivery this guards against showed on about
        # half of the runs.
        for attempt in range(12):
            out = asyncio.run(run(f"t-{attempt}"))
            results = {m.tool_call_id: m.content for m in out["messages"] if m.type == "tool"}
            self.assertEqual(results, {"call_1": "import os", "call_2": "a.py b.py"})

    def test_a_result_nothing_is_waiting_for_ends_the_loop(self):
        import asyncio

        from shared.utils.langgraph.executor import _resume_map

        graph, _ = self._graph()
        config = {"configurable": {"thread_id": "t-idle"}}
        self.assertEqual(asyncio.run(_resume_map(graph, config, {"call_9": "x"})), {})


def _graph(calls):
    """A react agent that makes these client tool calls, then answers "done"."""
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.prebuilt import create_react_agent

    from shared.utils.langgraph.agent_builder import BuiltAgent

    class _Model(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    model = _Model(messages=iter([AIMessage(content="", tool_calls=calls), AIMessage(content="done")]),
                   disable_streaming=True)
    graph = create_react_agent(model, tools=build_client_tools([READ]), checkpointer=InMemorySaver())
    return BuiltAgent("root", graph, "openai/x", {"name": "root"})


class TestWhatTheClientIsSent(unittest.TestCase):
    """
    The client contract on /run_sse: the client runs a call that is in its event's
    longRunningToolIds, as ADK emits a long-running call. LangGraph sent the pause as an
    adk_request_confirmation card naming a "clientToolCall", so a client found nothing to
    run, and showed a card that named no tool.
    """

    def _turn(self, built, parts):
        from unittest.mock import MagicMock, patch

        from shared.utils.langgraph import executor
        builder = MagicMock()

        async def get(app_name, client_tools=None, options=None, person=None):
            return built
        builder.get = get
        self.recorded = []

        async def collect():
            return [event async for event in executor.execute_run(
                "root", "u1", "s1", {"role": "user", "parts": parts}, "inv-1")
                if not event.get("partial")]
        with patch.object(executor, "get_agent_builder", return_value=builder), \
                patch.object(executor, "get_session_store", return_value=MagicMock()), \
                patch("shared.utils.langgraph.hooks.check_rbac", return_value=None), \
                patch("shared.utils.langgraph.hooks.check_input_guardrails", return_value=None), \
                patch("shared.utils.approval_service.record_request",
                      side_effect=lambda **kw: self.recorded.append(kw)), \
                patch.object(executor, "_log_token_usage"):
            return asyncio.run(collect())

    @staticmethod
    def _sent(events):
        """(kind, id, long-running) of each function part, in order."""
        out = []
        for event in events:
            for part in (event.get("content") or {}).get("parts") or []:
                item = part.get("functionCall") or part.get("functionResponse")
                if item:
                    kind = item["name"] if item["name"] == "adk_request_confirmation" else \
                        "call" if "functionCall" in part else "result"
                    out.append((kind, item["id"], item["id"] in (event.get("longRunningToolIds") or ())))
        return out

    @staticmethod
    def _result(call_id):
        return {"function_response": {"id": call_id, "name": "read", "response": {"result": "text"}}}

    def test_a_call_is_sent_as_the_call_the_client_runs(self):
        events = self._turn(_graph([{"id": "c1", "name": "read", "args": {"path": "a"}}]),
                            [{"text": "go"}])
        # The model's call, then the pause on it: the call, long-running
        self.assertEqual(self._sent(events), [("call", "c1", False), ("call", "c1", True)])
        self.assertEqual(events[-1]["content"]["parts"][0]["functionCall"]["args"], {"path": "a"})
        self.assertEqual(self.recorded, [])

    def test_the_result_resumes_the_run(self):
        built = _graph([{"id": "c1", "name": "read", "args": {"path": "a"}}])
        self._turn(built, [{"text": "go"}])
        events = self._turn(built, [self._result("c1")])
        self.assertEqual(self._sent(events), [("result", "c1", False)])
        self.assertEqual(events[-1]["content"]["parts"], [{"text": "done"}])

    def test_answering_one_of_two_calls_does_not_send_the_other_again(self):
        built = _graph([{"id": "c1", "name": "read", "args": {"path": "a"}},
                        {"id": "c2", "name": "read", "args": {"path": "b"}}])
        first = self._turn(built, [{"text": "go"}])
        self.assertEqual([s for s in self._sent(first) if s[2]], [("call", "c1", True), ("call", "c2", True)])
        # c2 pauses again: the client has it already, and would run it twice
        second = self._turn(built, [self._result("c1")])
        self.assertEqual(self._sent(second), [("result", "c1", False)])
        # c1's result came already
        third = self._turn(built, [self._result("c2")])
        self.assertEqual(self._sent(third), [("result", "c2", False)])
        self.assertEqual(third[-1]["content"]["parts"], [{"text": "done"}])


class TestPausesWhenTheStreamFails(unittest.TestCase):
    """Held pauses are still sent when the stream ends in an error."""

    def test_a_pause_before_an_error_is_sent(self):
        from shared.utils.langgraph.event_translator import translate_stream

        async def stream():
            yield (), "updates", {"__interrupt__": (_Interrupt("i1", {
                CLIENT_TOOL_INTERRUPT_KEY: {"id": "c1", "name": "read", "args": {}}}),)}
            raise RuntimeError("a sibling tool failed")

        async def collect(sent):
            async for event, _ in translate_stream(stream(), "root", "inv"):
                sent.append(event)

        sent = []
        with self.assertRaises(RuntimeError):
            asyncio.run(collect(sent))
        self.assertEqual([e["longRunningToolIds"] for e in sent], [["c1"]])


if __name__ == "__main__":
    unittest.main()
