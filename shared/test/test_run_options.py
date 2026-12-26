#!/usr/bin/env python3
"""
What a caller of /v1 asks of a run (shared/utils/run_options.py), on both runtimes:
each agent is built as its runtime builds it and calls a real HTTP endpoint, a stand-in
OpenAI-compatible model, whose requests are checked.
"""

import asyncio
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from unittest.mock import patch

from shared.utils import run_options
from shared.utils.models import AgentConfig

SCHEMA = {"type": "object", "required": ["city"],
          "properties": {"city": {"type": "string", "enum": ["Oslo"]},
                         # a name LangChain's own tools would take for themselves
                         "config": {"type": "object", "properties": {"n": {"type": "integer"}}}}}
FORMAT = {"type": "json_schema", "json_schema": {"name": "place", "schema": SCHEMA}}
ANSWER = {"city": "Oslo", "config": {"n": 1}}
# LiteLLM knows the first takes a schema, and knows nothing of the second
KNOWN, UNKNOWN = "openai/gpt-4o", "openrouter/some/model"

REQUESTS: List[Dict[str, Any]] = []


class _Model(BaseHTTPRequestHandler):
    """Answers in the format asked for, through the tool when it is offered."""

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        REQUESTS.append(body)
        tools = [t["function"]["name"] for t in body.get("tools") or []]
        delta: Dict[str, Any] = {"role": "assistant", "content": json.dumps(ANSWER)}
        if "set_model_response" in tools:
            delta = {"role": "assistant", "content": None, "tool_calls": [{
                "index": 0, "id": "c1", "type": "function",
                "function": {"name": "set_model_response", "arguments": json.dumps(ANSWER)}}]}
        chunks = [{"index": 0, "delta": delta, "finish_reason": None},
                  {"index": 0, "delta": {}, "finish_reason": "length" if body["messages"][-1]["content"] == "long"
                   else "stop"}]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in chunks:
            self.wfile.write(b"data: " + json.dumps({
                "id": "x", "object": "chat.completion.chunk", "created": 1, "model": body["model"],
                "choices": [chunk]}).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args: Any) -> None:
        pass


