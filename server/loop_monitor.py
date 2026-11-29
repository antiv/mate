"""
How long the auth server's event loop is held, and by which requests.

Every request of the auth server, an agent's reply streaming to a client included, runs
on one event loop. Code that blocks it (a database query in an async route, a sync HTTP
call, scoring an eval) makes every other request wait, and a long enough wait is a 502
from the reverse proxy.

A task wakes every INTERVAL seconds; the time it wakes late is the loop's lag. A lag
over EVENT_LOOP_LAG_WARN_MS is logged with the requests in flight at the time, the
longest-running first: the one that blocked is among them, unless it was background
work. Every lag also goes to the Prometheus histogram mate_event_loop_lag_seconds.

EVENT_LOOP_LAG_WARN_MS=0 turns the warning off; the histogram stays.
"""

import asyncio
import itertools
import logging
import os
import time
from typing import Dict, Optional, Tuple

from prometheus_client import Histogram

logger = logging.getLogger(__name__)

INTERVAL = 0.1
LAG = Histogram("mate_event_loop_lag_seconds", "How late the auth server's event loop woke a 100 ms timer",
                buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30))

_in_flight: Dict[int, Tuple[str, str, float]] = {}
_ids = itertools.count()
_task: Optional[asyncio.Task] = None


def warn_ms() -> int:
    try:
        return max(0, int(os.getenv("EVENT_LOOP_LAG_WARN_MS", "250")))
    except ValueError:
        return 250


class LoopMonitorMiddleware:
    """Pure ASGI middleware: keeps the requests in flight, and starts the watcher with
    the first one (there is a running loop by then)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        _start()
        key = next(_ids)
        _in_flight[key] = (scope.get("method", "WS"), scope.get("path", ""), time.monotonic())
        try:
            await self.app(scope, receive, send)
        finally:
            _in_flight.pop(key, None)


def _start() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.get_running_loop().create_task(_watch())


def describe(now: float, limit: int = 5) -> str:
    """The requests in flight, longest-running first."""
    running = sorted(_in_flight.values(), key=lambda r: r[2])[:limit]
    return ", ".join(f"{method} {path} ({now - started:.1f}s)" for method, path, started in running) or "none"


async def _watch() -> None:
    while True:
        before = time.monotonic()
        await asyncio.sleep(INTERVAL)
        now = time.monotonic()
        lag = max(0.0, now - before - INTERVAL)
        LAG.observe(lag)
        limit = warn_ms()
        if limit and lag * 1000 >= limit:
            logger.warning("Event loop blocked for %d ms; requests in flight: %s", lag * 1000, describe(now))
