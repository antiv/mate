#!/usr/bin/env python3
"""
An A2A run that waits for an approval (#498, Approvals 5.1): its caller gets the task
in input-required, and the inbox's decision resumes that task, so tasks/get finds it
finished with the reply. A real ADK runner, the approval plugin, the /a2a/ routes and
the approval rows in a database; the agent server is reached through a TestClient.
"""

import json
import os
import sys
import unittest
from typing import Any, AsyncIterator, Dict, List
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.adk.a2a.executor.a2a_agent_executor import A2aAgentExecutor
from google.adk.agents import Agent
from google.adk.apps import App
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.adk.tools.function_tool import FunctionTool
from google.genai import types

from shared.callbacks.approval_plugin import ApprovalCapturePlugin
from shared.test.test_approval_requests import _Database
from shared.utils import approval_resume, approval_service
from shared.utils.a2a_routes import A2A_USER_HEADER, register_a2a_routes

REFUNDED: List[str] = []


def issue_refund(order: str) -> str:
    """Refund an order."""
    REFUNDED.append(order)
    return f"refunded {order}"


class _Model(BaseLlm):
    """Asks to refund order 7, then says what the tool answered."""
    model: str = "scripted"

    async def generate_content_async(self, llm_request: Any, stream: bool = False) -> AsyncIterator[LlmResponse]:
        last = llm_request.contents[-1].parts[-1]
        if last.function_response:
            part = types.Part(text=f"Outcome: {json.dumps(last.function_response.response)}")
        else:
            part = types.Part(function_call=types.FunctionCall(id="c1", name="issue_refund", args={"order": "7"}))
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


