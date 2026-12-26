"""
Requests the server makes to a URL a workspace configured: an alert rule's or a
trigger's webhook, an agent's MCP server or model endpoint.

The server makes them from inside, where the agent server (port 8001, no
authentication), the database and cloud metadata are reachable. An installation's
own configuration may point there (a local Ollama, an MCP server next to MATE), so
the default workspace is left as it is. A URL of another workspace that resolves to
a private, loopback, link-local or reserved address is refused, unless
OUTBOUND_ALLOW_PRIVATE_NETWORK=true says otherwise.

The host is resolved when the check runs, not when the request is made, so a name
whose address changes in between is not caught (DNS rebinding). A knowledge source's
requests don't have that gap: pinned_http_client() (a site's crawl) and
pinned_connections() (boto3, for S3) resolve the host when they connect, check every
address, and connect to those addresses.

A model endpoint is called by LiteLLM, whose HTTP clients follow redirects: a public
base URL could answer 307 to an internal one. guard_model_client() wraps the model's
completion calls so that, while one runs, every httpx and httpx2 request is checked the same way
and no redirect is followed (_install_guard).
"""

import asyncio
import ipaddress
import logging
import os
import socket
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

import httpcore
import httpcore2
import httpx
import httpx2

from .models import DEFAULT_WORKSPACE_ID

logger = logging.getLogger(__name__)

# The OpenAI SDK is on httpx2 from its version 3, litellm and others still on httpx.
HTTP_LIBRARIES: Tuple[Any, ...] = (httpx, httpx2)


def private_network_allowed() -> bool:
    """True when OUTBOUND_ALLOW_PRIVATE_NETWORK lets every workspace reach private addresses."""
    return os.getenv("OUTBOUND_ALLOW_PRIVATE_NETWORK", "false").lower() in ("true", "1", "yes")


def browser_private_network_allowed() -> bool:
    """True when BROWSER_ALLOW_PRIVATE_NETWORK lets the server's browser (the browser tool,
    a knowledge site's crawl) reach private addresses."""
    return os.getenv("BROWSER_ALLOW_PRIVATE_NETWORK", "false").lower() in ("true", "1", "yes")


def internal_allowed(workspace_id: Optional[int]) -> bool:
    """Whether the workspace's requests may reach the server's own network: the default
    workspace's, or every workspace's with OUTBOUND_ALLOW_PRIVATE_NETWORK=true."""
    return private_network_allowed() or workspace_id == DEFAULT_WORKSPACE_ID


def is_internal_address(ip: str) -> bool:
    """True for a private, loopback, link-local, reserved, multicast or unspecified
    address: the server's own network. Also used by the browser and image tools."""
    addr = ipaddress.ip_address(ip.split("%", 1)[0])
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    return (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved
            or addr.is_multicast or addr.is_unspecified)


def internal_address(url: str) -> Optional[str]:
    """Why the URL reaches the server's own network, or None when it doesn't. A host
    that doesn't resolve is None: the request fails on its own."""
    host = urlparse(url).hostname
    if not host:
        return "no host"
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return None
    for info in infos:
        if is_internal_address(info[4][0]):
            return f"{host} resolves to an internal address"
    return None


def workspace_of_run(agent_name: Optional[str], project_id: Optional[int]) -> Optional[int]:
    """The workspace an agent runs in: its project's, else its own; the default one for
    an agent with no config. None when the database can't say, or the project doesn't
    exist, which every caller refuses. Also platform_only.may_use's rule."""
    from .database_client import get_database_client
    from .workspaces import agent_workspace, workspace_of_project
    try:
        session = get_database_client().get_session()
        if not session:
            return None
        try:
            if project_id is not None:
                return workspace_of_project(session, project_id)
            return (agent_workspace(session, agent_name) if agent_name else None) or DEFAULT_WORKSPACE_ID
        finally:
            session.close()
    except Exception as e:
        logger.error("No workspace for %s / project %s: %s", agent_name, project_id, e)
        return None


def outbound_refusal(url: str, *, workspace_id: Optional[int] = None,
                     agent_name: Optional[str] = None,
                     project_id: Optional[int] = None) -> Optional[str]:
    """Why the server may not send to this URL for that workspace (given, or looked up
    from the project or agent), or None when it may."""
    if private_network_allowed():
        return None
    if workspace_id is None:
        workspace_id = workspace_of_run(agent_name, project_id)
    if workspace_id == DEFAULT_WORKSPACE_ID:
        return None
    reason = internal_address(url)
    if reason:
        logger.warning("Outbound request to %s refused for workspace %s: %s",
                       url[:200], workspace_id, reason)
    return reason


class AddressRefused(OSError):
    """A connection refused because its host resolves to an internal address."""


