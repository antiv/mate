#!/usr/bin/env python3
"""
Unit tests for the server-side browser's boundaries.

The interactive browser websocket accepted anyone, and let the caller pick whose
browser to drive through a query parameter. The browser itself could load any
address the server can reach, internal ones included, whether steered by that
socket or by an agent's browser tool. And a widget visitor's client-chosen id
went into the profile directory path.
"""

import asyncio
import base64
import json
import os
import socket
import socketserver
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, patch

import itsdangerous
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from shared.utils.tools.browser_tools import _profile_dir_name, url_block_reason


def _blocked(url):
    return asyncio.run(url_block_reason(url))


class TestUrlGuard(unittest.TestCase):

    def test_internal_addresses_are_blocked(self):
        for url in ("http://127.0.0.1:8001/list-apps", "http://localhost/", "http://10.0.0.5/",
                    "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data/",
                    "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://0.0.0.0/"):
            with self.subTest(url=url):
                self.assertIsNotNone(_blocked(url))

    def test_other_schemes_are_blocked(self):
        self.assertIsNotNone(_blocked("file:///etc/passwd"))
        self.assertIsNotNone(_blocked("ftp://example.com/"))

    def test_public_addresses_and_page_internals_pass(self):
        self.assertIsNone(_blocked("https://8.8.8.8/"))
        self.assertIsNone(_blocked("data:text/html,hi"))
        self.assertIsNone(_blocked("about:blank"))

    def test_private_networks_can_be_allowed_explicitly(self):
        with patch.dict(os.environ, {"BROWSER_ALLOW_PRIVATE_NETWORK": "true"}):
            self.assertIsNone(_blocked("http://127.0.0.1:8001/"))
            self.assertIsNotNone(_blocked("file:///etc/passwd"))


class TestProfileDir(unittest.TestCase):

    def test_a_plain_id_keeps_its_directory(self):
        self.assertEqual(_profile_dir_name("alice@corp.com"), "user_alice@corp.com")
        self.assertEqual(_profile_dir_name("widget_3_abc-123"), "user_widget_3_abc-123")

    def test_a_path_like_id_is_hashed(self):
        for user_id in ("widget_1_../../../etc", "a/b", "..", ""):
            with self.subTest(user_id=user_id):
                name = _profile_dir_name(user_id)
                self.assertNotIn("/", name)
                self.assertNotIn("..", name)


SECRET = "test-secret"


def _session_cookie(user):
    signer = itsdangerous.TimestampSigner(SECRET)
    return signer.sign(base64.b64encode(json.dumps({"user": user}).encode())).decode()


