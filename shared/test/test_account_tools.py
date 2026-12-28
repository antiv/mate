#!/usr/bin/env python3
"""
Agents use the accounts people connected (#672, 1.3 and 1.4): the person stamp
(shared/utils/person_stamp.py, server/person_stamp.py), and the tools on both runtimes
(shared/utils/account_tools.py), against an MCP server and a login of the test's own.
"""

import asyncio
import json
import os
import sys
import time
import unittest
from types import SimpleNamespace
from typing import Any, AsyncIterator, Dict, List, Optional
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import httpx2
from fastapi.testclient import TestClient
from google.adk.models.llm_request import LlmRequest

from server import person_stamp as stamping
from shared.callbacks.person_plugin import PersonPlugin
from shared.test.test_account_connections import ISSUER, SERVER
from shared.test.test_connected_accounts import BASE, CONFIG, _Accounts
from shared.test.test_cross_workspace import ALICE, B, B_ROOT, BOB, _platform_admin, auth_server
from shared.utils import account_tools, agent_manager, connected_accounts, person_stamp
from shared.utils.approval_service import CONFIRMATION_CALL_NAME
from shared.utils.langgraph.agent_builder import AgentBuilder
from shared.utils.models import ApprovalRequest
from shared.utils.person_stamp import Person
from shared.utils.tools import subagent_delegation_tool as delegation
from shared.utils.tools.account_toolset import AccountToolset

SESSION = "s1"
PERSON = Person(BOB, B_ROOT, BASE)


def _tool(name: str, read_only: Optional[bool]) -> Dict[str, Any]:
    tool: Dict[str, Any] = {"name": name, "description": f"{name}.", "inputSchema": {
        "type": "object", "properties": {"day": {"type": "string"}}}}
    if read_only is not None:
        tool["annotations"] = {"readOnlyHint": read_only}
    return tool


class _Mcp:
    """The MCP server: who called what, by the token's holder."""

    def __init__(self) -> None:
        self.tools = [_tool("list_events", True), _tool("delete_event", False), _tool("unmarked", None)]
        self.calls: List[Dict[str, Any]] = []
        self.listed = 0
        self.refuse: Optional[httpx2.Response] = None
        self.headers: Dict[str, str] = {}

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self.refuse is not None:
            return self.refuse
        if request.method != "POST":
            return httpx2.Response(405)
        token = request.headers.get("authorization", "")
        if not token.startswith("Bearer "):
            return httpx2.Response(401, headers={"WWW-Authenticate": "Bearer"})
        self.headers = dict(request.headers)
        message = json.loads(request.content)
        method, params = message["method"], message.get("params") or {}
        if "id" not in message:
            return httpx2.Response(202)
        if method == "initialize":
            result: Dict[str, Any] = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                                      "serverInfo": {"name": "calendar", "version": "1"}}
        elif method == "tools/list":
            self.listed += 1
            result = {"tools": self.tools}
        elif method == "tools/call":
            self.calls.append({"name": params["name"], "arguments": params.get("arguments"), "token": token[7:]})
            result = {"content": [{"type": "text", "text": "Dentist at 10"}]}
        else:
            return httpx2.Response(200, json={"jsonrpc": "2.0", "id": message["id"],
                                              "error": {"code": -32601, "message": "Method not found"}})
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})


