"""ADK's session service, safe on the SQLite file the rest of the agent server writes.

On SQLite, ADK takes the file's write lock when a write begins and gives the event loop
away several times before it commits. The callbacks, the usage log and the audit log write
to the same file synchronously, on that same event loop. One that starts in between waits
for the lock and keeps the loop from the transaction that holds it: the server stands
still until the busy timeout (30 seconds), and the write is lost.
"""

import asyncio
import threading
from typing import Any, Coroutine, Dict, Optional, TypeVar

from google.adk.events.event import Event
from google.adk.sessions.base_session_service import GetSessionConfig, ListSessionsResponse
from google.adk.sessions.database_session_service import DatabaseSessionService
from google.adk.sessions.session import Session

T = TypeVar("T")


class OwnLoopSessionService(DatabaseSessionService):
    """On SQLite, every database call runs on an event loop in a thread of its own, so a
    transaction finishes whatever the server's loop is doing. On other databases this is
    DatabaseSessionService: their locks are on rows that only ADK writes in a run."""

    def __init__(self, db_url: str, **kwargs: Any) -> None:
        super().__init__(db_url=db_url, **kwargs)
        self._own_loop: Optional[asyncio.AbstractEventLoop] = None
        if self.db_engine.dialect.name == "sqlite":
            self._own_loop = asyncio.new_event_loop()
            threading.Thread(target=self._own_loop.run_forever, name="sqlite-sessions", daemon=True).start()

    async def _run(self, call: Coroutine[Any, Any, T]) -> T:
        """Awaits a database call where it belongs. Everything that uses db_engine goes
        through here, as a transaction on the server's loop would bring the lock back."""
        if self._own_loop is None or asyncio.get_running_loop() is self._own_loop:
            return await call
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(call, self._own_loop))

    async def create_session(self, *, app_name: str, user_id: str, state: Optional[Dict[str, Any]] = None,
                             session_id: Optional[str] = None) -> Session:
        return await self._run(super().create_session(
            app_name=app_name, user_id=user_id, state=state, session_id=session_id))

    async def get_session(self, *, app_name: str, user_id: str, session_id: str,
                          config: Optional[GetSessionConfig] = None) -> Optional[Session]:
        return await self._run(super().get_session(
            app_name=app_name, user_id=user_id, session_id=session_id, config=config))

    async def list_sessions(self, *, app_name: str, user_id: Optional[str] = None) -> ListSessionsResponse:
        return await self._run(super().list_sessions(app_name=app_name, user_id=user_id))

    async def delete_session(self, *, app_name: str, user_id: str, session_id: str) -> None:
        await self._run(super().delete_session(app_name=app_name, user_id=user_id, session_id=session_id))

    async def get_user_state(self, *, app_name: str, user_id: str) -> Dict[str, Any]:
        return await self._run(super().get_user_state(app_name=app_name, user_id=user_id))

    async def append_event(self, session: Session, event: Event) -> Event:
        call = super().append_event(session, event)
        if self._own_loop is None or asyncio.get_running_loop() is self._own_loop:
            return await call
        # Waits without giving the server's loop away: the call changes `session`, which
        # the run's other agents read on that loop. It is one short transaction.
        return asyncio.run_coroutine_threadsafe(call, self._own_loop).result()

    async def close(self) -> None:
        await self._run(super().close())
