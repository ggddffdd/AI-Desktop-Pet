"""L2 UIA 逐类放量判据：类型白名单、读值只读、UIA 残缺的用户退路。"""
import os
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import capabilities, uia_guidance, ui_actions


def _control(control_type, name="", auto_id="", clicks=None):
    element = types.SimpleNamespace(
        control_type=control_type, name=name, automation_id=auto_id,
        enabled=True, visible=True,
        rectangle=types.SimpleNamespace(left=0, top=0, right=10, bottom=10),
        is_password=False,
    )

    class FakeControl:
        def __init__(self):
            self.element_info = element

        def click_input(self):
            if clicks is not None:
                clicks.append(name or auto_id or control_type)

        def set_focus(self):
            pass

        def type_keys(self, text):
            pass

        def iface_value(self):
            return None

    return FakeControl()


def _fake_window(fp, controls):
    hwnd = fp["hwnd"]

    def window(handle, stage="read", process=None):
        assert int(handle) == int(hwnd)
        return types.SimpleNamespace(
            descendants=lambda *_args, **_kwargs: list(controls)
        )

    return window


def _fp(**overrides):
    base = {"hwnd": 12345, "pid": 4321, "process": "notepad.exe",
            "title": "记事本 - 测试.txt"}
    base.update(overrides)
    return base


class TypeWhitelistTests(unittest.TestCase):
    """每类动作只碰自己那一类控件；改松必红。"""

    def test_select_allows_menu_tree_table_list(self):
        for kind in ("MenuItem", "TreeItem", "DataItem", "ListItem", "TabItem", "CheckBox"):
            with self.subTest(kind=kind):
                self.assertTrue(uia_guidance.type_allowed("ui_select", kind))

    def test_select_refuses_button_edit_and_unknown(self):
        for kind in ("Button", "Edit", "Document", "Unknown", "", None):
            with self.subTest(kind=kind):
                self.assertFalse(uia_guidance.type_allowed("ui_select", kind))

    def test_fill_only_text_inputs(self):
        self.assertTrue(uia_guidance.type_allowed("ui_fill", "Edit"))
        self.assertTrue(uia_guidance.type_allowed("ui_fill", "document"))
        self.assertTrue(uia_guidance.type_allowed("ui_fill", "ComboBox"))
        self.assertFalse(uia_guidance.type_allowed("ui_fill", "Button"))
        self.assertFalse(uia_guidance.type_allowed("ui_fill", "TreeItem"))

    def test_unknown_action_fails_closed(self):
        self.assertFalse(uia_guidance.type_allowed("mouse_click", "Button"))

    def test_find_control_refuses_type_drift(self):
        fp = _fp()
        control = _control("Edit", name="搜索框")
        with patch.object(ui_actions, "_check_fingerprint", return_value=fp), \
             patch.object(ui_actions, "_uia_window", _fake_window(fp, [control])):
            with self.assertRaises(ValueError) as ctx:
                ui_actions._find_control(
                    fp["hwnd"], {"name": "搜索框", "control_type": "Button"}, "ui_click",
                )
        self.assertIn("类型已变化", str(ctx.exception))

    def test_select_refuses_real_button_even_without_type_hint(self):
        fp = _fp()
        control = _control("Button", name="保存")
        with patch.object(ui_actions, "_check_fingerprint", return_value=fp), \
             patch.object(ui_actions, "_uia_window", _fake_window(fp, [control])):
            with self.assertRaises(ValueError) as ctx:
                ui_actions._find_control(fp["hwnd"], {"name": "保存"}, "ui_select")
        self.assertIn("不属于可选择项", str(ctx.exception))

    def test_select_accepts_tree_item(self):
        fp = _fp()
        control = _control("TreeItem", name="下载")
        with patch.object(ui_actions, "_check_fingerprint", return_value=fp), \
             patch.object(ui_actions, "_uia_window", _fake_window(fp, [control])):
            found, summary = ui_actions._find_control(
                fp["hwnd"], {"name": "下载", "control_type": "TreeItem"}, "ui_select",
            )
        self.assertEqual(summary["type"], "TreeItem")
        self.assertIs(found, control)


class ReadOnlyControlTests(unittest.TestCase):
    """读取控件是只读能力，敏感框不读，读不到不冒充成功。"""

    def test_reads_edit_text(self):
        fp = _fp()
        control = _control("Edit", name="当前搜索词")
        with patch.object(ui_actions, "_check_fingerprint", return_value=fp), \
             patch.object(ui_actions, "_uia_window", _fake_window(fp, [control])):
            result = ui_actions._execute_ui_read_control({
                **fp, "locator": {"name": "当前搜索词", "control_type": "Edit"},
            })
        self.assertTrue(result["readable"])
        self.assertEqual(result["text"], "当前搜索词")

    def test_refuses_password_control(self):
        fp = _fp()
        control = _control("Edit", name="密码框")
        control.element_info.is_password = True
        with patch.object(ui_actions, "_check_fingerprint", return_value=fp), \
             patch.object(ui_actions, "_uia_window", _fake_window(fp, [control])):
            with self.assertRaises(ValueError):
                ui_actions._execute_ui_read_control({
                    **fp, "locator": {"name": "密码框"},
                })

    def test_empty_text_is_not_reported_as_verified(self):
        fp = _fp()
        control = _control("Pane", name="")
        with patch.object(ui_actions, "_check_fingerprint", return_value=fp), \
             patch.object(ui_actions, "_uia_window", _fake_window(fp, [control])):
            result = ui_actions._execute_ui_read_control({
                **fp, "locator": {"index": 0},
            })
        self.assertFalse(result["readable"])
        self.assertIn("不算验证", result["summary"])

    def test_validate_refuses_sensitive_name(self):
        with patch.object(ui_actions, "_find_window_by_title", return_value=12345), \
             patch.object(ui_actions, "_window_fingerprint", return_value=_fp()):
            with self.assertRaises(ValueError):
                ui_actions.validate("ui_read_control", {
                    "title": "记事本 - 测试.txt",
                    "locator": {"name": "验证码"},
                })