def pinned_addresses(host: str, port: int, allow_internal: bool) -> List[str]:
    """The addresses to connect to for host, resolved once, here. Unless allow_internal,
    AddressRefused when any of them is internal, as internal_address() refuses."""
    addresses: List[str] = []
    for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        address = str(info[4][0])
        if not allow_internal and is_internal_address(address):
            logger.warning("Connection to %s:%s refused: it resolves to an internal address", host[:200], port)
            raise AddressRefused(f"{host} resolves to an internal address")
        if address not in addresses:
            addresses.append(address)
    return addresses


class _PinnedBackend(httpcore.NetworkBackend):
    """httpcore's connections, made to the addresses pinned_addresses() checked. TLS still
    verifies the certificate against the host's name: httpcore passes it, not the address."""

    def __init__(self, allow_internal: bool):
        self._allow_internal = allow_internal
        self._backend = httpcore.SyncBackend()

    def connect_tcp(self, host: str, port: int, timeout: Optional[float] = None,
                    local_address: Optional[str] = None, socket_options: Any = None) -> httpcore.NetworkStream:
        try:
            addresses = pinned_addresses(host, port, self._allow_internal)
        except socket.gaierror as e:
            raise httpcore.ConnectError(str(e)) from e
        error: Optional[Exception] = None
        for address in addresses:
            try:
                return self._backend.connect_tcp(address, port, timeout, local_address, socket_options)
            except httpcore.ConnectError as e:
                error = e
        raise error or httpcore.ConnectError(f"{host} has no address")

    def connect_unix_socket(self, path: str, timeout: Optional[float] = None,
                            socket_options: Any = None) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("no unix sockets")

    def sleep(self, seconds: float) -> None:
        self._backend.sleep(seconds)


def pinned_http_client(allow_internal: bool, timeout: float) -> httpx.Client:
    """An httpx client that connects only to addresses it checked (pinned_addresses), follows
    no redirect and ignores the environment's proxies."""
    transport = httpx.HTTPTransport()
    transport._pool = httpcore.ConnectionPool(ssl_context=httpx.create_ssl_context(),
                                              network_backend=_PinnedBackend(allow_internal))
    return httpx.Client(transport=transport, follow_redirects=False, trust_env=False, timeout=timeout)


class _AsyncPinnedBackend(httpcore2.AsyncNetworkBackend):
    """_PinnedBackend for httpx2's async client."""

    def __init__(self, allow_internal: bool):
        self._allow_internal = allow_internal
        self._backend = httpcore2.AnyIOBackend()

    async def connect_tcp(self, host: str, port: int, timeout: Optional[float] = None,
                          local_address: Optional[str] = None,
                          socket_options: Any = None) -> httpcore2.AsyncNetworkStream:
        try:
            addresses = await asyncio.wait_for(
                asyncio.to_thread(pinned_addresses, host, port, self._allow_internal), timeout)
        except socket.gaierror as e:
            raise httpcore2.ConnectError(str(e)) from e
        except asyncio.TimeoutError as e:
            raise httpcore2.ConnectTimeout(f"{host} didn't resolve in time") from e
        error: Optional[Exception] = None
        for address in addresses:
            try:
                return await self._backend.connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore2.ConnectError, httpcore2.ConnectTimeout) as e:
                error = e
        raise error or httpcore2.ConnectError(f"{host} has no address")

    async def connect_unix_socket(self, path: str, timeout: Optional[float] = None,
                                  socket_options: Any = None) -> httpcore2.AsyncNetworkStream:
        raise httpcore2.ConnectError("no unix sockets")

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def pinned_async_client(allow_internal: bool, timeout: float = 30) -> httpx2.AsyncClient:
    """pinned_http_client() for async code on httpx2, such as the MCP SDK's OAuth
    (OAuthApp's http_client_factory), whose servers choose the addresses it asks."""
    transport = httpx2.AsyncHTTPTransport(trust_env=False)
    transport._pool = httpcore2.AsyncConnectionPool(ssl_context=httpx2.create_ssl_context(),
                                                    network_backend=_AsyncPinnedBackend(allow_internal))
    return httpx2.AsyncClient(transport=transport, follow_redirects=False, trust_env=False, timeout=timeout)


# Whether urllib3's connections in this context are pinned, and to what: None when they aren't
_PINNED: ContextVar[Optional[bool]] = ContextVar("mate_outbound_pinned", default=None)
_pin_installed = False


def _install_pin() -> None:
    """Make urllib3's create_connection (boto3's connections go through it) connect to the
    addresses pinned_addresses() checked, while pinned_connections() is open. Other
    connections are untouched."""
    global _pin_installed
    if _pin_installed:
        return
    _pin_installed = True
    import urllib3.util.connection as connection
    create_connection = connection.create_connection

    def pinned(address: Tuple[str, int], *args: Any, **kwargs: Any) -> Any:
        allow_internal = _PINNED.get()
        if allow_internal is None:
            return create_connection(address, *args, **kwargs)
        host, port = address
        error: Optional[OSError] = None
        for ip in pinned_addresses(host, port, allow_internal):
            try:
                return create_connection((ip, port), *args, **kwargs)
            except OSError as e:
                error = e
        raise error or OSError(f"{host} has no address")

    connection.create_connection = pinned


