"""
Skills of a workspace (#498, Agent Skills): a SKILL.md and the text files of its
folder, stored in the skills table, each save kept in skill_versions.

A skill follows the Agent Skills format (agentskills.io) as ADK reads it:

    SKILL.md            YAML frontmatter (name, description, ...) and instructions
    references/...      more instructions the agent may read
    assets/...          templates, schemas, examples
    scripts/...         code; kept as text here, run only by an agent with the code
                        executor (tools/skill_tools.py)

A skill from elsewhere is text that steers an agent, so it is checked (check) and
shown whole before it is saved, and limited in size and in files. Only text is kept:
a binary file is left out of a zip, and refused when sent as a file. What MATE does
not do with a skill's frontmatter is said in its notes: allowed-tools pre-approves
nothing, adk_additional_tools adds no tools, adk_inject_state puts no session state
into the text.
"""

import io
import json
import logging
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from google.adk.skills._utils import (_FRONTMATTER_PATTERN, _parse_skill_md_content,
                                      _validate_relative_resource_path)
from google.adk.skills.models import Frontmatter

from .models import AgentConfig, Project, Skill, SkillVersion

logger = logging.getLogger(__name__)

SKILL_MD = "SKILL.md"
FOLDERS = ("references", "assets", "scripts")

MAX_SKILL_MD_BYTES = 64 * 1024
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024   # the files besides SKILL.md
MAX_FILES = 50
MAX_ZIP_BYTES = 2 * 1024 * 1024
MAX_ZIP_ENTRIES = 500
MAX_VERSIONS_LISTED = 50

_KNOWN_KEYS = {"name", "description", "license", "compatibility", "allowed-tools", "allowed_tools", "metadata"}
_JUNK = ("__MACOSX/", ".DS_Store", "__pycache__/", "Thumbs.db")


class SkillError(ValueError):
    """A skill or a zip that can't be taken; errors says each reason."""

    def __init__(self, errors: List[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class Checked:
    """A skill as check found it. errors empty: it can be saved."""
    skill_md: str
    files: Dict[str, str]
    name: Optional[str] = None
    description: Optional[str] = None
    license: Optional[str] = None
    compatibility: Optional[str] = None
    errors: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "description": self.description, "license": self.license,
                "compatibility": self.compatibility, "skill_md": self.skill_md, "files": self.files,
                "errors": self.errors, "notes": self.notes, "ok": not self.errors}


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _has_aliases(frontmatter: str) -> bool:
    """Whether the YAML uses anchors or aliases, which can make a small text a huge value."""
    try:
        return any(isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken))
                   for token in yaml.scan(frontmatter))
    except yaml.YAMLError:
        return False  # _parse_skill_md_content says what is wrong


def _frontmatter(skill_md: str, checked: Checked) -> None:
    """Reads SKILL.md's frontmatter into checked: its fields, errors and notes."""
    match = _FRONTMATTER_PATTERN.match(skill_md)
    if match and _has_aliases(match.group(1)):
        checked.errors.append("SKILL.md: YAML anchors and aliases (&name, *name) are not allowed")
        return
    try:
        raw, body = _parse_skill_md_content(skill_md)
    except ValueError as e:
        checked.errors.append(f"SKILL.md: {e}")
        return
    if not body:
        checked.errors.append("SKILL.md has no instructions after its frontmatter")
    try:
        frontmatter = Frontmatter.model_validate(raw)
    except ValidationError as e:
        for error in e.errors():
            where = ".".join(str(part) for part in error.get("loc", ())) or "frontmatter"
            message = str(error.get("msg") or "is not valid").removeprefix("Value error, ")
            checked.errors.append(f"SKILL.md {where}: {message}")
        return
    checked.name, checked.description = frontmatter.name, frontmatter.description
    checked.license, checked.compatibility = frontmatter.license, frontmatter.compatibility
    if frontmatter.allowed_tools:
        checked.notes.append("allowed-tools is ignored: a skill pre-approves no tool; the agent's "
                             "own tools and approval settings apply.")
    metadata = frontmatter.metadata or {}
    if "adk_additional_tools" in metadata:
        checked.notes.append("metadata.adk_additional_tools is ignored: a skill adds no tools to an agent.")
    if metadata.get("adk_inject_state"):
        checked.notes.append("metadata.adk_inject_state is ignored: no session state is put into a skill's text.")
    unknown = sorted(str(key) for key in raw if key not in _KNOWN_KEYS)
    if unknown:
        checked.notes.append(f"Frontmatter field(s) {', '.join(unknown)} are kept in SKILL.md and not used.")


