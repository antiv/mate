"""Conversations at the same time on SQLite, where ADK's sessions and MATE's own writes
share a file and an event loop (shared/utils/session_service.py)."""

import asyncio
import os
import sqlite3
import tempfile
import threading
import unittest

from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions
from google.adk.sessions.database_session_service import DatabaseSessionService
from sqlalchemy import event

from shared.utils.session_service import OwnLoopSessionService

APP, CONVERSATIONS, TURNS = "chess", 4, 10


class TestOwnLoopSessionService(unittest.IsolatedAsyncioTestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "mate.db")
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE usage (user TEXT)")
        db.close()

    def _service(self, kind: type = OwnLoopSessionService) -> DatabaseSessionService:
        service = kind(db_url=f"sqlite+aiosqlite:///{self.path}")
        self.addAsyncCleanup(service.close)
        return service

    def _log_usage(self, user: str) -> None:
        """A callback's write: on the event loop, through a connection of its own."""
        db = sqlite3.connect(self.path, timeout=1)
        try:
            with db:
                db.execute("INSERT INTO usage VALUES (?)", (user,))
        finally:
            db.close()

    async def _converse(self, service: DatabaseSessionService, user: str) -> None:
        session = await service.create_session(app_name=APP, user_id=user)
        for turn in range(TURNS):
            self._log_usage(user)
            await service.append_event(session, Event(
                author="user", actions=EventActions(state_delta={"turn": turn, "user:turn": turn})))
            await asyncio.sleep(0)

    async def test_conversations_at_the_same_time_all_finish(self) -> None:
        service = self._service()
        users = [f"u{n}" for n in range(CONVERSATIONS)]
        await asyncio.gather(*(self._converse(service, user) for user in users))
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM usage").fetchone()[0], CONVERSATIONS * TURNS)
        for user in users:
            listed = (await service.list_sessions(app_name=APP, user_id=user)).sessions
            stored = await service.get_session(app_name=APP, user_id=user, session_id=listed[0].id)
            self.assertEqual(len(stored.events), TURNS)
            self.assertEqual(stored.state["turn"], TURNS - 1)
            self.assertEqual(await service.get_user_state(app_name=APP, user_id=user), {"turn": TURNS - 1})

    async def _write_during_a_transaction(self, service: DatabaseSessionService) -> None:
        """MATE's write starts once ADK has the file's lock and before it commits."""
        await service.create_session(app_name=APP, user_id="first")  # makes the tables
        inside = threading.Event()
        event.listen(service.db_engine.sync_engine, "after_cursor_execute", lambda *_: inside.set())
        creating = asyncio.create_task(service.create_session(app_name=APP, user_id="second"))
        while not inside.is_set():
            await asyncio.sleep(0)
        try:
            self._log_usage("second")
        finally:
            await creating

    async def test_a_write_during_a_transaction_gets_the_lock(self) -> None:
        await self._write_during_a_transaction(self._service())

    async def test_adk_alone_still_locks(self) -> None:
        """When this fails, ADK no longer holds the lock across its awaits: the class can go."""
        with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
            await self._write_during_a_transaction(self._service(DatabaseSessionService))

    async def test_an_error_reaches_the_caller(self) -> None:
        service = self._service()
        session = await service.create_session(app_name=APP, user_id="u")
        await service.delete_session(app_name=APP, user_id="u", session_id=session.id)
        self.assertIsNone(await service.get_session(app_name=APP, user_id="u", session_id=session.id))
        with self.assertRaisesRegex(Exception, "not found"):
            await service.append_event(session, Event(author="user"))


if __name__ == "__main__":
    unittest.main()
