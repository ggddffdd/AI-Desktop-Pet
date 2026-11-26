# -*- coding: utf-8 -*-
"""v0.50.0 find_text_on_screen 接线判据（改坏必红）。

工具本体是 app/ui_actions.py 的 _validate_find_text / _execute_find_text，
纯逻辑在 tests/test_v050_screen_text.py；这里只测接线：参数校验、窗口绑定、
权限开关、执行结果结构、以及「只读——绝不点击」的源码约束。
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import capabilities, ocr, screen_text, ui_actions  # noqa: E402

TITLE = "V050 找文字测试窗口"
FP = {"hwnd": 4321, "pid": 100, "process": "Weixin.exe", "title": TITLE}


def _line(text, x, y, w=120, h=24):
    return {"text": text, "x": x, "y": y, "w": w, "h": h, "cx": x + w // 2, "cy": y + h // 2}


def _scan(found_lines=(), bounds=(0, 0, 800, 600)):
    lines = list(found_lines)
    return {"bounds": bounds, "by_scale": {2: lines, 3: list(lines), 4: list(lines)}}


class _Policy:
    """只带本测试关心的开关的最小策略对象。"""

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


class RegistrationTests(unittest.TestCase):
    def test_registered_readonly_normal_risk(self):
        self.assertIn("find_text_on_screen", capabilities.action_names())
        self.assertFalse(capabilities.is_high_risk("find_text_on_screen"))
        self.assertEqual(capabilities._ACTION_META["find_text_on_screen"], ("normal", "window", False))
        self.assertIn("find_text_on_screen", capabilities._UI_ACTIONS)

    def test_engine_tables_all_wired(self):
        for table in ("_VALIDATORS", "_REVALIDATORS", "_EXECUTORS", "_VERIFIERS"):
            self.assertIn("find_text_on_screen", getattr(ui_actions, table), table)
        self.assertIn("find_text_on_screen", ui_actions._READ_ACTIONS)

    def test_tool_spec_shape(self):
        spec = capabilities._ACTION_TOOLS_BY_NAME["find_text_on_screen"]["function"]
        self.assertEqual(spec["parameters"]["required"], ["title", "text"])
        self.assertEqual(
            sorted(spec["parameters"]["properties"]),
            ["region", "text", "title"],
        )
        self.assertIn("Never clicks or types", spec["description"])

    def test_brain_action_names_includes_it(self):
        self.assertIn("find_text_on_screen", capabilities.brain_action_names())


class ToggleTests(unittest.TestCase):
    def test_follows_read_ui_tree_switch(self):
        policy = capabilities.PermissionPolicy.__new__(capabilities.PermissionPolicy)
        policy.__dict__.update(_Policy().__dict__)
        policy.check_toggle("find_text_on_screen")
        policy.__dict__.update(_Policy(allow_read_ui_tree=False).__dict__)
        with self.assertRaisesRegex(capabilities.PermissionDenied, "find_text_on_screen"):
            policy.check_toggle("find_text_on_screen")

    def test_ui_mode_off_rejects(self):
        policy = capabilities.PermissionPolicy.__new__(capabilities.PermissionPolicy)
        policy.__dict__.update(_Policy(ui_mode="off").__dict__)
        with self.assertRaisesRegex(capabilities.PermissionDenied, "整体关闭"):
            policy.check_toggle("find_text_on_screen")


class ValidateTests(unittest.TestCase):
    def _validate(self, arguments):
        with mock.patch.object(ui_actions, "_find_window_by_title", return_value=FP["hwnd"]), \
                mock.patch.object(ui_actions, "_window_fingerprint", return_value=dict(FP)):
            return ui_actions.validate("find_text_on_screen", arguments)

    def test_requires_title(self):
        with self.assertRaisesRegex(ValueError, "必须指定目标窗口标题"):
            self._validate({"text": "搜索"})

    def test_unknown_window_rejected(self):
        with mock.patch.object(ui_actions, "_find_window_by_title", return_value=None):
            with self.assertRaisesRegex(ValueError, "找不到标题匹配的窗口"):
                ui_actions.validate("find_text_on_screen", {"title": "不存在", "text": "搜索"})

    def test_requires_text_and_rejects_control_chars(self):
        with self.assertRaisesRegex(ValueError, "要找哪个会话"):
            self._validate({"title": TITLE, "text": "  "})
        with self.assertRaisesRegex(ValueError, "控制字符"):
            self._validate({"title": TITLE, "text": "搜\x00索"})

    def test_rejects_bad_region_and_non_dict(self):
        with self.assertRaisesRegex(ValueError, "不认识的区域"):
            self._validate({"title": TITLE, "text": "搜索", "region": "middle"})
        with self.assertRaisesRegex(ValueError, "必须指定目标窗口标题"):
            self._validate(["not", "a", "dict"])

    def test_success_returns_bound_value(self):
        label, value = self._validate({"title": " " + TITLE + " ", "text": " 文件传输助手 ", "region": "top"})
        self.assertIn("只读：截图识别，不点击、不输入", label)
        self.assertIn("文件传输助手", label)
        self.assertEqual(value["text"], "文件传输助手")
        self.assertEqual(value["region"], "top")
        for key in ("hwnd", "pid", "process", "title"):
            self.assertEqual(value[key], FP[key])

    def test_region_defaults_to_full(self):
        _label, value = self._validate({"title": TITLE, "text": "搜索"})
        self.assertEqual(value["region"], "full")

    def test_revalidate_uses_window_fingerprint(self):
        with mock.patch.object(ui_actions, "_check_fingerprint", side_effect=ValueError("目标窗口已变化（title），请重新确认")):
            with self.assertRaisesRegex(ValueError, "已变化"):
                ui_actions.revalidate("find_text_on_screen", dict(FP, text="搜索", region="full"))


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        self.patches = [
            mock.patch.object(ui_actions, "_check_fingerprint", return_value=dict(FP)),
            mock.patch.object(ui_actions, "_capture_evidence", return_value={"ok": True, "image": "data:image/jpeg;base64,AA"}),
            mock.patch.object(ui_actions.win32gui, "GetForegroundWindow", return_value=FP["hwnd"]),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def _run(self, scan, value=None):
        value = value or dict(FP, text="文件传输助手", region="full")
        with mock.patch.object(ui_actions, "_scan_window", return_value=scan) as scan_mock:
            return ui_actions.execute("find_text_on_screen", value), scan_mock

    def test_found_returns_screen_center(self):
        result, scan_mock = self._run(_scan([_line("文 件 传 输 助 手", 200, 300, w=160, h=24)], bounds=(10, 20, 800, 600)))
        scan_mock.assert_called_once_with(FP["hwnd"])
        self.assertTrue(result["found"])
        self.assertFalse(result["ambiguous"])
        self.assertEqual(result["center"], {"x": 280, "y": 312})
        self.assertEqual(result["box"], [200, 300, 160, 24])
        self.assertEqual(result["client_area"], [10, 20, 800, 600])
        self.assertIn("找到", result["summary"])
        self.assertIn("点击仍要单独确认", result["note"])  # note 明确点击仍需单独确认
        self.assertIn("center", result["note"])

    def test_not_found_has_no_center(self):
        # 有读得不像的候选（相似度低于下限）但没找到：同样不能给坐标。
        result, _ = self._run(_scan([_line("文亻制专输助手", 0, 0)]))
        self.assertFalse(result["found"])
        self.assertTrue(result["candidates"])
        self.assertIsNone(result["center"])
        self.assertIsNone(result["box"])
        self.assertIn("没有认出", result["summary"])

    def test_ambiguous_has_no_center(self):
        result, _ = self._run(_scan([_line("文件传输助手", 0, 0), _line("文件传输助手", 0, 300)]))
        self.assertFalse(result["found"])
        self.assertTrue(result["ambiguous"])
        self.assertIsNone(result["center"])
        self.assertIn("分不清", result["summary"])

    def test_candidates_only_carry_text_score_and_position(self):
        result, _ = self._run(_scan([_line("文件传蝓助手", 0, 0)]))
        self.assertEqual(result["candidates"], [{"text": "文件传蝓助手", "score": 0.8333, "x": 60, "y": 12}])

    def test_region_passed_to_locate(self):
        scan = _scan([_line("文件传输助手", 0, 500)], bounds=(0, 0, 800, 600))
        with mock.patch.object(screen_text, "locate", wraps=screen_text.locate) as locate:
            result, _ = self._run(scan, dict(FP, text="文件传输助手", region="top"))
        self.assertEqual(locate.call_args.kwargs["region"], (0, 0, 800, 108))
        self.assertFalse(result["found"])

    def test_bring_window_to_front_when_not_foreground(self):
        with mock.patch.object(ui_actions.win32gui, "GetForegroundWindow", return_value=999), \
                mock.patch.object(ui_actions, "_ensure_foreground") as ensure:
            self._run(_scan([_line("文件传输助手", 0, 0)]))
        ensure.assert_called_once_with(FP["hwnd"])

    def test_no_foreground_switch_when_already_front(self):
        with mock.patch.object(ui_actions, "_ensure_foreground") as ensure:
            self._run(_scan([_line("文件传输助手", 0, 0)]))
        ensure.assert_not_called()

    def test_fingerprint_checked_before_scanning(self):
        with mock.patch.object(ui_actions, "_check_fingerprint", side_effect=ValueError("确认数据已损坏")), \
                mock.patch.object(ui_actions, "_scan_window") as scan_mock:
            with self.assertRaisesRegex(ValueError, "已损坏"):
                ui_actions.execute("find_text_on_screen", dict(FP, text="搜索", region="full"))
        scan_mock.assert_not_called()

    def test_ocr_failure_propagates_as_value_error(self):
        with mock.patch.object(ui_actions, "_scan_window", side_effect=ocr.OcrError("Windows OCR 识别失败：x")):
            with self.assertRaisesRegex(ValueError, "识别失败"):
                ui_actions.execute("find_text_on_screen", dict(FP, text="搜索", region="full"))


class CaptureWindowImageTests(unittest.TestCase):
    def test_client_rect_mapped_to_screen_and_grabbed_unchanged(self):
        fake_gui = mock.Mock()
        fake_gui.GetClientRect.return_value = (0, 0, 640, 480)
        fake_gui.ClientToScreen.side_effect = lambda hwnd, pt: (pt[0] + 100, pt[1] + 50)
        image = mock.Mock()
        image.convert.return_value = image
        with mock.patch.object(ui_actions, "_WIN", True), mock.patch.object(ui_actions, "win32gui", fake_gui), \
                mock.patch("PIL.ImageGrab.grab", return_value=image) as grab:
            result, bounds = ui_actions._capture_window_image(77)
        grab.assert_called_once_with(bbox=(100, 50, 740, 530), all_screens=True)
        self.assertIs(result, image)
        self.assertEqual(bounds, (100, 50, 640, 480))

    def test_minimized_window_rejected(self):
        fake_gui = mock.Mock()
        fake_gui.GetClientRect.return_value = (0, 0, 0, 0)
        fake_gui.ClientToScreen.side_effect = lambda hwnd, pt: pt
        with mock.patch.object(ui_actions, "_WIN", True), mock.patch.object(ui_actions, "win32gui", fake_gui), \
                mock.patch("PIL.ImageGrab.grab") as grab:
            with self.assertRaisesRegex(ValueError, "没有可见区域"):
                ui_actions._capture_window_image(77)
        grab.assert_not_called()

    def test_scan_window_uses_configured_engine_and_scales(self):
        image = mock.Mock(width=400, height=300)
        fake = mock.Mock()
        with mock.patch.object(ui_actions, "_capture_window_image", return_value=(image, (5, 6, 400, 300))), \
                mock.patch.object(ui_actions, "_ocr_engine_name", return_value="windows"), \
                mock.patch.object(ocr, "recognize_with_boxes", fake), \
                mock.patch.object(screen_text, "scan", return_value={"bounds": (5, 6, 400, 300), "by_scale": {}}) as scan:
            ui_actions._scan_window(77)
        scan.assert_called_once_with(
            image, (5, 6),
            scales=ocr.engine_scales("windows"),
            recognizer=mock.ANY, upscaler=ui_actions._upscale,
        )
        kwargs = scan.call_args.kwargs
        # recognizer 必须把引擎名绑死进去，不能让底层再自己挑。
        self.assertIs(kwargs["recognizer"].func, fake)
        self.assertEqual(kwargs["recognizer"].keywords, {"engine": "windows"})

    def test_scan_window_default_engine_is_rapid(self):
        image = mock.Mock(width=400, height=300)
        fake = mock.Mock()
        with mock.patch.object(ui_actions, "_capture_window_image", return_value=(image, (5, 6, 400, 300))), \
                mock.patch.object(ui_actions, "_ocr_engine_name", return_value="rapid"), \
                mock.patch.object(ocr, "recognize_with_boxes", fake), \
                mock.patch.object(screen_text, "scan", return_value={"bounds": (5, 6, 400, 300), "by_scale": {}}) as scan:
            ui_actions._scan_window(77)
        kwargs = scan.call_args.kwargs
        self.assertEqual(kwargs["scales"], ocr.engine_scales("rapid"))
        self.assertEqual(kwargs["recognizer"].keywords, {"engine": "rapid"})

    def test_ocr_engine_name_reads_config_and_normalizes(self):
        cfg = {"system": {"ocr_engine": " Windows "}}
        with mock.patch("app.config.load", return_value=cfg):
            self.assertEqual(ui_actions._ocr_engine_name(), "windows")
        with mock.patch("app.config.load", return_value={}):
            self.assertEqual(ui_actions._ocr_engine_name(), ocr.DEFAULT_ENGINE)
        with mock.patch("app.config.load", side_effect=RuntimeError("boom")):
            self.assertEqual(ui_actions._ocr_engine_name(), ocr.DEFAULT_ENGINE)

    def test_ocr_engine_name_rejects_unknown(self):
        with mock.patch("app.config.load", return_value={"system": {"ocr_engine": "paddle"}}):
            with self.assertRaisesRegex(ocr.OcrError, "不认识的识别引擎"):
                ui_actions._ocr_engine_name()

    def test_upscale_doubles_both_axes(self):
        image = mock.Mock(width=400, height=300)
        upscaled = ui_actions._upscale(image, 2)
        image.resize.assert_called_once_with((800, 600), mock.ANY)
        self.assertIs(upscaled, image.resize.return_value)


class SourceAnchorTests(unittest.TestCase):
    def test_execute_never_clicks_or_types(self):
        import inspect
        for function in (ui_actions._execute_find_text, ui_actions._scan_window, ui_actions._capture_window_image):
            source = inspect.getsource(function)
            self.assertNotIn("mouse.click", source, function.__name__)
            self.assertNotIn("send_keys", source, function.__name__)
            self.assertNotIn("type_keys", source, function.__name__)

    def test_confirm_text_says_readonly(self):
        import inspect
        source = inspect.getsource(ui_actions._validate_find_text)
        self.assertIn("不点击、不输入", source)

    def test_action_name_list_includes_it(self):
        from app import actions
        self.assertIn("find_text_on_screen", actions.ACTION_NAMES)


if __name__ == "__main__":
    unittest.main()
