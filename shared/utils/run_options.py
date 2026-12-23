"""
What a caller of the OpenAI API asks of one run (#649, part 2): the answer's format, a
limit on its tokens and a temperature.

server/openai_routes.py puts them in the run's custom_metadata, under METADATA_KEY:

    {"response_format": {"type": "json_object"}
                       or {"type": "json_schema", "json_schema": {"name", "schema", ...}},
     "temperature": 0.2, "max_output_tokens": 500}

and each runtime applies them to every model call of the run, a sub-agent's included,
since any agent of the tree may give the answer: callbacks/run_options_plugin.py on ADK,
langgraph/agent_builder.py on LangGraph. Neither checks the answer against the schema:
the API does, so that both runtimes, and a model that ignores the format, end the same.
"""

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

METADATA_KEY = "mate_run_options"

RESPONSE_TOOL_NOTE = (
    "IMPORTANT: Give your final answer by calling the set_model_response tool, with "
    "the answer in its arguments. Use any other tools you need first. Never write "
    "the final answer as text."
)
JSON_OBJECT_NOTE = (
    "IMPORTANT: Your final answer must be one JSON object and nothing else: no text "
    "around it and no Markdown."
)


def of_metadata(custom_metadata: Any) -> Dict[str, Any]:
    """The options of a run, from its custom_metadata; empty when it has none."""
    options = custom_metadata.get(METADATA_KEY) if isinstance(custom_metadata, dict) else None
    return options if isinstance(options, dict) else {}


def _known(model_name: str, field: str) -> Any:
    """What LiteLLM's model map says of a model, None when it doesn't know."""
    try:
        import litellm
        return litellm.get_model_info(model=model_name).get(field)
    except Exception:
        return None


def takes_temperature(model_name: Optional[str], temperature: float) -> bool:
    """False only when LiteLLM knows that the model refuses this temperature, as the
    reasoning models do that take none but 1."""
    if not model_name:
        return True
    try:
        import litellm
        from litellm.utils import get_optional_params
        name, provider, _, _ = litellm.get_llm_provider(model_name)
    except Exception:
        return True
    try:
        get_optional_params(model=name, custom_llm_provider=provider, temperature=temperature)
    except litellm.UnsupportedParamsError:
        return False
    except Exception:
        pass
    return True


def takes_schema(model_name: Optional[str]) -> bool:
    """Whether the provider is known to hold the model's answer to a JSON schema."""
    return bool(model_name) and _known(model_name, "supports_response_schema") is True


def generation(options: Dict[str, Any], model_name: Optional[str],
               own_max_tokens: Optional[int]) -> Dict[str, Any]:
    """The temperature and max_output_tokens a model call gets instead of the agent's own.

    The lowest limit holds: the request's, the agent's, or the most the model can give,
    which a client's fixed max_tokens may exceed. A temperature is left out for a model
    known to refuse it; the API has refused the request when that is the root agent's.
    """
    values: Dict[str, Any] = {}
    temperature, limit = options.get("temperature"), options.get("max_output_tokens")
    if temperature is not None and takes_temperature(model_name, temperature):
        values["temperature"] = temperature
    if limit is not None:
        most = _known(model_name, "max_output_tokens") if model_name else None
        values["max_output_tokens"] = min(n for n in (limit, own_max_tokens, most) if n)
    return values
