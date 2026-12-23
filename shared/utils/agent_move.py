"""
Move to workspace (#495, step 2): a root agent and its sub-agent tree go to a project of
another workspace, under their own names. Copy to workspace (dashboard_server's
_clone_agent_tree) shares the tree walk and the notes on what the target lacks.

move_tree() answers what a move would do, and with apply=True does it in the caller's
transaction. It is refused, with what is in the way, when a sub-agent of the tree also
has a parent outside it, an agent outside the tree is a sub-agent of one in it, a
graph names an agent across the tree's edge (the rule of #493), approval requests of
the tree still wait, or a caller who is no platform administrator would take a
hardcoded agent or another platform-only feature along.

What a move does:

- the agents' model keys, and the secrets in their MCP servers and tools, are removed,
  and the same in each of their versions, which go to the target project too, so a
  rollback can't bring back the source's key;
- a client app of the source workspace no longer calls it (client_apps.py);
- widget keys and channel integrations stay in the source workspace, disabled; the
  target gets a copy of each integration without its token, secret and bot, switched
  off (integration_carry);
- triggers go along without their secrets, webhook address, fire key and last
  result, disabled;
- test cases go along, and their eval results with them;
- links to file-search stores are removed: a store belongs to the source's project;
- the knowledge sources the agents search are copied into the target project, with
  their documents and passages, and the agents' source_ids name the copies; a Drive or
  S3 copy has no key (knowledge_carry);
- what the agents remember of people (person_memories) goes along, to the target
  workspace and project;
- conversations stay in the source workspace: what move_conversations() keys by the
  agent's name is keyed by an archive name, which an AgentMove row gives to the
  source workspace (workspaces.agent_workspace), and the agent starts without them.
  Its artifacts follow them: the dashboard asks the agent server to rename them
  (shared/utils/artifacts/rename.py) before it commits;
- budgets and alert rules naming the agent stay in the source, and they and the widget
  keys and integrations left there name the archive too, so nothing the source keeps
  answers to the name the target now owns;
- usage, guardrail and audit logs keep the source's workspace_id.

move_project() moves every agent of a project this way, to a new project of the same
name in the target workspace, with the project's memory blocks and knowledge sources.
The project stays in the source with what can't leave it.
"""

import json
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import func, inspect, or_, text
from sqlalchemy.orm import Session

from .agent_cleanup import may_name_as_parent, move_conversations
from .agent_config_identity import config_snapshot
from .config_secrets import agent_without_secrets, without_secrets
from .integration_carry import copy as copy_integration, name_of as integration_name
from .models import (
    AgentConfig, AgentConfigVersion, AgentFileSearchStore, AgentMove, AgentTrigger, AlertRule,
    ApprovalRequest, ChannelIntegration, FileSearchStore, KnowledgeSource, LangGraphSession, Project,
    MemoryBlock, MemoryBlockVersion, RateLimitConfig, ClientApp, ClientAppAgent, TestCase, WidgetApiKey, WizardSession, Workspace,
    WorkspaceMember, parse_roles,
)
from .person_memory import count_of_agents, move_agents
from .platform_only import (
    CODE_EXECUTOR, FEATURE_CODE, FEATURE_SERVER_CREDENTIALS, HARDCODED, SERVER_CREDENTIALS,
    STDIO_MCP, features_added,
)
from .workspaces import PLATFORM_ROLES, graph_node_names, workspace_of_project

# Between an agent's name and its move's id in the name its conversations are kept
# under: no agent name holds it (platform_only.is_agent_name), so none can take them
ARCHIVE_SEPARATOR = "~"
# ADK keys a session's app_name in 128 characters (google/adk/sessions/schemas)
_ARCHIVE_NAME_CHARS = 100


def agent_tree(project_agents: List[Any], root_name: str) -> List[str]:
    """The root's name and its sub-agents' among the project's agents, root first, each
    once: a sub-agent reachable through two parents of the tree is collected once."""
    tree_order = [root_name]
    seen = {root_name}
    frontier = {root_name}
    while frontier:
        next_frontier = set()
        for agent in project_agents:
            if agent.name in seen:
                continue
            if any(p in frontier or p in seen for p in agent.get_parent_agents()):
                tree_order.append(agent.name)
                seen.add(agent.name)
                next_frontier.add(agent.name)
        frontier = next_frontier
    return tree_order


