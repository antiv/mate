"""
Image generation tools for agents.

Generation goes through LiteLLM, so any image model it supports can be used:
OpenAI, Azure, OpenRouter, Gemini/Imagen, Vertex AI, Bedrock, Black Forest Labs,
fal.ai, Recraft, Stability, xAI and others. Editing an image does too, with the
models that can. Image data extraction (vision) is at the end of the file.
"""

import asyncio
import os
import base64
import re
import time
import logging

from typing import Dict, Any, Optional, Tuple
from urllib.parse import urlparse

try:
    from openai import OpenAI  # type: ignore
except Exception:
    OpenAI = None  # type: ignore

from google.adk.tools.tool_context import ToolContext

from .. import settings
from ..outbound import is_internal_address
from ..content_marking import is_marked_as_ai_generated, mark_png_as_ai_generated
from ..utils import ModelContext, model_context_of
from ..context_values import context_values as _get_context_values

logger = logging.getLogger(__name__)


def _construct_public_url(app_name: str, user_id: str, session_id: str, filename: str, saved_version: int) -> str:
    """
    Construct the public URL for an artifact based on the artifact service type.
    Only returns URLs for s3 and supabase artifact services.
    For other services (local_folder, in-memory, none), returns empty string.
    
    Args:
        app_name: The application name
        user_id: The user ID
        session_id: The session ID
        filename: The artifact filename
        saved_version: The saved version number
        
    Returns:
        str: The public URL for the artifact, or empty string if not supported
    """
    artifact_service = settings.artifact_service()
    
    if artifact_service == "s3":
        # For S3: DISTRIBUTION_DOMAIN/{app_name}/{user_id}/{session_id}/{filename}/{saved_version}
        distribution_domain = os.getenv("DISTRIBUTION_DOMAIN", "")
        if not distribution_domain:
            logger.warning("DISTRIBUTION_DOMAIN not set for S3 artifact service")
            return ""
        # Remove trailing slash if present
        distribution_domain = distribution_domain.rstrip('/')
        # Ensure https:// prefix
        if not distribution_domain.startswith(('http://', 'https://')):
            distribution_domain = f"https://{distribution_domain}"
        return f"{distribution_domain}/{app_name}/{user_id}/{session_id}/{filename}/{saved_version}"
    elif artifact_service == "supabase":
        # For Supabase: SUPABASE_URL/storage/v1/object/public/SUPABASE_BUCKET/public/{app_name}/{user_id}/{session_id}/{filename}/{saved_version}
        supabase_url = os.getenv("SUPABASE_URL", "")
        supabase_bucket = settings.supabase_bucket()
        if not supabase_url:
            logger.warning("SUPABASE_URL not set for Supabase artifact service")
            return ""
        # Remove trailing slash if present
        supabase_url = supabase_url.rstrip('/')
        # Ensure https:// prefix
        if not supabase_url.startswith(('http://', 'https://')):
            supabase_url = f"https://{supabase_url}"
        return f"{supabase_url}/storage/v1/object/public/{supabase_bucket}/public/{app_name}/{user_id}/{session_id}/{filename}/{saved_version}"
    else:
        # For local_folder, in-memory, or none - no public URL available
        logger.debug(f"No public URL available for artifact service type: {artifact_service}")
        return ""


# Image models are named as for agents, in LiteLLM's provider/model form
# (gemini/gemini-3.1-flash-lite-image, black_forest_labs/flux-pro-1.1, ...). A bare
# name (dall-e-3, gpt-image-1) is an OpenAI model, as agent configs from before
# LiteLLM wrote them. "nano-banana" is the name the agent form used to save.
DEFAULT_IMAGE_MODEL = "dall-e-3"
_MODEL_ALIASES = {"nano-banana": "openrouter/google/gemini-3.1-flash-lite-image"}
# The tool name agents saw for these before, kept so instructions naming it still work
_LEGACY_TOOL_NAMES = dict.fromkeys(
    ("openrouter/google/gemini-3.1-flash-lite-image", "openrouter/google/gemini-2.5-flash-image"),
    "generate_image_nano_banana")

# Request parameters come from tool_config, which an agent with update_agent can
# write when a chat steers it. LiteLLM takes hundreds of keyword arguments that
# change where a call goes or what it runs (api_base, mock_response, callbacks and
# their hosts, cloud endpoints, ssl_verify), so only these image parameters pass;
# endpoints and credentials come from the environment.
_ALLOWED_PARAMS = frozenset({
    "size", "quality", "n", "style", "response_format", "aspect_ratio", "seed",
    "negative_prompt", "output_format", "background", "output_compression", "moderation",
})

# Largest image accepted from a provider URL
_MAX_IMAGE_BYTES = 25 * 1024 * 1024

# LiteLLM's validate_environment reports these image-only providers as configured
# whatever the environment holds; their key names are from LiteLLM's own code.
_IMAGE_PROVIDER_KEYS = {
    "black_forest_labs": ("BFL_API_KEY", "BLACK_FOREST_LABS_API_KEY"),
    "stability": ("STABILITY_API_KEY",),
    "recraft": ("RECRAFT_API_KEY",),
    "fal_ai": ("FAL_AI_API_KEY",),
    "runwayml": ("RUNWAYML_API_KEY",),
    "aiml": ("AIML_API_KEY",),
}

_MIME_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"GIF8", "image/gif", "gif"),
)


