#!/usr/bin/env python3
"""
Alerts on personal access tokens: one in use that is about to expire, and an expired
one a client still sends.

A client's token expired in production and every call of it got 401, with nobody told.
server/pat_auth.py now records the refusal on the token (at most once a minute), and two
alert conditions read the tokens: token_expiring warns once per token and expiry,
token_refused while an expired token is still sent.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from server.pat_auth import REFUSAL_RECORD_SECONDS, _record_refusal
from shared.test.test_alert_rules import _AlertTestCase
from shared.utils.models import Base, PersonalAccessToken


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TestRecordRefusal(unittest.TestCase):

    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.Session = sessionmaker(bind=engine)
        session = self.Session()
        token = PersonalAccessToken(token_hash="h" * 64, token_prefix="mate_pat_abcd", name="client",
                                    user_id="alice", workspace_id=1, expires_at=_now() - timedelta(days=1))
        session.add(token)
        session.commit()
        self.id = token.id
        session.close()

    def _state(self):
        session = self.Session()
        try:
            token = session.get(PersonalAccessToken, self.id)
            return token.refused_count, token.last_refused_at
        finally:
            session.close()

    def _refuse(self):
        session = self.Session()
        try:
            _record_refusal(session, self.id)
        finally:
            session.close()

    def test_a_client_retrying_in_a_loop_is_counted_once_a_minute(self):
        self._refuse()
        count, first = self._state()
        self.assertEqual(count, 1)
        self.assertIsNotNone(first)
        for _ in range(5):
            self._refuse()
        self.assertEqual(self._state(), (1, first))
        session = self.Session()
        session.get(PersonalAccessToken, self.id).last_refused_at = _now() - timedelta(
            seconds=REFUSAL_RECORD_SECONDS + 1)
        session.commit()
        session.close()
        self._refuse()
        self.assertEqual(self._state()[0], 2)


class TestTokenConditions(_AlertTestCase):

    def _token(self, name, *, user="alice", workspace=1, expires_in=None, used_days_ago=1,
               refused_minutes_ago=None, refused=0):
        session = self.Session()
        token = PersonalAccessToken(
            token_hash=name.ljust(64, "x"), token_prefix=f"mate_pat_{name[:4]}", name=name, user_id=user,
            workspace_id=workspace,
            expires_at=None if expires_in is None else _now() + expires_in,
            last_used_at=None if used_days_ago is None else _now() - timedelta(days=used_days_ago),
            last_refused_at=None if refused_minutes_ago is None else _now() - timedelta(minutes=refused_minutes_ago),
            refused_count=refused)
        session.add(token)
        session.commit()
        token_id = token.id
        session.close()
        return token_id

    def _evaluate(self):
        with patch("shared.utils.notify.post_json", return_value=(True, "ok")) as post:
            fired = self.service.evaluate_all()
        return fired, [call.args[1] for call in post.call_args_list]

    def test_expiring_counts_tokens_in_use_once_per_expiry(self):
        soon = self._token("client", expires_in=timedelta(days=3))
        self._token("unused", expires_in=timedelta(days=3), used_days_ago=60)
        self._token("later", expires_in=timedelta(days=20))
        self._token("other_ws", workspace=2, expires_in=timedelta(days=3))
        self._token("gone", expires_in=-timedelta(days=1))
        rule = self._rule(name="tokens", scope="global", scope_id=None, condition_type="token_expiring",
                          cooldown_seconds=0, condition_config={"threshold": 1, "days": 7})
        fired, payloads = self._evaluate()
        self.assertEqual([f["rule_id"] for f in fired], [rule])
        payload = payloads[0]
        self.assertEqual(payload["event"], "token_expiring_alert")
        self.assertEqual([t["name"] for t in payload["tokens"]], ["client"])
        self.assertIn("client (mate_pat_clie…, alice, expires", payload["message"])
        self.assertNotIn("notified", payload)

        # Told once for this expiry
        self.assertEqual(self._evaluate()[0], [])
        # Extended: its new expiry is news again when it comes near
        session = self.Session()
        session.get(PersonalAccessToken, soon).expires_at = _now() + timedelta(days=5)
        session.commit()
        session.close()
        self.assertEqual(len(self._evaluate()[0]), 1)

    def test_refused_counts_expired_tokens_still_sent_in_the_window(self):
        self._token("client", expires_in=-timedelta(days=1), refused_minutes_ago=5, refused=12)
        self._token("old", expires_in=-timedelta(days=9), refused_minutes_ago=600)
        self._token("extended", expires_in=timedelta(days=30), refused_minutes_ago=5)
        self._token("bobs", user="bob", expires_in=-timedelta(days=1), refused_minutes_ago=5)
        self._rule(name="alice's", scope="user", scope_id="alice", condition_type="token_refused",
                   condition_config={"threshold": 1, "window_minutes": 60})
        fired, payloads = self._evaluate()
        self.assertEqual(len(fired), 1)
        payload = payloads[0]
        self.assertEqual(payload["event"], "token_refused_alert")
        self.assertEqual([(t["name"], t["refused_count"]) for t in payload["tokens"]], [("client", 12)])
        self.assertIn("get 401", payload["message"])

    def test_an_agent_or_project_scope_measures_nothing(self):
        self._token("client", expires_in=-timedelta(days=1), refused_minutes_ago=5)
        self._rule(scope="agent", scope_id="a1", condition_type="token_refused",
                   condition_config={"threshold": 1, "window_minutes": 60})
        self.assertEqual(self._evaluate()[0], [])



class TestTokenRuleScopes(unittest.TestCase):

    def setUp(self):
        from pathlib import Path
        from unittest.mock import MagicMock
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from shared.test.request_context_helpers import as_caller
        from shared.utils.dashboard.dashboard_server import DashboardServer
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                               poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        Session = sessionmaker(bind=engine)
        db_client = MagicMock()
        db_client.get_session.side_effect = lambda: Session()
        app = FastAPI()
        with patch("shared.utils.database_client.get_database_client", return_value=db_client):
            server = DashboardServer(app, project_root=Path(__file__).parent.parent.parent)
        server.db_client = db_client
        as_caller(app, "admin", True)
        self.client = TestClient(app)

    def _rule(self, scope, scope_id):
        return self.client.post("/dashboard/api/alert-rules", json={
            "name": "tokens", "scope": scope, "scope_id": scope_id, "condition_type": "token_refused",
            "condition_config": {"threshold": 1, "window_minutes": 60}, "destination_type": "http",
            "destination_config": {"url": "https://hook.example/x"}})

    def test_a_token_rule_covers_the_workspace_or_a_user(self):
        for scope, scope_id in (("agent", "a1"), ("project", "1")):
            response = self._rule(scope, scope_id)
            self.assertEqual(response.status_code, 400, scope)
            self.assertIn("whole workspace or one user", response.json()["detail"])
        for scope, scope_id in (("global", None), ("user", "alice")):
            self.assertIn(self._rule(scope, scope_id).status_code, (200, 201), scope)


if __name__ == "__main__":
    unittest.main()
