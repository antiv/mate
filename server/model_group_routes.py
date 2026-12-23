"""
Platform → Model groups: the installation's model groups, for platform administrators
(shared/utils/model_groups.py says what a group is).

- A group's name is fixed once it is made, as agents hold it; everything else changes.
- A group that agents name keeps at least one model and its Own servers only, and is
  deleted only together with moving those agents, of every workspace, to another group.
  They may leave a group with Own servers only for another such group and no other.
- The whole list of models is sent and checked on every save.

Every change is in the audit log with the group before and after it, and a moved agent
gets a version and an entry of its own, in its workspace.

A changed list changes its agents at once, without a version of them, so the page can
first run their eval suites on the list as it would be saved (``/{name}/evals``). That
run is the Playground's: real calls on each agent's workspace keys, nothing stored.
server/dashboard_authz.py makes /dashboard/api/platform/ platform-only, and each
route checks it again.
"""

import json
import logging
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from server.member_routes import open_session
from server.platform_workspace_routes import _platform_admin
from server.request_context import RequestContext
from shared.utils import audit_service
from shared.utils.agent_config_identity import add_version, config_snapshot
from shared.utils.model_groups import (
    NAME, NEEDS, PREFIX, ModelGroupError, agents_of, check_model_name, check_models, known_abilities, models_of,
    own_server_refusal, own_servers_refusal, proposed_list, workspace_names, workspaces_with_own_list,
)
from shared.utils.models import (
    DEFAULT_WORKSPACE_ID, AgentConfig, EvalResult, ModelGroup, Project, TestCase, Workspace,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/dashboard/api/platform/model-groups", tags=["Dashboard - Platform"])

LABEL_MAX = 100
DESCRIPTION_MAX = 500
FLAGS = ("needs_tools", "needs_images", "own_servers_only")
# Test cases one run of a group's suites may ask, over all the agents chosen
EVAL_MAX_CASES = 50


def _content(group: ModelGroup) -> Dict[str, Any]:
    """The group as the audit log keeps it."""
    return {"name": group.name, "label": group.label, "description": group.description or "",
            **{flag: bool(getattr(group, flag)) for flag in FLAGS}, "models": models_of(group)}


def _describe(session: Session, group: ModelGroup) -> Dict[str, Any]:
    agents = agents_of(session, group)
    workspaces = workspace_names(session, agents)
    content = _content(group)
    content["models"] = [{**m, "known": known_abilities(m["model"])} for m in content["models"]]
    own = workspaces_with_own_list(session, group)
    own_names = [n for (n,) in session.query(Workspace.name).filter(Workspace.id.in_(own)).order_by(Workspace.name)] \
        if own else []
    return {**content, "agents": [{"name": a.name, "workspace": workspaces.get(a.project_id)} for a in agents],
            # Workspaces that keep their own list for the group (Models and keys): this list isn't theirs
            "own_lists": own_names,
            "updated_by": group.updated_by,
            "updated_at": group.updated_at.isoformat() if group.updated_at else None}


def _one(session: Session, name: str) -> ModelGroup:
    group = session.query(ModelGroup).filter(ModelGroup.name == name).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Model group not found")
    return group


def _text(body: Dict[str, Any], field: str, longest: int, required: bool) -> str:
    value = body[field].strip() if isinstance(body.get(field), str) else ""
    if len(value) > longest or (required and not value):
        raise HTTPException(status_code=400, detail=f"{field} must be {'1 to' if required else 'at most'} "
                                                    f"{longest} characters")
    return value


def _apply(group: ModelGroup, body: Dict[str, Any], agents: List[AgentConfig], changed_by: str) -> None:
    """Puts what the body gives into the group and checks the whole; 400 or 409."""
    if "label" in body:
        group.label = _text(body, "label", LABEL_MAX, required=True)
    if "description" in body:
        group.description = _text(body, "description", DESCRIPTION_MAX, required=False) or None
    for flag in FLAGS:
        if flag in body:
            if not isinstance(body[flag], bool):
                raise HTTPException(status_code=400, detail=f"{flag} must be true or false")
            if flag == "own_servers_only" and agents and group.own_servers_only and not body[flag]:
                raise HTTPException(status_code=409, detail="Agents use this group because its models run on your "
                                                            "own servers; move them to another group first")
            setattr(group, flag, body[flag])
    needs = [need for need in NEEDS if getattr(group, f"needs_{need}")]
    try:
        models = check_models(body.get("models", models_of(group)), needs, bool(group.own_servers_only))
    except ModelGroupError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if agents and not models:
        raise HTTPException(status_code=409, detail="Agents use this group; it needs at least one model")
    group.models = json.dumps(models)
    group.updated_by = changed_by


def _audit(ctx: RequestContext, action: str, name: str, details: Dict[str, Any], request: Request) -> None:
    audit_service.log(ctx.user_id, action, audit_service.RESOURCE_MODEL_GROUP, resource_id=name,
                      details=details, request=request)


# Plain functions, not async: checking a list may resolve a host's address


@router.get("")
def list_model_groups(ctx: RequestContext = Depends(_platform_admin)) -> Dict[str, Any]:
    """Every group with its models in order and the agents that name it."""
    session = open_session()
    try:
        return {"groups": [_describe(session, g) for g in session.query(ModelGroup).order_by(ModelGroup.id)]}
    finally:
        session.close()


@router.get("/check")
def check_model(model: str = Query(...), ctx: RequestContext = Depends(_platform_admin)) -> Dict[str, Any]:
    """What is known of a model before it is put in a group: what it can do (null where
    LiteLLM doesn't say), and why it is not on the installation's own servers (null when
    it is)."""
    try:
        name = check_model_name(model)
    except ModelGroupError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"model": name, "known": known_abilities(name), "own_server_refusal": own_server_refusal(name)}