def default_image_model(workspace_id: Optional[int] = None) -> Tuple[str, str]:
    """The model for agents that name none, and where it comes from.

    The workspace's own (workspace_settings) wins, then the dashboard's Settings page,
    then IMAGE_MODEL, then dall-e-3. Read on every call: the agent runtime is another
    process than the dashboard. Returns (model, source) with source "workspace",
    "dashboard", "IMAGE_MODEL" or "default".
    """
    from ..system_settings import IMAGE_MODEL, get_setting, get_workspace_setting
    own = (get_workspace_setting(workspace_id, IMAGE_MODEL) or "").strip()
    if own:
        return own, "workspace"
    stored = (get_setting(IMAGE_MODEL) or "").strip()
    if stored:
        return stored, "dashboard"
    env = (os.getenv("IMAGE_MODEL") or "").strip()
    if env:
        return env, "IMAGE_MODEL"
    return DEFAULT_IMAGE_MODEL, "default"


def _resolve(model: Optional[str], context: Optional[ModelContext]) -> Tuple[str, Dict[str, Any], Optional[int]]:
    """resolve_image_model(), and the workspace to guard the call for (provider_keys)."""
    from ..provider_keys import litellm_credentials, workspace_of_context
    context = context or ModelContext()
    name = image_model_name(model or default_image_model(workspace_of_context(context))[0])
    credentials, guard = litellm_credentials(context, name)
    if credentials:
        return name, credentials, guard
    return name, _environment_credentials(name), None


def resolve_image_model(model: Optional[str] = None,
                        context: Optional[ModelContext] = None) -> Tuple[str, Dict[str, Any]]:
    """The LiteLLM model name and the credentials to call it with, for the agent in
    context (None: the installation).

    Without a model, the default from default_image_model() for the agent's
    workspace. Credentials are the workspace's key for the model's provider
    (provider_keys); where the environment applies, the provider's usual env var, as
    for agents, with two exceptions kept from before: a bare OpenAI name falls back
    to OPENAI_API_KEY_BACKUP, then to OpenRouter's endpoint with OPENROUTER_API_KEY;
    and Gemini takes GOOGLE_API_KEY, which LiteLLM's image call does not read on its
    own. Raises NoProviderKey for a workspace that may use neither.
    """
    name, credentials, _ = _resolve(model, context)
    return name, credentials


def _environment_credentials(name: str) -> Dict[str, Any]:
    """The credentials from the environment for an image model name."""
    kwargs: Dict[str, Any] = {}
    if "/" not in name and not os.getenv("OPENAI_API_KEY"):
        if os.getenv("OPENAI_API_KEY_BACKUP"):
            kwargs["api_key"] = os.getenv("OPENAI_API_KEY_BACKUP")
        elif os.getenv("OPENROUTER_API_KEY"):
            kwargs["api_key"] = os.getenv("OPENROUTER_API_KEY")
            kwargs["api_base"] = "https://openrouter.ai/api/v1"
    elif name.startswith("gemini/"):
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if key:
            kwargs["api_key"] = key
    return kwargs


def image_model_name(model: str) -> str:
    """The LiteLLM name of an image model as written in a config (nano-banana is an alias)."""
    name = model.strip()
    return _MODEL_ALIASES.get(name, name)


def image_tool_name(model: str) -> str:
    """The tool name an agent sees for an image model."""
    name = image_model_name(model)
    if name in _LEGACY_TOOL_NAMES:
        return _LEGACY_TOOL_NAMES[name]
    return "generate_image_" + (re.sub(r"[^A-Za-z0-9]+", "_", model).strip("_") or "default")


def _sniff_image(data: bytes) -> Tuple[str, str]:
    """(mime type, file extension) from the image's first bytes; WebP or PNG otherwise."""
    for signature, mime, ext in _MIME_SIGNATURES:
        if data.startswith(signature):
            return mime, ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return "image/png", "png"


def validate_image_generation_setup(context: Optional[ModelContext] = None) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Check that the default image model (see default_image_model) can be called, for
    the agent or project in context (None: the installation).

    Only looks for its provider's key; it makes no request, so a wrong key or an
    unknown model shows up on the first generation, not here.

    Returns:
        Tuple of (is_available, error_message, details)
    """
    from ..provider_keys import NoProviderKey, workspace_of_context
    context = context or ModelContext()
    default, source = default_image_model(workspace_of_context(context))
    try:
        model, kwargs = resolve_image_model(default, context)
    except NoProviderKey as e:
        return False, str(e), {"default_model": None, "source": source,
                               "provider": None, "missing_keys": []}
    details: Dict[str, Any] = {"default_model": model, "source": source,
                               "provider": None, "missing_keys": []}
    try:
        import litellm
        details["provider"] = litellm.get_llm_provider(model)[1]
        env = litellm.validate_environment(model=model)
    except Exception as e:
        return False, f"Unknown image model '{model}': {e}", details
    if "api_key" in kwargs:
        return True, "", details
    provider_keys = _IMAGE_PROVIDER_KEYS.get(details["provider"])
    if provider_keys:
        if any(os.getenv(k) for k in provider_keys):
            return True, "", details
        env = {"missing_keys": list(provider_keys)}
    elif env.get("keys_in_environment"):
        return True, "", details
    details["missing_keys"] = env.get("missing_keys") or []
    return False, (f"No API key for image model '{model}'. Set one of: "
                   f"{', '.join(details['missing_keys']) or 'the provider key'}"), details


def get_model_config(model: str, custom_config: dict = None) -> dict:
    """
    Request parameters for an image model: OpenAI's defaults for a bare OpenAI
    name, as before, then the agent's own (size, quality, n, style, ...).
    Parameters a provider does not take are dropped by LiteLLM.

    Args:
        model: The model name
        custom_config: Custom configuration parameters from database

    Returns:
        Dictionary of model-specific parameters
    """
    config: Dict[str, Any] = {}
    if "/" not in model:
        config = {"size": "1024x1024", "n": 1}
        if model == "dall-e-3":
            config["quality"] = "standard"
    config.update(_image_params(custom_config))
    return config


def _image_params(custom_config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The agent's own settings that are image parameters (_ALLOWED_PARAMS)."""
    custom_config = custom_config or {}
    ignored = sorted(k for k in custom_config if k != "model" and k not in _ALLOWED_PARAMS)
    if ignored:
        logger.warning("Ignoring image tool settings that are not image parameters: %s",
                       ", ".join(ignored))
    return {k: v for k, v in custom_config.items() if k in _ALLOWED_PARAMS}


