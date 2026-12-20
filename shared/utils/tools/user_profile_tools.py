"""
The user profile tools: what an agent keeps on purpose about the person it talks to, as
facts of its root agent (documents/design/profile-facts.md, #587 step 0.3). Every agent
of the tree with the tools shares them; another root agent has its own.

- remember_about_user(fact): keeps one fact the person said about themselves.
- forget_about_user(fact_id): deletes one of the person's facts.
- get_user_profile(): the person's facts with their ids.
- update_user_profile: replaced; it answers so and saves nothing, for instructions
  written before 2.5 that still call it.

An agent has them with tool_config.user_profile (#599). A fact is checked as one that
long-term memory keeps: person_memory.refusal, then the agent's output guardrails (#600).
"""

import json
import logging
from typing import Dict, Any, List, Optional, Tuple
from google.adk.tools.tool_context import ToolContext
from ..context_values import context_values, user_id_of as _get_user_id_from_context

logger = logging.getLogger(__name__)

NOBODY = ("Nobody to remember: this conversation has no known person (an anonymous caller), "
          "so nothing about them is kept.")


def _person_of(tool_context: Any) -> Optional[str]:
    """The person of the run (its end-user tag, as long-term memory keeps them), or None."""
    from ..end_users import of_metadata
    from ..person_memory import person_of_run
    invocation = getattr(tool_context, "_invocation_context", None)
    run_config = getattr(invocation, "run_config", None)
    tag = of_metadata(getattr(run_config, "custom_metadata", None))
    return person_of_run(tag, _get_user_id_from_context(tool_context))


def _open_session() -> Any:
    from ..database_client import get_database_client
    db_client = get_database_client()
    return db_client.get_session() if db_client else None


def _root_of(tool_context: Any) -> Optional[str]:
    """The root agent of the run: the facts are its. On ADK the invocation's agent's root;
    the langgraph runtime gives the root's name as the agent's."""
    invocation = getattr(tool_context, "_invocation_context", None)
    agent = getattr(invocation, "agent", None)
    if agent is not None:
        name = getattr(getattr(agent, "root_agent", None) or agent, "name", None)
        if name:
            return name
    return getattr(tool_context, "agent_name", None)


def _scope(session: Any, root: Optional[str]) -> Dict[str, Optional[int]]:
    """The workspace and project of the root agent."""
    from ..log_projects import scope_of_agent
    return scope_of_agent(session, root)


def get_user_profile(tool_context: ToolContext = None) -> str:
    """
    Get the profile of the person you are talking to: the facts you (and the agents you
    work with) kept about them, each with its id (for forget_about_user), and any profile written
    before these facts existed. It is usually already in your instructions.

    Args:
        tool_context: Tool context (automatically provided by ADK)

    Returns:
        The profile as text, or a message if there is none
    """
    try:
        from ..person_memory import MAX_PER_PERSON, profile_block
        from ..models import User
        session = _open_session()
        if session is None:
            return "Error: the profile could not be read"
        try:
            root = _root_of(tool_context)
            scope = _scope(session, root)
            person = _person_of(tool_context) if scope["workspace_id"] is not None else None
            user_id = _get_user_id_from_context(tool_context)
            legacy = session.query(User.profile_data).filter(User.user_id == user_id).scalar() \
                if user_id else None
            # Every fact, not only those in the prompt, so any one can be forgotten
            block = profile_block(session, scope["workspace_id"], root, person, "", legacy,
                                  limit=MAX_PER_PERSON)
        finally:
            session.close()
        return block or "No profile for this person yet."
    except Exception as e:
        logger.error(f"Error getting user profile: {e}", exc_info=True)
        return f"Error retrieving user profile: {str(e)}"


