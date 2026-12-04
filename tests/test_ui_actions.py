"""软件操作能力（短板①）测试：护栏为主，关键判据必须"改坏必红"。"""
import os
import sys
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import capabilities, ui_actions


def _fake_win32(hwnd=12345, title="记事本 - 测试.txt", process="notepad.exe",
                pid=4321, class_name="Notepad", visible=True):
    """造 win32gui / win32process 假模块，覆盖窗口定位与指纹所需 API。"""
    gui = types.SimpleNamespace(
        IsWindow=lambda h: bool(h),
        IsWindowVisible=lambda h: visible,
        GetClassName=lambda h: class_name,
        GetWindowText=lambda h: title,
        EnumWindows=lambda cb, _: (cb(hwnd, None), True)[1],
        GetClientRect=lambda h: (0, 0, 100, 100),
        ClientToScreen=lambda h, pt: pt,
        GetWindowRect=lambda h: (0, 0, 100, 100),
    )
    proc = types.SimpleNamespace(
        GetWindowThreadProcessId=lambda h: (1, pid),
    )
    return gui, proc


def _fake_psutil(name="notepad.exe"):
    class _Proc:
        def __init__(self, _pid):
            self._name = name
        def name(self):
            return self._name
    mod = types.SimpleNamespace(Process=_Proc)
    mod.NoSuchProcess = type("NoSuchProcess", (Exception,), {})
    mod.AccessDenied = type("AccessDenied", (Exception,), {})
    return mod


