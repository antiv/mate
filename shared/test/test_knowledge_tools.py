#!/usr/bin/env python3
"""
The knowledge search tool (shared/utils/tools/knowledge_tools.py), on both runtimes.

Searches run on the tests' SQLite database by keyword (KNOWLEDGE_EMBEDDING_MODEL=off);
the ways of searching by meaning are test_knowledge_store's.
"""

import asyncio
import json
import os
import sys
import unittest
import uuid
from typing import Any, Dict, List
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from shared.utils import knowledge_store
from shared.utils.database_client import get_database_client
from shared.utils.models import (
    DEFAULT_WORKSPACE_ID, KnowledgeChunk, KnowledgeDocument, KnowledgeSource, Project, Workspace,
)
from shared.utils.tools.knowledge_tools import NOTE, create_knowledge_tools_from_config, knowledge_settings


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class TestSettings(unittest.TestCase):

    def test_off(self):
        self.assertIsNone(knowledge_settings(None))
        self.assertIsNone(knowledge_settings(False))

    def test_true_is_every_source_and_five_results(self):
        self.assertEqual(knowledge_settings(True), {"source_ids": None, "max_results": 5})
        self.assertEqual(knowledge_settings({}), {"source_ids": None, "max_results": 5})
        self.assertEqual(knowledge_settings({"source_ids": []}), {"source_ids": None, "max_results": 5})

    def test_sources_and_count(self):
        self.assertEqual(knowledge_settings({"source_ids": [3, "4", True, 7], "max_results": 8}),
                         {"source_ids": [3, 7], "max_results": 8})

    def test_count_is_brought_within_range(self):
        self.assertEqual(knowledge_settings({"max_results": 0})["max_results"], 1)
        self.assertEqual(knowledge_settings({"max_results": 500})["max_results"], knowledge_store.MAX_RESULTS)
        self.assertEqual(knowledge_settings({"max_results": "9"})["max_results"], 5)
        self.assertEqual(knowledge_settings({"max_results": True})["max_results"], 5)

    def test_source_ids_that_name_no_source_turn_it_off(self):
        # Never every source: an entry that names some searches only those (#555, 2.6)
        self.assertIsNone(knowledge_settings({"source_ids": 3}))
        self.assertIsNone(knowledge_settings({"source_ids": ["4", True]}))


class KnowledgeToolCase(unittest.TestCase):

    def setUp(self):
        self.session = get_database_client().get_session()
        self.addCleanup(self.session.close)
        for model in (KnowledgeChunk, KnowledgeDocument, KnowledgeSource):
            self.session.query(model).delete()
        self.session.execute(knowledge_store.text("DELETE FROM knowledge_chunks_fts"))
        self.session.commit()
        self.project_id = self.session.query(Project.id).filter_by(workspace_id=DEFAULT_WORKSPACE_ID).order_by(
            Project.id).first()[0]
        env = patch.dict(os.environ, {"KNOWLEDGE_EMBEDDING_MODEL": "off"})
        env.start()
        self.addCleanup(env.stop)

    def project(self, workspace_id: int) -> int:
        project = Project(name=f"knowledge-{uuid.uuid4().hex[:8]}", workspace_id=workspace_id)
        self.session.add(project)
        self.session.commit()
        self.addCleanup(self._delete, Project, project.id)
        return project.id

    def workspace(self) -> int:
        slug = f"knowledge-{uuid.uuid4().hex[:8]}"
        workspace = Workspace(name=slug, slug=slug)
        self.session.add(workspace)
        self.session.commit()
        self.addCleanup(self._delete, Workspace, workspace.id)
        return workspace.id

    def _delete(self, model: Any, row_id: int) -> None:
        self.session.query(model).filter(model.id == row_id).delete()
        self.session.commit()

    def source(self, name: str, documents: List[Dict[str, Any]], project_id: int = None,
               workspace_id: int = DEFAULT_WORKSPACE_ID) -> KnowledgeSource:
        source = KnowledgeSource(workspace_id=workspace_id, project_id=project_id or self.project_id,
                                 kind="upload", name=name, status="ok")
        self.session.add(source)
        self.session.commit()
        for i, document in enumerate(documents):
            knowledge_store.write_document(self.session, source, f"doc-{i}", document["content"],
                                           document.get("title"), document.get("url"))
        self.session.commit()
        return source

    def tool(self, value: Any, project_id: int = None):
        config = {"name": "helper", "project_id": project_id or self.project_id,
                  "tool_config": json.dumps({"knowledge": value})}
        tools = create_knowledge_tools_from_config(config)
        self.assertEqual([t.__name__ for t in tools], ["search_knowledge"])
        return tools[0]


