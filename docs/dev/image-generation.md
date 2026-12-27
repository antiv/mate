---
title: "Image generation"
summary: How the image tools pick a model, which keys they need, how an image is edited, and where images are stored.
audience: dev
order: 230
covers:
  - shared/utils/tools/image_tools.py
  - shared/utils/mcp/image_mcp_server.py
---

# Image generation

The image tool generates through LiteLLM's `aimage_generation`, so it can use any
image model LiteLLM supports. Examples are OpenAI (GPT Image, DALL-E), Azure, OpenRouter, Gemini
(Imagen and Gemini Flash Image), Vertex AI, Bedrock, Black Forest Labs (FLUX),
fal.ai, Recraft, Stability, xAI and Dashscope. The model is named the way agent models are,
`provider/model`.

OpenRouter models (`openrouter/...`) are the exception. OpenRouter serves image
models through chat completions and returns an image only when the request asks
for one with `modalities: ["image", "text"]`. LiteLLM's `aimage_generation` for
OpenRouter leaves `modalities` out, so the model answers in text and no image
comes back. The tool therefore calls `litellm.acompletion` with `modalities` for
these models (`_openrouter_image`) and takes the image from the message's
`images`. `size` and `quality` become OpenRouter's `image_config`
(`aspect_ratio`, `image_size`) as LiteLLM maps them, and `aspect_ratio` passes
through. If the model still answers without an image, for example because it
refused the prompt, the error includes the start of what it said.

## Turning it on for an agent

In the agent form, tick **Image Tools** and type a model in **Image Model**. The field
suggests common ones. This is stored in `tool_config`:

```json
{"image_tools": true}
{"image_tools": {"model": "black_forest_labs/flux-pro-1.1"}}
{"image_tools": {"model": "gpt-image-1", "size": "1536x1024", "quality": "high"}}
```

- `true`, or an empty model, uses the default: the agent's workspace's own
  (`workspace_settings` row `image_model`, set on **Models and keys**,
  `server/workspace_model_routes.py`), else the model set on the dashboard's
  [Settings](../user/settings.md) page (`system_settings` row `image_model`), else
  `IMAGE_MODEL`, else `dall-e-3`. It is read on every generation, so a change applies
  without a restart; `default_image_model(workspace_id)` returns it with its source
  (`workspace`, `dashboard`, `IMAGE_MODEL` or `default`).
- Only these other keys are passed on, as request parameters: `size`, `quality`, `n`,
  `style`, `response_format`, `aspect_ratio`, `seed`, `negative_prompt`,
  `output_format`, `background`, `output_compression`, `moderation`
  (`_ALLOWED_PARAMS`). LiteLLM drops the ones a provider does not take
  (`drop_params`). Anything else is ignored with a warning in the log.
- That is an allowlist because LiteLLM takes hundreds of keyword arguments that
  change where a call goes or what it runs: `api_base`, `mock_response` (a URL it
  returns as the image), logging callbacks and their hosts, cloud endpoints,
  `ssl_verify`. An agent can write `tool_config` through `update_agent` when a chat
  steers it, so where the request goes and with which key is set only by the
  workspace's provider key or the server's environment (`AZURE_API_BASE`,
  `OPENAI_API_BASE`, ...).
- A bare name (`dall-e-3`, `gpt-image-1`) is an OpenAI model, with `size: 1024x1024`
  and `n: 1` as defaults (plus `quality: standard` for DALL-E 3), as before.
- `nano-banana`, the value older agent forms saved, means
  `openrouter/google/gemini-3.1-flash-lite-image`.

The agent sees one tool. It is `generate_image` for the default model, and
otherwise `generate_image_<model>`, with every run of other characters replaced by
`_` (for example `generate_image_gpt_image_1`). Gemini 3.1 Flash Lite Image through
OpenRouter keeps its old name, `generate_image_nano_banana`, so instructions that
name it still work. The tool takes only the prompt.

## Keys

