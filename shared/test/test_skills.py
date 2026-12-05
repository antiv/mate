#!/usr/bin/env python3
"""
Skills of a workspace (#498, Agent Skills 6.1): a SKILL.md and the text files of its
folder, checked against the format and the limits (shared/utils/skills.py), read from
a zip, and saved by an owner or admin with each save kept as a version and each change
in the audit log.
"""

import io
import json
import os
import sys
import unittest
import zipfile
from pathlib import Path
from typing import Dict, Optional
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.sessions import SessionMiddleware

from shared.test.request_context_helpers import as_caller
from shared.utils import skills
from shared.utils.dashboard.dashboard_server import DashboardServer
from shared.utils.models import AgentConfig, Base, Project, Skill, SkillVersion, Workspace


def skill_md(name: str = "pdf-tools", description: str = "Work with PDF files.", extra: str = "",
             body: str = "# PDFs\n\nRead references/forms.md for forms.") -> str:
    return f"---\nname: {name}\ndescription: {description}\n{extra}---\n{body}"


def a_zip(entries: Dict[str, object]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return data.getvalue()


class TestCheck(unittest.TestCase):

    def test_a_skill_with_its_files(self):
        checked = skills.check(skill_md(), {"references/forms.md": "Fill forms.", "assets/t.json": "{}"})
        self.assertEqual(checked.errors, [])
        self.assertEqual((checked.name, checked.description), ("pdf-tools", "Work with PDF files."))
        self.assertEqual(sorted(checked.files), ["assets/t.json", "references/forms.md"])
        self.assertTrue(checked.as_dict()["ok"])

    def test_the_frontmatter_follows_the_format(self):
        cases = {
            "no frontmatter": "# Just text",
            "not closed": "---\nname: x\n",
            "bad name": skill_md(name="PDF Tools"),
            "no description": "---\nname: pdf-tools\n---\nBody",
            "long description": skill_md(description="x" * 1025),
            "no instructions": skill_md(body=""),
            "not a mapping": "---\n- a\n---\nBody",
        }
        for case, text in cases.items():
            with self.subTest(case):
                self.assertTrue(skills.check(text).errors)

    def test_yaml_anchors_are_refused(self):
        # An alias can make a few lines a value of millions of items
        text = "---\nname: x\ndescription: y\nmetadata:\n  a: &a [1, 1]\n  b: [*a, *a]\n---\nBody"
        self.assertIn("anchors and aliases", skills.check(text).errors[0])

    def test_what_mate_does_not_do_is_in_the_notes(self):
        extra = ("allowed-tools: Bash(git:*)\nmetadata:\n  adk_inject_state: true\n"
                 "  adk_additional_tools: [shell]\nauthor: someone\n")
        checked = skills.check(skill_md(extra=extra), {"scripts/run.py": "print(1)"})
        self.assertEqual(checked.errors, [])
        notes = " ".join(checked.notes)
        for said in ("allowed-tools is ignored", "adk_inject_state is ignored", "adk_additional_tools is ignored",
                     "author", "runs only on an agent that has the code executor"):
            self.assertIn(said, notes)

    def test_a_file_stays_in_the_skills_folders(self):
        for path in ("../secret.md", "/etc/passwd", "C:\\x.md", "notes.md", "references", "other/x.md",
                     "references/../../x.md", ""):
            with self.subTest(path):
                self.assertTrue(skills.check(skill_md(), {path: "x"}).errors)
        self.assertEqual(skills.check(skill_md(), {"references\\sub\\x.md": "x"}).files, {"references/sub/x.md": "x"})

    def test_only_text(self):
        self.assertTrue(skills.check(skill_md(), {"assets/a.bin": "a\x00b"}).errors)
        self.assertTrue(skills.check(skill_md(), {"assets/a.bin": 7}).errors)
        self.assertTrue(skills.check(skill_md() + "\x00").errors)
        self.assertTrue(skills.check(skill_md(), ["references/x.md"]).errors)

    def test_the_limits(self):
        cases = {
            "SKILL.md": (skill_md(body="x" * skills.MAX_SKILL_MD_BYTES), {}),
            "a file": (skill_md(), {"references/a.md": "x" * (skills.MAX_FILE_BYTES + 1)}),
            "files": (skill_md(), {f"references/{i}.md": "x" for i in range(skills.MAX_FILES + 1)}),
            "together": (skill_md(), {f"references/{i}.md": "x" * skills.MAX_FILE_BYTES for i in range(5)}),
            # UTF-8 bytes, not characters
            "bytes": (skill_md(), {"references/a.md": "ж" * (skills.MAX_FILE_BYTES // 2 + 1)}),
        }
        for case, (text, files) in cases.items():
            with self.subTest(case):
                self.assertTrue(skills.check(text, files).errors)


class TestReadZip(unittest.TestCase):

    def test_a_folder_with_its_skill(self):
        text, files, notes = skills.read_zip(a_zip({
            "pdf-tools/SKILL.md": skill_md(), "pdf-tools/references/forms.md": "Fill.",
            "pdf-tools/scripts/fill.py": "print(1)", "__MACOSX/pdf-tools/._SKILL.md": b"\x00\x01",
            "pdf-tools/.DS_Store": b"\x00"}))
        self.assertEqual(text, skill_md())
        self.assertEqual(files, {"references/forms.md": "Fill.", "scripts/fill.py": "print(1)"})
        self.assertEqual(notes, [])

    def test_the_skill_at_the_top(self):
        text, files, _ = skills.read_zip(a_zip({"SKILL.md": skill_md(), "assets/a.txt": "a"}))
        self.assertEqual((text, files), (skill_md(), {"assets/a.txt": "a"}))

    def test_what_is_left_out_is_said(self):
        _, files, notes = skills.read_zip(a_zip({
            "s/SKILL.md": skill_md(), "s/README.md": "readme", "s/assets/logo.png": b"\x89PNG\x00\xff",
            "s/assets/ok.md": "ok"}))
        self.assertEqual(files, {"assets/ok.md": "ok"})
        self.assertEqual(len(notes), 2)
        self.assertTrue(any("s/README.md" in n for n in notes) and any("logo.png" in n for n in notes))

    def test_zips_that_are_not_a_skill(self):
        cases = {
            "not a zip": b"plain text",
            "no SKILL.md": a_zip({"references/a.md": "a"}),
            "two folders": a_zip({"a/SKILL.md": skill_md(), "b/SKILL.md": skill_md()}),
            "a path out": a_zip({"SKILL.md": skill_md(), "../evil.md": "x"}),
            "binary SKILL.md": a_zip({"SKILL.md": b"\xff\xfe\x00"}),
            "too big a file": a_zip({"SKILL.md": skill_md(), "references/a.md": "x" * (skills.MAX_FILE_BYTES + 1)}),
            "too many entries": a_zip({"SKILL.md": skill_md(),
                                       **{f"references/{i}.md": "" for i in range(skills.MAX_ZIP_ENTRIES)}}),
        }
        for case, data in cases.items():
            with self.subTest(case):
                with self.assertRaises(skills.SkillError):
                    skills.read_zip(data)
        with self.assertRaises(skills.SkillError):
            skills.read_zip(b"x" * (skills.MAX_ZIP_BYTES + 1))

    def test_a_member_larger_than_it_says_is_refused(self):
        # A zip whose header claims a small size: it is refused, read no further than the limit
        data = bytearray(a_zip({"SKILL.md": skill_md(), "references/a.md": "x" * (skills.MAX_FILE_BYTES + 10)}))
        archive = zipfile.ZipFile(io.BytesIO(bytes(data)))
        info = archive.getinfo("references/a.md")
        info.file_size = 10
        with patch.object(zipfile.ZipFile, "infolist", lambda self: [archive.getinfo("SKILL.md"), info]):
            with patch.object(zipfile.ZipExtFile, "read", autospec=True, side_effect=zipfile.ZipExtFile.read) as read:
                with self.assertRaises(skills.SkillError):
                    skills.read_zip(bytes(data))
        self.assertTrue(all(c.args[1] <= skills.MAX_FILE_BYTES + 1 for c in read.call_args_list if len(c.args) > 1))

    def test_the_files_together_are_limited_while_read(self):
        # Highly compressible files: the zip is small, what it holds is not
        entries = {"SKILL.md": skill_md(),
                   **{f"references/{i}.md": "x" * skills.MAX_FILE_BYTES for i in range(6)}}
        data = a_zip(entries)
        self.assertLess(len(data), skills.MAX_ZIP_BYTES)
        with self.assertRaises(skills.SkillError):
            skills.read_zip(data)


class _Database:
    """A database of its own, with the dashboard's skill routes over it."""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        # Agents too: a skill an agent uses is not renamed or deleted (test_skill_tools.py)
        Base.metadata.create_all(engine, tables=[Workspace.__table__, Project.__table__, AgentConfig.__table__,
                                                 Skill.__table__, SkillVersion.__table__])
        self.Session = sessionmaker(bind=engine)
        db = MagicMock()
        db.get_session.side_effect = self.Session
        patcher = patch("shared.utils.database_client.get_database_client", return_value=db)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.audit = patch("shared.utils.audit_service.log").start()
        self.addCleanup(patch.stopall)
        self.app = FastAPI()
        self.app.add_middleware(SessionMiddleware, secret_key="test")
        server = DashboardServer(self.app, Path(__file__).resolve().parent.parent.parent)
        server.db_client = db
        self.client = TestClient(self.app)
        self.admin = True
        as_caller(self.app, "owner@corp.com", lambda: self.admin, workspace_id=1)

    def _save(self, text: Optional[str] = None, files: Optional[dict] = None, skill_id: Optional[int] = None):
        body = {"skill_md": text or skill_md(), "files": files or {}}
        if skill_id:
            return self.client.put(f"/dashboard/api/skills/{skill_id}", json=body)
        return self.client.post("/dashboard/api/skills", json=body)


class TestRoutes(_Database, unittest.TestCase):

    def test_add_edit_and_delete(self):
        created = self._save(files={"references/forms.md": "Fill."})
        self.assertEqual(created.status_code, 200, created.text)
        skill = created.json()["skill"]
        self.assertEqual((skill["name"], skill["version"], skill["files"]),
                         ("pdf-tools", 1, {"references/forms.md": "Fill."}))
        listed = self.client.get("/dashboard/api/skills").json()["skills"]
        self.assertEqual([(s["name"], s["file_count"]) for s in listed], [("pdf-tools", 1)])
        self.assertNotIn("skill_md", listed[0])

        edited = self._save(skill_md(description="PDFs, better."), skill_id=skill["id"])
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual((edited.json()["skill"]["version"], edited.json()["skill"]["files"]), (2, {}))
        whole = self.client.get(f"/dashboard/api/skills/{skill['id']}").json()["skill"]
        self.assertEqual(whole["description"], "PDFs, better.")

        versions = self.client.get(f"/dashboard/api/skills/{skill['id']}/versions").json()["versions"]
        self.assertEqual([(v["version"], v["description"], v["files"]) for v in versions],
                         [(2, "PDFs, better.", {}), (1, "Work with PDF files.", {"references/forms.md": "Fill."})])

        self.assertEqual(self.client.delete(f"/dashboard/api/skills/{skill['id']}").status_code, 200)
        self.assertEqual(self.client.get(f"/dashboard/api/skills/{skill['id']}").status_code, 404)
        session = self.Session()
        self.assertEqual((session.query(Skill).count(), session.query(SkillVersion).count()), (0, 0))
        session.close()

    def test_each_change_is_in_the_audit_log(self):
        skill_id = self._save().json()["skill"]["id"]
        self._save(skill_md(name="pdf-kit"), skill_id=skill_id)
        self.client.delete(f"/dashboard/api/skills/{skill_id}")
        logged = [(c.args[1], c.kwargs["resource_id"], c.kwargs["workspace_id"], c.kwargs["details"])
                  for c in self.audit.call_args_list]
        self.assertEqual(logged, [
            ("skill.create", skill_id, 1, {"name": "pdf-tools", "version": 1, "files": []}),
            ("skill.update", skill_id, 1, {"name": "pdf-kit", "version": 2, "files": [],
                                           "renamed_from": "pdf-tools"}),
            ("skill.delete", skill_id, 1, {"name": "pdf-kit", "version": 2}),
        ])
        self.assertTrue(all(c.args[2] == "skill" for c in self.audit.call_args_list))

    def test_a_skill_that_does_not_check_is_not_saved(self):
        response = self._save("no frontmatter")
        self.assertEqual(response.status_code, 400)
        self.assertIn("frontmatter", response.json()["detail"])
        skill_id = self._save().json()["skill"]["id"]
        self.assertEqual(self._save("no frontmatter", skill_id=skill_id).status_code, 400)
        self.assertEqual(self.client.get(f"/dashboard/api/skills/{skill_id}").json()["skill"]["version"], 1)
        self.audit.assert_called_once()

    def test_a_name_is_once_in_a_workspace(self):
        self._save()
        other = self._save(skill_md(name="other")).json()["skill"]["id"]
        self.assertEqual(self._save().status_code, 400)
        response = self._save(skill_md(), skill_id=other)
        self.assertEqual(response.status_code, 400)
        self.assertIn("has a skill named pdf-tools", response.json()["detail"])
        # Two saves at once: the one the check missed meets the table's unique name
        with patch.object(skills, "_name_taken", return_value=False):
            self.assertEqual(self._save().status_code, 400)
            self.assertEqual(self._save(skill_md(), skill_id=other).status_code, 400)
        self.assertEqual(self.client.get(f"/dashboard/api/skills/{other}").json()["skill"]["name"], "other")

    def test_check_and_read_zip_save_nothing(self):
        checked = self.client.post("/dashboard/api/skills/check", json={"skill_md": skill_md(extra="allowed-tools: Bash\n"),
                                                                        "files": {"x.md": "x"}}).json()["check"]
        self.assertFalse(checked["ok"])
        self.assertEqual(checked["name"], "pdf-tools")
        self.assertTrue(checked["errors"] and checked["notes"])

        data = a_zip({"pdf-tools/SKILL.md": skill_md(), "pdf-tools/LICENSE": "MIT",
                      "pdf-tools/references/forms.md": "Fill."})
        read = self.client.post("/dashboard/api/skills/read-zip",
                                files={"file": ("pdf-tools.zip", data, "application/zip")})
        self.assertEqual(read.status_code, 200, read.text)
        checked = read.json()["check"]
        self.assertTrue(checked["ok"])
        self.assertEqual((checked["skill_md"], checked["files"]), (skill_md(), {"references/forms.md": "Fill."}))
        self.assertIn("pdf-tools/LICENSE is left out", checked["notes"][0])
        bad = self.client.post("/dashboard/api/skills/read-zip", files={"file": ("x.zip", b"nope", "application/zip")})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.get("/dashboard/api/skills").json()["skills"], [])
        self.audit.assert_not_called()

    def test_another_workspaces_skill_is_not_found(self):
        session = self.Session()
        row = Skill(workspace_id=2, name="theirs", description="d", skill_md=skill_md(name="theirs"), files="{}")
        session.add(row)
        session.commit()
        skill_id = row.id
        session.close()
        for method, path in (("get", ""), ("get", "/versions"), ("delete", "")):
            self.assertEqual(getattr(self.client, method)(f"/dashboard/api/skills/{skill_id}{path}").status_code, 404)
        self.assertEqual(self._save(skill_id=skill_id).status_code, 404)
        self.assertEqual(self.client.get("/dashboard/api/skills").json()["skills"], [])

    def test_only_an_owner_or_admin(self):
        skill_id = self._save().json()["skill"]["id"]
        self.admin = False
        for method, path, kwargs in (
                ("get", "", {}), ("get", f"/{skill_id}", {}), ("get", f"/{skill_id}/versions", {}),
                ("post", "", {"json": {"skill_md": skill_md(name="x")}}),
                ("post", "/check", {"json": {"skill_md": skill_md()}}),
                ("post", "/read-zip", {"files": {"file": ("x.zip", a_zip({"SKILL.md": skill_md()}))}}),
                ("put", f"/{skill_id}", {"json": {"skill_md": skill_md()}}), ("delete", f"/{skill_id}", {})):
            with self.subTest(f"{method} {path}"):
                response = getattr(self.client, method)(f"/dashboard/api/skills{path}", **kwargs)
                self.assertEqual(response.status_code, 403)
        page = self.client.get("/dashboard/skills", follow_redirects=False)
        self.assertEqual((page.status_code, page.headers["location"]), (302, "/dashboard/workroom"))

    def test_the_page(self):
        page = self.client.get("/dashboard/skills")
        self.assertEqual(page.status_code, 200)
        for shown in ("Add skill", "/static/js/skills-page.js", 'href="/dashboard/skills"', "256 KB a file"):
            self.assertIn(shown, page.text)

    def test_a_body_that_is_not_an_object(self):
        for body in (b"[1]", b"not json"):
            response = self.client.post("/dashboard/api/skills", content=body,
                                        headers={"Content-Type": "application/json"})
            self.assertEqual(response.status_code, 400)



class TestCatalog(_Database, unittest.TestCase):
    """The skills MATE ships (6.5): each passes the checks, and the page gets a copy to
    review; saving it is create_skill, as for any skill."""

    def test_every_catalog_skill_is_ours_and_checks_clean(self):
        items = skills.catalog()
        self.assertEqual([i["name"] for i in items],
                         ["meeting-notes", "serbian-writing", "sql-review", "support-replies", "writing-style"])
        for item in items:
            with self.subTest(item["name"]):
                checked = skills.check(item["skill_md"], item["files"])
                self.assertEqual((checked.errors, checked.notes), ([], []))
                self.assertEqual(item["license"], "Apache-2.0")
                # The folder is named as the skill
                self.assertTrue((skills.CATALOG_DIR / item["name"] / "SKILL.md").is_file())
                # Every file SKILL.md names is in the skill
                for path in ("references/", "assets/"):
                    for word in item["skill_md"].split("`"):
                        if word.startswith(path):
                            self.assertIn(word, item["files"])

    def test_a_folder_that_doesnt_check_is_left_out(self):
        import tempfile
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        (root / "good").mkdir()
        (root / "good" / "SKILL.md").write_text(skill_md(name="good"))
        (root / "good" / "references").mkdir()
        (root / "good" / "references" / "a.md").write_text("A")
        (root / "bad").mkdir()
        (root / "bad" / "SKILL.md").write_text("no frontmatter")
        (root / "empty").mkdir()
        with self.assertLogs("shared.utils.skills", "ERROR"):
            items = skills.catalog(root)
        self.assertEqual([(i["name"], i["files"]) for i in items], [("good", {"references/a.md": "A"})])
        self.assertEqual(skills.catalog(root / "nowhere"), [])

    def test_the_page_gets_the_catalog_marked(self):
        self._save(skill_md(name="sql-review"))
        response = self.client.get("/dashboard/api/skills/catalog")
        self.assertEqual(response.status_code, 200, response.text)
        marked = {i["name"]: i["in_workspace"] for i in response.json()["skills"]}
        self.assertTrue(marked.pop("sql-review"))
        self.assertFalse(any(marked.values()))
        item = next(i for i in response.json()["skills"] if i["name"] == "meeting-notes")
        # Saved as it came, it is a new skill of the workspace
        created = self.client.post("/dashboard/api/skills", json={"skill_md": item["skill_md"], "files": item["files"]})
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["skill"]["files"], item["files"])

        self.admin = False
        self.assertEqual(self.client.get("/dashboard/api/skills/catalog").status_code, 403)

if __name__ == "__main__":
    unittest.main()
