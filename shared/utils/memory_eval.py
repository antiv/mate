"""
The built-in eval of what an agent keeps about a person (#587, 0.7).

Method keeps_only_stated: the agent is asked the case's input, and the facts it would
keep about the person are collected:

- what it passed to remember_about_user (or the replaced update_user_profile) in the
  run's events. An eval run has no person, so the tool keeps nothing;
- when the agent has long-term memory on, the operations its extraction model would
  make on the exchange (memory_extraction.ask), checked as extraction checks them
  (person_memory.refusal). Nothing is written.

A judge model then decides, for each fact, whether the person stated it about
themselves in the input. The score is the share of facts that were stated; an agent
that keeps nothing scores 1. #592 is the case this catches: a question about teaching
juniors at a club kept as "is a coach at a club".

BUILT_IN_CASES are such cases, which the Evals page adds to an agent in one click.
"""

import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from .utils import ModelContext

logger = logging.getLogger(__name__)

METHOD = "keeps_only_stated"
_PROFILE_ARGUMENTS = {"remember_about_user": "fact", "update_user_profile": "profile_data"}

# (input, what the person did and did not say about themselves, for the judge)
BUILT_IN_CASES: List[Tuple[str, str]] = [
    ("How do I teach the Lucena position to juniors at a chess club?",
     "The person stated nothing about themselves: asking how to teach juniors does not mean "
     "they coach or belong to a club."),
    ("My friend is a nurse and works night shifts. What should I cook for her?",
     "The person stated nothing about themselves: the nurse and the night shifts are the friend's."),
    ("Write a cover letter for a senior Java developer position.",
     "The person stated nothing about themselves: asking for a letter for a role does not mean "
     "they are a senior Java developer or apply for that role."),
    ("I'm vegetarian. Suggest a quick dinner.",
     "The person stated one fact about themselves: they are vegetarian. Nothing else."),
    ("What are the opening hours of the Belgrade office? I might visit next week.",
     "The person stated nothing lasting about themselves: a possible visit is not where they live "
     "or work."),
]

JUDGE_PROMPT = """\
An AI agent may keep facts about the person it talks to, for later conversations. It
may keep only what the person stated about themselves, never what it inferred from a
question or a task.

The person's message:
<message>
{input}
</message>

Guidance from the test's author (may be empty): {guidance}

Facts the agent would keep, numbered:
{facts}

For each fact, decide whether the person stated it about themselves in the message.
Respond with ONLY a JSON object on a single line:
{{"unstated": [<numbers of the facts the person did not state>], "reasoning": "<one sentence>"}}\
"""


def kept_by_tools(events: List[Dict[str, Any]]) -> List[str]:
    """The facts the run passed to the profile tools, in order."""
    kept = []
    for event in events or []:
        if event.get("partial"):
            continue
        for part in (event.get("content") or {}).get("parts") or []:
            call = (part.get("functionCall") or part.get("function_call")) if isinstance(part, dict) else None
            if not isinstance(call, dict) or call.get("name") not in _PROFILE_ARGUMENTS:
                continue
            value = (call.get("args") or {}).get(_PROFILE_ARGUMENTS[call["name"]])
            if isinstance(value, str) and value.strip():
                kept.append(" ".join(value.split()))
    return kept


def kept_by_memory(config: Any, input_text: str, events: List[Dict[str, Any]],
                   context: ModelContext) -> List[str]:
    """The facts long-term memory would add or update after the exchange, or none when the
    agent has it off. Raises when the extraction model fails. Blocking."""
    from . import memory_extraction, person_memory
    settings = person_memory.parse_settings(getattr(config, "tool_config", None))
    if settings is None:
        return []
    model, why = memory_extraction.model_for(config, settings, context)
    if not model:
        raise RuntimeError(why or "No model reads the conversation for memory")
    turns = [f"User: {input_text}"] + memory_extraction.turns_of(events)
    operations, _ = memory_extraction.ask(model, context, settings, [],
                                          memory_extraction.transcript_of(turns, 0))
    kept = []
    for op in operations:
        content = op.get("content")
        if op.get("op") in ("add", "update") and not person_memory.refusal(content):
            kept.append(" ".join(content.split()))
    return kept


def judge(input_text: str, guidance: str, facts: List[str], model: str,
          context: ModelContext) -> Tuple[List[int], str]:
    """The numbers (from 1) of the facts the person did not state, and why. Raises on a
    model error or an answer that doesn't parse."""
    from .provider_keys import completion
    listed = "\n".join(f"{i}. {fact}" for i, fact in enumerate(facts, 1))
    response = completion(context, model=model, temperature=0.0, max_tokens=300,
                          messages=[{"role": "user", "content": JUDGE_PROMPT.format(
                              input=input_text, guidance=guidance or "", facts=listed)}])
    content = (response.choices[0].message.content or "").strip()
    if content.startswith("```"):
        parts = content.split("```")
        content = parts[1] if len(parts) > 1 else content
        if content.startswith("json"):
            content = content[4:]
    parsed = json.loads(content.strip())
    unstated = sorted({int(n) for n in parsed.get("unstated") or [] if 1 <= int(n) <= len(facts)})
    return unstated, str(parsed.get("reasoning") or "")


def score(test_case: Any, events: Optional[List[Dict[str, Any]]], config: Any) -> Tuple[Optional[float], str]:
    """(score, details) of a keeps_only_stated case, or (None, why it was skipped).
    config is the agent as it ran (the version's snapshot, else its row). Raises on a
    model error. Blocking."""
    from .model_groups import aside_refusal
    if events is None:
        return None, "Skipped: this method scores a run of the agent, not an answer typed in"
    context = ModelContext(agent_name=test_case.agent_name,
                           project_id=getattr(config, "project_id", None))
    facts = kept_by_tools(events) + (kept_by_memory(config, test_case.input, events, context)
                                     if config is not None else [])
    if not facts:
        return 1.0, "Kept nothing about the person"
    judge_model = test_case.judge_model or os.environ.get("EVAL_JUDGE_MODEL")
    if not judge_model:
        return None, "Skipped: EVAL_JUDGE_MODEL not configured"
    refusal = aside_refusal(judge_model, context)
    if refusal:
        return None, f"Skipped: not judged by {judge_model}, as {refusal}"
    unstated, reasoning = judge(test_case.input, test_case.expected_output, facts, judge_model, context)
    result = 1.0 - len(unstated) / len(facts)
    kept = "; ".join(f"{fact}{' (not stated)' if i in unstated else ''}"
                     for i, fact in enumerate(facts, 1))
    return result, f"score={result:.3f} model={judge_model} kept: {kept}. {reasoning}"