class TestInteractiveSocket(unittest.TestCase):

    def setUp(self):
        from server.browser_routes import router
        app = FastAPI()
        app.include_router(router)
        app.add_middleware(SessionMiddleware, secret_key=SECRET)
        self.client = TestClient(app)
        patcher = patch("server.browser_routes.browser_manager.get_session",
                        new_callable=AsyncMock, side_effect=RuntimeError("stop here"))
        self.get_session = patcher.start()
        self.addCleanup(patcher.stop)
        member = patch("server.browser_routes.may_use_browser", side_effect=lambda user_id: user_id != "waiting@corp.com")
        member.start()
        self.addCleanup(member.stop)

    def test_an_anonymous_connection_is_refused(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/api/browser/interactive?user_id=victim") as ws:
                ws.receive_json()
        self.get_session.assert_not_called()

    def test_a_signed_in_user_gets_only_their_own_browser(self):
        self.client.cookies.set("session", _session_cookie({"user_id": "bob@corp.com", "provider": "google"}))
        with self.client.websocket_connect("/api/browser/interactive?user_id=alice@corp.com&session_id=s") as ws:
            message = ws.receive_json()
        self.assertEqual(message["type"], "error")
        self.assertEqual(self.get_session.call_args.args[0], "bob@corp.com")

    def test_a_user_of_no_workspace_is_refused(self):
        self.client.cookies.set("session", _session_cookie({"user_id": "waiting@corp.com", "provider": "google"}))
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/api/browser/interactive") as ws:
                ws.receive_json()
        self.get_session.assert_not_called()


class TestWhoMayUseTheBrowser(unittest.TestCase):
    """The server's browser is for workspace members and platform administrators: a
    single sign-on waiting to be let in has a session, but no workspace."""

    def setUp(self):
        from shared.utils.database_client import get_database_client
        from shared.utils.models import User
        session = get_database_client().get_session()
        for user_id, roles in (("browser_waiting", '["pending"]'), ("browser_member", '["user"]'),
                               ("browser_platform", '["admin"]'), ("browser_visitor", '["widget"]')):
            if not session.query(User).filter_by(user_id=user_id).first():
                session.add(User(user_id=user_id, roles=roles))
        session.commit()
        session.close()

    def test_members_and_platform_administrators_only(self):
        from server.browser_routes import may_use_browser
        self.assertTrue(may_use_browser("browser_member"))
        self.assertTrue(may_use_browser("browser_platform"))
        self.assertFalse(may_use_browser("browser_waiting"))
        self.assertFalse(may_use_browser("browser_visitor"))
        self.assertFalse(may_use_browser("nobody_at_all"))


class _Site(BaseHTTPRequestHandler):
    """A site on this machine. Every request is noted with the address it reached."""
    inside = ""  # the server's network, set per test
    stun = ""  # a STUN server there, host:port

    def do_GET(self):
        self.server.hits.append(f"{self.connection.getsockname()[0]} {self.path.split('?')[0]}")
        moved = {"/jump": f"{self.inside}/jumped", "/script.js": f"{self.inside}/script"}.get(self.path)
        if moved:
            self.send_response(302)
            self.send_header("Location", moved)
            self.end_headers()
            return
        socket_url = self.inside.replace("http", "ws")
        body, kind = {
            "/": ("<title>Home</title><p>Hello from the internet</p>", "text/html"),
            "/script": ('<p>A script</p><script src="/script.js"></script>', "text/html"),
            "/socket": (f'<p>A socket</p><script>new WebSocket("{socket_url}/socket")</script>', "text/html"),
            "/worker": ('<p>A worker</p><script>navigator.serviceWorker.register("/sw.js")</script>', "text/html"),
            "/sw.js": ('self.addEventListener("install", e => e.waitUntil(Promise.all(['
                       f'"{self.inside}/from-worker", "/jump"].map(u => fetch(u, {{mode: "no-cors"}}).catch(() => {{}})))));',
                       "text/javascript"),
            "/login": ('<form method="post" action="/session"><input name="user" value="ana">'
                       '<button>Sign in</button></form>', "text/html"),
            "/account": (f"<p>Signed in as {self.headers.get('Cookie', 'nobody')}</p>", "text/html"),
            "/rtc": ('<p>WebRTC</p><script>const pc = new RTCPeerConnection('
                     f'{{iceServers: [{{urls: "stun:{self.stun}"}}]}}); pc.createDataChannel("x");'
                     'pc.createOffer().then(o => pc.setLocalDescription(o));</script>', "text/html"),
        }.get(self.path.split("?")[0], ("", "text/html"))
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self):
        # A sign-in: a form's POST answered with a cookie and a redirect
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        self.server.hits.append(f"{self.connection.getsockname()[0]} POST {self.path} {body}")
        self.send_response(302)
        self.send_header("Set-Cookie", f"who={body.split('=')[-1]}; Path=/")
        self.send_header("Location", "/account")
        self.end_headers()

    def log_message(self, *args):
        pass


