"""
Model groups: a name for an ordered list of models, which an administrator keeps on
Platform → Model groups (server/model_group_routes.py).

An agent names one in model_name as "group/<name>". LiteLLM has no provider called
"group", so such a name never means a model.

usable_models() says which models a call of an agent may go to, in order. It is asked on
every call (shared/utils/group_model.py on ADK, langgraph/group_model.py there), so a
changed group or key applies to running agents. save_refusal() is asked before an agent
is stored. Inside proposed_list(), usable_models() takes a list that isn't saved yet: the
group page runs its agents' evals on a change that way before it is saved.

The rest of this module is what makes a list good for its group:

- each model is written as agents name models, and once;
- it does what the group needs (call tools, read images). What LiteLLM's price list says
  is taken; where it says nothing, the administrator's word is, kept as "confirmed";
- with Own servers only, its endpoint is the installation's own, which the provider's name
  doesn't tell (own_server_refusal).

An agent on a group with Own servers only keeps its tree there: the agents linked to it by
parent_agents see one conversation, so each of them that has a model is on such a group
(tree_refusal: on save, and again when the agent is built). What MATE sends a conversation
to beside the agent's own model (a title, a summary, a judge, a guardrail, embeddings) is
asked of aside_refusal() first.
"""

import json
import logging
import os
import re
import socket
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from .models import AgentConfig, ModelGroup, Project, Workspace, WorkspaceModelGroup
from .outbound import is_internal_address
from .utils import ModelContext, _detect_provider, _is_gemini_model

logger = logging.getLogger(__name__)

PREFIX = "group/"
# Lowercase letters, digits and inner hyphens, at most 40 characters (model_groups.name)
NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$")
MAX_MODELS = 10
MODEL_NAME_MAX = 255  # agents_config.model_name

# What a group may need of its models -> LiteLLM's name for it
NEEDS = {"tools": "supports_function_calling", "images": "supports_vision"}
NEEDS_LABELS = {"tools": "call tools", "images": "read images"}

# Providers whose endpoint the installation names -> the variables that name it, and the
# address without one (create_model(), LiteLLM)
_OWN_ENDPOINTS: Dict[str, tuple] = {
    "ollama": (("OLLAMA_API_BASE",), "http://localhost:11434"),
    "ollama_chat": (("OLLAMA_API_BASE",), "http://localhost:11434"),
    "lm_studio": (("LM_STUDIO_BASE_URL",), "http://localhost:1234/v1"),
    "llamacpp": (("LLAMACPP_BASE_URL",), "http://localhost:8080/v1"),
    "llama_cpp": (("LLAMACPP_BASE_URL",), "http://localhost:8080/v1"),
    "localai": (("LOCALAI_BASE_URL",), "http://localhost:8080/v1"),
    "llamafile": (("LLAMAFILE_BASE_URL",), "http://localhost:8080/v1"),
    "hosted_vllm": (("HOSTED_VLLM_API_BASE",), None),
    "openai": (("OPENAI_BASE_URL", "OPENAI_API_BASE"), None),
}
# Called as openai/<model> on their own endpoint (create_model()), so not LiteLLM's to place
_LOCAL_SERVERS = ("lm_studio", "llamacpp", "llama_cpp", "localai", "llamafile")

# A group's list as it would be saved, tried before it is (the group page's evals):
# {name: (models, own servers only)}. Set only in that run's context, so every other
# call keeps the stored list.
_PROPOSED: ContextVar[Dict[str, Tuple[List[str], bool]]] = ContextVar("model_group_proposed", default={})


@contextmanager
def proposed_list(name: str, models: List[str], own_servers_only: bool) -> Iterator[None]:
    """Inside the block, usable_models() takes this list for the group, not the stored one."""
    token = _PROPOSED.set({**_PROPOSED.get(), name: (list(models), bool(own_servers_only))})
    try:
        yield
    finally:
        _PROPOSED.reset(token)


class ModelGroupError(ValueError):
    """What is wrong with a group or its models, for the administrator."""


def group_of(model_name: Optional[str]) -> Optional[str]:
    """The group an agent's model_name names, or None when it names a model."""
    name = (model_name or "").strip()
    return name[len(PREFIX):] if name.startswith(PREFIX) else None