def _image_private_network_allowed() -> bool:
    return os.getenv("IMAGE_ALLOW_PRIVATE_NETWORK", "false").lower() in ("true", "1", "yes")


async def _download_image(url: str) -> bytes:
    """The image at a URL a provider returned, refusing internal addresses.

    The URL comes back from the provider, so it is treated like any other outside
    input: http(s) only, no redirects, no private, loopback or link-local hosts
    (cloud metadata, the ADK server) unless IMAGE_ALLOW_PRIVATE_NETWORK is set for a
    local image model, and at most _MAX_IMAGE_BYTES. A data: URL is decoded here.
    """
    if url.startswith("data:"):
        return base64.b64decode(url.split(",", 1)[1])
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"the provider returned an image URL that is not http(s)")
    if not _image_private_network_allowed():
        infos = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, parsed.port or None)
        if any(is_internal_address(info[4][0]) for info in infos):
            raise ValueError(f"the provider returned an image URL on an internal address ({parsed.hostname})")
    import httpx
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > _MAX_IMAGE_BYTES:
                    raise ValueError("the image at the provider's URL is too large")
    return bytes(data)


async def generate_image(prompt: str, tool_context: ToolContext = None) -> dict:
    """
    Generate an image with the default model (Settings page, IMAGE_MODEL, else dall-e-3).

    Args:
        prompt: The text prompt to generate the image from.
        tool_context: Optional tool context for artifact management.

    Returns:
        A dictionary describing the saved image, or an error.
    """
    return await _generate_image_internal(prompt, tool_context, None, {})


