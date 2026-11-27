"""v0.36.0：用户说「已打开」时不重复启动 + 意图/动作不跑偏。

实录驱动：大哥说「我的微信已打开并登录，别重复打开」，小伴仍调 open_app
又开了一份；随后说好「截屏看一下」却 focus_app 切到文件资源管理器(Program
Manager)，最后陷入重复工具调用直到超限。这里锁住修复后的行为判据。
"""
import unittest
from unittest.mock import patch

from app import actions, ai_client, intent


class OpenAppNoDuplicateTests(unittest.TestCase):
    def setUp(self):
        self.key = "微信"
        self.launcher = r"C:\Program Files\Tencent\WeChat\WeChat.exe"
        actions._DISCOVERED_APPS[self.key] = (self.key, self.launcher)
        self.addCleanup(actions._DISCOVERED_APPS.pop, self.key, None)

    def test_already_running_focuses_existing_window(self):
        """已运行 → 聚焦已有窗口，绝不重复 Popen/startfile。"""
        with patch("app.actions.find_running_app_window",
                   return_value=(1723425162, "微信")) as find, \
             patch("app.actions._focus_window") as focus, \
             patch("app.actions.subprocess.Popen") as popen, \
             patch("app.actions.os.startfile") as startfile:
            result = actions.execute("open_app", self.key)
        find.assert_called_once_with(self.key, self.launcher)
        focus.assert_called_once_with(1723425162)
        popen.assert_not_called()
        startfile.assert_not_called()
        self.assertIn("已在运行", result)
        self.assertIn("没有重复启动", result)

    def test_not_running_still_launches(self):
        """没找到已有窗口 → 保持原启动行为（不能因护栏卡死正常打开）。"""
        with patch("app.actions.find_running_app_window", return_value=None), \
             patch("app.actions.subprocess.Popen") as popen:
            result = actions.execute("open_app", self.key)
        popen.assert_called_once_with([self.launcher], close_fds=True)
        self.assertEqual(result, "已启动微信。")

    def test_detection_failure_falls_back_to_launch(self):
        """检测函数抛错时按「没找到」处理，不阻断用户打开应用。"""
        with patch("app.actions.find_running_app_window",
                   side_effect=RuntimeError("window enum failed")), \
             patch("app.actions.subprocess.Popen") as popen:
            result = actions.execute("open_app", self.key)
        popen.assert_called_once_with([self.launcher], close_fds=True)
        self.assertEqual(result, "已启动微信。")

    def test_lnk_already_running_also_focuses(self):
        """快捷方式路径同样受护栏保护。"""
        actions._DISCOVERED_APPS[self.key] = (self.key, r"C:\Users\x\Desktop\微信.lnk")
        with patch("app.actions.find_running_app_window", return_value=(42, "微信")), \
             patch("app.actions._focus_window") as focus, \
             patch("app.actions.os.startfile") as startfile:
            result = actions.execute("open_app", self.key)
        focus.assert_called_once_with(42)
        startfile.assert_not_called()
        self.assertIn("没有重复启动", result)


class RunningWindowDetectionTests(unittest.TestCase):
    def test_pythoncom_absent_returns_none(self):
        """检测依赖缺失时返回 None（保守侧：不误判已运行）。"""
        real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) \
            else __builtins__.__import__

        def fake_import(name, *args, **kwargs):
            if name in ("win32gui", "win32process", "psutil"):
                raise ImportError("not available")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=fake_import):
            self.assertIsNone(actions.find_running_app_window("微信", "weixin.exe"))


class PromptIronLawTests(unittest.TestCase):
    def test_system_prompt_has_already_open_iron_law(self):
        self.assertIn("应用已打开铁律", ai_client.SYSTEM_PROMPT)
        self.assertIn("open_app", ai_client.SYSTEM_PROMPT)
        self.assertIn("绝不再调 open_app 重复启动它", ai_client.SYSTEM_PROMPT)

    def test_system_prompt_has_screenshot_intent_law(self):
        self.assertIn("看画面铁律", ai_client.SYSTEM_PROMPT)
        self.assertIn("observe_screen", ai_client.SYSTEM_PROMPT)
        self.assertIn("Program Manager", ai_client.SYSTEM_PROMPT)

    def test_system_prompt_no_repeat_clarify(self):
        self.assertIn("不要再问「你想让我具体做什么」", ai_client.SYSTEM_PROMPT)

    def test_intent_prompt_does_not_ask_when_slots_clear(self):
        self.assertIn("用微信给媳妇儿发信息", intent.INTENT_SYSTEM_PROMPT)
        self.assertIn("必须判 false", intent.INTENT_SYSTEM_PROMPT)


class ProcessNameAliasTests(unittest.TestCase):
    """v0.55.0 自检 B7：发现层应用的进程名别名（显示名 ≠ 进程名）。"""

    def test_edge_shortcut_maps_to_msedge(self):
        names = actions.expected_process_names(
            "Microsoft Edge", r"C:\Users\x\Desktop\Microsoft Edge.lnk"
        )
        self.assertIn("msedge.exe", names)
        self.assertNotIn("microsoft edge.exe", names)

    def test_chrome_alias(self):
        names = actions.expected_process_names("Google Chrome", "Chrome.lnk")
        self.assertIn("chrome.exe", names)

    def test_chinese_aliases(self):
        self.assertIn("dingtalk.exe", actions.expected_process_names("钉钉", None))
        self.assertIn("et.exe", actions.expected_process_names("WPS", None))

    def test_builtin_four_still_work(self):
        self.assertIn("notepad.exe", actions.expected_process_names("记事本", None))
        self.assertIn("calc.exe", actions.expected_process_names("计算器", None))

    def test_unknown_app_falls_back_to_launcher_stem(self):
        names = actions.expected_process_names("某软件", r"C:\Program Files\Foo\FooBar.exe")
        self.assertIn("foobar.exe", names)

    def test_pure_function_no_system_call(self):
        # 不碰 win32gui/psutil：注入 ImportError 也不影响纯函数。
        real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) \
            else __builtins__.__import__

        def fake_import(name, *args, **kwargs):
            if name in ("win32gui", "win32process", "psutil"):
                raise ImportError("n/a")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=fake_import):
            self.assertIn("msedge.exe", actions.expected_process_names("Edge", None))


if __name__ == "__main__":
    unittest.main()