@router.post("")
def create_model_group(request: Request, body: Dict[str, Any] = Body(...),
                       ctx: RequestContext = Depends(_platform_admin)) -> Dict[str, Any]:
    """Create a group: name and label, and optionally description, needs_tools,
    needs_images, own_servers_only and models (a list of {model, confirmed})."""
    name = body.get("name")
    if not isinstance(name, str) or not NAME.match(name):
        raise HTTPException(status_code=400, detail="name must be 1 to 40 lowercase letters, digits "
                                                    "and hyphens, starting and ending with a letter or digit")
    session = open_session()
    try:
        # An agent can hold the name already, from an import or a rollback
        group = ModelGroup(name=name, label=name, models="[]", needs_tools=False, needs_images=False,
                           own_servers_only=False)
        _apply(group, {"label": "", **body}, [], ctx.user_id)
        session.add(group)
        session.commit()
        result = _describe(session, group)
        new = _content(group)
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Another group has this name")
    finally:
        session.close()
    _audit(ctx, audit_service.ACTION_MODEL_GROUP_CREATE, name, {"new": new}, request)
    return {"group": result}


@router.put("/{name}")
def update_model_group(name: str, request: Request, body: Dict[str, Any] = Body(...),
                       ctx: RequestContext = Depends(_platform_admin)) -> Dict[str, Any]:
    """Change any of label, description, needs_tools, needs_images, own_servers_only and
    models, which replaces the whole list."""
    session = open_session()
    try:
        group = _one(session, name)
        old = _content(group)
        was_own = bool(group.own_servers_only)
        _apply(group, body, agents_of(session, group), ctx.user_id)
        # Its agents' trees then keep to their own servers too (model_groups.tree_refusal)
        refusal = own_servers_refusal(session, group) if group.own_servers_only and not was_own else None
        if refusal:
            session.rollback()
            raise HTTPException(status_code=409, detail=refusal)
        new = _content(group)
        session.commit()
        result = _describe(session, group)
    finally:
        session.close()
    if new != old:
        _audit(ctx, audit_service.ACTION_MODEL_GROUP_UPDATE, name, {"old": old, "new": new}, request)
    return {"group": result}


