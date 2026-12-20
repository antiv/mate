#!/usr/bin/env python3
"""
A handed-over conversation in Slack (#587, step 3): shared/utils/handoff_slack.py posts
the operators' answers and the back and expired notices to the conversation's thread,
with the bot token of the workspace's integration for that Slack team.
"""

import unittest
from unittest.mock import MagicMock, patch

from shared.test.test_cross_workspace import A, A_ROOT, _TwoWorkspaces
from shared.utils import handoff, handoff_slack
from shared.utils.models import ChannelIntegration

THREAD = "slack_TA1_C123_1700000000.000200"


def _found(session_id=THREAD, user_id="slack_w1_T_A_U1", workspace_id=A):
    return {"id": 1, "agent_name": A_ROOT, "app_name": A_ROOT, "workspace_id": workspace_id,
            "user_id": user_id, "session_id": session_id}


class TestTarget(unittest.TestCase):

    def test_a_thread_or_a_direct_message(self):
        self.assertEqual(handoff_slack.target_of(_found("slack_TA1_C123_1700000000.000200")),
                         ("TA1", "C123", "1700000000.000200"))
        self.assertEqual(handoff_slack.target_of(_found("slack_TA1_D999")), ("TA1", "D999", None))
        self.assertIsNone(handoff_slack.target_of(_found("slack_TA1_D999", user_id="widget_1_v")))
        self.assertIsNone(handoff_slack.target_of(_found("some-session")))

    def test_the_text(self):
        answer = handoff.operator_event("Hi <@U2> & co", "Help desk")
        self.assertEqual(handoff_slack.text_of(answer),
                         "*Help desk* (a person from the team): Hi &lt;@U2&gt; &amp; co")
        back = handoff.notice_event(A_ROOT, "The assistant is back.", handoff.KIND_BACK)
        self.assertEqual(handoff_slack.text_of(back), "_The assistant is back._")
        # The passed-on notice went with the run's reply already
        self.assertIsNone(handoff_slack.text_of(handoff.notice_event(A_ROOT, "Passed on", True)))

    def test_the_channel_is_kept_when_it_starts(self):
        self.assertEqual(handoff.channel_of("slack_w1_TA1_U1", "slack_TA1_D9"), ("slack", "slack_TA1_D9"))
        self.assertEqual(handoff.channel_of("widget_7_visitor", "s"), ("widget", "7"))
        self.assertEqual(handoff.channel_of("alice", "s"), ("client", None))


class TestPost(_TwoWorkspaces):

    def _integration(self, team_id="TA1"):
        session = self.Session()
        session.query(ChannelIntegration).delete()
        row = ChannelIntegration(project_id=1, agent_name=A_ROOT, platform="slack", team_id=team_id,
                                 bot_token="xoxb-a", is_active=True, label="a")
        session.add(row)
        session.commit()
        session.close()

    def _post(self, found, event, ok=True):
        response = MagicMock()
        response.json.return_value = {"ok": ok, "error": "channel_not_found"}
        with patch("httpx.Client.post", return_value=response) as post:
            result = handoff_slack.post_event(found, event)
        return result, post

    def test_posted_to_the_thread_with_the_team_s_token(self):
        self._integration()
        found = _found("slack_TA1_C123_1700000000.000200")
        result, post = self._post(found, handoff.operator_event("Hi", "Help desk"))
        self.assertEqual(result, (True, "posted"))
        self.assertEqual(post.call_args.kwargs["json"],
                         {"channel": "C123", "text": "*Help desk* (a person from the team): Hi",
                          "thread_ts": "1700000000.000200"})
        self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": "Bearer xoxb-a"})

    def test_not_with_another_team_s_integration(self):
        self._integration(team_id="TOTHER")
        result, post = self._post(_found("slack_TA1_C123_1700000000.000200"), handoff.operator_event("Hi", "x"))
        self.assertFalse(result[0])
        post.assert_not_called()

    def test_slack_refusing_is_reported(self):
        self._integration()
        result, _ = self._post(_found("slack_TA1_D9"), handoff.operator_event("Hi", "x"), ok=False)
        self.assertEqual(result, (False, "Slack: channel_not_found"))

    def test_tell_writes_then_posts(self):
        with patch.object(handoff, "write_event", return_value=True) as write, \
                patch.object(handoff_slack, "post_event", return_value=(True, "posted")) as post:
            self.assertTrue(handoff.tell(_found(), {"author": "operator"}))
        write.assert_called_once()
        post.assert_called_once()
        with patch.object(handoff, "write_event", return_value=False), \
                patch.object(handoff_slack, "post_event") as post:
            self.assertFalse(handoff.tell(_found(), {"author": "operator"}))
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
