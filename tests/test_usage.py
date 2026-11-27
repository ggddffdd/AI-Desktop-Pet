import unittest
from unittest.mock import patch

from app import ai_client, usage


class UsageTests(unittest.TestCase):
    def test_openai_usage_is_normalized(self):
        item = usage.normalize_usage({
            "prompt_tokens": 1000,
            "completion_tokens": 250,
            "total_tokens": 1250,
            "prompt_cache_hit_tokens": 300,
            "prompt_cache_miss_tokens": 700,
        })
        self.assertEqual(item["prompt_tokens"], 1000)
        self.assertEqual(item["completion_tokens"], 250)
        self.assertEqual(item["cache_hit_tokens"], 300)
        self.assertEqual(item["cache_miss_tokens"], 700)

    def test_nested_cached_tokens_are_supported(self):
        item = usage.normalize_usage({
            "input_tokens": 900,
            "output_tokens": 100,
            "prompt_tokens_details": {"cached_tokens": 400},
        })
        self.assertEqual(item["prompt_tokens"], 900)
        self.assertEqual(item["completion_tokens"], 100)
        self.assertEqual(item["cache_hit_tokens"], 400)
        self.assertEqual(item["cache_miss_tokens"], 500)

    def test_missing_or_empty_usage_returns_empty(self):
        self.assertEqual(usage.normalize_usage(None), {})
        self.assertEqual(usage.normalize_usage({}), {})

    def test_cost_uses_cache_rates_and_output_rate(self):
        item = usage.normalize_usage({
            "prompt_tokens": 1000,
            "completion_tokens": 500,
            "prompt_cache_hit_tokens": 200,
            "prompt_cache_miss_tokens": 800,
        })
        pricing = {
            "currency": "CNY",
            "input_cache_hit": 0.02,
            "input_cache_miss": 1.0,
            "output": 4.0,
        }
        # 200*0.02/1M + 800*1/1M + 500*4/1M
        self.assertAlmostEqual(usage.estimate_cost(item, pricing), 0.002804)

    def test_zero_rates_mean_cost_is_not_configured(self):
        item = usage.normalize_usage({"prompt_tokens": 1, "completion_tokens": 1})
        self.assertIsNone(usage.estimate_cost(item, {"input_cache_hit": 0,
                                                    "input_cache_miss": 0,
                                                    "output": 0}))

    @patch("app.brain.transport._post_json")
    def test_call_api_attaches_usage(self, mock_post):
        mock_post.return_value = {
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105},
        }
        message = ai_client.call_api(
            {"ai": {"api_key": "sk-test", "base_url": "https://example.test/v1"}},
            [{"role": "user", "content": "hi"}],
        )
        self.assertEqual(message["usage"]["total_tokens"], 105)

    def test_format_helpers(self):
        self.assertEqual(usage.format_tokens(1234), "1,234")
        self.assertEqual(usage.format_cost(0.002804, "CNY"), "¥0.0028")
        self.assertEqual(usage.format_cost(None, "CNY"), "单价未配置")


if __name__ == "__main__":
    unittest.main()
