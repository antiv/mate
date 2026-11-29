"""llms.txt is generated from the guides' frontmatter, and --check fails when it is stale."""

import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

GUIDE = """---
title: {title}
summary: {summary}
audience: {audience}
order: {order}
covers:
  - auth_server.py
---

# {title}
"""

REFERENCE = """---
title: HTTP API reference
summary: Every HTTP route.
audience: dev
order: 20
generated: true
---

# HTTP API reference
"""


class LlmsTxtTests(unittest.TestCase):
    def setUp(self) -> None:
        repo = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location("gen_docs_llms", repo / "scripts" / "gen_docs.py")
        self.docs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.docs)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.docs.ROOT = self.root
        self.docs.DOCS_DIR = self.root / "docs"
        self.docs.REFERENCE_DIR = self.root / "docs" / "reference"
        self.guides = []
        for audience, name, title, summary, order in (
            ("user", "triggers.md", "Triggers", "Run an agent on a schedule.", 60),
            ("user", "getting-started.md", "Getting started", "Sign in and\n  create an agent.", 10),
            ("dev", "architecture.md", "Architecture", "How the servers fit together.", 5),
        ):
            path = self.root / "docs" / audience / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(GUIDE.format(title=title, summary=summary.replace("\n", " "),
                                         audience=audience, order=order), encoding="utf-8")
            self.guides.append(path)
        for name, value in (
            ("tracked_files", []), ("lint_guides", []), ("migration_gaps", []),
            ("guides", self.guides), ("collect_env_reads", {}),
            ("configuration_gaps", ([], [])), ("parse_env_example", {}),
        ):
            patch = mock.patch.object(self.docs, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(self.docs, "build_reference", return_value={"api.md": REFERENCE})
        patch.start()
        self.addCleanup(patch.stop)

    def generate(self, check: bool) -> tuple:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = self.docs.cmd_generate(check=check)
        return result, output.getvalue()

    def test_lists_guides_by_order_with_summaries_and_raw_links(self) -> None:
        self.generate(check=False)
        text = (self.root / "llms.txt").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# MATE\n\n> "))
        raw = self.docs.RAW_BASE
        user = text.index("## User guides")
        dev = text.index("## Developer guides")
        reference = text.index("## Reference")
        started = text.index(f"- [Getting started]({raw}docs/user/getting-started.md): Sign in and create an agent.")
        triggers = text.index(f"- [Triggers]({raw}docs/user/triggers.md): Run an agent on a schedule.")
        self.assertTrue(user < started < triggers < dev)
        self.assertGreater(text.index(f"- [Architecture]({raw}docs/dev/architecture.md)"), dev)
        self.assertGreater(text.index(f"- [HTTP API reference]({raw}docs/reference/api.md): Every HTTP route."),
                           reference)

    def test_check_fails_when_llms_txt_is_stale(self) -> None:
        self.generate(check=False)
        self.assertEqual(self.generate(check=True)[0], 0)
        self.guides[0].write_text(self.guides[0].read_text(encoding="utf-8").replace(
            "Run an agent on a schedule.", "Run an agent on a schedule or from a webhook."), encoding="utf-8")
        result, output = self.generate(check=True)
        self.assertEqual(result, 1)
        self.assertIn("llms.txt", output)
        self.assertNotIn("webhook", (self.root / "llms.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