class HotkeyBlacklistTests(unittest.TestCase):
    """危险快捷键黑名单：纯函数判据，改松必红。"""

    def test_blocked_combinations(self):
        for keys in ["Alt+F4", "win+r", "Ctrl+Alt+Delete", "ctrl+shift+esc",
                     "WIN+L", "alt+tab", "Ctrl+Alt+Q"]:
            with self.subTest(keys=keys):
                self.assertTrue(ui_actions._blocked_shortcut(keys))

    def test_safe_combinations_allowed(self):
        for keys in ["Ctrl+S", "ctrl+alt+s", "F5", "Alt+E"]:
            with self.subTest(keys=keys):
                self.assertFalse(ui_actions._blocked_shortcut(keys))

    def test_validate_refuses_blocked_hotkey(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            with self.assertRaises(ValueError) as ctx:
                ui_actions.validate("send_hotkey", {"keys": "Alt+F4", "title": "记事本 - 测试.txt"})
        self.assertIn("危险", str(ctx.exception))

    def test_revalidate_refuses_blocked_hotkey(self):
        value = {"keys": "Alt+F4", "normalized": "alt+f4", "hwnd": 12345,
                 "pid": 4321, "process": "notepad.exe", "title": "记事本 - 测试.txt"}
        with self.assertRaises(ValueError):
            ui_actions.revalidate("send_hotkey", value)

    def test_malformed_hotkey_is_blocked_not_passed(self):
        # 解析不了的按危险处理（fail closed）
        self.assertTrue(ui_actions._blocked_shortcut("ctrl"))
        self.assertTrue(ui_actions._blocked_shortcut(""))


class WindowFingerprintTests(unittest.TestCase):
    """窗口四元指纹：确认后目标变化必须拒绝，改松必红。"""

    def _value(self, **overrides):
        base = {"hwnd": 12345, "pid": 4321, "process": "notepad.exe",
                "title": "记事本 - 测试.txt"}
        base.update(overrides)
        return base

    def test_same_fingerprint_passes(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            label, value = ui_actions.revalidate("ui_click", self._value())
        self.assertEqual(value["hwnd"], 12345)
        self.assertEqual(value["title"], "记事本 - 测试.txt")

    def test_title_changed_refuses(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            with self.assertRaises(ValueError) as ctx:
                ui_actions.revalidate("ui_click", self._value(title="另一个窗口"))
        self.assertIn("变化", str(ctx.exception))

    def test_process_changed_refuses(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            with self.assertRaises(ValueError):
                ui_actions.revalidate("ui_fill", self._value(process="chrome.exe"))

    def test_pid_changed_refuses(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            with self.assertRaises(ValueError):
                ui_actions.revalidate("mouse_click", self._value(pid=9999))

    def test_closed_window_refuses(self):
        gui, proc = _fake_win32(hwnd=0)
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            # 确认值里的 hwnd 用假模块返回的 0（已关闭），IsWindow(0)=False
            with self.assertRaises(ValueError):
                ui_actions.revalidate("ui_click", self._value(hwnd=0))

    def test_red_zone_class_refuses(self):
        gui, proc = _fake_win32(class_name="#32770")
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            with self.assertRaises(ValueError) as ctx:
                ui_actions.revalidate("ui_click", self._value())
        self.assertIn("对话框", str(ctx.exception))

    def test_red_zone_process_refuses(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil("taskmgr.exe")):
            with self.assertRaises(ValueError):
                ui_actions.revalidate("ui_click", self._value())


class SensitiveInputTests(unittest.TestCase):
    """敏感输入拒绝：validate 前置 + execute 复核，两段都不能漏。"""

    def test_name_keyword_refused_at_validate(self):
        gui, proc = _fake_win32()
        args = {"title": "记事本 - 测试.txt",
                "locator": {"name": "密码输入框"},
                "value": "123456"}
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            with self.assertRaises(ValueError) as ctx:
                ui_actions.validate("ui_fill", args)
        self.assertIn("密码", str(ctx.exception))

    def test_english_password_keyword_refused(self):
        gui, proc = _fake_win32()
        args = {"title": "记事本 - 测试.txt",
                "locator": {"name": "Password"},
                "value": "secret"}
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            with self.assertRaises(ValueError):
                ui_actions.validate("ui_fill", args)

    def test_is_password_control_detects_uia_flag(self):
        control = types.SimpleNamespace(
            element_info=types.SimpleNamespace(
                control_type="Edit", is_password=True, name="输入框",
            )
        )
        self.assertTrue(ui_actions._is_password_control(control))

    def test_is_password_control_detects_name(self):
        control = types.SimpleNamespace(
            element_info=types.SimpleNamespace(
                control_type="Edit", is_password=False, name="验证码",
            )
        )
        self.assertTrue(ui_actions._is_password_control(control))

    def test_normal_input_not_flagged(self):
        control = types.SimpleNamespace(
            element_info=types.SimpleNamespace(
                control_type="Edit", is_password=False, name="搜索框",
            )
        )
        self.assertFalse(ui_actions._is_password_control(control))


class DangerousWordTests(unittest.TestCase):
    """危险按钮词：命中即打标记，主程序据此强制逐项确认。"""

    def test_dangerous_words_detected(self):
        for label in ["删除文件", "立即付款", "确认转账", "Send now", "卸载程序"]:
            with self.subTest(label=label):
                self.assertTrue(ui_actions._looks_dangerous(label))

    def test_normal_words_not_detected(self):
        for label in ["保存", "取消", "下一步", "搜索"]:
            with self.subTest(label=label):
                self.assertFalse(ui_actions._looks_dangerous(label))

    def test_ui_click_marks_dangerous_control(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            _label, value = ui_actions.validate(
                "ui_click",
                {"title": "记事本 - 测试.txt", "locator": {"name": "删除"}},
            )
        self.assertTrue(value["dangerous"])


class CapabilityRegistrationTests(unittest.TestCase):
    """注册表与权限：5 个能力全注册，权限默认守规矩。"""

    def test_all_ui_actions_registered(self):
        names = set(capabilities.action_names())
        for name in ("send_hotkey", "read_ui_tree", "ui_click", "ui_fill", "mouse_click"):
            self.assertIn(name, names)

    def test_write_actions_are_high_risk(self):
        for name in ("send_hotkey", "ui_click", "ui_fill", "mouse_click"):
            with self.subTest(name=name):
                self.assertTrue(capabilities.is_high_risk(name))

    def test_read_ui_tree_is_not_high_risk(self):
        self.assertFalse(capabilities.is_high_risk("read_ui_tree"))

    def test_default_policy_denies_write_actions(self):
        policy = capabilities.policy_from_config({"permissions": {}})
        for name in ("send_hotkey", "ui_click", "ui_fill", "mouse_click"):
            with self.subTest(name=name):
                with self.assertRaises(capabilities.PermissionDenied):
                    policy.check_toggle(name)

    def test_default_policy_allows_read_ui_tree(self):
        policy = capabilities.policy_from_config({"permissions": {}})
        policy.check_toggle("read_ui_tree")  # 不抛异常即通过

    def test_ui_mode_off_denies_everything(self):
        policy = capabilities.policy_from_config({
            "permissions": {
                "ui_mode": "off",
                "allow_read_ui_tree": True,
                "allow_ui_click": True,
            }
        })
        for name in ("read_ui_tree", "ui_click"):
            with self.subTest(name=name):
                with self.assertRaises(capabilities.PermissionDenied):
                    policy.check_toggle(name)

    def test_enabled_policy_allows(self):
        policy = capabilities.policy_from_config({
            "permissions": {
                "allow_send_hotkey": True,
                "allow_ui_click": True,
                "allow_ui_fill": True,
                "allow_mouse_click": True,
            }
        })
        for name in ("send_hotkey", "ui_click", "ui_fill", "mouse_click"):
            with self.subTest(name=name):
                policy.check_toggle(name)  # 不抛异常

    def test_tool_specs_present_for_all(self):
        specs = {s["function"]["name"] for s in capabilities.tool_specs()}
        for name in ("send_hotkey", "read_ui_tree", "ui_click", "ui_fill", "mouse_click"):
            self.assertIn(name, specs)


class VerifyPostconditionTests(unittest.TestCase):
    """v1.0.8 审核报告 P1：verify 只拿输入参数，窗口还在不等于动作生效。

    改坏必红：有副作用的动作必须返回 None（unverifiable），只读动作保留 True。
    真正的后置证据由归一化层按执行结果落地（见 test_action_result.py）。
    """

    def _value(self, **overrides):
        base = {"hwnd": 12345, "pid": 4321, "process": "notepad.exe",
                "title": "记事本 - 测试.txt"}
        base.update(overrides)
        return base

    def _verify(self, name, value=None):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            return ui_actions.verify(name, value or self._value())

    def test_side_effect_actions_are_unverifiable_even_when_window_alive(self):
        for name in (
            "ui_click", "ui_select", "ui_fill", "send_hotkey",
            "mouse_click", "mouse_scroll", "mouse_drag",
            "mouse_double_click", "mouse_right_click",
            "click_text_in_window", "open_chat_conversation",
            "search_chat_conversation",
        ):
            with self.subTest(name=name):
                verified, note = self._verify(name)
                self.assertIsNone(
                    verified,
                    f"{name} 窗口还在就被记 verified —— 正是审核报告 P1 的误报",
                )
                self.assertIn("不代表动作生效", note)

    def test_readonly_actions_keep_verified_when_window_alive(self):
        for name in ("read_ui_tree", "diagnose_uia",
                     "find_text_on_screen", "ui_read_control"):
            with self.subTest(name=name):
                verified, note = self._verify(name)
                self.assertIs(verified, True,
                              f"{name} 是只读动作，读到东西就该 verified")

    def test_window_gone_is_explicit_failure(self):
        """目标窗口变化是明确失败（False），不是"无法断言"（None）。"""
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            verified, note = ui_actions.verify(
                "ui_click", self._value(title="另一个窗口"))
        self.assertIs(verified, False)
        self.assertIn("复核失败", note)


class UiaFallbackTests(unittest.TestCase):
    """UIA 失败不静默降级到坐标：必须抛错，且错误信息提示手动操作。"""

    def test_uia_window_failure_raises(self):
        fake_desktop = types.SimpleNamespace(
            Desktop=lambda backend: types.SimpleNamespace(
                window=lambda handle: types.SimpleNamespace(wrapper_object=lambda: (_ for _ in ()).throw(RuntimeError("no uia")))
            )
        )
        with patch.dict(sys.modules, {"pywinauto": fake_desktop}):
            with patch("app.ui_actions.time.sleep", return_value=None):
                with self.assertRaises(RuntimeError) as ctx:
                    ui_actions._uia_window(12345)
        self.assertIn("手动操作", str(ctx.exception))


class UiaFillTextTests(unittest.TestCase):
    """_uia_fill_text 写入路径判据：ValuePattern 优先，type_keys 兜底。

    背景：旧实现调用 control.set_edit_text()，新版 pywinauto 已移除该方法，
    导致 ui_fill 对大量控件直接 AttributeError。真实记事本（Win11 Notepad
    Document 控件）只有 iface_value/type_keys 可用，本组测试锁定该行为。
    """

    def _make_control(self, has_value=True, value_settable=True):
        calls = []

        class _Pattern:
            def SetValue(self, text):
                calls.append(("SetValue", text))

        class _Control:
            def iface_value(self):
                if not has_value:
                    return None
                if not value_settable:
                    raise RuntimeError("pattern rejected")
                return _Pattern()

            def set_focus(self):
                calls.append(("set_focus",))

            def type_keys(self, text):
                calls.append(("type_keys", text))

        return _Control(), calls

    def test_value_pattern_used_when_available(self):
        control, calls = self._make_control()
        ui_actions._uia_fill_text(control, "hello")
        self.assertEqual(calls, [("SetValue", "hello")])

    def test_falls_back_to_type_keys_when_value_pattern_absent(self):
        control, calls = self._make_control(has_value=False)
        ui_actions._uia_fill_text(control, "hello")
        # v0.44.0：不再拼 "{VK_NULL}"（当前 pywinauto 解析直接报 Unknown code），
        # 键盘回退只发送转义后的文本本身。
        self.assertEqual(
            calls,
            [("set_focus",), ("type_keys", "hello")],
        )

    def test_falls_back_to_type_keys_when_value_pattern_rejects(self):
        control, calls = self._make_control(value_settable=False)
        ui_actions._uia_fill_text(control, "hello")
        self.assertEqual(
            calls,
            [("set_focus",), ("type_keys", "hello")],
        )

    def test_set_edit_text_removed_guard(self):
        """变异守卫：写入路径绝不能再调用已被 pywinauto 移除的 set_edit_text。"""
        import inspect
        src = inspect.getsource(ui_actions)
        self.assertNotIn(".set_edit_text(", src)


if __name__ == "__main__":
    unittest.main()