def workspace_list(session: Session, group: ModelGroup,
                   workspace_id: Optional[int]) -> Optional[List[Dict[str, Any]]]:
    """The workspace's own list for the group ([{"model", "confirmed"}]), or None when it
    goes by the group's (Models and keys)."""
    if workspace_id is None:
        return None
    row = session.get(WorkspaceModelGroup, (workspace_id, group.id))
    return json.loads(row.models or "[]") if row else None


def workspaces_with_own_list(session: Session, group: ModelGroup) -> List[int]:
    """The workspaces that keep their own list for the group."""
    return [w for (w,) in session.query(WorkspaceModelGroup.workspace_id).filter(
        WorkspaceModelGroup.group_id == group.id)]


def models_of(group: ModelGroup) -> List[Dict[str, Any]]:
    """The group's models in order: [{"model", "confirmed"}]."""
    return json.loads(group.models or "[]")


def agents_of(session: Session, group: ModelGroup) -> List[AgentConfig]:
    """The agents of every workspace that name the group."""
    return (session.query(AgentConfig).filter(AgentConfig.model_name == PREFIX + group.name)
            .order_by(AgentConfig.name).all())


def workspace_names(session: Session, agents: List[AgentConfig]) -> Dict[int, str]:
    """{project id: its workspace's name} for the agents' projects."""
    projects = {a.project_id for a in agents}
    return dict(session.query(Project.id, Workspace.name)
                .join(Workspace, Workspace.id == Project.workspace_id)
                .filter(Project.id.in_(projects))) if projects else {}


def model_cost_entry(model_name: str) -> Optional[Dict[str, Any]]:
    """The model's entry in LiteLLM's price list, or None. Read from the list itself:
    get_model_info() asks an Ollama server."""
    import litellm
    if _is_gemini_model(model_name):
        keys, provider = [f"gemini/{model_name.removeprefix('models/')}"], "gemini"
    else:
        provider, _, rest = model_name.partition("/")
        keys = [model_name, rest]
    for key in keys:
        entry = litellm.model_cost.get(key)
        # "gpt-4o" under groq/ would be another provider's model
        if entry and (key == model_name or entry.get("litellm_provider") == provider):
            return entry
    return None


def known_abilities(model_name: str) -> Dict[str, Optional[bool]]:
    """{"tools", "images"}: what LiteLLM's price list says the model does, None where it
    says nothing."""
    entry = model_cost_entry(model_name)
    if entry:
        return {need: entry.get(field) for need, field in NEEDS.items()}
    return dict.fromkeys(NEEDS)


def _is_ollama_cloud(model_name: str) -> bool:
    tag = model_name.lower().rpartition(":")[2]
    return _detect_provider(model_name).startswith("ollama") and (tag == "cloud" or tag.endswith("-cloud"))


def own_server_refusal(model_name: str) -> Optional[str]:
    """Why the model doesn't run on the installation's own servers, or None when it does:
    its provider's endpoint is the installation's to name, and every address that endpoint
    resolves to is in the server's own network."""
    provider = "google" if _is_gemini_model(model_name) else _detect_provider(model_name)
    if provider not in _OWN_ENDPOINTS:
        return f"{model_name} is called at {provider}'s own endpoint"
    if _is_ollama_cloud(model_name):
        return f"{model_name} runs on Ollama's servers, not on this one"
    variables, default = _OWN_ENDPOINTS[provider]
    urls = [os.environ[v] for v in variables if os.getenv(v)] or ([default] if default else [])
    if not urls:
        return f"{model_name}: {' or '.join(variables)} is not set to a server of your own"
    for url in urls:
        refusal = _address_refusal(url)
        if refusal:
            return f"{model_name}: {refusal}"
    return None


def _address_refusal(url: Optional[str]) -> Optional[str]:
    """Why the URL is not in the server's own network, or None when all of its addresses are."""
    host = urlparse(url or "").hostname
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)} if host else set()
    except (socket.gaierror, UnicodeError):
        addresses = set()
    if not addresses:
        return f"{host or 'its endpoint'} does not resolve"
    if not all(is_internal_address(a) for a in addresses):
        return f"{host} is not in this server's own network"
    return None


