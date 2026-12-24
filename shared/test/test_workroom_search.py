"""
Search in the Work Room (documents/design/dashboard-2.1.md, "Search in the Work Room"):
the agents of the welcome page, filtered in the browser, and the user's sessions with
an agent, whose messages GET /dashboard/api/workroom/sessions/search searches.
"""

import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

import auth_server
from server import auth
from shared.test.test_cross_workspace import (
    A, A_ROOT, ALICE, B_ROOT, _platform_admin, _signed_in, _TwoWorkspaces,
)
from shared.utils.models import AgentConfig, LangGraphEvent, LangGraphSession

SEARCH = "/dashboard/api/workroom/sessions/search"


class TestWorkRoomSearch(_TwoWorkspaces):

    def _add_session(self, session_id: str, user_id: str, texts, app_name: str = A_ROOT, at: float = 0.0):
        session = self.Session()
        session.add(LangGraphSession(id=session_id, app_name=app_name, user_id=user_id))
        for n, text in enumerate(texts):
            session.add(LangGraphEvent(id=f"{session_id}-{n}", session_id=session_id, author="user",
                                       content=json.dumps({"role": "user", "parts": [{"text": text}]}),
                                       timestamp=(at or datetime.now(timezone.utc).timestamp()) + n))
        session.commit()
        session.close()

    def _search(self, q: str, agent: str = A_ROOT):
        return self.client.get(SEARCH, headers=_platform_admin(A), params={"agent": agent, "q": q})

    def test_the_messages_of_the_caller_s_sessions(self):
        me = auth.AUTH_USERNAME
        self._add_session("mine-1", me, ["Kako da čuvam ključeve?", "A gde je backup?"], at=1000.0)
        self._add_session("mine-2", me, ["Nothing about that here"], at=2000.0)
        self._add_session("theirs", "someone-else", ["Kako da čuvam ključeve?"])
        self._add_session("other-app", me, ["Kako da čuvam ključeve?"], app_name="ws_a_sub")

        response = self._search("ČUVAM ključeve")
        self.assertEqual(response.status_code, 200, response.text)
        sessions = response.json()["sessions"]
        # Every word, in any case, with the letters JSON stores escaped; only the
        # caller's sessions, and only with the agent named
        self.assertEqual([s["id"] for s in sessions], ["mine-1"])
        self.assertIn("čuvam ključeve", sessions[0]["snippet"])
        self.assertTrue(sessions[0]["updated_at"].startswith("1970-01-01T00:16"))

        self.assertEqual([s["id"] for s in self._search("backup gde").json()["sessions"]], ["mine-1"])
        self.assertEqual(self._search("nowhere to be found").json()["sessions"], [])

    def test_a_member_searches_their_own_sessions(self):
        self._add_session("alices", ALICE, ["Where are the keys?"])
        self._add_session("admins", auth.AUTH_USERNAME, ["Where are the keys?"])
        alice = TestClient(auth_server.app, cookies=_signed_in(ALICE))

        def search(agent: str):
            return alice.get(SEARCH, params={"agent": agent, "q": "keys"})

        response = search(A_ROOT)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([s["id"] for s in response.json()["sessions"]], ["alices"])
        self.assertEqual(search(B_ROOT).status_code, 404)
        # An agent whose roles they don't hold is not found, as in the Work Room
        session = self.Session()
        session.query(AgentConfig).filter_by(name=A_ROOT).update({"allowed_for_roles": '["auditor"]'})
        session.commit()
        session.close()
        self.assertEqual(search(A_ROOT).status_code, 404)

    def test_nobody_signed_in_is_refused(self):
        response = TestClient(auth_server.app, follow_redirects=False).get(SEARCH, params={"agent": A_ROOT, "q": "x"})
        self.assertNotEqual(response.status_code, 200)

    def test_another_workspace_s_agent_is_a_404(self):
        self.assertEqual(self._search("x", agent=B_ROOT).status_code, 404)

    def test_the_query_is_bounded(self):
        self.assertEqual(self._search("").status_code, 422)
        self.assertEqual(self._search("x" * 201).status_code, 422)

    def test_a_found_session_has_its_title(self):
        self._add_session("named", auth.AUTH_USERNAME, ["Where are the keys?"])
        self._title("named", "Lost keys")
        with patch.dict(os.environ, {"AGENT_FRAMEWORK": "langgraph"}):
            self.assertEqual([s["title"] for s in self._search("keys").json()["sessions"]], ["Lost keys"])

    def _title(self, session_id: str, title: str):
        session = self.Session()
        session.query(LangGraphSession).filter_by(id=session_id).update(
            {"state": json.dumps({"_title": title, "notes": "x" * 1000})})
        session.commit()
        session.close()

    def test_the_pages_have_their_search_boxes(self):
        welcome = self.client.get("/dashboard/workroom", headers=_platform_admin(A)).text
        self.assertIn('id="wrAgentSearch"', welcome)
        self.assertRegex(welcome, rf'class="wr-agent-card"\s+data-search="[^"]*{A_ROOT}')
        chat = self.client.get(f"/dashboard/workroom?agent={A_ROOT}", headers=_platform_admin(A)).text
        self.assertIn('id="workroomSessionSearch"', chat)

    def test_only_an_earlier_conversation_waits_at_the_bottom(self):
        # A new one has its greeting and message field in the middle
        for query, waits in (("", False), ("&session=s1", True)):
            page = self.client.get(f"/dashboard/workroom?agent={A_ROOT}{query}", headers=_platform_admin(A)).text
            self.assertEqual('class="wr-chat-root wr-restoring"' in page, waits)


