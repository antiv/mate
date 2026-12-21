#!/usr/bin/env python3
"""
A person's own folder as a knowledge source (#587, 3.1): /api/client/knowledge
(server/client_knowledge_routes.py, shared/utils/client_knowledge.py), who searches it
(knowledge_store.visible_to), and what an admin sees and does on the Knowledge page.
"""

import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from shared.test.test_client_contract import AGENT, MEMBER, _DesktopClient
from shared.test.test_cross_workspace import _platform_admin
from shared.utils import client_knowledge, database_client, knowledge_carry, knowledge_store
from shared.utils.models import KnowledgeDocument, KnowledgeSource

API = "/api/client/knowledge"
ADMIN_API = "/dashboard/api/knowledge"


def _doc(path, text, title=None):
    return {"path": path, "title": title, "text": text, "hash": hashlib.sha256(text.encode()).hexdigest()}


def _entry(path, text):
    return {"path": path, "hash": hashlib.sha256(text.encode()).hexdigest()}


class TestClientKnowledge(_DesktopClient):

    def setUp(self):
        super().setUp()
        # The keyword index V068 makes, which the fixture's create_all doesn't
        session = database_client.get_database_client().get_session()
        session.execute(knowledge_store.text(
            "CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_chunks_fts USING fts5(content, "
            "tokenize='unicode61 remove_diacritics 2')"))
        session.commit()
        session.close()
        self.addCleanup(self._clean)

    def _clean(self):
        session = database_client.get_database_client().get_session()
        for source in session.query(KnowledgeSource).filter(KnowledgeSource.kind == "client"):
            knowledge_store.delete_source(session, source)
        session.commit()
        session.close()

    def _make(self, name="Notes"):
        resp = self.client.post(f"{API}/sources", headers=self._headers(), json={"agent": AGENT, "name": name})
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()

    def _send(self, source_id, *docs):
        return self.client.put(f"{API}/sources/{source_id}/documents", headers=self._headers(),
                               json={"documents": list(docs)})

    def _search(self, user_id, query="refund policy"):
        session = database_client.get_database_client().get_session()
        try:
            return [r["source"] for r in knowledge_store.search(session, 1, 1, query, user_id=user_id)]
        finally:
            session.close()

    def test_a_folder_is_made_listed_and_limited(self):
        made = self._make()
        self.assertEqual((made["name"], made["project_id"], made["sharing"], made["documents"]), ("Notes", 1, None, 0))
        listed = self.client.get(f"{API}/sources?agent={AGENT}", headers=self._headers()).json()
        self.assertEqual([s["id"] for s in listed["sources"]], [made["id"]])
        self.assertEqual(listed["limits"], client_knowledge.LIMITS)
        # An agent the person may not chat with
        self.assertEqual(self.client.post(f"{API}/sources", headers=self._headers(),
                                          json={"agent": "nope", "name": "x"}).status_code, 404)
        with patch.dict(client_knowledge.LIMITS, {"sources_per_project": 1}):
            resp = self.client.post(f"{API}/sources", headers=self._headers(), json={"agent": AGENT, "name": "B"})
        self.assertEqual((resp.status_code, resp.json()["limit"]), (409, "sources_per_project"))
        self.assertIn("local_knowledge", self.client.get("/api/client/info").json()["features"])

    def test_a_sync_sends_only_what_changed(self):
        source_id = self._make()["id"]
        a, b = "Refunds take 14 days. Our refund policy is simple.", "Shipping is free."
        resp = self.client.post(f"{API}/sources/{source_id}/manifest", headers=self._headers(),
                                json={"documents": [_entry("a.md", a), _entry("b.md", b)]})
        self.assertEqual(resp.json(), {"send": ["a.md", "b.md"], "deleted": 0, "kept": 0})
        resp = self._send(source_id, _doc("a.md", a, "Refunds"), _doc("b.md", b))
        self.assertEqual(resp.json(), {"written": 2, "unchanged": 0})
        b2 = "Shipping costs 5 EUR."
        resp = self.client.post(f"{API}/sources/{source_id}/manifest", headers=self._headers(),
                                json={"documents": [_entry("b.md", b2)]})
        self.assertEqual(resp.json(), {"send": ["b.md"], "deleted": 1, "kept": 0})
        self.assertEqual(self._send(source_id, _doc("b.md", b2)).json(), {"written": 1, "unchanged": 0})
        session = database_client.get_database_client().get_session()
        try:
            self.assertEqual([d.external_id for d in session.query(KnowledgeDocument).filter_by(source_id=source_id)],
                             ["b.md"])
        finally:
            session.close()

    def test_wrong_and_too_much(self):
        source_id = self._make()["id"]
        wrong = {**_doc("a.md", "text"), "hash": "0" * 64}
        self.assertEqual(self._send(source_id, wrong).status_code, 400)
        self.assertEqual(self.client.post(f"{API}/sources/{source_id}/manifest", headers=self._headers(),
                                          json={"documents": [{"path": "a", "hash": "x"}]}).status_code, 400)
        resp = self._send(source_id, *[_doc(f"{i}.md", "t") for i in range(21)])
        self.assertEqual((resp.status_code, resp.json()["limit"]), (413, "batch"))
        with patch.dict(client_knowledge.LIMITS, {"document_chars": 3}):
            self.assertEqual(self._send(source_id, _doc("a.md", "four")).json()["limit"], "document_chars")
        with patch.dict(client_knowledge.LIMITS, {"source_chars": 10}):
            self.assertEqual(self._send(source_id, _doc("a.md", "12345"), _doc("b.md", "678901")).json()["limit"],
                             "source_chars")
        with patch.dict(client_knowledge.LIMITS, {"documents": 1}):
            self.assertEqual(self._send(source_id, _doc("a.md", "a"), _doc("b.md", "b")).json()["limit"], "documents")
            resp = self.client.post(f"{API}/sources/{source_id}/manifest", headers=self._headers(),
                                    json={"documents": [_entry("a", "a"), _entry("b", "b")]})
            self.assertEqual(resp.status_code, 413)
        # Nothing was written past a limit
        session = database_client.get_database_client().get_session()
        try:
            self.assertEqual(session.query(KnowledgeDocument).filter_by(source_id=source_id).count(), 0)
        finally:
            session.close()

    def test_someone_elses_or_another_workspaces_is_a_404(self):
        source_id = self._make()["id"]
        session = database_client.get_database_client().get_session()
        session.query(KnowledgeSource).filter_by(id=source_id).update({"owner_user_id": "someone@else"})
        session.commit()
        session.close()
        for method, path, body in (("post", "manifest", {"documents": []}), ("put", "documents", {"documents": []}),
                                   ("put", "sharing", {"share": True})):
            resp = getattr(self.client, method)(f"{API}/sources/{source_id}/{path}", headers=self._headers(), json=body)
            self.assertEqual(resp.status_code, 404, path)
        self.assertEqual(self.client.delete(f"{API}/sources/{source_id}", headers=self._headers()).status_code, 404)
        self.assertEqual(self.client.get(f"{API}/sources", headers=self._headers()).json()["sources"], [])
        self.assertEqual(self.client.get(f"{API}/sources", headers=self._headers("99")).status_code // 100, 4)

    def test_only_the_owners_runs_search_it_until_it_is_shared(self):
        source_id = self._make("My notes")["id"]
        self._send(source_id, _doc("a.md", "Our refund policy: refunds take 14 days."))
        self.assertEqual(self._search(MEMBER), ["My notes"])
        self.assertEqual(self._search("someone@else"), [])
        self.assertEqual(self._search(None), [])
        # The agent's tool, with the run's user
        from shared.utils.tools.knowledge_tools import create_knowledge_tools_from_config
        tool = create_knowledge_tools_from_config({"tool_config": {"knowledge": True}, "project_id": 1})[0]
        found = tool("refund policy", tool_context=SimpleNamespace(user_id=MEMBER))
        self.assertEqual([r["source"] for r in found["results"]], ["My notes"])
        self.assertEqual(tool("refund policy", tool_context=SimpleNamespace(user_id="x"))["results"], [])
        # The admin's page: listed with its owner, documents and Try kept from them
        admin = _platform_admin(1)
        listed = self.client.get(f"{ADMIN_API}/sources", headers=admin).json()["sources"]
        mine, = [s for s in listed if s["id"] == source_id]
        self.assertEqual((mine["kind"], mine["owner_user_id"], mine["sharing"]), ("client", MEMBER, None))
        self.assertEqual(self.client.get(f"{ADMIN_API}/sources/{source_id}/documents", headers=admin).status_code, 404)
        tried = self.client.post(f"{ADMIN_API}/search", headers=admin,
                                 json={"project_id": 1, "query": "refund policy"}).json()["results"]
        self.assertEqual(tried, [])
        # Sharing: the owner asks, then an admin allows
        sharing = f"{ADMIN_API}/sources/{source_id}/sharing"
        self.assertEqual(self.client.post(sharing, headers=admin, json={"allow": True}).status_code, 409)
        asked = self.client.put(f"{API}/sources/{source_id}/sharing", headers=self._headers(), json={"share": True})
        self.assertEqual(asked.json()["sharing"], "requested")
        self.assertEqual(self._search("someone@else"), [])
        self.assertEqual(self.client.post(sharing, headers=admin, json={"allow": True}).json()["sharing"], "yes")
        self.assertEqual(self._search("someone@else"), ["My notes"])
        self.assertEqual(self.client.get(f"{ADMIN_API}/sources/{source_id}/documents", headers=admin).status_code, 200)
        # The owner takes it back
        self.client.put(f"{API}/sources/{source_id}/sharing", headers=self._headers(), json={"share": False})
        self.assertEqual(self._search("someone@else"), [])
        from shared.utils import audit_service
        actions = [c.args[1] for c in audit_service.log.call_args_list if c.kwargs.get("resource_id") == str(source_id)]
        self.assertEqual(actions.count("knowledge_source.sharing"), 3)
        self.assertIn("knowledge_source.create", actions)

    def test_never_carried(self):
        self._make()
        session = database_client.get_database_client().get_session()
        try:
            used = knowledge_carry.used_sources(session, 1, [json.dumps({"knowledge": True})])
        finally:
            session.close()
        self.assertEqual([s for s in used if s.kind == "client"], [])

    def test_deleted_by_its_owner(self):
        source_id = self._make()["id"]
        self._send(source_id, _doc("a.md", "text"))
        self.assertEqual(self.client.delete(f"{API}/sources/{source_id}", headers=self._headers()).json(),
                         {"deleted": source_id, "documents": 1})
        self.assertEqual(self.client.get(f"{API}/sources", headers=self._headers()).json()["sources"], [])


if __name__ == "__main__":
    unittest.main()
