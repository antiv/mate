#!/usr/bin/env python3
"""
The Audit Logs and Guardrail Logs lists on the shared table (#424, Dashboard 1): the API
searches (q, every word, % and _ as themselves) and sorts (sort, dir, of the columns it
allows) what the table asks for, still in the caller's workspace only, and the audit
export takes the same search.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from shared.test.test_cross_workspace import A, B_MARKER, _platform_admin, _TwoWorkspaces
from shared.utils.models import AuditLog, GuardrailLog


class _Logs(_TwoWorkspaces):

    def setUp(self) -> None:
        super().setUp()
        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        session = self.Session()
        for i, (actor, action, resource) in enumerate((("zoe", "agent.create", "agent"),
                                                        ("adam", "agent.delete", "agent"),
                                                        ("mia", "user.update", "user_50%_off"))):
            session.add(AuditLog(actor=actor, action=action, resource_type="thing", resource_id=resource,
                                 timestamp=start + timedelta(hours=i), workspace_id=A))
        for i, (agent, action) in enumerate((("beta_agent", "block"), ("alpha_agent", "warn"))):
            session.add(GuardrailLog(request_id=f"r{i}", agent_name=agent, user_id="u", guardrail_type="pii",
                                     phase="input", action_taken=action, matched_content=f"card {i}",
                                     timestamp=start + timedelta(hours=i), workspace_id=A))
        session.commit()
        session.close()

    def _get(self, path: str, **params: Any) -> Dict[str, Any]:
        response = self.client.get(path, params=params, headers=_platform_admin(A))
        self.assertEqual(response.status_code, 200, response.text[:200])
        return response.json()

    def _audit(self, **params: Any) -> List[str]:
        return [row["actor"] for row in self._get("/dashboard/api/audit-logs", **params)["logs"]
                if row["actor"] in ("zoe", "adam", "mia")]


class TestAuditLogs(_Logs):

    def test_search_holds_every_word(self) -> None:
        self.assertEqual(self._audit(q="agent"), ["adam", "zoe"])
        self.assertEqual(self._audit(q="AGENT delete"), ["adam"])
        self.assertEqual(self._audit(q="nothing-like-this"), [])
        self.assertEqual(self._get("/dashboard/api/audit-logs", q="agent delete")["total"], 1)

    def test_percent_and_underscore_are_themselves(self) -> None:
        self.assertEqual(self._audit(q="50%_off"), ["mia"])
        self.assertEqual(self._audit(q="%"), ["mia"])
        self.assertEqual(self._audit(q="_"), ["mia"])  # no other row of these has an underscore

    def test_sorted_by_an_allowed_column_newest_first_otherwise(self) -> None:
        self.assertEqual(self._audit(), ["mia", "adam", "zoe"])
        self.assertEqual(self._audit(sort="actor", dir="asc"), ["adam", "mia", "zoe"])
        self.assertEqual(self._audit(sort="actor", dir="desc"), ["zoe", "mia", "adam"])
        self.assertEqual(self._audit(sort="details; drop table audit_logs", dir="asc"), ["mia", "adam", "zoe"])

    def test_still_the_workspace_s_own(self) -> None:
        self.assertNotIn(B_MARKER, str(self._get("/dashboard/api/audit-logs", q=B_MARKER)))

    def test_the_export_takes_the_search(self) -> None:
        response = self.client.get("/dashboard/api/audit-logs/export", params={"q": "agent", "format": "csv"},
                                   headers=_platform_admin(A))
        lines = [line for line in response.text.splitlines()[1:] if line]
        self.assertEqual(len(lines), 2)
        self.assertTrue(all("agent." in line for line in lines))


class TestGuardrailLogs(_Logs):

    def _agents(self, **params: Any) -> List[str]:
        return [row["agent_name"] for row in self._get("/dashboard/api/guardrail-logs", **params)["logs"]
                if row["agent_name"] in ("alpha_agent", "beta_agent")]

    def test_search_sort_and_filters_together(self) -> None:
        self.assertEqual(self._agents(), ["alpha_agent", "beta_agent"])
        self.assertEqual(self._agents(sort="agent_name", dir="desc"), ["beta_agent", "alpha_agent"])
        self.assertEqual(self._agents(q="card 0"), ["beta_agent"])
        self.assertEqual(self._agents(q="card", action_taken="warn"), ["alpha_agent"])


if __name__ == "__main__":
    import unittest
    unittest.main()
