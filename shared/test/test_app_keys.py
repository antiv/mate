"""
Keys for client apps (#649, part 1): a key that may be inside an app opens /v1 for the
agents it was made for and nothing else, isn't a person, keeps the app's users apart,
has a limit of its own, and is replaced while older versions keep theirs.
"""

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import patch

from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

import auth_server
from server import openai_routes
from shared.test.test_cross_workspace import A, A_ROOT, ALICE, B, B_ROOT, BOB, _TwoWorkspaces, _signed_in
from shared.utils import client_apps, end_users, rate_limit_service
from shared.utils.agent_cleanup import delete_agent_rows, rename_agent_rows
from shared.utils.models import (
    AgentConfig, ApprovalRequest, AuditLog, ClientApp, ClientAppAgent, ClientAppKey, PersonMemory, RateLimitConfig,
    TokenUsageLog, User, WidgetApiKey, Workspace,
)
from shared.utils.person_memory import person_of_run, via_of
from shared.utils.rbac_middleware import RBACMiddleware
from shared.utils.tools.subagent_delegation_tool import _parent_effective_tools
from shared.utils.tools.tool_factory import ToolFactory
from shared.utils.workspaces import is_reserved_user_id

B_SUB, B_OTHER = "zz_ws_b_sub", "zz_ws_b_other"
API = "/dashboard/api/client-apps"
HI = [{"role": "user", "content": "Read this invoice"}]


