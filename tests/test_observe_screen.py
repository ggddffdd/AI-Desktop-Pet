# -*- coding: utf-8 -*-
"""动作后观察循环回归。

v0.11.0 核心：observe_screen 只读工具让模型在无截图证据的动作
（send_hotkey / open_app / window_control 等）之后能主动「看屏幕」，
把真实画面作为视觉输入送回，基于观察决定下一步而非盲跑初始计划。

改坏必红判据：
- observe_screen 必须返回 _vision_image_url（视觉通道断线 = 盲跑回归）
- 前台是小伴自己时必须拒绝（自指截图循环防护）
- 无前台窗口必须明确报错（绝不编造屏幕内容）
- 只读分发接受 observe_screen、拒绝参数
- 系统提示必须含观察循环铁律与工具分工说明
"""
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, ".")

from app import environment, ai_client


def _fake_win32gui(hwnd=11111, pid=4242, title="记事本", rect=(10, 20, 900, 700)):
    mod = MagicMock()
    mod.GetForegroundWindow.return_value = hwnd
    mod.IsWindow.return_value = True
    mod.GetWindowText.return_value = title
    mod.GetClientRect.return_value = (0, 0, 880, 660)
    mod.ClientToScreen.side_effect = lambda _hwnd, point: (rect[0] + point[0], rect[1] + point[1])
    mod.GetWindowRect.return_value = rect
    mod.EnumWindows.side_effect = lambda cb, _extra: cb(hwnd + 1, None)
    mod.IsWindowVisible.return_value = True
    return mod


def _fake_win32process(pid=4242):
    mod = MagicMock()
    mod.GetWindowThreadProcessId.return_value = (0, pid)
    return mod


def _fake_psutil(pid=4242, name="notepad.exe"):
    mod = MagicMock()
    proc = MagicMock()
    proc.name.return_value = name
    mod.Process.return_value = proc
    return mod


def _fake_pil():
    """给 environment 的 PIL 延迟导入造假 ImageGrab/ImageDraw。"""
    pil = MagicMock()
    image = MagicMock()
    image.convert.return_value = image
    image.thumbnail.return_value = None
    image.save.return_value = None
    pil.ImageGrab.grab.return_value = image
    return pil


def _patch_all(hwnd=11111, pid=4242):
    """patch environment 模块属性（导入时已绑定真 win32gui，改 sys.modules 无效）。"""
    import contextlib

    @contextlib.contextmanager
    def _ctx():
        fake_gui = _fake_win32gui(hwnd=hwnd, pid=pid)
        fake_proc = _fake_win32process(pid=pid)
        fake_ps = _fake_psutil(pid=pid)
        saved = (environment.win32gui, environment.win32process, environment.psutil,
                 environment._WIN)
        environment.win32gui = fake_gui
        environment.win32process = fake_proc
        environment.psutil = fake_ps
        environment._WIN = True
        try:
            with patch.dict(sys.modules, {"PIL": _fake_pil(), "PIL.ImageGrab": MagicMock(),
                                          "PIL.ImageDraw": MagicMock()}):
                yield
        finally:
            (environment.win32gui, environment.win32process, environment.psutil,
             environment._WIN) = saved
    return _ctx()


