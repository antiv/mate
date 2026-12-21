"""
Knowledge sources carried with agents and projects (#555, 2.5). See docs/dev/knowledge-store.md.

- Move project to another workspace: the project's sources go with it, the same rows
  with their documents, chunks and vectors (move_project_sources). Agents' source_ids
  stay right.
- Clone to project, Copy to workspace and Move to workspace (a tree, into a project that
  exists): the sources the tree's agents search are copied into the target project with
  their documents, chunks and vectors (copy_used_sources), and the agents' source_ids
  name the copies (remap). The originals stay for the source project's agents.
- Export and import, templates: a source's settings (definitions), never its key or
  its documents. An import makes the sources the project lacks, matched by kind and
  name (make_sources): a site syncs, an upload starts empty, and a Drive or S3 source
  waits for a key.

A key never leaves its workspace: a Drive or S3 source that arrives in another
workspace has none, and its schedule waits until one is entered on the Knowledge page.
"""

import json
from typing import Any, Callable, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from . import knowledge_store, knowledge_sync
from .models import KnowledgeSource
from .tools.knowledge_tools import knowledge_settings

# The kinds whose sync needs a key of the workspace's
KEYED = knowledge_sync.KEYED
NO_KEY = "It has no key in this workspace: enter one on the Knowledge page to sync it"
_MAX_NAME = 255


def _tool_config(value: Any) -> Dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else {}
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def used_sources(session: Session, project_id: int, tool_configs: Iterable[Any]) -> List[KnowledgeSource]:
    """The project's sources these agents' Knowledge tools search: those their source_ids
    name, or every one for an agent that names none. Ids of other projects count for
    nothing, as in a search."""
    ids: set = set()
    every = False
    for tool_config in tool_configs:
        settings = knowledge_settings(_tool_config(tool_config).get("knowledge"))
        if settings is None:
            continue
        if settings["source_ids"] is None:
            every = True
        else:
            ids.update(settings["source_ids"])
    if not every and not ids:
        return []
    # A person's own folder is theirs: it is never copied, exported or kept by a template
    query = session.query(KnowledgeSource).filter(KnowledgeSource.project_id == project_id,
                                                  KnowledgeSource.kind != "client")
    if not every:
        query = query.filter(KnowledgeSource.id.in_(sorted(ids)))
    return query.order_by(KnowledgeSource.id).all()


def remap(tool_config: Any, id_map: Dict[int, int]) -> Any:
    """The tool config with its Knowledge source_ids turned into the ids they map to; an id
    that maps to nothing is dropped. When none maps, Knowledge is turned off: an empty
    list would search every source. A JSON string stays a string, a dict a dict."""
    config = _tool_config(tool_config)
    entry = config.get("knowledge")
    if not isinstance(entry, dict) or not isinstance(entry.get("source_ids"), list):
        return tool_config
    named = entry["source_ids"]
    entry["source_ids"] = [id_map[i] for i in named if isinstance(i, int) and not isinstance(i, bool) and i in id_map]
    if named and not entry["source_ids"]:
        config["knowledge"] = False
    return json.dumps(config) if isinstance(tool_config, str) else config


def _without_key(kind: str) -> Dict[str, Any]:
    """A keyed source's fields in a workspace that hasn't given it a key: no schedule run
    until one is entered."""
    return {"credentials": None, "next_sync_at": None, "status": "error", "error": NO_KEY} \
        if kind in KEYED else {"credentials": None}


def check_copy(session: Session, sources: List[KnowledgeSource], target_project_id: int) -> None:
    """Raises KnowledgeLimitError when the target project can't take the sources' vectors."""
    knowledge_store.check_room(session, target_project_id,
                               knowledge_store.embedded_chunks(session, [s.id for s in sources]))


def copy_used_sources(session: Session, sources: List[KnowledgeSource], target_project_id: int,
                      target_workspace: int, created_by: Optional[str]) -> Dict[str, Any]:
    """Copies the sources into the target project, in the caller's transaction. Into another
    workspace a copy has no key. Returns the ids' map, the copies' names, and those
    that wait for a key ("to_enter")."""
    id_map: Dict[int, int] = {}
    to_enter: List[str] = []
    for source in sources:
        across = source.workspace_id != target_workspace
        fields: Dict[str, Any] = {"created_by": created_by}
        if across:
            fields.update(_without_key(source.kind))
            if source.kind in KEYED:
                to_enter.append(source.name)
        copy = knowledge_store.copy_source(session, source, target_project_id, target_workspace, **fields)
        id_map[source.id] = copy.id
    return {"id_map": id_map, "copied": [s.name for s in sources], "to_enter": to_enter}


def syncing(sources: Iterable[KnowledgeSource]) -> List[str]:
    """The sources a sync is writing to now: a move waits for it to end."""
    return [s.name for s in sources if s.status == "syncing" and not knowledge_sync.claim_is_stale(s)]


def move_project_sources(session: Session, sources: List[KnowledgeSource], project_id: int,
                         target_project_id: int, target_workspace: int) -> None:
    """Puts the project's sources, documents, chunks and vectors in the target project, in
    the caller's transaction. A Drive or S3 source loses its key."""
    for source in sources:
        for name, value in _without_key(source.kind).items():
            setattr(source, name, value)
        source.workspace_id = target_workspace
        source.project_id = target_project_id
    session.flush()
    knowledge_store.move_project_knowledge(session, project_id, target_project_id, target_workspace)