def _path(path: Any) -> Tuple[Optional[str], Optional[str]]:
    """(the normalized path, None), or (None, why it can't be a skill's file)."""
    if not isinstance(path, str) or not path.strip():
        return None, "a file needs a path"
    try:
        normalized = _validate_relative_resource_path(path.strip())
    except ValueError:
        return None, f"{path}: the path must stay inside the skill's folder"
    parts = normalized.split("/")
    if parts[0] not in FOLDERS or len(parts) < 2:
        return None, f"{normalized}: a skill's files are in {', '.join(f + '/' for f in FOLDERS)}"
    return normalized, None


def check(skill_md: Any, files: Any = None) -> Checked:
    """A skill's SKILL.md and files ({path: text}) checked against the format and the limits."""
    checked = Checked(skill_md=skill_md if isinstance(skill_md, str) else "", files={})
    if not isinstance(skill_md, str) or not skill_md.strip():
        checked.errors.append("SKILL.md is empty")
    elif "\x00" in skill_md:
        checked.errors.append("SKILL.md is not text")
    elif _size(skill_md) > MAX_SKILL_MD_BYTES:
        checked.errors.append(f"SKILL.md is larger than {MAX_SKILL_MD_BYTES // 1024} KB")
    else:
        _frontmatter(skill_md, checked)
    if files is None:
        files = {}
    if not isinstance(files, dict):
        checked.errors.append("files must be an object of paths and their text")
        return checked
    if len(files) > MAX_FILES:
        checked.errors.append(f"a skill has at most {MAX_FILES} files besides SKILL.md")
        return checked
    total = 0
    for path, text in files.items():
        normalized, why = _path(path)
        if why:
            checked.errors.append(why)
            continue
        if not isinstance(text, str) or "\x00" in text:
            checked.errors.append(f"{normalized} is not text")
            continue
        if normalized in checked.files:
            checked.errors.append(f"{normalized} is there twice")
            continue
        size = _size(text)
        if size > MAX_FILE_BYTES:
            checked.errors.append(f"{normalized} is larger than {MAX_FILE_BYTES // 1024} KB")
            continue
        total += size
        checked.files[normalized] = text
    if total > MAX_TOTAL_BYTES:
        checked.errors.append(f"the files are larger than {MAX_TOTAL_BYTES // 1024} KB together")
    if any(path.startswith("scripts/") for path in checked.files):
        checked.notes.append("scripts/ runs only on an agent that has the code executor; other agents can read the scripts, not run them.")
    return checked


def _junk(name: str) -> bool:
    return any(part in name for part in _JUNK) or name.rsplit("/", 1)[-1].startswith("._")