class ObserveScreenTests(unittest.TestCase):
    """environment.observe_screen 行为契约。"""

    def test_returns_vision_image_url(self):
        """核心判据：观察结果必须带 _vision_image_url，否则视觉通道断线。"""
        base64_result = "data:image/jpeg;base64," + "A" * 64
        with _patch_all():
            with patch.object(environment, "_capture_window_data_url",
                              return_value=base64_result) as mock_capture:
                result = environment.observe_screen()
        self.assertEqual(result["_vision_image_url"], base64_result)
        mock_capture.assert_called_once_with(11111)

    def test_returns_window_context(self):
        """窗口标题与进程名随观察结果返回，供模型确认观察目标没看错。"""
        with _patch_all():
            with patch.object(environment, "_capture_window_data_url",
                              return_value="data:image/jpeg;base64,x"):
                result = environment.observe_screen()
        self.assertEqual(result["window_title"], "记事本")
        self.assertEqual(result["process_name"], "notepad.exe")
        self.assertIn("不要假设操作已生效", result["note"])

    def test_refuses_own_foreground(self):
        """前台是小伴自己（本进程）时拒绝，防止自指截图循环。"""
        saved = (environment.win32gui, environment.win32process, environment.psutil,
                 environment._WIN)
        environment.win32gui = _fake_win32gui()
        environment.win32process = _fake_win32process(pid=environment.os.getpid())
        environment.psutil = _fake_psutil()
        environment._WIN = True
        try:
            with self.assertRaises(RuntimeError) as ctx:
                environment.observe_screen()
        finally:
            (environment.win32gui, environment.win32process, environment.psutil,
             environment._WIN) = saved
        self.assertIn("小伴", str(ctx.exception))

    def test_refuses_when_no_window(self):
        """无前台窗口时明确报错，不返回编造内容。"""
        fake_gui = _fake_win32gui()
        fake_gui.GetForegroundWindow.return_value = 0
        saved = (environment.win32gui, environment.win32process, environment.psutil,
                 environment._WIN)
        environment.win32gui = fake_gui
        environment.win32process = _fake_win32process()
        environment.psutil = _fake_psutil()
        environment._WIN = True
        try:
            with self.assertRaises(RuntimeError) as ctx:
                environment.observe_screen()
        finally:
            (environment.win32gui, environment.win32process, environment.psutil,
             environment._WIN) = saved
        self.assertIn("前台窗口", str(ctx.exception))

    def test_capture_failure_raises(self):
        """截图失败时明确报错，绝不让 observe_screen 返回空结果蒙混过关。"""
        with _patch_all():
            with patch.object(environment, "_capture_window_data_url",
                              side_effect=OSError("no display")):
                with self.assertRaises(RuntimeError) as ctx:
                    environment.observe_screen()
        self.assertIn("截图失败", str(ctx.exception))


class ObserveScreenDispatchTests(unittest.TestCase):
    """只读分发层：observe_screen 必须能进只读路径。"""

    def test_dispatch_returns_result(self):
        base64_result = "data:image/jpeg;base64," + "B" * 64
        saved = (environment.win32gui, environment.win32process, environment.psutil,
                 environment._WIN)
        environment.win32gui = _fake_win32gui()
        environment.win32process = _fake_win32process()
        environment.psutil = _fake_psutil()
        environment._WIN = True
        try:
            with patch.object(environment, "_capture_window_data_url",
                              return_value=base64_result):
                result = ai_client.run_readonly_tool("observe_screen", {})
        finally:
            (environment.win32gui, environment.win32process, environment.psutil,
             environment._WIN) = saved
        self.assertEqual(result["_vision_image_url"], base64_result)

    def test_dispatch_rejects_arguments(self):
        with self.assertRaises(ValueError) as ctx:
            ai_client.run_readonly_tool("observe_screen", {"hwnd": 1})
        self.assertIn("不接受额外参数", str(ctx.exception))

    def test_tool_registered_in_tools_list(self):
        """工具必须在 TOOLS 清单里注册，否则模型永远看不到它。"""
        names = {item["function"]["name"] for item in ai_client.TOOLS}
        self.assertIn("observe_screen", names)

    def test_tool_has_label(self):
        """进度条标签必须存在（用户可见文本不裸露工具名）。"""
        self.assertEqual(ai_client.tool_label("observe_screen"), "观察屏幕")


class ObservationLoopPromptTests(unittest.TestCase):
    """系统提示必须内置观察循环规则，否则模型不知道何时该观察。"""

    def test_prompt_has_observation_rule(self):
        self.assertIn("观察循环铁律", ai_client.SYSTEM_PROMPT)
        self.assertIn("observe_screen", ai_client.SYSTEM_PROMPT)

    def test_prompt_lists_evidence_free_actions(self):
        """无证据动作清单必须点名，模型才知道哪些动作后要观察。
        v0.27.0 纯大脑：亲自干活工具已收回，观察循环针对系统维护动作。"""
        for action in ("clean_temp_files", "end_process", "network_repair", "open_settings"):
            self.assertIn(action, ai_client.SYSTEM_PROMPT)

    def test_prompt_defines_tool_split(self):
        """两个观察工具分工必须明确，防止模型混淆。"""
        self.assertIn("分工", ai_client.SYSTEM_PROMPT)
        self.assertIn("get_active_window_text", ai_client.SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