def check_model_name(value: Any) -> str:
    """The name, as agents name models; ModelGroupError when it can't be one."""
    name = value.strip() if isinstance(value, str) else ""
    if not name or len(name) > MODEL_NAME_MAX or re.search(r"\s", name):
        raise ModelGroupError("Give each model a name, such as openai/gpt-4o")
    if group_of(name) is not None:
        raise ModelGroupError(f"{name} is a group; a group holds models")
    provider, _, rest = name.partition("/")
    if not _is_gemini_model(name):
        if not rest:
            raise ModelGroupError(f"{name} has no model after its provider")
        if provider in _LOCAL_SERVERS:
            return name
    elif rest:
        return name  # models/<a Gemini model>
    import litellm
    try:
        placed = litellm.get_llm_provider(name)[1]
    except Exception:
        if not rest:
            return name  # an unknown bare name is called as a Gemini model
        raise ModelGroupError(f"LiteLLM has no provider called {provider}")
    if not rest and placed not in ("gemini", "vertex_ai"):
        raise ModelGroupError(f"A name without a provider is called as a Gemini model: write {placed}/{name}")
    return name


def check_models(value: Any, needs: List[str], own_servers_only: bool) -> List[Dict[str, Any]]:
    """The list as stored, when every model in it is good for the group."""
    if not isinstance(value, list) or any(not isinstance(m, dict) for m in value):
        raise ModelGroupError("models must be a list of {model, confirmed}")
    if len(value) > MAX_MODELS:
        raise ModelGroupError(f"A group has at most {MAX_MODELS} models")
    from .langgraph.model_factory import litellm_model_name
    models: List[Dict[str, Any]] = []
    for item in value:
        name = check_model_name(item.get("model"))
        # A run tells its models apart by the name LiteLLM is called with
        if any(litellm_model_name(m["model"]) == litellm_model_name(name) for m in models):
            raise ModelGroupError(f"{name} is in the list twice")
        said = item.get("confirmed") or []
        if not isinstance(said, list) or any(s not in NEEDS for s in said):
            raise ModelGroupError(f"confirmed must be a list of {', '.join(NEEDS)}")
        known = known_abilities(name)
        for need in needs:
            if known[need] is False:
                raise ModelGroupError(f"{name} does not {NEEDS_LABELS[need]}, and this group needs it to")
            if known[need] is None and need not in said:
                raise ModelGroupError(f"LiteLLM doesn't say that {name} can {NEEDS_LABELS[need]}: "
                                      "confirm it if you know that it can")
        if own_servers_only:
            refusal = own_server_refusal(name)
            if refusal:
                raise ModelGroupError(refusal)
        models.append({"model": name, "confirmed": [n for n in NEEDS if n in said and known[n] is None]})
    return models


def _environment_has_key(model_name: str) -> bool:
    """Whether the installation's environment has what the model's provider asks for. A
    local server asks for nothing, and what LiteLLM doesn't know is tried."""
    if _is_gemini_model(model_name):
        return bool(os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
                    or os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in ("1", "true"))
    provider = _detect_provider(model_name)
    if provider in _OWN_ENDPOINTS and provider != "openai":
        return True
    import litellm
    try:
        return not litellm.validate_environment(model=model_name).get("missing_keys")
    except Exception:
        return True


def usable_models(name: str, context: ModelContext) -> List[str]:
    """The group's models that a call in this context may go to, in order: those its
    workspace has a key for, its own or the installation's where it may use that. With
    Own servers only, the endpoint is checked again as the call would be sent.

    ModelGroupError when there is no such group or it has no models, NoProviderKey when
    the workspace can call none of them."""
    from .database_client import get_database_client
    from .provider_keys import NoProviderKey, model_credentials, workspace_of_context
    workspace_id = workspace_of_context(context)
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        raise ModelGroupError(f"No database to look up the model group {PREFIX}{name}")
    try:
        group = session.query(ModelGroup).filter(ModelGroup.name == name).first()
        if group is None:
            raise ModelGroupError(f"There is no model group {PREFIX}{name}")
        own_servers_only = bool(group.own_servers_only)
        # The workspace's own list wins over the group's, and over a change of it tried
        # before it is saved, which doesn't reach this workspace
        own_list = workspace_list(session, group, workspace_id)
        models = [m["model"] for m in (own_list if own_list is not None else models_of(group))]
    finally:
        session.close()
    proposed = _PROPOSED.get().get(name)
    if proposed is not None and own_list is None:
        models, own_servers_only = proposed
    if not models:
        raise ModelGroupError(f"The model group {PREFIX}{name} has no models")
    usable = list(_usable(name, models, own_servers_only, lambda provider: model_credentials(context, None, provider)))
    if not usable:
        raise NoProviderKey(_none_usable(name, own_servers_only))
    return usable