@router.delete("/{name}")
def delete_model_group(name: str, request: Request, background: BackgroundTasks,
                       move_to: Optional[str] = Query(None, description="The group its agents move to"),
                       ctx: RequestContext = Depends(_platform_admin)) -> Dict[str, Any]:
    """Delete a group. 409 while agents name it, unless move_to names the group they all
    move to."""
    session = open_session()
    try:
        group = _one(session, name)
        agents = agents_of(session, group)
        if agents:
            if not move_to:
                raise HTTPException(status_code=409, detail=f"{len(agents)} agent(s) use this group; "
                                                            "give move_to, the group they move to")
            target = _one(session, move_to)
            if target.id == group.id or not models_of(target):
                raise HTTPException(status_code=400, detail="move_to must be another group, with models")
            if group.own_servers_only and not target.own_servers_only:
                raise HTTPException(status_code=409, detail="Agents of a group with Own servers only move to "
                                                            "another such group")
            for agent in agents:
                agent.model_name = PREFIX + target.name
                session.flush()
                add_version(session, agent, "update", ctx.user_id)
        old = _content(group)
        moved = [(a.id, a.name) for a in agents]
        session.delete(group)
        session.commit()
    finally:
        session.close()
    details: Dict[str, Any] = {"old": old}
    if moved:
        details.update(agents_moved_to=move_to, agents=[agent_name for _, agent_name in moved])
    _audit(ctx, audit_service.ACTION_MODEL_GROUP_DELETE, name, details, request)
    for config_id, agent_name in moved:
        audit_service.log(ctx.user_id, audit_service.ACTION_AGENT_UPDATE, audit_service.RESOURCE_AGENT,
                          resource_id=agent_name, details={"config_id": config_id, "model_name": PREFIX + str(move_to),
                                                           "via": "model_group"}, request=request)
    background.add_task(_reload_agents, [agent_name for _, agent_name in moved])
    return {"deleted": name, "agents_moved": len(moved)}


def _suites(session: Session, group: ModelGroup) -> List[Dict[str, Any]]:
    """The group's agents with active test cases: their workspace, cases and latest stored
    result per case, summed up."""
    agents = agents_of(session, group)
    if not agents:
        return []
    names = workspace_names(session, agents)
    workspace_of = dict(session.query(Project.id, Project.workspace_id)
                        .filter(Project.id.in_({a.project_id for a in agents})))
    # A workspace with its own list for the group isn't changed by the group's list
    own = set(workspaces_with_own_list(session, group))
    suites = []
    for agent in agents:
        workspace_id = workspace_of.get(agent.project_id)
        if workspace_id in own:
            continue
        cases = (session.query(TestCase)
                 .filter(TestCase.agent_name == agent.name, TestCase.workspace_id == workspace_id,
                         TestCase.is_active.is_(True))
                 .order_by(TestCase.id).all())
        if not cases:
            continue
        latest = [r for r in (session.query(EvalResult).filter(EvalResult.test_case_id == c.id)
                              .order_by(EvalResult.run_at.desc(), EvalResult.id.desc()).first() for c in cases) if r]
        scores = [r.score for r in latest if r.score is not None]
        suites.append({
            "agent": agent, "cases": cases,
            "summary": {
                "name": agent.name, "workspace": names.get(agent.project_id),
                "default_workspace": workspace_id == DEFAULT_WORKSPACE_ID, "cases": len(cases),
                "last": {
                    "results": len(latest),
                    "passed": sum(1 for r in latest if r.passed),
                    "avg_score": round(sum(scores) / len(scores), 3) if scores else None,
                    "models": sorted({r.model_name for r in latest if r.model_name}),
                    "run_at": max(r.run_at for r in latest).isoformat() if latest else None,
                },
            },
        })
    return suites


@router.get("/{name}/evals")
def list_group_suites(name: str, ctx: RequestContext = Depends(_platform_admin)) -> Dict[str, Any]:
    """The agents that name the group and have eval test cases, with their workspace and
    their latest stored results: what POST can run on a changed list."""
    session = open_session()
    try:
        return {"agents": [s["summary"] for s in _suites(session, _one(session, name))]}
    finally:
        session.close()