def target_notes(session: Session, configs: List[Dict[str, Any]], target_project_id: Optional[int],
                 target_workspace: int, platform_admin: bool) -> List[str]:
    """What the target workspace lacks for these agent configs to run there: a platform
    feature a platform administrator takes along that it hasn't enabled, and a key for
    the model or model group. A workspace admin can't take such a feature along at all
    (features_added refuses it)."""
    from .model_groups import group_of, usable_models
    from .provider_keys import model_credentials
    from .utils import ModelContext
    from .workspaces import workspace_has_feature

    notes: List[str] = []
    workspace_feature = {CODE_EXECUTOR: FEATURE_CODE, STDIO_MCP: FEATURE_CODE,
                         SERVER_CREDENTIALS: FEATURE_SERVER_CREDENTIALS}
    for config in configs:
        name = config["name"]
        if platform_admin:
            for feature in sorted(features_added(config)):
                needed = workspace_feature.get(feature)
                if needed and not workspace_has_feature(session, target_workspace, needed):
                    notes.append(f"{name} runs without {feature}: the target workspace "
                                 f"doesn't have it enabled")
        model = (config.get("model_name") or "").strip()
        if not model or config.get("model_base_url"):
            continue  # an endpoint of its own: its key is listed to enter
        context = ModelContext(agent_name=name, project_id=target_project_id, workspace_id=target_workspace)
        try:
            group = group_of(model)
            if group is not None:
                usable_models(group, context)
            else:
                model_credentials(context, model)
        except Exception as e:
            notes.append(f"{name} ({model}): {e}")
    return notes


def archive_name(agent_name: str, move_id: int) -> str:
    """The name a moved agent's conversations are kept under in the workspace it left."""
    return f"{agent_name[:_ARCHIVE_NAME_CHARS]}{ARCHIVE_SEPARATOR}{move_id}"


def _blocked(session: Session, agents: List[AgentConfig], names: List[str], source_workspace: int,
             configs: Dict[str, Dict[str, Any]], platform_admin: bool, scope: str = "tree") -> List[str]:
    """What is in the way of moving the agents, one line each; empty when nothing is.
    scope names what they are: a tree, or a project."""
    from .approval_service import PENDING

    blocked: List[str] = []
    tree = set(names)
    for agent in agents:
        outside = [p for p in agent.get_parent_agents() if p not in tree]
        if outside:
            blocked.append(f"{agent.name} is also a sub-agent of {', '.join(outside)}, "
                           f"outside the {scope}")
    children = session.query(AgentConfig).filter(
        AgentConfig.name.notin_(names), or_(*(may_name_as_parent(n) for n in names))).all() if names else []
    for child in children:
        parents = [p for p in child.get_parent_agents() if p in tree]
        if parents:
            blocked.append(f"{child.name}, outside the {scope}, is a sub-agent of {', '.join(parents)}")

    # Graphs across the tree's edge: one in it naming an agent outside, or one of the
    # source workspace outside it naming an agent in it (the rule of #493)
    named = {agent.name: [n for n in graph_node_names(agent.planner_config)
                          if isinstance(n, str) and n not in tree]
             for agent in agents if agent.planner_config}
    wanted = sorted({n for found in named.values() for n in found})
    existing = {n for (n,) in session.query(AgentConfig.name).filter(
        AgentConfig.name.in_(wanted))} if wanted else set()
    for name, found in named.items():
        outside = [n for n in found if n in existing]
        if outside:
            blocked.append(f"{name}'s graph names {', '.join(outside)}, outside the {scope}")
    for other in session.query(AgentConfig).join(Project, AgentConfig.project_id == Project.id).filter(
            Project.workspace_id == source_workspace, AgentConfig.name.notin_(names),
            AgentConfig.planner_config.isnot(None)):
        inside = [n for n in graph_node_names(other.planner_config) if n in tree]
        if inside:
            blocked.append(f"{other.name}'s graph, outside the {scope}, names {', '.join(inside)}")

    for agent_name, count in session.query(ApprovalRequest.agent_name, func.count(ApprovalRequest.id)).filter(
            ApprovalRequest.agent_name.in_(names), ApprovalRequest.status == PENDING).group_by(
            ApprovalRequest.agent_name):
        blocked.append(f"{count} approval request(s) of {agent_name} still wait for an answer")

    if not platform_admin:
        for agent in agents:
            features = features_added(configs[agent.name])
            if HARDCODED in features:
                blocked.append(f"{agent.name} is a hardcoded agent: only a platform administrator "
                               f"moves one")
                features.discard(HARDCODED)
            if features:
                blocked.append(f"Only a platform administrator can move {agent.name}: it has "
                               f"{', '.join(sorted(features))}")
    return blocked