def read_zip(data: bytes) -> Tuple[str, Dict[str, str], List[str]]:
    """
    A skill's folder from a zip: (SKILL.md, {path: text}, notes). SKILL.md is at the
    top, or in the zip's one top folder. Files outside references/, assets/ and
    scripts/, and files that are not UTF-8 text, are left out, each with a note.
    SkillError when the zip can't be a skill.
    """
    if len(data) > MAX_ZIP_BYTES:
        raise SkillError([f"the zip is larger than {MAX_ZIP_BYTES // (1024 * 1024)} MB"])
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        entries = [info for info in archive.infolist() if not info.is_dir() and not _junk(info.filename)]
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError):
        raise SkillError(["the file is not a zip"]) from None
    if len(entries) > MAX_ZIP_ENTRIES:
        raise SkillError([f"the zip has more than {MAX_ZIP_ENTRIES} files"])
    paths = {}
    for info in entries:
        try:
            paths[_validate_relative_resource_path(info.filename)] = info
        except ValueError:
            raise SkillError([f"{info.filename}: a path in the zip leaves its folder"]) from None
    tops = {path.split("/", 1)[0] for path in paths}
    prefix = ""
    if SKILL_MD not in paths and len(tops) == 1 and f"{next(iter(tops))}/{SKILL_MD}" in paths:
        prefix = f"{next(iter(tops))}/"
    if f"{prefix}{SKILL_MD}" not in paths:
        raise SkillError([f"the zip has no {SKILL_MD} at its top or in its one top folder"])

    notes: List[str] = []
    skill_md, files, read = "", {}, 0
    for path, info in sorted(paths.items()):
        if info.flag_bits & 0x1:
            raise SkillError([f"{path} is encrypted"])
        inner = path[len(prefix):] if path.startswith(prefix) else None
        if inner is None or inner != SKILL_MD and _path(inner)[1]:
            notes.append(f"{path} is left out: a skill's files are in "
                         f"{', '.join(f + '/' for f in FOLDERS)}")
            continue
        limit = MAX_SKILL_MD_BYTES if inner == SKILL_MD else MAX_FILE_BYTES
        if info.file_size > limit:
            raise SkillError([f"{path} is larger than {limit // 1024} KB"])
        try:
            with archive.open(info) as member:
                raw = member.read(limit + 1)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError, EOFError):
            raise SkillError([f"{path} can't be read from the zip"]) from None
        if len(raw) > limit:
            raise SkillError([f"{path} is larger than {limit // 1024} KB"])
        read += len(raw)
        if read > MAX_SKILL_MD_BYTES + MAX_TOTAL_BYTES:
            raise SkillError([f"the skill's files are larger than {MAX_TOTAL_BYTES // 1024} KB together"])
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        if text is None or "\x00" in text:
            if inner == SKILL_MD:
                raise SkillError([f"{SKILL_MD} is not UTF-8 text"])
            notes.append(f"{path} is left out: only text files are kept")
            continue
        if inner == SKILL_MD:
            skill_md = text
        else:
            files[inner] = text
    return skill_md, files, notes


# Saving: the rows of a workspace's skills, and their versions

