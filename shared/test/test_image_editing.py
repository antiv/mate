#!/usr/bin/env python3
"""
Unit tests for edit_image (tool_config.image_editing, #373): LiteLLM's image edit on an
image from a URL, from the chat, or saved in the conversation.
"""

import asyncio
import base64
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from shared.utils.tools import image_tools as it
from shared.utils.tools.tool_factory import ToolFactory

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
RESULT = SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(PNG).decode(), url=None)])


def _message(author="user", *images):
    parts = [SimpleNamespace(inline_data=None)]
    parts += [SimpleNamespace(inline_data=SimpleNamespace(mime_type="image/png", data=i)) for i in images]
    return SimpleNamespace(author=author, content=SimpleNamespace(parts=parts))


class _Context:
    """An ADK tool context with these events and saved images."""

    def __init__(self, events=(), saved=None):
        self._invocation_context = SimpleNamespace(session=SimpleNamespace(events=list(events)))
        self.saved = saved or {}
        self.save_artifact = AsyncMock(return_value=0)

    async def load_artifact(self, filename):
        data = self.saved.get(filename)
        return SimpleNamespace(inline_data=SimpleNamespace(data=data)) if data else None


class TestImageEditing(unittest.TestCase):

    def setUp(self):
        for p in (patch("shared.utils.system_settings.get_setting", return_value=None),
                  patch.object(it, "_get_context_values", return_value=("app", "u", "s")),
                  patch.dict(os.environ, {"OPENAI_API_KEY": "sk"}, clear=False)):
            p.start()
            self.addCleanup(p.stop)

    def _edit(self, context=None, image_url="", setting=None, response=RESULT, prompt="make it blue"):
        config = {"name": "a", "tool_config": json.dumps(
            {"image_editing": setting or {"model": "gpt-image-1"}})}
        [tool] = it.create_image_editing_tools_from_config(config)
        self.call = AsyncMock(return_value=response)
        with patch("litellm.aimage_edit", self.call):
            return asyncio.run(tool(prompt, image_url, tool_context=context))

    def _sent(self):
        return self.call.call_args.kwargs["image"]

    # ── turning it on ──

    def test_the_factory_makes_it_only_when_it_is_on(self):
        for value, names in ((True, ["edit_image"]), ({"model": "gpt-image-1"}, ["edit_image"]), ({}, ["edit_image"]),
                             (False, []), (None, []), ("yes", [])):
            tools = ToolFactory().create_tools({"name": "a", "tool_config": json.dumps({"image_editing": value})})
            self.assertEqual([t.__name__ for t in tools], names, value)

    # ── the image it starts from ──

    def test_the_image_attached_last(self):
        first, last = PNG + b"1", PNG + b"2"
        context = _Context([_message("user", first), _message("user", last),
                            _message("agent", PNG + b"3"), _message("user")])
        self.assertTrue(self._edit(context)["success"])
        self.assertEqual(self._sent(), last)

    def test_an_image_the_agent_made(self):
        context = _Context([_message("user", PNG)], {"generated_image_1.jpg": JPEG})
        for given in ("generated_image_1.jpg",
                      "/apps/app/users/u/sessions/s/artifacts/generated_image_1.jpg/versions/0"):
            self.assertTrue(self._edit(context, given)["success"])
            self.assertEqual(self._sent(), JPEG)

    def test_a_name_that_was_not_saved_is_the_attached_image(self):
        # A model may name the attachment as the person's file was called
        self.assertTrue(self._edit(_Context([_message("user", PNG)]), "photo.png")["success"])
        self.assertEqual(self._sent(), PNG)

    def test_no_image(self):
        result = self._edit(_Context())
        self.assertEqual((result["success"], result["error_type"]), (False, "source_image_error"))
        self.assertIn("attach one", result["error"])
        self.call.assert_not_called()

    def _serve(self, handler):
        return patch("shared.utils.outbound.pinned_http_client",
                     side_effect=lambda **kw: httpx.Client(transport=httpx.MockTransport(handler)))

    def test_the_image_at_a_url(self):
        with self._serve(lambda r: httpx.Response(200, content=JPEG)):
            self.assertTrue(self._edit(_Context([_message("user", PNG)]), "https://img.example/x.jpg")["success"])
        self.assertEqual(self._sent(), JPEG)

    def test_a_private_url_is_refused(self):
        # Even where a local image model may answer with one
        with patch.dict(os.environ, {"IMAGE_ALLOW_PRIVATE_NETWORK": "true"}):
            for url in ("http://127.0.0.1:8001/x.png", "http://169.254.169.254/latest/", "http://[::1]/x.png"):
                result = self._edit(_Context([_message("user", PNG)]), url)
                self.assertIn("internal address", result["error"])
                self.call.assert_not_called()

    def test_other_schemes_and_other_files_are_refused(self):
        self.assertIn("not http(s)", self._edit(_Context(), "file:///etc/passwd")["error"])
        with self._serve(lambda r: httpx.Response(200, content=b"<html>secret</html>")):
            self.assertIn("not a PNG", self._edit(_Context(), "https://img.example/")["error"])
        self.call.assert_not_called()

    def test_a_large_image_is_refused(self):
        with patch.object(it, "_MAX_IMAGE_BYTES", 10), self._serve(lambda r: httpx.Response(200, content=PNG)):
            self.assertIn("too large", self._edit(_Context(), "https://img.example/x.png")["error"])

    # ── the call and its result ──

    def test_the_result_is_saved_as_an_artifact(self):
        context = _Context([_message("user", PNG)])
        with patch.object(it, "mark_png_as_ai_generated", wraps=it.mark_png_as_ai_generated) as mark:
            result = self._edit(context)
        mark.assert_called_once()
        self.assertRegex(result["artifact"]["filename"], r"^edited_image_\d+\.png$")
        context.save_artifact.assert_awaited_once()

    def test_only_image_parameters_pass_and_no_size_is_added(self):
        self._edit(_Context([_message("user", PNG)]),
                   setting={"model": "gpt-image-1", "quality": "high", "api_base": "http://169.254.169.254"})
        kwargs = self.call.call_args.kwargs
        self.assertEqual((kwargs["model"], kwargs["prompt"], kwargs["quality"]),
                         ("gpt-image-1", "make it blue", "high"))
        self.assertNotIn("api_base", kwargs)
        self.assertNotIn("size", kwargs)

    def test_the_workspace_s_key(self):
        with patch.object(it, "_resolve", return_value=("openai/gpt-image-1", {"api_key": "sk-client"}, 7)), \
                patch("shared.utils.provider_keys.guarded", wraps=it_guarded()) as guard:
            self._edit(_Context([_message("user", PNG)]))
        self.assertEqual(self.call.call_args.kwargs["api_key"], "sk-client")
        guard.assert_called_once_with(7)

    def test_openrouter_goes_through_the_edit_call(self):
        self._edit(_Context([_message("user", PNG)]), setting={"model": "nano-banana"})
        self.assertEqual(self.call.call_args.kwargs["model"], "openrouter/google/gemini-3.1-flash-lite-image")

    def test_a_model_that_cannot_edit(self):
        # LiteLLM's own refusal, before any request; and dall-e-3, the default model
        for model in ("fireworks_ai/flux-1-dev", "dall-e-3", "openai/dall-e-3"):
            result = asyncio.run(it._generate_image_internal("x", None, model, {}, None, PNG))
            self.assertEqual((result["success"], result["error_type"]), (False, "editing_not_supported"), result)
            self.assertIn("can't edit images", result["error"])


def it_guarded():
    from shared.utils.provider_keys import guarded
    return guarded


class TestAttachedOnLangGraph(unittest.TestCase):

    def test_the_last_image_of_the_stored_conversation(self):
        from shared.utils.langgraph.tool_adapter import MateToolContext, RunContext

        def event(author, *images):
            return {"author": author, "content": {"parts": [{"text": "x"}] + [
                {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(i).decode()}} for i in images]}}
        store = SimpleNamespace(get_events=lambda session_id, app_name: [
            event("user", PNG + b"1"), event("user", PNG + b"2"), event("agent", PNG + b"3"), event("user")])
        context = MateToolContext(RunContext(app_name="app", user_id="u", session_id="s", agent_name="a"))
        with patch("shared.utils.langgraph.session_store.get_session_store", return_value=store):
            self.assertEqual(asyncio.run(it._image_to_edit("", context)), PNG + b"2")


if __name__ == "__main__":
    unittest.main()
