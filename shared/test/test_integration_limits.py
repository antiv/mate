"""
A rate limit and a token budget per channel integration (#587, 2.4): what everyone who
writes to a bot or number does together, beside the limits per agent, so a public bot
that gets spam stops at its own limit, not the workspace's.
"""

import asyncio
import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import auth_server
from shared.test.test_cross_workspace import A, B, B_ROOT, BOB, _TwoWorkspaces, _signed_in
from shared.utils import channels, rate_limit_service
from shared.utils.channels import Place
from shared.utils.models import ChannelIntegration, RateLimitConfig, TokenUsageLog

BOT = "777"


class _Integration(_TwoWorkspaces):
    """B's root agent on a Telegram bot, with rate limits on and no limit of its own."""

    def setUp(self):
        super().setUp()
        session = self.Session()
        # The fixture's budget on B's root would stop every message
        session.query(RateLimitConfig).delete()
        integration = ChannelIntegration(platform="telegram", project_id=self.ids["project_b"],
                                         agent_name=B_ROOT, label="Public bot", team_id=BOT,
                                         bot_token="t", is_active=True)
        session.add(integration)
        session.commit()
        self.integration_id = integration.id
        session.close()
        self.adapter = channels.adapter_for("telegram")
        self.snapshot = {"id": self.integration_id, "agent_name": B_ROOT, "team_id": BOT,
                         "bot_token": "t", "project_id": self.ids["project_b"]}
        patcher = patch.dict(os.environ, {"RATE_LIMIT_ENABLED": "true"})
        patcher.start()
        self.addCleanup(patcher.stop)
        # Requests per minute are counted in memory
        patcher = patch.dict(rate_limit_service._request_timestamps, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.dict(channels._limit_noticed, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.bob = TestClient(auth_server.app, cookies=_signed_in(BOB, B))

    def _limit(self, **limits):
        response = self.bob.post("/dashboard/api/rate-limits", json={
            "scope": "integration", "scope_id": str(self.integration_id), "action_on_limit": "block", **limits})
        self.assertEqual(response.status_code, 200, response.text)

    def _use(self, user_id: str, tokens: int, workspace_id: int = B) -> None:
        session = self.Session()
        session.add(TokenUsageLog(request_id="r", session_id="s", user_id=user_id, agent_name=B_ROOT,
                                  model_name="m", status="SUCCESS", prompt_tokens=tokens, response_tokens=0,
                                  workspace_id=workspace_id, timestamp=datetime.now(timezone.utc)))
        session.commit()
        session.close()

    def _user(self, person: str) -> str:
        return self.adapter.user_id(self.snapshot, person)

    def _over(self, person: str) -> bool:
        return asyncio.run(channels.over_limit(self.adapter, self.snapshot, self._user(person)))


class TestTheIntegrationLimit(_Integration):

    def test_requests_per_minute_count_everyone_together(self):
        self._limit(requests_per_minute=3)
        self.assertEqual([self._over(p) for p in ("ann", "ben", "cat", "dan")], [False, False, False, True])
        # Another integration of the agent has its own count
        other = dict(self.snapshot, id=self.integration_id + 100, team_id="888")
        self.assertFalse(asyncio.run(channels.over_limit(self.adapter, other, "telegram_888_ann")))

    def test_the_token_budget_counts_the_integration_s_people_only(self):
        self._limit(tokens_per_day=100)
        self._use(self._user("ann"), 60)
        # Another bot (its id starts the same), a user id the LIKE wildcard would
        # match, another workspace's and the dashboard's use don't count
        prefix = self._user("")
        self._use(prefix.replace(f"_{BOT}_", f"_{BOT}0_") + "ann", 500)
        self._use(prefix.replace("_", "X") + "ann", 500)
        self._use(self._user("ann"), 500, workspace_id=A)
        self._use(BOB, 500)
        self.assertFalse(self._over("ben"))
        self._use(self._user("ben"), 50)
        self.assertTrue(self._over("cat"))

        usage = self.bob.get("/dashboard/api/rate-limits/usage",
                             params={"integration_id": self.integration_id}).json()
        self.assertEqual(usage["tokens_last_day"], 110)

    def test_the_agent_s_and_workspace_s_limits_apply_too(self):
        self.bob.post("/dashboard/api/rate-limits", json={"scope": "workspace", "tokens_per_day": 10})
        self._use("someone", 20)
        self.assertTrue(self._over("ann"))

    def test_without_rate_limiting_nothing_is_checked(self):
        self._limit(requests_per_minute=1)
        with patch.dict(os.environ, {"RATE_LIMIT_ENABLED": "false"}):
            self.assertEqual([self._over("ann") for _ in range(3)], [False] * 3)


class TestDispatch(_Integration):

    def test_a_stopped_message_gets_a_notice_once_and_never_reaches_the_agent(self):
        self._limit(requests_per_minute=1)
        place = Place(chat="42", session_id="s", thread=None, private=True)
        with patch.object(self.adapter, "run", AsyncMock(return_value="hi")) as run, \
                patch.object(self.adapter, "send", AsyncMock()) as send:
            for _ in range(3):
                asyncio.run(channels.dispatch(self.adapter, self.snapshot, place, "ann", "hello"))
        self.assertEqual(run.await_count, 1)
        self.assertEqual([c.args[2] for c in send.await_args_list], ["hi", channels.LIMIT_REPLY])


class TestTheRoutes(_Integration):

    def test_an_integration_limit_counts_requests_and_tokens_only(self):
        for key, value in (("usd_per_day", 1.0), ("max_tokens_per_request", 10), ("block_unpriced", True)):
            response = self.bob.post("/dashboard/api/rate-limits", json={
                "scope": "integration", "scope_id": str(self.integration_id), key: value})
            self.assertEqual(response.status_code, 400, key)

    def test_another_workspace_s_integration_is_not_found(self):
        session = self.Session()
        theirs = ChannelIntegration(platform="telegram", project_id=self.ids["project_a"], agent_name="a",
                                    team_id="999", is_active=True)
        session.add(theirs)
        session.commit()
        theirs_id = theirs.id
        session.close()
        for scope_id in (str(theirs_id), "nope"):
            response = self.bob.post("/dashboard/api/rate-limits", json={
                "scope": "integration", "scope_id": scope_id, "requests_per_minute": 5})
            self.assertEqual(response.status_code, 404, scope_id)
        usage = self.bob.get("/dashboard/api/rate-limits/usage", params={"integration_id": theirs_id})
        self.assertEqual(usage.status_code, 404)

    def test_deleting_the_integration_deletes_its_limit(self):
        self._limit(requests_per_minute=5)
        from shared.utils.channels import telegram
        # Telegram is told to stop sending the bot's updates
        with patch.object(telegram, "call_blocking") as call:
            response = self.bob.delete(f"/dashboard/api/channel-integrations/{self.integration_id}")
        call.assert_called_once_with("t", "deleteWebhook", {})
        self.assertEqual(response.status_code, 200, response.text)
        session = self.Session()
        try:
            self.assertEqual(session.query(RateLimitConfig).filter_by(scope="integration").count(), 0)
        finally:
            session.close()

    def test_deleting_the_agent_s_rows_deletes_its_integrations_limits(self):
        self._limit(requests_per_minute=5)
        from shared.utils.agent_cleanup import delete_agent_rows
        session = self.Session()
        try:
            removed = delete_agent_rows(session, [B_ROOT])
            session.commit()
            self.assertEqual(removed.get("integration_limits"), 1)
            self.assertEqual(session.query(RateLimitConfig).filter_by(scope="integration").count(), 0)
        finally:
            session.close()


class TestSnapshots(_Integration):

    def test_the_webhooks_snapshot_names_the_integration(self):
        from server import telegram_routes, whatsapp_routes
        session = self.Session()
        try:
            row = session.get(ChannelIntegration, self.integration_id)
            self.assertEqual(telegram_routes._snapshot(row)["id"], self.integration_id)
            self.assertEqual(whatsapp_routes._snapshot(row)["id"], self.integration_id)
        finally:
            session.close()