@router.post("/{name}/evals")
async def run_group_suites(name: str, request: Request, body: Dict[str, Any] = Body(...),
                           ctx: RequestContext = Depends(_platform_admin)) -> Dict[str, Any]:
    """Run the chosen agents' eval suites on the group's list as it would be saved, before
    it is: agents (names), models, and optionally needs_tools, needs_images and
    own_servers_only, as for PUT. Each agent runs with its current config on its own
    workspace's keys; nothing is stored, and the calls appear on Usage under the eval user.
    At most EVAL_MAX_CASES test cases in all."""
    from shared.utils.eval_playground import Case, Variant, add_costs, answered_by, run_variant, summarize
    from shared.utils.eval_runner import EvalRunner

    wanted = body.get("agents")
    if not isinstance(wanted, list) or not wanted or not all(isinstance(a, str) for a in wanted):
        raise HTTPException(status_code=400, detail="agents must be a list of agent names")
    # The database work runs in the thread pool, the agents' runs on the event loop

    def _prepare() -> Tuple[Dict[str, bool], int, List[Tuple[Dict[str, Any], Variant, List[Case]]]]:
        session = open_session()
        try:
            group = _one(session, name)
            flags = {flag: body[flag] if isinstance(body.get(flag), bool) else bool(getattr(group, flag))
                     for flag in FLAGS}
            suites = [s for s in _suites(session, group) if s["agent"].name in wanted]
            missing = sorted(set(wanted) - {s["agent"].name for s in suites})
            if missing:
                raise HTTPException(status_code=400, detail="Not an agent of this group with test cases: "
                                                            + ", ".join(missing))
            total = sum(len(s["cases"]) for s in suites)
            if total > EVAL_MAX_CASES:
                raise HTTPException(status_code=400, detail=f"{total} test cases; choose agents with at most "
                                                            f"{EVAL_MAX_CASES} in all")
            runs = [(s["summary"], Variant(label=s["agent"].name, snapshot=config_snapshot(s["agent"])),
                     [Case(input=c.input, expected_output=c.expected_output, eval_method=c.eval_method,
                           threshold=c.threshold, judge_model=c.judge_model, id=c.id) for c in s["cases"]])
                    for s in suites]
            return flags, total, runs
        finally:
            session.close()

    flags, total, runs = await run_in_threadpool(_prepare)
    needs = [need for need in NEEDS if flags[f"needs_{need}"]]
    try:
        models = await run_in_threadpool(check_models, body.get("models"), needs, flags["own_servers_only"])
    except ModelGroupError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not models:
        raise HTTPException(status_code=400, detail="The list has no models to run on")

    scorer = EvalRunner()
    with proposed_list(name, [m["model"] for m in models], flags["own_servers_only"]):
        for _, variant, cases in runs:
            await run_variant(variant, cases, scorer)

    def _collect() -> List[Dict[str, Any]]:
        session = open_session()  # opened after the runs, so it sees their token rows
        try:
            add_costs(session, [variant for _, variant, _ in runs])
            result = []
            for summary, variant, cases in runs:
                answers = []
                for case, outcome in zip(cases, variant.results):
                    model, _ = answered_by(session, [{"invocation_id": i} for i in outcome["invocation_ids"]],
                                           variant.label, variant.snapshot.get("model_name"))
                    answers.append({"test_case_id": case.id, "input": case.input, "score": outcome["score"],
                                    "passed": outcome["passed"], "error": outcome["error"], "model_name": model,
                                    "cost_usd": outcome.get("cost_usd")})
                result.append({**summary, "error": variant.error, "proposed": summarize(variant),
                               "models": sorted({a["model_name"] for a in answers if a["model_name"]}),
                               "results": answers})
            return result
        finally:
            session.close()

    result = await run_in_threadpool(_collect)
    await run_in_threadpool(
        _audit, ctx, audit_service.ACTION_MODEL_GROUP_EVALS, name,
        {"models": [m["model"] for m in models], "agents": [s["name"] for s, _, _ in runs], "cases": total},
        request)
    return {"agents": result}


def _reload_agents(names: List[str]) -> None:
    """The agent server runs the agents with their new model; one it doesn't reach is
    read anew when it starts."""
    from shared.utils.utils import get_adk_config
    config = get_adk_config()
    for name in names:
        try:
            httpx.post(f"http://{config['adk_host']}:{config['adk_port']}/api/reload-agent/{name}", timeout=5.0)
        except httpx.HTTPError as e:
            logger.info("Agent '%s' not reloaded after its group was deleted: %s", name, e)
            return