@contextmanager
def pinned_connections(allow_internal: bool) -> Iterator[None]:
    """While open, the urllib3 connections made in this context (boto3's) connect only to
    addresses pinned_addresses() checked."""
    _install_pin()
    token = _PINNED.set(allow_internal)
    try:
        yield
    finally:
        _PINNED.reset(token)


# The workspace whose model call is running in this context, when it is guarded
_GUARDED: ContextVar[Optional[int]] = ContextVar("mate_outbound_guarded", default=None)
_guard_installed = False


def _guard_library(library: Any) -> None:
    """Guard the send() of one HTTP library: httpx, or httpx2, its successor."""
    sync_send, async_send = library.Client.send, library.AsyncClient.send

    def _refused(request: Any, reason: str) -> Exception:
        logger.warning("Model request to %s refused for workspace %s: %s",
                       str(request.url)[:200], _GUARDED.get(), reason)
        return library.ConnectError(f"model endpoint refused: {reason}", request=request)

    def send(self: Any, request: Any, **kwargs: Any) -> Any:
        if _GUARDED.get() is not None:
            reason = internal_address(str(request.url))
            if reason:
                raise _refused(request, reason)
            kwargs["follow_redirects"] = False
        return sync_send(self, request, **kwargs)

    async def asend(self: Any, request: Any, **kwargs: Any) -> Any:
        if _GUARDED.get() is not None:
            reason = await asyncio.to_thread(internal_address, str(request.url))
            if reason:
                raise _refused(request, reason)
            kwargs["follow_redirects"] = False
        return await async_send(self, request, **kwargs)

    library.Client.send = send
    library.AsyncClient.send = asend


def _install_guard() -> None:
    """Make httpx's and httpx2's send() refuse an internal address and follow no redirect
    while a guarded model call runs. Every request of LiteLLM and the OpenAI SDK, and each
    redirect LiteLLM follows by hand, goes through one of them. Other requests are
    untouched. shared/test/test_outbound_guard.py checks it with the clients themselves."""
    global _guard_installed
    if _guard_installed:
        return
    _guard_installed = True
    for library in HTTP_LIBRARIES:
        _guard_library(library)


class _GuardedStream:
    """A streamed answer whose chunks are read guarded too: some providers (gemini and
    vertex_ai through LiteLLM, codestral, predibase) send the request only when the
    first chunk is read, after acompletion() has returned."""

    def __init__(self, inner: Any, workspace_id: int):
        self._inner = inner
        self._workspace_id = workspace_id

    def __aiter__(self) -> "_GuardedStream":
        return self

    async def __anext__(self) -> Any:
        token = _GUARDED.set(self._workspace_id)
        try:
            return await self._inner.__anext__()
        finally:
            _GUARDED.reset(token)

    def __iter__(self) -> "_GuardedStream":
        return self

    def __next__(self) -> Any:
        token = _GUARDED.set(self._workspace_id)
        try:
            return next(self._inner)
        finally:
            _GUARDED.reset(token)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _guarded_stream(result: Any, workspace_id: int) -> Any:
    """The result, its chunks read guarded when it is a stream."""
    if hasattr(result, "__anext__") or hasattr(result, "__next__"):
        return _GuardedStream(result, workspace_id)
    return result


class GuardedCompletions:
    """An object with completion() and acompletion() (ADK's LiteLLMClient, or the
    litellm module ChatLiteLLM calls), whose calls run guarded."""

    def __init__(self, inner: Any, workspace_id: int):
        self._inner = inner
        self._workspace_id = workspace_id

    def completion(self, *args: Any, **kwargs: Any) -> Any:
        token = _GUARDED.set(self._workspace_id)
        try:
            return _guarded_stream(self._inner.completion(*args, **kwargs), self._workspace_id)
        finally:
            _GUARDED.reset(token)

    async def acompletion(self, *args: Any, **kwargs: Any) -> Any:
        token = _GUARDED.set(self._workspace_id)
        try:
            return _guarded_stream(await self._inner.acompletion(*args, **kwargs), self._workspace_id)
        finally:
            _GUARDED.reset(token)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def guard_model_client(model: Any, attribute: str, base_url: Optional[str],
                       agent_name: Optional[str], project_id: Optional[int]) -> Any:
    """The model, with its completion client (`attribute`) guarded when it is sent to
    a base URL of an agent outside the default workspace. A provider's own endpoint,
    with no base URL configured, is the installation's and stays as it is."""
    if not base_url or private_network_allowed() or (not agent_name and project_id is None):
        return model
    workspace_id = workspace_of_run(agent_name, project_id)
    if workspace_id == DEFAULT_WORKSPACE_ID:
        return model
    _install_guard()
    # 0 when the database couldn't say: guarded all the same
    guarded = GuardedCompletions(getattr(model, attribute), workspace_id or 0)
    object.__setattr__(model, attribute, guarded)
    return model