def remember_about_user(fact: str, tool_context: ToolContext = None) -> str:
    """
    Keep one fact the person you are talking to said about themselves, for this and later
    conversations with you and the agents you work with.

    Use it only for what the person stated about themselves: their name, role, background,
    skills, preferences or goals, one fact per call, in a short sentence. Do not infer
    facts from a question or a task. A question about a club, a job or a lesson does not
    mean the person belongs to it or holds a role in it. When you are not sure the person
    meant a fact about themselves, don't save it, or ask them first. What an operator of
    the team said ("[operator] said") is not the person's word. Never keep a password,
    a card number or a key.

    Args:
        fact: One fact, at most 300 characters, such as "Coaches juniors at a chess club."
        tool_context: Tool context (automatically provided by ADK)

    Returns:
        The fact's id when it was kept, or why it was not
    """
    try:
        from .. import person_memory
        fact = " ".join((fact or "").split())
        reason = person_memory.refusal(fact)
        if reason:
            return f"Not saved: the fact is {reason}. Keep one short fact per call, never a secret."
        person = _person_of(tool_context)
        if person is None:
            return NOBODY
        fact, refused = _checked(fact, tool_context)
        if refused:
            return f"Not saved: {refused}."
        session = _open_session()
        if session is None:
            return "Error: the fact could not be saved"
        try:
            root = _root_of(tool_context)
            scope = _scope(session, root)
            if scope["workspace_id"] is None or not root:
                return "Error: this agent belongs to no workspace, so nothing is kept"
            row, renewed = person_memory.remember_fact(
                session, scope["workspace_id"], scope["project_id"], root, person,
                _get_user_id_from_context(tool_context), fact, context_values(tool_context)[2])
            session.commit()
            fact_id = row.id
        finally:
            session.close()
        return (f"Already known, kept for longer (fact {fact_id})." if renewed
                else f"Saved as fact {fact_id}: {fact}")
    except Exception as e:
        logger.error(f"Error saving a profile fact: {e}", exc_info=True)
        return f"Error saving the fact: {str(e)}"


def forget_about_user(fact_id: int, tool_context: ToolContext = None) -> str:
    """
    Delete one fact about the person you are talking to, by its id (shown in your
    instructions and by get_user_profile): when the person asks you to forget it, or it
    turns out to be wrong.

    Args:
        fact_id: The fact's id
        tool_context: Tool context (automatically provided by ADK)

    Returns:
        Whether the fact was deleted
    """
    try:
        from .. import person_memory
        person = _person_of(tool_context)
        if person is None:
            return NOBODY
        session = _open_session()
        if session is None:
            return "Error: the fact could not be deleted"
        try:
            root = _root_of(tool_context)
            scope = _scope(session, root)
            deleted = scope["workspace_id"] is not None and bool(root) and person_memory.forget_fact(
                session, scope["workspace_id"], root, person, int(fact_id))
            session.commit()
        finally:
            session.close()
        return f"Fact {fact_id} deleted." if deleted else f"No fact {fact_id} about this person."
    except Exception as e:
        logger.error(f"Error deleting a profile fact: {e}", exc_info=True)
        return f"Error deleting the fact: {str(e)}"


def update_user_profile(profile_data: str = "", tool_context: ToolContext = None) -> str:
    """
    Replaced: call remember_about_user with one fact the person said about themselves,
    and forget_about_user to delete one. This tool saves nothing.

    Args:
        profile_data: Ignored
        tool_context: Tool context (automatically provided by ADK)

    Returns:
        Which tools to use instead
    """
    return ("Not saved: update_user_profile was replaced. Call remember_about_user once for each "
            "fact the person said about themselves, and forget_about_user(fact_id) to delete one.")


def _checked(profile_data: str, tool_context: Any) -> Tuple[str, Optional[str]]:
    """The text as it may be stored and None, or why it may not be: the same checks as a
    fact long-term memory keeps (person_memory.looks_like_secret, then the agent's output
    guardrails, which may redact it)."""
    from ..person_memory import looks_like_secret
    if looks_like_secret(profile_data):
        return profile_data, ("it holds what looks like a password, a card number or a key, "
                              "which a profile never keeps")
    agent = _agent_config(getattr(tool_context, "agent_name", None))
    if agent is None or not agent.guardrail_config:
        return profile_data, None
    from ..memory_extraction import guarded_text
    try:
        guarded = guarded_text(agent, profile_data, context_values(tool_context)[2])
    except Exception as e:
        logger.warning("Profile not saved: the guardrails of %s did not load: %s", agent.name, e)
        return profile_data, "the agent's guardrails could not be checked"
    if guarded is None or looks_like_secret(guarded):
        return profile_data, "the agent's guardrails blocked it"
    return guarded, None


def _agent_config(agent_name: Optional[str]) -> Any:
    """The agent's row, or None (no name, no database, or an agent only in code)."""
    if not agent_name:
        return None
    from ..models import AgentConfig
    session = _open_session()
    if session is None:
        return None
    try:
        agent = session.query(AgentConfig).filter(AgentConfig.name == agent_name).first()
        if agent is not None:
            session.expunge(agent)
        return agent
    finally:
        session.close()


