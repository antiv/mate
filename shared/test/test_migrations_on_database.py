#!/usr/bin/env python3
"""
Every migration, on a real database: an empty one, and one of the last release with rows.

On SQLite in the ordinary tests. CI runs it on PostgreSQL and MySQL too, with
MATE_MIGRATIONS_URL set to a server on which it may create and drop databases.
"""

import json
import os
import sys
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import patch

from sqlalchemy import column as sql_column, create_engine, inspect, select, table as sql_table, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from shared.utils import models
from shared.utils.migration_system import MigrationSystem

URL = os.getenv("MATE_MIGRATIONS_URL")
# The last migration of the last release (2.6.0), from which an installation upgrades
RELEASED = 85


def _attempt(store: Any, key: Any, expected: str, value: str) -> bool:
    """Whether this writer replaced the value. A database that refuses one of two
    transactions at once (a deadlock, a locked SQLite file) means it didn't."""
    from sqlalchemy.exc import OperationalError
    try:
        return store._compare_and_set(key, expected, value, None)
    except OperationalError:
        return False


class TestMigrationsOnDatabase(unittest.TestCase):

    def setUp(self) -> None:
        if URL:
            server = create_engine(URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
            name = f"mate_test_{uuid.uuid4().hex[:12]}"
            self._execute(server, f"CREATE DATABASE {name}")
            self.addCleanup(self._execute, server, f"DROP DATABASE {name}")
            url = make_url(URL).set(database=name)
        else:
            folder = tempfile.TemporaryDirectory()
            self.addCleanup(folder.cleanup)
            url = make_url("sqlite:///" + os.path.join(folder.name, "mate.db"))
        self.engine = create_engine(url, poolclass=NullPool)
        self.migrations = MigrationSystem(database_client=SimpleNamespace(_engine=self.engine))
        self.files = self.migrations._get_migration_files()

    @staticmethod
    def _execute(engine: Engine, statement: str) -> None:
        with engine.connect() as connection:
            connection.execute(text(statement))

    def _migrate(self, up_to: Optional[int] = None) -> None:
        """Applies the migrations; fails on a statement that failed and was passed over."""
        files = [f for f in self.files if up_to is None or int(f[0]) <= up_to]
        with patch.object(self.migrations, "_get_migration_files", return_value=files), \
                self.assertLogs("shared.utils.migration_system", level="INFO") as logs:
            done = self.migrations.run_migrations()
        failed = [r.getMessage() for r in logs.records if r.levelname in ("WARNING", "ERROR")]
        self.assertEqual(failed, [])
        self.assertTrue(done)
        with self.engine.connect() as connection:
            applied = [row[0] for row in connection.execute(text("SELECT version FROM schema_migrations"))]
        self.assertEqual(sorted(applied), sorted(f[0] for f in files))

    def _assert_holds_the_models(self) -> None:
        database = inspect(self.engine)
        missing: List[str] = []
        for table in models.Base.metadata.sorted_tables:
            if not database.has_table(table.name):
                missing.append(table.name)
                continue
            columns = {c["name"] for c in database.get_columns(table.name)}
            missing += [f"{table.name}.{c.name}" for c in table.columns if c.name not in columns]
        self.assertEqual(missing, [])
        with Session(self.engine) as session:
            for mapper in models.Base.registry.mappers:
                session.execute(select(mapper.class_).limit(1)).all()

    def test_empty_database(self) -> None:
        self._migrate()
        self._assert_holds_the_models()
        self._migrate()  # again: nothing to do

    def test_database_of_the_last_release_with_rows(self) -> None:
        self._migrate(up_to=RELEASED)
        before = self._fill()
        self._migrate()
        self._assert_holds_the_models()
        after = self._rows(before)
        for agent in before["agents_config"]:  # V086 gives the creative agent another image model
            if agent["name"] == "creative_agent":
                agent["tool_config"] = agent["tool_config"].replace("gemini-2.5-flash-image",
                                                                    "gemini-3.1-flash-lite-image")
        self.assertEqual(after, before)

    def test_agents_from_before_2_5_keep_the_profile_tools(self) -> None:
        """V071: "user_profile": true is added to each agent's tool_config, whatever its shape."""
        self._migrate(up_to=70)
        stored = {
            "none": None,
            "empty": "",
            "empty_object": "{}",
            "spaced_object": "{ \n }",
            "compact": '{"memory_blocks":true}',
            "pretty": '{\n  "memory_blocks": true,\n  "mcp": {"a": "b"}\n}',
            "own_choice": '{"user_profile": {"enabled": false}}',
        }
        with self.engine.begin() as db:
            project = db.execute(text("SELECT MIN(id) FROM projects")).scalar()
            for name, tool_config in stored.items():
                db.execute(text("INSERT INTO agents_config (name, type, model_name, project_id, tool_config) "
                                "VALUES (:name, 'llm', 'openrouter/x/y', :project, :tool_config)"),
                           {"name": f"v71_{name}", "project": project, "tool_config": tool_config})
        self._migrate()
        with self.engine.connect() as db:
            found = dict(db.execute(text("SELECT name, tool_config FROM agents_config "
                                         "WHERE name LIKE 'v71_%'")).all())
        configs = {name[len("v71_"):]: json.loads(value) for name, value in found.items()}
        self.assertEqual(configs, {
            "none": {"user_profile": True},
            "empty": {"user_profile": True},
            "empty_object": {"user_profile": True},
            "spaced_object": {"user_profile": True},
            "compact": {"user_profile": True, "memory_blocks": True},
            "pretty": {"user_profile": True, "memory_blocks": True, "mcp": {"a": "b"}},
            "own_choice": {"user_profile": {"enabled": False}},
        })

    def test_the_creative_agents_model(self) -> None:
        """V085: the model V003 gave the creative agent is replaced, one an administrator chose isn't."""
        def model() -> str:
            with self.engine.connect() as db:
                return db.execute(text("SELECT model_name FROM agents_config WHERE name = 'creative_agent'")).scalar()

        self._migrate(up_to=84)
        self.assertEqual(model(), "openrouter/google/gemini-2.5-flash")
        self._migrate()
        self.assertEqual(model(), "openrouter/google/gemini-3.5-flash-lite")

    def test_a_creative_agent_with_another_model_keeps_it(self) -> None:
        self._migrate(up_to=84)
        with self.engine.begin() as db:
            db.execute(text("UPDATE agents_config SET model_name = 'openai/gpt-4o' WHERE name = 'creative_agent'"))
        self._migrate()
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT model_name FROM agents_config "
                                             "WHERE name = 'creative_agent'")).scalar(), "openai/gpt-4o")

    def test_the_creative_agents_image_model(self) -> None:
        """V086: the image model V003 gave the creative agent is replaced, in whatever form
        its settings were saved, and one an administrator chose isn't."""
        old, new = "openrouter/google/gemini-2.5-flash-image", "openrouter/google/gemini-3.1-flash-lite-image"

        def settings() -> Dict[str, Any]:
            with self.engine.connect() as db:
                return json.loads(db.execute(text("SELECT tool_config FROM agents_config "
                                                  "WHERE name = 'creative_agent'")).scalar())

        self._migrate(up_to=85)
        self.assertEqual(settings()["image_tools"], {"model": old})
        with self.engine.begin() as db:
            db.execute(text("UPDATE agents_config SET tool_config = :value WHERE name = 'creative_agent'"),
                       {"value": json.dumps({"image_tools": {"model": old}, "memory_blocks": True}, indent=2)})
        self._migrate()
        self.assertEqual(settings(), {"image_tools": {"model": new}, "memory_blocks": True})

    def test_a_creative_agent_with_another_image_model_keeps_it(self) -> None:
        self._migrate(up_to=85)
        with self.engine.begin() as db:
            db.execute(text("UPDATE agents_config SET tool_config = :value WHERE name = 'creative_agent'"),
                       {"value": '{"image_tools": {"model": "gpt-image-1"}}'})
        self._migrate()
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT tool_config FROM agents_config WHERE name = 'creative_agent'"))
                             .scalar(), '{"image_tools": {"model": "gpt-image-1"}}')

    def test_agents_with_the_code_executor_stay_on_the_server(self) -> None:
        """V088: their code runs on the server until an administrator chooses the sandbox."""
        self._migrate(up_to=87)
        stored = {
            "none": None,
            "empty": "",
            "broken": '{"code_executor": tru',
            "a_list": '["code_executor"]',
            "without": '{"browser": true}',
            "off": '{"code_executor": false}',
            "null": '{"code_executor": null}',
            "on": '{"browser": true, "code_executor": true}',
            "empty_settings": '{"code_executor": {}}',
            "timeout": '{\n  "code_executor": {"timeout": 60},\n  "note": "\u0107 \\u0107"\n}',
        }
        with self.engine.begin() as db:
            project = db.execute(text("SELECT MIN(id) FROM projects")).scalar()
            for name, tool_config in stored.items():
                db.execute(text("INSERT INTO agents_config (name, type, model_name, project_id, tool_config) "
                                "VALUES (:name, 'llm', 'openrouter/x/y', :project, :tool_config)"),
                           {"name": f"v88_{name}", "project": project, "tool_config": tool_config})
        self._migrate()
        with self.engine.connect() as db:
            found = {name[len("v88_"):]: value for name, value in db.execute(text(
                "SELECT name, tool_config FROM agents_config WHERE name LIKE 'v88_%'"))}
        changed = {name: json.loads(found.pop(name)) for name in ("on", "empty_settings", "timeout")}
        self.assertEqual(changed, {
            "on": {"browser": True, "code_executor": {"run_in": "server"}},
            "empty_settings": {"code_executor": {"run_in": "server"}},
            "timeout": {"code_executor": {"timeout": 60, "run_in": "server"}, "note": "\u0107 \u0107"},
        })
        self.assertEqual(found, {name: stored[name] for name in found})

    def test_the_hand_over_table(self) -> None:
        """V074 on this database (#587, 5): one open hand-over per conversation, any number
        of ended ones, and the first operator to take one wins."""
        from sqlalchemy.exc import IntegrityError
        from shared.utils import handoff
        self._migrate()

        def row(status: str, open_session: Optional[str]) -> models.Handoff:
            return models.Handoff(status=status, workspace_id=1, agent_name="bot", app_name="bot",
                                  user_id="someone", session_id="s-1", open_session=open_session,
                                  reason="tool")

        with Session(self.engine) as session:
            session.add_all([row("closed", None), row("expired", None), row("waiting", "s-1")])
            session.commit()
            waiting = session.query(models.Handoff.id).filter_by(status="waiting").scalar()
            session.add(row("waiting", "s-1"))
            with self.assertRaises(IntegrityError):
                session.commit()

        filters = (models.Handoff.workspace_id == 1,)
        with patch.object(handoff, "_session", lambda: Session(self.engine)), \
                patch.object(handoff, "_audit"):
            first = handoff.take(waiting, "ana@corp.com", filters)
            second = handoff.take(waiting, "bob@corp.com", filters)
            listed, total = handoff.listed(filters, open_only=True)
        self.assertEqual((first[0], first[1]["operator"]), (200, "ana@corp.com"))
        self.assertEqual(second, (409, "Another operator took it"))
        self.assertEqual((total, listed[0]["status"]), (1, "taken"))

    def test_the_channel_links_table(self) -> None:
        """V077 and V078 on this database (#587, 2.2, 2.5): any number of codes waiting to
        be sent (no account yet), one link per account in a workspace, and a code that is
        used once."""
        from datetime import datetime
        from sqlalchemy.exc import IntegrityError
        self._migrate()
        now = datetime(2026, 12, 20)

        def row(user_id: str, external_id: Optional[str], code_hash: Optional[str],
                workspace_id: Optional[int] = None) -> models.ChannelLink:
            return models.ChannelLink(platform="telegram", user_id=user_id, external_id=external_id,
                                      code_hash=code_hash, workspace_id=workspace_id, created_at=now)

        with Session(self.engine) as session:
            session.add_all([row("ana", None, "h1"), row("bob", None, "h2"), row("ana", "5001", None, 1),
                             row("bob", "5002", None, 1), row("bob", "5001", None, 2)])
            session.commit()
            session.add(row("bob", "5001", None, 1))
            with self.assertRaises(IntegrityError):
                session.commit()
            session.rollback()
            session.add(row("cy", None, "h1"))
            with self.assertRaises(IntegrityError):
                session.commit()

    def test_deleting_a_conversation(self) -> None:
        """V081 on this database (#649, 3): the spans written before get their conversation,
        and clear_records deletes its traces and clears the texts beside it."""
        from shared.utils import conversation_delete, handoff
        self._migrate(up_to=80)
        spans = {"1": {"gen_ai.conversation.id": "s-1"}, "2": {"gcp.vertex.agent.session_id": "s-1"},
                 "3": {"gen_ai.conversation.id": "s-2"}, "4": {}}
        with self.engine.begin() as db:
            for span_id, attributes in spans.items():
                db.execute(text("INSERT INTO trace_spans (trace_id, span_id, name, start_time, attributes) "
                                "VALUES (:t, :s, 'x', '2026-12-24 10:00:00', :a)"),
                           {"t": "t-2" if span_id == "3" else "t-1", "s": span_id, "a": json.dumps(attributes)})
        self._migrate()
        with self.engine.connect() as db:
            found = dict(db.execute(text("SELECT span_id, session_id FROM trace_spans")).all())
        self.assertEqual(found, {"1": "s-1", "2": "s-1", "3": "s-2", "4": None})

        with Session(self.engine) as session:
            session.add(models.Handoff(status="waiting", agent_name="bot", app_name="bot", user_id="u", session_id="s-1",
                                       open_session="k", reason="tool", summary="a secret"))
            session.commit()
        client = SimpleNamespace(get_session=lambda: Session(self.engine))
        with patch("shared.utils.database_client.get_database_client", return_value=client), \
                patch.object(handoff, "_audit"):
            conversation_delete.clear_records("bot", "u", "s-1")
        with Session(self.engine) as session:
            row = session.query(models.Handoff).one()
            self.assertEqual((row.status, row.open_session, row.summary), ("cancelled", None, None))
            self.assertEqual(session.execute(text("SELECT span_id FROM trace_spans")).scalars().all(), ["3"])

    def test_conversations_whose_time_is_up(self) -> None:
        """V082 on this database (#649, 3), with ADK's own tables beside MATE's: the pass
        finds the old conversations of both runtimes, and not one that waits."""
        from datetime import datetime, timedelta, timezone
        from google.adk.sessions.schemas import v1
        from shared.utils import conversation_retention as retention
        self._migrate()
        v1.Base.metadata.create_all(self.engine)
        self.addCleanup(v1.Base.metadata.drop_all, self.engine)
        now = datetime.now(timezone.utc)
        ages = {"old": 2, "older": 3, "held": 3, "new": 0.9}
        with Session(self.engine) as session:
            session.add(models.AgentConfig(
                name="kept_a_day", type="llm", project_id=session.query(models.Project.id).limit(1).scalar(),
                tool_config='{"conversations": {"retention_days": 1}}', conversation_retention_confirmed="1"))
            for name, age in ages.items():
                at = now - timedelta(days=age)
                # As the LangGraph session store and ADK's service write their times
                session.add(models.LangGraphSession(id=f"lg-{name}", app_name="kept_a_day", user_id="u",
                                                    updated_at=at))
                session.add(v1.StorageSession(id=f"adk-{name}", app_name="kept_a_day", user_id="u", state={},
                                              create_time=at.replace(tzinfo=None), update_time=at.replace(tzinfo=None)))
                if name == "held":
                    session.add(models.Handoff(status="taken", agent_name="kept_a_day", app_name="kept_a_day",
                                               user_id="u", session_id="lg-held", open_session="k", reason="tool"))
                    session.add(models.ApprovalRequest(
                        status="pending", approver="inbox", agent_name="kept_a_day", app_name="kept_a_day", user_id="u",
                        session_id="adk-held", confirmation_call_id="c", tool_name="pay"))
            session.commit()
        deleted = []
        client = SimpleNamespace(get_session=lambda: Session(self.engine))
        with patch("shared.utils.database_client.get_database_client", return_value=client), \
                patch("shared.utils.audit_service.get_database_client", return_value=client):
            count = retention.run_pass(lambda: self.engine, lambda *key: bool(deleted.append(key)) or True)
        self.assertEqual(count, 4)
        self.assertEqual(sorted(sid for *_, sid in deleted), ["adk-old", "adk-older", "lg-old", "lg-older"])

    def test_conversations_that_are_not_stored(self) -> None:
        """V083 on this database (#649, 3): written before the run, found by a tool's
        results, and gone after the pass."""
        from datetime import timedelta
        from shared.utils import unstored_conversations as unstored
        self._migrate()
        client = SimpleNamespace(get_session=lambda: Session(self.engine))
        with patch("shared.utils.database_client.get_database_client", return_value=client):
            for session_id in ("openai_once_1", "openai_once_2", "openai_once_1"):
                unstored.begin("bot", "u", session_id, "key")
            self.assertEqual(unstored.waiting_for_tools("bot", "u", "key"), ["openai_once_2", "openai_once_1"])
            unstored.end("bot", "u", "openai_once_1", unstored.CALLED_TOOLS)
            after = unstored._now() + timedelta(hours=2)
            self.assertEqual(unstored.run_pass(lambda *key: True, after), 1)
            self.assertEqual(unstored.waiting_for_tools("bot", "u", "key"), ["openai_once_1"])

    def test_the_account_connections_table(self) -> None:
        """V087 on this database (#672, 1.1): a value of the SDK's largest size fits, and of
        several writers that replace the same value one wins."""
        from concurrent.futures import ThreadPoolExecutor
        from cryptography.fernet import Fernet
        from mcp.client.oauth import AuthContext, StoreKey
        from shared.utils import account_connections as connections
        self._migrate()
        with self.engine.connect() as db:
            agent = db.execute(text("SELECT id FROM agents_config WHERE name = 'creative_agent'")).scalar()
        key = StoreKey(kind="tokens", context=AuthContext(
            server_url="https://calendar.example.com/mcp", user_id="ana", account=connections.account_of(agent)))
        store, large = connections.DatabaseOAuthStore(), "x" * 64_000
        with patch.object(connections, "_session", lambda: Session(self.engine)), \
                patch.dict(os.environ, {"MATE_SECRET_KEY": Fernet.generate_key().decode()}):
            self.assertTrue(store._compare_and_set(key, None, large, None))
            self.assertFalse(store._compare_and_set(key, None, "second", None))
            self.assertEqual(store._get(key), large)
            with ThreadPoolExecutor(6) as pool:
                won = list(pool.map(lambda n: _attempt(store, key, large, f"new {n}"), range(6)))
            self.assertEqual(won.count(True), 1, won)
            self.assertEqual(store._get(key), f"new {won.index(True)}")
            with Session(self.engine) as session:
                row = session.query(models.AccountConnection).one()
                self.assertEqual((row.user_id, row.agent_config_id, row.workspace_id, row.kind),
                                 ("ana", agent, 1, "tokens"))

    def _fill(self) -> Dict[str, List[Dict[str, Any]]]:
        """Rows in the tables a migration is likely to change. Only the columns this
        database has are written: a later model has more."""
        database = inspect(self.engine)
        with self.engine.begin() as db:
            def add(model: Any, **row: Any) -> None:
                table = model.__table__
                for column in table.columns:
                    if column.default is not None and column.default.is_scalar:
                        row.setdefault(column.name, column.default.arg)
                    elif column.default is not None and column.default.is_callable:
                        row.setdefault(column.name, column.default.arg(None))
                here = {c["name"] for c in database.get_columns(table.name)}
                row = {name: value for name, value in row.items() if name in here}
                plain = sql_table(table.name, *(sql_column(name, table.c[name].type) for name in row))
                db.execute(plain.insert().values(row))

            project = db.execute(text("SELECT MIN(id) FROM projects")).scalar()
            add(models.User, user_id="ana", roles='["user"]')
            add(models.WorkspaceMember, workspace_id=1, user_id="ana")
            add(models.WorkspaceProviderKey, workspace_id=1, provider="openrouter", api_key="sk-kept")
            add(models.AgentConfig, name="kept_root", type="llm", model_name="openrouter/x/y",
                instruction="Čuvaj 🙂", project_id=project, tool_config='{"memory_blocks": true}')
            agent = db.execute(text("SELECT id FROM agents_config WHERE name = 'kept_root'")).scalar()
            add(models.AgentConfigVersion, agent_config_id=agent, version_number=1,
                config_snapshot='{"name": "kept_root"}')
            add(models.AgentTrigger, name="kept", agent_name="kept_root", project_id=project, prompt="p",
                cron_expression="0 7 * * 1")
            add(models.ApprovalRequest, agent_name="kept_root", app_name="kept_root", user_id="ana",
                session_id="s", confirmation_call_id="c", tool_name="t", source="trigger")
            add(models.TokenUsageLog, request_id="r", agent_name="kept_root", model_name="openrouter/x/y",
                prompt_tokens=10, response_tokens=5, cost_usd=0.25, project_id=project, workspace_id=1)
        tables = ("users", "projects", "workspaces", "workspace_members", "workspace_provider_keys",
                  "agents_config", "agent_config_versions", "agent_triggers", "approval_requests",
                  "token_usage_logs")
        return self._rows({t: [dict.fromkeys(c["name"] for c in database.get_columns(t))] for t in tables})

    def _rows(self, like: Dict[str, List[Dict[str, Any]]]) -> Dict[str, List[Dict[str, Any]]]:
        quote = self.engine.dialect.identifier_preparer.quote
        with self.engine.connect() as db:
            rows = {}
            for table, example in like.items():
                columns = ", ".join(quote(c) for c in example[0])
                found = db.execute(text(f"SELECT {columns} FROM {quote(table)} ORDER BY id"))
                rows[table] = [dict(row._mapping) for row in found]
        self.assertTrue(all(rows.values()), {t: len(r) for t, r in rows.items()})
        return rows


if __name__ == "__main__":
    unittest.main()
