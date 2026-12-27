"""
WhatsApp as a channel (#587, 2.3): Meta's handshake and the app secret's signature, who a
WhatsApp user is, cards as reply buttons or a list, the operator's answers and the
24-hour window, and connecting a number. The Graph API is an httpx.MockTransport here.
"""

import asyncio
import hashlib
import hmac
import json
from typing import Any, Dict, List
from unittest.mock import AsyncMock, patch

import httpx

from server import whatsapp_routes
from shared.test.test_cross_workspace import A, A_ROOT, B, B_ROOT, _platform_admin, _TwoWorkspaces
from shared.utils import channels, handoff
from shared.utils.channels import whatsapp
from shared.utils.models import ChannelIntegration, Handoff

API = "/dashboard/api/channel-integrations"
TOKEN = "EAAG-access-token"
SECRET = "meta-app-secret"
NUMBER = "106540352242922"
CARD = ('Pick [[CARD]]{"title": "Room", "actions": ['
        '{"kind": "message", "label": "Book", "value": "book room 1"}, '
        '{"kind": "link", "label": "Site", "value": "https://example.com"}]}')


class _WhatsApp(_TwoWorkspaces):

    def setUp(self):
        super().setUp()
        self.asked: List[httpx.Request] = []
        self.answer: Dict[str, Any] = {"messages": [{"id": "wamid.1"}]}

        def graph(request: httpx.Request) -> httpx.Response:
            self.asked.append(request)
            if request.method == "GET":
                return httpx.Response(200, json={"id": NUMBER, "verified_name": "Acme",
                                                 "display_phone_number": "+1 555 0100"})
            return httpx.Response(200, json=self.answer)

        real_async, real_sync = httpx.AsyncClient, httpx.Client
        patch.object(httpx, "AsyncClient",
                     lambda *a, **k: real_async(transport=httpx.MockTransport(graph), **k)).start()
        patch.object(httpx, "Client",
                     lambda *a, **k: real_sync(transport=httpx.MockTransport(graph), **k)).start()
        self.addCleanup(patch.stopall)
        whatsapp_routes._seen.clear()

    def _sent(self) -> List[Dict[str, Any]]:
        return [json.loads(r.content) for r in self.asked if r.method == "POST"]

    def _post(self, update: Dict[str, Any], secret: str = SECRET):
        raw = json.dumps(update).encode()
        signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return self.client.post("/integrations/whatsapp", content=raw,
                                headers={"Content-Type": "application/json",
                                         whatsapp.SIGNATURE_HEADER: signature})

    def _integration(self, workspace: int = A, **values: Any) -> int:
        session = self.Session()
        row = ChannelIntegration(**{
            "platform": "whatsapp", "project_id": self.ids["project_a" if workspace == A else "project_b"],
            "agent_name": A_ROOT if workspace == A else B_ROOT, "team_id": NUMBER, "team_name": "Acme",
            "bot_token": TOKEN, "signing_secret": SECRET,
            "config": json.dumps({"phone_number_id": NUMBER, "verify_token": "vt-1"}), **values})
        session.add(row)
        session.commit()
        row_id = row.id
        session.close()
        return row_id


def _update(*messages: Dict[str, Any], number: str = NUMBER) -> Dict[str, Any]:
    return {"object": "whatsapp_business_account", "entry": [{"id": "waba", "changes": [{
        "field": "messages", "value": {"messaging_product": "whatsapp",
                                       "metadata": {"phone_number_id": number},
                                       "messages": list(messages)}}]}]}


def _text(body: str, message_id: str = "wamid.in1", sender: str = "38160111") -> Dict[str, Any]:
    return {"from": sender, "id": message_id, "type": "text", "text": {"body": body}}