def _role_notes(session: Session, agents: List[AgentConfig], target_workspace: int) -> List[str]:
    """The agent roles and the Slack channel the agents keep that the target lacks."""
    from .approval_config import parse
    from .slack_approvals import channel_destination, integration_for

    # A member with no agent roles set holds "user" (parse_roles), as caller_access reads them
    held = {role for (raw,) in session.query(WorkspaceMember.agent_roles).filter(
        WorkspaceMember.workspace_id == target_workspace) for role in parse_roles(raw)}
    has_slack = integration_for(session, target_workspace, None) is not None
    notes: List[str] = []
    for agent in agents:
        try:
            roles = json.loads(agent.allowed_for_roles) if agent.allowed_for_roles else []
        except (TypeError, ValueError):
            roles = []
        missing = sorted({r for r in roles if isinstance(r, str) and r not in PLATFORM_ROLES} - held)
        if missing:
            notes.append(f"{agent.name} is allowed for the agent role {', '.join(missing)}, "
                         f"which no member of the target workspace holds")
        approvals = parse(agent.tool_config)
        if approvals.approver_role and approvals.approver_role not in held:
            notes.append(f"{agent.name}'s approval requests are decided by the agent role "
                         f"{approvals.approver_role} too, which no member of the target workspace holds")
        channel = channel_destination(approvals.notify)
        if channel and not has_slack:
            notes.append(f"{agent.name} posts its approval requests to the Slack channel {channel}: "
                         f"the target workspace has no Slack app")
    return notes


def _conversations(session: Session, names: List[str]) -> int:
    """How many sessions the agents have, on both runtimes."""
    if not names:
        return 0
    count = session.query(func.count(LangGraphSession.id)).filter(
        LangGraphSession.app_name.in_(names)).scalar() or 0
    if "sessions" in set(inspect(session.connection()).get_table_names()):
        listed = ", ".join(f":n{i}" for i in range(len(names)))
        count += session.execute(text(f"SELECT COUNT(*) FROM sessions WHERE app_name IN ({listed})"),
                                 {f"n{i}": name for i, name in enumerate(names)}).scalar() or 0
    return count


def move_tree(session: Session, root_name: str, target_project_id: int, *, platform_admin: bool,
              moved_by: Optional[str] = None, apply: bool = False) -> Dict[str, Any]:
    """What moving the root agent's tree to the target project does, and with apply, does
    it in the caller's transaction, unless something is in the way ("blocked"). The
    caller has checked that both workspaces are the caller's to change, and commits.
    {"error", "status_code"} for a root that can't be moved at all."""
    root = session.query(AgentConfig).filter(AgentConfig.name == root_name).first()
    if root is None:
        return {"error": f"'{root_name}' has no config to move", "status_code": 400}
    if root.get_parent_agents():
        return {"error": f"'{root_name}' is not a root agent: a move starts from the top of a tree",
                "status_code": 400}
    source_project, source_workspace = root.project_id, workspace_of_project(session, root.project_id)
    target_workspace = workspace_of_project(session, target_project_id)
    if target_workspace is None or target_workspace == source_workspace:
        return {"error": "The target project must be one of another workspace", "status_code": 400}

    project_agents = session.query(AgentConfig).filter(AgentConfig.project_id == source_project).all()
    names = agent_tree(project_agents, root.name)
    by_name = {agent.name: agent for agent in project_agents}
    return _move_agents(session, [by_name[name] for name in names], source_project, source_workspace,
                        target_project_id, target_workspace, platform_admin=platform_admin,
                        moved_by=moved_by, apply=apply)