async def _openrouter_image(model: str, prompt: str, params: Dict[str, Any],
                            credentials: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """(url, base64) of one image from an OpenRouter model.

    OpenRouter serves image models through chat completions, and answers with an
    image only when the request asks for one with modalities. LiteLLM's image
    call leaves modalities out, so the model replies in text alone; this calls
    chat completions with them instead.
    """
    import litellm
    from litellm.llms.openrouter.image_generation.transformation import OpenRouterImageGenerationConfig

    # size and quality become image_config's aspect_ratio and image_size, as LiteLLM maps them
    mapped = OpenRouterImageGenerationConfig().map_openai_params(
        {k: v for k, v in params.items() if k in ("size", "quality")}, {}, model, drop_params=True)
    image_config = dict(mapped.get("image_config") or {})
    if params.get("aspect_ratio"):
        image_config["aspect_ratio"] = params["aspect_ratio"]
    extra = {"extra_body": {"image_config": image_config}} if image_config else {}

    response = await litellm.acompletion(
        model=model, messages=[{"role": "user", "content": prompt}],
        modalities=["image", "text"], **extra, **credentials)
    message = response.choices[0].message
    for image in getattr(message, "images", None) or []:
        url = ((image or {}).get("image_url") or {}).get("url") if isinstance(image, dict) else None
        if url:
            return (None, url.split(",", 1)[1]) if url.startswith("data:") else (url, None)
    # A refusal or a question back arrives as text; say what it was
    said = " ".join(str(message.content or "").split())[:200]
    raise ValueError("the provider returned no image" + (f"; the model said: {said}" if said else ""))


async def _generate_image_internal(prompt: str, tool_context: ToolContext = None,
                                   model: Optional[str] = None, model_config: dict = None,
                                   context: Optional[ModelContext] = None,
                                   source_image: Optional[bytes] = None) -> dict:
    """
    Generate one image through LiteLLM, or edit source_image, and save it as an artifact.

    Args:
        prompt: The text prompt to generate the image from.
        tool_context: Optional tool context for artifact management.
        model: Any LiteLLM image model; None for the default.
        model_config: Request parameters from the agent's tool_config.
        context: The agent the image is for: its workspace's model and key.
        source_image: The image to change as the prompt says; None to generate one.

    Returns:
        A dictionary describing the saved image, or an error. Never the image
        bytes: they would flood the agent's context.
    """
    editing = source_image is not None
    try:
        import litellm
        from ..provider_keys import guarded, redacting

        model, credentials, guard = _resolve(model, context)
        # An edit keeps the size the model gives it, unless the agent names one
        params = _image_params(model_config) if editing else get_model_config(model, model_config)
        if editing and image_model_name(model).split("/")[-1] == "dall-e-3":
            # The built-in default; OpenAI's own refusal doesn't say what to do about it
            raise ValueError(f"image edit is not supported for {model}")
        if model.startswith("openrouter/") and not editing:
            with guarded(guard), redacting(credentials.get("api_key")):
                image_url, image_b64 = await _openrouter_image(model, prompt, params, credentials)
        else:
            with guarded(guard), redacting(credentials.get("api_key")):
                if editing:
                    response = await litellm.aimage_edit(
                        image=source_image, model=model, prompt=prompt, drop_params=True, **params, **credentials)
                else:
                    response = await litellm.aimage_generation(
                        model=model, prompt=prompt, drop_params=True, **params, **credentials)
            if not response.data:
                raise ValueError("the provider returned no image")
            image_data = response.data[0]
            image_url = getattr(image_data, 'url', None)
            image_b64 = getattr(image_data, 'b64_json', None)
            if not image_url and not image_b64:
                raise ValueError("the provider returned no image")

        # Outside the artifact block below: a URL refused by _download_image fails the
        # generation, rather than being handed to the agent as a successful image
        image_bytes = None
        if tool_context is not None:
            if image_b64:
                # Model returns base64 data directly (a data: URL from some providers)
                image_bytes = base64.b64decode(image_b64.split(",", 1)[1] if image_b64.startswith("data:") else image_b64)
            else:
                image_bytes = await _download_image(image_url)

        artifact_info = None
        try:
            if tool_context is not None:
                if image_bytes:
                    # EU AI Act Art. 50(2), from 2 December 2026: generated content
                    # must be machine-readably marked as such. Marked before the
                    # artifact is saved so every copy carries it. Only PNG can be
                    # marked; other formats are saved unmarked, with a warning.
                    marked_bytes = mark_png_as_ai_generated(
                        image_bytes, description=f"AI-generated image for prompt: {prompt}"[:300])
                    if not is_marked_as_ai_generated(marked_bytes):
                        logger.warning(
                            "Generated image could not be marked as AI-generated; "
                            "it is stored unmarked.")
                    image_bytes = marked_bytes
                    mime_type, extension = _sniff_image(image_bytes)

                    # Use ADK types.Part for artifact content
                    import google.genai.types as types
                    part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)

                    # Create a unique filename within the session namespace
                    timestamp = int(time.time())
                    filename = f"{'edited' if editing else 'generated'}_image_{timestamp}.{extension}"

                    # Save artifact via ToolContext (async)
                    saved_version = await tool_context.save_artifact(filename, part)

                    # Construct ADK artifact path and public URL
                    artifact_path = None
                    public_url = None
                    try:
                        app_name, user_id, session_id = _get_context_values(tool_context)
                        # ADK artifact path pattern
                        artifact_path = f"/apps/{app_name}/users/{user_id}/sessions/{session_id}/artifacts/{filename}/versions/{saved_version}"
                        # Public URL based on artifact service
                        public_url = _construct_public_url(app_name, user_id, session_id, filename, saved_version)
                        logger.debug(f"Generated ADK artifact path: {artifact_path}")
                        logger.debug(f"Generated public URL: {public_url}")
                    except Exception as url_err:
                        logger.warning(f"Could not generate artifact URLs: {url_err}")

                    # Best-effort downloadable hint for UI/super agent
                    artifact_info = {
                        "filename": filename,
                        "version": saved_version,
                        "mime_type": mime_type,
                        "artifact_path": artifact_path,
                        "public_url": public_url
                    }
        except Exception as artifact_err:
            # If artifact save fails, proceed with URL/base64 fallback
            logger.warning(f"Artifact save failed: {artifact_err}")

        result = {
            "prompt": prompt,
            "artifact": artifact_info,
            "model": model,
            "success": True,
            "status": "COMPLETE",
            "note": f"Image {'editing' if editing else 'generation'} is DONE. Do NOT call this tool again for the same request. Present the result to the user."
        }

        # Add appropriate image data based on what's available
        # NEVER include base64 data - it breaks context length
        if artifact_info and artifact_info.get("public_url"):
            result["url"] = artifact_info["public_url"]
            result["image_access"] = f"Image saved as artifact. View at: {artifact_info['public_url']}"
        elif artifact_info:
            result["image_access"] = f"Image generated and saved as artifact: {artifact_info['filename']} (version {artifact_info.get('version', 0)})"
        elif image_url:
            result["url"] = image_url
            result["image_access"] = f"View the generated image at: {image_url}"
        else:
            result["image_access"] = "Image generated successfully but could not be saved as artifact"

        return result

    except Exception as e:
        # The agent (and so the chat) gets the first line only; LiteLLM's messages
        # can carry tracebacks and server paths, which stay in the log.
        first_line = (str(e).strip().splitlines() or [type(e).__name__])[0][:300]
        action = "editing" if editing else "generation"
        error_msg = f"Image {action} failed: {first_line}"
        logger.error(f"Image {action} error for model {model}: {e}")

        # Determine error type for better handling
        error_type = "unknown_error"
        error_str = str(e).lower()

        if "image edit is not supported" in error_str:
            error_type = "editing_not_supported"
            error_msg = (f"Image editing failed: the model {model} can't edit images. An administrator can choose "
                         "one that can in the agent's Image Editing tool, such as gpt-image-1 or "
                         "gemini/gemini-3.1-flash-lite-image.")
        elif "api key" in error_str or "api_key" in error_str or "authentication" in error_str \
                or "unauthorized" in error_str:
            error_type = "authentication_error"
        elif "rate" in error_str or "limit" in error_str or "quota" in error_str:
            error_type = "rate_limit_error"
        elif "provider not provided" in error_str or "not found" in error_str \
                or ("model" in error_str and "not" in error_str):
            error_type = "model_not_found_error"
        elif "invalid" in error_str or "bad" in error_str or "badrequest" in error_str:
            error_type = "invalid_request_error"

        return {
            "error": error_msg,
            "prompt": prompt,
            "error_type": error_type,
            "model": model,
            "success": False
        }