def _stamp(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _files(row: Any) -> Dict[str, str]:
    try:
        files = json.loads(row.files) if row.files else {}
    except (TypeError, ValueError):
        return {}
    return files if isinstance(files, dict) else {}


def summary(row: Skill) -> Dict[str, Any]:
    """A skill as the list shows it, without its text."""
    return {"id": row.id, "name": row.name, "description": row.description, "version": row.version,
            "file_count": len(_files(row)), "created_by": row.created_by, "created_at": _stamp(row.created_at),
            "updated_by": row.updated_by, "updated_at": _stamp(row.updated_at)}


def whole(row: Skill) -> Dict[str, Any]:
    """A skill with its SKILL.md and files."""
    return {**summary(row), "skill_md": row.skill_md, "files": _files(row)}


def list_skills(session: Any, workspace_id: int) -> List[Dict[str, Any]]:
    rows = session.query(Skill).filter(Skill.workspace_id == workspace_id).order_by(Skill.name).all()
    return [summary(row) for row in rows]


def get_skill(session: Any, workspace_id: int, skill_id: int) -> Optional[Skill]:
    """The workspace's skill of this id; None for another workspace's."""
    return session.query(Skill).filter(Skill.id == skill_id, Skill.workspace_id == workspace_id).first()


def _name_taken(session: Any, workspace_id: int, name: str, skill_id: Optional[int] = None) -> bool:
    query = session.query(Skill.id).filter(Skill.workspace_id == workspace_id, Skill.name == name)
    if skill_id is not None:
        query = query.filter(Skill.id != skill_id)
    return query.first() is not None


def _version(row: Skill, saved_by: str) -> SkillVersion:
    return SkillVersion(skill_id=row.id, version=row.version, name=row.name, description=row.description,
                        skill_md=row.skill_md, files=row.files, saved_by=saved_by)


def _checked(skill_md: Any, files: Any) -> Checked:
    checked = check(skill_md, files)
    if checked.errors:
        raise SkillError(checked.errors)
    return checked


def _add(session: Any, workspace_id: int, checked: Checked, user_id: Optional[str]) -> Skill:
    """A new row of a checked skill, at version 1, flushed and not committed."""
    row = Skill(workspace_id=workspace_id, name=checked.name, description=checked.description,
                skill_md=checked.skill_md, files=json.dumps(checked.files), version=1,
                created_by=user_id, updated_by=user_id)
    session.add(row)
    session.flush()
    session.add(_version(row, user_id))
    session.flush()
    return row


def create_skill(session: Any, workspace_id: int, skill_md: Any, files: Any, user_id: str) -> Skill:
    """A new skill of the workspace, at version 1. SkillError when it can't be saved."""
    checked = _checked(skill_md, files)
    if _name_taken(session, workspace_id, checked.name):
        raise SkillError([f"the workspace has a skill named {checked.name}"])
    try:
        row = _add(session, workspace_id, checked, user_id)
        session.commit()
    except IntegrityError:
        # Another save of the same name got there first
        session.rollback()
        raise SkillError([f"the workspace has a skill named {checked.name}"]) from None
    return row


def update_skill(session: Any, row: Skill, skill_md: Any, files: Any, user_id: str) -> Skill:
    """The skill as now saved, one version on. SkillError when it can't be saved."""
    checked = _checked(skill_md, files)
    if _name_taken(session, row.workspace_id, checked.name, row.id):
        raise SkillError([f"the workspace has a skill named {checked.name}"])
    if checked.name != row.name:
        # Agents name their skills: a rename would take it from them
        agents = agents_using(session, row.workspace_id, row.name)
        if agents:
            raise in_use_refusal(row.name, agents, "renamed")
    row.name, row.description = checked.name, checked.description
    row.skill_md, row.files = checked.skill_md, json.dumps(checked.files)
    row.version = (row.version or 1) + 1
    row.updated_by, row.updated_at = user_id, datetime.now(timezone.utc)
    try:
        session.add(_version(row, user_id))
        session.commit()
    except IntegrityError:
        # Another save took the name, or this version, first
        session.rollback()
        raise SkillError([f"{checked.name} was saved by someone else meanwhile, or the name is taken; "
                          "open it again"]) from None
    return row


def agents_using(session: Any, workspace_id: int, name: str) -> List[str]:
    """The names of the workspace's agents whose tool_config gives them this skill."""
    from .tools.skill_tools import skill_names
    rows = (session.query(AgentConfig.name, AgentConfig.tool_config)
            .join(Project, Project.id == AgentConfig.project_id)
            .filter(Project.workspace_id == workspace_id).all())
    return sorted(agent for agent, tool_config in rows if name in skill_names(tool_config))


def missing(session: Any, workspace_id: int, names: List[str]) -> List[str]:
    """The names, of these, that the workspace has no skill of."""
    if not names:
        return []
    found = {name for (name,) in session.query(Skill.name).filter(
        Skill.workspace_id == workspace_id, Skill.name.in_(names))}
    return [name for name in names if name not in found]


def in_use_refusal(name: str, agents: List[str], doing: str) -> SkillError:
    shown = ", ".join(agents[:10]) + (f" and {len(agents) - 10} more" if len(agents) > 10 else "")
    return SkillError([f"{name} can't be {doing}: agents use it ({shown}). Remove it from them first"])


def delete_skill(session: Any, row: Skill) -> None:
    """The skill and its versions, gone."""
    session.query(SkillVersion).filter(SkillVersion.skill_id == row.id).delete(synchronize_session=False)
    session.delete(row)
    session.commit()


def list_versions(session: Any, row: Skill) -> List[Dict[str, Any]]:
    """The skill's saves, newest first, each whole."""
    versions = (session.query(SkillVersion).filter(SkillVersion.skill_id == row.id)
                .order_by(SkillVersion.version.desc()).limit(MAX_VERSIONS_LISTED).all())
    return [{"version": v.version, "name": v.name, "description": v.description, "skill_md": v.skill_md,
             "files": _files(v), "saved_by": v.saved_by, "saved_at": _stamp(v.saved_at)} for v in versions]


# Carrying skills with their agents: an export or a template holds the skills its agents
# name, and an import, a copy or a move into another workspace adds those it lacks

def names_in(tool_configs: List[Any]) -> List[str]:
    """The skill names these tool_configs give their agents, each once, in order."""
    from .tools.skill_tools import skill_names
    names: List[str] = []
    for tool_config in tool_configs:
        names.extend(name for name in skill_names(tool_config) if name not in names)
    return names


def bundle(session: Any, workspace_id: Optional[int], tool_configs: List[Any]) -> List[Dict[str, Any]]:
    """The workspace's skills these agents name, whole, for an export or a template."""
    names = names_in(tool_configs)
    if not names or workspace_id is None:
        return []
    rows = {row.name: row for row in session.query(Skill).filter(
        Skill.workspace_id == workspace_id, Skill.name.in_(names))}
    return [{"name": name, "skill_md": rows[name].skill_md, "files": _files(rows[name])}
            for name in names if name in rows]


def carry(session: Any, workspace_id: int, bundled: Any, user_id: Optional[str],
          apply: bool = True) -> Dict[str, Any]:
    """
    Adds to the workspace the skills of a bundle it lacks, in the caller's transaction
    (flushed, not committed). By name:

    - added: the workspace had no skill of the name (with apply, now it has);
    - same: it has one with the same text and files;
    - kept: it has its own, different one, which its agents use;
    - refused: the bundle's skill doesn't check (check).

    added_ids maps each added name to its new row's id, for the audit log.
    """
    result: Dict[str, Any] = {"added": [], "same": [], "kept": [], "refused": [], "added_ids": {}}
    for item in bundled if isinstance(bundled, list) else []:
        if not isinstance(item, dict):
            result["refused"].append("?")
            continue
        checked = check(item.get("skill_md"), item.get("files"))
        name = checked.name or str(item.get("name") or "?")
        if checked.errors:
            result["refused"].append(name)
            continue
        if any(name in result[key] for key in ("added", "same", "kept")):
            continue
        row = session.query(Skill).filter(Skill.workspace_id == workspace_id, Skill.name == name).first()
        if row is not None:
            same = row.skill_md == checked.skill_md and _files(row) == checked.files
            result["same" if same else "kept"].append(name)
            continue
        if apply:
            result["added_ids"][name] = _add(session, workspace_id, checked, user_id).id
        result["added"].append(name)
    return result


def carry_between(session: Any, source_workspace: int, target_workspace: int, tool_configs: List[Any],
                  user_id: Optional[str], apply: bool = True) -> Optional[Dict[str, Any]]:
    """carry() of the source workspace's skills these agents name into the target, with
    missing: the names the source has no skill of either. None when they name none."""
    names = names_in(tool_configs)
    if not names:
        return None
    bundled = bundle(session, source_workspace, tool_configs)
    result = carry(session, target_workspace, bundled, user_id, apply)
    found = {item["name"] for item in bundled}
    result["missing"] = [name for name in names if name not in found]
    return result


def carried_notes(carried: Optional[Dict[str, Any]]) -> List[str]:
    """What a person should know of skills carried along, one sentence each."""
    if not carried:
        return []
    notes = []
    if carried.get("kept"):
        notes.append(f"The target workspace has its own skill(s) {', '.join(carried['kept'])}: "
                     "the agents use those, not the ones they had")
    if carried.get("refused"):
        notes.append(f"Skill(s) {', '.join(carried['refused'])} were not added: they don't pass "
                     "the checks of the Skills page")
    if carried.get("missing"):
        notes.append(f"No skill named {', '.join(carried['missing'])} was found to bring along")
    return notes


# The catalog (#498, 6.5): skills MATE ships, one folder each, as on disk in the Agent
# Skills format. The Skills page offers a copy, which goes through the same review and
# create_skill as any other skill.

CATALOG_DIR = Path(__file__).resolve().parents[2] / "templates" / "skill_catalog"


def catalog(root: Path = CATALOG_DIR) -> List[Dict[str, Any]]:
    """The catalog's skills, whole and checked, by folder name. A folder that doesn't
    check is left out, with an error logged."""
    items: List[Dict[str, Any]] = []
    folders = sorted(p for p in root.iterdir() if (p / "SKILL.md").is_file()) if root.is_dir() else []
    for folder in folders:
        files = {}
        for sub in FOLDERS:
            if (folder / sub).is_dir():
                for path in sorted((folder / sub).rglob("*")):
                    if path.is_file():
                        files[path.relative_to(folder).as_posix()] = path.read_text(encoding="utf-8")
        checked = check((folder / "SKILL.md").read_text(encoding="utf-8"), files)
        if checked.errors:
            logger.error("Catalog skill %s left out: %s", folder.name, "; ".join(checked.errors))
            continue
        items.append({"name": checked.name, "description": checked.description, "license": checked.license,
                      "skill_md": checked.skill_md, "files": checked.files})
    return items
