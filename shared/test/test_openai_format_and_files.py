#!/usr/bin/env python3
"""
response_format, max_tokens, temperature and PDF files on /v1/chat/completions: what
reaches the runtime, and what the caller gets back. The runtime is a stub; what each
runtime does with the options is in test_run_options.py.
"""

import base64
import json
import unittest
from unittest.mock import patch

import server.openai_routes as openai_routes
from shared.test.test_openai_tool_calling import READ_TOOL, RECEIVED, SCRIPT, StubRuntimeCase
from shared.utils import pdf_text

SCHEMA = {"type": "object", "properties": {"total": {"type": "number"}}, "required": ["total"]}
FORMAT = {"type": "json_schema", "json_schema": {"name": "invoice", "schema": SCHEMA}}
PDF = b"%PDF-1.4 a stand-in"


def _event(*parts, **more):
    return {"author": "coder", "invocationId": "e-1", "content": {"role": "model", "parts": list(parts)}, **more}


def _file(data=PDF, name="invoice.pdf", mime="application/pdf"):
    return {"type": "file", "file": {"filename": name,
                                     "file_data": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}


class _Bridge(StubRuntimeCase):

    def setUp(self):
        super().setUp()
        self.agent = openai_routes.get_database_client().get_session().query().filter_by().first()
        self.agent.type, self.agent.output_schema = "llm", None

    def _ask(self, content="hi", **fields):
        return self.client.post("/v1/chat/completions", json={
            "model": "coder", "messages": [{"role": "user", "content": content}], **fields})

    def _options(self):
        return (RECEIVED["run_sse"][-1].get("custom_metadata") or {}).get("mate_run_options")

    def _parts(self):
        return RECEIVED["run_sse"][-1]["new_message"]["parts"]

    def _refused(self, why, *args, **fields):
        response = self._ask(*args, **fields)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertRegex(response.json()["detail"], why)
        self.assertEqual(RECEIVED["run_sse"], [])


class TestResponseFormat(_Bridge):

    def test_a_request_that_asks_for_nothing_is_as_before(self):
        SCRIPT["turns"] = [[_event({"text": "Hello"})]]
        body = self._ask(response_format={"type": "text"}).json()
        self.assertEqual(body["choices"][0], {
            "index": 0, "message": {"role": "assistant", "content": "Hello"}, "finish_reason": "stop"})
        self.assertIsNone(self._options())

    def test_the_answer_is_the_last_message_alone(self):
        SCRIPT["turns"] = [[
            _event({"text": "Let me look"}, partial=True),
            _event({"text": "Let me look"}, {"functionCall": {"id": "1", "name": "lookup", "args": {}}}),
            _event({"functionResponse": {"id": "1", "name": "lookup", "response": {}}}),
            _event({"text": "thinking", "thought": True}, {"text": '{"total": 42}'}),
        ]]
        response = self._ask(response_format=FORMAT)
        self.assertEqual(response.json()["choices"][0]["message"]["content"], '{"total": 42}')
        self.assertEqual(self._options(), {"response_format": FORMAT})

    def test_a_mismatch_is_an_error_an_app_can_tell(self):
        SCRIPT["turns"] = [[_event({"text": '{"total": "a lot"}'})]]
        response = self._ask(response_format=FORMAT)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.headers["x-should-retry"], "false")
        body = response.json()
        self.assertNotIn("choices", body)
        self.assertEqual(body["error"]["code"], "response_format_mismatch")
        self.assertEqual(body["error"]["answer"], '{"total": "a lot"}')
        self.assertIn("total: ", body["detail"])

    def test_streamed_the_answer_comes_whole_and_a_mismatch_is_no_text(self):
        SCRIPT["turns"] = [[_event({"text": '{"to'}, partial=True), _event({"text": 'tal": 1}'}, partial=True),
                            _event({"text": '{"total": 1}'})]]
        chunks = [json.loads(line[6:]) for line in self._ask(response_format=FORMAT, stream=True).text.splitlines()
                  if line.startswith("data: {")]
        self.assertEqual([c["choices"][0]["delta"].get("content") for c in chunks], ['{"total": 1}', None])

        RECEIVED["run_sse"] = []
        SCRIPT["turns"] = [[_event({"text": "No."}, partial=True), _event({"text": "No."})]]
        text = self._ask(response_format=FORMAT, stream=True).text
        self.assertNotIn('"choices"', text)
        self.assertIn('"code": "response_format_mismatch"', text)
        self.assertTrue(text.rstrip().endswith("data: [DONE]"))

    def test_a_call_to_the_caller_s_tool_is_no_answer_yet(self):
        SCRIPT["turns"] = [[_event({"functionCall": {"id": "c", "name": "read", "args": {}}},
                                   longRunningToolIds=["c"])]]
        choice = self._ask(response_format=FORMAT, tools=[READ_TOOL]).json()["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertEqual(set(RECEIVED["run_sse"][-1]["custom_metadata"]) & {"mate_client_tools", "mate_run_options"},
                         {"mate_client_tools", "mate_run_options"})

    def test_an_agent_with_a_schema_of_its_own(self):
        self.agent.output_schema = json.dumps({"type": "object", "properties": {"other": {"type": "string"}}})
        self._refused("output schema of its own", response_format=FORMAT)
        SCRIPT["turns"] = [[_event({"text": '{"total": 1}'})]]
        self.assertEqual(self._ask(response_format={"type": "json_object"}).status_code, 200)
        self.agent.output_schema = json.dumps(SCHEMA)
        self.assertEqual(self._ask(response_format=FORMAT).status_code, 200)

    def test_what_is_refused(self):
        self._refused("response_format: its type", response_format={"type": "yaml"})
        self.agent.type = "loop"
        self._refused("workflow", response_format=FORMAT)


