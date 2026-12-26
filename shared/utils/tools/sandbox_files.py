"""Runs in the sandbox with the conversation's files: those a call names go in, and those the
code leaves in ``out`` are saved as the conversation's artifacts, where the person finds them.
"""

import asyncio
import logging
import mimetypes
import posixpath
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Mapping, Optional

from google.genai import types

from .. import sandbox

logger = logging.getLogger(__name__)

# Threads of their own: a run holds one for up to two minutes, and the event loop's few threads
# serve every other conversation
_RUNS = ThreadPoolExecutor(32, thread_name_prefix="sandbox")


def artifact_name(name: str, taken: Mapping[str, Any]) -> str:
    """A name every artifact store and link takes, for a file the code named."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    stem, extension = posixpath.splitext(re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_name).lstrip("."))
    stem, extension = stem[:80] or "file", extension[:20]
    free, number = stem + extension, 1
    while free in taken:
        number += 1
        free = f"{stem}_{number}{extension}"
    return free


async def _read(names: List[str], tool_context: Any) -> Dict[str, bytes]:
    """The conversation's files of these names; ValueError says which isn't there."""
    files: Dict[str, bytes] = {}
    for name in names:
        # The local folder store takes the name as a path, which could lead to another person's
        file_name = name.removeprefix("user:")
        is_name = file_name not in ("", ".", "..") and not re.search(r"[/\\\0]", file_name)
        part = await tool_context.load_artifact(name) if is_name else None
        if part is None or part.inline_data is None or part.inline_data.data is None:
            there = ", ".join(sorted(await tool_context.list_artifacts()))
            raise ValueError(f"This conversation has no file {name}." + (f" Its files: {there}." if there else ""))
        files[file_name] = part.inline_data.data
    return files


async def run(files: Mapping[str, bytes], argv: List[str], timeout: int, tool_context: Any,
              names: Optional[List[str]] = None) -> Dict[str, Any]:
    """sandbox.run with files, and the conversation's files of these names beside them. The
    answer names the files that were saved, never their content."""
    try:
        given = await _read([names] if isinstance(names, str) else names or [], tool_context)
    except Exception as error:
        return {"status": "error", "error_message": str(error), "exit_code": -1, "timed_out": False}
    result = await asyncio.get_running_loop().run_in_executor(
        _RUNS, sandbox.run, {**given, **files}, argv, timeout)
    made, left_out = result.pop("files", {}), result.pop("left_out", [])
    saved: Dict[str, bytes] = {}
    for name, content in made.items():
        artifact = artifact_name(name, saved)
        mime_type = mimetypes.guess_type(artifact)[0] or "application/octet-stream"
        try:
            await tool_context.save_artifact(artifact, types.Part.from_bytes(data=content, mime_type=mime_type))
            saved[artifact] = content
        except Exception as error:
            logger.warning("A file the code made wasn't saved: %s", error)
            left_out.append(name)
    if saved:
        result["files"] = list(saved)
        result["files_note"] = "Saved in the conversation, where the person can open them. Don't make up links to them."
    if left_out:
        result["files_not_saved"] = [artifact_name(name, {}) for name in left_out]
    return result
