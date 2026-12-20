"""
Channel adapters (#587, 2.1): the registry, and the dispatch every channel shares,
with a made-up platform. Slack's own behaviour is tested by its tests, unchanged.
"""

import asyncio
import unittest
from unittest.mock import patch

from shared.utils import channels, handoff
from shared.utils.channels.slack import SlackAdapter


class FakeAdapter(channels.ChannelAdapter):
    platform = "fake"
    user_prefix = "fake_"

    def __init__(self):
        self.sent = []
        self.ran = []
        self.fail = False

    def user_id(self, integration, platform_user):
        return f"fake_{platform_user}"

    async def send(self, integration, place, text, cards=True):
        self.sent.append((place.chat, place.thread, text, cards))

    async def run(self, integration, user_id, session_id, text):
        if self.fail:
            raise RuntimeError("down")
        self.ran.append((user_id, session_id, text))
        return f"echo {text}"

    def command_reply(self, integration, user_id, command):
        return f"list of {user_id}"


def _dispatch(adapter, text, private=True):
    place = channels.Place(chat="c1", session_id="fake_s1", thread="t1", private=private)
    asyncio.run(channels.dispatch(adapter, {"agent_name": "a"}, place, "u1", text))


class TestRegistry(unittest.TestCase):
    def test_slack_is_known(self):
        self.assertIsInstance(channels.adapter_for("slack"), SlackAdapter)
        self.assertIs(channels.adapter_for("slack"), channels.adapter_for("slack"))
        self.assertIsNone(channels.adapter_for("nope"))
        self.assertIsNone(channels.adapter_for(None))

    def test_adapter_of_user(self):
        self.assertIsInstance(channels.adapter_of_user("slack_w2_T1_U1"), SlackAdapter)
        self.assertIsNone(channels.adapter_of_user("widget_1_v"))
        self.assertIsNone(channels.adapter_of_user(None))

    def test_a_new_platform_is_a_channel_of_the_handoff(self):
        fake = FakeAdapter()
        with patch.dict(channels.KNOWN, {"fake": "x:y"}), patch.dict(channels._loaded, {"fake": fake}):
            self.assertEqual(handoff.channel_of("fake_u1", "s9"), ("fake", "s9"))
            with patch.object(fake, "post_event", return_value=(True, "posted")) as post:
                self.assertEqual(channels.post_event({"user_id": "fake_u1"}, {}), (True, "posted"))
            post.assert_called_once()
        self.assertEqual(channels.post_event({"user_id": "alice"}, {}), (False, None))


class TestDispatch(unittest.TestCase):
    def test_runs_the_agent_and_sends_with_cards(self):
        fake = FakeAdapter()
        _dispatch(fake, "hi")
        self.assertEqual(fake.ran, [("fake_u1", "fake_s1", "hi")])
        self.assertEqual(fake.sent, [("c1", "t1", "echo hi", True)])

    def test_command_lists_only_in_private(self):
        fake = FakeAdapter()
        _dispatch(fake, "/memories")
        self.assertEqual(fake.sent[-1][2:], ("list of fake_u1", False))
        _dispatch(fake, "/memories", private=False)
        self.assertEqual(fake.sent[-1][2], fake.in_a_group)
        self.assertEqual(fake.ran, [])

    def test_an_error_is_answered(self):
        fake = FakeAdapter()
        fake.fail = True
        _dispatch(fake, "hi")
        self.assertEqual(fake.sent[-1][2], channels.ERROR_REPLY)

    def test_nothing_without_a_chat_or_text(self):
        fake = FakeAdapter()
        _dispatch(fake, "")
        self.assertEqual(fake.sent, [])

    def test_before_run_comes_first(self):
        fake = FakeAdapter()
        with patch.object(fake, "before_run") as before:
            _dispatch(fake, "hi")
        before.assert_called_once_with({"agent_name": "a"}, "fake_u1", "u1")


if __name__ == "__main__":
    unittest.main()
