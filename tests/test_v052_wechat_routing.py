# -*- coding: utf-8 -*-
"""v0.52.0 微信三病灶修复判据（改坏必红）。

1) open_chat_conversation 自动滚动：回顶 + 逐格滚 + 上限 + 不误点 + 相近名字报错；
2) 提示词切窗口铁律：focus_app 四件套禁近似微信、open_chat_conversation 自滚；
3) _focus_window 撞 Windows 前台锁：给可读提示，不裸抛原始 SetForegroundWindow 错。
"""
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import actions, ai_client, screen_text, ui_actions  # noqa: E402

TITLE = "V052 会话测试窗口"
FP = {"hwnd": 4321, "pid": 100, "process": "Weixin.exe", "title": TITLE}
WC = {"hwnd": 4321, "title": TITLE, "process": "Weixin.exe", "pid": 100,
      "class_name": "Qt51514QWindowIcon", "visible": True, "rect": (0, 0, 800, 600)}
BOUNDS = (0, 0, 800, 600)


def _line(text, x, y, w=140, h=26):
    return {"text": text, "x": x, "y": y, "w": w, "h": h, "cx": x + w // 2, "cy": y + h // 2}


def _scan(lines=()):
    rows = list(lines)
    return {"bounds": BOUNDS, "by_scale": {2: rows, 3: list(rows), 4: list(rows)}}


def _hit(line):
    return {"found": True, "ambiguous": False, "score": 1.0, "votes": 3,
            "best": line, "candidates": [line]}


_MISS = {"found": False, "ambiguous": False, "score": 0.1, "votes": 0,
         "best": None, "candidates": []}


class AutoScrollTests(unittest.TestCase):
    """会话列从顶到底自动滚动查找：滚动是只读视图操作，绝不点击。"""

    VALUE = {**FP, "name": "媳妇"}

    def _run(self, locate_results, win=True):
        target = _line("媳妇", 40, 200)
        # 末尾固定补一次「标题栏验收」命中：locate_results 只描述会话列查找过程。
        all_locate = list(locate_results) + [_hit(target)]
        scan_results = [_scan(lines=[target]) for _ in all_locate]
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", win), \
                mock.patch.object(ui_actions, "_ensure_foreground"), \
                mock.patch.object(ui_actions, "_scan_window", side_effect=scan_results), \
                mock.patch.object(screen_text, "locate", side_effect=all_locate), \
                mock.patch.object(ui_actions, "_scroll_chat_list") as scroll, \
                mock.patch.object(ui_actions, "_collect_geometry", return_value=WC), \
                mock.patch("app.coord_guard.guard_point", return_value=None), \
                mock.patch("pywinauto.mouse.click") as click, \
                mock.patch.object(ui_actions, "_capture_evidence", return_value="img"), \
                mock.patch.object(ui_actions.time, "sleep"):
            result = ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        return result, scroll, click

    def test_scrolls_to_top_then_finds_on_second_screen(self):
        """第一屏找不到 → 先回顶（wheel_dist=60）→ 第二屏命中并点开。"""
        target = _line("媳妇", 40, 200)
        result, scroll, click = self._run([_MISS, _hit(target)])
        self.assertTrue(result["opened"])
        self.assertEqual(result["scrolled"], 1)
        self.assertIn("自动滚了 1 格", result["summary"])
        scroll.assert_called_once()
        # 第一滚回顶；坐标是会话列矩形中心，不是模型给的点。
        coords, wheel = scroll.call_args.args
        region = screen_text.relative_region(BOUNDS, "chat-list")
        self.assertEqual(wheel, 60)
        self.assertEqual(coords, (region[0] + region[2] // 2, region[1] + region[3] // 2))
        self.assertTrue(screen_text.point_in_rect(coords, region))
        click.assert_called_once()

    def test_scrolls_down_one_step_each_time(self):
        """回顶之后每滚一格 wheel_dist=-2，步数与命中轮次一致。"""
        target = _line("媳妇", 40, 200)
        result, scroll, click = self._run([_MISS, _MISS, _MISS, _hit(target)])
        self.assertEqual(result["scrolled"], 3)
        wheels = [c.args[1] for c in scroll.call_args_list]
        self.assertEqual(wheels, [60, -2, -2])
        click.assert_called_once()

    def test_scroll_stops_at_cap_and_never_clicks(self):
        """滚到上限仍找不到 → 停手报错，不无限滚、不点击。"""
        n = ui_actions._CHAT_LIST_SCROLL_MAX
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", True), \
                mock.patch.object(ui_actions, "_ensure_foreground"), \
                mock.patch.object(ui_actions, "_scan_window", return_value=_scan()), \
                mock.patch.object(screen_text, "locate", return_value=_MISS), \
                mock.patch.object(ui_actions, "_scroll_chat_list") as scroll, \
                mock.patch("pywinauto.mouse.click") as click:
            with self.assertRaisesRegex(ValueError, "滚了 %d 格也没找到" % n):
                ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        self.assertEqual(scroll.call_count, n)
        click.assert_not_called()

    def test_ambiguous_stops_scrolling_immediately(self):
        """同名歧义是滚动解决不了的：立即停手，不滚也不点。"""
        ambiguous = {"found": False, "ambiguous": True, "score": 0.9, "votes": 3,
                     "best": None, "candidates": []}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", True), \
                mock.patch.object(ui_actions, "_ensure_foreground"), \
                mock.patch.object(ui_actions, "_scan_window", return_value=_scan()), \
                mock.patch.object(screen_text, "locate", return_value=ambiguous), \
                mock.patch.object(ui_actions, "_scroll_chat_list") as scroll, \
                mock.patch("pywinauto.mouse.click") as click:
            with self.assertRaisesRegex(ValueError, "分不清"):
                ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        scroll.assert_not_called()
        click.assert_not_called()

    def test_not_found_reports_seen_candidates(self):
        """滚完找不到 → 把画面里认到的相近名字交给用户核对。"""
        near = _line("媳妇儿", 40, 200)
        miss = {"found": False, "ambiguous": False, "score": 0.4, "votes": 2,
                "best": None, "candidates": [near]}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", return_value=_scan()), \
                mock.patch.object(screen_text, "locate", return_value=miss), \
                mock.patch("pywinauto.mouse.click") as click:
            with self.assertRaisesRegex(ValueError, "相近名字是：媳妇儿"):
                ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        click.assert_not_called()

    def test_non_windows_does_not_scroll(self):
        """非 Windows 测试环境不真滚鼠标，仍如实报错。"""
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", return_value=_scan()), \
                mock.patch.object(screen_text, "locate", return_value=_MISS), \
                mock.patch.object(ui_actions, "_scroll_chat_list") as scroll, \
                mock.patch("pywinauto.mouse.click") as click:
            with self.assertRaisesRegex(ValueError, "滚了 0 格也没找到"):
                ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        scroll.assert_not_called()
        click.assert_not_called()


class PromptRoutingTests(unittest.TestCase):
    def test_window_switch_iron_law(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("切窗口铁律", prompt)
        self.assertIn("focus_app 只支持计算器/资源管理器/记事本/画图", prompt)
        self.assertIn("微信、QQ、浏览器", prompt)
        self.assertIn("explorer", prompt)
        self.assertIn("window_control", prompt)

    def test_open_chat_self_scroll_law(self):
        prompt = ai_client.SYSTEM_PROMPT
        self.assertIn("它会自己在会话列从顶到底滚动查找", prompt)
        self.assertIn("别甩给用户手动滚", prompt)


class ForegroundFallbackTests(unittest.TestCase):
    def _gui(self, foreground=999, raises=False):
        def set_fg(_hwnd):
            if raises:
                raise OSError(0, "SetForegroundWindow", "No error message is available")
        return types.SimpleNamespace(
            IsWindow=lambda h: True,
            IsIconic=lambda h: False,
            ShowWindow=lambda h, cmd: None,
            SetForegroundWindow=set_fg,
            GetForegroundWindow=lambda: foreground,
        )

    def test_foreground_lock_gives_readable_hint(self):
        gui = self._gui(foreground=999, raises=True)
        with mock.patch("win32gui.IsWindow", gui.IsWindow), \
                mock.patch("win32gui.IsIconic", gui.IsIconic), \
                mock.patch("win32gui.SetForegroundWindow", gui.SetForegroundWindow), \
                mock.patch("win32gui.GetForegroundWindow", gui.GetForegroundWindow):
            with self.assertRaisesRegex(RuntimeError, "手动点一下"):
                actions._focus_window(FP["hwnd"])

    def test_no_raw_setforegrounderror_leaks(self):
        gui = self._gui(foreground=999, raises=True)
        with mock.patch("win32gui.IsWindow", gui.IsWindow), \
                mock.patch("win32gui.IsIconic", gui.IsIconic), \
                mock.patch("win32gui.SetForegroundWindow", gui.SetForegroundWindow), \
                mock.patch("win32gui.GetForegroundWindow", gui.GetForegroundWindow):
            try:
                actions._focus_window(FP["hwnd"])
            except RuntimeError as exc:
                self.assertNotIn("No error message", str(exc))
            else:
                self.fail("前台锁下应抛可读 RuntimeError")

    def test_already_foreground_succeeds_even_if_call_raises(self):
        gui = self._gui(foreground=FP["hwnd"], raises=True)
        with mock.patch("win32gui.IsWindow", gui.IsWindow), \
                mock.patch("win32gui.IsIconic", gui.IsIconic), \
                mock.patch("win32gui.SetForegroundWindow", gui.SetForegroundWindow), \
                mock.patch("win32gui.GetForegroundWindow", gui.GetForegroundWindow):
            actions._focus_window(FP["hwnd"])  # 不抛 = 成功

    def test_normal_set_foreground_unchanged(self):
        gui = self._gui(foreground=FP["hwnd"], raises=False)
        with mock.patch("win32gui.IsWindow", gui.IsWindow), \
                mock.patch("win32gui.IsIconic", gui.IsIconic), \
                mock.patch("win32gui.SetForegroundWindow", wraps=gui.SetForegroundWindow) as set_fg:
            actions._focus_window(FP["hwnd"])
        set_fg.assert_called_once_with(FP["hwnd"])


if __name__ == "__main__":
    unittest.main()