class _Apps(_TwoWorkspaces):
    """Workspace B with two exposed root agents, both open to apps, and an agent runtime
    that records what it is asked to run."""

    def setUp(self):
        super().setUp()
        session = self.Session()
        session.query(RateLimitConfig).delete()
        session.query(ClientAppKey).delete()
        session.query(ClientApp).delete()
        session.query(AgentConfig).filter(AgentConfig.name.in_([B_ROOT, A_ROOT, B_SUB])).update(
            {"allowed_for_roles": '["user", "client_app"]'}, synchronize_session=False)
        session.add(AgentConfig(name=B_OTHER, type="llm", model_name="m", project_id=self.ids["project_b"],
                                disabled=False, expose_as_model=True, allowed_for_roles='["client_app"]'))
        session.commit()
        session.close()
        self.runs: List[Dict[str, Any]] = []

        async def runtime(client, payload, client_tools, tracker, outcome):
            self.runs.append(payload)
            yield "text", "ok"

        async def no_session(client, base, agent, user_id, session_id):
            return openai_routes._SessionState(False, set())

        for patcher in (patch.object(openai_routes, "_stream_turn", runtime),
                        patch.object(openai_routes, "_session_state", no_session),
                        patch.dict(os.environ, {"RATE_LIMIT_ENABLED": "false"}),
                        patch.dict(rate_limit_service._request_timestamps, clear=True),
                        patch.object(end_users, "_value_key", None), patch.object(end_users, "_ip_key", None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.bob = TestClient(auth_server.app, cookies=_signed_in(BOB, B))
        self.anyone = TestClient(auth_server.app)

    def _new_app(self, *agents: str, name: str = "Invoices") -> int:
        response = self.bob.post(API, json={"name": name, "agents": list(agents or [B_ROOT])})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["app"]["id"]

    def _new_key(self, app_id: int, name: str = "1.0") -> str:
        response = self.bob.post(f"{API}/{app_id}/keys", json={"name": name})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["secret"]

    def _app(self, app_id: int) -> Dict[str, Any]:
        return next(a for a in self.bob.get(API).json()["apps"] if a["id"] == app_id)

    def _models(self, key: str) -> Any:
        response = self.anyone.get("/v1/models", headers={"Authorization": f"Bearer {key}"})
        return [m["id"] for m in response.json()["data"]] if response.status_code == 200 else response.status_code

    def _chat(self, key: str, agent: str = B_ROOT, messages: Any = None, headers: Optional[Dict] = None,
              **body: Any) -> Any:
        return self.anyone.post("/v1/chat/completions", json={"model": agent, "messages": messages or HI, **body},
                                headers={"Authorization": f"Bearer {key}", **(headers or {})})

    def _edit(self, name: str, **values: Any) -> None:
        session = self.Session()
        session.query(AgentConfig).filter_by(name=name).update(values)
        session.commit()
        session.close()


class TestWhatAKeyReaches(_Apps):

    def test_only_the_agents_chosen(self):
        key = self._new_key(self._new_app(B_ROOT))
        self.assertEqual(self._models(key), [B_ROOT])
        self.assertEqual(self._chat(key).status_code, 200)
        # Exposed too, in the app's workspace and in another; a sub-agent; no agent
        for agent in (B_OTHER, A_ROOT, B_SUB, "nobody"):
            self.assertEqual(self._chat(key, agent).status_code, 404, agent)
        self.assertEqual([run["app_name"] for run in self.runs], [B_ROOT])

    def test_an_agent_taken_from_the_app_stops_answering_it(self):
        app_id = self._new_app(B_ROOT, B_OTHER)
        key = self._new_key(app_id)
        self.assertEqual(sorted(self._models(key)), [B_OTHER, B_ROOT])
        self.bob.put(f"{API}/{app_id}", json={"name": "Invoices", "agents": [B_OTHER]})
        self.assertEqual(self._chat(key).status_code, 404)
        self.assertEqual(self._chat(key, B_OTHER).status_code, 200)

    def test_an_agent_no_longer_exposed_or_disabled_is_not_reached(self):
        key = self._new_key(self._new_app())
        for change in ({"expose_as_model": False}, {"expose_as_model": True, "disabled": True}):
            self._edit(B_ROOT, **change)
            self.assertEqual(self._models(key), [])
            self.assertEqual(self._chat(key).status_code, 404)

    def test_the_workspace_header_doesn_t_move_a_key(self):
        key = self._new_key(self._new_app())
        response = self._chat(key, A_ROOT, headers={"X-MATE-Workspace": str(A)})
        self.assertEqual(response.status_code, 404)

    def test_a_suspended_workspace_s_key_stops(self):
        key = self._new_key(self._new_app())
        session = self.Session()
        session.query(Workspace).filter_by(id=B).update({"suspended_at": datetime.now(timezone.utc)})
        session.commit()
        session.close()
        self.assertEqual(self._models(key), 401)

    def test_no_other_route_takes_a_key(self):
        """Everywhere but on /v1 the key is worth what a made-up token is."""
        key = self._new_key(self._new_app())
        paths = {ctx.path for ctx in iter_route_contexts(auth_server.app.routes)
                 if ctx.path and "GET" in (getattr(ctx.original_route, "methods", None) or ())}
        paths = {p.replace("{agent_name}", B_ROOT) for p in paths}
        paths = sorted(p for p in paths if "{" not in p and not p.startswith("/v1/"))
        self.assertGreater(len(paths), 60)
        client = TestClient(auth_server.app, follow_redirects=False, raise_server_exceptions=False)
        for path in [*paths, f"/apps/{B_ROOT}/users/{BOB}/sessions"]:
            with self.subTest(path=path):
                answers = [client.get(path, headers={"Authorization": f"Bearer {token}"}).status_code
                           for token in (key, "mate_app_made_up")]
                self.assertEqual(answers[0], answers[1])
                if path.startswith("/dashboard/api/"):
                    self.assertNotEqual(answers[0], 200)
        for path in ("/run_sse", f"/agents/{B_ROOT}/mcp/tools/list", API):
            response = client.post(path, headers={"Authorization": f"Bearer {key}"}, json={
                "app_name": B_ROOT, "user_id": BOB, "session_id": "s", "new_message": {"parts": [{"text": "x"}]}})
            self.assertIn(response.status_code, (302, 303, 307, 401, 403), path)

    def test_a_person_s_token_still_works(self):
        from shared.test.test_cross_workspace import PATS
        self.assertEqual(self._chat(PATS[BOB]).status_code, 200)
        self.assertEqual(self.runs[0]["user_id"], BOB)


class TestNotAPerson(_Apps):

    def test_a_run_has_a_user_of_its_own(self):
        app_id = self._new_app()
        self._chat(self._new_key(app_id), user="u-1")
        user_id = self.runs[0]["user_id"]
        self.assertRegex(user_id, rf"^client_app_{app_id}_[0-9a-f]{{32}}$")
        self.assertNotIn("u-1", json.dumps(self.runs))
        self.assertTrue(is_reserved_user_id(user_id))

    def test_the_role_decides_and_no_admin_s_does(self):
        app_id = self._new_app()
        user_id = client_apps.anonymous_user(app_id)
        rbac = RBACMiddleware()

        def allowed(agent: str, *roles: str) -> bool:
            return rbac.check_agent_access(user_id, {"name": agent, "allowed_for_roles": list(roles)})[0]

        self.assertTrue(allowed(B_ROOT, "client_app"))
        self.assertFalse(allowed(B_ROOT, "user", "admin", "widget"))
        self.assertFalse(allowed(B_ROOT))
        # Another workspace's agent, and an app that is gone
        self.assertFalse(allowed(A_ROOT, "client_app"))
        self.bob.delete(f"{API}/{app_id}")
        self.assertFalse(allowed(B_ROOT, "client_app"))
        session = self.Session()
        self.assertEqual(session.query(User).filter_by(user_id=user_id).one().get_roles(), ["client_app"])
        session.close()

    def test_an_agent_closed_to_apps_says_what_to_change(self):
        key = self._new_key(self._new_app())
        self._edit(B_ROOT, allowed_for_roles='["user"]')
        response = self._chat(key)
        self.assertEqual(response.status_code, 403)
        self.assertIn("client_app", response.json()["detail"])
        self.assertEqual(self.runs, [])
        agents = {a["name"]: a for a in self.bob.get(API).json()["agents"]}
        self.assertEqual(agents[B_ROOT]["closed_to_apps"], [B_ROOT])

    def test_memories_are_the_app_s_users(self):
        app_id = self._new_app()
        self._chat(self._new_key(app_id), user="u-1")
        run = self.runs[0]
        person = person_of_run(run["custom_metadata"][end_users.METADATA_KEY], run["user_id"])
        self.assertTrue(person)
        self.assertEqual(via_of(person, run["user_id"]), ("app", f"client_app_{app_id}"))


class TestUsersAreKeptApart(_Apps):

    def setUp(self):
        super().setUp()
        self.key = self._new_key(self._new_app())

    def _place(self, **kwargs: Any) -> tuple:
        self.assertEqual(self._chat(self.key, **kwargs).status_code, 200)
        return self.runs[-1]["user_id"], self.runs[-1]["session_id"]

    def test_two_named_users_with_the_same_words(self):
        ann, ben = self._place(user="ann"), self._place(headers={"X-MATE-End-User": "ben"})
        self.assertNotEqual(ann[0], ben[0])
        self.assertNotEqual(ann[1], ben[1])
        self.assertEqual(self._place(user="ann"), ann)

    def test_the_same_user_of_two_apps(self):
        ann = self._place(user="ann")
        self.key = self._new_key(self._new_app(name="Second"))
        self.assertNotEqual(self._place(user="ann"), ann)

    def test_unnamed_users_with_the_same_words_share_nothing(self):
        first, second = self._place(), self._place()
        self.assertNotEqual(first[1], second[1])
        self.assertEqual(end_users.of_metadata(self.runs[-1]["custom_metadata"])[:3], "ip:")

    def test_an_unnamed_user_s_history_is_replayed(self):
        self._place(messages=[*HI, {"role": "assistant", "content": "Total is 40"},
                              {"role": "user", "content": "In euros?"}])
        sent = json.dumps(self.runs[-1]["new_message"])
        self.assertIn("Total is 40", sent)
        self.assertIn("In euros?", sent)

    def test_a_named_conversation_goes_on(self):
        header = {"X-MATE-Conversation-Id": "c-1"}
        self.assertEqual(self._place(headers=header), self._place(headers=header))
        self.assertNotEqual(self._place(headers=header, user="ann"), self._place(headers=header, user="ben"))


class TestTheKeys(_Apps):

    def test_a_key_is_shown_once_and_kept_as_a_hash(self):
        app_id = self._new_app()
        key = self._new_key(app_id)
        self.assertTrue(key.startswith("mate_app_"))
        self.assertNotIn(key, self.bob.get(API).text)
        session = self.Session()
        row = session.query(ClientAppKey).one()
        self.assertEqual(row.key_hash, client_apps.hash_key(key))
        self.assertTrue(key.startswith(row.key_prefix))
        self.assertLess(len(row.key_prefix), 20)
        self.assertNotIn(key, " ".join(str(a.details) for a in session.query(AuditLog)))
        session.close()

    def test_an_old_key_works_until_it_is_revoked(self):
        app_id = self._new_app()
        old, new = self._new_key(app_id, "1.0"), self._new_key(app_id, "2.0")
        ann = [self._chat(key, user="ann").status_code for key in (old, new)]
        self.assertEqual(ann, [200, 200])
        # The user keeps their conversation when the app updates
        self.assertEqual(self.runs[0]["session_id"], self.runs[1]["session_id"])
        old_id = next(k["id"] for k in self._app(app_id)["keys"] if k["name"] == "1.0")
        self.assertEqual(self.bob.delete(f"{API}/{app_id}/keys/{old_id}").status_code, 200)
        self.assertEqual((self._models(old), self._models(new)), (401, [B_ROOT]))

    def test_when_a_key_was_last_used(self):
        app_id = self._new_app()
        old, _ = self._new_key(app_id, "1.0"), self._new_key(app_id, "2.0")
        self._models(old)
        used = {k["name"]: k["last_used_at"] for k in self._app(app_id)["keys"]}
        self.assertTrue(used["1.0"].endswith("Z"))
        self.assertIsNone(used["2.0"])
        # Again within the minute: not written again; later: it is
        self._models(old)
        self.assertEqual(self._app(app_id)["keys"][1]["last_used_at"], used["1.0"])
        session = self.Session()
        earlier = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
        session.query(ClientAppKey).filter_by(name="1.0").update({"last_used_at": earlier})
        session.commit()
        session.close()
        self._models(old)
        self.assertGreater(self._app(app_id)["keys"][1]["last_used_at"], used["1.0"])

    def test_a_key_of_another_app_of_the_workspace_isn_t_revoked_through_this_one(self):
        first, second = self._new_app(), self._new_app(name="Second")
        self._new_key(second)
        key_id = self._app(second)["keys"][0]["id"]
        self.assertEqual(self.bob.delete(f"{API}/{first}/keys/{key_id}").status_code, 404)

    def test_deleting_an_app(self):
        app_id, other = self._new_app(), self._new_app(name="Second")
        key, others = self._new_key(app_id), self._new_key(other)
        session = self.Session()
        session.add_all([
            RateLimitConfig(scope="app", scope_id=str(app_id), workspace_id=B, tokens_per_day=1),
            *(PersonMemory(workspace_id=B, agent_name=B_ROOT, person="id:" + "c" * 32, via="app",
                           via_id=f"client_app_{i}", content="x", expires_at=datetime.now(timezone.utc))
              for i in (app_id, other))])
        session.commit()
        self.assertEqual(self.bob.delete(f"{API}/{app_id}").status_code, 200)
        self.assertEqual((self._models(key), self._models(others)), (401, [B_ROOT]))
        session.expire_all()
        self.assertEqual(session.query(RateLimitConfig).filter_by(scope="app").count(), 0)
        self.assertEqual([m.via_id for m in session.query(PersonMemory).filter_by(via="app")], [f"client_app_{other}"])
        self.assertEqual({a.app_id for a in session.query(ClientAppAgent)}, {other})
        actions = [a.action for a in session.query(AuditLog).filter_by(resource_type="client_app", workspace_id=B)]
        self.assertEqual(sorted(set(actions)), ["client_app.create", "client_app.delete", "client_app_key.create"])
        session.close()

    def test_bad_requests(self):
        for body in ({"name": " ", "agents": [B_ROOT]}, {"name": "x", "agents": []}):
            self.assertEqual(self.bob.post(API, json=body).status_code, 400, body)
        for agent in (A_ROOT, B_SUB, "nobody"):
            self.assertEqual(self.bob.post(API, json={"name": "x", "agents": [agent]}).status_code, 404, agent)

    def test_a_member_who_is_no_admin_is_refused(self):
        alice = TestClient(auth_server.app, cookies=_signed_in(ALICE, A))
        self.assertEqual(alice.get(API).status_code, 403)
        self.assertEqual(alice.post(API, json={"name": "x", "agents": [A_ROOT]}).status_code, 403)

    def test_the_page(self):
        self.assertIn("app-keys-page.js", self.bob.get("/dashboard/app-keys").text)
        alice = TestClient(auth_server.app, cookies=_signed_in(ALICE, A), follow_redirects=False)
        self.assertEqual(alice.get("/dashboard/app-keys").status_code, 302)


class TestCodeExecutor(_Apps):

    CODE = json.dumps({"code_executor": True})

    def setUp(self):
        super().setUp()
        # A widget key bars it too
        session = self.Session()
        session.query(WidgetApiKey).delete()
        session.commit()
        session.close()

    def _runs_code(self, name: str) -> bool:
        with patch("shared.utils.tools.tool_factory.may_use", return_value=True):
            return ToolFactory.code_executor_allowed({"name": name, "project_id": self.ids["project_b"]})

    def test_an_agent_whose_tree_runs_code_is_refused(self):
        for name in (B_ROOT, B_SUB):
            self._edit(name, tool_config=self.CODE)
            response = self.bob.post(API, json={"name": "x", "agents": [B_ROOT]})
            self.assertEqual(response.status_code, 400, name)
            self.assertIn(name, response.json()["detail"])
            self._edit(name, tool_config=None)

    def test_a_graph_reaches_the_agents_it_names(self):
        self._edit(B_ROOT, type="graph", planner_config=json.dumps({"edges": [["START", B_OTHER]]}))
        self._edit(B_OTHER, tool_config=self.CODE)
        response = self.bob.post(API, json={"name": "x", "agents": [B_ROOT]})
        self.assertEqual(response.status_code, 400)
        self.assertIn(B_OTHER, response.json()["detail"])
        self._edit(B_OTHER, tool_config=None)
        self._new_app()
        self.assertFalse(self._runs_code(B_OTHER))

    def test_code_added_later_isn_t_run(self):
        self.assertTrue(self._runs_code(B_ROOT) and self._runs_code(B_SUB))
        app_id = self._new_app()
        self.assertFalse(self._runs_code(B_ROOT) or self._runs_code(B_SUB))
        self.assertTrue(self._runs_code(B_OTHER))
        # Nor handed to a sub-agent it makes at run time
        self.assertEqual(_parent_effective_tools({"code_executor": True}, B_SUB), set())
        self.bob.delete(f"{API}/{app_id}")
        self.assertTrue(self._runs_code(B_SUB))

    def test_a_loop_of_parents_ends(self):
        self._edit(B_ROOT, parent_agents=json.dumps([B_SUB]))
        self.assertTrue(self._runs_code(B_SUB))

    def test_a_failed_check_refuses(self):
        with patch("shared.utils.client_apps.reached_by_app", side_effect=RuntimeError("down")):
            self.assertFalse(self._runs_code(B_OTHER))


class TestTheAppLimit(_Apps):

    def setUp(self):
        super().setUp()
        self.app_id = self._new_app()
        self.key = self._new_key(self.app_id)
        patcher = patch.dict(os.environ, {"RATE_LIMIT_ENABLED": "true"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _limit(self, app_id: Optional[int] = None, **limits: Any) -> int:
        return self.bob.post("/dashboard/api/rate-limits", json={
            "scope": "app", "scope_id": str(app_id or self.app_id), "action_on_limit": "block", **limits}).status_code

    def _use(self, user_id: str, tokens: int, workspace_id: int = B) -> None:
        session = self.Session()
        session.add(TokenUsageLog(request_id="r", session_id="s", user_id=user_id, agent_name=B_ROOT, model_name="m",
                                  status="SUCCESS", prompt_tokens=tokens, response_tokens=0,
                                  workspace_id=workspace_id, timestamp=datetime.now(timezone.utc)))
        session.commit()
        session.close()

    def test_requests_count_every_user_and_key_together(self):
        self.assertEqual(self._limit(requests_per_minute=2), 200)
        second = self._new_key(self.app_id, "2.0")
        self.assertEqual([self._chat(self.key, user="ann").status_code, self._chat(second, user="ben").status_code,
                          self._chat(self.key).status_code], [200, 200, 429])
        # The agent's other callers go on: another app, a person
        other = self._new_key(self._new_app(name="Second"))
        self.assertEqual(self._chat(other).status_code, 200)

    def test_tokens_count_the_app_s_users_only(self):
        self._limit(tokens_per_day=100)
        self._use(f"client_app_{self.app_id}0_x", 500)
        self._use(f"clientXapp_{self.app_id}_x", 500)
        self._use(f"client_app_{self.app_id}_x", 500, workspace_id=A)
        self._use(BOB, 500)
        self._use(f"client_app_{self.app_id}_x", 60)
        self.assertEqual(self._chat(self.key).status_code, 200)
        self._use(f"client_app_{self.app_id}_y", 50)
        response = self._chat(self.key)
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response.headers)
        usage = self.bob.get("/dashboard/api/rate-limits/usage", params={"app_id": self.app_id}).json()
        self.assertEqual((usage["tokens_last_day"], usage["requests_last_min"]), (110, 1))

    def test_the_agent_s_limit_applies_too(self):
        self.bob.post("/dashboard/api/rate-limits", json={
            "scope": "agent", "scope_id": B_ROOT, "tokens_per_day": 10, "action_on_limit": "block"})
        self._use(BOB, 20)
        self.assertEqual(self._chat(self.key).status_code, 429)

    def test_the_routes_keep_to_the_workspace_and_to_requests_and_tokens(self):
        session = self.Session()
        theirs = ClientApp(workspace_id=A, name="theirs")
        session.add(theirs)
        session.commit()
        theirs_id = theirs.id
        session.close()
        self.assertEqual(self._limit(theirs_id, requests_per_minute=1), 404)
        self.assertEqual(self.bob.get("/dashboard/api/rate-limits/usage", params={"app_id": theirs_id}).status_code, 404)
        for limit in ({"usd_per_day": 1.0}, {"max_tokens_per_request": 5}, {"block_unpriced": True}):
            self.assertEqual(self._limit(**limit), 400, limit)


class TestWithTheAgent(_Apps):
    """An app follows its agent's rename, and loses one that is deleted."""

    def test_a_rename(self):
        key = self._new_key(self._new_app())
        session = self.Session()
        session.query(AgentConfig).filter_by(name=B_ROOT).update({"name": "zz_ws_b_new"})
        self.assertEqual(rename_agent_rows(session, B_ROOT, "zz_ws_b_new")["client_app_agents"], 1)
        session.commit()
        session.close()
        self.assertEqual(self._models(key), ["zz_ws_b_new"])

    def test_a_deletion(self):
        key = self._new_key(self._new_app())
        session = self.Session()
        self.assertEqual(delete_agent_rows(session, [B_ROOT])["client_app_agents"], 1)
        session.commit()
        session.close()
        # The row of the agent is still there: a new agent of the name isn't the app's
        self.assertEqual(self._models(key), [])

    def test_a_move_to_another_workspace(self):
        from shared.utils.agent_move import move_tree
        key = self._new_key(self._new_app(name="Invoices"))
        session = self.Session()
        session.query(ApprovalRequest).update({"status": "approved"})  # an open one keeps an agent
        result = move_tree(session, B_ROOT, self.ids["project_a"], platform_admin=True, apply=True)
        self.assertEqual(result["blocked"], [])
        session.commit()
        self.assertEqual(result["client_apps_left"], [{"agent": B_ROOT, "app": "Invoices"}])
        self.assertEqual(session.query(ClientAppAgent).count(), 0)
        session.close()
        self.assertEqual(self._models(key), [])
        self.assertEqual(self._chat(key).status_code, 404)
