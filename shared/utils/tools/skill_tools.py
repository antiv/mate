"""
An agent's skills (#498, Agent Skills 6.2): the skills of its workspace that its
tool_config names,

    "skills": ["pdf-tools", "support-replies"]

read from the skills table (shared/utils/skills.py) when the agent is built.

- On ADK, a SkillToolset in lazy discovery: the agent sees list_skills, load_skill and
  load_skill_resource, and loads a skill's text when it needs it.
- On LangGraph, which can't run an ADK toolset, three functions of the same names
  (langgraph_skill_tools), added by its agent builder.

What MATE leaves out of a skill (6.3): the frontmatter keeps only name, description,
license and compatibility, so allowed-tools pre-approves nothing, adk_additional_tools
adds nothing and adk_inject_state puts no session state into the text. Scripts can be
read, never run: run_skill_script is not offered.
"""

import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

KEY = "skills"
# What an agent is offered of ADK's SkillToolset; run_skill_script is left out
OFFERED = ["list_skills", "load_skill", "load_skill_resource"]
_FOLDERS = ("references", "assets", "scripts")


def skill_names(tool_config: Any) -> List[str]:
    """The skill names a tool_config (a dict or its JSON) gives an agent, each once."""
    if isinstance(tool_config, str):
        try:
            tool_config = json.loads(tool_config) if tool_config.strip() else {}
        except (TypeError, ValueError):
            return []
    raw = tool_config.get(KEY) if isinstance(tool_config, dict) else None
    if not isinstance(raw, list):
        return []
    names: List[str] = []
    for name in raw:
        if isinstance(name, str) and name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names


def validate(tool_config: Any) -> List[str]:
    """What is wrong with the skills entry's form, for an agent being saved; [] when fine."""
    if isinstance(tool_config, str):
        try:
            tool_config = json.loads(tool_config) if tool_config.strip() else {}
        except (TypeError, ValueError):
            return []
    if not isinstance(tool_config, dict) or tool_config.get(KEY) is None:
        return []
    raw = tool_config[KEY]
    if not isinstance(raw, list) or not all(isinstance(name, str) and name.strip() for name in raw):
        return ["skills must be a list of skill names"]
    return []


def _adk_skill(row: Any) -> Any:
    """An ADK Skill of a saved row, with only the frontmatter MATE uses."""
    from google.adk.skills._utils import _build_scripts, _parse_skill_md_content
    from google.adk.skills.models import Frontmatter, Resources, Skill

    raw, body = _parse_skill_md_content(row.skill_md)
    frontmatter = Frontmatter(name=row.name, description=row.description,
                              license=raw.get("license") if isinstance(raw.get("license"), str) else None,
                              compatibility=raw.get("compatibility")
                              if isinstance(raw.get("compatibility"), str) else None)
    try:
        files = json.loads(row.files) if row.files else {}
    except (TypeError, ValueError):
        files = {}
    by_folder: Dict[str, Dict[str, str]] = {folder: {} for folder in _FOLDERS}
    for path, text in (files.items() if isinstance(files, dict) else []):
        folder, _, rest = str(path).partition("/")
        if folder in by_folder and rest and isinstance(text, str):
            by_folder[folder][rest] = text
    return Skill(frontmatter=frontmatter, instructions=body,
                 resources=Resources(references=by_folder["references"], assets=by_folder["assets"],
                                     scripts=_build_scripts(by_folder["scripts"])))


def load_agent_skills(names: List[str], project_id: Optional[int], agent_name: str = "unknown") -> List[Any]:
    """The ADK Skills of these names in the workspace of the agent's project. A name the
    workspace has no skill of, or a skill that no longer parses, is left out with a
    warning; [] without a database."""
    if not names:
        return []
    from ..database_client import get_database_client
    from ..models import Skill as SkillRow
    from ..workspaces import workspace_of_project

    db = get_database_client()
    session = db.get_session() if db else None
    if not session:
        logger.error("Skills of agent %s not loaded: no database session", agent_name)
        return []
    try:
        workspace_id = workspace_of_project(session, project_id)
        if workspace_id is None:
            logger.warning("Skills of agent %s not loaded: its project %s has no workspace", agent_name, project_id)
            return []
        rows = {row.name: row for row in session.query(SkillRow).filter(
            SkillRow.workspace_id == workspace_id, SkillRow.name.in_(names))}
        skills = []
        for name in names:
            row = rows.get(name)
            if row is None:
                logger.warning("Agent %s names skill %s, which its workspace doesn't have", agent_name, name)
                continue
            try:
                skills.append(_adk_skill(row))
            except Exception as e:
                logger.error("Skill %s of agent %s left out: %s", name, agent_name, e)
        return skills
    finally:
        session.close()


def create_skill_tools_from_config(config: Dict[str, Any]) -> List[Any]:
    """The ADK SkillToolset of the agent's skills; [] when it has none."""
    agent_name = config.get("name", "unknown")
    skills = load_agent_skills(skill_names(config.get("tool_config")), config.get("project_id"), agent_name)
    if not skills:
        return []
    from google.adk.tools.skill_toolset import SkillDiscoveryMode, SkillToolset

    class _NoScripts(SkillToolset):
        # ADK would tell the model scripts run when the agent has a code executor,
        # though run_skill_script is filtered out; here they never do
        def _offers_script_tool(self, context: Any) -> bool:
            return False

    logger.info("Agent %s has %d skill(s): %s", agent_name, len(skills), ", ".join(s.name for s in skills))
    return [_NoScripts(skills, tool_filter=list(OFFERED), discovery_mode=SkillDiscoveryMode.LAZY)]


def langgraph_skill_tools(skills: List[Any]) -> List[Any]:
    """list_skills, load_skill and load_skill_resource over these skills, as plain
    functions for the LangGraph runtime; [] when there are none."""
    if not skills:
        return []
    by_name = {skill.name: skill for skill in skills}

    def list_skills() -> List[Dict[str, str]]:
        """List the skills you can load: each has a name, and a description of when to use it.
        Call this when a task might be covered by a skill, then load_skill the one that fits
        before you do the task."""
        return [{"name": s.name, "description": s.description} for s in by_name.values()]

    def load_skill(skill_name: str) -> Dict[str, Any]:
        """Load a skill's instructions, and the files it has, by the skill's name from
        list_skills. Follow the instructions for the task the skill is for."""
        skill = by_name.get(skill_name)
        if skill is None:
            return {"error": f"There is no skill named {skill_name}. Call list_skills for the names."}
        files = ([f"references/{p}" for p in skill.resources.references]
                 + [f"assets/{p}" for p in skill.resources.assets]
                 + [f"scripts/{p}" for p in skill.resources.scripts])
        return {"skill_name": skill.name, "instructions": skill.instructions, "files": files}

    def load_skill_resource(skill_name: str, file_path: str) -> Dict[str, Any]:
        """Read one file of a loaded skill: a path load_skill listed, such as
        references/forms.md. Scripts can be read, not run."""
        skill = by_name.get(skill_name)
        if skill is None:
            return {"error": f"There is no skill named {skill_name}. Call list_skills for the names."}
        folder, _, rest = (file_path or "").partition("/")
        found = {"references": skill.resources.references, "assets": skill.resources.assets,
                 "scripts": skill.resources.scripts}.get(folder, {}).get(rest)
        if found is None:
            return {"error": f"The skill {skill_name} has no file {file_path}."}
        return {"skill_name": skill.name, "file_path": file_path, "content": str(found)}

    return [list_skills, load_skill, load_skill_resource]
