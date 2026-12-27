#!/usr/bin/env python3
"""
The operator inbox (#587, step 2): server/handoff_routes.py and the inbox half of
shared/utils/handoff.py.

Who operates (an admin of the workspace, a member through
tool_config.handoff.operators, never in their own conversation), Take (the first
operator wins), Answer (written to the session through the agent server, audited
without its text), Hand back, and the page.
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi.testclient import TestClient

from shared.test.test_cross_workspace import (A, A_ROOT, ALICE, B, B_ROOT, _platform_admin, _signed_in,
                                              _TwoWorkspaces)
from shared.utils import handoff
from shared.utils.models import AgentConfig, AuditLog, Handoff, User

API = "/dashboard/api/handoffs"


class _Inbox(_TwoWorkspaces):

    def setUp(self) -> None:
        super().setUp()
        self.ids = {**self.ids, **{
            "of_a": self._handoff(A_ROOT, A, "someone"),
            "alices_own": self._handoff(A_ROOT, A, ALICE),
            "of_b": self._handoff(B_ROOT, B, "someone"),
        }}
        self._settings({"operators": ["developer"], "team_name": "Help desk"})
        self.alice = TestClient(__import__("auth_server").app, cookies=_signed_in(ALICE))
        self.admin = TestClient(__import__("auth_server").app, headers=_platform_admin(A))

    def _handoff(self, agent: str, workspace_id: int, user_id: str, status: str = handoff.WAITING) -> int:
        session = self.Session()
        session_id = f"s-{agent}-{user_id}"
        row = Handoff(status=status, workspace_id=workspace_id, agent_name=agent, app_name=agent,
                      user_id=user_id, session_id=session_id,
                      open_session=handoff.open_key(agent, user_id, session_id) if status in handoff.OPEN else None, reason="tool",
                      started_at=datetime.now(timezone.utc).replace(tzinfo=None))
        session.add(row)
        session.commit()
        row_id = row.id
        session.close()
        return row_id

    def _settings(self, settings: Any) -> None:
        session = self.Session()
        session.query(AgentConfig).filter_by(name=A_ROOT).update(
            {"tool_config": json.dumps({"handoff": settings})})
        session.commit()
        session.close()

    def _row(self, name: str) -> Handoff:
        session = self.Session()
        try:
            return session.get(Handoff, self.ids[name])
        finally:
            session.close()

    def _visible(self, user_id: str, workspace_id: int, is_admin: bool) -> List[int]:
        session = self.Session()
        try:
            filters = handoff.operator_filters(session, workspace_id, user_id, is_admin)
            if filters is None:
                return []
            return sorted(r.id for r in session.query(Handoff).filter(*filters))
        finally:
            session.close()


class TestWhoOperates(_Inbox):

    def test_a_member_operates_their_role_s_agents_and_never_their_own_conversation(self) -> None:
        self.assertEqual(self._visible(ALICE, A, False), [self.ids["of_a"]])
        self.assertIn(self.ids["of_b"], self._visible("bob@b.example", B, True))
        self.assertNotIn(self.ids["of_b"], self._visible("admin", A, True))

    def test_a_role_out_of_the_settings_operates_nothing(self) -> None:
        for settings in ({"operators": ["finance"]}, True, {"enabled": False, "operators": ["developer"]}):
            self._settings(settings)
            self.assertEqual(self._visible(ALICE, A, False), [], settings)

    def test_the_list_route(self) -> None:
        data = self.alice.get(API).json()
        self.assertTrue(data["can_operate"])
        self.assertEqual([h["id"] for h in data["handoffs"]], [self.ids["of_a"]])
        self._settings(True)
        self.assertEqual(self.alice.get(API).json(), {"handoffs": [], "total": 0, "can_operate": False})
        self.assertEqual(self.alice.post(f"{API}/{self.ids['of_a']}/take").status_code, 404)

    def test_the_page_and_its_navigation(self) -> None:
        page = self.alice.get("/dashboard/handoffs", follow_redirects=False)
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="handoffsMemberNav"', page.text)
        self._settings(True)
        self.assertEqual(self.alice.get("/dashboard/handoffs", follow_redirects=False).status_code, 302)


class TestTakeAnswerHandBack(_Inbox):

    def _answer(self, client: TestClient, name: str, text: str = "Hello, I'm here") -> Any:
        posted = MagicMock(status_code=200)
        posted.raise_for_status = MagicMock()
        with patch.object(httpx.AsyncClient, "post", AsyncMock(return_value=posted)) as post:
            response = client.post(f"{API}/{self.ids[name]}/answer", json={"text": text})
        return response, post

    def test_the_first_operator_wins(self) -> None:
        path = f"{API}/{self.ids['of_a']}/take"
        self.assertEqual(self.alice.post(path).json()["handoff"]["operator"], ALICE)
        # Taking it again is no change; another operator is refused
        self.assertEqual(self.alice.post(path).status_code, 200)
        self.assertEqual(self.admin.post(path).status_code, 409)
        row = self._row("of_a")
        self.assertEqual((row.status, row.expires_at), (handoff.TAKEN, None))

    def test_a_taken_conversation_does_not_expire(self) -> None:
        self.alice.post(f"{API}/{self.ids['of_a']}/take")
        self.assertNotIn(self.ids["of_a"], handoff.expire_due(datetime(2100, 1, 1)))

    def test_an_answer_goes_into_the_session_under_the_team_s_name(self) -> None:
        response, _ = self._answer(self.alice, "of_a")
        self.assertEqual(response.status_code, 409)  # Not taken yet
        self.alice.post(f"{API}/{self.ids['of_a']}/take")
        response, post = self._answer(self.alice, "of_a")
        self.assertEqual(response.status_code, 200, response.text)
        url = post.call_args.args[0]
        self.assertTrue(url.endswith(f"/api/operator-event/{A_ROOT}/someone/s-{A_ROOT}-someone"), url)
        event = post.call_args.kwargs["json"]["event"]
        self.assertEqual(event["author"], "operator")
        self.assertEqual(event["customMetadata"], {"mate_operator": "Help desk"})
        self.assertEqual(event["content"]["parts"], [{"text": "Hello, I'm here"}])
        # Audited, without the text
        session = self.Session()
        try:
            entry = session.query(AuditLog).filter_by(action="handoff.answer").one()
        finally:
            session.close()
        self.assertNotIn("Hello", entry.details or "")

    def test_an_answer_the_person_s_channel_refused_is_reported(self) -> None:
        """WhatsApp's 24-hour window (#587, 2.3): written, but the operator is told."""
        self.alice.post(f"{API}/{self.ids['of_a']}/take")
        with patch("shared.utils.channels.post_event", return_value=(False, "outside the window")):
            response, _ = self._answer(self.alice, "of_a")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["not_delivered"], "outside the window")
        # And stays on the page after the notice is gone
        noted = {response.json()["event"]["id"]: "outside the window"}
        self.assertEqual(self.alice.get(API).json()["handoffs"][0]["undelivered"], noted)
        with patch("shared.utils.channels.post_event", return_value=(False, None)):
            response, _ = self._answer(self.alice, "of_a")
        self.assertNotIn("not_delivered", response.json())

    def test_the_operator_s_own_name_when_the_agent_shows_it(self) -> None:
        self._settings({"operators": ["developer"], "show_operator_name": True})
        session = self.Session()
        session.query(User).filter_by(user_id=ALICE).update({"display_name": "Alice A."})
        session.commit()
        session.close()
        self.alice.post(f"{API}/{self.ids['of_a']}/take")
        _, post = self._answer(self.alice, "of_a")
        self.assertEqual(post.call_args.kwargs["json"]["event"]["customMetadata"], {"mate_operator": "Alice A."})

    def test_only_the_operator_who_took_it_answers(self) -> None:
        self.admin.post(f"{API}/{self.ids['of_a']}/take")
        response, post = self._answer(self.alice, "of_a")
        self.assertEqual(response.status_code, 409)
        post.assert_not_called()

    def test_an_empty_or_long_answer_is_refused(self) -> None:
        self.alice.post(f"{API}/{self.ids['of_a']}/take")
        for text in ("  ", "x" * (handoff.MAX_ANSWER + 1)):
            self.assertEqual(self._answer(self.alice, "of_a", text)[0].status_code, 400)

    def test_an_agent_server_that_fails_is_a_502(self) -> None:
        self.alice.post(f"{API}/{self.ids['of_a']}/take")
        with patch.object(httpx.AsyncClient, "post", AsyncMock(side_effect=httpx.ConnectError("down"))):
            response = self.alice.post(f"{API}/{self.ids['of_a']}/answer", json={"text": "hi"})
        self.assertEqual(response.status_code, 502)

    def test_hand_back(self) -> None:
        self.admin.post(f"{API}/{self.ids['of_a']}/take")
        # A member hands back only what they took, or what waits
        with patch.object(handoff, "write_event", return_value=True) as write:
            self.assertEqual(self.alice.post(f"{API}/{self.ids['of_a']}/hand-back").status_code, 409)
            write.assert_not_called()
            self.assertEqual(self.admin.post(f"{API}/{self.ids['of_a']}/hand-back").status_code, 200)
        # The person is told the agent is back
        self.assertEqual(write.call_args.args[1]["customMetadata"], {handoff.MARKER: handoff.KIND_BACK})
        row = self._row("of_a")
        self.assertEqual((row.status, row.open_session), (handoff.CLOSED, None))
        self.assertIsNone(handoff.open_for(A_ROOT, "someone", f"s-{A_ROOT}-someone"))
        self.assertEqual(self.admin.post(f"{API}/{self.ids['of_a']}/hand-back").status_code, 409)

    def test_the_conversation_is_read_from_the_agent_server(self) -> None:
        got = MagicMock(status_code=200)
        got.raise_for_status = MagicMock()
        got.json = MagicMock(return_value={"events": [{"author": "user"}]})
        with patch.object(httpx.AsyncClient, "get", AsyncMock(return_value=got)) as get:
            data = self.alice.get(f"{API}/{self.ids['of_a']}").json()
        self.assertEqual(data["events"], [{"author": "user"}])
        self.assertTrue(get.call_args.args[0].endswith(f"/apps/{A_ROOT}/users/someone/sessions/s-{A_ROOT}-someone"))
        self.assertEqual(self.alice.get(f"{API}/{self.ids['alices_own']}").status_code, 404)


class TestOperatorEvent(_Inbox):

    def test_the_langgraph_store_keeps_its_metadata(self) -> None:
        from shared.utils.langgraph.session_store import get_session_store
        store = get_session_store()
        store.create_session(A_ROOT, "someone", session_id="s-op-event")
        event = handoff.operator_event("hi", "Help desk")
        store.append_event("s-op-event", event)
        stored = store.get_events("s-op-event", A_ROOT)[-1]
        self.assertEqual((stored["author"], stored["customMetadata"]), ("operator", {"mate_operator": "Help desk"}))

    def test_adk_reads_the_event(self) -> None:
        from google.adk.events import Event
        event = Event.model_validate(handoff.operator_event("hi", "Help desk"))
        self.assertEqual((event.author, event.custom_metadata), ("operator", {"mate_operator": "Help desk"}))
        self.assertEqual(event.content.parts[0].text, "hi")
