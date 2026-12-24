"""
Deleting the artifacts kept under one conversation, on whichever service the runtime uses.

They are found by their folder, <app_name>/<user_id>/<session_id>/, and not by the names
list_artifact_keys gives, which mix in the user's own files. Those, saved as "user:...",
are in the folder "user" and stay: they belong to the person, not to a conversation.
"""

import logging
import re
import shutil
from typing import Any

logger = logging.getLogger(__name__)


def _is_segment(part: Any) -> bool:
    return (isinstance(part, str) and part not in ("", ".", "..")
            and not any(c in part for c in ("/", "\\", "\x00")))


def delete_session_artifacts(service: Any, app_name: str, user_id: str, session_id: str) -> None:
    """Deletes every artifact of the conversation. Blocking: call it off the event loop."""
    from google.adk.artifacts.in_memory_artifact_service import InMemoryArtifactService

    from .local_folder_artifact_service import LocalFolderArtifactService
    from .rename import _supabase_files
    from .s3_artifact_service import S3ArtifactService
    from .supabase_artifact_service import SupabaseArtifactService

    # A client may name its session with a slash in it (A2A's contextId is the client's too)
    folders = re.split(r"[/\\]", session_id)
    if folders[0] == "user":
        # The folder of the user's own files, which a session of this id can't be told from
        return
    if session_id and not all(map(_is_segment, folders)):
        # Its files, if any, aren't in a folder of its own. The conversation still goes:
        # one that can't be deleted would be the oldest in every retention pass
        logger.warning("Artifacts of a session of %s not deleted: its id names no folder", app_name)
        return
    for part in (app_name, user_id, *folders):
        if not _is_segment(part):
            raise ValueError(f"Not one folder of an artifact's path: {part!r}")
    folder = f"{app_name}/{user_id}/{session_id}/"

    if isinstance(service, LocalFolderArtifactService):
        path = service.base_path / app_name / user_id / session_id
        if path.is_dir():
            shutil.rmtree(path)
    elif isinstance(service, S3ArtifactService):
        client, bucket = service.s3_client, service.bucket_name
        keys = [obj["Key"]
                for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=folder)
                for obj in page.get("Contents", [])]
        for key in keys:
            client.delete_object(Bucket=bucket, Key=key)
    elif isinstance(service, SupabaseArtifactService):
        storage = service._get_storage()
        paths = list(_supabase_files(storage, f"public/{folder.rstrip('/')}"))
        for start in range(0, len(paths), 100):
            storage.remove(paths[start:start + 100])
    elif isinstance(service, InMemoryArtifactService):
        # It writes % in a name as %25
        folder = folder.replace("%", "%25")
        for key in [key for key in service.artifacts if key.startswith(folder)]:
            del service.artifacts[key]
    else:
        raise TypeError(f"Can't delete artifacts on {type(service).__name__}")
