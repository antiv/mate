"""
The proxy the browser tool's Chromium sends all of its traffic through.

A Playwright route sees a request's first URL only: Chromium follows a redirect, opens
a WebSocket and resolves the host again on its own, past it. So the browser is launched
with this proxy and no bypass (not even loopback): every connection Chromium makes, each
redirect hop, WebSocket and service worker's fetch included, comes here as a CONNECT or
an absolute-form request. The host is resolved here once (outbound.pinned_addresses),
refused when it is internal unless BROWSER_ALLOW_PRIVATE_NETWORK=true, and connected to
at the address that was checked, so a name whose address changes after the check
(DNS rebinding) isn't followed either. HTTPS stays end to end: a CONNECT is a tunnel,
and Chromium checks the certificate against the host's name.

It runs in a thread of its own with its own event loop, one for the process, and
listens on 127.0.0.1 only.
"""

import asyncio
import logging
import threading
from typing import List, Optional, Tuple
from urllib.parse import urlsplit

from ..outbound import AddressRefused, browser_private_network_allowed, pinned_addresses

logger = logging.getLogger(__name__)

_HEAD_TIMEOUT = 30
_CONNECT_TIMEOUT = 30
_CHUNK = 64 * 1024
# Headers meant for the proxy, or for the connection to it, not for the site
_PROXY_HEADERS = (b"proxy-connection", b"proxy-authorization", b"connection", b"keep-alive")

_lock = threading.Lock()
_url: Optional[str] = None


def proxy_url() -> str:
    """The proxy's address, http://127.0.0.1:port, starting it the first time."""
    global _url
    with _lock:
        if _url is None:
            ready = threading.Event()
            box: List[str] = []
            threading.Thread(target=_run, args=(ready, box), name="browser-proxy", daemon=True).start()
            if not ready.wait(10) or not box:
                raise RuntimeError("the browser's proxy did not start")
            _url = box[0]
        return _url


def _run(ready: threading.Event, box: List[str]) -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        server = loop.run_until_complete(asyncio.start_server(_serve, "127.0.0.1", 0))
    except Exception as e:
        logger.error("The browser's proxy did not start: %s", e)
        ready.set()
        return
    box.append(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}")
    ready.set()
    loop.run_forever()


def _host_port(authority: str, default: int) -> Tuple[str, int]:
    """host and port of 'host:port' or '[v6]:port'."""
    if authority.startswith("["):
        host, _, rest = authority[1:].partition("]")
        return host, int(rest[1:]) if rest.startswith(":") else default
    host, colon, port = authority.rpartition(":")
    return (host, int(port)) if colon else (authority, default)


def _request_head(method: str, target: str, version: str, headers: bytes) -> Tuple[str, int, bytes]:
    """An absolute-form request's host, port and head as the site gets it: in origin form,
    with the proxy's headers taken out, on a connection closed after the answer, since the
    next request on it may be for another host. A WebSocket's upgrade is left as it is."""
    url = urlsplit(target)
    if url.scheme != "http" or not url.hostname:
        raise ValueError(f"not a proxy request: {target[:200]}")
    path = (url.path or "/") + (f"?{url.query}" if url.query else "")
    lines = [line for line in headers.split(b"\r\n") if line]
    upgrade = any(line.split(b":", 1)[0].strip().lower() == b"upgrade" for line in lines)
    kept = [line for line in lines
            if upgrade and line.split(b":", 1)[0].strip().lower() == b"connection"
            or line.split(b":", 1)[0].strip().lower() not in _PROXY_HEADERS]
    if not upgrade:
        kept.append(b"Connection: close")
    head = f"{method} {path} {version}\r\n".encode("latin-1") + b"\r\n".join(kept) + b"\r\n\r\n"
    return url.hostname, url.port or 80, head


async def _refuse(writer: asyncio.StreamWriter, status: str, reason: str) -> None:
    body = f"Blocked by MATE: {reason}\n".encode()
    writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
                 f"Connection: close\r\n\r\n".encode() + body)
    try:
        await writer.drain()
    except Exception:
        pass  # Chromium has gone
    finally:
        writer.close()


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), _HEAD_TIMEOUT)
        line, _, headers = head[:-4].partition(b"\r\n")
        method, target, version = line.decode("latin-1").split(" ", 2)
        if method == "CONNECT":
            host, port = _host_port(target, 443)
            forward = b""
        else:
            host, port, forward = _request_head(method, target, version, headers)
    except Exception as e:
        logger.debug("Browser proxy: a request it can't read: %s", e)
        writer.close()
        return
    loop = asyncio.get_running_loop()
    try:
        addresses = await loop.run_in_executor(None, pinned_addresses, host, port,
                                               browser_private_network_allowed())
    except AddressRefused as e:
        logger.warning("Browser blocked %s:%s: %s", host[:200], port, e)
        await _refuse(writer, "403 Forbidden", str(e))
        return
    except Exception as e:
        await _refuse(writer, "502 Bad Gateway", f"{host} does not resolve: {e}")
        return
    upstream: Optional[Tuple[asyncio.StreamReader, asyncio.StreamWriter]] = None
    for address in addresses:
        try:
            upstream = await asyncio.wait_for(asyncio.open_connection(address, port), _CONNECT_TIMEOUT)
            break
        except (OSError, asyncio.TimeoutError):
            continue
    if upstream is None:
        await _refuse(writer, "502 Bad Gateway", f"{host}:{port} can't be reached")
        return
    site_reader, site_writer = upstream
    if method == "CONNECT":
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
    else:
        site_writer.write(forward)
    try:
        await asyncio.gather(_pipe(reader, site_writer), _pipe(site_reader, writer))
    finally:
        writer.close()
        site_writer.close()


async def _pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
    """Copy source to sink until it ends, then end the sink's side; close it on an error."""
    try:
        while True:
            data = await source.read(_CHUNK)
            if not data:
                break
            sink.write(data)
            await sink.drain()
        if sink.can_write_eof():
            sink.write_eof()
        else:
            sink.close()
    except Exception:
        sink.close()
