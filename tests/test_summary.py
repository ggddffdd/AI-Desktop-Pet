import unittest
from unittest.mock import patch

from app import ai_client


CONFIG = {
    "ai": {
        "api_key": "sk-test",
        "base_url": "https://api.example.test/v1",
        "model": "deepseek-chat",
        "timeout": 5,
    }
}


class SummaryTests(unittest.TestCase):
    @patch("app.brain.transport._post_json")
    def test_summary_request_has_no_tools_and_keeps_context(self, mock_post):
        mock_post.return_value = {
            "choices": [{"message": {"role": "assistant", "content": " 更新后的摘要 "}}]
        }
        messages = [
            {"role": "user", "content": "我在做电力项目，称呼我老张"},
            {"role": "assistant", "content": "好的，老张。"},
        ]
        result = ai_client.summarize_history(
            CONFIG, "旧摘要", messages, max_chars=300
        )

        self.assertEqual(result, "更新后的摘要")
        _url, payload, _key, _timeout = mock_post.call_args.args
        self.assertFalse(payload["stream"])
        self.assertNotIn("tools", payload)
        self.assertNotIn("tool_choice", payload)
        self.assertEqual(payload["temperature"], 0.2)
        prompt = payload["messages"][-1]["content"]
        self.assertIn("旧摘要", prompt)
        self.assertIn("称呼我老张", prompt)

    @patch("app.brain.transport._post_json")
    def test_summary_is_bounded_by_max_chars(self, mock_post):
        mock_post.return_value = {
            "choices": [{"message": {"role": "assistant", "content": "x" * 500}}]
        }
        result = ai_client.summarize_history(
            CONFIG, "", [{"role": "user", "content": "hello"}], max_chars=200
        )
        self.assertEqual(len(result), 200)

    @patch("app.brain.transport._post_json")
    def test_pre_cancelled_summary_does_not_call_network(self, mock_post):
        token = ai_client.CancelToken()
        token.cancel()
        with self.assertRaises(ai_client.RequestCancelled):
            ai_client.summarize_history(
                CONFIG, "", [{"role": "user", "content": "hello"}], cancel_token=token
            )
        mock_post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
