"""
MAX_REQUEST_BYTES (server/body_limit.py): a body over the limit is a 413, whether its
Content-Length says so or it is sent in chunks, and whether a route or a middleware
reads it.
"""

import os
import unittest
from unittest.mock import patch

from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from server.body_limit import DEFAULT_MAX_BYTES, BodyLimitMiddleware, max_bytes
from server.request_body import raw_body


def _app(middleware_reads: bool = False) -> FastAPI:
    app = FastAPI()

    @app.post("/echo")
    def echo(request_raw: bytes = Depends(raw_body)):
        return {"bytes": len(request_raw)}

    if middleware_reads:
        async def read_first(request: Request, call_next):
            await request.body()
            return await call_next(request)
        app.add_middleware(BaseHTTPMiddleware, dispatch=read_first)
    app.add_middleware(BodyLimitMiddleware)
    return app


def _chunks(total: int, size: int = 64):
    for start in range(0, total, size):
        yield b"x" * min(size, total - start)


class TestBodyLimit(unittest.TestCase):

    def setUp(self):
        patcher = patch.dict(os.environ, {"MAX_REQUEST_BYTES": "100"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(_app())

    def test_a_body_within_the_limit_goes_through(self):
        response = self.client.post("/echo", content=b"x" * 100)
        self.assertEqual((response.status_code, response.json()), (200, {"bytes": 100}))

    def test_a_declared_length_over_the_limit_is_refused_unread(self):
        response = self.client.post("/echo", content=b"x" * 101)
        self.assertEqual(response.status_code, 413)
        self.assertIn("100 bytes", response.json()["detail"])

    def test_a_chunked_body_is_cut_off_at_the_limit(self):
        self.assertEqual(self.client.post("/echo", content=_chunks(90)).status_code, 200)
        self.assertEqual(self.client.post("/echo", content=_chunks(500)).status_code, 413)

    def test_a_body_a_middleware_reads_is_refused_too(self):
        client = TestClient(_app(middleware_reads=True))
        self.assertEqual(client.post("/echo", content=_chunks(500)).status_code, 413)
        self.assertEqual(client.post("/echo", content=b"x" * 50).status_code, 200)

    def test_zero_turns_it_off_and_a_bad_value_keeps_the_default(self):
        with patch.dict(os.environ, {"MAX_REQUEST_BYTES": "0"}):
            self.assertEqual(self.client.post("/echo", content=b"x" * 500).status_code, 200)
        with patch.dict(os.environ, {"MAX_REQUEST_BYTES": "lots"}):
            self.assertEqual(max_bytes(), DEFAULT_MAX_BYTES)

    def test_the_auth_server_has_it(self):
        import auth_server
        self.assertIn(BodyLimitMiddleware, [m.cls for m in auth_server.app.user_middleware])


if __name__ == "__main__":
    unittest.main()
