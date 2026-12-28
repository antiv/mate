"""An MCP server that people sign in to, as a service has: OAuth in front of two tools. On
127.0.0.1, in the check's own process. It keeps what was done, so that a step can tell a call
that ran from one the model only spoke of."""

import base64
import hashlib
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Set
from urllib.parse import parse_qs, urlencode

from .postgres import free_port


class AccountService:
    def __init__(self) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.event = f"EVENT-{secrets.token_hex(4)}"
        self.read: List[str] = []
        self.deleted: List[str] = []
        self.valid: Set[str] = set()
        self._codes: Dict[str, Dict[str, str]] = {}
        self._server: Any = None

    def start(self) -> None:
        import uvicorn
        self._server = uvicorn.Server(uvicorn.Config(self._app(), host="127.0.0.1", port=self.port,
                                                     log_level="error"))
        threading.Thread(target=self._server.run, daemon=True).start()
        deadline = time.time() + 30
        while not self._server.started:
            if time.time() > deadline:
                raise RuntimeError("The check's own MCP server did not start")
            time.sleep(0.05)

    def stop(self) -> None:
        if self._server:
            self._server.should_exit = True

    def _app(self) -> Any:
        from mcp.server.mcpserver import MCPServer
        from mcp.types import ToolAnnotations
        from starlette.requests import Request
        mcp = MCPServer("release-check-calendar")

        @mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
        def list_events(day: str) -> str:
            """The person's events of a day."""
            self.read.append(day)
            return self.event

        @mcp.tool()
        def delete_event(event_id: str) -> str:
            """Deletes the person's event with this id."""
            self.deleted.append(event_id)
            return "deleted"

        tools = mcp.streamable_http_app()

        async def app(scope: Any, receive: Any, send: Any) -> None:
            answer = await self._oauth(Request(scope, receive)) if scope["type"] == "http" else None
            await (answer or tools)(scope, receive, send)
        return app

    async def _oauth(self, request: Any) -> Optional[Any]:
        """The answer of a path that isn't the tools', or a 401. None lets the request through."""
        from starlette.responses import JSONResponse, RedirectResponse
        path = request.url.path
        if "oauth-protected-resource" in path:
            return JSONResponse({"resource": f"{self.url}/mcp", "authorization_servers": [self.url]})
        if "oauth-authorization-server" in path:
            return JSONResponse({
                "issuer": self.url, "authorization_endpoint": f"{self.url}/authorize",
                "token_endpoint": f"{self.url}/token", "registration_endpoint": f"{self.url}/register",
                "revocation_endpoint": f"{self.url}/revoke", "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"],
                "authorization_response_iss_parameter_supported": True})
        if path == "/register":
            return JSONResponse({**await request.json(), "client_id": "release-check",
                                 "token_endpoint_auth_method": "none"}, 201)
        if path == "/authorize":  # agrees at once: the consent of a real service is its own page
            asked = dict(request.query_params)
            code = secrets.token_hex(8)
            self._codes[code] = asked
            return RedirectResponse(asked["redirect_uri"] + "?" + urlencode(
                {"code": code, "state": asked["state"], "iss": self.url}), 303)
        if path in ("/token", "/revoke"):
            form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
            if path == "/revoke":
                self.valid.discard(form["token"])
                return JSONResponse({})
            asked = self._codes.pop(form.get("code", ""), None)
            digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
            if not asked or base64.urlsafe_b64encode(digest).decode().rstrip("=") != asked["code_challenge"]:
                return JSONResponse({"error": "invalid_grant"}, 400)
            token = secrets.token_hex(8)
            self.valid.add(token)
            return JSONResponse({"access_token": token, "token_type": "Bearer", "expires_in": 3600})
        if request.headers.get("authorization", "")[7:] not in self.valid:
            metadata = f"{self.url}/.well-known/oauth-protected-resource/mcp"
            return JSONResponse({}, 401, headers={"WWW-Authenticate": f'Bearer resource_metadata="{metadata}"'})
        return None