# ---------------------------------------------------------------- export, import, templates


def definition(source: KnowledgeSource) -> Dict[str, Any]:
    """What an export or a template keeps of a source: its settings, never its key or
    documents. `id` is the one the agents' source_ids name in the file."""
    return {"id": source.id, "project_id": source.project_id, "kind": source.kind, "name": source.name,
            "config": knowledge_sync.config_of(source), "schedule": source.schedule,
            "embedding_model": source.embedding_model}


def definitions(session: Session, agents: Iterable[Any]) -> List[Dict[str, Any]]:
    """The definitions of the sources the agents (rows with project_id and tool_config)
    search, each once."""
    by_project: Dict[int, List[Any]] = {}
    for agent in agents:
        by_project.setdefault(agent.project_id, []).append(agent.tool_config)
    found: Dict[int, KnowledgeSource] = {}
    for project_id, tool_configs in by_project.items():
        for source in used_sources(session, project_id, tool_configs):
            found[source.id] = source
    return [definition(found[i]) for i in sorted(found)]


def ids_by_name(session: Session, project_id: int, items: Iterable[Any]) -> Dict[int, int]:
    """The ids of the project's sources that the definitions name, matched by kind and
    name: what a template's source_ids are in a project made from it."""
    held = {(s.kind, s.name): s.id for s in session.query(KnowledgeSource).filter(
        KnowledgeSource.project_id == project_id)}
    found: Dict[int, int] = {}
    for item in items:
        if isinstance(item, dict) and _is_id(item.get("id")):
            match = held.get((item.get("kind"), str(item.get("name") or "").strip()))
            if match is not None:
                found[item["id"]] = match
    return found


def _is_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def make_sources(session: Session, items: Any, project_of: Callable[[Dict[str, Any]], Optional[int]],
                 workspace_id: int, created_by: Optional[str]) -> Dict[str, Any]:
    """Makes the sources of an import or a template in the caller's transaction, each in
    the project project_of() gives it (None skips it). One the project has, of the same
    kind and name, is used as it is. A definition is checked as one a person enters:
    a site's address against the workspace's outbound rules too.

    Returns the ids' map (the file's ids to the project's), the names made, those that
    wait for a key ("to_enter") or files ("to_upload"), those refused ("skipped") and
    the ids of the sites to sync once committed ("to_sync")."""
    report: Dict[str, Any] = {"id_map": {}, "made": [], "to_enter": [], "to_upload": [],
                              "skipped": [], "to_sync": []}
    if not isinstance(items, list):
        return report
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        name = name.strip() if isinstance(name, str) else ""
        kind = item.get("kind")
        if not name or len(name) > _MAX_NAME:
            report["skipped"].append("A knowledge source without a usable name")
            continue
        project_id = project_of(item)
        if project_id is None:
            report["skipped"].append(f"Knowledge source {name}: its project isn't here")
            continue
        existing = session.query(KnowledgeSource).filter_by(project_id=project_id, kind=kind, name=name).first()
        if existing is not None:
            if _is_id(item.get("id")):
                report["id_map"][item["id"]] = existing.id
            continue
        model = item.get("embedding_model")
        try:
            config, _ = knowledge_sync.checked_settings(kind, item.get("config"), {}, workspace_id,
                                                        credentials_required=False)
            schedule = knowledge_sync.checked_schedule(item.get("schedule"))
            if model is not None and (not isinstance(model, str) or len(model) > 255):
                raise knowledge_sync.SourceError("embedding_model must be a model's name, or off")
        except knowledge_sync.SourceError as e:
            report["skipped"].append(f"Knowledge source {name}: {e}")
            continue
        source = KnowledgeSource(
            workspace_id=workspace_id, project_id=project_id, kind=kind, name=name,
            embedding_model=(model or "").strip() or None, config=json.dumps(config), schedule=schedule,
            next_sync_at=knowledge_sync.next_run(schedule), status="idle", created_by=created_by)
        for field, value in _without_key(kind).items():
            setattr(source, field, value)
        session.add(source)
        session.flush()
        if _is_id(item.get("id")):
            report["id_map"][item["id"]] = source.id
        report["made"].append(name)
        if kind in KEYED:
            report["to_enter"].append(name)
        elif kind == "upload":
            report["to_upload"].append(name)
        else:
            report["to_sync"].append(source.id)
    return report


def start_syncs(session: Session, source_ids: Iterable[int]) -> None:
    """Starts the first sync of sources an import made, once they are committed."""
    for source_id in source_ids:
        if knowledge_sync.claim(session, source_id):
            knowledge_sync.start_sync(source_id)


def notes(report: Dict[str, Any]) -> List[str]:
    """What a person does next about the sources an import made or skipped."""
    lines = [f"Knowledge source {n}: enter its key on the Knowledge page" for n in report.get("to_enter", [])]
    lines += [f"Knowledge source {n}: upload its files on the Knowledge page" for n in report.get("to_upload", [])]
    return lines + list(report.get("skipped", []))
