"""
Moving an agent's artifacts to another app_name.

Every artifact service keys a file by the agent's name first: <app_name>/<user_id>/...
(Supabase under public/). A moved agent's conversations are kept in its source
workspace under an archive name (shared/utils/agent_move.py); its artifacts go along
with them, or the same user would find the source workspace's files in the target.

The agent server holds the artifact service (the in-memory one lives nowhere else),
so it does this, asked by POST /api/rename-artifacts on either runtime.
"""

import logging
from typing import Any, Iterator

logger = logging.getLogger(__name__)

_SUPABASE_PAGE = 1000


def _check(name: str) -> None:
    """An agent or archive name is one key segment."""
    if (not isinstance(name, str) or not name or name in (".", "..")
            or any(c in name for c in ("/", "\\", "\x00", "%"))):
        raise ValueError(f"Not an agent name: {name!r}")


def rename_app_artifacts(service: Any, old: str, new: str) -> int:
    """Moves every artifact kept under app_name old to app_name new, on whichever
    service the runtime uses. Returns how many files or versions it moved. Blocking:
    call it off the event loop."""
    from google.adk.artifacts.in_memory_artifact_service import InMemoryArtifactService

    from .local_folder_artifact_service import LocalFolderArtifactService
    from .s3_artifact_service import S3ArtifactService
    from .supabase_artifact_service import SupabaseArtifactService

    _check(old)
    _check(new)
    if old == new:
        return 0
    if isinstance(service, LocalFolderArtifactService):
        return _rename_folder(service, old, new)
    if isinstance(service, S3ArtifactService):
        return _rename_s3(service, old, new)
    if isinstance(service, SupabaseArtifactService):
        return _rename_supabase(service, old, new)
    if isinstance(service, InMemoryArtifactService):
        return _rename_in_memory(service, old, new)
    raise TypeError(f"Can't rename artifacts on {type(service).__name__}")


def _rename_folder(service: Any, old: str, new: str) -> int:
    source = service.base_path / old
    if not source.is_dir():
        return 0
    target = service.base_path / new
    if target.exists():
        raise FileExistsError(f"Artifacts of {new} exist already")
    count = sum(1 for path in source.rglob("*") if path.is_file())
    source.rename(target)
    return count


def _rename_s3(service: Any, old: str, new: str) -> int:
    client, bucket = service.s3_client, service.bucket_name
    keys = [obj["Key"]
            for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{old}/")
            for obj in page.get("Contents", [])]
    for key in keys:
        client.copy_object(Bucket=bucket, Key=new + key[len(old):],
                           CopySource={"Bucket": bucket, "Key": key})
        client.delete_object(Bucket=bucket, Key=key)
    return len(keys)


def _supabase_files(storage: Any, folder: str) -> Iterator[str]:
    """The paths of every file under folder. list() names what is directly in a
    folder, a page at a time; a folder comes back without an id."""
    offset = 0
    while True:
        items = storage.list(folder, {"limit": _SUPABASE_PAGE, "offset": offset}) or []
        for item in items:
            path = f"{folder}/{item['name']}"
            if item.get("id") is None:
                yield from _supabase_files(storage, path)
            else:
                yield path
        if len(items) < _SUPABASE_PAGE:
            return
        offset += _SUPABASE_PAGE


def _rename_supabase(service: Any, old: str, new: str) -> int:
    storage = service._get_storage()
    source, target = f"public/{old}", f"public/{new}"
    paths = list(_supabase_files(storage, source))
    for path in paths:
        storage.move(path, target + path[len(source):])
    return len(paths)


def _rename_in_memory(service: Any, old: str, new: str) -> int:
    # Its keys are <app_name>/<user_id>/...; a name without % or / is written as is
    prefix = f"{old}/"
    paths = [path for path in service.artifacts if path.startswith(prefix)]
    count = 0
    for path in paths:
        versions = service.artifacts.pop(path)
        service.artifacts[f"{new}/{path[len(prefix):]}"] = versions
        count += len(versions)
    return count