def _none_usable(name: str, own_servers_only: bool) -> str:
    if own_servers_only:
        return f"No model of {PREFIX}{name} runs on its own servers for this workspace"
    return f"This workspace has no key for any model of {PREFIX}{name}"


def _usable(name: str, models: List[str], own_servers_only: bool,
            credentials_for: Callable[[str], Any]) -> Iterator[str]:
    """Those of the models that a call may go to. credentials_for(provider) is asked once
    for each provider: Credentials, None for the environment, or NoProviderKey raised."""
    from .provider_keys import Credentials, NoProviderKey, provider_of
    by_provider: Dict[str, Any] = {}
    for model in models:
        provider = provider_of(model)
        if provider not in by_provider:
            try:
                by_provider[provider] = credentials_for(provider)
            except NoProviderKey as e:
                by_provider[provider] = e
        credentials = by_provider[provider]
        if isinstance(credentials, NoProviderKey):
            continue
        keyed = isinstance(credentials, Credentials)
        if own_servers_only:
            refusal = _endpoint_refusal(model, credentials)
            if refusal:
                logger.warning("Model group %s%s: %s left out (%s)", PREFIX, name, model, refusal)
                continue
        if not keyed and not _environment_has_key(model):
            continue
        yield model


def _endpoint_refusal(model: str, credentials: Any) -> Optional[str]:
    """Why a call of the model, sent with these credentials (the workspace's, or None for
    the environment), doesn't stay on the installation's own servers; None when it does."""
    from .provider_keys import Credentials
    if not isinstance(credentials, Credentials):
        return own_server_refusal(model)
    if _is_ollama_cloud(model):
        return f"{model} runs on Ollama's servers"
    return _address_refusal(credentials.base_url)


def groups_for(session: Session, workspace_id: int) -> List[Dict[str, Any]]:
    """The groups as an agent of the workspace may choose them: the model that would
    answer now, or the reason why none would. A group without models can't be stored
    (save_refusal); one the workspace has no key for can."""
    from .provider_keys import workspace_credentials
    found = []
    for group in session.query(ModelGroup).order_by(ModelGroup.id):
        own_list = workspace_list(session, group, workspace_id)
        models = [m["model"] for m in (own_list if own_list is not None else models_of(group))]
        own = bool(group.own_servers_only)
        answers = next(_usable(group.name, models, own,
                               lambda provider: workspace_credentials(session, workspace_id, provider)), None)
        reason = None
        if answers is None:
            reason = _none_usable(group.name, own) if models else f"The model group {PREFIX}{group.name} has no models"
        found.append({"name": group.name, "model_name": PREFIX + group.name, "label": group.label,
                      "description": group.description or "", "own_servers_only": own,
                      "needs_tools": bool(group.needs_tools), "needs_images": bool(group.needs_images),
                      # The group's list with what its administrator confirmed, for a copy to start from
                      "platform_models": models_of(group),
                      "own_models": own_list,
                      "has_models": bool(models), "answers": answers, "reason": reason})
    return found


def answering_model(model_name: Optional[str], context: ModelContext) -> str:
    """The model a call would go to now: the first usable one of a group, "" when there is
    none, and a model as it is. For what depends on the model before it is called."""
    group = group_of(model_name)
    if group is None:
        return model_name or ""
    try:
        return usable_models(group, context)[0]
    except Exception as e:
        logger.info("No model answers for %s: %s", model_name, e)
        return ""


