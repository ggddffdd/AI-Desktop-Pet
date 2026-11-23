import unittest

from app import ai_client
from app import config as cfg


class PromptTests(unittest.TestCase):
    def test_system_prompt_stays_static_when_env_changes(self):
        history = [
            {"role": "user", "content": "第一轮"},
            {"role": "assistant", "content": "第一轮回答"},
        ]
        messages = ai_client.build_messages(
            {}, "第二轮", history=history, env_text="CPU 占用：10%"
        )
        self.assertEqual(messages[0]["content"], ai_client.SYSTEM_PROMPT)
        self.assertNotIn("CPU 占用", messages[0]["content"])
        self.assertEqual(messages[1]["role"], "user")
        self.assertEqual(messages[2]["role"], "assistant")
        self.assertIn("CPU 占用：10%", messages[-1]["content"])
        self.assertIn("第二轮", messages[-1]["content"])

    def test_trim_history_keeps_newest_within_budget(self):
        history = [
            {"role": "user", "content": "a" * 10},
            {"role": "assistant", "content": "b" * 10},
            {"role": "user", "content": "c" * 10},
        ]
        trimmed = ai_client.trim_history(history, max_chars=25)
        self.assertEqual([m["content"][0] for m in trimmed], ["b", "c"])

    def test_trim_history_keeps_single_oversized_message(self):
        history = [{"role": "user", "content": "x" * 100}]
        self.assertEqual(len(ai_client.trim_history(history, max_chars=10)), 1)

    def test_trim_history_ignores_system_and_tool_roles(self):
        history = [
            {"role": "system", "content": "ignored"},
            {"role": "tool", "content": "ignored"},
            {"role": "user", "content": "kept"},
        ]
        trimmed = ai_client.trim_history(history)
        self.assertEqual(trimmed, [{"role": "user", "content": "kept"}])

    def test_build_messages_accepts_in_memory_image(self):
        image = "data:image/jpeg;base64,ZmFrZQ=="
        messages = ai_client.build_messages(
            {}, "请分析截图", image_url=image
        )
        content = messages[-1]["content"]
        self.assertEqual(messages[-1]["role"], "user")
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertEqual(content[1]["image_url"]["url"], image)

    def test_build_messages_rejects_non_image_attachment(self):
        with self.assertRaises(ValueError):
            ai_client.build_messages({}, "text", image_url="file://x")

    def test_defaults_merge_into_old_config(self):
        base = {"ai": {"model": "deepseek-chat"}}
        merged = cfg._deep_merge(base, {"agent": {"max_steps": 4}})
        self.assertEqual(merged["ai"]["model"], "deepseek-chat")
        self.assertEqual(merged["agent"]["max_steps"], 4)


if __name__ == "__main__":
    unittest.main()