def _move_agents(session: Session, agents: List[AgentConfig], source_project: int, source_workspace: int,
                 target_project_id: Optional[int], target_workspace: int, *, platform_admin: bool,
                 moved_by: Optional[str], apply: bool, scope: str = "tree",
                 new_project: Optional[Callable[[], int]] = None) -> Dict[str, Any]:
    """move_tree() for any set of one project's agents: a tree, or a whole project
    (move_project). A project move's target project doesn't exist yet: new_project
    makes it, once nothing is in the way and all is counted, and returns its id."""
    names = [agent.name for agent in agents]

    # Each agent as it will be: without its keys, in the target project
    configs: Dict[str, Dict[str, Any]] = {}
    to_enter: Dict[str, List[str]] = {}
    for agent in agents:
        config = config_snapshot(agent)
        removed = agent_without_secrets(config)
        config["project_id"] = target_project_id
        configs[agent.name] = config
        if removed:
            to_enter[agent.name] = removed

    blocked = _blocked(session, agents, names, source_workspace, configs, platform_admin, scope)
    # A tree's knowledge sources are copied into the target project; a project's move with it
    from .knowledge_carry import KEYED, check_copy, copy_used_sources, remap, used_sources
    from .knowledge_store import KnowledgeLimitError
    knowledge = used_sources(session, source_project, [c.get("tool_config") for c in configs.values()]) \
        if scope == "tree" else []
    if knowledge:
        try:
            check_copy(session, knowledge, target_project_id)
        except KnowledgeLimitError as e:
            blocked.append(f"The knowledge sources don't fit in the target project: {e}")
    # The skills they name go along: the target workspace gets those it lacks
    from .skills import carried_notes, carry_between
    tool_configs = [config.get("tool_config") for config in configs.values()]
    skills = carry_between(session, source_workspace, target_workspace, tool_configs, moved_by, apply=False)
    notes = (target_notes(session, list(configs.values()), target_project_id, target_workspace,
                          platform_admin)
             + _role_notes(session, agents, target_workspace) + carried_notes(skills))

    widget_keys = session.query(WidgetApiKey).filter(WidgetApiKey.agent_name.in_(names)).all()
    app_links = session.query(ClientAppAgent, ClientApp.name).join(
        ClientApp, ClientApp.id == ClientAppAgent.app_id).filter(ClientAppAgent.agent_name.in_(names)).all()
    integrations = session.query(ChannelIntegration).filter(ChannelIntegration.agent_name.in_(names)).all()
    triggers = session.query(AgentTrigger).filter(AgentTrigger.agent_name.in_(names)).all()
    test_cases = session.query(TestCase).filter(
        TestCase.agent_name.in_(names), TestCase.workspace_id == source_workspace).all()
    store_links = session.query(AgentFileSearchStore, FileSearchStore.display_name).join(
        FileSearchStore, FileSearchStore.id == AgentFileSearchStore.store_id).filter(
        AgentFileSearchStore.agent_name.in_(names)).all()
    rate_limits = session.query(RateLimitConfig).filter(
        RateLimitConfig.scope == "agent", RateLimitConfig.scope_id.in_(names),
        RateLimitConfig.workspace_id == source_workspace).all()
    alert_rules = session.query(AlertRule).filter(
        AlertRule.scope == "agent", AlertRule.scope_id.in_(names),
        AlertRule.workspace_id == source_workspace).all()

    triggers_to_enter: Dict[str, List[str]] = {}
    trigger_outputs = {}
    for trigger in triggers:
        output, removed = without_secrets("output_config", trigger.get_output_config())
        trigger_outputs[trigger.id] = output
        if trigger.signing_secret:
            removed.append("signing_secret")
        if trigger.webhook_path:
            removed.append("webhook address and fire key (made again when the trigger is saved)")
        if removed:
            triggers_to_enter[trigger.name] = removed

    result: Dict[str, Any] = {
        "agents": names,
        "source_workspace_id": source_workspace,
        "target_workspace_id": target_workspace,
        "target_project_id": target_project_id,
        "blocked": blocked,
        "to_enter": to_enter,
        "widget_keys_disabled": [key.label or f"key {key.id}" for key in widget_keys],
        "client_apps_left": [{"agent": link.agent_name, "app": app} for link, app in app_links],
        "integrations_disabled": [i.label or i.team_name or f"{i.platform} {i.id}" for i in integrations],
        "integrations_to_enter": [integration_name(i) for i in integrations],
        "triggers_moved": len(triggers),
        "triggers_to_enter": triggers_to_enter,
        "test_cases_moved": len(test_cases),
        "file_search_left_out": [{"agent": link.agent_name, "store": store} for link, store in store_links],
        "knowledge_sources_copied": [source.name for source in knowledge],
        "knowledge_to_enter": [source.name for source in knowledge if source.kind in KEYED],
        "conversations_kept": _conversations(session, names),
        "person_memories_moved": count_of_agents(session, source_workspace, names),
        "rate_limits_left": sorted({limit.scope_id for limit in rate_limits}),
        "alert_rules_left": sorted({rule.name for rule in alert_rules}),
        "notes": notes,
    }
    if skills:
        result["skills"] = {key: value for key, value in skills.items() if key != "added_ids"}
    if not apply or blocked:
        return result
    if new_project is not None:
        target_project_id = result["target_project_id"] = new_project()

    id_map: Dict[int, int] = {}
    if knowledge:
        id_map = copy_used_sources(session, knowledge, target_project_id, target_workspace, moved_by)["id_map"]
        for config in configs.values():
            config["tool_config"] = remap(config["tool_config"], id_map)

    versions = 0
    for agent in agents:
        config = configs[agent.name]
        agent.model_api_key = config["model_api_key"]
        agent.model_base_url = config["model_base_url"]
        agent.mcp_servers_config = config["mcp_servers_config"]
        agent.tool_config = config["tool_config"]
        agent.project_id = target_project_id
        for version in session.query(AgentConfigVersion).filter(
                AgentConfigVersion.agent_config_id == agent.id):
            snapshot = version.get_snapshot()
            agent_without_secrets(snapshot)
            snapshot["project_id"] = target_project_id
            if id_map:
                snapshot["tool_config"] = remap(snapshot.get("tool_config"), id_map)
            version.set_snapshot(snapshot)
            versions += 1
    for trigger in triggers:
        trigger.project_id = target_project_id
        trigger.webhook_path = None
        trigger.fire_key_hash = None
        trigger.signing_secret = None
        trigger.is_enabled = False
        trigger.set_output_config(trigger_outputs[trigger.id])
        # Its last run answered in the source workspace
        trigger.last_result = None
        trigger.last_fired_at = None
    for case in test_cases:
        case.workspace_id = target_workspace
    if skills:
        result["skills"] = carry_between(session, source_workspace, target_workspace, tool_configs, moved_by)
    for link, _ in store_links + app_links:
        session.delete(link)

    archive_names: Dict[str, str] = {}
    for name in names:
        move = AgentMove(agent_name=name, from_workspace_id=source_workspace,
                         from_project_id=source_project, to_workspace_id=target_workspace,
                         to_project_id=target_project_id, moved_by=moved_by)
        session.add(move)
        session.flush()
        move.archive_name = archive_name(name, move.id)
        archive_names[name] = move.archive_name
    session.flush()

    # What stays in the source goes under the archive name too: under the agent's
    # name, a delete or rename in the target would reach it, and a budget or alert
    # rule would count the agent's use in the target
    for integration in integrations:
        copy_integration(session, integration, integration.agent_name, target_project_id)
    for row in widget_keys + integrations:
        row.is_active = False
        row.agent_name = archive_names[row.agent_name]
    for row in rate_limits + alert_rules:
        row.scope_id = archive_names[row.scope_id]
    archives = {name: archive for name, archive in archive_names.items()
                if move_conversations(session, name, archive)}
    move_agents(session, names, source_workspace, target_workspace, target_project_id)
    result.update(versions_cleaned=versions, conversations_archived_as=archives,
                  archive_names=archive_names)
    return result


