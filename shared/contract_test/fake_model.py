"""
A scripted OpenAI-compatible model for a client's contract test: no key, no network,
the same answer every time.

    python -m shared.contract_test.fake_model [--host 127.0.0.1] [--port 9000]

POST /v1/chat/completions, streamed or not:

- the last message a tool's result: "Tool result: <the result>";
- otherwise, a message "call <tool> <JSON arguments>" naming a tool the request
  offers: a call to that tool with those arguments;
- otherwise: "You said: <the message>".

GET /v1/models lists one model, contract-fake.
"""

import argparse
import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

MODEL = "contract-fake"
MAX_BODY = 4 * 1024 * 1024


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def answer(body: Dict[str, Any]) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """The reply to a chat request: (text, None) or (None, a tool call)."""
    messages: List[Dict[str, Any]] = body.get("messages") or []
    last = messages[-1] if messages else {}
    if last.get("role") == "tool":
        return f"Tool result: {_text(last.get('content'))[:500]}", None
    said = _text(last.get("content")).strip()
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or []}
    words = said.split(" ", 2)
    if len(words) >= 2 and words[0].lower() == "call" and words[1] in offered:
        try:
            args = json.loads(words[2]) if len(words) == 3 else {}
        except ValueError:
            args = {}
        return None, {"id": f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                      "function": {"name": words[1], "arguments": json.dumps(args if isinstance(args, dict) else {})}}
    return f"You said: {said[:500]}", None


def _completion(text: Optional[str], call: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    message: Dict[str, Any] = {"role": "assistant", "content": text}
    if call:
        message["tool_calls"] = [call]
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion", "created": int(time.time()),
            "model": MODEL, "choices": [{"index": 0, "message": message,
                                         "finish_reason": "tool_calls" if call else "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}


def _chunks(text: Optional[str], call: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    base = {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk",
            "created": int(time.time()), "model": MODEL}
    if call:
        delta = {"role": "assistant", "tool_calls": [{"index": 0, **call}]}
        finish = "tool_calls"
    else:
        delta = {"role": "assistant", "content": text}
        finish = "stop"
    return [{**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
             "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}]


class Handler(BaseHTTPRequestHandler):

    def _json(self, status: int, data: Any) -> None:
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/").endswith("/models"):
            self._json(200, {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "mate"}]})
        else:
            self._json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._json(404, {"error": {"message": "not found"}})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self._json(413, {"error": {"message": "too large"}})
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json(400, {"error": {"message": "not JSON"}})
            return
        text, call = answer(body if isinstance(body, dict) else {})
        if not body.get("stream"):
            self._json(200, _completion(text, call))
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in _chunks(text, call):
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, format: str, *args: Any) -> None:
        pass


def serve(host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()
    print(f"Scripted model {MODEL} on http://{args.host}:{args.port}/v1", flush=True)
    serve(args.host, args.port).serve_forever()


if __name__ == "__main__":
    main()