PROFILE_TOOL_NAMES = frozenset({"get_user_profile", "remember_about_user", "forget_about_user",
                                "update_user_profile"})


def profile_enabled(tool_config: Any) -> bool:
    """Whether a tool_config turns the profile tools on: "user_profile" true, or an
    object without "enabled": false."""
    config = _as_dict(tool_config)
    value = (config or {}).get("user_profile")
    if isinstance(value, dict):
        return value.get("enabled") is not False
    return value is True


def has_profile_tools(agent: Any) -> bool:
    """Whether an ADK agent was built with the profile tools."""
    for tool in getattr(agent, "tools", None) or ():
        if (getattr(tool, "name", None) or getattr(tool, "__name__", None)) in PROFILE_TOOL_NAMES:
            return True
    return False


def create_user_profile_tools_from_config(config: Dict[str, Any]) -> List[Any]:
    """
    Create user profile tools for agent.
    
    Args:
        config: Agent configuration dictionary containing tool_config with user_profile config
    
    Returns:
        List of user profile tools (get_user_profile and update_user_profile)
    """
    tools = []
    
    try:
        # Parse tool_config to get user_profile configuration
        tool_config = config.get('tool_config')
        if not tool_config:
            return []
        
        if isinstance(tool_config, str):
            import json
            tool_config_dict = json.loads(tool_config)
        else:
            tool_config_dict = tool_config
        
        if not profile_enabled(tool_config_dict):
            return []
        
        tools += [get_user_profile, remember_about_user, forget_about_user, update_user_profile]
        
        logger.info(f"Created user profile tools for agent {config.get('name', 'unknown')}")
        
    except Exception as e:
        logger.error(f"Error creating user profile tools: {e}", exc_info=True)
    
    return tools



# The migration that made the tools an option per agent: before it every agent had them
PROFILE_OPT_IN_MIGRATION = "071"


def _as_dict(tool_config: Any) -> Optional[Dict[str, Any]]:
    """A tool_config as a dict: {} when empty, None when it isn't a JSON object."""
    if not tool_config:
        return {}
    if isinstance(tool_config, dict):
        return tool_config
    if isinstance(tool_config, str):
        try:
            parsed = json.loads(tool_config)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def keep_agents_profile_choice(template_tool_config: Any, agent_tool_config: Any) -> Any:
    """
    A template's tool_config for an agent made from it, with the agent's user_profile
    value added when the template doesn't name one. Agents of a template that predates
    the option got "user_profile": true from V071; a template sync must neither list
    that as a change nor take it away. Returned in the form it came in.
    """
    if not template_tool_config:
        return template_tool_config  # a sync leaves the agent's tool_config as it is
    template = _as_dict(template_tool_config)
    agent = _as_dict(agent_tool_config)
    if template is None or not agent or "user_profile" not in agent or "user_profile" in template:
        return template_tool_config
    merged = {**template, "user_profile": agent["user_profile"]}
    return json.dumps(merged) if isinstance(template_tool_config, str) else merged


def snapshot_with_profile_tools(session: Any, snapshot: Dict[str, Any], saved_at: Any) -> Dict[str, Any]:
    """
    An agent version's snapshot to restore, with "user_profile": true added when the
    version was saved before V071, as V071 did to the agent: until then every agent had
    the tools, whatever its tool_config said.
    """
    tool_config = _as_dict(snapshot.get("tool_config"))
    if tool_config is None or "user_profile" in tool_config or saved_at is None:
        return snapshot
    from sqlalchemy import inspect, text
    if not inspect(session.get_bind()).has_table("schema_migrations"):
        return snapshot  # a database made from the models, not by the migrations
    applied_at = session.execute(text("SELECT applied_at FROM schema_migrations WHERE version = :v"),
                                 {"v": PROFILE_OPT_IN_MIGRATION}).scalar()
    if applied_at is None:
        return snapshot
    if isinstance(applied_at, str):
        from datetime import datetime
        applied_at = datetime.fromisoformat(applied_at)
    # Both are UTC; one may carry its zone and the other not
    if saved_at.replace(tzinfo=None) >= applied_at.replace(tzinfo=None):
        return snapshot
    return {**snapshot, "tool_config": json.dumps({**tool_config, "user_profile": True})}