def _serve(host: str, port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), _Site)
    server.hits = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class _Stun(socketserver.UDPServer):
    """Notes every datagram that reaches it."""

    def __init__(self, host: str):
        self.hits = []
        super().__init__((host, 0), _StunHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


class _StunHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.server.hits.append(self.client_address[0])


_REBIND = "rebind.test"


class TestBrowserReach(unittest.IsolatedAsyncioTestCase):
    """The agents' browser tool, in the real browser, against a page that reaches for the
    server's network every way a page can. 127.0.0.2 stands for the server's network and
    127.0.0.1 for the internet: is_internal_address is patched to say so."""

    def setUp(self):
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                p.chromium.launch().close()
        except Exception as e:
            if os.getenv("MATE_BROWSER_TESTS"):
                raise  # CI's browser job has it: a skip there would hide a broken guard
            self.skipTest(f"no Chromium for Playwright: {e}")
        try:
            self.inside = _serve("127.0.0.2")
        except OSError as e:
            self.skipTest(f"no 127.0.0.2 here: {e}")
        self.addCleanup(self.inside.server_close)
        self.addCleanup(self.inside.shutdown)
        port = self.inside.server_address[1]
        # The same port on both, so that a host whose address changes reaches either
        self.outside = _serve("127.0.0.1", port)
        self.addCleanup(self.outside.server_close)
        self.addCleanup(self.outside.shutdown)
        self.base = f"http://127.0.0.1:{port}"
        _Site.inside = f"http://127.0.0.2:{port}"
        self.addCleanup(setattr, _Site, "inside", "")
        profiles = tempfile.TemporaryDirectory()
        self.addCleanup(profiles.cleanup)
        self.profile_dir = profiles.name
        inside = lambda ip: ip.split("%")[0] == "127.0.0.2"
        for patcher in (patch.dict(os.environ, {"BROWSER_ALLOW_PRIVATE_NETWORK": "false", "BROWSER_MODE": "headless"}),
                        patch("shared.utils.outbound.is_internal_address", side_effect=inside),
                        patch("shared.utils.tools.browser_tools.is_internal_address", side_effect=inside)):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncSetUp(self):
        from shared.utils.tools.browser_tools import browser_manager
        session = await browser_manager.get_session("default", "default")
        session.profile_dir = self.profile_dir

    async def asyncTearDown(self):
        from shared.utils.tools.browser_tools import browser_manager
        await browser_manager.close_session("default", "default")

    async def visit(self, path: str, base: str = "") -> str:
        from shared.utils.tools.browser_tools import browser_navigate
        summary = await browser_navigate((base or self.base) + path)
        await asyncio.sleep(1.5)  # what the page does after it loads
        return summary

    async def test_an_ordinary_page_still_loads(self):
        summary = await self.visit("/")
        self.assertIn("Hello from the internet", summary)
        self.assertIn("127.0.0.1 /", self.outside.hits)

    async def test_a_sign_in_still_works(self):
        from shared.utils.tools.browser_tools import browser_click
        await self.visit("/login")
        summary = await browser_click("button")
        self.assertIn("Signed in as who=ana", summary)
        self.assertIn("127.0.0.1 POST /session user=ana", self.outside.hits)

    async def test_a_redirect_cant_lead_it_to_the_servers_network(self):
        summary = await self.visit("/jump")
        self.assertEqual(self.inside.hits, [])
        self.assertIn("127.0.0.1 /jump", self.outside.hits)
        self.assertTrue(summary.startswith("Error"), summary)

    async def test_a_scripts_redirect_cant_either(self):
        await self.visit("/script")
        self.assertEqual(self.inside.hits, [])
        self.assertIn("127.0.0.1 /script.js", self.outside.hits)

    async def test_a_websocket_cant(self):
        await self.visit("/socket")
        self.assertEqual(self.inside.hits, [])

    async def test_a_service_worker_cant(self):
        await self.visit("/worker")
        self.assertEqual(self.inside.hits, [])

    async def test_a_host_whose_address_changes_cant(self):
        # DNS rebinding: the server's lookup of rebind.test says 127.0.0.1, Chromium's says 127.0.0.2
        resolve = socket.getaddrinfo

        def lookup(host, port, *args, **kwargs):
            if host == _REBIND:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port or 0))]
            return resolve(host, port, *args, **kwargs)

        from playwright.async_api import BrowserType
        launch = BrowserType.launch_persistent_context

        async def launch_rebinding(self, *args, **kwargs):
            kwargs["args"] = list(kwargs.get("args") or []) + [f"--host-resolver-rules=MAP {_REBIND} 127.0.0.2"]
            return await launch(self, *args, **kwargs)

        with patch("socket.getaddrinfo", side_effect=lookup), \
                patch.object(BrowserType, "launch_persistent_context", launch_rebinding):
            await self.visit("/", base=f"http://{_REBIND}:{self.inside.server_address[1]}")
        self.assertEqual(self.inside.hits, [])

    async def test_webrtc_cant_send_to_it(self):
        stun = _Stun("127.0.0.2")
        self.addCleanup(stun.server_close)
        self.addCleanup(stun.shutdown)
        _Site.stun = f"127.0.0.2:{stun.server_address[1]}"
        self.addCleanup(setattr, _Site, "stun", "")
        await self.visit("/rtc")
        self.assertEqual(stun.hits, [])

    async def test_the_private_network_can_still_be_allowed(self):
        with patch.dict(os.environ, {"BROWSER_ALLOW_PRIVATE_NETWORK": "true"}):
            summary = await self.visit("/", base=_Site.inside)
        self.assertIn("Hello from the internet", summary)
        self.assertEqual(self.inside.hits, ["127.0.0.2 /"])


