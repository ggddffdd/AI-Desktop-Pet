"""观察证据端到端回归：截图从 execute → ActionWorker → ChatWorker 视觉消息。

判据（改坏必红）：
1. execute_verified 返回三元组 (text, status, image_url)；evidence 里的
   base64 绝不出现在 result 文本里（否则会 str() 进 SQLite 日志和撤销记录）。
2. ActionWorker.ok 第五参数携带 image_url。
3. ChatWorker 收到带图的动作结果后：payload 附 visual_note、tool 消息是
   [text, image_url] 多模态内容、切换 deepseek-flash 视觉模型。
4. 失败/unknown 的动作保留截图并切视觉模型（越不确定越需要画面核对）；
   用户明确取消（approved=False，动作根本没执行）时不带图、不切视觉模型。
"""
import base64
import json
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client

_PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(b"fakepng").decode("ascii")


def tool_call(name, arguments=None, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {}, ensure_ascii=False),
        },
    }


class ActionWorkerImageTests(unittest.TestCase):
    """ActionWorker.ok 第五参数携带截图 dataURL。"""

    def _worker(self, executor_result):
        import importlib.util
        if "pet_main_mod" not in sys.modules:
            spec = importlib.util.spec_from_file_location(
                "pet_main_mod",
                os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"),
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            sys.modules["pet_main_mod"] = mod
        return sys.modules["pet_main_mod"]

    def test_ok_signal_carries_image_url(self):
        main = self._worker(None)
        from PySide6.QtCore import QCoreApplication
        self._app = QCoreApplication.instance() or QCoreApplication([])
        with patch("app.capabilities.revalidate") as rv:
            rv.return_value = ("打开 记事本", {"app": "notepad"})
            worker = main.ActionWorker(
                "open_app",
                {"label": "打开 记事本", "value": {"app": "notepad"}},
                policy=None,
                executor=lambda n, v: ("已打开", "completed", _PNG_DATA_URL),
            )
            results = []
            worker.ok.connect(lambda *a: results.append(a))
            worker.run()
        self.assertEqual(len(results), 1)
        label, text, status, batch, image_url, undo_backup = results[0]
        self.assertEqual(image_url, _PNG_DATA_URL)
        self.assertEqual(status, "completed")
        self.assertNotIn("base64", text)
        # v0.12.0：无凭据动作（open_app）undo_backup 必须是空串。
        self.assertEqual(undo_backup, "")

    def test_ok_signal_without_image_is_empty_string(self):
        main = self._worker(None)
        from PySide6.QtCore import QCoreApplication
        self._app = QCoreApplication.instance() or QCoreApplication([])
        with patch("app.capabilities.revalidate") as rv:
            rv.return_value = ("打开 记事本", {"app": "notepad"})
            worker = main.ActionWorker(
                "open_app",
                {"label": "打开 记事本", "value": {"app": "notepad"}},
                policy=None,
                executor=lambda n, v: ("已打开", "completed", None),
            )
            results = []
            worker.ok.connect(lambda *a: results.append(a))
            worker.run()
        self.assertEqual(results[0][4], "")
        self.assertEqual(results[0][5], "")


class ChatWorkerVisionPayloadTests(unittest.TestCase):
    """动作结果截图必须成为模型的多模态输入（不是普通文本）。"""

    def _worker(self):
        return ai_client.ChatWorker(
            {"ai": {"stream": False}, "agent": {"max_model_rounds": 2, "max_actions_per_step": 2}},
            [{"role": "user", "content": "测试"}],
        )

    def _run_with_image(self, approved=True, status="completed", image=_PNG_DATA_URL):
        with patch("app.ai_client.call_api") as mock_api:
            def fake_call_api(config, messages, model_override=None, cancel_token=None, **_kwargs):
                calls.append((messages, model_override))
                if len(calls) == 1:
                    return {
                        "role": "assistant", "content": "",
                        "tool_calls": [tool_call("ui_read_control", {"title": "记事本", "locator": {"name": "保存"}})],
                    }
                return {"role": "assistant", "content": "完成"}

            calls = []
            mock_api.side_effect = fake_call_api
            worker = self._worker()

            def on_action(request_id, name, arguments):
                worker.resolve_action(
                    request_id, approved,
                    "已读取控件内容，读回验证一致",
                    status=status, image_url=image,
                )

            worker.action_requested.connect(on_action)
            ok, errors = [], []
            worker.finished_ok.connect(ok.append)
            worker.finished_err.connect(errors.append)
            worker.run()
        return calls, ok, errors

    def test_image_becomes_multimodal_tool_message(self):
        calls, ok, errors = self._run_with_image()
        self.assertEqual(ok, ["完成"], errors)
        second_messages = calls[1][0]
        tool_messages = [m for m in second_messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 1)
        content = tool_messages[0]["content"]
        self.assertIsInstance(content, list, "带截图时 tool 消息必须是多模态列表")
        self.assertEqual(content[0]["type"], "text")
        payload = json.loads(content[0]["text"])
        self.assertTrue(payload["ok"])
        self.assertIn("visual_note", payload)
        self.assertEqual(content[1]["type"], "image_url")
        self.assertEqual(content[1]["image_url"]["url"], _PNG_DATA_URL)
        # 视觉模型切换
        self.assertEqual(calls[1][1], "deepseek-flash")

    def test_no_image_keeps_plain_text_without_model_switch(self):
        calls, ok, errors = self._run_with_image(image=None)
        self.assertEqual(ok, ["完成"], errors)
        self.assertEqual(calls[1][1], None, "无截图不得切换视觉模型")
        second_messages = calls[1][0]
        tool_messages = [m for m in second_messages if m.get("role") == "tool"]
        content = tool_messages[0]["content"]
        self.assertIsInstance(content, str, "无截图时保持纯文本 payload")
        payload = json.loads(content)
        self.assertNotIn("visual_note", payload)

    def test_unknown_action_keeps_image_for_reobservation(self):
        """改坏必红：unknown 结果最需要画面核对，截图不得丢弃。"""
        calls, ok, errors = self._run_with_image(
            approved=True, status="unknown", image=_PNG_DATA_URL)
        second_messages = calls[1][0]
        tool_messages = [m for m in second_messages if m.get("role") == "tool"]
        content = tool_messages[0]["content"]
        self.assertIsInstance(content, list, "unknown 动作必须保留多模态截图证据")
        payload = json.loads(content[0]["text"])
        self.assertFalse(payload["ok"], "unknown 仍是不成功")
        self.assertIn("visual_note", payload)
        self.assertEqual(content[1]["type"], "image_url")
        self.assertEqual(content[1]["image_url"]["url"], _PNG_DATA_URL)
        self.assertEqual(calls[1][1], "deepseek-flash", "带图必须切视觉模型")

    def test_failed_action_keeps_image_for_reobservation(self):
        calls, ok, errors = self._run_with_image(
            approved=True, status="failed", image=_PNG_DATA_URL)
        content = [m for m in calls[1][0] if m.get("role") == "tool"][0]["content"]
        self.assertIsInstance(content, list, "failed 动作也必须保留截图")
        self.assertEqual(json.loads(content[0]["text"])["status"], "failed")

    def test_cancelled_action_drops_image(self):
        calls, ok, errors = self._run_with_image(
            approved=False, status="cancelled", image=_PNG_DATA_URL)
        second_messages = calls[1][0]
        tool_messages = [m for m in second_messages if m.get("role") == "tool"]
        content = tool_messages[0]["content"]
        self.assertIsInstance(content, str)
        payload = json.loads(content)
        self.assertFalse(payload["ok"])
        self.assertEqual(calls[1][1], None)


if __name__ == "__main__":
    unittest.main()