class TestSearch(KnowledgeToolCase):

    def test_a_result_names_its_source_title_and_link(self):
        self.source("Handbook", [
            {"content": "Refunds are paid back within fourteen days of the request.",
             "title": "Refund policy", "url": "https://example.com/refunds"},
            {"content": "Our office is closed on public holidays.", "title": "Hours"},
        ])
        found = self.tool(True)("refunds")
        self.assertEqual(found["status"], "success")
        self.assertEqual(found["note"], NOTE)
        self.assertEqual(found["results"], [{
            "source": "Handbook", "title": "Refund policy", "link": "https://example.com/refunds",
            "excerpt": "Refunds are paid back within fourteen days of the request."}])

    def test_only_the_configured_sources_are_searched(self):
        handbook = self.source("Handbook", [{"content": "Invoices are sent on the first of the month."}])
        self.source("Wiki", [{"content": "Invoices for partners go through the portal."}])
        everywhere = self.tool(True)("invoices")["results"]
        self.assertEqual(sorted(r["source"] for r in everywhere), ["Handbook", "Wiki"])
        only = self.tool({"source_ids": [handbook.id]})("invoices")["results"]
        self.assertEqual([r["source"] for r in only], ["Handbook"])

    def test_max_results(self):
        self.source("Handbook", [{"content": f"Train timetable number {i}."} for i in range(8)])
        self.assertEqual(len(self.tool(True)("train")["results"]), 5)
        self.assertEqual(len(self.tool({"max_results": 2})("train")["results"]), 2)

    def test_a_source_of_another_project_is_never_searched(self):
        other = self.source("Other project", [{"content": "Railway strike on Monday."}],
                            project_id=self.project(DEFAULT_WORKSPACE_ID))
        self.assertEqual(self.tool({"source_ids": [other.id]})("railway")["results"], [])
        self.assertEqual(self.tool(True)("railway")["results"], [])

    def test_a_source_of_another_workspace_is_never_searched(self):
        workspace_id = self.workspace()
        theirs = self.source("Theirs", [{"content": "Secret salary table for canine trainers."}],
                             project_id=self.project(workspace_id), workspace_id=workspace_id)
        self.source("Ours", [{"content": "Canine care guide."}])
        found = self.tool({"source_ids": [theirs.id]})("canine")["results"]
        self.assertEqual(found, [])
        found = self.tool(True)("canine")["results"]
        self.assertEqual([r["source"] for r in found], ["Ours"])

    def test_an_empty_query(self):
        self.assertEqual(self.tool(True)("  ")["status"], "error")

    def test_a_failing_search_says_so_without_details(self):
        self.source("Handbook", [{"content": "Anything."}])
        with patch.object(knowledge_store, "search", side_effect=RuntimeError("password=hunter2")), \
                self.assertLogs("shared.utils.tools.knowledge_tools", "ERROR"):
            found = self.tool(True)("anything")
        self.assertEqual(found["status"], "error")
        self.assertNotIn("hunter2", found["error_message"])

    def test_no_entry_no_tool(self):
        for tool_config in ("{}", json.dumps({"knowledge": None}), json.dumps({"knowledge": False}), "not json"):
            self.assertEqual(create_knowledge_tools_from_config(
                {"name": "helper", "project_id": self.project_id, "tool_config": tool_config}), [])


class TestRuntimes(KnowledgeToolCase):
    """The tool as each runtime gets it: from ToolFactory, wrapped to run in a thread."""

    def factory_tool(self):
        from shared.utils.tools.tool_factory import ToolFactory
        tools = ToolFactory().create_tools({"name": "helper", "project_id": self.project_id,
                                            "tool_config": json.dumps({"knowledge": True})})
        found = [t for t in tools if getattr(t, "__name__", "") == "search_knowledge"]
        self.assertEqual(len(found), 1)
        return found[0]

    def test_adk(self):
        from google.adk.tools.function_tool import FunctionTool
        self.source("Handbook", [{"content": "Billing questions go to the finance team.", "title": "Billing"}])
        tool = FunctionTool(self.factory_tool())
        declaration = tool._get_declaration()
        self.assertEqual(declaration.name, "search_knowledge")
        schema = declaration.parameters_json_schema or declaration.parameters.model_dump()
        self.assertEqual(list(schema["properties"]), ["query"])
        found = _run(tool.run_async(args={"query": "billing"}, tool_context=None))
        self.assertEqual([r["title"] for r in found["results"]], ["Billing"])

    def test_langgraph(self):
        from langchain_core.tools import tool as as_tool
        from shared.utils.langgraph.tool_adapter import adapt_tools
        self.source("Handbook", [{"content": "Billing questions go to the finance team.", "title": "Billing"}])
        tool = as_tool(adapt_tools([self.factory_tool()])[0])
        self.assertEqual(list(tool.args), ["query"])
        found = _run(tool.ainvoke({"query": "billing"}))
        self.assertEqual([r["title"] for r in found["results"]], ["Billing"])


if __name__ == "__main__":
    unittest.main()