class TestBrowserProxy(unittest.IsolatedAsyncioTestCase):
    """The proxy itself, spoken to as Chromium does."""

    def setUp(self):
        try:
            self.inside = _serve("127.0.0.2")
        except OSError as e:
            self.skipTest(f"no 127.0.0.2 here: {e}")
        self.addCleanup(self.inside.server_close)
        self.addCleanup(self.inside.shutdown)
        self.outside = _serve("127.0.0.1")
        self.addCleanup(self.outside.server_close)
        self.addCleanup(self.outside.shutdown)
        inside = lambda ip: ip.split("%")[0] == "127.0.0.2"
        for patcher in (patch.dict(os.environ, {"BROWSER_ALLOW_PRIVATE_NETWORK": "false"}),
                        patch("shared.utils.outbound.is_internal_address", side_effect=inside)):
            patcher.start()
            self.addCleanup(patcher.stop)
        from shared.utils.tools.browser_proxy import proxy_url
        self.proxy = proxy_url().rsplit(":", 1)[1]

    async def exchange(self, *messages: bytes) -> bytes:
        reader, writer = await asyncio.open_connection("127.0.0.1", int(self.proxy))
        answer = b""
        try:
            for message in messages:
                writer.write(message)
                await writer.drain()
                answer += await asyncio.wait_for(reader.read(65536), 10)
            answer += await asyncio.wait_for(reader.read(), 10)
        finally:
            writer.close()
        return answer

    async def test_a_tunnel_reaches_the_internet(self):
        port = self.outside.server_address[1]
        answer = await self.exchange(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode(),
                                     b"GET / HTTP/1.0\r\nHost: x\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 200"), answer[:100])
        self.assertIn(b"Hello from the internet", answer)

    async def test_a_tunnel_to_the_servers_network_is_refused(self):
        port = self.inside.server_address[1]
        answer = await self.exchange(f"CONNECT 127.0.0.2:{port} HTTP/1.1\r\n\r\n".encode())
        self.assertTrue(answer.startswith(b"HTTP/1.1 403"), answer[:100])
        self.assertEqual(self.inside.hits, [])

    async def test_a_request_is_passed_on_with_its_body(self):
        port = self.outside.server_address[1]
        answer = await self.exchange(
            f"POST http://127.0.0.1:{port}/session HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            f"Proxy-Connection: keep-alive\r\nContent-Length: 8\r\n\r\nuser=ana".encode())
        self.assertTrue(answer.startswith(b"HTTP/1.0 302"), answer[:100])
        self.assertIn(b"who=ana", answer)
        self.assertEqual(self.outside.hits, ["127.0.0.1 POST /session user=ana"])

    async def test_a_request_to_the_servers_network_is_refused(self):
        port = self.inside.server_address[1]
        answer = await self.exchange(f"GET http://127.0.0.2:{port}/ HTTP/1.1\r\nHost: 127.0.0.2\r\n\r\n".encode())
        self.assertTrue(answer.startswith(b"HTTP/1.1 403"), answer[:100])
        self.assertEqual(self.inside.hits, [])


if __name__ == "__main__":
    unittest.main()