class TestWebhook(_WhatsApp):

    def setUp(self):
        super().setUp()
        self._integration()
        self.run = AsyncMock(return_value="Hello")
        patch("shared.utils.agent_invoke.run_agent_message", self.run).start()

    def test_the_handshake_needs_an_integration_s_verify_token(self):
        ok = self.client.get("/integrations/whatsapp", params={
            "hub.mode": "subscribe", "hub.verify_token": "vt-1", "hub.challenge": "1158201444"})
        self.assertEqual((ok.status_code, ok.text), (200, "1158201444"))
        for token in ("wrong", ""):
            self.assertEqual(self.client.get("/integrations/whatsapp", params={
                "hub.mode": "subscribe", "hub.verify_token": token, "hub.challenge": "x"}).status_code, 403)

    def test_the_signature_is_required(self):
        self.assertEqual(self._post(_update(_text("hi")), secret="wrong").status_code, 401)
        self.assertEqual(self._post(_update(_text("hi"), number="999")).status_code, 401)
        self.run.assert_not_called()

    def test_a_message_reaches_the_agent_once(self):
        self.assertEqual(self._post(_update(_text("hi"))).status_code, 200)
        self._post(_update(_text("hi")))
        self.assertEqual(self.run.call_count, 1)
        kwargs = self.run.call_args.kwargs
        self.assertEqual((kwargs["user_id"], kwargs["session_id"], kwargs["text"]),
                         (f"whatsapp_{NUMBER}_38160111", f"whatsapp_{NUMBER}_38160111", "hi"))
        sent, = self._sent()
        self.assertEqual((sent["to"], sent["type"], sent["text"]["body"]), ("38160111", "text", "Hello"))
        self.assertTrue(str(self.asked[-1].url).endswith(f"/{NUMBER}/messages"))
        self.assertEqual(self.asked[-1].headers["Authorization"], f"Bearer {TOKEN}")

    def test_cards_become_reply_buttons_and_a_tap_is_the_person_s_message(self):
        self.run.return_value = CARD
        self._post(_update(_text("rooms?")))
        text, card = self._sent()
        self.assertEqual(text["text"]["body"], "Pick")
        self.assertEqual(card["interactive"]["type"], "button")
        self.assertIn("Site: https://example.com", card["interactive"]["body"]["text"])
        button, = card["interactive"]["action"]["buttons"]
        self.assertEqual(button["reply"], {"id": "m:book room 1", "title": "Book"})
        self.run.return_value = "Booked"
        self._post(_update({"from": "38160111", "id": "wamid.in2", "type": "interactive",
                            "interactive": {"type": "button_reply", "button_reply": {"id": "m:book room 1",
                                                                                     "title": "Book"}}}))
        self.assertEqual(self.run.call_args.kwargs["text"], "book room 1")

    def test_another_kind_of_message_is_answered(self):
        self._post(_update({"from": "38160111", "id": "wamid.img", "type": "image", "image": {"id": "1"}}))
        self.run.assert_not_called()
        self.assertEqual(self._sent()[-1]["text"]["body"], whatsapp_routes.TEXT_ONLY)

    def test_memories_is_listed(self):
        with patch("server.channel_commands.answer", return_value="You told me: x"):
            self._post(_update(_text("/memories")))
        self.assertEqual(self._sent()[-1]["text"]["body"], "You told me: x")
        self.run.assert_not_called()

    def test_another_workspace_s_users_are_its_own(self):
        adapter = channels.adapter_for("whatsapp")
        with patch.object(whatsapp, "workspace_of_agent", return_value=B):
            self.assertEqual(adapter.user_id({"agent_name": B_ROOT, "team_id": "7"}, "381"), f"whatsapp_w{B}_7_381")
        self.assertIs(channels.adapter_of_user("whatsapp_7_381"), adapter)


class TestOperator(_WhatsApp):

    def _found(self, workspace_id: int = A):
        return {"id": 1, "user_id": f"whatsapp_{NUMBER}_38160111", "session_id": f"whatsapp_{NUMBER}_38160111",
                "workspace_id": workspace_id, "agent_name": A_ROOT}

    def test_an_operator_s_answer_is_sent(self):
        self._integration()
        self.assertEqual(channels.post_event(self._found(), handoff.operator_event("On it", "Support team")),
                         (True, "posted"))
        sent, = self._sent()
        self.assertEqual((sent["to"], sent["text"]["body"]),
                         ("38160111", "Support team (a person from the team): On it"))

    def test_after_the_24_hour_window_the_operator_is_told(self):
        self._integration()
        self.answer = {"error": {"code": whatsapp.WINDOW_ERROR, "message": "Re-engagement message"}}
        self.assertEqual(channels.post_event(self._found(), handoff.operator_event("Late", "x")),
                         (False, whatsapp.OUTSIDE_WINDOW))

    def _handed_over(self, session_id: str = f"whatsapp_{NUMBER}_38160111") -> Dict[str, Any]:
        session = self.Session()
        row = Handoff(status=handoff.TAKEN, workspace_id=A, agent_name=A_ROOT, app_name=A_ROOT, reason="tool",
                      user_id=f"whatsapp_{NUMBER}_38160111", session_id=session_id)
        session.add(row)
        session.commit()
        found = handoff.to_dict(row)
        session.close()
        return found

    def _undelivered(self, found: Dict[str, Any]) -> Dict[str, str]:
        return handoff.one(found["id"], ())["undelivered"]

    def _status(self, ref: Any, status: str = "failed") -> int:
        update = _update()
        update["entry"][0]["changes"][0]["value"]["statuses"] = [{
            "id": "wamid.1", "status": status, "recipient_id": "38160111", "biz_opaque_callback_data": ref,
            "errors": [{"code": whatsapp.WINDOW_ERROR, "message": "Re-engagement message"}]}]
        return self._post(update).status_code

    def test_an_answer_refused_only_in_its_status_is_noted(self):
        self._integration()
        found = self._handed_over()
        for text in ("One", "Two", "Three"):
            channels.post_event(found, {**handoff.operator_event(text, "x"), "id": text})
        one, two, three = [sent["biz_opaque_callback_data"] for sent in self._sent()]
        self.assertEqual(self._status(three, "delivered"), 200)
        self.assertEqual(self._undelivered(found), {})
        for ref in (one, two, two):
            self.assertEqual(self._status(ref), 200)
        self.assertEqual(self._undelivered(found), {"One": whatsapp.OUTSIDE_WINDOW, "Two": whatsapp.OUTSIDE_WINDOW})

    def test_a_status_notes_only_its_number_s_conversations(self):
        self._integration()
        other = self._handed_over("whatsapp_999_38160111")
        self.assertEqual(self._status(channels.handoff_ref(other["id"], "e")), 200)
        self.assertEqual(self._undelivered(other), {})
        for ref in (None, 5, "mate_handoff:", "mate_handoff:x:e", "mate_handoff:1", "mate_handoff:12345:e"):
            self.assertEqual(self._status(ref), 200)

    def test_not_with_another_workspace_s_number(self):
        self._integration(workspace=B)
        posted, why = channels.post_event(self._found(), handoff.operator_event("Hi", "x"))
        self.assertFalse(posted)
        self.assertIn("no active WhatsApp integration", why)


