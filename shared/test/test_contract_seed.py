#!/usr/bin/env python3
"""
The seed and the scripted model of a client's contract test (#587, 3.4):
shared/contract_test.
"""

import json
import threading
import unittest

import httpx

from shared.contract_test import fake_model, seed
from shared.utils import database_client
from shared.utils.models import AgentConfig

TOOL = {"type": "function", "function": {"name": "write_file", "parameters": {"type": "object"}}}


class TestFakeModel(unittest.TestCase):

    def test_the_script(self):
        self.assertEqual(fake_model.answer({"messages": [{"role": "user", "content": "hi"}]}),
                         ("You said: hi", None))
        text, call = fake_model.answer({"messages": [{"role": "user", "content": 'call write_file {"path": "a"}'}],
                                        "tools": [TOOL]})
        self.assertIsNone(text)
        self.assertEqual((call["function"]["name"], json.loads(call["function"]["arguments"])), ("write_file", {"path": "a"}))
        # A tool the request doesn't offer is not called
        self.assertEqual(fake_model.answer({"messages": [{"role": "user", "content": "call rm {}"}], "tools": [TOOL]}),
                         ("You said: call rm {}", None))
        self.assertEqual(fake_model.answer({"messages": [{"role": "tool", "content": "done"}]}),
                         ("Tool result: done", None))

    def test_over_http_streamed_and_not(self):
        server = fake_model.serve("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        body = {"model": "contract-fake", "messages": [{"role": "user", "content": "hi"}]}
        answer = httpx.post(f"{url}/chat/completions", json=body).json()
        self.assertEqual(answer["choices"][0]["message"]["content"], "You said: hi")
        streamed = httpx.post(f"{url}/chat/completions", json={**body, "stream": True}).text
        self.assertIn('"content": "You said: hi"', streamed)
        self.assertTrue(streamed.rstrip().endswith("data: [DONE]"))
        self.assertEqual(httpx.get(f"{url}/models").json()["data"][0]["id"], "contract-fake")


class TestSeed(unittest.TestCase):

    def _row(self):
        session = database_client.get_database_client().get_session()
        try:
            return session.query(AgentConfig).filter_by(name=seed.AGENT).first()
        finally:
            session.close()

    def tearDown(self):
        session = database_client.get_database_client().get_session()
        session.query(AgentConfig).filter_by(name=seed.AGENT).delete()
        session.commit()
        session.close()

    def test_makes_the_agent_and_again(self):
        seed.seed("http://127.0.0.1:9000/v1")
        seed.seed("http://fake:9001/v1")
        row = self._row()
        self.assertEqual((row.model_name, row.model_base_url), ("openai/contract-fake", "http://fake:9001/v1"))
        config = json.loads(row.tool_config)
        self.assertTrue(config["client_tools"])
        self.assertEqual(config["require_confirmation"], seed.TOOL_CONFIG["require_confirmation"])
        from shared.utils.approval_config import validate
        self.assertEqual(validate(config), [])


if __name__ == "__main__":
    unittest.main()
