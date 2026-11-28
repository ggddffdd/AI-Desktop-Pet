"""v0.62.0 阶段 2 第五包：看图点字一步式（改坏必红）。

覆盖：schema 不暴露坐标、危险词拒绝、歧义停手、几何护栏 fail closed、
点后核对三档（强核对/弱变化/未确认）。纯函数与注入探针，不碰真机。
"""
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ai_client, capabilities, ui_actions


def _scan(lines):
    """构造 screen_text.scan 结构：单倍数、每行带 box/中心点。"""
    rows = []
    for i, text in enumerate(lines):
        x, y, w, h = 10, 10 + i * 30, 100, 20
        rows.append({
            "text": text, "x": x, "y": y, "w": w, "h": h,
            "cx": x + w / 2, "cy": y + h / 2,
            "readings": [text],
        })
    return {"bounds": (0, 0, 800, 600), "by_scale": {1: rows}}


class SchemaTests(unittest.TestCase):
    def test_action_registered_high_risk(self):
        self.assertIn("click_text_in_window", capabilities.action_names())
        self.assertTrue(capabilities.is_high_risk("click_text_in_window"))

    def test_no_coordinate_in_schema(self):
        spec = next(
            s for s in ai_client.TOOLS
            if s["function"]["name"] == "click_text_in_window"
        )
        props = spec["function"]["parameters"]["properties"]
        self.assertNotIn("x", props)
        self.assertNotIn("y", props)
        self.assertIn("title", props)
        self.assertIn("text", props)
        self.assertIn("expect_text", props)
        self.assertEqual(spec["function"]["parameters"]["required"], ["title", "text"])

    def test_uses_mouse_click_permission(self):
        policy = capabilities.policy_from_config({
            "permissions": {"allow_mouse_click": False, "ui_mode": "confirmed"}
        })
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("click_text_in_window", {"title": "x", "text": "y"})

    def test_ui_mode_off_blocks_it(self):
        """必须在 UI 动作集合里——ui_mode=off 的整机总闸才会拦住它。"""
        self.assertIn("click_text_in_window", capabilities._UI_ACTIONS)
        policy = capabilities.policy_from_config({
            "permissions": {"allow_mouse_click": True, "ui_mode": "off"}
        })
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("click_text_in_window", {"title": "x", "text": "y"})


class DangerousWordTests(unittest.TestCase):
    def test_dangerous_labels_refused(self):
        for word in ("发送", "删除", "支付", "卸载", "提交订单"):
            with self.subTest(word=word):
                args = {"title": "W", "text": word}
                with mock.patch.object(ui_actions, "_find_window_by_title", return_value=1), \
                     mock.patch.object(ui_actions, "_window_fingerprint", return_value={
                         "hwnd": 1, "pid": 2, "process": "app.exe", "title": "W"
                     }):
                    with self.assertRaises(ValueError) as ctx:
                        ui_actions._validate_click_text_in_window(args)
                    self.assertIn("拒绝", str(ctx.exception))

    def test_safe_label_accepted(self):
        with mock.patch.object(ui_actions, "_find_window_by_title", return_value=1), \
             mock.patch.object(ui_actions, "_window_fingerprint", return_value={
                 "hwnd": 1, "pid": 2, "process": "app.exe", "title": "W"
             }):
            label, value = ui_actions._validate_click_text_in_window(
                {"title": "W", "text": "文件", "expect_text": "新建"}
            )
        self.assertIn("文件", label)
        self.assertNotIn("x", value)
        self.assertNotIn("y", value)
        self.assertEqual(value["expect_text"], "新建")


class VerifyClassificationTests(unittest.TestCase):
    """点后核对三档：纯函数，直接喂 scan 结构。"""

    def test_strong_verify_expect_text_found(self):
        before = _scan(["文件"])
        after = _scan(["文件", "新建"])
        verified, note = ui_actions._classify_click_verify(
            before, after, "文件", "full", "新建"
        )
        self.assertIs(verified, True)
        self.assertIn("核对通过", note)

    def test_expect_text_missing_is_false(self):
        before = _scan(["文件"])
        after = _scan(["文件", "打开"])
        verified, note = ui_actions._classify_click_verify(
            before, after, "文件", "full", "保存成功"
        )
        self.assertIs(verified, False)
        self.assertIn("未确认", note)

    def test_no_expect_scene_changed_is_partial(self):
        before = _scan(["文件"])
        after = _scan(["文件", "新建"])
        verified, note = ui_actions._classify_click_verify(
            before, after, "文件", "full", None
        )
        self.assertEqual(verified, "partial")
        self.assertIn("未确认", note)

    def test_no_expect_no_change_is_false(self):
        before = _scan(["文件"])
        after = _scan(["文件"])
        verified, note = ui_actions._classify_click_verify(
            before, after, "文件", "full", None
        )
        self.assertIs(verified, False)
        self.assertIn("没有变化", note)


class ExecuteGuardTests(unittest.TestCase):
    """执行阶段：歧义停手 + 几何护栏 fail closed（都不产生点击）。"""

    def _fp(self):
        return {"hwnd": 1, "pid": 2, "process": "app.exe", "title": "W"}

    def test_ambiguous_stops_without_click(self):
        found = {
            "found": False, "ambiguous": True, "votes": 2,
            "best": {"text": "文件", "cx": 50, "cy": 20},
            "candidates": [
                {"text": "文件", "cx": 50, "cy": 20, "score": 1.0},
                {"text": "文件", "cx": 50, "cy": 80, "score": 1.0},
            ],
        }
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=self._fp()), \
             mock.patch.object(ui_actions, "_WIN", False), \
             mock.patch.object(ui_actions, "_scan_window", return_value=_scan(["文件", "文件"])), \
             mock.patch.object(ui_actions, "screen_text") as st, \
             mock.patch("pywinauto.mouse.click") as click:
            st.relative_region.return_value = None
            st.locate.return_value = found
            result = ui_actions._execute_click_text_in_window(
                {"text": "文件", "region": "full", **self._fp()}
            )
        self.assertFalse(result["clicked"])
        self.assertTrue(result["ambiguous"])
        click.assert_not_called()

    def test_geometry_rejection_stops_without_click(self):
        found = {
            "found": True, "ambiguous": False, "votes": 2,
            "best": {"text": "文件", "cx": 9999, "cy": 9999},
            "candidates": [],
        }
        with mock.patch.object(ui_actions, "_check_fingerprint", return_value=self._fp()), \
             mock.patch.object(ui_actions, "_WIN", False), \
             mock.patch.object(ui_actions, "_scan_window", return_value=_scan(["文件"])), \
             mock.patch.object(ui_actions, "_collect_geometry", return_value={"screen": [0, 0, 800, 600]}), \
             mock.patch.object(ui_actions, "coord_guard") as guard, \
             mock.patch.object(ui_actions, "screen_text") as st, \
             mock.patch("pywinauto.mouse.click") as click:
            st.relative_region.return_value = None
            st.locate.return_value = found
            guard.guard_point.return_value = "坐标落在屏幕之外"
            with self.assertRaises(ValueError) as ctx:
                ui_actions._execute_click_text_in_window(
                    {"text": "文件", "region": "full", **self._fp()}
                )
            self.assertIn("几何护栏拒绝", str(ctx.exception))
        click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