class TestWorkRoomSessions(_TwoWorkspaces):
    """The sidebar's list: GET /dashboard/api/workroom/sessions, a page at a time."""

    LIST = "/dashboard/api/workroom/sessions"

    def setUp(self):
        super().setUp()
        self.engine = create_engine("sqlite://", poolclass=StaticPool,
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        patcher = patch.object(auth_server.dashboard_server, "_adk_session_engine", return_value=self.engine)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _adk_sessions(self, *rows):
        with self.engine.begin() as conn:
            conn.execute(text("CREATE TABLE IF NOT EXISTS sessions (app_name TEXT, user_id TEXT, id TEXT, "
                              "state TEXT, create_time DATETIME, update_time DATETIME)"))
            for app, user, session_id, title, minute in rows:
                state = {"notes": "x" * 1000, **({"_title": title} if title else {})}
                conn.execute(text("INSERT INTO sessions VALUES (:a, :u, :s, :st, NULL, :t)"),
                             {"a": app, "u": user, "s": session_id, "st": json.dumps(state),
                              "t": f"2026-12-05 10:{minute:02d}:00.000000"})

    def _list(self, agent: str = A_ROOT, **params):
        return self.client.get(self.LIST, headers=_platform_admin(A), params={"agent": agent, **params})

    def test_a_page_of_the_caller_s_sessions_by_title(self):
        me = auth.AUTH_USERNAME
        self._adk_sessions(*[(A_ROOT, me, f"s{n:02d}", f"Talk {n}" if n else "", n) for n in range(25)],
                           (A_ROOT, "someone-else", "theirs", "Theirs", 59), ("ws_a_sub", me, "other", "Other", 59))
        response = self._list()
        self.assertEqual(response.status_code, 200, response.text)
        first = response.json()
        self.assertEqual(first["total"], 25)
        self.assertEqual([s["id"] for s in first["sessions"]], [f"s{n:02d}" for n in range(24, 4, -1)])
        # Nothing of the state but the title
        self.assertEqual(first["sessions"][0],
                         {"id": "s24", "title": "Talk 24", "updated_at": "2026-12-05T10:24:00+00:00"})
        rest = self._list(offset=20).json()["sessions"]
        self.assertEqual([(s["id"], s["title"]) for s in rest][-2:], [("s01", "Talk 1"), ("s00", "")])
        self.assertEqual(len(rest), 5)

    def test_the_titles_that_hold_every_word(self):
        me = auth.AUTH_USERNAME
        self._adk_sessions((A_ROOT, me, "s1", "Čuvanje ključeva", 1), (A_ROOT, me, "s2", "Keys", 2),
                           (A_ROOT, me, "s3", "Gde su ključevi, čuvanje", 3))
        found = self._list(q="ČUVANJE ključev", limit=1).json()
        self.assertEqual(([s["id"] for s in found["sessions"]], found["total"]), (["s3"], 2))
        self.assertEqual([s["id"] for s in self._list(q="čuvanje", offset=1).json()["sessions"]], ["s1"])

    def test_before_the_first_session(self):
        # ADK makes its tables with it
        self.assertEqual(self._list().json(), {"sessions": [], "total": 0})

    def test_the_langgraph_runtime_s_own_sessions(self):
        self._adk_sessions((A_ROOT, auth.AUTH_USERNAME, "adk", "Of ADK", 1))
        session = self.Session()
        session.add(LangGraphSession(id="lg", app_name=A_ROOT, user_id=auth.AUTH_USERNAME,
                                     state=json.dumps({"_title": "Of LangGraph"})))
        session.add(LangGraphSession(id="bare", app_name=A_ROOT, user_id=auth.AUTH_USERNAME))
        session.commit()
        session.close()
        with patch.dict(os.environ, {"AGENT_FRAMEWORK": "langgraph"}):
            listed = {s["id"]: s["title"] for s in self._list().json()["sessions"]}
        self.assertEqual(listed, {"lg": "Of LangGraph", "bare": ""})
        self.assertEqual([s["id"] for s in self._list().json()["sessions"]], ["adk"])

    def test_who_may_list(self):
        self._adk_sessions((A_ROOT, ALICE, "alices", "Hers", 1), (A_ROOT, auth.AUTH_USERNAME, "admins", "His", 2))
        alice = TestClient(auth_server.app, cookies=_signed_in(ALICE))
        self.assertEqual([s["id"] for s in alice.get(self.LIST, params={"agent": A_ROOT}).json()["sessions"]],
                         ["alices"])
        self.assertEqual(alice.get(self.LIST, params={"agent": B_ROOT}).status_code, 404)
        self.assertEqual(self._list(B_ROOT).status_code, 404)
        session = self.Session()
        session.query(AgentConfig).filter_by(name=A_ROOT).update({"allowed_for_roles": '["auditor"]'})
        session.commit()
        session.close()
        self.assertEqual(alice.get(self.LIST, params={"agent": A_ROOT}).status_code, 404)

    def test_the_page_is_bounded(self):
        self.assertEqual(self._list(limit=201).status_code, 422)
        self.assertEqual(self._list(offset=-1).status_code, 422)


if __name__ == "__main__":
    unittest.main()
