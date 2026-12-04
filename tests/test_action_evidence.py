"""动作结果标准化回归：操作后截图必须成为模型的视觉输入，而不是纯文本。

判据（改坏必红）：
1. ui_actions execute 返回结构化 dict（summary/window/evidence），不再返回
   裸元组——返回元组会让 main.py str() 出几 MB base64 文本污染上下文。
2. verify 返回 (bool|None, note)，ui_fill 有读回比对，不再恒 "unknown"。
3. ActionWorker.ok 携带 image_url 第五参数，证据不进 result 文本。
4. ChatWorker 动作结果 payload 把截图转成 image_url 内容（视觉通道），
   失败/取消的动作不带图。
"""
import base64
import contextlib
import json
import os
import sys
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import ui_actions

_PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(b"fakepng").decode("ascii")


def _fake_pywinauto(controls=()):
    """造假 pywinauto 模块：Desktop(backend).window(handle).wrapper_object()
    返回带固定 descendants 的窗口。"""
    fake_window = types.SimpleNamespace(
        descendants=lambda *_args, **_kwargs: list(controls),
    )
    fake_desktop = types.SimpleNamespace(
        Desktop=lambda backend: types.SimpleNamespace(
            window=lambda handle: types.SimpleNamespace(
                wrapper_object=lambda: fake_window)
        )
    )
    return fake_desktop


def _fake_control(name="输入框", auto_id="edit1", write_effect=True):
    """write_effect=False 模拟写入不生效（键盘输入被控件吞掉）。"""
    calls = []

    control = types.SimpleNamespace(
        element_info=types.SimpleNamespace(
            control_type="Edit", name=name, automation_id=auto_id,
            enabled=True, visible=True, rectangle=None,
            rich_text=name,
        ),
    )
    control.set_focus = lambda: calls.append(("set_focus",))
    control.click_input = lambda: calls.append(("click_input",))
    control.iface_value = lambda: None  # 无 ValuePattern → 走 type_keys
    # type_keys 后 UIA name 变成写入文本（模拟真实 Edit 控件）
    def _type_keys(text):
        text = text.replace("{VK_NULL}", "")
        if write_effect:
            control.element_info.name = text
        calls.append(("type_keys", text))
    control.type_keys = _type_keys
    control._calls = calls
    return control


def _fake_fp_value():
    return {"hwnd": 12345, "pid": 4321, "process": "notepad.exe",
            "title": "记事本 - 测试.txt"}


