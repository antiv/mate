"""
Applies what a caller of the OpenAI API asked of the run (shared/utils/run_options.py)
to each model call on the ADK runtime. Registered for every app, and does nothing in a
run without options.

The answer's format reaches the model as an agent's own output_schema does in ADK: as
the provider's own response format when the model can take one here, else through a
set_model_response tool, whose arguments ADK turns into the run's final text. An agent
with an output_schema of its own keeps it.
"""

import json
import logging
from typing import Any, Dict, Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.google_llm import Gemini
from google.adk.models.lite_llm import LiteLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from ..utils import run_options

logger = logging.getLogger(__name__)


class ResponseTool(BaseTool):
    """ADK's set_model_response with the caller's JSON schema as it is: ADK's own takes
    a Pydantic model, which would lose enums and nested objects."""

    def __init__(self, schema: Dict[str, Any]) -> None:
        super().__init__(name="set_model_response",
                         description="Give the final answer, in the required format.")
        self._schema = schema

    def _get_declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(name=self.name, description=self.description,
                                         parameters_json_schema=self._schema)

    async def run_async(self, *, args: Dict[str, Any], tool_context: ToolContext) -> Any:
        # The answer is a call's arguments, which the output guardrails don't see
        from .guardrail_callback import guardrail_after_model_callback
        answer: Any = args
        guarded = guardrail_after_model_callback(tool_context, LlmResponse(content=types.Content(
            role="model", parts=[types.Part(text=json.dumps(args, ensure_ascii=False))])))
        if guarded is not None:
            answer = guarded.content.parts[0].text
            try:
                answer = json.loads(answer)  # redacted
            except ValueError:
                pass  # blocked: the notice
        # ADK ends the run with this as its text
        tool_context.actions.set_model_response = answer
        return answer


def _apply_format(model: Any, llm_request: LlmRequest, response_format: Dict[str, Any]) -> None:
    config = llm_request.config
    has_tools = bool(config.tools)
    is_gemini = isinstance(model, Gemini)
    # A group's model is chosen later, and not all of them may take a format
    native = is_gemini or (type(model) is LiteLlm and run_options.takes_schema(model.model))
    schema = (response_format.get("json_schema") or {}).get("schema")

    if schema is None:
        if native and not has_tools:
            config.response_mime_type = "application/json"
            if not is_gemini:
                config.response_schema = response_format
        llm_request.append_instructions([run_options.JSON_OBJECT_NOTE])
    elif (native and not has_tools) or model.capabilities.output_schema_and_tools:
        config.response_mime_type = "application/json"
        if is_gemini:
            config.response_json_schema = schema
        else:
            config.response_schema = response_format  # LiteLlm sends it as it is
    else:
        llm_request.append_tools([ResponseTool(schema)])
        llm_request.append_instructions([run_options.RESPONSE_TOOL_NOTE])


class RunOptionsPlugin(BasePlugin):

    def __init__(self, name: str = "mate_run_options") -> None:
        super().__init__(name)

    async def before_model_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest
    ) -> Optional[LlmResponse]:
        options = run_options.of_metadata(getattr(callback_context.run_config, "custom_metadata", None))
        if not options:
            return None
        config = llm_request.config
        for name, value in run_options.generation(options, llm_request.model, config.max_output_tokens).items():
            setattr(config, name, value)
        agent = callback_context._invocation_context.agent
        response_format = options.get("response_format")
        if response_format and not getattr(agent, "output_schema", None):
            _apply_format(agent.canonical_model, llm_request, response_format)
        return None
