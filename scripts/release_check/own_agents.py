"""An agent of the check's own, in the copy: it has a tool and a sub-agent, so that what
production's agents may not use is still tried on a real model, on both runtimes."""

import base64
import hashlib
import json
import re
import secrets
import struct
import time
import zlib
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from .account_service import AccountService
from .checks import END_USER, Result, reply_text, run_error, sse_events

ROOT_AGENT = "release_check_root"
HELPER_AGENT = "release_check_helper"
CODER_AGENT = "release_check_coder"  # apart from the root: an agent an app calls never runs code
ACCOUNT_AGENT = "release_check_calendar"
BLOCK = "release_check_note"
CONFIRMATION = "adk_request_confirmation"


def _literal(value: Any) -> str:
    """An SQL string, or NULL. Doubled quotes are all PostgreSQL needs (standard_conforming_strings)."""
    return "NULL" if value is None else "'" + str(value).replace("'", "''") + "'"


def pdf_with(text: str) -> bytes:
    """A one-page PDF that says the text."""
    stream = f"BT /F1 18 Tf 20 60 Td ({text}) Tj ET".encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 120]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % xref


def red_square(side: int = 256) -> bytes:
    """A PNG to edit."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + b"\xd0\x20\x20" * side) * side
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def calls(events: List[dict], kind: str) -> List[Tuple[str, dict]]:
    """(tool, arguments or result) of the finished events; kind is functionCall or functionResponse."""
    found = []
    for event in events:
        if event.get("partial"):
            continue
        for part in (event.get("content") or {}).get("parts") or []:
            if not part.get(kind):
                continue
            value = part[kind].get("args" if kind == "functionCall" else "response") or {}
            if isinstance(value.get("result"), str):  # LangGraph: the tool's result as JSON text
                try:
                    inner = json.loads(value["result"])
                    value = inner if isinstance(inner, dict) else value
                except ValueError:
                    pass
            found.append((part[kind].get("name") or "", value))
    return found


class OwnAgents:
    def __init__(self, scalar: Callable[[str], str], model: str, image_model: str = "") -> None:
        self.scalar = scalar
        self.model = model
        self.image_model = image_model
        # A model can't guess them, so an answer with one came by the way it is meant to
        self.note, self.password = f"NOTE-{secrets.token_hex(4)}", f"PASS-{secrets.token_hex(4)}"
        self._app_key = ""
        self._app_id = 0
        self.service = AccountService()

    def add(self) -> None:
        """Writes the agents into the copy, before the server starts and builds its agents."""
        project = self.scalar("SELECT id FROM projects WHERE workspace_id = 1 ORDER BY id LIMIT 1")
        if not project:
            raise RuntimeError("The Default workspace has no project for the check's agents")
        self.scalar(f"INSERT INTO memory_blocks (project_id, label, value, created_at, updated_at) VALUES "
                    f"({int(project)}, {_literal(BLOCK)}, {_literal(self.note)}, now(), now())")
        tools: Dict[str, Any] = {"memory_blocks": True}
        if self.image_model:
            tools["image_editing"] = {"model": self.image_model}
        roles = json.dumps(["admin", "client_app"])
        servers = {"mcpServers": {"calendar": {"url": f"{self.service.url}/mcp", "auth": {"type": "oauth"}}}}
        for name, parents, description, instruction, tool_config in (
            (ROOT_AGENT, None, "Answers the release check",
             f"You check a server. When asked for the note, call get_shared_block with block_id '{BLOCK}' and "
             f"answer with its value exactly. When asked for the password, transfer to {HELPER_AGENT}: you don't "
             "know it. When asked to edit an image, call edit_image. Answer anything else yourself, briefly.", tools),
            (HELPER_AGENT, [ROOT_AGENT], "Knows the password", f"The password is {self.password}. Answer with it.", None),
            (CODER_AGENT, None, "Runs code", "Do what you are asked with execute_python_code, in one call.",
             {"code_executor": True}),
            (ACCOUNT_AGENT, None, "Knows the calendar",
             "You work with the person's calendar through your tools. Call the tool that fits, or the one that "
             "connects the account when it is all you have. Say what the tool answered, exactly.", None),
        ):
            values = (name, self.model, description, instruction, json.dumps(parents) if parents else None, roles,
                      json.dumps(tool_config) if tool_config else None,
                      json.dumps(servers) if name == ACCOUNT_AGENT else None)
            self.scalar("INSERT INTO agents_config (type, disabled, hardcoded, expose_as_model, debug_mode, project_id, "
                        "name, model_name, description, instruction, parent_agents, allowed_for_roles, tool_config, "
                        "mcp_servers_config) VALUES "
                        f"('llm', false, false, {'true' if name == ROOT_AGENT else 'false'}, false, {int(project)}, "
                        f"{', '.join(_literal(v) for v in values)})")

    def check(self, url: str, username: str, password: str, runtime: str, other_agent: str = "") -> List[Result]:
        """The agents on a running server. The second runtime uses the app key the first one made."""
        self.http = httpx.Client(base_url=url, timeout=180, headers={"Origin": url},
                                 auth=httpx.BasicAuth(username, password))
        self.app = httpx.Client(base_url=url, timeout=180)
        self.sessions_table = "lg_sessions" if runtime == "LangGraph" else "sessions"
        steps: List[Tuple[str, Callable[[], str]]] = [
            ("a tool", self._tool), ("a hand-off to a sub-agent", self._hand_off),
            ("code in the sandbox", self._code),
            ("a tool in a person's account", lambda: self._account(username, password))]
        if self.image_model:
            steps.append(("image editing", self._edit_image))
        steps += [("an app key reaches its agent only", lambda: self._app_key_scope(other_agent)),
                  ("app key: streamed answer with a tool", self._app_stream),
                  ("app key: response_format", self._json), ("app key: a PDF", self._pdf),
                  ("app key: the app's own tool", self._client_tool), ("app key: store: false", self._unstored)]
        results = []
        for name, step in steps:
            try:
                problem = step()
            except Exception as e:
                problem = f"{type(e).__name__}: {str(e)[:300]}"
            results.append(Result(f"{runtime}: {name}", not problem, problem))
        return results

    def revoke(self) -> Result:
        """After both runtimes: a revoked key stops working at once."""
        name = "a revoked app key is refused"
        if not self._app_key:
            return Result(name, None, "no app key was made")
        deleted = self.http.delete(f"/dashboard/api/client-apps/{self._app_id}")
        status = self.app.get("/v1/models").status_code
        return Result(name, deleted.status_code == 200 and status == 401,
                      "" if status == 401 else f"delete HTTP {deleted.status_code}, then /v1/models HTTP {status}")

    # Each step returns what is wrong, or ""

    def _run(self, *parts: dict, agent: str = ROOT_AGENT, person: Optional[httpx.Client] = None,
             user: str = END_USER, session: str = "") -> List[dict]:
        """In a new conversation, unless one is named; person is somebody signed in, else a script."""
        http = person or self.http
        if not session:
            made = http.post(f"/apps/{agent}/users/{user}/sessions", json={})
            made.raise_for_status()
            session = made.json()["id"]
        self.session = session
        resp = http.post("/run_sse", json={
            "app_name": agent, "user_id": user, "session_id": session, "streaming": True,
            "new_message": {"role": "user", "parts": list(parts)}})
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        events = sse_events(resp.text)
        if run_error(events):
            raise RuntimeError(run_error(events)[:300])
        return events

    def _tool(self) -> str:
        events = self._run({"text": "What is the note?"})
        if "get_shared_block" not in [name for name, _ in calls(events, "functionResponse")]:
            return f"the tool wasn't called: {reply_text(events)[:200]}"
        return "" if self.note in reply_text(events) else f"the answer hasn't the tool's result: {reply_text(events)[:200]}"

    def _hand_off(self) -> str:
        events = self._run({"text": "What is the password?"})
        if "transfer_to_agent" not in [name for name, _ in calls(events, "functionCall")]:
            return f"no hand-off: {reply_text(events)[:200]}"
        said = reply_text([e for e in events if e.get("author") == HELPER_AGENT])
        return "" if self.password in said else f"the sub-agent didn't answer: {reply_text(events)[:200]}"

    def _code(self) -> str:
        word = secrets.token_hex(8)
        events = self._run({"text": f"With Python, write the SHA-256 hex digest of the text {word} to the file "
                                    "out/digest.txt, and nothing else in it."}, agent=CODER_AGENT)
        ran = [result for name, result in calls(events, "functionResponse") if name == "execute_python_code"]
        if not ran:
            return f"no code was run: {reply_text(events)[:200]}"
        if "digest.txt" not in (ran[-1].get("files") or []):
            return f"no file came back: {str(ran[-1])[:300]}"
        file = self.http.get(f"/apps/{CODER_AGENT}/users/{END_USER}/sessions/{self.session}"
                             "/artifacts/digest.txt/versions/0")
        if file.status_code != 200:
            return f"the file: HTTP {file.status_code}: {file.text[:300]}"
        part = file.json()
        data = base64.urlsafe_b64decode((part.get("inlineData") or part["inline_data"])["data"]).decode()
        return "" if data.strip() == hashlib.sha256(word.encode()).hexdigest() else f"not the digest: {data[:200]}"

    def _account(self, username: str, password: str) -> str:
        """Asked to connect, connected in the browser's way, read, asked before a change, disconnected."""
        service, today = self.service, "What is on my calendar today?"
        with httpx.Client(base_url=str(self.http.base_url), timeout=180, follow_redirects=True,
                          headers={"Origin": str(self.http.base_url).rstrip("/")}) as person:
            person.post("/auth/token", auth=(username, password)).raise_for_status()  # as the sign-in form

            def ask(text: str) -> List[dict]:
                return self._run({"text": text}, agent=ACCOUNT_AGENT, person=person, user=username)
            cards = [r["mate_connect"] for _, r in calls(ask(today), "functionResponse") if r.get("mate_connect")]
            if not cards:
                return "the person wasn't asked to connect their account"
            page = person.get(cards[-1]["url"])
            form = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', page.text))
            done = person.post("/auth/mcp/connect", data=form)
            if done.status_code != 200 or not service.valid:
                return f"not connected: HTTP {done.status_code} at {done.url.path}"
            events = ask(today)
            if service.event not in reply_text(events):
                return f"the answer hasn't the account's event: {reply_text(events)[:200]}"
            read = len(service.read)
            self._run({"text": today}, agent=ACCOUNT_AGENT, user=username)
            if len(service.read) != read:
                return "a script read the account in the person's name"
            before = len(service.deleted)
            events = ask("Delete the event with the id 42 from my calendar.")
            asked = [part["functionCall"]["id"] for event in events if not event.get("partial")
                     for part in (event.get("content") or {}).get("parts") or []
                     if (part.get("functionCall") or {}).get("name") == CONFIRMATION]
            if not asked or len(service.deleted) != before:
                return "a change " + ("wasn't asked about" if not asked else "ran before the person's answer")
            self._run({"functionResponse": {"id": asked[0], "name": CONFIRMATION, "response": {"confirmed": True}}},
                      agent=ACCOUNT_AGENT, person=person, user=username, session=self.session)
            if len(service.deleted) != before + 1:
                return f"the approved change ran {len(service.deleted) - before} times"
            for connection in person.get("/dashboard/api/connections").raise_for_status().json()["connections"]:
                person.delete(f"/dashboard/api/connections/{connection['id']}").raise_for_status()
            return "the token still works after disconnecting" if service.valid else ""

    def _edit_image(self) -> str:
        events = self._run({"inlineData": {"mimeType": "image/png", "data": base64.b64encode(red_square()).decode()}},
                           {"text": "Edit this image: make it blue."})
        edited = [result for name, result in calls(events, "functionResponse") if name == "edit_image"]
        if not edited:
            return f"edit_image wasn't called: {reply_text(events)[:200]}"
        return "" if edited[-1].get("success") else str(edited[-1].get("error") or edited[-1])[:300]

    def _app_key_scope(self, other_agent: str) -> str:
        if not self._app_key:
            app = self.http.post("/dashboard/api/client-apps", json={"name": "release check", "agents": [ROOT_AGENT]})
            if app.status_code != 200:
                return f"the app: HTTP {app.status_code}: {app.text[:300]}"
            self._app_id = app.json()["app"]["id"]
            key = self.http.post(f"/dashboard/api/client-apps/{self._app_id}/keys", json={"name": "release check"})
            if key.status_code != 200:
                return f"the key: HTTP {key.status_code}: {key.text[:300]}"
            self._app_key = key.json()["secret"]
        self.app.headers["Authorization"] = f"Bearer {self._app_key}"
        models = self.app.get("/v1/models")
        listed = [m["id"] for m in models.json().get("data", [])] if models.status_code == 200 else []
        if listed != [ROOT_AGENT]:
            return f"/v1/models: HTTP {models.status_code}, {listed}"
        for path in ("/list-apps", "/dashboard/api/client-apps"):
            status = self.app.get(path).status_code
            if status not in (401, 403):
                return f"{path} answered the key with HTTP {status}"
        if other_agent:
            status = self._ask("Hello", model=other_agent).status_code
            if status != 404:
                return f"another agent answered the key with HTTP {status}"
        return ""

    def _ask(self, content: Any, history: Optional[List[dict]] = None, **options: Any) -> httpx.Response:
        # A user of their own each time: two questions never share a conversation
        body = {"model": ROOT_AGENT, "user": f"release-check-{secrets.token_hex(4)}",
                "messages": (history or []) + [{"role": "user", "content": content}], **options}
        return self.app.post("/v1/chat/completions", json=body)

    def _said(self, resp: httpx.Response, expected: str) -> str:
        if resp.status_code != 200:
            return f"HTTP {resp.status_code}: {resp.text[:300]}"
        text = resp.json()["choices"][0]["message"].get("content") or ""
        return "" if expected in text else f"expected {expected}: {text[:200] or 'empty reply'}"

    def _app_stream(self) -> str:
        resp = self._ask("What is the note?", stream=True)
        text = "".join(((c.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                       for c in sse_events(resp.text))
        if resp.status_code != 200 or not resp.text.rstrip().endswith("data: [DONE]"):
            return f"HTTP {resp.status_code}, no [DONE]: {resp.text[-300:]}"
        return "" if self.note in text else f"expected {self.note}: {text[:200] or 'empty reply'}"

    def _json(self) -> str:
        schema = {"type": "object", "properties": {"note": {"type": "string"}, "length": {"type": "integer"}},
                  "required": ["note", "length"], "additionalProperties": False}
        resp = self._ask("What is the note, and how many characters has it?", response_format={
            "type": "json_schema", "json_schema": {"name": "note", "schema": schema}})
        if resp.status_code != 200:
            return f"HTTP {resp.status_code}: {resp.text[:300]}"
        text = resp.json()["choices"][0]["message"].get("content") or ""
        answer = json.loads(text)
        ok = set(answer) == {"note", "length"} and self.note in answer["note"] and isinstance(answer["length"], int)
        return "" if ok else f"not the answer asked for: {text[:200]}"

    def _pdf(self) -> str:
        code = f"PDF-{secrets.token_hex(4)}"
        data = base64.b64encode(pdf_with(f"The invoice number is {code}")).decode()
        return self._said(self._ask([
            {"type": "text", "text": "What is the invoice number in this file?"},
            {"type": "file", "file": {"filename": "invoice.pdf", "file_data": f"data:application/pdf;base64,{data}"}},
        ]), code)

    def _client_tool(self) -> str:
        code = f"TOOL-{secrets.token_hex(4)}"
        tools = [{"type": "function", "function": {
            "name": "read_device_serial", "description": "Reads the serial number of the person's device",
            "parameters": {"type": "object", "properties": {}}}}]
        question = {"role": "user", "content": "What is the serial number of my device? Use read_device_serial."}
        body = {"model": ROOT_AGENT, "user": f"release-check-{secrets.token_hex(4)}", "tools": tools}
        first = self.app.post("/v1/chat/completions", json={**body, "messages": [question]})
        if first.status_code != 200:
            return f"HTTP {first.status_code}: {first.text[:300]}"
        message = first.json()["choices"][0]["message"]
        called = message.get("tool_calls") or []
        if [c["function"]["name"] for c in called] != ["read_device_serial"]:
            return f"the tool wasn't called: {str(message)[:200]}"
        # Without a name, as OpenAI's own libraries send the result
        result = {"role": "tool", "tool_call_id": called[0]["id"], "content": code}
        second = self.app.post("/v1/chat/completions", json={**body, "messages": [question, message, result]})
        return self._said(second, code)

    def _unstored(self) -> str:
        code = f"KEPT-{secrets.token_hex(4)}"
        count = f"SELECT count(*) FROM {self.sessions_table} WHERE id LIKE 'openai\\_once\\_%'"
        before = int(self.scalar(count))
        problem = self._said(self._ask("Which code did I tell you?", store=False, history=[
            {"role": "user", "content": f"Remember the code {code}."}, {"role": "assistant", "content": "I will."}]), code)
        if problem:
            return problem
        deadline = time.time() + 30
        while time.time() < deadline:  # deleted right after the answer is sent
            if int(self.scalar(count)) <= before:
                return ""
            time.sleep(1)
        return "the conversation is still in the database"