class _Runtime:
    """The cases, run by each runtime."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        REQUESTS.clear()

    def _events(self, config: Dict[str, Any], options: Dict[str, Any], text: str) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def _run(self, options: Dict[str, Any], model: str = KNOWN, text: str = "hi", **row: Any) -> str:
        """The run's final text; the model's requests are in REQUESTS."""
        config = {"name": "place_agent", "type": "llm", "instruction": "Answer.", "model_name": model,
                  "model_base_url": f"http://127.0.0.1:{self.server.server_port}/v1", "model_api_key": "k",
                  "project_id": 1, **row}
        self.events = self._events(config, options, text)
        self.last = [e for e in self.events if not e.get("partial")][-1]
        return "".join(p.get("text") or "" for p in self.last["content"]["parts"])

    def _tools(self) -> List[str]:
        return [t["function"]["name"] for t in REQUESTS[-1].get("tools") or []]

    def test_no_options_change_nothing(self) -> None:
        self._run({})
        sent = REQUESTS[-1]
        self.assertFalse([k for k in ("response_format", "temperature", "max_tokens", "max_completion_tokens")
                          if sent.get(k) is not None])
        self.assertEqual(self._tools(), [])

    def test_the_provider_holds_the_answer_to_the_schema_when_it_can(self) -> None:
        self.assertEqual(json.loads(self._run({"response_format": FORMAT})), ANSWER)
        self.assertEqual(REQUESTS[-1]["response_format"], FORMAT)
        self.assertEqual(self._tools(), [])

    def test_a_model_not_known_to_answers_through_the_tool(self) -> None:
        self.assertEqual(json.loads(self._run({"response_format": FORMAT}, model=UNKNOWN)), ANSWER)
        self.assertEqual(self._tools(), ["set_model_response"])
        # The schema as the caller wrote it, nested objects and enums included
        parameters = REQUESTS[-1]["tools"][0]["function"]["parameters"]
        self.assertEqual(parameters["properties"]["city"]["enum"], ["Oslo"])
        self.assertEqual(parameters["properties"]["config"]["properties"], {"n": {"type": "integer"}})
        self.assertIn("set_model_response", json.dumps(REQUESTS[-1]["messages"]))
        self.assertEqual(len(REQUESTS), 1)

    def test_json_object(self) -> None:
        self._run({"response_format": {"type": "json_object"}})
        self.assertEqual(REQUESTS[-1]["response_format"], {"type": "json_object"})
        self.assertIn("one JSON object", json.dumps(REQUESTS[-1]["messages"]))
        self._run({"response_format": {"type": "json_object"}}, model=UNKNOWN)
        self.assertIsNone(REQUESTS[-1].get("response_format"))
        self.assertIn("one JSON object", json.dumps(REQUESTS[-1]["messages"]))

    def test_an_agent_s_own_schema_stays(self) -> None:
        own = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
        self._run({"response_format": FORMAT}, model=UNKNOWN, output_schema=json.dumps(own))
        asked = json.dumps([REQUESTS[-1].get("tools"), REQUESTS[-1].get("response_format")])
        self.assertIn('"city"', asked)
        self.assertNotIn('"config"', asked)

    def test_the_lowest_limit_holds_and_the_request_s_temperature(self) -> None:
        def sent() -> Any:
            return (REQUESTS[-1].get("max_tokens") or REQUESTS[-1].get("max_completion_tokens"),
                    REQUESTS[-1]["temperature"])
        own = json.dumps({"max_output_tokens": 100, "temperature": 0.9})
        for asked, limit in ((40, 40), (500, 100)):
            self._run({"max_output_tokens": asked, "temperature": 0.1}, generate_content_config=own)
            self.assertEqual(sent(), (limit, 0.1))
        self._run({"max_output_tokens": 10 ** 7, "temperature": 0.1})
        self.assertEqual(sent(), (16384, 0.1))

    def test_an_answer_cut_off_says_so(self) -> None:
        self._run({"max_output_tokens": 5}, text="long")
        self.assertEqual(self.last.get("finishReason") or self.last.get("finish_reason"), "MAX_TOKENS")


class TestAdk(_Runtime, unittest.TestCase):

    def _events(self, config: Dict[str, Any], options: Dict[str, Any], text: str) -> List[Dict[str, Any]]:
        from google.adk.agents.run_config import RunConfig, StreamingMode
        from google.adk.runners import Runner
        from google.adk.sessions.in_memory_session_service import InMemorySessionService
        from google.genai import types
        from shared.utils.agent_manager import AgentManager
        from shared.utils.utils import create_app_with_context_caching

        async def go() -> List[Dict[str, Any]]:
            app = create_app_with_context_caching(
                root_agent=AgentManager().initialize_agent_from_config(AgentConfig(**config)), app_name="place_agent")
            sessions = InMemorySessionService()
            runner = Runner(app=app, session_service=sessions)
            session = await sessions.create_session(app_name="place_agent", user_id="u")
            return [event.model_dump(mode="json", exclude_none=True, by_alias=True) async for event in runner.run_async(
                user_id="u", session_id=session.id, new_message=types.Content(role="user", parts=[types.Part(text=text)]),
                run_config=RunConfig(streaming_mode=StreamingMode.SSE,
                                     custom_metadata={run_options.METADATA_KEY: options} if options else None))]

        with patch("shared.callbacks.rbac_callback.rbac_before_model_callback", return_value=None), \
                patch("shared.callbacks.guardrail_callback._get_guardrail_engine", return_value=self._engine()):
            return asyncio.run(go())

    blocked: Optional[str] = None
    action = "block"
    phase = "output"

    def _engine(self) -> Any:
        if not self.blocked:
            return None
        from shared.utils.guardrails.engine import GuardrailEngine
        return GuardrailEngine({"guardrails": [{"type": "content_policy", "enabled": True, "action": self.action,
                                                "apply_to": self.phase, "config": {"blocklist": [self.blocked]}}]})

    def _said(self) -> str:
        """Everything the run's events carry, but the request's own options."""
        return json.dumps([{**event, "customMetadata": None} for event in self.events])

    def test_the_output_guardrails_see_an_answer_given_through_the_tool(self) -> None:
        self.blocked = "Oslo"
        answer = self._run({"response_format": FORMAT}, model=UNKNOWN)
        self.assertIn("blocked by safety guardrail", answer)
        self.assertNotIn("Oslo", self._said())

    def test_the_output_guardrails_see_the_answer_of_an_agent_with_its_own_schema(self) -> None:
        own = json.dumps({"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]})
        self.blocked = "Oslo"
        # Beside other tools the answer is a call of set_model_response, without them it is text
        for tools in ("set_model_response", None):
            for self.action in ("block", "redact"):
                with self.subTest(tools=tools, action=self.action):
                    answer = self._run({}, model=UNKNOWN, output_schema=own,
                                       tool_config=json.dumps({"memory_blocks": True}) if tools else None)
                    self.assertEqual("set_model_response" in self._tools(), bool(tools))
                    self.assertNotIn("Oslo", self._said())
                    if self.action == "block":
                        self.assertIn("blocked by safety guardrail", answer)
                    else:
                        self.assertIn("REDACTED", json.loads(answer)["city"])

    def test_a_blocked_message_to_an_agent_with_its_own_schema(self) -> None:
        own = json.dumps({"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]})
        self.blocked, self.phase = "secret", "input"
        self.assertIn("I cannot process this request", self._run({}, text="a secret", output_schema=own))
        self.assertEqual(REQUESTS, [])

    def test_a_redaction_that_breaks_the_answer_ends_the_run_with_its_text(self) -> None:
        own = json.dumps({"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]})
        self.blocked, self.action = "city", "redact"  # the name of a field
        answer = self._run({}, model=UNKNOWN, output_schema=own, tool_config=json.dumps({"memory_blocks": True}))
        self.assertIn("REDACTED", answer)
        self.assertNotIn('"city"', self._said())
        self.assertEqual(len(REQUESTS), 1)


class TestLangGraph(_Runtime, unittest.TestCase):

    def _events(self, config: Dict[str, Any], options: Dict[str, Any], text: str) -> List[Dict[str, Any]]:
        from langchain_core.messages import HumanMessage
        from shared.utils.langgraph.agent_builder import AgentBuilder
        from shared.utils.langgraph.event_translator import translate_stream

        async def go() -> List[Dict[str, Any]]:
            built = await AgentBuilder().build_for_config(config, options=options)
            stream = built.graph.astream({"messages": [HumanMessage(content=text)]},
                                         stream_mode=["messages", "updates"], subgraphs=True)
            return [event async for event, _ in translate_stream(stream, "place_agent", "inv")]

        with patch("shared.utils.langgraph.agent_builder._load_child_configs", return_value=[]):
            return asyncio.run(go())

    def test_graphs_built_for_options_are_kept_apart_and_few(self) -> None:
        from shared.utils.langgraph import agent_builder
        builder = agent_builder.AgentBuilder()
        made: List[Any] = []

        async def build(app_name: str, client_tools: Any = None, options: Any = None, accounts: Any = None) -> Any:
            made.append(options)
            return object()

        async def go() -> None:
            plain = await builder.get("a")
            one = await builder.get("a", options={"temperature": 0.1})
            self.assertIsNot(plain, one)
            self.assertIs(await builder.get("a", options={"temperature": 0.1}), one)
            for limit in range(3):
                await builder.get("a", options={"max_output_tokens": limit + 1})
            self.assertEqual(len(builder._with_options), 2)
            self.assertIs(await builder.get("a"), plain)
            builder.invalidate("a")
            self.assertEqual(len(builder._with_options), 0)

        with patch.object(builder, "_build", side_effect=build), patch.object(agent_builder, "_OPTIONS_KEPT", 2):
            asyncio.run(go())
        self.assertEqual(len(made), 5)

    def test_a_pdf_reaches_the_model_as_a_file(self) -> None:
        from shared.utils.langgraph.executor import _new_message_to_human_message
        message = _new_message_to_human_message({"role": "user", "parts": [
            {"text": "Total?"}, {"inline_data": {"mime_type": "application/pdf", "data": "JVBERg=="}}]})
        self.assertEqual(message.content[1], {"type": "file", "file": {
            "filename": "document.pdf", "file_data": "data:application/pdf;base64,JVBERg=="}})


class TestGeneration(unittest.TestCase):

    def test_a_temperature_the_model_refuses_is_left_out(self) -> None:
        self.assertEqual(run_options.generation({"temperature": 0.2}, "openai/o3", None), {})
        self.assertEqual(run_options.generation({"temperature": 0.2}, "openai/gpt-4o", None), {"temperature": 0.2})
        self.assertEqual(run_options.generation({"temperature": 0.2}, None, None), {"temperature": 0.2})

    def test_metadata_that_isn_t_ours(self) -> None:
        for metadata in (None, [], {"other": 1}, {run_options.METADATA_KEY: "x"}):
            self.assertEqual(run_options.of_metadata(metadata), {})


if __name__ == "__main__":
    unittest.main()
