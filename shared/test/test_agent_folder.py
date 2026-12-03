"""An agent's folder is a copy of shared/template_agent without its .env files."""

import shutil
import tempfile
import unittest
from pathlib import Path

from shared.utils.agent_folder import copy_template_agent


class TestCopyTemplateAgent(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.template = self.root / "template_agent"
        self.template.mkdir()
        for name in ("agent.py", "__init__.py", ".env", ".env.local", ".env.example"):
            (self.template / name).write_text(f"# {name}\n")

    def test_the_code_is_copied_and_the_env_files_are_not(self):
        dest = self.root / "agents" / "shop_root"
        dest.parent.mkdir()
        copy_template_agent(self.template, dest)
        self.assertEqual(sorted(p.name for p in dest.iterdir()), ["__init__.py", "agent.py"])

    def test_the_repos_template_agent_still_copies(self):
        template = Path(__file__).resolve().parents[1] / "template_agent"
        dest = self.root / "agents" / "repo_root"
        copy_template_agent(template, dest)
        self.assertTrue((dest / "agent.py").is_file())
        self.assertFalse((dest / ".env").exists())


if __name__ == "__main__":
    unittest.main()
