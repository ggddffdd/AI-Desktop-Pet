"""v0.82.0 桌面操控补齐：list_windows + 键鼠原语判据（改坏必红）。

判据：
1. list_windows 只读列举：query/limit、红区进程过滤、零尺寸/空标题过滤、探针注入。
2. window_control 精确标题：精确匹配 + 唯一命中 + 红区过滤；revalidate 标题变化拒绝。
3. 键鼠原语（scroll/drag/double/right）：参数边界 + 几何基线 + 三段复核（validate/
   revalidate/execute）红区与漂移拒绝；护栏与 mouse_click 同源。
4. 接线：工具数 103、中文标签、路由核心集、坐标点击权限闸、高风险清单。
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import capabilities, system_actions, ui_actions, actions
from app.brain import prompts, tool_routes

_GEO = {
    "screen": [1920, 1080], "dpi": 96, "work_area": [0, 0, 1920, 1040],
    "window_rect": [100, 100, 500, 400], "monitor": 1,
}
_FP = {"hwnd": 12345, "pid": 4321, "process": "notepad.exe", "title": "记事本"}


def _probe_rows():
    return [
        {"hwnd": 1, "title": "微信", "class": "WeChatMainWnd", "process": "WeChat.exe",
         "rect": [0, 0, 800, 600]},
        {"hwnd": 2, "title": "记事本 - 报价.txt", "class": "Notepad", "process": "notepad.exe",
         "rect": [100, 100, 500, 400]},
        {"hwnd": 3, "title": "管理员: C:\\Windows\\System32\\cmd.exe",
         "class": "ConsoleWindowClass", "process": "cmd.exe", "rect": [0, 0, 100, 100]},
        {"hwnd": 4, "title": "任务管理器", "class": "#32770", "process": "Taskmgr.exe",
         "rect": [0, 0, 200, 200]},
        {"hwnd": 5, "title": "", "class": "Static", "process": "explorer.exe",
         "rect": [0, 0, 100, 100]},
        {"hwnd": 6, "title": "零尺寸", "class": "Panel", "process": "foo.exe",
         "rect": [10, 10, 10, 10]},
    ]


class ListWindowsTests(unittest.TestCase):
    def test_basic_enumeration_filters_red_zones(self):
        r = system_actions.list_windows(probe=_probe_rows)
        titles = [w["title"] for w in r["windows"]]
        self.assertEqual(titles, ["微信", "记事本 - 报价.txt"])
        self.assertEqual(r["count"], 2)
        self.assertEqual(r["total_matches"], 2)

    def test_query_filter_case_insensitive(self):
        r = system_actions.list_windows(query="记事", probe=_probe_rows)
        self.assertEqual([w["title"] for w in r["windows"]], ["记事本 - 报价.txt"])
        r2 = system_actions.list_windows(query="wechat", probe=_probe_rows)
        self.assertEqual([w["title"] for w in r2["windows"]], ["微信"])

    def test_limit_respected(self):
        r = system_actions.list_windows(limit=1, probe=_probe_rows)
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["total_matches"], 2)  # 总数不受 limit 影响

    def test_bad_arguments_rejected(self):
        for bad in (-1, 0, 41, True):
            with self.assertRaises(ValueError):
                system_actions.list_windows(limit=bad, probe=_probe_rows)
        with self.assertRaises(ValueError):
            system_actions.list_windows(query="x" * 200, probe=_probe_rows)

    def test_invalid_probe_result_rejected(self):
        with self.assertRaises(ValueError):
            system_actions.list_windows(probe=lambda: "not a list")

    def test_readonly_branch_wiring(self):
        from app import ai_client
        fake_probes = []
        with patch.object(system_actions, "_window_probe",
                          side_effect=lambda: (lambda: _probe_rows())):
            result = ai_client.run_readonly_tool("list_windows", {"query": "微信"})
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["windows"][0]["title"], "微信")


class WindowExactTitleTests(unittest.TestCase):
    def test_find_exact_title_argument_bounds(self):
        self.assertIsNone(system_actions._find_window_by_exact_title(""))
        self.assertIsNone(system_actions._find_window_by_exact_title("x" * 300))

    def test_revalidate_rejects_title_change(self):
        # 精确标题目标在 revalidate 时必须复核 hwnd 实时标题仍匹配
        value = {"target": "记事本 - 报价.txt", "action": "minimize", "hwnd": 999}
        with patch.dict("sys.modules", {
            "win32gui": type("M", (), {
                "IsWindow": staticmethod(lambda h: True),
                "IsWindowVisible": staticmethod(lambda h: True),
                "GetClassName": staticmethod(lambda h: "Notepad"),
                "GetWindowText": staticmethod(lambda h: "记事本 - 已改标题.txt"),
            })()
        }):
            with self.assertRaises(ValueError):
                system_actions.revalidate("window_control", value)


class UiActionsFindWindowByTitleTests(unittest.TestCase):
    """v0.92.0 修复：ui_actions._find_window_by_title 补唯一性校验。

    被 mouse_click/mouse_scroll/mouse_drag/mouse_double_click/mouse_right_click
    共用，桌面存在多个同标题窗口时绝不能悄悄选第一个——这里直接模拟
    ui_actions 模块级的 win32gui，核对 EnumWindows 多次命中时返回 None。
    """

    def _fake_win32gui(self, titles_by_hwnd):
        def enum_windows(callback, _):
            for hwnd in list(titles_by_hwnd.keys()):
                if not callback(hwnd, None):
                    break

        return type("FakeWin32Gui", (), {
            "EnumWindows": staticmethod(enum_windows),
            "IsWindowVisible": staticmethod(lambda h: True),
            "GetWindowText": staticmethod(lambda h: titles_by_hwnd.get(h, "")),
        })()

    def test_single_match_returns_hwnd(self):
        fake = self._fake_win32gui({1: "记事本 - 报价.txt", 2: "微信"})
        with patch.object(ui_actions, "_WIN", True), \
             patch.object(ui_actions, "win32gui", fake):
            self.assertEqual(ui_actions._find_window_by_title("记事本 - 报价.txt"), 1)

    def test_no_match_returns_none(self):
        fake = self._fake_win32gui({1: "微信"})
        with patch.object(ui_actions, "_WIN", True), \
             patch.object(ui_actions, "win32gui", fake):
            self.assertIsNone(ui_actions._find_window_by_title("记事本 - 报价.txt"))

    def test_multiple_same_title_returns_none_not_first(self):
        # 核心判据：两个同标题窗口时绝不悄悄选第一个，必须返回 None（和找不到同样
        # 对待，调用方原有的 "if not hwnd: raise ValueError(...)" 判断统一兜底）。
        fake = self._fake_win32gui({1: "无标题 - 记事本", 2: "无标题 - 记事本"})
        with patch.object(ui_actions, "_WIN", True), \
             patch.object(ui_actions, "win32gui", fake):
            self.assertIsNone(ui_actions._find_window_by_title("无标题 - 记事本"))


class _CoordMixin:
    """给键鼠原语测试注入真机几何 + 固定指纹。"""
    def setUp(self):
        patches = [
            patch.object(ui_actions, "_geometry_available", return_value=True),
            patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(_GEO)),
            patch.object(ui_actions, "_check_fingerprint", return_value=dict(_FP)),
            patch.object(ui_actions, "_find_window_by_title", return_value=_FP["hwnd"]),
            patch.object(ui_actions, "_window_fingerprint", return_value=dict(_FP)),
        ]
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in patches])


class MousePrimitiveValidateTests(_CoordMixin, unittest.TestCase):
    def _validate(self, name, args):
        return ui_actions.validate(name, dict(title=_FP["title"], **args))

    def test_scroll_validate_and_direction(self):
        label, value = self._validate("mouse_scroll", {"x": 300, "y": 250, "amount": 3})
        self.assertIn("向下", label)
        self.assertEqual(value["amount"], 3)
        self.assertEqual(value["point"], {"x": 300, "y": 250})
        self.assertIn("geometry", value)
        _l, v = self._validate("mouse_scroll", {"x": 300, "y": 250, "amount": -2})
        self.assertEqual(v["amount"], -2)

    def test_scroll_amount_bounds(self):
        for amount in (0, 11, -11, True, 1.5):
            with self.assertRaises(ValueError):
                self._validate("mouse_scroll", {"x": 300, "y": 250, "amount": amount})

    def test_double_right_validate(self):
        for name in ("mouse_double_click", "mouse_right_click"):
            label, value = self._validate(name, {"x": 300, "y": 250})
            self.assertEqual(value["point"], {"x": 300, "y": 250})

    def test_drag_validate_two_points(self):
        label, value = self._validate("mouse_drag", {
            "from_x": 150, "from_y": 150, "to_x": 400, "to_y": 350})
        self.assertEqual(value["from_point"], {"x": 150, "y": 150})
        self.assertEqual(value["to_point"], {"x": 400, "y": 350})
        self.assertIn("拖拽", label)

    def test_each_point_guard_checked(self):
        # 拖拽终点落在任务栏 → 拒绝
        with self.assertRaises(ValueError):
            self._validate("mouse_drag", {
                "from_x": 150, "from_y": 150, "to_x": 400, "to_y": 1050})
        # 起点落在窗口外 → 拒绝（guard_point 含窗口矩形约束）
        with self.assertRaises(ValueError):
            self._validate("mouse_drag", {
                "from_x": 10, "from_y": 10, "to_x": 400, "to_y": 350})

    def test_non_integer_coordinates_rejected(self):
        for args in ({"x": 1.5, "y": 250}, {"x": True, "y": 250},
                     {"from_x": 150, "from_y": 150, "to_x": "400", "to_y": 350}):
            name = "mouse_drag" if "from_x" in args else "mouse_scroll"
            with self.assertRaises(ValueError):
                self._validate(name, args)


class MousePrimitiveRevalidateTests(_CoordMixin, unittest.TestCase):
    def _roundtrip(self, name, args):
        _label, value = ui_actions.validate(name, dict(title=_FP["title"], **args))
        return ui_actions.revalidate(name, value)

    def test_revalidate_accepts_same_geometry(self):
        for name, args in [
            ("mouse_scroll", {"x": 300, "y": 250, "amount": 2}),
            ("mouse_drag", {"from_x": 150, "from_y": 150, "to_x": 400, "to_y": 350}),
            ("mouse_double_click", {"x": 300, "y": 250}),
            ("mouse_right_click", {"x": 300, "y": 250}),
        ]:
            _label, v = self._roundtrip(name, args)
            self.assertTrue(v["geometry"])

    def test_revalidate_rejects_geometry_drift(self):
        _label, value = ui_actions.validate(
            "mouse_scroll", {"title": _FP["title"], "x": 300, "y": 250, "amount": 2})
        drifted = dict(_GEO, window_rect=[200, 200, 600, 500])  # 窗口移动
        with patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(drifted)):
            with self.assertRaises(ValueError):
                ui_actions.revalidate("mouse_scroll", value)

    def test_mouse_click_revalidate_rejects_geometry_drift(self):
        """`mouse_click` 的复核也必须拦窗口漂移。

        为什么单独补这条：上面那条只测 `mouse_scroll`，而 `mouse_click` 走的是
        **另一条**复核函数 `_revalidate_mouse_click`（坐标点击，不经过公共的
        `_coord_revalidate_common`）。两条实现各写了一遍几何校验，
        所以把 `_revalidate_mouse_click` 里那段 `if not still_valid(...)` 改坏时，
        滚动那条照样红、这条路径却完全没人管 —— 变异打不中（判据盲区）。
        """
        _label, value = ui_actions.validate(
            "mouse_click", {"title": _FP["title"], "x": 300, "y": 250})
        drifted = dict(_GEO, window_rect=[200, 200, 600, 500])  # 窗口移动
        with patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(drifted)):
            with self.assertRaises(ValueError):
                ui_actions.revalidate("mouse_click", value)

    def test_revalidate_rejects_missing_baseline_on_real_machine(self):
        value = {**_FP, "point": {"x": 300, "y": 250}, "amount": 2}
        with self.assertRaises(ValueError):
            ui_actions.revalidate("mouse_scroll", value)


class MousePrimitiveExecuteTests(_CoordMixin, unittest.TestCase):
    def test_execute_scroll(self):
        _label, value = ui_actions.validate(
            "mouse_scroll", {"title": _FP["title"], "x": 300, "y": 250, "amount": 3})
        with patch("pywinauto.mouse.scroll") as scroll:
            result = ui_actions.execute("mouse_scroll", value)
        scroll.assert_called_once_with(coords=(300, 250), wheel_dist=-3)
        self.assertIn("滚动", result["summary"])

    def test_execute_drag_releases_on_failure(self):
        _label, value = ui_actions.validate("mouse_drag", {
            "title": _FP["title"], "from_x": 150, "from_y": 150, "to_x": 400, "to_y": 350})
        with patch("pywinauto.mouse.move") as move, \
             patch("pywinauto.mouse.press") as press, \
             patch("pywinauto.mouse.release") as release:
            move.side_effect = [None, RuntimeError("move failed")]
            with self.assertRaises(RuntimeError):
                ui_actions.execute("mouse_drag", value)
        press.assert_called_once()
        release.assert_called_once()  # 失败也要释放，防鼠标卡住

    def test_execute_double_and_right(self):
        for name, mock_target in [("mouse_double_click", "double_click"),
                                   ("mouse_right_click", "right_click")]:
            _label, value = ui_actions.validate(
                name, {"title": _FP["title"], "x": 300, "y": 250})
            with patch(f"pywinauto.mouse.{mock_target}") as mocked:
                result = ui_actions.execute(name, value)
            mocked.assert_called_once_with(coords=(300, 250))
            self.assertIn("window", result)

    def test_execute_rejects_geometry_drift(self):
        _label, value = ui_actions.validate(
            "mouse_right_click", {"title": _FP["title"], "x": 300, "y": 250})
        drifted = dict(_GEO, window_rect=[200, 200, 600, 500])
        with patch.object(ui_actions, "_coord_probe", lambda hwnd: dict(drifted)), \
             patch("pywinauto.mouse.right_click") as mocked:
            with self.assertRaises(ValueError):
                ui_actions.execute("mouse_right_click", value)
        mocked.assert_not_called()

    def test_verify_still_there(self):
        with patch.object(ui_actions, "_check_fingerprint", return_value=dict(_FP)):
            verified, note = ui_actions.verify("mouse_scroll", dict(_FP))
        # v1.0.8（改判据不删判据）：窗口还在只说明没弄丢目标，滚动是否生效
        # 无法自动断言，必须是 unverifiable，不能记成功。note 仍要报出窗口名。
        self.assertIsNone(verified)
        self.assertIn("记事本", note)
        self.assertIn("不代表动作生效", note)


class WiringTests(unittest.TestCase):
    def test_tool_count_and_labels(self):
        from app import ai_client
        names = [t["function"]["name"] for t in ai_client.TOOLS]
        # v1.0.7 +confirm_fact（候选记忆确认）→ 108；v1.0.26 +resolve_name
        # （转写错字时按读音找本机名字，无新动作）→ 109；
        # v1.0.30 +recent_activity（本机活动时间线）→ 110。
        self.assertEqual(len(names), 110)
        self.assertEqual(len(names), len(set(names)))
        for n in ("list_windows", "mouse_scroll", "mouse_drag",
                  "mouse_double_click", "mouse_right_click"):
            self.assertIn(n, names)
            self.assertIn(n, prompts.TOOL_LABELS)
        # list_windows 是只读工具（不在动作的 ACTION_NAMES）；四个键鼠原语是动作。
        self.assertNotIn("list_windows", actions.ACTION_NAMES)
        for n in ("mouse_scroll", "mouse_drag", "mouse_double_click", "mouse_right_click"):
            self.assertIn(n, actions.ACTION_NAMES)

    def test_routes_core_and_uia(self):
        self.assertIn("list_windows", tool_routes._CORE)
        uia = tool_routes._DOMAINS["uia"]
        for n in ("mouse_scroll", "mouse_drag", "mouse_double_click", "mouse_right_click"):
            self.assertIn(n, uia)

    def test_action_meta_and_high_risk(self):
        for n in ("mouse_scroll", "mouse_drag", "mouse_double_click", "mouse_right_click"):
            self.assertEqual(capabilities._ACTION_META[n], ("high", "input", False))
            self.assertIn(n, capabilities.high_risk_names())

    def test_coordinate_permission_gate(self):
        # 坐标点击档关闭时，四个新动作都被拒（复用 allow_mouse_click）。
        policy = capabilities.PermissionPolicy.__new__(capabilities.PermissionPolicy)
        policy.__dict__.update({
            "allowed_apps": frozenset(), "ui_mode": "uia",
            "allow_browser": True, "allow_browser_skill": True,
            "allow_clipboard": True, "allow_start_menu_apps": True,
            "allow_window_control": True, "allow_media_control": True,
            "allow_file_open": True, "allow_file_write": True, "allow_temp_cleanup": True,
            "allow_end_process": True, "allow_mouse_click": False,
            "allow_send_hotkey": True, "allow_read_ui_tree": True,
            "allow_diagnose_uia": True, "allow_ui_click": True,
            "allow_ui_select": True, "allow_ui_fill": True,
            "allow_ui_read_control": True,
        })
        for n in ("mouse_scroll", "mouse_drag", "mouse_double_click", "mouse_right_click"):
            with self.assertRaisesRegex(capabilities.PermissionDenied, n):
                policy.check_toggle(n)


if __name__ == "__main__":
    unittest.main()
