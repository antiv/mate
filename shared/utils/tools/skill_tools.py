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
adds nothing and adk_inject_state puts no session state into the text.

Scripts can be read by any agent, and run (run_skill_script) only by an agent that has
the code executor and may use it (ToolFactory.code_executor_allowed: its workspace has
the platform's code feature, and no widget key names it). They run where the code
executor's code does (sandbox.run_in), with its timeout and output caps, in a folder
holding the skill's files. On the server they get none of its environment, but that is
not a sandbox: a script can still read and write whatever the server's user can.
"""

import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from google.adk.tools.tool_context import ToolContext

from .. import sandbox
from . import sandbox_files

logger = logging.getLogger(__name__)

KEY = "skills"
# What an agent is offered of ADK's SkillToolset; run_skill_script is left out
OFFERED = ["list_skills", "load_skill", "load_skill_resource"]
SCRIPT_TOOL = "run_skill_script"
# What the model reads of run_skill_script when it runs in the sandbox
FILES_NOTE = ("What the script saves in the folder out of its working folder is given to the person; "
              "the answer names those files.")
_FOLDERS = ("references", "assets", "scripts")
_INTERPRETERS = {"py": sys.executable, "sh": "bash", "bash": "bash"}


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


def scripts_allowed(config: Dict[str, Any]) -> bool:
    """Whether the agent may run its skills' scripts: it has the code executor in its
    tool_config, and code_executor_allowed lets it run code."""
    tool_config = config.get("tool_config")
    if isinstance(tool_config, str):
        try:
            tool_config = json.loads(tool_config) if tool_config.strip() else {}
        except (TypeError, ValueError):
            return False
    if not isinstance(tool_config, dict) or tool_config.get("code_executor") in (None, False):
        return False
    from .tool_factory import ToolFactory
    return ToolFactory.code_executor_allowed(config)


def _script_env(home: str) -> Dict[str, str]:
    """What a script's process gets of the environment: enough to find its interpreter,
    none of the server's keys."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "TMPDIR": home,
           "PYTHONDONTWRITEBYTECODE": "1"}
    for name in ("LANG", "LC_ALL", "SYSTEMROOT"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    return env


def _command(skill: Any, file_path: str, argv: List[str]) -> List[str]:
    """What runs one of the skill's scripts, scripts/<name>.py, .sh or .bash, with argv after
    it; ValueError when it can't be run."""
    rest = file_path[len("scripts/"):] if file_path.startswith("scripts/") else file_path
    script = skill.resources.scripts.get(rest)
    if script is None:
        raise ValueError(f"The skill {skill.name} has no script {file_path}. Its scripts: "
                         f"{', '.join('scripts/' + p for p in skill.resources.scripts) or 'none'}.")
    interpreter = _INTERPRETERS.get(rest.rsplit(".", 1)[-1].lower() if "." in rest else "")
    if interpreter is None:
        raise ValueError(f"{file_path} can't be run: a script ends in .py, .sh or .bash.")
    return [interpreter, f"scripts/{rest}", *[str(a) for a in argv]]


async def run_script_in_sandbox(skill: Any, file_path: str, argv: List[str], timeout: int, agent_name: str,
                                tool_context: Any, names: Optional[List[str]] = None) -> Dict[str, Any]:
    """run_script in the sandbox, with the conversation's files of these names in the script's
    working folder. What the script leaves in its folder out is saved in the conversation."""
    try:
        interpreter, *command = _command(skill, file_path, argv)
    except ValueError as error:
        return {"error": str(error)}
    logger.info("Agent %s runs %s of skill %s in the sandbox", agent_name, file_path, skill.name)
    files = {f"{folder}/{path}": content if isinstance(content, bytes) else str(content).encode()
             for folder, contents in (("references", skill.resources.references),
                                      ("assets", skill.resources.assets),
                                      ("scripts", skill.resources.scripts))
             for path, content in contents.items()}
    return await sandbox_files.run(files, ["python" if interpreter == sys.executable else interpreter, *command],
                                   timeout, tool_context, names)


def run_script(skill: Any, file_path: str, argv: List[str], timeout: int,
               agent_name: str = "unknown") -> Dict[str, Any]:
    """Runs one of the skill's scripts on the server. The skill's files are written to a new
    folder, the script's working folder, which is removed afterwards."""
    try:
        command = _command(skill, file_path, argv)
    except ValueError as error:
        return {"error": str(error)}
    from .code_executor_tools import run_capped

    with tempfile.TemporaryDirectory(prefix="mate_skill_") as tmp:
        root = (Path(tmp) / skill.name).resolve()
        for folder, files in (("references", skill.resources.references),
                              ("assets", skill.resources.assets), ("scripts", skill.resources.scripts)):
            for path, content in files.items():
                target = (root / folder / path).resolve()
                if not target.is_relative_to(root):
                    return {"error": f"The skill {skill.name} has a file outside its folder: {folder}/{path}."}
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    target.write_bytes(content)
                else:
                    target.write_text(str(content), encoding="utf-8")
        logger.info("Agent %s runs %s of skill %s", agent_name, file_path, skill.name)
        return run_capped(command, timeout, cwd=str(root), env=_script_env(tmp))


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
    import asyncio

    from google.adk.tools.skill_toolset import (
        RunSkillScriptTool, SkillDiscoveryMode, SkillToolset, _build_script_cli_args,
    )
    from .code_executor_tools import configured_timeout

    scripts = any(skill.resources.scripts for skill in skills) and scripts_allowed(config)
    timeout = configured_timeout(config.get("tool_config"))
    in_sandbox = sandbox.run_in(config.get("tool_config")) == sandbox.SANDBOX

    class _MateSkills(SkillToolset):
        # ADK offers scripts whenever the agent has an ADK code executor; here, only
        # when MATE's code executor rules let this agent run code
        def _offers_script_tool(self, context: Any) -> bool:
            return scripts

    class _RunScript(RunSkillScriptTool):
        # ADK's declaration and checks, MATE's way of running (run_script)
        def _get_declaration(self) -> Any:
            declaration = super()._get_declaration()
            if in_sandbox:
                declaration.description += " " + FILES_NOTE
                declaration.parameters_json_schema["properties"]["files"] = {
                    "type": "array", "items": {"type": "string"},
                    "description": "Names of files of this conversation the script needs."}
            return declaration

        async def run_async(self, *, args: Dict[str, Any], tool_context: Any) -> Any:
            skill = self._toolset._get_skill(args.get("skill_name") or "")
            if skill is None:
                return {"error": f"There is no skill named {args.get('skill_name')}. Call list_skills for the names.",
                        "error_code": "SKILL_NOT_FOUND"}
            script_args, short_options, positional = (args.get("args"), args.get("short_options"),
                                                      args.get("positional_args"))
            if (script_args is not None and not isinstance(script_args, (dict, list))
                    or short_options is not None and not isinstance(short_options, dict)
                    or positional is not None and not isinstance(positional, list)
                    or isinstance(script_args, list) and (short_options or positional)):
                return {"error": "args is an object or a list of strings, short_options an object and "
                                 "positional_args a list; with args a list, give neither of the others.",
                        "error_code": "INVALID_ARGUMENTS"}
            argv = _build_script_cli_args(script_args, short_options, positional)
            if in_sandbox:
                return await run_script_in_sandbox(skill, args.get("file_path") or "", argv, timeout, agent_name,
                                                   tool_context, args.get("files"))
            return await asyncio.to_thread(run_script, skill, args.get("file_path") or "", argv, timeout,
                                           agent_name)

    logger.info("Agent %s has %d skill(s)%s: %s", agent_name, len(skills), " with scripts" if scripts else "",
                ", ".join(s.name for s in skills))
    toolset = _MateSkills(skills, tool_filter=list(OFFERED) + ([SCRIPT_TOOL] if scripts else []),
                          discovery_mode=SkillDiscoveryMode.LAZY)
    toolset._tools = [_RunScript(toolset) if isinstance(tool, RunSkillScriptTool) else tool
                      for tool in toolset._tools]
    return [toolset]


def langgraph_skill_tools(skills: List[Any], config: Optional[Dict[str, Any]] = None) -> List[Any]:
    """list_skills, load_skill and load_skill_resource over these skills, as plain
    functions for the LangGraph runtime, and run_skill_script when the agent of config
    may run scripts (scripts_allowed); [] when there are none."""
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

    tools = [list_skills, load_skill, load_skill_resource]
    if config and any(skill.resources.scripts for skill in skills) and scripts_allowed(config):
        from .code_executor_tools import configured_timeout
        timeout = configured_timeout(config.get("tool_config"))
        agent_name = config.get("name", "unknown")

        def run_skill_script(skill_name: str, file_path: str, args: Optional[List[str]] = None) -> Dict[str, Any]:
            """Run one of a loaded skill's scripts, such as scripts/fill.py, when its
            instructions say to. args are the script's command-line arguments, each a
            string. Answers with the script's stdout, stderr and exit_code."""
            skill = by_name.get(skill_name)
            if skill is None:
                return {"error": f"There is no skill named {skill_name}. Call list_skills for the names."}
            if args is not None and not isinstance(args, list):
                return {"error": "args is a list of strings."}
            return run_script(skill, file_path or "", args or [], timeout, agent_name)

        async def run_skill_script_in_sandbox(skill_name: str, file_path: str, args: Optional[List[str]] = None,
                                              files: Optional[List[str]] = None,
                                              tool_context: ToolContext = None) -> Dict[str, Any]:
            skill = by_name.get(skill_name)
            if skill is None:
                return {"error": f"There is no skill named {skill_name}. Call list_skills for the names."}
            if args is not None and not isinstance(args, list):
                return {"error": "args is a list of strings."}
            return await run_script_in_sandbox(skill, file_path or "", args or [], timeout, agent_name,
                                               tool_context, files)

        if sandbox.run_in(config.get("tool_config")) == sandbox.SANDBOX:
            run_skill_script_in_sandbox.__name__ = run_skill_script.__name__
            run_skill_script_in_sandbox.__doc__ = f"{run_skill_script.__doc__} {FILES_NOTE}"
            tools.append(run_skill_script_in_sandbox)
        else:
            tools.append(run_skill_script)
    return tools