def move_project(session: Session, project_id: int, target_workspace: int, *, platform_admin: bool,
                 moved_by: Optional[str] = None, apply: bool = False) -> Dict[str, Any]:
    """What moving a project to another workspace does, and with apply, does it in the
    caller's transaction, unless something is in the way ("blocked"). The caller has
    checked that both workspaces are the caller's to change, and commits.

    A project of the same name, description and template is made in the target
    workspace. Every agent of the project goes to it by the rules of a moved tree
    (_move_agents), and so do the memory blocks with their history. The project itself,
    no longer linked to its template, stays in the source workspace with what can't
    leave it: its file-search stores (a remote store answers to the source's key),
    widget keys and integrations (the target gets each integration without its keys,
    switched off), its budgets and alert rules, which count the agents
    of the project and now count none, and the history of the memory blocks deleted
    there. Its knowledge sources go, with their documents and passages, and a Drive or
    S3 source without its key, which is the source workspace's (knowledge_carry); a
    source that is syncing is in the way. Logs keep pointing at it. {"error", "status_code"} for a project that can't be moved at all."""
    project = session.get(Project, project_id)
    if project is None:
        return {"error": "Project not found", "status_code": 404}
    source_workspace = project.workspace_id
    if session.get(Workspace, target_workspace) is None or target_workspace == source_workspace:
        return {"error": "The target must be another workspace", "status_code": 400}

    project_agents = session.query(AgentConfig).filter(
        AgentConfig.project_id == project_id).order_by(AgentConfig.name).all()
    names: List[str] = []
    for root in (a for a in project_agents if not a.get_parent_agents()):
        names.extend(n for n in agent_tree(project_agents, root.name) if n not in names)
    # One no root reaches has a parent elsewhere: _blocked lists it
    names.extend(a.name for a in project_agents if a.name not in names)
    by_name = {agent.name: agent for agent in project_agents}

    extra_blocked: List[str] = []
    if session.query(Project.id).filter(Project.workspace_id == target_workspace,
                                        Project.name == project.name).first():
        extra_blocked.append(f"The target workspace has a project named {project.name}: "
                             f"rename one of them first")
    if session.query(WizardSession.id).filter(WizardSession.trial_project_id == project_id).first():
        extra_blocked.append(f"{project.name} is a trial project of the Agent Builder Wizard")
    from .knowledge_carry import KEYED, move_project_sources, syncing
    knowledge = session.query(KnowledgeSource).filter(
        KnowledgeSource.project_id == project_id).order_by(KnowledgeSource.name).all()
    extra_blocked.extend(f"The knowledge source {name} is syncing: move the project when its sync ends"
                         for name in syncing(knowledge))

    def make_target() -> int:
        target = Project(name=project.name, description=project.description,
                         template_id=project.template_id, template_version=project.template_version,
                         template_prefix=project.template_prefix, workspace_id=target_workspace)
        session.add(target)
        session.flush()
        return target.id

    apply = apply and not extra_blocked
    result = _move_agents(session, [by_name[n] for n in names], project_id, source_workspace,
                          None, target_workspace, platform_admin=platform_admin, moved_by=moved_by,
                          apply=apply, scope="project", new_project=make_target)
    result["blocked"] = extra_blocked + result["blocked"]

    blocks = session.query(MemoryBlock).filter(MemoryBlock.project_id == project_id).all()
    stores = session.query(FileSearchStore.display_name).filter(
        FileSearchStore.project_id == project_id).order_by(FileSearchStore.display_name).all()
    project_budgets = session.query(func.count(RateLimitConfig.id)).filter(
        RateLimitConfig.scope == "project", RateLimitConfig.scope_id == str(project_id)).scalar() or 0
    project_rules = session.query(AlertRule.name).filter(
        AlertRule.scope == "project", AlertRule.scope_id == str(project_id)).order_by(AlertRule.name).all()
    deleted_blocks = session.query(func.count(func.distinct(MemoryBlockVersion.block_id))).filter(
        MemoryBlockVersion.project_id == project_id,
        MemoryBlockVersion.block_id.notin_([block.id for block in blocks])).scalar() or 0
    result.update(
        project={"id": project_id, "name": project.name},
        memory_blocks_moved=len(blocks),
        deleted_memory_blocks_left=deleted_blocks,
        template_unlinked=project.template_id,
        file_search_stores_left=[name for (name,) in stores],
        knowledge_sources_moved=[source.name for source in knowledge],
        knowledge_to_enter=[source.name for source in knowledge if source.kind in KEYED],
        project_budget_left=bool(project_budgets),
        project_alert_rules_left=[name for (name,) in project_rules],
    )
    if not apply or result["blocked"]:
        return result
    for block in blocks:
        block.project_id = result["target_project_id"]
    # The history of the blocks that go; a block deleted here stays here with its
    # history, where it can still be restored
    if blocks:
        session.query(MemoryBlockVersion).filter(
            MemoryBlockVersion.project_id == project_id,
            MemoryBlockVersion.block_id.in_([block.id for block in blocks])).update(
            {MemoryBlockVersion.project_id: result["target_project_id"]}, synchronize_session=False)
    move_project_sources(session, knowledge, project_id, result["target_project_id"], target_workspace)
    # The template's agents are in the target now: a sync of the emptied project would
    # try to make them again
    project.template_id = project.template_version = project.template_prefix = None
    return result