The tool is built for its agent (`model_context_of(config)`), and its key follows
the agent's workspace, as an agent's model does
([Agent runtime](agent-runtime.md#which-key-a-model-call-uses)): the workspace's key
for the model's provider, else the environment where the workspace may use it, else
the generation fails with "This workspace has no key for ...". A bare name is
placed by LiteLLM (`dall-e-3` is `openai`). With a workspace key, nothing below
applies.

Where the environment applies, each provider reads its usual variable, as for agents:
`OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `BFL_API_KEY`, `STABILITY_API_KEY`,
`XAI_API_KEY`, the AWS and Vertex credentials, and so on. Two cases differ:

- **Gemini models** (`gemini/...`) take `GEMINI_API_KEY`, else `GOOGLE_API_KEY`.
  LiteLLM's image call reads only the first, and MATE's agents use the second.
- **Bare OpenAI names without `OPENAI_API_KEY`** fall back to
  `OPENAI_API_KEY_BACKUP`. Failing that, they use OpenRouter's endpoint with
  `OPENROUTER_API_KEY`, as the tool did before LiteLLM.

`validate_image_generation_setup(context)` reports whether the default model has a
key, for an agent or project (none: the installation), without making a request; the
Settings page shows the installation's. A wrong
key, or a model the provider does not have, shows up on the first generation as an
`error_type` of `authentication_error` or `model_not_found_error`.

## What happens to the image

1. The provider returns base64 or a URL. A URL is downloaded only over http(s),
   without following redirects, at most 25 MB, and not from a private, loopback or
   link-local address (cloud metadata, the ADK server on 127.0.0.1) unless
   `IMAGE_ALLOW_PRIVATE_NETWORK=true`, which a local image model returning
   `localhost` URLs needs. A refused URL fails the generation.
2. A PNG, JPEG or WebP is marked as AI-generated (EU AI Act Art. 50(2), see
   [EU AI Act](../user/eu-ai-act.md)) by `content_marking.mark_as_ai_generated`, without decoding it.
   Other formats are saved unmarked, with a warning.
3. It is saved as a session artifact named `generated_image_<timestamp>.<ext>`, with
   the MIME type and extension read from the image's first bytes (PNG, JPEG, GIF,
   WebP).
4. The tool returns the artifact's name, version and path, and a public URL when the
   artifact service has one (S3 or Supabase). The image bytes never go back to the
   model, because they would fill its context.

## Editing an image

`tool_config.image_editing` gives the agent `edit_image(prompt, image_url="")`
(`create_image_editing_tools_from_config`). Its value is `true`, or an object with a
`model` and the same request parameters as `image_tools`. The model, the default and
the key are chosen as for generation, the two tools apart: an agent may generate with one
model and edit with another.

**The image it starts from** (`_image_to_edit`):

1. With a URL, the image there. Whoever talks to the agent can choose the URL, so the
   download is stricter than for a provider's: never an internal address, whatever
   `IMAGE_ALLOW_PRIVATE_NETWORK` says, no redirects, at most 25 MB, and it connects to the
   address it checked (`outbound.pinned_http_client`, which ignores the environment's
   proxies).
2. With a name, the artifact of this session saved under it, so an agent can edit what
   `generate_image` or an earlier `edit_image` made. The `artifact_path` those tools answer
   with works too.
3. With neither, or a name that isn't saved, the image the person attached last in the
   conversation: from the session's events on ADK, from `lg_events` on LangGraph
   (`MateToolContext.last_attached_image`).

Anything but a PNG, JPEG, GIF or WebP is refused before the provider is called
(`error_type` `source_image_error`).

**The call** is `litellm.aimage_edit`, for OpenRouter's models as well: unlike
`aimage_generation`, it asks them for an image. No `size` is added for a bare OpenAI name,
so the model keeps its own default. The result is marked, saved as
`edited_image_<timestamp>.<ext>` and returned as a generated image is.

**A model that can't edit** gives `error_type` `editing_not_supported` and names ones that
can. That is LiteLLM's refusal for a provider it has no edit call for, and MATE's own for
`dall-e-3`, the built-in default. For another model of a provider that has the call, the
answer is the provider's error.

## MCP server

`/images/mcp` exposes three fixed tools for MCP clients:
- `generate_image_gpt_image_1`
- `generate_image_dall_e_3`
- `generate_image_nano_banana`

All three use the same path as the agent tool. Every route but
`/images/mcp/health` needs a caller (dashboard session, bearer token, personal
access token or basic auth) in a workspace with the `server_credentials` platform
feature, or a platform administrator, since the tools spend the server's provider
keys (`mcp_auth.require_image_user`). Callers choose the prompt and a few image parameters, never the model or
other request parameters: the `model_config` argument the Nano Banana tool used to
take is ignored. The health check answers without login and says only whether the
server is up, not which model or keys are set.

## Not covered yet

- The vision tool, `image_data_extraction`, still has its own provider routing at
  the end of `image_tools.py`, through the OpenAI SDK rather than LiteLLM. Its key is
  looked up as for any model call (`_vision_endpoint`, see
  [Agent runtime](agent-runtime.md)).