class TestLimits(_Bridge):

    def test_they_reach_the_runtime(self):
        SCRIPT["turns"] = [[_event({"text": "Hello"})]]
        self._ask(max_tokens=50, temperature=0)
        self.assertEqual(self._options(), {"max_output_tokens": 50, "temperature": 0})
        self._ask(max_tokens=50, max_completion_tokens=20)
        self.assertEqual(self._options(), {"max_output_tokens": 20})

    def test_what_is_refused(self):
        self._refused("max_tokens", max_tokens=0)
        self._refused("between 0 and 2", temperature=2.5)
        self.agent.model_name = "openai/o3"
        self._refused("doesn't take 0.2", temperature=0.2)

    def test_an_answer_cut_off_is_an_answer_with_length(self):
        # ADK sends the text with the limit as an error
        cut = {"finishReason": "MAX_TOKENS", "errorCode": "MAX_TOKENS", "errorMessage": "Maximum tokens reached"}
        SCRIPT["turns"] = [[_event({"text": "Once upon"}, **cut)]]
        choice = self._ask(max_tokens=2).json()["choices"][0]
        self.assertEqual((choice["message"]["content"], choice["finish_reason"]), ("Once upon", "length"))
        # Nothing to give is still an error
        SCRIPT["turns"] = [[{"author": "coder", **cut}]]
        self.assertEqual(self._ask(max_tokens=2).status_code, 502)


class TestFiles(_Bridge):

    def setUp(self):
        super().setUp()
        SCRIPT["turns"] = [[_event({"text": "42"})]]

    def test_a_model_that_reads_pdfs_gets_the_file(self):
        self.assertEqual(self._ask([{"type": "text", "text": "Total?"}, _file()]).status_code, 200)
        self.assertEqual(self._parts(), [{"text": "Total?"}, {"inline_data": {
            "mime_type": "application/pdf", "data": base64.b64encode(PDF).decode()}}])

    def test_another_gets_its_text(self):
        self.agent.model_name = "deepseek/deepseek-chat"
        with patch.object(pdf_text, "pdf_text", return_value="Total 42"):
            self._ask([_file()])
        self.assertEqual(self._parts(), [{"text": "[Attached PDF file 'invoice.pdf']:\nTotal 42\n"}])

    def test_a_file_without_text_or_unreadable(self):
        self.agent.model_name = "deepseek/deepseek-chat"
        with patch.object(pdf_text, "pdf_text", return_value=""):
            self._refused("no text in it", [_file()])
        with patch.object(pdf_text, "pdf_text", side_effect=pdf_text.PdfError("it is encrypted")):
            self._refused("it is encrypted", [_file()])
        with patch.object(pdf_text, "pdf_text", side_effect=pdf_text.PdfBusy("too many")):
            response = self._ask([_file()])
        self.assertEqual((response.status_code, response.headers["Retry-After"]), (503, "5"))

    def test_what_is_refused(self):
        self._refused("not a PDF", [_file(b"PK..")])
        self._refused("not a PDF", [_file(mime="text/plain")])
        self._refused("larger than 10 MB", [_file(PDF + b"0" * 10 * 1024 * 1024)])
        self._refused("At most 5", [_file()] * 6)
        self._refused("file_id or a URL is not taken", [{"type": "file", "file": {"file_id": "file-1"}}])
        self._refused("file_id or a URL is not taken", [
            {"type": "file", "file": {"file_data": "http://169.254.169.254/x.pdf"}}])
        self._refused("not valid base64", [{"type": "file", "file": {"file_data": "data:application/pdf;base64,%%%"}}])

    def test_a_pdf_sent_as_an_image_still_goes_through_as_it_is(self):
        uri = f"data:application/pdf;base64,{base64.b64encode(PDF).decode()}"
        self._ask([{"type": "image_url", "image_url": {"url": uri}}])
        self.assertEqual(self._parts(), [{"inline_data": {
            "mime_type": "application/pdf", "data": base64.b64encode(PDF).decode()}}])


if __name__ == "__main__":
    unittest.main()