def save_refusal(session: Session, config: Dict[str, Any], stored: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Why an agent's config can't be stored for the group it names, or None. A field the
    config leaves out is the stored one's."""
    def value(field: str) -> str:
        found = config[field] if field in config else (stored or {}).get(field)
        return found.strip() if isinstance(found, str) else ""

    if group_of(value("fallback_model")) is not None:
        return "A fallback model is a model; a group brings its own fallbacks"
    name = group_of(value("model_name"))
    if name is not None:
        if value("model_base_url") or value("model_api_key"):
            return "A model group takes no Model Base URL or Model API Key; those belong to one model"
        group = session.query(ModelGroup).filter(ModelGroup.name == name).first()
        if group is None:
            return f"There is no model group {PREFIX}{name}; choose another group or a model"
        if not models_of(group):
            return f"The model group {PREFIX}{name} has no models; choose another group or a model"
    return _saved_tree_refusal(session, config, stored)


def _saved_tree_refusal(session: Session, config: Dict[str, Any], stored: Optional[Dict[str, Any]]) -> Optional[str]:
    """tree_refusal() for the workspace's agents with this config stored."""
    merged = {**(stored or {}), **config}
    name = (merged.get("name") or "").strip()
    from .workspaces import workspace_of_project
    workspace_id = workspace_of_project(session, merged.get("project_id"))
    if not name or workspace_id is None:
        return None
    agents = _workspace_agents(session, workspace_id)
    agents.pop((stored or {}).get("name"), None)
    agents[name] = _agent_entry(merged.get("model_name"), merged.get("parent_agents"), merged.get("type"))
    return _tree_refusal(agents, name, _own_groups(session))


def _parents(value: Any) -> List[str]:
    """parent_agents as stored (JSON text) or as given (a list)."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except json.JSONDecodeError:
            return []
    return [p for p in value if isinstance(p, str)] if isinstance(value, list) else []


def _agent_entry(model_name: Any, parent_agents: Any, agent_type: Any) -> Dict[str, Any]:
    return {"model_name": (model_name or "").strip() if isinstance(model_name, str) else "",
            "parents": _parents(parent_agents),
            # graph and loop agents have no model of their own: their sub-agents answer
            "has_model": (agent_type or "llm").lower() == "llm"}


def _workspace_agents(session: Session, workspace_id: int) -> Dict[str, Dict[str, Any]]:
    """{name: _agent_entry} for every agent of the workspace, disabled ones too: an agent
    turned on again doesn't pass a save."""
    rows = session.query(AgentConfig.name, AgentConfig.model_name, AgentConfig.parent_agents,
                         AgentConfig.type).join(Project, Project.id == AgentConfig.project_id).filter(
        Project.workspace_id == workspace_id)
    return {name: _agent_entry(model, parents, kind) for name, model, parents, kind in rows}


def _own_groups(session: Session) -> Set[str]:
    return {name for (name,) in session.query(ModelGroup.name).filter(ModelGroup.own_servers_only.is_(True))}


def _tree(agents: Dict[str, Dict[str, Any]], name: str) -> Set[str]:
    """The agent and every agent linked to it by parent_agents, either way."""
    found, todo = {name}, [name]
    while todo:
        current = todo.pop()
        linked = [p for p in agents[current]["parents"] if p in agents]
        linked += [a for a, entry in agents.items() if current in entry["parents"]]
        for other in linked:
            if other not in found:
                found.add(other)
                todo.append(other)
    return found


def _tree_refusal(agents: Dict[str, Dict[str, Any]], name: str, own: Set[str]) -> Optional[str]:
    members = sorted(_tree(agents, name))
    local = [m for m in members if group_of(agents[m]["model_name"]) in own]
    if not local:
        return None
    for member in members:
        entry = agents[member]
        if entry["has_model"] and group_of(entry["model_name"]) not in own:
            return (f"{member} is in one agent tree with {local[0]}, which is on {agents[local[0]]['model_name']} "
                    f"and keeps its conversations on your own servers; {member} is on "
                    f"{entry['model_name'] or 'the default model'}. Put it in a group with Own servers only too")
    return None


def tree_refusal(session: Session, agent_name: str, own: Optional[Set[str]] = None) -> Optional[str]:
    """Why the agent's tree leaves the installation's own servers, or None: an agent of it
    is on a group with Own servers only (own: those groups' names, else as stored), and
    another, which has a model, is not."""
    from .workspaces import agent_workspace
    workspace_id = agent_workspace(session, agent_name)
    if workspace_id is None:
        return None
    agents = _workspace_agents(session, workspace_id)
    return _tree_refusal(agents, agent_name, _own_groups(session) if own is None else own)


def build_refusal(config: Dict[str, Any]) -> Optional[str]:
    """Why an agent isn't built, or None: an agent of its tree is on a group with Own
    servers only, and it is not. Asked again when it is built, as a tree can come from
    where no save was checked (the database, an older version)."""
    name, model_name = config.get("name"), config.get("model_name")
    if not name:
        return None
    from .database_client import get_database_client
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        return None
    try:
        own = _own_groups(session)
        if not own or group_of(model_name) in own:
            return None
        from .workspaces import agent_workspace
        workspace_id = agent_workspace(session, name)
        if workspace_id is None:
            return None
        agents = _workspace_agents(session, workspace_id)
        local = sorted(m for m in _tree(agents, name) if group_of(agents[m]["model_name"]) in own)
    finally:
        session.close()
    if not local:
        return None
    return (f"{name} is in one agent tree with {local[0]}, which keeps its conversations on your own "
            f"servers, and {name} is on {model_name or 'the default model'}: it is not built until it "
            "is on a group with Own servers only")


def own_servers_refusal(session: Session, group: ModelGroup) -> Optional[str]:
    """Why Own servers only can't be turned on for the group: an agent on it is in one tree
    with an agent that would leave it."""
    own = _own_groups(session) | {group.name}
    for agent in agents_of(session, group):
        refusal = tree_refusal(session, agent.name, own)
        if refusal:
            return refusal
    return None


def stays_on_own_servers(session: Session, context: ModelContext) -> bool:
    """Whether the context's conversation is kept on the installation's own servers: an
    agent of its tree is on a group with Own servers only. For a project without an agent
    (memory blocks, which its agents share): an agent of the project is."""
    own = _own_groups(session)
    if not own:
        return False
    if context.agent_name:
        from .workspaces import agent_workspace
        workspace_id = agent_workspace(session, context.agent_name)
        if workspace_id is None:
            return False
        agents = _workspace_agents(session, workspace_id)
        return any(group_of(agents[m]["model_name"]) in own for m in _tree(agents, context.agent_name))
    return session.query(AgentConfig.id).filter(
        AgentConfig.project_id == context.project_id,
        AgentConfig.model_name.in_([PREFIX + name for name in own])).first() is not None


def aside_refusal(model_name: Optional[str], context: ModelContext) -> Optional[str]:
    """Why MATE may not send this context's conversation to a model it calls beside the
    agent's own (a title, a summary, a judge, a guardrail, embeddings), or None: the
    conversation stays on the installation's own servers, and a call of the model, with
    the key and endpoint it would be sent with, doesn't."""
    if not model_name or (not context.agent_name and context.project_id is None):
        return None
    from .database_client import get_database_client
    from .provider_keys import NoProviderKey, litellm_provider_of, model_credentials
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        return None
    try:
        if not stays_on_own_servers(session, context):
            return None
    finally:
        session.close()
    name = model_name.strip()
    provider = litellm_provider_of(name)
    if "/" not in name and provider and provider != "google":
        name = f"{provider}/{name}"  # a bare name, as litellm places it: gpt-4o-mini is OpenAI's
    try:
        credentials = model_credentials(context, name, provider=provider)
    except NoProviderKey:
        return None  # the call fails on its own, and sends nothing
    refusal = _endpoint_refusal(name, credentials)
    who = context.agent_name or "this project's agents"
    return f"{who} keep conversations on your own servers, and {refusal}" if refusal else None


def leaves_own_servers(parent_model: Optional[str], model_name: str) -> Optional[str]:
    """Why an agent whose group has Own servers only can't have a sub-agent on this model,
    or None when it can."""
    parent, group = group_of(parent_model), group_of(model_name)
    if parent is None or group == parent:
        return None
    from .database_client import get_database_client
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        return f"No database to look up the model group {PREFIX}{parent}"
    try:
        own = {g.name for g in session.query(ModelGroup).filter(ModelGroup.own_servers_only.is_(True))}
    finally:
        session.close()
    if parent in own and group not in own:
        return f"An agent of {PREFIX}{parent} stays on its own servers, and {model_name} is not in such a group"
    return None