def create_image_tools_from_config(config: Dict[str, Any]) -> list:
    """
    Create image generation tools based on agent configuration.

    ``tool_config.image_tools`` is ``true`` for the default model, or
    ``{"model": "...", ...}`` with any LiteLLM image model and its request
    parameters.

    Args:
        config: Agent configuration dictionary

    Returns:
        List of image generation tools
    """
    tools = []

    tool_config = config.get('tool_config')
    if not tool_config:
        return tools
    try:
        import json
        tool_config_dict = json.loads(tool_config)
    except json.JSONDecodeError:
        logger.warning(f"Invalid JSON in tool_config for agent {config.get('name', 'unknown')}")
        return tools

    image_tools_config = tool_config_dict.get('image_tools')
    # The agent's workspace picks the default model and the key
    context = model_context_of(config)
    if isinstance(image_tools_config, bool) and image_tools_config:
        async def generate_image(prompt: str, tool_context: ToolContext = None) -> dict:
            """
            Generate an image with the default model (the workspace's, the Settings page,
            IMAGE_MODEL, else dall-e-3).

            Args:
                prompt: The text prompt to generate the image from.
                tool_context: Optional tool context for artifact management.

            Returns:
                A dictionary describing the saved image, or an error.
            """
            return await _generate_image_internal(prompt, tool_context, None, {}, context)
        tools.append(generate_image)
        logger.info(f"Created image generation tool with default model for agent {config.get('name', 'unknown')}")
    elif isinstance(image_tools_config, dict):
        model = (image_tools_config.get('model') or '').strip() or None
        model_config = {k: v for k, v in image_tools_config.items() if k != 'model'}

        def create_model_specific_tool(model_name: Optional[str], config_params: dict):
            async def model_specific_generate_image(prompt: str, tool_context: ToolContext = None) -> dict:
                """
                Generate an image from a text prompt and save it as an artifact.

                Args:
                    prompt: What the image should show.

                Returns:
                    Where the image was saved, or an error.
                """
                return await _generate_image_internal(prompt, tool_context, model_name, config_params,
                                                      context)
            return model_specific_generate_image

        model_tool = create_model_specific_tool(model, model_config)
        model_tool.__name__ = image_tool_name(model) if model else "generate_image"
        tools.append(model_tool)
        logger.info(f"Created image generation tool {model_tool.__name__} "
                    f"(model={model or 'default'!r}) for agent {config.get('name', 'unknown')}")

    return tools


def _last_attached_image(tool_context: Any) -> Optional[bytes]:
    """The image the person attached last in this conversation, on either runtime."""
    if hasattr(type(tool_context), "last_attached_image"):  # LangGraph's MateToolContext
        return tool_context.last_attached_image()
    invocation = getattr(tool_context, "_invocation_context", None)
    session = getattr(invocation, "session", None)
    for event in reversed(getattr(session, "events", None) or []):
        if getattr(event, "author", None) != "user":
            continue
        for part in reversed(getattr(getattr(event, "content", None), "parts", None) or []):
            inline = getattr(part, "inline_data", None)
            if inline and inline.data and (inline.mime_type or "").startswith("image/"):
                return inline.data
    return None


def _download_image_to_edit(url: str) -> bytes:
    """The image at a URL the agent was given. Whoever talks to the agent can choose it, so
    it is stricter than _download_image: never an internal address, whatever
    IMAGE_ALLOW_PRIVATE_NETWORK says, and the address checked is the one connected to
    (outbound.pinned_http_client). A data: URL is decoded here. Blocking."""
    if url.startswith("data:"):
        return base64.b64decode(url.split(",", 1)[-1])
    if urlparse(url).scheme not in ("http", "https"):
        raise ValueError("the image URL is not http(s)")
    from ..outbound import pinned_http_client
    with pinned_http_client(allow_internal=False, timeout=30) as client, client.stream("GET", url) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > _MAX_IMAGE_BYTES:
                break  # _image_to_edit refuses it
    return bytes(data)