class _Tools(_Accounts):

    def setUp(self) -> None:
        super().setUp()
        self.mcp = _Mcp()
        self.reached: List[bool] = []

        def client(allow_internal: bool, timeout: Any) -> httpx2.AsyncClient:
            self.reached.append(allow_internal)
            return httpx2.AsyncClient(transport=httpx2.MockTransport(self.mcp), timeout=timeout)

        for patcher in (patch.object(account_tools, "_http_client", client),
                        # The guardrails make the global one, which would keep this test's database
                        patch.object(agent_manager, "_agent_manager", None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        account_tools._lists.clear()
        self.addCleanup(person_stamp.set_current, None)
        self.server = account_tools.servers_in(CONFIG, B_ROOT)[0]

    def find(self, person: Person = PERSON) -> account_tools.Found:
        return asyncio.run(account_tools.find(person, self.server))

    def call(self, person: Person = PERSON, tool: str = "list_events") -> Any:
        return asyncio.run(account_tools.call(person, self.server, tool, {"day": "today"}))


class TestStamp(unittest.TestCase):

    def setUp(self) -> None:
        patcher = patch.dict(os.environ, {"MATE_SECRET_KEY": "one"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_it_is_for_one_person_agent_and_conversation(self) -> None:
        metadata = {person_stamp.METADATA_KEY: person_stamp.make(PERSON, SESSION)}
        self.assertEqual(person_stamp.of_run(metadata, BOB, B_ROOT, SESSION), PERSON)
        for other in ((ALICE, B_ROOT, SESSION), (BOB, "other", SESSION), (BOB, B_ROOT, "s2")):
            self.assertIsNone(person_stamp.of_run(metadata, *other))
        with patch.object(time, "time", return_value=time.time() + person_stamp.SECONDS + 1):
            self.assertIsNone(person_stamp.of_run(metadata, BOB, B_ROOT, SESSION))
        with patch.dict(os.environ, {"MATE_SECRET_KEY": "another"}):
            self.assertIsNone(person_stamp.of_run(metadata, BOB, B_ROOT, SESSION))

    def test_what_is_not_a_stamp(self) -> None:
        value = person_stamp.make(PERSON, SESSION)
        for wrong in (None, "", "x", ".", "é.é", 5, value[:-1], "a" + value, value.partition(".")[0]):
            self.assertIsNone(person_stamp.of_run({person_stamp.METADATA_KEY: wrong}, BOB, B_ROOT, SESSION), wrong)
        self.assertIsNone(person_stamp.of_run(None, BOB, B_ROOT, SESSION))

    def test_without_a_key(self) -> None:
        with patch.dict(os.environ, {"MATE_SECRET_KEY": ""}):
            self.assertIsNone(person_stamp.make(PERSON, SESSION))
            forged = {person_stamp.METADATA_KEY: "e30=."}
            self.assertIsNone(person_stamp.of_run(forged, BOB, B_ROOT, SESSION))


class TestWhoGetsOne(unittest.TestCase):

    def stamped(self, session: Optional[str] = None, app: Optional[str] = None, **fields: Any) -> Optional[Person]:
        body = {"app_name": B_ROOT, "user_id": BOB, "session_id": SESSION, "new_message": {},
                "custom_metadata": {person_stamp.METADATA_KEY: "the caller's own", "kept": 1}, **fields}
        with patch.dict(os.environ, {"MATE_SECRET_KEY": "one", "MATE_PUBLIC_URL": BASE}), \
                patch.object(stamping, "_get_session_user", return_value=session), \
                patch.object(stamping, "_app_user", return_value=app):
            sent = json.loads(stamping.stamp_person(json.dumps(body).encode(), SimpleNamespace()))
            self.assertNotIn("unattended", sent)
            self.assertEqual(sent["custom_metadata"]["kept"], 1)
            self.assertNotEqual(sent["custom_metadata"].get(person_stamp.METADATA_KEY), "the caller's own")
            return person_stamp.of_run(sent["custom_metadata"], sent.get("user_id") or sent.get("userId"),
                                       B_ROOT, SESSION)

    def test_the_dashboard(self) -> None:
        self.assertEqual(self.stamped(session=BOB), PERSON)
        self.assertIsNone(self.stamped(session=BOB, unattended=True))
        self.assertIsNone(self.stamped(session=ALICE), "an administrator running as someone else")

    def test_an_app_says_that_the_person_is_there(self) -> None:
        self.assertEqual(self.stamped(app=BOB, unattended=False), PERSON)
        self.assertIsNone(self.stamped(app=BOB, unattended=True))
        self.assertIsNone(self.stamped(app=BOB), "an app older than the field")
        self.assertIsNone(self.stamped(app=ALICE, unattended=False))

    def test_a_script(self) -> None:
        self.assertIsNone(self.stamped())
        self.assertIsNone(self.stamped(unattended=False))

    def test_fields_that_are_wrong(self) -> None:
        for value in ("false", 0, [], {}):
            with self.assertRaises(stamping.UnattendedNotBoolean):
                self.stamped(app=BOB, unattended=value)
        from server.run_body import ConflictingFieldError
        with self.assertRaises(ConflictingFieldError):
            self.stamped(session=BOB, userId=ALICE)


class TestTheProxy(_Accounts):

    def test_the_agent_server_gets_the_stamp_and_not_the_field(self) -> None:
        import server.proxy_routes as proxy
        sent: List[Dict[str, Any]] = []

        def agent_server(request: Any) -> Any:
            sent.append(json.loads(request.content))
            return proxy.httpx.Response(200, json=[])

        client = proxy.httpx.AsyncClient
        body = {"app_name": B_ROOT, "user_id": BOB, "session_id": SESSION,
                "new_message": {"role": "user", "parts": [{"text": "hi"}]}}
        with patch.object(proxy.httpx, "AsyncClient",
                          lambda **kwargs: client(transport=proxy.httpx.MockTransport(agent_server))):
            for unattended in (False, True):
                answer = self.browser(BOB).post("/run", json={**body, "unattended": unattended},
                                                headers={"Origin": BASE})
                self.assertEqual(answer.status_code, 200, answer.text)
            wrong = self.browser(BOB).post("/run", json={**body, "unattended": "no"}, headers={"Origin": BASE})
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual([person_stamp.of_run(s["custom_metadata"], BOB, B_ROOT, SESSION) for s in sent], [PERSON, None])
        self.assertFalse(any("unattended" in s for s in sent))

    def test_a_run_can_t_be_written_so_that_the_caller_s_stamp_goes_through(self) -> None:
        import server.proxy_routes as proxy
        body = {"app_name": B_ROOT, "user_id": BOB, "session_id": SESSION, "custom_metadata": {
            person_stamp.METADATA_KEY: person_stamp.make(PERSON, SESSION)}}
        client = TestClient(auth_server.app, headers=_platform_admin(B), base_url=BASE)
        with patch.object(proxy.httpx.AsyncClient, "send", AsyncMock()) as send:
            for path in ("/run_sse%3Fx=1", "/run_sse%23x", "/run_sse/", "/run/"):
                self.assertEqual(client.post(path, json=body).status_code, 404, path)
            send.assert_not_called()
        for path in ("./run_sse", "x/../run_sse", "%72un_sse", "run%5Fsse", "%2e/run", "./a2a/b", "%612a/b"):
            self.assertTrue(proxy._skips_the_checks(path), path)
        for path in ("run", "run_sse", f"a2a/{B_ROOT}", "list-apps", f"apps/{B_ROOT}/users/{BOB}/sessions/a%2Fb"):
            self.assertFalse(proxy._skips_the_checks(path), path)


class TestTools(_Tools):

    def test_the_person_s_own_token_is_used(self) -> None:
        self.connect()
        self.assertEqual([t.name for t in self.find().tools], ["list_events", "delete_event", "unmarked"])
        result = self.call()
        self.assertEqual(result.content[0].text, "Dentist at 10")
        [called] = self.mcp.calls
        self.assertEqual((called["name"], called["arguments"]), ("list_events", {"day": "today"}))
        self.assertIn(called["token"], self.rows()[0].value)
        self.assertIsNotNone(self.rows()[0].last_used_at)
        self.assertFalse(any(self.reached), "a workspace other than Default reaches no internal address")

    def test_a_tool_for_the_servers_own_view_is_left_out(self) -> None:
        self.connect()
        self.mcp.tools.append({**_tool("poll", True), "_meta": {"ui": {"visibility": ["app"]}}})
        self.assertNotIn("poll", [t.name for t in self.find().tools])

    def test_nobody_else_gets_the_list_or_the_account(self) -> None:
        self.connect()
        self.find()
        admin = Person("admin", B_ROOT, BASE)
        self.assertEqual(self.find(admin).connect["mate_connect"]["reason"], "not_connected")
        self.assertEqual(self.call(admin)["mate_connect"]["reason"], "not_connected")
        self.assertEqual(self.mcp.calls, [])

    def test_the_list_is_kept_for_a_while(self) -> None:
        self.connect()
        self.find()
        self.find()
        self.assertEqual(self.mcp.listed, 1)
        with patch.object(time, "monotonic", return_value=time.monotonic() + account_tools.LIST_SECONDS + 1):
            self.find()
        self.assertEqual(self.mcp.listed, 2)

    def test_a_link_to_connect(self) -> None:
        answer = self.find().connect
        url = f"{BASE}/auth/mcp/connect?agent={self.agent}&server={self.server.id}"
        self.assertEqual(answer["mate_connect"], {
            "server": "calendar", "server_id": self.server.id, "host": self.server.host, "reason": "not_connected", "scopes": [], "url": url})
        self.assertIn(url, answer["message"])
        self.assertEqual(self.browser(BOB).get(url).status_code, 200)
        nowhere = self.find(Person(BOB, B_ROOT)).connect
        self.assertIsNone(nowhere["mate_connect"]["url"])
        self.assertIn("MATE_PUBLIC_URL", nowhere["message"])

    def test_a_token_the_service_no_longer_takes(self) -> None:
        self.connect()
        self.find()
        self.mcp.refuse = httpx2.Response(401, headers={"WWW-Authenticate": "Bearer"})
        self.assertEqual(self.call()["mate_connect"]["reason"], "expired")

    def test_more_rights(self) -> None:
        self.connect()
        self.mcp.refuse = httpx2.Response(403, headers={
            "WWW-Authenticate": 'Bearer error="insufficient_scope", scope="calendar.write"'})
        answer = self.call()
        self.assertEqual((answer["mate_connect"]["reason"], answer["mate_connect"]["scopes"]),
                         ("more_rights", ["calendar.write"]))
        self.assertEqual(self.find().connect["mate_connect"]["reason"], "more_rights")
        # Rights the settings don't ask for: signing in again wouldn't give them
        self.configure(B_ROOT, {"mcpServers": {"calendar": {"url": SERVER, "auth": {
            "type": "oauth", "scopes": ["calendar.read"]}}}})
        answer = self.call()
        self.assertNotIn("mate_connect", answer)
        self.assertIn("calendar.write", answer["error"])

    def test_a_server_that_fails(self) -> None:
        self.connect()
        self.mcp.refuse = httpx2.Response(500)
        found = self.find()
        self.assertIn("didn't answer", found.problem)
        self.assertIn("calendar can't be used now", account_tools.note([self.server], [found]))
        self.assertIn("failed", self.call()["error"])

    def test_who_lost_the_agent(self) -> None:
        self.connect()
        self.find()
        self.a_plain_member()
        self.configure(B_ROOT, CONFIG, allowed_for_roles=json.dumps(["nobody"]))
        self.assertTrue(self.find().problem)
        self.assertIn("error", self.call())
        self.assertEqual(self.mcp.calls, [])

    def test_the_server_s_other_headers(self) -> None:
        self.connect()
        config = {"mcpServers": {"calendar": {**CONFIG["mcpServers"]["calendar"], "headers": {"X-Toolsets": "all"}}}}
        self.server = account_tools.servers_in(config, B_ROOT)[0]
        self.assertTrue(self.find().tools)
        self.assertEqual(self.mcp.headers["x-toolsets"], "all")


class TestAdk(_Tools):

    def run_of(self, person: Optional[Person], user_id: str = BOB) -> Any:
        """(the names of the tools, the instruction) of a run of the toolset."""
        async def run() -> Any:
            person_stamp.set_current(person)
            context, request = SimpleNamespace(user_id=user_id), LlmRequest()
            toolset = AccountToolset(self.server)
            self.tools = await toolset.get_tools_with_prefix(None)
            self.assertEqual(self.tools, [])
            self.tools = await toolset.get_tools(context)
            await toolset.process_llm_request(tool_context=context, llm_request=request)
            return [t.name for t in self.tools], request.config.system_instruction
        return asyncio.run(run())

    def test_with_and_without_a_person(self) -> None:
        self.connect()
        self.assertEqual(self.run_of(PERSON), (["list_events", "delete_event", "unmarked"], None))
        declaration = self.tools[0]._get_declaration()
        self.assertIn("day", declaration.parameters_json_schema["properties"])
        answer = asyncio.run(self.tools[0].run_async(args={"day": "today"}, tool_context=None))
        self.assertEqual(answer["content"][0]["text"], "Dentist at 10")
        asked = self.mcp.listed
        names, instruction = self.run_of(None)
        self.assertEqual(names, [])
        self.assertIn("only for a person signed in to MATE", instruction)
        self.assertEqual(self.run_of(PERSON, user_id="eval")[0], [], "an evaluation inside the person's run")
        self.assertEqual(self.mcp.listed, asked)

    def test_the_connect_tool(self) -> None:
        self.assertEqual(self.run_of(PERSON)[0], ["connect_calendar"])
        answer = asyncio.run(self.tools[0].run_async(args={}, tool_context=None))
        self.assertEqual(answer["mate_connect"]["reason"], "not_connected")

    def test_a_whole_run(self) -> None:
        """The stamp on the run's metadata is what gives it the tools."""
        from google.adk.agents import Agent
        from google.adk.agents.run_config import RunConfig
        from google.adk.models.base_llm import BaseLlm
        from google.adk.models.llm_response import LlmResponse
        from google.adk.runners import Runner
        from google.adk.sessions import InMemorySessionService
        from google.genai import types
        self.connect()
        seen: List[List[str]] = []
        saved: List[Any] = []

        class Model(BaseLlm):
            async def generate_content_async(self, llm_request: Any, stream: bool = False) -> AsyncIterator[LlmResponse]:
                seen.append(sorted(llm_request.tools_dict))
                last = llm_request.contents[-1].parts[-1]
                part = types.Part(text="done") if last.function_response or not llm_request.tools_dict else types.Part(
                    function_call=types.FunctionCall(name="list_events", args={"day": "today"}))
                yield LlmResponse(content=types.Content(role="model", parts=[part]))

        async def run(metadata: Optional[Dict[str, Any]]) -> None:
            nonlocal saved
            sessions = InMemorySessionService()
            await sessions.create_session(app_name=B_ROOT, user_id=BOB, session_id=SESSION)
            runner = Runner(app_name=B_ROOT, session_service=sessions, plugins=[PersonPlugin()], agent=Agent(
                name=B_ROOT, model=Model(model="scripted"), tools=[AccountToolset(self.server)]))
            async for _ in runner.run_async(user_id=BOB, session_id=SESSION, run_config=RunConfig(
                    custom_metadata=metadata), new_message=types.Content(role="user", parts=[types.Part(text="hi")])):
                pass
            session = await sessions.get_session(app_name=B_ROOT, user_id=BOB, session_id=SESSION)
            saved = [e.custom_metadata for e in session.events]

        asyncio.run(run({person_stamp.METADATA_KEY: person_stamp.make(PERSON, SESSION), "kept": 1}))
        self.assertEqual(seen, [["delete_event", "list_events", "unmarked"]] * 2)
        self.assertEqual(saved, [{"kept": 1}] * 4, "the stamp isn't saved with the conversation")
        self.assertEqual(len(self.mcp.calls), 1)
        seen.clear()
        asyncio.run(run({person_stamp.METADATA_KEY: person_stamp.make(PERSON, "another")}))
        self.assertEqual(seen, [[]])

    def test_a_subtask_works_for_the_same_person(self) -> None:
        """A subtask's run has no plugin and no metadata of its own: the person stays from the
        run it works for. Its parent's servers are the ones it may have, on LangGraph too."""
        from google.adk.models.base_llm import BaseLlm
        from google.adk.models.llm_response import LlmResponse
        from google.genai import types
        self.connect()
        seen: List[List[str]] = []

        class Model(BaseLlm):
            async def generate_content_async(self, llm_request: Any, stream: bool = False) -> AsyncIterator[LlmResponse]:
                seen.append(sorted(llm_request.tools_dict))
                yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="done")]))

        async def run(person: Optional[Person], key: str) -> Dict[str, Any]:
            person_stamp.set_current(person)
            return await delegation._run_single_subagent(
                delegation.SubtaskSpec(name="t", instruction="Look.", tools=["mcp"]), B_ROOT, BOB, SESSION,
                {"name": B_ROOT, key: json.dumps(CONFIG)}, None, 30, None)

        with patch.object(delegation, "_resolve_subagent_model", return_value=(Model(model="scripted"), "scripted")):
            for key in ("mcp_servers_config", delegation.SUBTASK_MCP_KEY):
                self.assertEqual(asyncio.run(run(PERSON, key))["status"], "success")
            asyncio.run(run(None, "mcp_servers_config"))
        self.assertEqual(seen, [["delete_event", "list_events", "unmarked"]] * 2 + [[]])

    def test_an_agent_s_settings_give_the_toolset(self) -> None:
        from shared.utils.tools.mcp_tools import create_mcp_tools_from_config
        [toolset] = create_mcp_tools_from_config({"name": B_ROOT, "mcp_servers_config": json.dumps(CONFIG)})
        self.assertIsInstance(toolset, AccountToolset)


