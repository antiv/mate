#!/usr/bin/env python3
"""A file's name, its session's id or its user's id can't lead to another person's files."""

import asyncio
import tempfile
import unittest
from typing import Any, Dict
from unittest.mock import MagicMock

from fastapi import HTTPException
from google.genai import types

from shared.utils.artifacts.local_folder_artifact_service import LocalFolderArtifactService
from shared.utils.artifacts.s3_artifact_service import S3ArtifactService
from shared.utils.artifacts.supabase_artifact_service import SupabaseArtifactService

BEN = {"app_name": "a", "user_id": "ben", "session_id": "s2", "filename": "x.csv"}
LEADING_TO_BEN = [
    {"filename": "../../ben/s2/x.csv"}, {"filename": "user:../../ben/s2/x.csv"},
    {"filename": "..\\..\\ben\\s2\\x.csv"}, {"session_id": "../ben/s2"}, {"user_id": "widget_1_x/../ben", "session_id": "s2"},
]


def part(data: bytes) -> types.Part:
    return types.Part.from_bytes(data=data, mime_type="text/csv")


class TestNames(unittest.TestCase):

    def _refused(self, service: Any, where: Dict[str, str]) -> None:
        names = {**BEN, "user_id": "ana", "session_id": "s1", **where}
        for call in (service.save_artifact(**names, artifact=part(b"planted")), service.load_artifact(**names),
                     service.load_artifact(**names, version=0), service.list_versions(**names),
                     service.get_artifact_version(**names, version=0), service.delete_artifact(**names)):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(call)
            self.assertEqual(caught.exception.status_code, 403)

    def test_local_folder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            service = LocalFolderArtifactService(folder)
            asyncio.run(service.save_artifact(**BEN, artifact=part(b"real")))
            for where in [*LEADING_TO_BEN, {"filename": f"{service.base_path}/a/ben/s2/x.csv"}]:
                with self.subTest(where):
                    self._refused(service, where)
            self.assertEqual(asyncio.run(service.load_artifact(**BEN)).inline_data.data, b"real")
            # Folders and dots of its own stay as they were
            own = {**BEN, "filename": "reports/2026..q1/x.csv", "session_id": "team/s2"}
            asyncio.run(service.save_artifact(**own, artifact=part(b"own")))
            self.assertEqual(asyncio.run(service.load_artifact(**own)).inline_data.data, b"own")

    def test_s3_and_supabase(self) -> None:
        s3 = S3ArtifactService.__new__(S3ArtifactService)
        s3.s3_client, s3.bucket_name = MagicMock(), "b"
        supabase = SupabaseArtifactService.__new__(SupabaseArtifactService)
        supabase._client, supabase.bucket_name = MagicMock(), "b"
        for service, client in ((s3, s3.s3_client), (supabase, supabase._client)):
            for where in LEADING_TO_BEN:
                with self.subTest(service=type(service).__name__, **where):
                    self._refused(service, where)
            self.assertEqual(client.mock_calls, [])


if __name__ == "__main__":
    unittest.main()