class TestA2ARunWaitsForTheInbox(_Database):

    def setUp(self):
        super().setUp()
        REFUNDED.clear()
        agent = Agent(name="refunds", model=_Model(),
                      tools=[FunctionTool(issue_refund, require_confirmation=True)])
        runner = InMemoryRunner(app=App(name="refunds", root_agent=agent, plugins=[ApprovalCapturePlugin()]))
        app = FastAPI()
        register_a2a_routes(app, ["refunds"], lambda name: A2aAgentExecutor(runner=runner))
        self.client = TestClient(app)
        # The auth server reaches the agent server over HTTP: here, the same app
        for target, value in (("shared.utils.approval_resume.httpx.Client", lambda **kwargs: TestClient(app)),
                              ("shared.utils.utils.get_adk_config",
                               lambda: {"adk_host": "127.0.0.1", "adk_port": 8001})):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _rpc(self, method: str, params: Dict[str, Any], caller: Any = "bob@corp.com") -> Dict[str, Any]:
        # caller None: an admin's request, which the proxy sends without the header
        headers = {A2A_USER_HEADER: caller} if caller else {}
        reply = self.client.post("/a2a/refunds", headers=headers, json={
            "jsonrpc": "2.0", "id": "1", "method": method, "params": params})
        self.assertEqual(reply.status_code, 200, reply.text)
        body = reply.json()
        self.assertNotIn("error", body, body)
        return body["result"]

    def _ask(self, caller: Any = "bob@corp.com") -> Dict[str, Any]:
        return self._rpc("message/send", {"message": {
            "role": "user", "messageId": "m1", "kind": "message",
            "parts": [{"kind": "text", "text": "refund order 7"}]}}, caller)

    def _decide(self, decision: str) -> Dict[str, Any]:
        (row,) = self.rows()
        status, outcome = approval_service.claim_decision(row.id, decision=decision, decided_by="admin", note=None)
        self.assertEqual(status, 200, outcome)
        return approval_resume.resume(outcome, confirmed=outcome["confirmed"])

    def test_the_caller_gets_the_task_in_input_required(self):
        task = self._ask()
        self.assertEqual(task["status"]["state"], "input-required")
        (row,) = self.rows()
        self.assertEqual((row.source, row.status, row.a2a_task_id), ("a2a", "pending", task["id"]))
        self.assertEqual((row.user_id, row.session_id), ("bob@corp.com", task["contextId"]))
        self.assertEqual(REFUNDED, [])

    def test_the_inbox_approving_finishes_the_task(self):
        task = self._ask()
        result = self._decide("approve")
        self.assertEqual(result["status"], approval_service.RESUME_OK)
        self.assertIn("refunded 7", result["reply"])
        self.assertEqual(REFUNDED, ["7"])
        found = self._rpc("tasks/get", {"id": task["id"]})
        self.assertEqual(found["status"]["state"], "completed")
        self.assertIn("refunded 7", json.dumps(found["artifacts"]))
        (row,) = self.rows()
        self.assertEqual((row.resume_status, row.answered_at is not None), ("ok", True))

    def test_the_inbox_rejecting_finishes_the_task_without_the_tool(self):
        task = self._ask()
        self._decide("reject")
        self.assertEqual(REFUNDED, [])
        found = self._rpc("tasks/get", {"id": task["id"]})
        self.assertEqual(found["status"]["state"], "completed")
        self.assertNotIn("refunded", json.dumps(found["artifacts"]))

    def test_the_callers_own_answer_decides_nothing(self):
        task = self._ask()
        call_id = task["status"]["message"]["parts"][0]["data"]["id"]
        self._rpc("message/send", {"message": {
            "role": "user", "messageId": "m2", "kind": "message",
            "taskId": task["id"], "contextId": task["contextId"],
            "parts": [{"kind": "data", "metadata": {"adk_type": "function_response"},
                       "data": {"id": call_id, "name": approval_service.CONFIRMATION_CALL_NAME,
                                "response": {"confirmed": True}}}]}})
        self.assertEqual(REFUNDED, [])
        first = [r for r in self.rows() if r.confirmation_call_id == call_id]
        self.assertEqual(first[0].status, "pending")

    def test_an_admins_task_is_resumed_too(self):
        task = self._ask(caller=None)
        (row,) = self.rows()
        self.assertEqual(row.user_id, f"A2A_USER_{task['contextId']}")
        with patch("shared.utils.trigger_runner.collect_reply", side_effect=AssertionError("not the task")):
            result = self._decide("approve")
        self.assertEqual(result["status"], approval_service.RESUME_OK, result)
        self.assertEqual(REFUNDED, ["7"])
        found = self._rpc("tasks/get", {"id": task["id"]}, caller=None)
        self.assertEqual(found["status"]["state"], "completed")

    def test_a_task_the_agent_server_lost_resumes_the_session(self):
        # The agent server restarted: its tasks were in memory, the session is not
        self._ask()
        session = self.Session()
        session.query(approval_service.ApprovalRequest).update({"a2a_task_id": "gone"})
        session.commit()
        session.close()
        with patch("shared.utils.trigger_runner.collect_reply", return_value="resumed") as collect:
            result = self._decide("approve")
        self.assertEqual((result["status"], result["reply"]), (approval_service.RESUME_OK, "resumed"))
        payload = collect.call_args.args[2]
        self.assertEqual((payload["app_name"], payload["user_id"]), ("refunds", "bob@corp.com"))


class TestTaskReply(unittest.TestCase):

    def test_a_failed_task_is_not_a_resumed_run(self):
        class _Reply:
            status_code = 200

            def json(self):
                return {"result": {"status": {"state": "failed", "message": {
                    "parts": [{"kind": "text", "text": "the tool broke"}]}}}}

        class _Client:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, *args, **kwargs):
                return _Reply()

        request = {"id": 1, "app_name": "refunds", "user_id": "bob", "session_id": "s1",
                   "a2a_task_id": "t1", "confirmation_call_id": "adk-1"}
        with patch("shared.utils.approval_resume.httpx.Client", _Client), \
                patch("shared.utils.utils.get_adk_config", lambda: {"adk_host": "h", "adk_port": 1}), \
                patch.object(approval_service, "finish_resume") as finish:
            result = approval_resume.resume(request, confirmed=True)
        self.assertEqual(result["status"], approval_service.RESUME_ERROR)
        self.assertIn("the tool broke", finish.call_args.args[2])

    def test_the_last_artifact_or_the_status_message(self):
        reply = approval_resume._task_reply
        self.assertEqual(reply({"artifacts": [{"parts": [{"kind": "text", "text": "a"}]},
                                              {"parts": [{"kind": "text", "text": "b"}]}]}), "b")
        self.assertEqual(reply({"status": {"message": {"parts": [{"kind": "text", "text": "s"}]}}}), "s")
        self.assertEqual(reply({"status": {"message": {"parts": [{"kind": "data", "data": {}}]}}}), "")


if __name__ == "__main__":
    unittest.main()