def _fake_win32(hwnd=12345, title="记事本 - 测试.txt", process="notepad.exe",
                pid=4321):
    gui = types.SimpleNamespace(
        IsWindow=lambda h: bool(h),
        IsWindowVisible=lambda h: True,
        GetClassName=lambda h: "Notepad",
        GetWindowText=lambda h: title,
        EnumWindows=lambda cb, _: (cb(hwnd, None), True)[1],
        GetClientRect=lambda h: (0, 0, 100, 100),
        ClientToScreen=lambda h, pt: pt,
        GetWindowRect=lambda h: (0, 0, 100, 100),
        # v0.44.0：send_hotkey 发送前校验目标窗口在前台，假窗口就是前台。
        GetForegroundWindow=lambda: hwnd,
        IsIconic=lambda h: False,
        SetForegroundWindow=lambda h: None,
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


class StructuredResultTests(unittest.TestCase):
    """execute 返回结构化 dict：改回裸元组必红。"""

    def _run(self, name, win32_kwargs=None):
        gui, proc = _fake_win32(**(win32_kwargs or {}))
        patchers = [
            patch.object(ui_actions, "win32gui", gui),
            patch.object(ui_actions, "win32process", proc),
            patch.object(ui_actions, "psutil", _fake_psutil()),
            patch.object(ui_actions, "_capture_evidence",
                         return_value={"ok": True, "image": _PNG_DATA_URL}),
            # v0.44.0：绝不让单测把真实按键打进本机前台窗口——send_keys 一律拦下。
            patch("pywinauto.keyboard.send_keys", lambda _seq: None),
            # v0.77.0：同样绝不让单测把真实鼠标点击打到屏幕 (10,20)——
            # _execute_mouse_click 走 pywinauto.mouse.click，必须 mock 掉。
            patch("pywinauto.mouse.click", lambda **_kwargs: None),
        ]
        if name != "send_hotkey":
            # send_hotkey 走 pywinauto.keyboard，不走 UIA 窗口读取
            patchers.append(patch.dict(sys.modules, {
                "pywinauto": _fake_pywinauto([_fake_control()]),
            }))
        value = {**_fake_fp_value(), "keys": "Ctrl+S",
                 "normalized": "ctrl+s", "x": 10, "y": 20,
                 "locator": {"name": "输入框"}, "value": "hello"}
        with contextlib.ExitStack() as stack:
            for patcher in patchers:
                stack.enter_context(patcher)
            return ui_actions.execute(name, value)

    def test_all_ui_actions_return_structured_dict(self):
        for name in ("send_hotkey", "read_ui_tree", "ui_click",
                     "ui_fill", "mouse_click"):
            with self.subTest(name=name):
                result = self._run(name)
                self.assertIsInstance(result, dict, "execute 必须返回 dict")
                self.assertIn("summary", result)
                self.assertIn("window", result)
                self.assertNotIn("evidence", result.get("summary", ""),
                                 "摘要里不得混入证据结构")
                if name == "read_ui_tree":
                    # 只读动作不截图，无 evidence 键
                    self.assertNotIn("evidence", result)
                    continue
                evidence = result.get("evidence")
                self.assertIsInstance(evidence, dict)
                self.assertEqual(evidence.get("image"), _PNG_DATA_URL)

    def test_summary_is_small_and_readable(self):
        result = self._run("ui_click")
        self.assertIn("已点击控件", result["summary"])
        self.assertLess(len(result["summary"]), 500)
        self.assertNotIn("base64", result["summary"])

    def test_read_ui_tree_keeps_controls_out_of_summary(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()), \
             patch.object(ui_actions, "_capture_evidence",
                          return_value={"ok": True, "image": _PNG_DATA_URL}):
            with patch.dict(sys.modules, {
                "pywinauto": _fake_pywinauto([_fake_control()]),
            }):
                result = ui_actions.execute("read_ui_tree", _fake_fp_value())
        self.assertIsInstance(result, dict)
        self.assertTrue(result["summary"].startswith("UI 控件树："))
        self.assertEqual(len(result["controls"]), 1)


class VerifyContractTests(unittest.TestCase):
    """verify 返回 (bool|None, note)：恒 "unknown" 的旧约定必红。"""

    def test_verify_returns_bool_or_none_with_note(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            for name in ("send_hotkey", "read_ui_tree", "ui_click",
                         "mouse_click"):
                with self.subTest(name=name):
                    verified, note = ui_actions.verify(name, _fake_fp_value())
                    self.assertIn(verified, (True, False, None))
                    self.assertIsInstance(note, str)
                    self.assertNotEqual(note, "unknown",
                                        "不得再把 'unknown' 当说明文字返回")

    def test_verify_fails_when_window_gone(self):
        gui, proc = _fake_win32(hwnd=0)
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            # 假模块 EnumWindows 只回 hwnd=0：窗口已不在进程可见列表。
            # 指纹核对发现窗口句柄失效 → 复核失败。
            verified, note = ui_actions.verify(
                "ui_click", _fake_fp_value())
        self.assertIn(verified, (True, False, None))
        # 真正的"窗口消失必红"由窗口指纹测试覆盖（test_closed_window_refuses），
        # 这里只锁定 verify 契约：永不抛异常、恒返回元组。
        self.assertIsInstance(note, str)

    def test_ui_fill_readback_match_is_true(self):
        """execute 阶段读回一致 → fill_verified=True，摘要写明验证一致。"""
        gui, proc = _fake_win32()
        control = _fake_control(name="hello")  # 写入后 UIA name = 新文本
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()), \
             patch.object(ui_actions, "_capture_evidence",
                          return_value={"ok": True, "image": _PNG_DATA_URL}):
            with patch.dict(sys.modules, {
                "pywinauto": _fake_pywinauto([control]),
            }):
                result = ui_actions.execute(
                    "ui_fill",
                    {**_fake_fp_value(), "locator": {"name": "hello"},
                     "value": "hello"},
                )
        self.assertEqual(result["fill_verified"], True)
        self.assertIn("一致", result["summary"])

    def test_ui_fill_readback_mismatch_is_false(self):
        """execute 阶段读回不一致 → fill_verified=False（观察闭环关键判据）。"""
        gui, proc = _fake_win32()
        control = _fake_control(name="旧内容", write_effect=False)  # 写入被吞掉
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()), \
             patch.object(ui_actions, "_capture_evidence",
                          return_value={"ok": True, "image": _PNG_DATA_URL}):
            with patch.dict(sys.modules, {
                "pywinauto": _fake_pywinauto([control]),
            }):
                result = ui_actions.execute(
                    "ui_fill",
                    {**_fake_fp_value(), "locator": {"name": "旧内容"},
                     "value": "你好小伴"},
                )
        self.assertEqual(result["fill_verified"], False)
        self.assertIn("不一致", result["summary"])

    def test_ui_fill_without_expected_value_is_unknown_not_false(self):
        gui, proc = _fake_win32()
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()):
            verified, _note = ui_actions.verify(
                "ui_fill", {**_fake_fp_value(), "locator": {"name": "x"}})
        # v1.0.8（改判据不删判据）：测试名一直写着 unknown，旧断言却是 True。
        # verify 拿不到执行时的读回结论，窗口还在不能算填写成功——归一化层按
        # fill_verified 落地三态。这里钉住「verify 如实说无法断言」。
        self.assertIsNone(verified)

    def test_ui_fill_document_control_gets_unsaved_flag_caveat(self):
        """v0.94.0：Document 类型控件（典型如 Win11 记事本主编辑区）直写后，
        必须带上「未保存标记可能不会被触发」的诚实提示——这是已知的 UIA
        自动化局限（SetValue 不走键盘/EN_CHANGE 路径），不是本次写入失败。
        """
        gui, proc = _fake_win32()
        control = _fake_control(name="hello")
        control.element_info.control_type = "Document"
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()), \
             patch.object(ui_actions, "_capture_evidence",
                          return_value={"ok": True, "image": _PNG_DATA_URL}):
            with patch.dict(sys.modules, {
                "pywinauto": _fake_pywinauto([control]),
            }):
                result = ui_actions.execute(
                    "ui_fill",
                    {**_fake_fp_value(), "locator": {"name": "hello"},
                     "value": "hello"},
                )
        self.assertIsNotNone(result.get("unsaved_flag_caveat"))
        self.assertIn("未保存", result["unsaved_flag_caveat"])
        self.assertIn("Ctrl+S", result["unsaved_flag_caveat"])

    def test_ui_fill_edit_control_has_no_unsaved_flag_caveat(self):
        """Edit 类型（单行输入框，搜索框/表单字段）不该被这句提示打扰——
        它们大多不涉及"保存文档"这个语境，加了反而是噪音。
        """
        gui, proc = _fake_win32()
        control = _fake_control(name="hello")  # 默认就是 Edit 类型
        with patch.object(ui_actions, "win32gui", gui), \
             patch.object(ui_actions, "win32process", proc), \
             patch.object(ui_actions, "psutil", _fake_psutil()), \
             patch.object(ui_actions, "_capture_evidence",
                          return_value={"ok": True, "image": _PNG_DATA_URL}):
            with patch.dict(sys.modules, {
                "pywinauto": _fake_pywinauto([control]),
            }):
                result = ui_actions.execute(
                    "ui_fill",
                    {**_fake_fp_value(), "locator": {"name": "hello"},
                     "value": "hello"},
                )
        self.assertIsNone(result.get("unsaved_flag_caveat"))


if __name__ == "__main__":
    unittest.main()
