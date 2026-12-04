"""
A2A (agent-to-agent) routes for every agent on the ADK runtime.

Each agent gets a JSON-RPC endpoint at /a2a/{agent} and its card at
/a2a/{agent}/.well-known/agent-card.json. The card and the routes are built
through google.adk.a2a._compat, which supports both a2a-sdk 0.3.x and 1.x: on
1.x the routes also accept the 0.3 method names (message/send, tasks/get, ...),
which existing callers send.
"""

import json
import logging
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional

logger = logging.getLogger(__name__)

# The address the default card names. Callers reach the agent through the auth
# server, which forwards /a2a/* to the agent server.
DEFAULT_BASE_URL = "http://localhost:8000"


def default_card_data(app_name: str, base_url: str = DEFAULT_BASE_URL) -> Dict[str, Any]:
    """The card of an agent without an agents/<name>/agent.json, in the 0.3 JSON form.

    parse_agent_card turns the 0.3 form into a 1.x card (url → supportedInterfaces)
    on 1.x, so the same dict, and the agent.json files written for 0.3, serve both.
    """
    return {
        "name": app_name,
        "description": f"A2A-enabled {app_name} agent",
        "version": "1.0.0",
        "url": f"{base_url.rstrip('/')}/a2a/{app_name}",
        "protocolVersion": "0.3.0",
        "preferredTransport": "JSONRPC",
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "stateTransitionHistory": True,
        },
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": "general",
                "name": "general",
                "description": f"General capabilities of {app_name}",
                "tags": ["general", "a2a"],
            }
        ],
    }


def card_data_for(app_name: str, agents_dir: Optional[Path]) -> Dict[str, Any]:
    """The default card, with agents/<name>/agent.json merged over it when there is one."""
    data = default_card_data(app_name)
    if agents_dir is not None:
        path = Path(agents_dir) / app_name / "agent.json"
        if path.is_file():
            try:
                with path.open("r", encoding="utf-8") as f:
                    data.update(json.load(f))
            except Exception as e:
                logger.warning("A2A: could not read %s: %s", path, e)
    return data


# The caller the auth server's proxy authenticated, for a non-admin (server/proxy_routes.py).
# The proxy drops it from what clients send; the agent server is reached only from inside.
A2A_USER_HEADER = "x-mate-a2a-user"


class CallerAsA2AUser:
    """ASGI middleware: an /a2a/ request carrying A2A_USER_HEADER runs as that user.

    a2a-sdk passes scope["user"] to the agent executor, and ADK runs the agent as its
    name; without it ADK makes the user A2A_USER_<context id>, an id the client picks.
    A request without the header (an admin's) keeps that."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not scope.get("path", "").startswith("/a2a/"):
            await self.app(scope, receive, send)
            return
        from . import run_surface
        for name, value in scope.get("headers", []):
            header = name.decode("latin-1").lower()
            if header == A2A_USER_HEADER:
                from starlette.authentication import SimpleUser
                scope = {**scope, "user": SimpleUser(value.decode("utf-8", "replace"))}
        # The run started by this request, and the tasks it creates, see the surface
        token = run_surface.set_surface("a2a")
        try:
            await self.app(scope, receive, send)
        finally:
            run_surface.reset(token)


class TaskRecordingExecutor:
    """Wraps an A2A agent executor: the run it starts knows the A2A task it serves
    (run_surface.current_task), so an approval request it records names the task the
    inbox's decision resumes (approval_resume)."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def execute(self, context: Any, event_queue: Any) -> None:
        from . import run_surface
        token = run_surface.set_task(context.task_id)
        try:
            await self.inner.execute(context, event_queue)
        finally:
            run_surface.reset_task(token)

    async def cancel(self, context: Any, event_queue: Any) -> None:
        await self.inner.cancel(context, event_queue)


def register_a2a_routes(app: Any, app_names: Iterable[str],
                        executor_factory: Callable[[str], Any],
                        agents_dir: Optional[Path] = None) -> int:
    """Mount /a2a/{name} and its card for each agent. Returns how many were mounted.

    ``executor_factory(name)`` returns the agent's A2A executor. An agent whose
    card or routes cannot be built is skipped and logged; the others still mount.
    Raises ImportError when the A2A dependencies are missing.
    """
    from a2a.server.tasks import InMemoryTaskStore
    from google.adk.a2a import _compat

    app.add_middleware(CallerAsA2AUser)
    mounted = 0
    for app_name in app_names:
        try:
            card = _compat.parse_agent_card(card_data_for(app_name, agents_dir))
            _compat.attach_a2a_routes_to_app(
                app,
                agent_card=card,
                agent_executor=TaskRecordingExecutor(executor_factory(app_name)),
                # One store per agent: the proxy checks the caller against the agent
                # in the path, so tasks/get on /a2a/<agent> must find only its tasks
                task_store=InMemoryTaskStore(),
                prefix=f"/a2a/{app_name}",
            )
            mounted += 1
        except Exception as e:
            logger.error("A2A: could not set up agent %s: %s", app_name, e)
    return mounted