async def _image_to_edit(image_url: str, tool_context: Any) -> bytes:
    """The image an edit starts from: the one at the URL, else the one saved in this
    conversation under that name (an image the agent made), else the one attached last.
    Raises ValueError when there is none."""
    image_url = (image_url or "").strip()
    data = None
    if re.match(r"[a-z][a-z0-9+.-]*:", image_url, re.IGNORECASE) and not image_url.startswith("user:"):
        data = await asyncio.to_thread(_download_image_to_edit, image_url)
    elif tool_context is not None:
        if image_url:
            # The name, or the artifact_path generate_image answers with
            in_path = re.search(r"/artifacts/([^/]+)", image_url)
            part = await tool_context.load_artifact(in_path.group(1) if in_path else image_url)
            data = part.inline_data.data if part and part.inline_data else None
        data = data or await asyncio.to_thread(_last_attached_image, tool_context)
    if not data:
        raise ValueError("there is no image to edit: attach one, or give its http(s) URL")
    if len(data) > _MAX_IMAGE_BYTES:
        raise ValueError("the image to edit is too large")
    if not (data.startswith(tuple(s for s, _, _ in _MIME_SIGNATURES))
            or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")):
        raise ValueError("what was given to edit is not a PNG, JPEG, GIF or WebP image")
    return data


def create_image_editing_tools_from_config(config: Dict[str, Any]) -> list:
    """
    Create the image editing tool based on agent configuration.

    ``tool_config.image_editing`` is ``true`` for the default image model, or
    ``{"model": "...", ...}`` with a LiteLLM model that edits images and its request
    parameters.

    Args:
        config: Agent configuration dictionary

    Returns:
        List with edit_image, or an empty one
    """
    import json
    try:
        settings_of_tool = json.loads(config.get("tool_config") or "{}").get("image_editing")
    except json.JSONDecodeError:
        logger.warning(f"Invalid JSON in tool_config for agent {config.get('name', 'unknown')}")
        return []
    if not (settings_of_tool is True or isinstance(settings_of_tool, dict)):
        return []
    model_config = dict(settings_of_tool) if isinstance(settings_of_tool, dict) else {}
    model = (model_config.pop("model", None) or "").strip() or None
    context = model_context_of(config)

    async def edit_image(prompt: str, image_url: str = "", tool_context: ToolContext = None) -> dict:
        """
        Change an existing image as described, and save the result as a new artifact.

        Args:
            prompt: What to change, for example "make the background white".
            image_url: The image to change: its http(s) URL, or the filename of an image
                saved in this conversation (from generate_image or an earlier edit_image).
                Leave empty for the image the user attached last.

        Returns:
            Where the edited image was saved, or an error.
        """
        try:
            source = await _image_to_edit(image_url, tool_context)
        except Exception as e:
            logger.warning("No image to edit for agent %s: %s", config.get("name", "unknown"), e)
            first_line = (str(e).strip().splitlines() or [type(e).__name__])[0][:300]
            return {"error": f"Image editing failed: {first_line}", "prompt": prompt,
                    "error_type": "source_image_error", "success": False}
        return await _generate_image_internal(prompt, tool_context, model, model_config, context, source)

    return [edit_image]


# Specific model wrapper functions for MCP integration
async def generate_image_gpt_image_1(prompt: str, tool_context: ToolContext = None, size: str = "1024x1024", n: int = 1) -> dict:
    """
    Generate image using GPT Image 1 model.

    Args:
        prompt: The text prompt to generate the image from.
        tool_context: Optional tool context for artifact management.
        size: Image size (1024x1024, 1024x1536, 1536x1024, auto)
        n: Number of images to generate

    Returns:
        A dictionary containing the prompt and image data or error message.
    """
    return await _generate_image_internal(prompt, tool_context, "gpt-image-1", {"size": size, "n": n})


async def generate_image_dall_e_3(prompt: str, tool_context: ToolContext = None, size: str = "1024x1024", quality: str = "standard", n: int = 1) -> dict:
    """
    Generate image using DALL-E 3 model.

    Args:
        prompt: The text prompt to generate the image from.
        tool_context: Optional tool context for artifact management.
        size: Image size (1024x1024, 1792x1024, 1024x1792)
        quality: Image quality (standard, hd)
        n: Number of images to generate

    Returns:
        A dictionary containing the prompt and image data or error message.
    """
    return await _generate_image_internal(
        prompt, tool_context, "dall-e-3", {"size": size, "quality": quality, "n": n})


async def generate_image_nano_banana(prompt: str, tool_context: ToolContext = None, asset_name: str = "generated_image", model_config: Optional[Dict[str, Any]] = None) -> dict:
    """
    Generate image using Nano Banana (Gemini 3.1 Flash Lite Image), through OpenRouter
    unless model_config names another model.

    Args:
        prompt: The text prompt to generate the image from.
        tool_context: Optional tool context for artifact management.
        asset_name: Kept for callers of the old signature; unused.
        model_config: Optional {"model": ..., other request parameters}.

    Returns:
        A dictionary containing the prompt and image data or error message.
    """
    model_config = dict(model_config or {})
    model = model_config.pop("model", None) or "nano-banana"
    if model.startswith("google/"):
        model = f"openrouter/{model}"  # this path always sent google/... names to OpenRouter
    return await _generate_image_internal(prompt, tool_context, model, model_config)


# ---------------------------------------------------------------------------
# Image Data Extraction (Vision)
# ---------------------------------------------------------------------------

async def extract_data_from_image(
    image_url: str,
    extraction_prompt: str = "Extract all data from this image. If there is text, perform OCR. If there are tables, return them in markdown table format. If there are charts, describe the data points. Return the extracted information in a well-structured format.",
    tool_context: ToolContext = None,
) -> dict:
    """
    Extract structured data from an image using a vision-capable LLM.

    Args:
        image_url: Public URL of the image to analyze.
        extraction_prompt: Instructions on what to extract from the image.
        tool_context: Optional tool context (unused but required by ADK).

    Returns:
        A dictionary containing the extracted data or an error message.
    """
    return await _extract_data_from_image_internal(
        image_url, extraction_prompt, tool_context, "google/gemini-3.5-flash-lite"
    )


def _extract_inline_image_from_context(tool_context) -> str | None:
    """Try to extract a base64 data URI from the user message in the tool context.

    When the LLM can't see the image (e.g. Ollama) and hallucinates a URL,
    this function grabs the actual inline image data from the conversation.

    Returns:
        A ``data:<mime>;base64,...`` string, or None if not found.
    """
    try:
        invocation_ctx = getattr(tool_context, "_invocation_context", None)
        if invocation_ctx is None:
            return None
        user_content = getattr(invocation_ctx, "user_content", None)
        if user_content is None or not user_content.parts:
            return None

        import base64 as _b64

        for part in user_content.parts:
            inline = getattr(part, "inline_data", None)
            if inline is None:
                continue
            mime = getattr(inline, "mime_type", None) or ""
            data = getattr(inline, "data", None)
            if data and mime.startswith("image/"):
                if isinstance(data, bytes):
                    b64_str = _b64.b64encode(data).decode("utf-8")
                elif isinstance(data, str):
                    b64_str = data
                else:
                    continue
                logger.info(
                    f"Extracted inline image from user context ({mime}, "
                    f"{len(b64_str)} chars base64)"
                )
                return f"data:{mime};base64,{b64_str}"
    except Exception as exc:
        logger.debug(f"Could not extract inline image from context: {exc}")
    return None


class _NoVisionKey(Exception):
    """No key the vision call may use; the message says which is missing."""


_VISION_PREFIXES = {"ollama_chat": "ollama", "ollama": "ollama", "openrouter": "openrouter", "openai": "openai"}


def _vision_endpoint(model: str, context: ModelContext) -> Tuple[str, Optional[str], str, str, Optional[int]]:
    """(api_key, base_url, model name sent, provider, workspace to guard the call for)
    for the vision call.

    The key is looked up as for any model call (provider_keys): the agent's workspace's
    key for the provider, else the environment where the workspace may use it. A name
    without a known prefix goes to OpenRouter, else OpenAI, as before workspaces.
    Raises _NoVisionKey.
    """
    from ..provider_keys import NoProviderKey, litellm_credentials
    prefix = model.split("/", 1)[0] if "/" in model else ""
    if prefix in _VISION_PREFIXES:
        candidates = [_VISION_PREFIXES[prefix]]
        api_model = model.split("/", 1)[1]
    else:
        candidates = ["openrouter", "openai"]
        api_model = model

    refused: Optional[NoProviderKey] = None
    for provider in candidates:
        try:
            credentials, guard = litellm_credentials(context, f"{provider}/{api_model}")
        except NoProviderKey as e:
            refused = refused or e
            continue
        if not credentials:
            continue  # the environment applies
        base_url = credentials["api_base"]
        if provider == "ollama" and not base_url.rstrip("/").endswith("/v1"):
            base_url = base_url.rstrip("/") + "/v1"
        return credentials["api_key"], base_url, api_model, provider, guard
    if refused is not None:
        # No workspace key, and the platform's keys aren't the workspace's to use
        raise _NoVisionKey(str(refused))

    # The environment: the default workspace, and those allowed the platform's keys
    if candidates == ["ollama"]:
        return "ollama", f"{os.getenv('OLLAMA_HOST', 'http://localhost:11434')}/v1", api_model, "ollama", None
    if candidates == ["openrouter"]:
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            raise _NoVisionKey("OPENROUTER_API_KEY not configured.")
        return api_key, os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"), api_model, "openrouter", None
    if candidates == ["openai"]:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise _NoVisionKey("OPENAI_API_KEY not configured.")
        return api_key, None, api_model, "openai", None
    # No recognized prefix: OpenRouter first, then OpenAI
    openrouter_api_key = os.getenv("OPENROUTER_API_KEY")
    api_key = openrouter_api_key or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise _NoVisionKey("API key not configured. Please set OPENROUTER_API_KEY or OPENAI_API_KEY.")
    if openrouter_api_key:
        return api_key, "https://openrouter.ai/api/v1", api_model, "openrouter", None
    return api_key, None, api_model, "openai", None


def _download_guard(context: ModelContext) -> Optional[int]:
    """The workspace to guard a download the server makes for this agent (None: none),
    as outbound_refusal decides: the default workspace and OUTBOUND_ALLOW_PRIVATE_NETWORK
    are not guarded. A workspace the database can't name is guarded."""
    from ..outbound import private_network_allowed, workspace_of_run
    from ..models import DEFAULT_WORKSPACE_ID
    if private_network_allowed():
        return None
    workspace_id = workspace_of_run(context.agent_name, context.project_id)
    if workspace_id == DEFAULT_WORKSPACE_ID:
        return None
    return workspace_id if workspace_id is not None else -1


async def _extract_data_from_image_internal(
    image_url: str,
    extraction_prompt: str,
    tool_context: ToolContext = None,
    model: str = "google/gemini-3.5-flash-lite",
    context: Optional[ModelContext] = None,
) -> dict:
    """
    Internal implementation for image data extraction using a vision model.

    Supports multiple providers via model name prefix:
    - ``ollama_chat/model`` or ``ollama/model`` → Ollama
    - ``openrouter/model`` → OpenRouter
    - ``openai/model`` → OpenAI
    - No prefix (e.g. ``google/gemini-3.5-flash-lite``) → OpenRouter, else OpenAI

    The key is the agent's workspace's for that provider, else the environment's
    (OLLAMA_HOST, OPENROUTER_API_KEY, OPENAI_API_KEY) where the workspace may use the
    platform's keys (_vision_endpoint).

    If the image_url is empty or invalid and a tool_context is available,
    the function will attempt to extract the image from the user's uploaded
    inline data in the conversation context.

    Args:
        image_url: Public URL of the image to analyze.
        extraction_prompt: Instructions on what to extract.
        tool_context: Optional tool context.
        model: The vision model to use. Prefix determines routing.
        context: The agent the call is for: its workspace's key. None for the
            installation.

    Returns:
        A dictionary containing the extracted data or an error message.
    """
    try:
        if OpenAI is None:
            return {
                "error": "OpenAI package not installed. Please install it with: pip install openai",
                "image_url": image_url,
                "error_type": "missing_dependency",
                "success": False,
            }

        # Fallback: if image_url is empty/invalid, try to get it from context
        is_valid_url = image_url and (
            image_url.startswith("http://")
            or image_url.startswith("https://")
            or image_url.startswith("data:")
        )
        if not is_valid_url and tool_context:
            context_image = _extract_inline_image_from_context(tool_context)
            if context_image:
                logger.info("Using inline image from user context (model could not see the image directly)")
                image_url = context_image
            else:
                return {
                    "error": "No valid image URL provided and no image found in conversation context. "
                             "Please upload an image or provide a valid http/https URL.",
                    "image_url": image_url or "",
                    "error_type": "missing_image",
                    "success": False,
                }

        try:
            api_key, base_url, api_model, provider, guard = _vision_endpoint(model, context or ModelContext())
        except _NoVisionKey as missing:
            return {
                "error": str(missing),
                "image_url": image_url,
                "error_type": "missing_api_key",
                "success": False,
            }
        if provider == "ollama":
            logger.info(f"Image extraction using Ollama model '{api_model}' at {base_url}")

        client = OpenAI(api_key=api_key, base_url=base_url)

        # For Ollama, convert image URL to base64 data URI (Ollama doesn't support URLs)
        effective_image_url = image_url
        if provider == "ollama" and not image_url.startswith("data:"):
            try:
                import base64
                import httpx
                from ..provider_keys import guarded
                dl_headers = {
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                }
                logger.info(f"Downloading image for Ollama base64 encoding: {image_url[:100]}...")
                # The server fetches this URL itself: outside the default workspace, no
                # internal address and no redirect, as for the workspace's other requests
                with guarded(_download_guard(context or ModelContext())):
                    async with httpx.AsyncClient(follow_redirects=True) as ac:
                        resp = await ac.get(image_url, timeout=30, headers=dl_headers)
                        # Retry once on 429 rate limit
                        if resp.status_code == 429:
                            retry_after = int(resp.headers.get("Retry-After", "2"))
                            logger.warning(f"Rate limited (429), retrying after {retry_after}s...")
                            await asyncio.sleep(min(retry_after, 5))
                            resp = await ac.get(image_url, timeout=30, headers=dl_headers)
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "image/png").split(";")[0].strip()
                b64_data = base64.b64encode(resp.content).decode("utf-8")
                effective_image_url = f"data:{content_type};base64,{b64_data}"
                logger.info(f"Image converted to base64 ({len(resp.content)} bytes, {content_type})")
            except Exception as dl_err:
                return {
                    "error": f"Failed to download image for Ollama base64 encoding: {str(dl_err)}",
                    "image_url": image_url,
                    "error_type": "image_download_error",
                    "model": model,
                    "success": False,
                }

        # Build message content with image + text
        content_parts = [
            {"type": "image_url", "image_url": {"url": effective_image_url}},
            {"type": "text", "text": extraction_prompt},
        ]

        # Sync SDK call — run in a worker thread to keep the event loop free. A
        # workspace's own endpoint is guarded, and its key masked in an error.
        from ..provider_keys import guarded, redacting
        with guarded(guard), redacting(api_key):
            response = await asyncio.to_thread(
                client.chat.completions.create,
                model=api_model,
                messages=[
                    {
                        "role": "user",
                        "content": content_parts,
                    }
                ],
                max_tokens=4096,
            )

        extracted_text = response.choices[0].message.content or ""

        # Token usage info
        usage_info = None
        if hasattr(response, "usage") and response.usage:
            usage_info = {
                "prompt_tokens": getattr(response.usage, "prompt_tokens", 0),
                "completion_tokens": getattr(response.usage, "completion_tokens", 0),
                "total_tokens": getattr(response.usage, "total_tokens", 0),
            }

        return {
            "extracted_data": extracted_text,
            "image_url": image_url,
            "extraction_prompt": extraction_prompt,
            "model": model,
            "provider": provider or "auto",
            "usage": usage_info,
            "success": True,
        }

    except Exception as e:
        error_msg = f"Image data extraction failed: {str(e)}"
        logger.error(f"Image data extraction error for model {model}: {error_msg}")

        error_type = "unknown_error"
        error_str = str(e).lower()
        if "authentication" in error_str or "unauthorized" in error_str:
            error_type = "authentication_error"
        elif "rate" in error_str or "limit" in error_str or "quota" in error_str:
            error_type = "rate_limit_error"
        elif "invalid" in error_str or "bad" in error_str:
            error_type = "invalid_request_error"
        elif "not found" in error_str:
            error_type = "model_not_found_error"
        elif "connection" in error_str or "refused" in error_str:
            error_type = "connection_error"

        return {
            "error": error_msg,
            "image_url": image_url,
            "error_type": error_type,
            "model": model,
            "success": False,
        }


