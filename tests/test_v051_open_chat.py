# -*- coding: utf-8 -*-
"""v0.51.0 open_chat_conversation 接线判据（改坏必红）。

工具本体是 app/ui_actions.py 的 _validate/_execute/_verify_open_chat_conversation，
画面列的纯逻辑在 app/screen_text.py::relative_region(chat-list)。这里测：
注册与风险档、四张表接线、权限闸（复用 mouse_click 档）、确认框文案、
执行链「只在会话列找 → 唯一命中才点 → 几何护栏 → 标题栏验收」、以及绝不发送。
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import capabilities, screen_text, ui_actions  # noqa: E402

TITLE = "V051 会话测试窗口"
FP = {"hwnd": 4321, "pid": 100, "process": "Weixin.exe", "title": TITLE}
WC = {"hwnd": 4321, "title": TITLE, "process": "Weixin.exe", "pid": 100,
      "class_name": "Qt51514QWindowIcon", "visible": True, "rect": (0, 0, 800, 600)}


def _line(text, x, y, w=140, h=26):
    return {"text": text, "x": x, "y": y, "w": w, "h": h, "cx": x + w // 2, "cy": y + h // 2}


def _scan(bounds=(0, 0, 800, 600), lines=()):
    rows = list(lines)
    return {"bounds": bounds, "by_scale": {2: rows, 3: list(rows), 4: list(rows)}}


class _Policy:
    def __init__(self, **overrides):
        self.ui_mode = "uia"
        self.allow_read_ui_tree = True
        self.allow_diagnose_uia = True
        self.allow_send_hotkey = True
        self.allow_ui_click = True
        self.allow_ui_select = True
        self.allow_ui_fill = True
        self.allow_mouse_click = True
        for key, value in overrides.items():
            setattr(self, key, value)


class RegionTests(unittest.TestCase):
    """会话列区域：左侧 38% 宽、搜索框以下（y 从 12% 起）。"""

    def test_chat_list_region_geometry(self):
        x, y, w, h = screen_text.relative_region((100, 200, 800, 600), "chat-list")
        self.assertEqual((x, y), (100, 200 + 72))
        self.assertEqual(w, 304)
        self.assertEqual(h, 600 - 72)

    def test_chat_list_excludes_search_box_row(self):
        region = screen_text.relative_region((0, 0, 800, 600), "chat-list")
        # 搜索框在 y<12%：其中心点不该落进会话列区域。
        self.assertFalse(screen_text.point_in_rect((150, 30), region))
        # 左列会话行的中心点该落进去。
        self.assertTrue(screen_text.point_in_rect((150, 200), region))
        # 聊天正文在右侧 38% 之外：不该落进去。
        self.assertFalse(screen_text.point_in_rect((500, 300), region))


class RegistrationTests(unittest.TestCase):
    def test_registered_high_risk_input(self):
        self.assertIn("open_chat_conversation", capabilities.action_names())
        self.assertTrue(capabilities.is_high_risk("open_chat_conversation"))
        self.assertEqual(capabilities._ACTION_META["open_chat_conversation"], ("high", "input", False))
        self.assertIn("open_chat_conversation", capabilities._UI_ACTIONS)
        self.assertIn("open_chat_conversation", capabilities.brain_action_names())

    def test_engine_tables_all_wired(self):
        for table in ("_VALIDATORS", "_REVALIDATORS", "_EXECUTORS", "_VERIFIERS"):
            self.assertIn("open_chat_conversation", getattr(ui_actions, table), table)
        # 会点开，绝不能被算进「只读」集合。
        self.assertNotIn("open_chat_conversation", ui_actions._READ_ACTIONS)

    def test_tool_spec_shape(self):
        spec = capabilities._ACTION_TOOLS_BY_NAME["open_chat_conversation"]["function"]
        self.assertEqual(spec["parameters"]["required"], ["title", "name"])
        self.assertEqual(sorted(spec["parameters"]["properties"]), ["name", "title"])
        self.assertIn("never types or sends", spec["description"])


class ToggleTests(unittest.TestCase):
    def test_follows_mouse_click_switch(self):
        policy = capabilities.PermissionPolicy.__new__(capabilities.PermissionPolicy)
        policy.__dict__.update(_Policy().__dict__)
        policy.check_toggle("open_chat_conversation")
        policy.__dict__.update(_Policy(allow_mouse_click=False).__dict__)
        with self.assertRaisesRegex(capabilities.PermissionDenied, "open_chat_conversation"):
            policy.check_toggle("open_chat_conversation")

    def test_ui_mode_off_rejects(self):
        policy = capabilities.PermissionPolicy.__new__(capabilities.PermissionPolicy)
        policy.__dict__.update(_Policy(ui_mode="off").__dict__)
        with self.assertRaisesRegex(capabilities.PermissionDenied, "整体关闭"):
            policy.check_toggle("open_chat_conversation")


class ValidateTests(unittest.TestCase):
    def _validate(self, arguments):
        with mock.patch.object(ui_actions, "_find_window_by_title", return_value=FP["hwnd"]), \
                mock.patch.object(ui_actions, "_window_fingerprint", return_value=dict(FP)):
            return ui_actions.validate("open_chat_conversation", arguments)

    def test_requires_title(self):
        with self.assertRaisesRegex(ValueError, "必须指定目标窗口标题"):
            self._validate({"name": "文件传输助手"})

    def test_unknown_window_rejected(self):
        with mock.patch.object(ui_actions, "_find_window_by_title", return_value=None):
            with self.assertRaisesRegex(ValueError, "找不到标题匹配的窗口"):
                ui_actions.validate("open_chat_conversation", {"title": "不存在", "name": "文件传输助手"})

    def test_requires_name_and_rejects_control_chars(self):
        with self.assertRaisesRegex(ValueError, "会话"):
            self._validate({"title": TITLE, "name": "  "})
        with self.assertRaisesRegex(ValueError, "控制字符"):
            self._validate({"title": TITLE, "name": "文件\x00传输助手"})

    def test_label_states_open_only_no_send(self):
        label, value = self._validate({"title": " " + TITLE + " ", "name": " 文件传输助手 "})
        self.assertIn("只打开会话", label)
        self.assertIn("不输入、不发送", label)
        self.assertIn("文件传输助手", label)
        self.assertEqual(value["name"], "文件传输助手")
        # 确认阶段不含坐标——坐标必须执行时现场扫描得出。
        self.assertNotIn("x", value)
        self.assertNotIn("y", value)


class ExecuteTests(unittest.TestCase):
    VALUE = {**FP, "name": "文件传输助手"}

    def test_happy_path_opens_and_verifies_title(self):
        target = _line("文件传输助手", 40, 200)
        hit = {"found": True, "ambiguous": False, "score": 1.0, "votes": 3,
               "best": target, "candidates": [target]}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", side_effect=[_scan(lines=[target]), _scan(lines=[target])]), \
                mock.patch.object(screen_text, "locate", return_value=hit) as locator, \
                mock.patch.object(ui_actions, "_collect_geometry", return_value=WC), \
                mock.patch("app.coord_guard.guard_point", return_value=None), \
                mock.patch("pywinauto.mouse.click") as click, \
                mock.patch.object(ui_actions, "_capture_evidence", return_value="img"), \
                mock.patch.object(ui_actions.time, "sleep"):
            result = ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        click.assert_called_once_with(coords=(110, 213))
        self.assertTrue(result["opened"])
        self.assertIn("标题栏已出现", result["title_note"])
        # locate：第一次在会话列、后续在顶部标题带——都不能用整窗。
        regions = [c.kwargs.get("region") for c in locator.call_args_list]
        self.assertTrue(2 <= len(regions) <= 4)
        self.assertEqual(regions[0], screen_text.relative_region((0, 0, 800, 600), "chat-list"))
        self.assertTrue(all(r == screen_text.relative_region((0, 0, 800, 600), "top")
                            for r in regions[1:]))

    def test_ambiguous_never_clicks(self):
        hit = {"found": False, "ambiguous": True, "score": 0.9, "votes": 3,
               "best": None, "candidates": []}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", return_value=_scan()), \
                mock.patch.object(screen_text, "locate", return_value=hit), \
                mock.patch("pywinauto.mouse.click") as click:
            with self.assertRaisesRegex(ValueError, "分不清"):
                ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        click.assert_not_called()

    def test_not_found_never_clicks(self):
        hit = {"found": False, "ambiguous": False, "score": 0.1, "votes": 0,
               "best": None, "candidates": []}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", return_value=_scan()), \
                mock.patch.object(screen_text, "locate", return_value=hit), \
                mock.patch("pywinauto.mouse.click") as click:
            with self.assertRaisesRegex(ValueError, "没找到"):
                ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        click.assert_not_called()

    def test_not_found_reports_full_scan_and_candidates(self):
        """v0.52.0：动作自己从顶滚到底后仍找不到 → 报已滚格数 + 相近名字给用户核对。"""
        hit = {"found": False, "ambiguous": False, "score": 0.1, "votes": 0,
               "best": None, "candidates": []}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", return_value=_scan()), \
                mock.patch.object(screen_text, "locate", return_value=hit), \
                mock.patch("pywinauto.mouse.click") as click:
            with self.assertRaisesRegex(ValueError, "滚了.*格也没找到"):
                ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        click.assert_not_called()

    def test_guard_rejection_never_clicks(self):
        target = _line("文件传输助手", 40, 200)
        hit = {"found": True, "ambiguous": False, "score": 1.0, "votes": 3,
               "best": target, "candidates": [target]}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", return_value=_scan()), \
                mock.patch.object(screen_text, "locate", return_value=hit), \
                mock.patch.object(ui_actions, "_collect_geometry", return_value=WC), \
                mock.patch("app.coord_guard.guard_point", return_value="落在关闭按钮红区"), \
                mock.patch("pywinauto.mouse.click") as click:
            with self.assertRaisesRegex(ValueError, "护栏拒绝"):
                ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        click.assert_not_called()

    def test_no_geometry_never_clicks(self):
        target = _line("文件传输助手", 40, 200)
        hit = {"found": True, "ambiguous": False, "score": 1.0, "votes": 3,
               "best": target, "candidates": [target]}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", return_value=_scan()), \
                mock.patch.object(screen_text, "locate", return_value=hit), \
                mock.patch.object(ui_actions, "_collect_geometry", return_value=None), \
                mock.patch("pywinauto.mouse.click") as click:
            with self.assertRaisesRegex(ValueError, "无法采集屏幕几何"):
                ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        click.assert_not_called()

    def test_title_retry_recovers_single_ocr_miss(self):
        """顶部 OCR 偶发单次读不出：第二次认出时仍判 opened（实测会偶发漏一次）。"""
        target = _line("文件传输助手", 40, 200)
        hit = {"found": True, "ambiguous": False, "score": 1.0, "votes": 3,
               "best": target, "candidates": [target]}
        miss = {"found": False, "ambiguous": False, "score": 0.1, "votes": 0,
                "best": None, "candidates": []}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", side_effect=[_scan(lines=[target])] + [_scan()] * 3), \
                mock.patch.object(screen_text, "locate", side_effect=[hit, miss, hit]), \
                mock.patch.object(ui_actions, "_collect_geometry", return_value=WC), \
                mock.patch("app.coord_guard.guard_point", return_value=None), \
                mock.patch("pywinauto.mouse.click"), \
                mock.patch.object(ui_actions, "_capture_evidence", return_value="img"), \
                mock.patch.object(ui_actions.time, "sleep"):
            result = ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        self.assertTrue(result["opened"])
        self.assertIn("标题栏已出现", result["title_note"])

    def test_title_not_confirmed_reports_honestly(self):
        """点了但标题带没认出：opened=False，如实说明，绝不谎称成功。"""
        target = _line("文件传输助手", 40, 200)
        hit = {"found": True, "ambiguous": False, "score": 1.0, "votes": 3,
               "best": target, "candidates": [target]}
        miss = {"found": False, "ambiguous": False, "score": 0.1, "votes": 0,
                "best": None, "candidates": []}
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)), \
                mock.patch.object(ui_actions, "_WIN", False), \
                mock.patch.object(ui_actions, "_scan_window", side_effect=[_scan(lines=[target])] + [_scan()] * 3), \
                mock.patch.object(screen_text, "locate", side_effect=[hit, miss, miss, miss]), \
                mock.patch.object(ui_actions, "_collect_geometry", return_value=WC), \
                mock.patch("app.coord_guard.guard_point", return_value=None), \
                mock.patch("pywinauto.mouse.click") as click, \
                mock.patch.object(ui_actions, "_capture_evidence", return_value="img"), \
                mock.patch.object(ui_actions.time, "sleep"):
            result = ui_actions.execute("open_chat_conversation", dict(self.VALUE))
        click.assert_called_once()
        self.assertFalse(result["opened"])
        self.assertIn("没认出", result["title_note"])


if __name__ == "__main__":
    unittest.main()