class TestConnecting(_WhatsApp):

    def _create(self, **body: Any) -> httpx.Response:
        return self.client.post(API, headers=_platform_admin(A), json={
            "platform": "whatsapp", "project_id": self.ids["project_a"], "agent_name": A_ROOT,
            "bot_token": TOKEN, "signing_secret": SECRET, "config": {"phone_number_id": NUMBER}, **body})

    def test_the_number_is_read_with_the_token_and_the_meta_app_s_settings_returned(self):
        with patch.dict("os.environ", {"MATE_PUBLIC_URL": "https://mate.example"}):
            response = self._create()
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["integration"]["team_id"], body["integration"]["team_name"]),
                         (NUMBER, "Acme · +1 555 0100"))
        self.assertEqual(body["webhook"]["callback_url"], "https://mate.example/integrations/whatsapp")
        self.assertEqual(body["webhook"]["verify_token"], body["integration"]["config"]["verify_token"])
        self.assertNotIn(TOKEN, response.text)
        self.assertNotIn(SECRET, response.text)
        # Editing keeps the verify token Meta was given
        edited = self.client.put(f"{API}/{body['integration']['id']}", headers=_platform_admin(A),
                                 json={"label": "x", "config": {"phone_number_id": NUMBER}})
        self.assertEqual(edited.json()["integration"]["config"]["verify_token"], body["webhook"]["verify_token"])

    def test_a_missing_number_secret_or_a_taken_number_is_refused(self):
        self.assertEqual(self._create(config={}).status_code, 400)
        self.assertEqual(self._create(signing_secret="").status_code, 400)
        self._integration(workspace=B)
        response = self._create()
        self.assertEqual(response.status_code, 409)
        self.assertIn("WhatsApp number", response.json()["detail"])


class TestSetup(_WhatsApp):

    def test_setup_shows_the_meta_app_s_settings(self):
        row_id = self._integration()
        with patch.dict("os.environ", {"MATE_PUBLIC_URL": "https://mate.example"}):
            setup = self.client.get(f"{API}/{row_id}/setup", headers=_platform_admin(A)).json()
        self.assertEqual(setup, {"platform": "whatsapp", "callback_url": "https://mate.example/integrations/whatsapp",
                                 "verify_token": "vt-1"})
        self.assertEqual(self.client.post(f"{API}/{row_id}/webhook", headers=_platform_admin(A)).status_code, 400)

    def test_slack_s_request_urls(self):
        session = self.Session()
        row = ChannelIntegration(project_id=self.ids["project_a"], agent_name=A_ROOT, team_id="T_SETUP",
                                 bot_token="xoxb", signing_secret="s")
        session.add(row)
        session.commit()
        row_id = row.id
        session.close()
        with patch.dict("os.environ", {"MATE_PUBLIC_URL": ""}):
            setup = self.client.get(f"{API}/{row_id}/setup", headers=_platform_admin(A)).json()
        self.assertEqual(setup["urls"]["events"], "http://testserver/integrations/slack/events")
        self.assertEqual(setup["urls"]["commands"], "http://testserver/integrations/slack/commands")


class TestPieces(_WhatsApp):

    def test_more_than_three_buttons_make_a_list(self):
        card = {"title": "Pick", "actions": [{"kind": "message", "label": "Same", "value": str(i)}
                                             for i in range(5)]}
        message = whatsapp.card_message(card)
        self.assertEqual(message["interactive"]["type"], "list")
        titles = [r["title"] for r in message["interactive"]["action"]["sections"][0]["rows"]]
        self.assertEqual(len(set(titles)), 5)

    def test_a_long_button_text_waits_under_a_key(self):
        data = whatsapp.button_id("x" * 300)
        self.assertTrue(data.startswith("k:"))
        self.assertEqual(whatsapp.value_of(data), "x" * 300)

    def test_the_signature(self):
        raw = b'{"a":1}'
        good = "sha256=" + hmac.new(b"s", raw, hashlib.sha256).hexdigest()
        self.assertTrue(whatsapp.signature_ok("s", raw, good))
        self.assertFalse(whatsapp.signature_ok("s", raw + b" ", good))
        self.assertFalse(whatsapp.signature_ok("", raw, good))
        self.assertFalse(whatsapp.signature_ok("s", raw, None))


if __name__ == "__main__":
    import unittest
    unittest.main()
