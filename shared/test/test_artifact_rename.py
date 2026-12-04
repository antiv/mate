"""
Moving an agent's artifacts to another app name (shared/utils/artifacts/rename.py), on
each artifact service: a moved agent's files go to its archive name with its
conversations (#495).
"""

import asyncio
import tempfile
import unittest
from typing import Any, Dict, List, Optional
from unittest.mock import patch

from fastapi.testclient import TestClient
from google.adk.artifacts.in_memory_artifact_service import InMemoryArtifactService
from google.genai import types

from shared.utils.artifacts import LocalFolderArtifactService, S3ArtifactService, SupabaseArtifactService
from shared.utils.artifacts.rename import rename_app_artifacts

PART = types.Part.from_bytes(data=b"from the source workspace", mime_type="text/plain")


async def _save_both(service: Any, app: str) -> None:
    """A file of one conversation and one the user keeps across them."""
    await service.save_artifact(app_name=app, user_id="u1", session_id="s1", filename="notes.txt", artifact=PART)
    await service.save_artifact(app_name=app, user_id="u1", session_id="s1", filename="user:cv.txt", artifact=PART)


async def _keys(service: Any, app: str) -> List[str]:
    return await service.list_artifact_keys(app_name=app, user_id="u1", session_id="s1")


class TestRenameOnServices(unittest.TestCase):

    def _check_moved(self, service: Any) -> None:
        asyncio.run(_save_both(service, "zz_root"))
        # An agent whose name starts with the other's keeps its files
        asyncio.run(_save_both(service, "zz_root_other"))
        self.assertEqual(rename_app_artifacts(service, "zz_root", "zz_root~7"), 2)
        self.assertEqual(asyncio.run(_keys(service, "zz_root")), [])
        self.assertEqual(sorted(asyncio.run(_keys(service, "zz_root~7"))), ["notes.txt", "user:cv.txt"])
        self.assertEqual(sorted(asyncio.run(_keys(service, "zz_root_other"))), ["notes.txt", "user:cv.txt"])
        # Nothing left to move
        self.assertEqual(rename_app_artifacts(service, "zz_root", "zz_root~8"), 0)

    def test_local_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            self._check_moved(LocalFolderArtifactService(base_path=folder))

    def test_in_memory(self):
        self._check_moved(InMemoryArtifactService())

    def test_s3(self):
        service = S3ArtifactService.__new__(S3ArtifactService)
        service.bucket_name = "bucket"
        service.s3_client = _FakeS3()
        self._check_moved(service)

    def test_supabase(self):
        service = SupabaseArtifactService.__new__(SupabaseArtifactService)
        storage = _FakeSupabaseStorage()
        with patch.object(SupabaseArtifactService, "_get_storage", return_value=storage):
            asyncio.run(_save_both_raw(storage, "zz_root"))
            asyncio.run(_save_both_raw(storage, "zz_root_other"))
            self.assertEqual(rename_app_artifacts(service, "zz_root", "zz_root~7"), 2)
        self.assertEqual(sorted(storage.files), [
            "public/zz_root_other/u1/s1/notes.txt/0", "public/zz_root_other/u1/user/user:cv.txt/0",
            "public/zz_root~7/u1/s1/notes.txt/0", "public/zz_root~7/u1/user/user:cv.txt/0"])

    def test_a_name_that_would_leave_its_folder_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            service = LocalFolderArtifactService(base_path=folder)
            for old, new in (("..", "x"), ("zz_root", "../x"), ("zz_root", "a/b"), ("", "x"), ("zz_root", "a%2Fb")):
                with self.assertRaises(ValueError):
                    rename_app_artifacts(service, old, new)


class TestRenameEndpoint(unittest.TestCase):
    """The LangGraph runtime answers POST /api/rename-artifacts as the ADK one does."""

    def test_langgraph_runtime(self):
        from shared.utils.langgraph import artifact_adapter
        from shared.utils.langgraph.api import create_app

        service = InMemoryArtifactService()
        asyncio.run(_save_both(service, "zz_root"))
        with patch.object(artifact_adapter, "_artifact_adapter", artifact_adapter.ArtifactAdapter(service)):
            response = TestClient(create_app()).post("/api/rename-artifacts",
                                                     json={"names": {"zz_root": "zz_root~7"}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"success": True, "moved": {"zz_root": 2}})
        self.assertEqual(len(asyncio.run(_keys(service, "zz_root~7"))), 2)


class _FakeS3:
    """list_objects_v2 by prefix, copy and delete, as boto3 answers them."""

    def __init__(self):
        self.objects: Dict[str, bytes] = {}

    def put_object(self, Bucket: str, Key: str, Body: bytes, **kwargs):
        self.objects[Key] = Body

    def get_object(self, Bucket: str, Key: str):
        import io
        if Key not in self.objects:
            raise _no_such_key()
        return {"Body": io.BytesIO(self.objects[Key]), "ContentType": "text/plain"}

    def head_object(self, Bucket: str, Key: str):
        if Key not in self.objects:
            raise _no_such_key()
        return {"ContentType": "text/plain"}

    def copy_object(self, Bucket: str, Key: str, CopySource: Dict[str, str]):
        self.objects[Key] = self.objects[CopySource["Key"]]

    def delete_object(self, Bucket: str, Key: str):
        self.objects.pop(Key, None)

    def get_paginator(self, name: str):
        objects = self.objects

        class Paginator:
            def paginate(self, Bucket: str, Prefix: str = "", **kwargs):
                yield {"Contents": [{"Key": key} for key in sorted(objects) if key.startswith(Prefix)]}

        return Paginator()


def _no_such_key():
    from botocore.exceptions import ClientError
    return ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")


class _FakeSupabaseStorage:
    """Supabase storage's list (what is directly in a folder, a folder without an id,
    a page at a time) and move."""

    def __init__(self):
        self.files: Dict[str, bytes] = {}

    def upload(self, path: str, data: bytes):
        self.files[path] = data

    def list(self, folder: str, options: Optional[Dict[str, int]] = None) -> List[Dict[str, Any]]:
        prefix = folder.rstrip("/") + "/"
        names: Dict[str, Optional[str]] = {}
        for path in self.files:
            if path.startswith(prefix):
                head, _, rest = path[len(prefix):].partition("/")
                names[head] = None if rest else "file-id"
        items = [{"name": name, "id": names[name]} for name in sorted(names)]
        options = options or {}
        offset, limit = options.get("offset", 0), options.get("limit", 100)
        return items[offset:offset + limit]

    def move(self, source: str, target: str):
        self.files[target] = self.files.pop(source)


async def _save_both_raw(storage: _FakeSupabaseStorage, app: str) -> None:
    storage.upload(f"public/{app}/u1/s1/notes.txt/0", b"x")
    storage.upload(f"public/{app}/u1/user/user:cv.txt/0", b"x")


if __name__ == "__main__":
    unittest.main()