def create_image_data_extraction_tools_from_config(config: Dict[str, Any]) -> list:
    """
    Create image data extraction tools based on agent configuration.

    Reads ``tool_config.image_data_extraction`` which can be:
    - ``true``  → use default model (google/gemini-3.5-flash-lite)
    - ``{"model": "..."}`` → use specified model

    Args:
        config: Agent configuration dictionary.

    Returns:
        List of image data extraction tools.
    """
    tools = []

    tool_config = config.get("tool_config")
    if not tool_config:
        return tools

    try:
        import json as _json
        tool_config_dict = _json.loads(tool_config)

        ide_config = tool_config_dict.get("image_data_extraction")
        if not ide_config:
            return tools

        # The agent's workspace picks the key
        context = model_context_of(config)

        def create_configured_tool(model_name: str):
            async def configured_extract_data_from_image(
                image_url: str,
                extraction_prompt: str = "Extract all data from this image. If there is text, perform OCR. If there are tables, return them in markdown table format. If there are charts, describe the data points. Return the extracted information in a well-structured format.",
                tool_context: ToolContext = None,
            ) -> dict:
                return await _extract_data_from_image_internal(
                    image_url, extraction_prompt, tool_context, model_name, context
                )
            configured_extract_data_from_image.__doc__ = extract_data_from_image.__doc__
            configured_extract_data_from_image.__name__ = "extract_data_from_image"
            return configured_extract_data_from_image

        if isinstance(ide_config, bool) and ide_config:
            tools.append(create_configured_tool("google/gemini-3.5-flash-lite"))
            logger.info(
                f"Created image data extraction tool with default model for agent "
                f"{config.get('name', 'unknown')}"
            )
        elif isinstance(ide_config, dict):
            model = ide_config.get("model", "google/gemini-3.5-flash-lite")
            tool = create_configured_tool(model)
            tools.append(tool)
            logger.info(
                f"Created image data extraction tool with model='{model}' for agent "
                f"{config.get('name', 'unknown')}"
            )

    except Exception:
        logger.warning(
            f"Invalid tool_config for image data extraction in agent "
            f"{config.get('name', 'unknown')}"
        )

    return tools