class UiaDiagnosticTests(unittest.TestCase):
    """Electron/UIA 残缺：说清没动东西，给出用户能执行的退路。"""

    def test_electron_detection(self):
        self.assertTrue(uia_guidance.is_electron_like("JianyingPro.exe"))
        self.assertTrue(uia_guidance.is_electron_like("msedge.exe"))
        self.assertFalse(uia_guidance.is_electron_like("notepad.exe"))

    def test_suggestions_contain_four_paths(self):
        text = uia_guidance.guidance_text(suspected_electron=True)
        for keyword in ("辅助功能", "快捷键", "手动", "试验档坐标点击", "截图只作留证"):
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, text)

    def test_unavailable_message_mentions_no_action_and_manual_path(self):
        text = uia_guidance.unavailable_message("select", process="code.exe")
        self.assertIn("没有执行任何动作", text)
        self.assertIn("手动操作", text)
        self.assertIn("截图只作留证", text)

    def test_diagnose_available_and_broken(self):
        good = uia_guidance.diagnose("notepad.exe", 12, ["Edit", "Button"])
        self.assertTrue(good["available"])
        self.assertEqual(good["control_types"]["Edit"], 1)
        broken = uia_guidance.diagnose("code.exe", 0, [], error="no uia tree")
        self.assertFalse(broken["available"])
        self.assertTrue(broken["suspected_electron"])
        self.assertTrue(any("辅助功能" in s for s in broken["suggestions"]))

    def test_descendants_depth_argument_stays_removed(self):
        """pywinauto 的 depth 会漏深层控件并在部分元素上抛错，别再传回去。"""
        import inspect
        self.assertNotIn("descendants(depth=", inspect.getsource(ui_actions._descendants))

    def test_execute_diagnose_reports_broken_tree_without_clicking(self):
        fp = _fp(process="code.exe")

        def broken_window(handle, stage="read", process=None):
            def descendants(*_args, **_kwargs):
                raise RuntimeError("UIA tree unavailable")
            return types.SimpleNamespace(descendants=descendants)

        with patch.object(ui_actions, "_check_fingerprint", return_value=fp), \
             patch.object(ui_actions, "_uia_window", broken_window):
            result = ui_actions._execute_diagnose_uia(fp)
        self.assertFalse(result["diagnosis"]["available"])
        self.assertIn("辅助功能", result["summary"])
        self.assertIn("没有执行任何动作", result["summary"])


class ValuePatternCompatTests(unittest.TestCase):
    """新版 pywinauto 的 iface_value 是属性，老版是方法，两种都要能用。"""

    def _property_control(self):
        calls = []

        class Pattern:
            CurrentValue = "地址栏真实文本"

            def SetValue(self, text):
                calls.append(("SetValue", text))

        class Control:
            iface_value = Pattern()
            element_info = types.SimpleNamespace(name="地址和搜索栏")

            def set_focus(self):
                calls.append(("focus",))

            def type_keys(self, text):
                calls.append(("keys", text))

        return Control(), calls

    def test_read_uses_value_property_not_label(self):
        control, _ = self._property_control()
        self.assertEqual(ui_actions._read_control_text(control), "地址栏真实文本")

    def test_fill_uses_value_property_without_keyboard(self):
        control, calls = self._property_control()
        ui_actions._uia_fill_text(control, "新文本")
        self.assertEqual(calls, [("SetValue", "新文本")])


class RegistrationAndPolicyTests(unittest.TestCase):
    """新能力必须真注册、默认守规矩、schema 带类型提示。"""

    def test_three_new_actions_registered(self):
        names = set(capabilities.action_names())
        for name in ("diagnose_uia", "ui_read_control", "ui_select"):
            self.assertIn(name, names)

    def test_tool_specs_carry_control_type(self):
        specs = {
            spec["function"]["name"]: spec["function"]["parameters"]
            for spec in capabilities.tool_specs()
        }
        for name in ("ui_click", "ui_fill", "ui_read_control", "ui_select"):
            with self.subTest(name=name):
                locator = specs[name]["properties"]["locator"]["properties"]
                self.assertIn("control_type", locator)

    def test_read_actions_default_on_select_default_off(self):
        policy = capabilities.policy_from_config({"permissions": {}})
        for name in ("diagnose_uia", "ui_read_control"):
            with self.subTest(name=name):
                policy.check_toggle(name)
        with self.assertRaises(capabilities.PermissionDenied):
            policy.check_toggle("ui_select")

    def test_ui_mode_off_denies_read_diagnose_and_select(self):
        policy = capabilities.policy_from_config({
            "permissions": {"ui_mode": "off"}
        })
        for name in ("diagnose_uia", "ui_read_control", "ui_select"):
            with self.subTest(name=name):
                with self.assertRaises(capabilities.PermissionDenied):
                    policy.check_toggle(name)

    def test_select_default_off_but_can_be_enabled(self):
        policy = capabilities.policy_from_config({
            "permissions": {"allow_ui_select": True}
        })
        policy.check_toggle("ui_select")

    def test_revalidate_refuses_forbidden_control_type(self):
        value = {**_fp(), "locator": {"name": "保存", "control_type": "Button"}}
        with self.assertRaises(ValueError):
            ui_actions.revalidate("ui_select", value)


if __name__ == "__main__":
    unittest.main()