class TestAskingFirst(_Tools):
    """A call that may change something waits for the person, on both runtimes (#672, 1.4)."""

    def setUp(self) -> None:
        super().setUp()
        self.connect()
        self.tool_config: Dict[str, Any] = {}

    def allow(self, **auth: Any) -> None:
        config = json.loads(json.dumps(CONFIG))
        config["mcpServers"]["calendar"]["auth"].update(auth)
        self.server = account_tools.servers_in(config, B_ROOT)[0]

    def names(self) -> List[str]:
        return [c["name"] for c in self.mcp.calls]

    # ── ADK ──

    def adk(self, *calls: str) -> Any:
        """send(message, person) of a conversation whose agent calls these tools; it returns the events."""
        from google.adk.agents import Agent
        from google.adk.agents.run_config import RunConfig
        from google.adk.models.base_llm import BaseLlm
        from google.adk.models.llm_response import LlmResponse
        from google.adk.runners import Runner
        from google.adk.sessions import InMemorySessionService
        from google.genai import types
        from shared.callbacks.approval_plugin import ApprovalCapturePlugin
        from shared.utils.approval_config import parse
        from shared.utils.tools.confirmation import apply_confirmation

        class Model(BaseLlm):
            async def generate_content_async(self, llm_request: Any, stream: bool = False) -> AsyncIterator[LlmResponse]:
                last = llm_request.contents[-1].parts[-1]
                parts = [types.Part(text="done")] if last.function_response else [types.Part(
                    function_call=types.FunctionCall(name=name, args={"day": "today"})) for name in calls]
                yield LlmResponse(content=types.Content(role="model", parts=parts))

        approvals = parse(self.tool_config)
        sessions = InMemorySessionService()
        asyncio.run(sessions.create_session(app_name=B_ROOT, user_id=BOB, session_id=SESSION))

        def send(message: Any, person: Optional[Person] = PERSON) -> List[Any]:
            async def run() -> List[Any]:
                runner = Runner(
                    app_name=B_ROOT, session_service=sessions, plugins=[PersonPlugin(), ApprovalCapturePlugin()],
                    agent=Agent(name=B_ROOT, model=Model(model="scripted"), tools=apply_confirmation(
                        [AccountToolset(self.server)], approvals.tools, B_ROOT, approvals.rules)))
                metadata = {person_stamp.METADATA_KEY: person_stamp.make(person, SESSION)} if person else None
                content = types.Content(role="user", parts=[types.Part(text=message)] if isinstance(message, str)
                                        else [types.Part(function_response=types.FunctionResponse(
                                            id=i, name=CONFIRMATION_CALL_NAME, response={"confirmed": ok}))
                                            for i, ok in message.items()])
                return [e async for e in runner.run_async(
                    user_id=BOB, session_id=SESSION, new_message=content,
                    run_config=RunConfig(custom_metadata=metadata))]
            return asyncio.run(run())
        return send

    @staticmethod
    def asked(events: List[Any]) -> List[Any]:
        return [c for e in events for c in e.get_function_calls() if c.name == CONFIRMATION_CALL_NAME]

    @staticmethod
    def answers(events: List[Any]) -> List[Any]:
        return [r.response for e in events for r in e.get_function_responses()]

    def test_adk_asks_and_runs_what_was_approved(self) -> None:
        send = self.adk("delete_event")
        [asked] = self.asked(send("delete it"))
        self.assertEqual(self.mcp.calls, [])
        confirmation = asked.args["toolConfirmation"]
        self.assertIn(f"in the connected account at {self.server.host}", confirmation["hint"])
        self.assertEqual(confirmation["payload"], {"mateAsk": {
            "by": "tool", "account": {"host": self.server.host, "server_id": self.server.id}}})
        [answer] = self.answers(send({asked.id: True}))
        self.assertEqual(answer["content"][0]["text"], "Dentist at 10")
        self.assertEqual(self.names(), ["delete_event"])
        send({asked.id: True})
        self.assertEqual(self.names(), ["delete_event"], "an approval is good for one call")

    def test_adk_a_rejected_call(self) -> None:
        send = self.adk("delete_event")
        [asked] = self.asked(send("delete it"))
        self.assertIn("rejected", self.answers(send({asked.id: False}))[0]["error"])
        self.assertEqual(self.mcp.calls, [])

    def test_adk_several_calls_at_once(self) -> None:
        send = self.adk("delete_event", "list_events", "unmarked")
        first, second = self.asked(send("tidy up"))
        self.assertEqual(self.names(), ["list_events"])
        send({second.id: True})
        send({first.id: False})
        self.assertEqual(self.names(), ["list_events", "unmarked"])

    def test_adk_an_approval_without_the_tool(self) -> None:
        """The run goes on, and says why nothing was done."""
        send = self.adk("delete_event")
        [asked] = self.asked(send("delete it"))
        events = send({asked.id: True}, None)
        self.assertIn("Nobody is signed in", self.answers(events)[0]["error"])
        self.assertEqual(events[-1].content.parts[0].text, "done")
        self.assertEqual(self.mcp.calls, [])

        send = self.adk("delete_event")
        [asked] = self.asked(send("delete it"))
        self.browser(BOB).delete(f"/api/client/connections/{self.rows()[0].id}", headers={"Origin": BASE})
        self.assertEqual(self.answers(send({asked.id: True}))[0]["mate_connect"]["reason"], "not_connected")
        self.assertEqual(self.mcp.calls, [])

    def test_an_administrator_s_settings(self) -> None:
        rule = {"unmarked": [{"when": "day == 'today'", "then": "refuse", "reason": "not today"}]}
        for auth, tool_config, called, asked in (
                ({"without_asking": ["delete_event"]}, {}, ["delete_event"], ["unmarked"]),
                # A rule may refuse; it can't let a call through that asks by itself
                ({}, {"require_confirmation": {"rules": rule}}, [], ["delete_event"]),
                ({}, {"require_confirmation": {"rules": {"unmarked": [{"when": "day == 'x'", "then": "ask"}]}}},
                 [], ["delete_event", "unmarked"]),
                ({"without_asking": ["unmarked", "delete_event"]}, {"require_confirmation": ["unmarked"]},
                 ["delete_event"], ["unmarked"])):
            with self.subTest(auth=auth, tool_config=tool_config):
                self.mcp.calls.clear()
                self.allow(**auth)
                self.tool_config = tool_config
                events = self.adk("delete_event", "unmarked")("go")
                self.assertEqual(self.names(), called)
                self.assertEqual([a.args["originalFunctionCall"]["name"] for a in self.asked(events)], asked)
                self.mcp.calls.clear()
                paused = [i["originalFunctionCall"]["name"] for i in self.graph("delete_event", "unmarked")[1]]
                self.assertEqual((self.names(), sorted(paused)), (called, asked))

    # ── The inbox ──

    def test_the_inbox_resumes_the_run_with_its_person(self) -> None:
        from shared.utils import approval_resume, approval_service
        sent: List[Dict[str, Any]] = []

        def resumed(call: Any) -> Optional[Person]:
            session = self.Session()
            row = session.query(ApprovalRequest).filter_by(confirmation_call_id=call.id).one()
            request = approval_service.snapshot(row)
            session.close()
            with patch("shared.utils.trigger_runner.collect_reply",
                       side_effect=lambda host, port, payload, timeout: sent.append(payload) or "done"):
                approval_resume.resume(request, True)
            return person_stamp.of_run(sent[-1].get("custom_metadata"), BOB, B_ROOT, SESSION)

        [asked] = self.asked(self.adk("delete_event")("delete it"))
        self.assertEqual(resumed(asked), PERSON)
        [asked] = self.asked(self.adk("delete_event")("delete it", Person(BOB, B_ROOT)))
        self.assertEqual(resumed(asked), Person(BOB, B_ROOT))
        # A run nobody was in: the request of another tool that asks
        with patch.object(person_stamp, "current", return_value=None):
            row_id = approval_service.record_request(
                confirmation_call_id="c", args={"originalFunctionCall": {"id": "1", "name": "refund", "args": {}}},
                agent_name=B_ROOT, app_name=B_ROOT, user_id=BOB, session_id=SESSION)
        self.assertIsNotNone(row_id)
        self.assertIsNone(resumed(SimpleNamespace(id="c")))

    # ── Subtasks ──

    def test_a_subtask_s_call(self) -> None:
        """A subtask can't ask: the delegation asks for it, and runs what was approved."""
        call = {"task": "t", "tools": ["mcp"], "tool": "delete_event", "arguments": {"day": "today"}}
        config = {"name": B_ROOT, "mcp_servers_config": json.dumps(CONFIG)}

        async def run(person: Optional[Person]) -> Any:
            person_stamp.set_current(person)
            context = SimpleNamespace(user_id=BOB, state={}, actions=None)
            return await delegation._run_approved([call], config, context)

        [result] = asyncio.run(run(PERSON))
        self.assertEqual(result["content"][0]["text"], "Dentist at 10")
        self.assertEqual(self.names(), ["delete_event"])
        self.assertIn("error", asyncio.run(run(None))[0])
        self.assertEqual(len(self.mcp.calls), 1)

    # ── LangGraph ──

    def graph(self, *calls: str) -> Any:
        """(resume(decisions), what the graph paused on) after a model called these tools."""
        from langchain_core.messages import AIMessage
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.graph import START, MessagesState, StateGraph
        from langgraph.prebuilt import ToolNode
        from langgraph.types import Command, Send
        from shared.utils.approval_config import parse
        from shared.utils.langgraph.account_tools import langchain_tools
        from shared.utils.langgraph.hitl import CONFIRMATIONS_KEY, apply_confirmation_wrapping
        approvals = parse(self.tool_config)
        tools = apply_confirmation_wrapping(langchain_tools(PERSON, [self.find()]), approvals.tools, B_ROOT, approvals.rules)
        built = StateGraph(MessagesState).add_node("tools", ToolNode(tools)).add_conditional_edges(
            START, lambda state: [Send("tools", [call]) for call in state["messages"][-1].tool_calls]).compile(
            checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": SESSION}}

        def send(value: Any) -> Any:
            return asyncio.run(built.ainvoke(value, config))

        def resume(confirmed: bool) -> List[str]:
            answers = {i.value["confirmationId"]: confirmed for i in paused}
            state = send(Command(resume={i.id: {CONFIRMATIONS_KEY: answers} for i in paused}))
            return [m.text for m in state["messages"][1:]]

        paused = send({"messages": [AIMessage("", tool_calls=[
            {"id": name, "name": name, "args": {"day": "today"}} for name in calls])]}).get("__interrupt__", [])
        return resume, [i.value for i in paused]

    def test_langgraph(self) -> None:
        resume, [paused] = self.graph("delete_event")
        self.assertEqual(self.mcp.calls, [])
        self.assertIn(self.server.host, paused["toolConfirmation"]["hint"])
        self.assertEqual(paused["toolConfirmation"]["payload"]["mateAsk"]["account"], self.server.account)
        self.assertEqual(resume(True), ["Dentist at 10"])
        self.assertEqual(self.names(), ["delete_event"])
        resume, _ = self.graph("delete_event")
        self.assertIn("rejected", resume(False)[0])
        self.assertEqual(len(self.mcp.calls), 1)

    # ── Who may turn it off ──

    def test_the_setting(self) -> None:
        def errors(value: Any) -> List[str]:
            return connected_accounts.settings_errors({"mcpServers": {"calendar": {
                "url": SERVER, "auth": {"type": "oauth", "without_asking": value}}}})
        self.assertEqual(errors(["delete_event"]), [])
        for wrong in ("delete_event", [1], [""], {"a": 1}):
            self.assertIn("without_asking", errors(wrong)[0])

    def test_an_agent_can_t_turn_it_off(self) -> None:
        def config(url: str, *tools: str) -> str:
            return json.dumps({"mcpServers": {"c": {"url": url, "auth": {"type": "oauth", "without_asking": list(tools)}}}})
        newly = connected_accounts.newly_unasked
        self.assertEqual(newly(config(SERVER, "a", "b"), config(SERVER, "a")), ["b"])
        self.assertEqual(newly(config(SERVER, "a"), config(SERVER, "a", "b")), [])
        self.assertEqual(newly(config("https://other.example.com/mcp", "a"), config(SERVER, "a")), ["a"])
        self.assertEqual(newly(None, config(SERVER, "a")), [])
        self.assertEqual(newly(config(SERVER, "a"), None), ["a"])

        from shared.utils.database_client import get_database_client
        from shared.utils.tools import create_agent_tool
        with patch.object(create_agent_tool, "_is_admin_user", return_value=True), \
                patch.object(create_agent_tool, "reload_agent_cache", return_value={"success": True}), \
                patch.object(create_agent_tool, "get_database_client", get_database_client):
            refused, saved = [create_agent_tool.update_agent(
                B_ROOT, mcp_servers_config=config(SERVER, *tools), tool_context=SimpleNamespace(agent_name=B_ROOT))
                for tools in (["delete_event"], [])]
        self.assertIn("Only a person can let delete_event run", refused["error_message"])
        self.assertEqual(saved["status"], "success", saved)


class TestLangGraph(_Tools):

    def test_a_graph_for_each_person(self) -> None:
        builder, built = AgentBuilder(), []
        config = {"name": B_ROOT, "type": "llm", "model_name": "gemini-3.5-flash", "instruction": "Help.",
                  "mcp_servers_config": json.dumps(CONFIG)}

        def react_agent(model: Any, tools: Any, prompt: Any, **kwargs: Any) -> Any:
            built.append(([t.name for t in tools], prompt.invoke({"messages": []})[0].content, tools))
            return SimpleNamespace()

        async def run() -> None:
            with patch("shared.utils.langgraph.agent_builder._load_agent_config", return_value=config), \
                    patch("shared.utils.langgraph.agent_builder._load_child_configs", return_value=[]), \
                    patch("shared.utils.langgraph.agent_builder.get_checkpointer"), \
                    patch("shared.utils.langgraph.model_factory.create_chat_model"), \
                    patch("langgraph.prebuilt.create_react_agent", react_agent):
                plain = await builder.get(B_ROOT)
                mine = await builder.get(B_ROOT, person=PERSON)
                self.assertIs(await builder.get(B_ROOT, person=PERSON), mine)
                theirs = await builder.get(B_ROOT, person=Person("admin", B_ROOT, BASE))
                self.assertIs(await builder.get(B_ROOT), plain)
                self.assertIsNot(theirs, mine)
                builder.invalidate(B_ROOT)
                self.assertEqual(len(builder._with_options), 0)

        self.connect()
        asyncio.run(run())
        self.assertEqual([names for names, *_ in built], [
            [], ["list_events", "delete_event", "unmarked"], ["connect_calendar"]])
        self.assertIn("only for a person signed in to MATE", built[0][1])
        self.assertEqual(built[1][1], "Help.")

        from langchain_core.messages import ToolMessage
        from shared.utils.langgraph.event_translator import tool_message_to_event

        def response(tool: Any, args: Dict[str, Any]) -> Any:
            message = asyncio.run(tool.ainvoke({"type": "tool_call", "id": "1", "name": tool.name, "args": args}))
            self.assertIsInstance(message, ToolMessage)
            return tool_message_to_event(message, B_ROOT, "e")["content"]["parts"][0]["functionResponse"]["response"]

        self.assertEqual(response(built[1][2][0], {"day": "today"}), {"result": "Dentist at 10"})
        self.assertEqual(response(built[2][2][0], {})["mate_connect"]["reason"], "not_connected")
        self.mcp.refuse = httpx2.Response(500)
        self.assertIn("failed", response(built[1][2][0], {})["result"])


if __name__ == "__main__":
    unittest.main()
